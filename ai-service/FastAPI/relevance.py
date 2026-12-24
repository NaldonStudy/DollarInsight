"""
검색 결과가 질문한 회사에 관한 것인지 판단하는 모듈

prompts의 키워드 필터는 질문의 단어가 결과에 그대로 있어야 통과시킨다. 그래서 놓치는
세 가지(조사가 붙은 첫 단어, 영어로만 적힌 회사명, 티커만 있는 SQL 행)를 보완한다.
새로 통과하는 무관한 문서를 줄이기 위해, 확신할 수 없으면 관련 없음으로 본다.

알려진 한계:
무관한 문서를 통과시키는 경우
- 회사명과 철자가 같은 말을 구분하지 못한다. 영어는 Delta, Amazon, Visa, Intel, Meta,
  Alphabet, Apple, Oracle(Oracle of Omaha), Uber, Sony, Nike, Tesla 등, 한글은 비자 발급,
  메타 분석, 아마존 열대우림, 체인링크 오라클 등이 해당한다.
- 한글 이름이 영문 약어인 회사(AMD, TSMC, ASML, AIG, BOA)는 $나 괄호 같은 표시가 없어도
  대문자면 회사로 본다. 질문에서는 대소문자를 가리지 않아 "BoA 콘서트 어때?"도 은행을
  묻는 말로 본다.
- 괄호 안 약어나 $ 표기가 티커와 같으면 뜻과 무관하게 통과한다: (PEP), (BAC), $KO.
- 질문의 첫 단어가 회사가 아니면(반도체는, 금리인하가, 이번주에는 등) 그 말이 겹치는 다른
  문서가 통과할 수 있다.
- 조사처럼 끝나는 이름(에코프로, 쇼피파이)은 끝 글자까지 떼어 엉뚱한 말(에코프)로도 찾는다.

관련 있는 결과를 놓치는 경우
- 조사는 질문의 첫 단어에서만 뗀다. 목록에 없는 조사(처럼, 보다 등)와 겹친 조사(에서는
  등)는 떼지 못하고, 두 글자 이름에 조사가 붙으면(삼성은, 기아는) 쓰지 않는다.
- 조사를 뗀 말로 찾을 때 문서가 대응표의 회사를 함께 언급하면 관련 문서도 버린다.
  "삼성전자에 대해 알려주세요"에서 "삼성전자, 엔비디아에 HBM 공급 확대"가 버려진다.
- SQL 행에서는 조사를 떼고 찾지 않는다. "테슬라의 PER은?"에서 ticker가 없는
  "name: 테슬라, per: 250.1"이 버려진다. 티커가 없는 행은 키워드 필터로만 판단한다.
- 대응표에 없는 회사는 영어 문서와 SQL 행의 티커를 알아보지 못한다.
- 영어 회사명이 소문자이거나 티커가 표시 없이 적혀 있으면(apple, AAPL) 질문에서도
  문서에서도 알아보지 못한다. 영문 약어 회사(AMD, BOA 등)는 위에 적은 대로 예외지만,
  문서에 BoA처럼 소문자를 섞어 적으면 알아보지 못한다.
"""

import re

from company_names import COMPANY_NAME_MAPPING, UPPERCASE_NAMES

# 긴 조사부터 확인한다
_PARTICLES = sorted(
    "에게서 에서 에게 에는 에도 으로 까지 부터 한테 이랑 하고 이나 "
    "은 는 이 가 을 를 의 에 와 과 로 도 만 랑".split(),
    key=len,
    reverse=True,
)

# 조사를 떼고 남은 말이 이보다 짧으면 다른 단어와 겹치기 쉬워 쓰지 않는다 (공매도 -> 공매)
_MIN_STEM_LENGTH = 3

# 조사를 떼면 어느 뉴스에나 나올 만한 단어. 이 단어만 겹치는 문서는 관련 있다고 보지 않는다.
_GENERIC_WORDS = frozenset(
    "투자자 데이터 수익률 배당금 성장성 리스크 경쟁사 글로벌".split()
)


# 조사를 하나 떼고도 이렇게 끝나는 말은 회사명이 아니라 부사어나 복수형으로 본다
# (시장에서는 -> 시장에서, 장기적으로 -> 장기적, 전문가들은 -> 전문가들)
_NON_NAME_ENDINGS = tuple("에서 에게 으로 로서 부터 까지 에 들 적".split())


