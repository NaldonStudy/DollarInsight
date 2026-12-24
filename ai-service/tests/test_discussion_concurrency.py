"""토론 스레드가 끝나지 않고 남는 문제와 이벤트 루프가 막히는 문제를 확인하는 테스트.

엔드포인트 함수(start, input_message, control, sse_generator)를 그대로 부르고, 모델과
검색만 가짜로 바꾼다 (test_rag_context_delivery의 harness).
"""

import asyncio
import importlib
import json
import queue
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi import HTTPException

from test_rag_context_delivery import QUESTION, harness  # noqa: F401 (fixture)

SESSION_ID = "test-session"
AUTO_TURNS = 7  # autogen_forum.AUTO_MAX_ROUNDS: 입력 없이 이어지는 발언 수
WAIT_SECONDS = 20  # 실패할 때만 다 기다린다. 다른 작업으로 PC가 바빠도 넉넉한 값


def finish(coroutine):
    """기다리는 지점이 없는 엔드포인트 함수를 이벤트 루프 없이 끝까지 실행한다"""
    with pytest.raises(StopIteration) as stopped:
        coroutine.send(None)
    return stopped.value.value


def wait_until(condition):
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


class Service:
    """엔드포인트를 부르고, 토론 스레드별로 모델 요청을 기록한다"""

    def __init__(self, harness):
        self.harness = harness
        self.main = harness.main
        self.calls = {}  # 스레드 -> 모델에 보낸 messages 목록
        self.before_reply = lambda thread, count: None
        harness.on_request = self._on_request

    def _on_request(self, _count):
        thread = threading.current_thread()
        calls = self.calls.setdefault(thread, [])
        calls.append(self.harness.requests[-1])
        self.before_reply(thread, len(calls))

    def start(self, user_input):
        """/start를 부르고 새로 생긴 토론 스레드를 돌려준다"""
        before = set(threading.enumerate())
        request = self.main.StartReq(session_id=SESSION_ID, user_input=user_input)
        finish(self.main.start(request))
        (thread,) = [
            t
            for t in set(threading.enumerate()) - before
            if getattr(t, "_target", None) is self.main.run_autogen_discussion
        ]
        return thread

    def control(self, action):
        request = self.main.ControlReq(session_id=SESSION_ID, action=action)
        finish(self.main.control(request))

    def count(self, thread):
        return len(self.calls.get(thread, []))

    def settled_count(self, thread, expected):
        """발언 수가 expected가 된 뒤 더 늘지 않는지까지 보고 최종 발언 수를 돌려준다"""
        wait_until(lambda: self.count(thread) >= expected)
        time.sleep(0.2)
        return self.count(thread)


@pytest.fixture
def service(harness):  # noqa: F811
    service = Service(harness)
    yield service
    for session in harness.main.SESSIONS.values():
        session.close()


# ===== 1. 토론 스레드 =====


def test_second_start_ends_the_first_discussion(service):
    """백엔드는 세션을 만들 때 빈 문자열로, 첫 메시지 때 다시 /start를 부른다"""
    first_is_replying, release_first = threading.Event(), threading.Event()

    def hold_first_reply(thread, count):
        if len(service.calls) == 1 and count == 1:
            first_is_replying.set()
            release_first.wait(WAIT_SECONDS)

    service.before_reply = hold_first_reply
    first = service.start("")
    assert first_is_replying.wait(WAIT_SECONDS)
    second = service.start(QUESTION)
    release_first.set()

    first.join(WAIT_SECONDS)
    assert (first.is_alive(), service.count(first)) == (False, 1)
    assert service.settled_count(second, AUTO_TURNS) == AUTO_TURNS


def test_waiting_discussion_does_not_pause_the_next_one(service):
    """첫 토론이 자동 진행을 마치고 입력을 기다리는 상태에서 /start가 다시 온 경우"""
    first = service.start("")
    assert service.settled_count(first, AUTO_TURNS) == AUTO_TURNS

    second = service.start(QUESTION)

    assert service.settled_count(second, AUTO_TURNS) == AUTO_TURNS
    first.join(WAIT_SECONDS)
    assert not first.is_alive()
    # 새 토론은 새 질문으로만 시작한다.
    assert [m["content"] for m in service.calls[second][0][1:2]] == [QUESTION]


