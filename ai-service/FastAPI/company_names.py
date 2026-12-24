"""기업명 대응표 (영어 이름, 티커 -> 한글 이름)"""

# 기업명 매핑 (영어/다양한 표기 -> 한글)
COMPANY_NAME_MAPPING = {
    # 기술 기업
    "apple": "애플",
    "aapl": "애플",
    "microsoft": "마이크로소프트",
    "msft": "마이크로소프트",
    "google": "구글(알파벳)",
    "alphabet": "구글(알파벳)",
    "googl": "구글(알파벳)",
    "goog": "구글(알파벳)",
    "amazon": "아마존",
    "amzn": "아마존",
    "meta": "메타",
    "facebook": "메타",
    "fb": "메타",
    "nvidia": "엔비디아",
    "nvda": "엔비디아",
    "amd": "AMD",
    "intel": "인텔",
    "intc": "인텔",
    "tsmc": "TSMC",
    "asml": "ASML",
    "adobe": "어도비",
    "adbe": "어도비",
    "oracle": "오라클",
    "orcl": "오라클",
    # 커머스
    "coupang": "쿠팡",
    "cpng": "쿠팡",
    "alibaba": "알리바바",
    "baba": "알리바바",
    # 자동차
    "tesla": "테슬라",
    "tsla": "테슬라",
    # 항공
    "boeing": "보잉",
    "ba": "보잉",
    "delta": "델타항공",
    "dal": "델타항공",
    # 모빌리티
    "uber": "우버",
    "uber": "우버",
    # 산업/물류
    "fedex": "페덱스",
    "fdx": "페덱스",
    # 리테일
    "walmart": "월마트",
    "wmt": "월마트",
    "costco": "코스트코",
    "cost": "코스트코",
    # 금융
    "jpmorgan": "JP모건",
    "jpm": "JP모건",
    "jp morgan": "JP모건",
    "bank of america": "BOA",
    "boa": "BOA",
    "bac": "BOA",
    "goldman sachs": "골드만삭스",
    "gs": "골드만삭스",
    # 결제
    "visa": "비자",
    "v": "비자",
    "mastercard": "마스터카드",
    "ma": "마스터카드",
    "paypal": "페이팔",
    "pypl": "페이팔",
    # 보험
    "aig": "AIG",
    # 소비재
    "coca-cola": "코카콜라",
    "coca cola": "코카콜라",
    "ko": "코카콜라",
    "pepsi": "펩시",
    "pep": "펩시",
    "mcdonald": "맥도날드",
    "mcdonalds": "맥도날드",
    "mcd": "맥도날드",
    "starbucks": "스타벅스",
    "sbux": "스타벅스",
    "nike": "나이키",
    "nke": "나이키",
    # 미디어/엔터
    "netflix": "넷플릭스",
    "nflx": "넷플릭스",
    "disney": "디즈니",
    "dis": "디즈니",
    "sony": "소니",
    "sne": "소니",
    # ETF는 그대로
}

# 위 표의 키 중 티커와 약어. 일반 단어와 철자가 같은 것(cost, dis 등)이 있어
# 문서에서는 티커라는 표시가 있을 때만 회사로 본다 (relevance 모듈).
UPPERCASE_NAMES = frozenset(
    """
    aapl msft googl goog amzn fb nvda amd intc tsmc asml adbe orcl cpng baba tsla
    ba dal fdx wmt cost jpm boa bac gs v ma pypl aig ko pep mcd sbux nke nflx dis sne
    """.split()
)
