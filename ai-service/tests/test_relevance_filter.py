"""관련성 필터가 맞는 검색 결과는 남기고, 무관한 결과는 버리는지 확인하는 테스트.

모델에 보낼 프롬프트(build_search_prompt)의 결과를 기준으로 본다. 외부 서비스는 쓰지 않는다.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "FastAPI"))

from prompts import build_search_prompt


def keeps_document(question, document):
    kept = [
        document in build_search_prompt(user_input=question, **{source: [document]})
        for source in ("bm25_results", "vector_results")
    ]
    assert kept[0] == kept[1]
    return kept[0]


def keeps_row(question, row):
    return row in build_search_prompt(user_input=question, postgres_results=[row])


@pytest.mark.parametrize(
    "question, document",
    [
        # 조사가 붙은 키워드
        ("삼성전자에 대해 알려주세요", "삼성전자, HBM 공급 확대"),
        ("삼성전자는 어때요?", "반도체 수요 회복에 삼성전자가 웃었다"),
        ("페덱스의 전망이 궁금해요", "페덱스, 운임 인상 발표"),
        ("하이닉스는 어때?", "HBM 수요에 하이닉스가 웃었다"),
        ("애플은 어때요?", "애플, 새 제품 공개"),
        # 회사명이 영어나 티커로만 적힌 문서 (대응표에 있는 회사)
        ("엔비디아에 대해 알려주세요", "NVIDIA unveils new data center chips"),
        ("엔비디아 어때?", "Is $NVDA still a buy?"),
        ("코스트코 어때?", "Warehouse club (COST) beats estimates"),
        ("비자 어때?", "NYSE: V hits record"),
        ("골드만삭스 어때?", "Goldman Sachs raises its outlook"),
        # 영어로 물었을 때 한글 문서
        ("Apple 어때?", "애플, 새 제품 공개"),
        # 한글 이름이 영문 약어인 회사는 질문에 소문자로 적어도 알아본다
        ("tsmc는 어때?", "TSMC, 3분기 실적 발표"),
        ("Bank of America 어때?", "BOA의 목표주가 상향"),
    ],
)
def test_related_document_is_kept(question, document):
    assert keeps_document(question, document)


@pytest.mark.parametrize(
    "question, document",
    [
        ("페덱스에 대해 알려주세요", "Warby Parker opens new stores"),
        ("페덱스에 대해 알려주세요", "애플, 새 제품 공개"),
        ("삼성전자에 대해 알려주세요", "NVIDIA unveils new data center chips"),
        # 조사를 뗀 일반 단어 때문에 아무 뉴스나 통과하면 안 된다
        ("페덱스 주식을 어떻게 보나요?", "애플 주식, 사상 최고가"),
        ("삼성전자 주가는 오를까요?", "애플 주가 하락"),
        ("삼성전자에 투자를 해도 될까요?", "테슬라 투자 확대"),
        # 조사를 뗀 말이 겹쳐도 다른 회사 문서면 버린다
        ("삼성전자 영업이익은 얼마야?", "애플 영업이익 급증"),
        ("삼성전자 목표주가를 알려줘", "테슬라 목표주가 상향"),
        ("하이닉스 시가총액이 얼마야", "엔비디아 시가총액 5조 달러 돌파"),
        ("리비안 순이익은 어때", "월마트 순이익 증가"),
        ("삼성전자 CEO가 누구야", "애플 CEO 교체설"),
        ("하지만 삼성전자는 괜찮나요", "애플은 배당을 하지 않았다"),
        ("삼성전자는 아직도 싼가요", "테슬라는 아직 적자다"),
        ("삼성전자 요즘은 어때", "요즘 테슬라가 뜬다"),
        # 조사는 질문의 첫 단어에서만 뗀다
        ("삼성전자 영업이익은 얼마야?", "현대차 영업이익 급증"),
        ("삼성전자 목표주가를 알려줘", "카카오 목표주가 하향"),
        ("삼성전자 거래량이 늘었나요", "코인베이스 거래량 급감"),
        ("삼성전자 반도체는 어때", "SK하이닉스 반도체 수출 증가"),
        ("삼성전자 전문가들은 뭐래", "전문가들 '비트코인 20만 달러 간다'"),
        # 첫 단어가 맞아도 대응표의 다른 회사가 나오면 버린다
        ("영업이익은 얼마야?", "애플 영업이익 급증"),
        # 첫 단어가 일반 단어인 경우
        ("수익률은 어떻게 보나요?", "비트코인 수익률 급등"),
        # 조사를 떼고 두 글자만 남는 말은 믿지 않는다
        ("삼성전자 공매도 늘었나", "부동산 공매 물건 증가"),
        ("공매도 많이 늘었나", "부동산 공매 물건 증가"),
        # 짧은 회사명이 다른 단어의 일부인 경우
        ("비자에 대해 알려주세요", "소비자 물가 상승"),
        ("메타에 대해 알려주세요", "메타버스 열풍이 식었다"),
        # 티커나 영어명과 철자가 같은 일반 단어
        ("코스트코 어때?", "Warby Parker cuts cost"),
        ("비자 어때?", "New visa rules for students"),
        ("인텔 어때?", "Artificial intelligence boom at Warby Parker"),
        ("마스터카드 어때?", "Price is above the 200-day MA"),
        ("마스터카드 어때?", "Price is above the moving average (MA)"),
        ("코스트코 어때?", "THE REAL COST OF TARIFFS"),
        ("디즈니 어때?", "DIS IS THE END, SAYS ANALYST"),
        ("펩시 어때?", "PEP rally at Warby Parker"),
        ("Bank of America 어때?", "Warby Parker sells a feather boa scarf"),
        ("Bank of America 어때?", "가수 BoA, 새 앨범 발표"),
        # 회사명으로 시작하는, 대문자로 적은 다른 단어
        ("인텔 어때?", "Intelligence agencies warn investors"),
        ("메타 어때?", "Metaverse hype fades"),
        # 조사를 떼도 조사나 접미사로 끝나는 첫 단어는 회사명이 아니다
        ("시장에서는 리비안을 어떻게 보나요?", "채권 시장에서 매도세가 이어졌다"),
        ("한국에서는 팔란티어를 살 수 있나요", "한국에서 열린 K팝 콘서트"),
        ("앞으로는 리비안이 오를까요?", "앞으로 3년, 금값 전망"),
        ("현재로서는 리비안 매수 어때", "현재로서 금리 동결 유력"),
        ("장기적으로 리비안 어때", "금, 장기적 관점에서 매력"),
        ("전문가들은 리비안을 어떻게 보나요?", "전문가들 '비트코인 20만 달러 간다'"),
    ],
)
def test_unrelated_document_is_dropped(question, document):
    assert not keeps_document(question, document)


@pytest.mark.parametrize(
    "question, row",
    [
        ("테슬라 지금 비싼가요?", "ticker: TSLA, per: 250.1"),
        ("테슬라 지금 비싼가요?", "ticker: TSLA, title: Deliveries rise, again"),
        ("비자 지금 비싼가요?", "ticker: V, per: 30.1"),
        # 티커가 없으면 원래의 키워드 필터로 판단한다
        ("테슬라 per 알려줘", "per: 250.1"),
        ("구글 지금 비싼가요?", "ticker: GOOG, per: 25.0"),
    ],
)
def test_sql_row_for_the_question_is_kept(question, row):
    assert keeps_row(question, row)


@pytest.mark.parametrize(
    "question, row",
    [
        ("페덱스 어때?", "ticker: AAPL, close: 270.1"),
        ("페덱스 어때?", "ticker: WRBY, close: 20.5"),
        ("삼성전자 어때?", "ticker: AAPL, close: 270.1"),
        # 질문의 회사와 같은지 확인할 수 없는 티커
        ("삼성전자 어때?", "ticker: WRBY, close: 20.5"),
        ("삼성전자 어때?", "ticker: SPY, close: 600.1"),
        ("삼성전자 어때?", "ticker: 005930, close: 70000"),
        ("페덱스 어때?", "name: Warby Parker, per: 20.5"),
        # 어느 회사의 값인지 알 수 없는 행
        ("삼성전자 어때?", "close: 70000, price_date: 2025-11-13"),
        ("오늘 점심 뭐 먹지", "count: 53"),
        ("페덱스 어때?", "title: Warby Parker opens new stores"),
        ("삼성전자 어때?", "ticker: WRBY, title: Warby Parker opens new stores"),
    ],
)
def test_sql_row_about_another_company_is_dropped(question, row):
    assert not keeps_row(question, row)


# relevance 모듈 주석에 적은 한계. 동작이 바뀌면 주석도 함께 고친다.


@pytest.mark.parametrize(
    "question, document",
    [
        # 조사를 뗀 이름이 맞아도 문서가 대응표의 회사를 함께 언급하면 버린다
        ("삼성전자에 대해 알려주세요", "삼성전자, 엔비디아에 HBM 공급 확대"),
        # 두 글자 이름에 조사가 붙으면 찾지 못한다
        ("삼성은 어때?", "삼성, HBM 공급 확대"),
        ("기아는 어때?", "기아 EV9 판매 호조"),
        # 질문에 소문자 영어 이름이나 표시 없는 티커만 있으면 알아보지 못한다
        ("apple 어때?", "애플, 새 제품 공개"),
        ("AAPL 어때?", "애플, 새 제품 공개"),
        # 소문자를 섞어 적은 약어 회사
        ("Bank of America 어때?", "BoA raises S&P target"),
    ],
)
def test_known_gap_related_document_is_dropped(question, document):
    assert not keeps_document(question, document)


@pytest.mark.parametrize(
    "question, document",
    [
        ("오라클 어때?", "The Oracle of Omaha buys more stocks"),
        ("펩시 어때?", "Post-exposure prophylaxis (PEP) guidelines updated"),
        ("Bank of America 어때?", "Drivers with blood alcohol content (BAC) above 0.08"),
        ("코카콜라 어때?", "Fighter wins by $KO in round 2"),
        ("BoA 콘서트 어때?", "Bank of America raises S&P target"),
    ],
)
def test_known_gap_unrelated_document_is_kept(question, document):
    assert keeps_document(question, document)


def test_known_gap_particle_is_not_removed_for_sql_rows():
    assert not keeps_row("테슬라의 PER은?", "name: 테슬라, per: 250.1")