def test_cleanup_ends_the_discussion(service):
    thread = service.start(QUESTION)
    assert service.settled_count(thread, AUTO_TURNS) == AUTO_TURNS

    service.main.SESSIONS[SESSION_ID].updated_at = 0
    finish(service.main.cleanup_sessions())

    thread.join(WAIT_SECONDS)
    assert not thread.is_alive()
    assert SESSION_ID not in service.main.SESSIONS


def test_waiting_discussion_continues_with_user_input(service, harness):  # noqa: F811
    thread = service.start(QUESTION)
    assert service.settled_count(thread, AUTO_TURNS) == AUTO_TURNS
    assert thread.is_alive()

    new_question = "테슬라 전망은 어떤가요?"
    harness.post_input(SESSION_ID, new_question)

    assert service.settled_count(thread, AUTO_TURNS * 2) == AUTO_TURNS * 2
    assert f"[현재 질문]\n{new_question}" in service.calls[thread][-1][-1]["content"]


def test_resume_continues_one_turn_after_auto_turns(service):
    thread = service.start(QUESTION)
    assert service.settled_count(thread, AUTO_TURNS) == AUTO_TURNS

    service.control("RESUME")

    assert service.settled_count(thread, AUTO_TURNS + 1) == AUTO_TURNS + 1


def test_stop_pauses_until_resume(service):
    service.before_reply = lambda thread, count: (
        service.control("STOP") if count == 2 else None
    )
    thread = service.start(QUESTION)

    assert service.settled_count(thread, 2) == 2
    service.control("RESUME")
    assert service.settled_count(thread, AUTO_TURNS) == AUTO_TURNS


def test_user_input_is_added_to_the_history_once(service, harness):  # noqa: F811
    new_question = "테슬라 전망은 어떤가요?"
    service.before_reply = lambda thread, count: (
        harness.post_input(SESSION_ID, new_question) if count == 2 else None
    )
    thread = service.start(QUESTION)

    assert wait_until(lambda: service.count(thread) >= 3)
    history = [m["content"] for m in service.calls[thread][2]]
    assert history.count(new_question) == 1


def race(*functions):
    """함수들을 각자의 OS 스레드에서 동시에 부르고 모두 끝날 때까지 기다린다"""
    barrier = threading.Barrier(len(functions))

    def call(function):
        barrier.wait(WAIT_SECONDS)
        function()

    threads = [threading.Thread(target=call, args=(f,)) for f in functions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT_SECONDS)


@pytest.mark.parametrize("other, live_runs", [("start_run", 1), ("close", 0)])
def test_concurrent_calls_leave_no_orphan_run(harness, other, live_runs):  # noqa: F811
    """엔드포인트는 이벤트 루프 하나에서 돌지만, 다른 스레드에서 불러도 안전해야 한다"""
    created = []

    class RecordedRun(harness.main.DiscussionRun):
        def __init__(self, *args):
            super().__init__(*args)
            created.append(self)

    harness.main.DiscussionRun = RecordedRun
    results = set()
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # 스레드가 자주 바뀌게 해 경합을 드러낸다
    try:
        for _ in range(100):
            created.clear()
            session = harness.main.Session(SESSION_ID, QUESTION)
            session.start_run()
            race(session.start_run, getattr(session, other))
            results.add(sum(not run.stopped for run in created))
    finally:
        sys.setswitchinterval(interval)
    assert results == {live_runs}


def test_model_calls_have_a_time_limit(harness):  # noqa: F811
    """끝난 토론의 스레드가 응답 없는 모델 호출에 오래 잡혀 있지 않게 한다"""
    for agent in harness.main.Session(SESSION_ID, QUESTION).ai_agents.values():
        (client,) = agent.client._clients
        assert client._oai_client.timeout == 45  # harness가 넣은 공용 설정값


