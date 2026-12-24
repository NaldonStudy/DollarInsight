"""토론 밖의 OpenAI 호출에도 제한 시간이 걸리는지 확인하는 테스트.

실제 OpenAI 클라이언트를 쓰고, HTTP로 보내기 직전(httpx.Client.send)에서 시간 초과를 낸다.
"""

import importlib
import sys
import time
import types

import httpx
import openai
import pytest

from test_sql_guard import database  # noqa: F401 (fixture)

ATTEMPTS = 3  # SDK 기본값: 첫 요청과 재시도 2회


@pytest.fixture
def timeouts(monkeypatch):
    """보내려던 요청마다 읽기 제한 시간을 기록하고 시간 초과를 낸다"""
    recorded = []

    def send(_client, request, **kwargs):
        recorded.append(request.extensions["timeout"]["read"])
        raise httpx.ReadTimeout("시간 초과", request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)  # 재시도 간격
    return recorded


@pytest.fixture
def load_analyzer(monkeypatch, database):  # noqa: F811
    """검색만 가짜로 바꾼 실제 분석 모듈을 불러온다"""
    search = types.ModuleType("search")
    search.keyword_search_bm25 = search.semantic_search_vector = None
    monkeypatch.setitem(sys.modules, "search", search)
    names = ("news_analyzer", "company_analyzer")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield importlib.import_module
    for name in names:
        sys.modules.pop(name, None)


def test_time_limit_is_60_seconds(database):  # noqa: F811
    assert database.MODEL_TIMEOUT_SECONDS == 60


def test_sql_generation_timeout_returns_no_results(database, timeouts):  # noqa: F811
    assert database.search_postgres("테슬라 PER") == ([], [])
    assert timeouts == [database.MODEL_TIMEOUT_SECONDS] * ATTEMPTS
    assert database.connection.executed == []


def test_news_analysis_timeout_is_raised(database, timeouts, load_analyzer):  # noqa: F811
    analyzer = load_analyzer("news_analyzer")

    with pytest.raises(openai.APITimeoutError):
        analyzer.analyze_news("제목", "본문")
    assert timeouts == [database.MODEL_TIMEOUT_SECONDS] * ATTEMPTS


def test_company_analysis_timeout_is_raised(  # noqa: F811
    database, timeouts, load_analyzer, monkeypatch
):
    analyzer = load_analyzer("company_analyzer")
    monkeypatch.setattr(analyzer, "search_rag_data_all_personas", lambda *args: {})

    with pytest.raises(openai.APITimeoutError):
        analyzer.analyze_company("테슬라")
    assert timeouts == [database.MODEL_TIMEOUT_SECONDS] * ATTEMPTS