def _strip_particle(word):
    """단어 끝의 조사를 하나 뗀다 (남는 말이 2글자 미만이면 그대로 둔다)"""
    for particle in _PARTICLES:
        if word.endswith(particle) and len(word) - len(particle) >= 2:
            return word[: -len(particle)]
    return word


def _korean_names(company):
    """대응표의 한글 이름에서 실제 표기를 꺼낸다: 구글(알파벳) -> 구글, 알파벳"""
    return [name for name in re.split(r"[()]", company) if name]


def _contains_word(text, word, ignore_case=True):
    """단어가 다른 단어의 일부가 아니라 독립적으로 (조사는 허용) 나오는지 확인"""
    particles = "|".join(_PARTICLES)
    pattern = (
        rf"(?<![0-9A-Za-z가-힣]){re.escape(word)}(?:{particles})?(?![0-9A-Za-z가-힣])"
    )
    return re.search(pattern, text, re.IGNORECASE if ignore_case else 0) is not None


def _contains_english_name(text, name):
    """
    영어 이름은 첫 글자가 대문자일 때만 인정한다.
    티커는 일반 단어와 겹치므로 $NVDA, (NVDA), NASDAQ: NVDA처럼 표시된 경우만 인정한다.
    """
    if name in UPPERCASE_NAMES:
        ticker = re.escape(name.upper())
        pattern = rf"(?:\$|\b(?:NASDAQ|NYSE|AMEX): ?){ticker}(?![0-9A-Za-z])"
        if len(name) >= 3:  # (MA)처럼 짧은 약어는 다른 뜻일 때가 많다
            pattern += rf"|\({ticker}\)"
    else:
        pattern = (
            rf"(?<![0-9A-Za-z]){name[0].upper()}(?i:{re.escape(name[1:])})"
            r"(?![0-9A-Za-z])"
        )
    return re.search(pattern, text) is not None


def _mentions_company(text, company, is_question=False):
    """
    한글 이름이 BOA처럼 영문 약어면 문서에서는 대문자일 때만 인정한다 (a feather boa).
    질문에서는 소문자로 적는 일이 흔해(tsmc는 어때?) 대소문자를 가리지 않는다.
    """
    return any(
        _contains_word(text, name, ignore_case=is_question or not name.isascii())
        for name in _korean_names(company)
    ) or any(
        _contains_english_name(text, name)
        for name, korean in COMPANY_NAME_MAPPING.items()
        if korean == company
    )


def find_companies(text, is_question=False):
    """글에 나온 회사 중 대응표에 있는 것"""
    return {
        company
        for company in set(COMPANY_NAME_MAPPING.values())
        if _mentions_company(text, company, is_question)
    }


def is_document_about_question(document, question, keywords):
    """
    뉴스나 게시글이 질문한 회사에 관한 것인지 확인

    질문에 아는 회사가 있으면 그 회사의 이름만 본다. 없으면 질문의 첫 키워드에서 조사를
    떼고 찾는다 (한국어 질문은 대상이 보통 맨 앞에 온다). 이때 문서에 대응표의 회사가
    나오면 질문하지 않은 회사의 문서로 보고 버린다.
    """
    companies = find_companies(question, is_question=True)
    if companies:
        return any(_mentions_company(document, company) for company in companies)

    words = re.findall(r"[\w가-힣]{2,}", question.lower())
    first = next((word for word in words if word in keywords), "")
    stem = _strip_particle(first)
    if stem == first or len(stem) < _MIN_STEM_LENGTH or stem in _GENERIC_WORDS:
        return False
    if stem.endswith(_NON_NAME_ENDINGS):
        return False
    return _contains_word(document, stem) and not find_companies(document)


def is_row_for_question(row, question):
    """SQL 결과 행("컬럼: 값, 컬럼: 값")의 ticker가 질문한 회사와 같은지 확인"""
    ticker = re.search(r"(?:^|, )ticker: ([^,]+)", row)
    if not ticker:
        return False
    row_company = COMPANY_NAME_MAPPING.get(ticker.group(1).strip().lower())
    return row_company in find_companies(question, is_question=True)
