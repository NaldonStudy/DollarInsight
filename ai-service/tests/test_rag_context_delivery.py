"""검색(RAG) 결과가 모델에 실제로 전달되는지 확인하는 테스트.

실제 진입점(main.run_autogen_discussion)과 콘솔 실행(autogen_forum.run)을 그대로 돌리고,
AutoGen이 OpenAI SDK를 부르기 직전(OpenAIClient.create)에서 요청을 가로채 메시지를 검사한다.
DB, ChromaDB, 임베딩 모델은 가짜 모듈로 바꾸므로 외부 서비스를 호출하지 않는다.

실행 (ai-service 폴더에서):
    pip install pyautogen==0.4 openai==2.6.1 fastapi==0.120.0 prometheus-client python-dotenv pytest
    python -m pytest
"""

import copy
import sys
import threading
import types
from pathlib import Path

import dotenv
import pytest
from autogen.oai.client import OpenAIClient
from openai.types.chat import ChatCompletion

AI_SERVICE_DIR = Path(__file__).resolve().parents[1]
QUESTION = "삼성전자 주식에 대해 투자 의견을 나눠주세요."
# 관련성 필터를 통과하도록 질문의 키워드(삼성전자)를 포함한다.
PG_DOC = "삼성전자 재무 근거 PG-MARKER"
BM25_DOC = "삼성전자 키워드 근거 BM25-MARKER"
VECTOR_DOC = "삼성전자 의미 근거 VECTOR-MARKER"
DOCS = (PG_DOC, BM25_DOC, VECTOR_DOC)
TIMEOUT_SECONDS = 20