# ===== 2. 이벤트 루프 =====

IDLE_STREAMS = 5
IDLE_SECONDS = 2


class FakeRequest:
    async def is_disconnected(self):
        return False


class SocketlessLoop(asyncio.BaseEventLoop):
    """
    소켓 없이 도는 이벤트 루프 (타이머, 태스크, 스레드에서 깨우기만 지원)

    Windows의 기본 루프는 만들 때 로컬 소켓을 여는데, 환경에 따라 WinError 10014로 가끔
    실패한다. 여기서 보는 "루프 안에서 막는 호출"은 소켓과 무관하다.
    """

    def __init__(self):
        super().__init__()
        self._selector = self
        self._wakeup = threading.Event()

    def select(self, timeout):
        self._wakeup.wait(timeout)
        self._wakeup.clear()
        return []

    def _process_events(self, events):
        pass

    def _write_to_self(self):
        self._wakeup.set()


class VirtualTimeLoop(SocketlessLoop):
    """타이머를 실제로 기다리지 않고 시계만 앞으로 돌리는 루프. PC가 바빠도 결과가 같다"""

    MAX_BUSY_TURNS = 10000  # 쉬지 않고 도는 코드는 시계가 멈춰 끝나지 않으므로 끊는다

    def __init__(self):
        self._now = 0.0
        self._busy_turns = 0
        super().__init__()

    def time(self):
        return self._now

    def select(self, timeout):
        assert timeout is not None, "예약된 일이 없는데 끝나지 않은 작업이 있음"
        self._busy_turns = 0 if timeout else self._busy_turns + 1
        assert self._busy_turns < self.MAX_BUSY_TURNS, "쉬지 않고 도는 작업이 있음"
        self._now += timeout
        return []


def run_async(coroutine, loop_class=SocketlessLoop):
    loop = loop_class()
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()


class RecordingQueue(queue.Queue):
    """비어 있는 큐를 확인한 횟수와, 막고 기다리는 get을 불렀는지 기록한다"""

    MAX_CHECKS = 100  # 쉬지 않고 확인하는 코드가 테스트를 멈추게 하지 않도록 끊는다

    def __init__(self):
        super().__init__()
        self.checks = 0
        self.blocking_calls = 0

    def get(self, block=True, timeout=None):
        self.checks += 1
        self.blocking_calls += block
        if self.checks > self.MAX_CHECKS:
            raise RuntimeError("큐를 너무 자주 확인함")
        return super().get(block=False)


def test_idle_streams_poll_without_blocking_the_event_loop(harness):  # noqa: F811
    main = harness.main
    queues = []

    async def read_stream(session_id):
        async for _ in main.sse_generator(FakeRequest(), session_id):
            pass

    async def scenario():
        for i in range(IDLE_STREAMS):
            session = main.Session(f"idle-{i}", QUESTION)
            main.SESSIONS[session.session_id] = session
            queues.append(RecordingQueue())
            session.start_run().ai_response_queue = queues[-1]
        streams = [
            asyncio.create_task(read_stream(session_id)) for session_id in main.SESSIONS
        ]
        await asyncio.sleep(IDLE_SECONDS)
        for stream in streams:
            stream.cancel()
        await asyncio.gather(*streams, return_exceptions=True)

    run_async(scenario(), VirtualTimeLoop)
    assert [q.blocking_calls for q in queues] == [0] * IDLE_STREAMS
    # 0.1초에 한 번꼴. 너무 잦으면 CPU를 계속 쓰고, 너무 뜸하면 발언이 늦게 전달된다.
    checks_per_second = [q.checks / IDLE_SECONDS for q in queues]
    assert all(5 <= checks <= 20 for checks in checks_per_second), checks_per_second


def message(content):
    return {"speaker": "minji", "content": content, "turn": 1}