class Harness:
    """가짜 외부 의존성과, 모델 요청 및 검색 질의 기록"""

    def __init__(self):
        self.requests = []  # 모델에 들어간 messages (호출별)
        self.pg_queries = []
        self.docs = DOCS
        self.on_request = lambda count: None
        self.main = None
        self.forum = None

    def search_postgres(self, query, top_k=2, postgres_tables=None):
        self.pg_queries.append(query)
        return [self.docs[0]], [{}]

    def create(self, _client, params):
        self.requests.append(copy.deepcopy(params["messages"]))
        count = len(self.requests)
        self.on_request(count)
        return ChatCompletion.model_validate(
            {
                "id": f"fake-{count}",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": f"발언 {count}"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        )

    def discuss(self, turns, question=QUESTION, inputs=None):
        """
        실제 서비스 함수로 turns번 발언시키고 (세션, 응답 목록)을 돌려준다

        inputs: {발언 번호: 그 발언 중에 /input으로 들어오는 사용자 입력}
        """
        session = self.main.Session("test-session", question)
        run = session.start_run()
        self.main.SESSIONS[session.session_id] = session

        def on_request(count):
            if inputs and count in inputs:
                self.post_input(session.session_id, inputs[count])
            if count >= turns:
                session.closed = True

        self.on_request = on_request
        run_with_timeout(self.main.run_autogen_discussion, session, run)
        return session, list(run.ai_response_queue.queue)

    def post_input(self, session_id, user_input):
        """/input 엔드포인트 함수를 그대로 호출한다"""

        class FakeRequest:
            async def json(self):
                return {"session_id": session_id, "user_input": user_input}

        # asyncio.run은 Windows에서 루프용 소켓을 만들다가 가끔 실패한다(WinError 10014).
        # 실제로 기다리는 지점이 없는 함수라 이벤트 루프 없이 끝까지 실행한다.
        with pytest.raises(StopIteration):
            self.main.input_message(FakeRequest()).send(None)


def run_with_timeout(target, *args):
    """토론 루프는 사용자 입력을 무한정 기다릴 수 있으므로 제한 시간을 넘기면 실패시킨다"""
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    thread.join(TIMEOUT_SECONDS)
    if thread.is_alive():
        pytest.fail(f"토론이 {TIMEOUT_SECONDS}초 안에 끝나지 않았습니다")


@pytest.fixture
def harness(monkeypatch, tmp_path):
    h = Harness()

    database = types.ModuleType("database")
    database.OPENAI_API_KEY = "test"
    database.GMS_BASE_URL = "http://127.0.0.1:9/v1"  # 가로채기가 빠져도 밖으로 나가지 않게
    database.MODEL_TIMEOUT_SECONDS = 45  # 실제 값이나 SDK 기본값과 구분되는 값
    database.load_agent_collections = lambda names: list(names)
    database.search_postgres = h.search_postgres

    search = types.ModuleType("search")
    search.keyword_search_bm25 = lambda cols, query, top_k=2: ([h.docs[1]], [{}])
    search.semantic_search_vector = lambda cols, query, top_k=2: ([h.docs[2]], [{}])

    news_analyzer = types.ModuleType("news_analyzer")
    news_analyzer.analyze_news = None
    company_analyzer = types.ModuleType("company_analyzer")
    company_analyzer.analyze_company = None

    for module in (database, search, news_analyzer, company_analyzer):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    # 에이전트가 모듈 전역이라 테스트마다 새로 불러온다.
    for name in ("main", "autogen_forum", "prompts"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        OpenAIClient, "create", lambda client, params: h.create(client, params)
    )
    monkeypatch.syspath_prepend(str(AI_SERVICE_DIR / "FastAPI"))
    monkeypatch.syspath_prepend(str(AI_SERVICE_DIR))
    monkeypatch.chdir(tmp_path)  # AutoGen 디스크 캐시(.cache)를 테스트마다 분리

    import main
    import autogen_forum

    monkeypatch.setattr(autogen_forum, "INPUT_TIMEOUT", 0.01)
    h.main = main
    h.forum = autogen_forum
    yield h
    for name in ("main", "autogen_forum", "prompts"):
        sys.modules.pop(name, None)


def text_of(messages):
    return "\n".join(str(m.get("content")) for m in messages)


def test_service_sends_search_results_to_model(harness):
    harness.discuss(turns=1)

    assert harness.pg_queries == [QUESTION], "검색 자체는 실행돼야 한다"
    assert len(harness.requests) == 1
    sent = text_of(harness.requests[0])
    assert [doc for doc in DOCS if doc not in sent] == []


def test_console_run_sends_search_results_to_model(harness, monkeypatch):
    monkeypatch.setattr(harness.forum, "AUTO_MAX_ROUNDS", 1)
    monkeypatch.setattr(harness.forum, "input_with_timeout", lambda *a, **k: "")
    run_with_timeout(harness.forum.run)

    assert len(harness.requests) == 1
    sent = text_of(harness.requests[0])
    assert [doc for doc in DOCS if doc not in sent] == []


def test_search_results_do_not_accumulate_over_turns(harness):
    session, responses = harness.discuss(turns=6)

    assert len(harness.requests) == 6
    for messages in harness.requests:
        sent = text_of(messages)
        assert [sent.count(doc) for doc in DOCS] == [1, 1, 1]
        # system + 최근 대화 3개 + 이번 발언용 프롬프트 1개
        assert len(messages) <= 5

    # 대화 기록과 응답에는 검색 결과나 지시문이 남지 않는다.
    histories = [session.run.messages] + [
        agent.chat_messages[harness.main.user]
        for agent in session.ai_agents.values()
        if harness.main.user in agent.chat_messages
    ]
    for history in histories:
        kept = text_of(history)
        assert "MARKER" not in kept
        assert "[지시사항]" not in kept
    assert "MARKER" not in text_of(responses)


def test_question_is_kept_after_it_leaves_the_context_window(harness):
    """자동 진행으로 질문이 최근 3개 밖으로 밀려나도 원래 질문으로 검색한다"""
    harness.discuss(turns=6)

    assert set(harness.pg_queries) == {QUESTION}
    for messages in harness.requests:
        assert f"[현재 질문]\n{QUESTION}" in text_of(messages)


def test_long_question_is_searched_and_sent_as_is(harness):
    long_question = "삼성전자 " + "가" * 245
    assert len(long_question) == 250
    harness.discuss(turns=1, question=long_question)

    assert harness.pg_queries == [long_question]
    sent = text_of(harness.requests[0])
    assert f"[현재 질문]\n{long_question}\n" in sent
    assert [doc for doc in DOCS if doc not in sent] == []


@pytest.mark.parametrize("blank", ["", "  \n"])
def test_blank_question_sends_only_the_conversation(harness, blank):
    """백엔드가 세션을 만들 때 빈 문자열로 /start를 부르는 경우"""
    harness.discuss(turns=5, question=blank)

    history = [{"content": blank, "role": "user", "name": "user"}]
    assert len(harness.requests) == 5
    for turn, messages in enumerate(harness.requests, 1):
        assert messages[0]["role"] == "system"
        sent = [(m["role"], m["content"]) for m in messages[1:]]
        assert sent == [(m["role"], m["content"]) for m in history[-3:]]
        history.append({"content": f"발언 {turn}", "role": "assistant"})


def test_question_after_blank_start_is_used(harness):
    harness.discuss(turns=2, question="", inputs={1: QUESTION})

    assert harness.pg_queries == [QUESTION]
    assert "[지시사항]" not in text_of(harness.requests[0])
    assert f"[현재 질문]\n{QUESTION}" in text_of(harness.requests[1])


def test_new_input_during_discussion_replaces_the_question(harness):
    new_question = "테슬라 전망은 어떤가요?"
    harness.discuss(turns=5, inputs={1: new_question})

    assert harness.pg_queries[0] == QUESTION
    assert set(harness.pg_queries[1:]) == {new_question}
    assert f"[현재 질문]\n{QUESTION}" in text_of(harness.requests[0])
    assert len(harness.requests) == 5
    for messages in harness.requests[1:]:
        assert f"[현재 질문]\n{new_question}" in text_of(messages)


def test_prompt_without_reference_data_when_every_result_is_filtered(harness):
    """질문의 단어가 없는 결과는 관련성 필터가 버린다. 이때는 참고 데이터 없이 질문만 간다"""
    harness.docs = ("close: 1 MARKER", "unrelated MARKER", "other MARKER")
    harness.discuss(turns=1)

    assert harness.pg_queries == [QUESTION]
    messages = harness.requests[0]
    assert [m["role"] for m in messages] == ["system", "user", "user"]
    assert messages[1]["content"] == QUESTION
    assert messages[2]["content"].startswith("[지시사항]")
    assert messages[2]["content"].endswith(f"[현재 질문]\n{QUESTION}")
    assert "MARKER" not in text_of(messages)
    assert "[참고 데이터]" not in text_of(messages)


def test_response_payload_is_unchanged(harness):
    _, responses = harness.discuss(turns=2)

    assert [set(r) for r in responses] == [{"speaker", "content", "turn"}] * 2
    assert [r["content"] for r in responses] == ["발언 1", "발언 2"]
    assert [r["turn"] for r in responses] == [1, 2]