def test_stream_follows_the_restarted_discussion(harness):  # noqa: F811
    main = harness.main
    session = main.SESSIONS[SESSION_ID] = main.Session(SESSION_ID, QUESTION)

    async def next_content(stream):
        async for frame in stream:
            if "event: message" in frame:
                return json.loads(frame.split("data: ")[1])["content"]

    async def scenario():
        stream = main.sse_generator(FakeRequest(), SESSION_ID)
        first = session.start_run()
        first.ai_response_queue.put(message("첫 토론"))
        contents = [await next_content(stream)]

        second = session.start_run()
        first.ai_response_queue.put(message("끝난 토론"))
        second.ai_response_queue.put(message("새 토론"))
        contents.append(await next_content(stream))
        return contents

    contents = run_async(asyncio.wait_for(scenario(), WAIT_SECONDS), VirtualTimeLoop)
    assert contents == ["첫 토론", "새 토론"]


def test_cleanup_closes_the_open_stream(harness):  # noqa: F811
    main = harness.main
    session = main.SESSIONS[SESSION_ID] = main.Session(SESSION_ID, QUESTION)
    session.start_run().ai_response_queue = RecordingQueue()

    async def scenario():
        frames = []

        async def read_until_closed():
            async for frame in main.sse_generator(FakeRequest(), SESSION_ID):
                frames.append(frame)

        reader = asyncio.create_task(read_until_closed())
        await asyncio.sleep(1)
        assert not reader.done()
        session.updated_at = 0
        await main.cleanup_sessions()
        await asyncio.wait_for(reader, 1)  # 큐 확인 횟수 제한에 걸리기 전에 끝나야 한다
        return frames

    frames = run_async(scenario(), VirtualTimeLoop)
    assert frames[-1] == "id: 0\nevent: close\ndata: {}\n\n"


def analysis_calls(main, monkeypatch, work):
    """분석 함수를 work로 바꾸고, 두 분석 엔드포인트를 부르는 함수를 돌려준다"""

    def fake_news(title, content):
        work()
        return {"summary": title, "persona_analyses": {"민지": "의견"}, "companies": []}

    def fake_company(name, info):
        work()
        return {"company_name": name, "minji": "의견", "analyzed_at": "now"}

    monkeypatch.setattr(main, "analyze_news", fake_news)
    monkeypatch.setattr(main, "analyze_company", fake_company)
    return {
        "news": lambda: main.analyze_news_endpoint(
            main.NewsAnalysisRequest(title="제목", content="본문")
        ),
        "company": lambda: main.analyze_company_endpoint(
            main.CompanyAnalysisRequest(company_name="제목")
        ),
    }


@pytest.mark.parametrize("kind", ["news", "company"])
def test_analysis_does_not_block_the_event_loop(harness, monkeypatch, kind):  # noqa: F811
    """루프가 계속 돌아야만 끝나는 분석으로 확인한다"""
    started, released = threading.Event(), threading.Event()
    seen = {}

    def work():
        seen["thread"] = threading.current_thread()
        started.set()
        seen["released"] = released.wait(WAIT_SECONDS)

    calls = analysis_calls(harness.main, monkeypatch, work)

    async def scenario():
        task = asyncio.create_task(calls[kind]())
        while not started.is_set():
            await asyncio.sleep(0.001)
        released.set()  # 분석이 루프를 막고 있으면 여기까지 오지 못한다
        return await task

    response = run_async(scenario())
    assert seen["thread"] is not threading.current_thread()
    assert seen["released"]
    if kind == "news":
        assert (response.summary, response.persona_analyses) == ("제목", {"minji": "의견"})
    else:
        assert (response.company_name, response.minji) == ("제목", "의견")


@pytest.mark.parametrize("kind", ["news", "company"])
def test_timed_out_analysis_returns_500_and_frees_its_slot(
    harness, monkeypatch, kind  # noqa: F811
):
    request = httpx.Request("POST", "http://127.0.0.1:9/v1")
    failures = [openai.APITimeoutError(request=request)]

    def work():
        if failures:
            raise failures.pop()

    calls = analysis_calls(harness.main, monkeypatch, work)

    async def scenario():
        with pytest.raises(HTTPException) as error:
            await calls[kind]()
        await asyncio.wait_for(calls[kind](), WAIT_SECONDS)  # 다음 분석은 실행된다
        return error.value

    error = run_async(scenario())
    assert error.status_code == 500
    assert "Request timed out." in error.detail


def test_analyses_run_one_at_a_time_by_default(harness, monkeypatch):  # noqa: F811
    lock = threading.Lock()
    running, peak = 0, 0

    def work():
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1

    calls = analysis_calls(harness.main, monkeypatch, work)

    async def scenario():
        # 두 엔드포인트가 한도를 함께 쓴다
        return await asyncio.gather(*(call() for call in [*calls.values()] * 2))

    assert len(run_async(scenario())) == 4
    assert peak == 1


def test_event_loop_runs_while_an_analysis_waits_its_turn(harness, monkeypatch):  # noqa: F811
    started, released = threading.Event(), threading.Event()
    finished = []

    def work():
        started.set()
        finished.append(released.wait(WAIT_SECONDS))

    calls = analysis_calls(harness.main, monkeypatch, work)

    async def scenario():
        first = asyncio.create_task(calls["news"]())
        while not started.is_set():
            await asyncio.sleep(0.001)
        second = asyncio.create_task(calls["company"]())
        for _ in range(10):  # 두 번째가 차례를 기다리는 동안에도 루프는 돈다
            await asyncio.sleep(0.001)
        assert finished == []
        released.set()
        await asyncio.gather(first, second)

    run_async(scenario())
    assert finished == [True, True]


@pytest.mark.parametrize("setting, limit", [("2", 2), ("0", 1)])
def test_analysis_limit_is_configurable(harness, monkeypatch, setting, limit):  # noqa: F811
    monkeypatch.setenv("ANALYSIS_MAX_CONCURRENCY", setting)
    main = importlib.reload(harness.main)
    together = threading.Barrier(limit)  # 한도만큼 동시에 돌아야 모두 통과한다
    calls = analysis_calls(main, monkeypatch, lambda: together.wait(WAIT_SECONDS))

    async def scenario():
        return await asyncio.gather(*(calls["news"]() for _ in range(limit)))

    responses = run_async(asyncio.wait_for(scenario(), WAIT_SECONDS))
    assert len(responses) == limit


def test_stream_format_is_unchanged(service):
    async def read_frames(count):
        frames = []
        async for frame in service.main.sse_generator(FakeRequest(), SESSION_ID):
            frames.append(frame)
            if len(frames) == count:
                return frames

    service.start(QUESTION)
    retry, ready, *messages = run_async(
        asyncio.wait_for(read_frames(2 + AUTO_TURNS), WAIT_SECONDS)
    )

    assert retry == "retry: 2000\n\n"
    assert ready == (
        "id: 0\nevent: ready\n"
        f'data: {{"session_id": "{SESSION_ID}", "status": "ready"}}\n\n'
    )
    for i, frame in enumerate(messages):
        head, data = frame.split("data: ")
        assert head == f"id: {i}\nevent: message\n"
        assert data.endswith("\n\n")
        payload = json.loads(data)
        assert list(payload) == ["session_id", "speaker", "content", "turn", "ts_ms"]
        assert (payload["content"], payload["turn"]) == (f"발언 {i + 1}", i + 1)


def test_heartbeat_is_sent_while_idle(harness, monkeypatch):  # noqa: F811
    main = harness.main
    main.SESSIONS[SESSION_ID] = main.Session(SESSION_ID, QUESTION)
    clock = iter(range(0, 10**6, 30))  # 시각을 물을 때마다 30초가 지난 것으로 본다
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: next(clock)))

    async def third_frame():
        frames = []
        async for frame in main.sse_generator(FakeRequest(), SESSION_ID):
            frames.append(frame)
            if len(frames) == 3:
                return frame

    assert run_async(asyncio.wait_for(third_frame(), WAIT_SECONDS)) == ":\n\n"
