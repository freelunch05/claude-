"""화면에 보일 종목 이름. 키움 종목코드는 내부에서만 쓰고 화면에는 "엔비디아-3월"로 보여준다."""
import re
from datetime import date

from contracts import BONDS, MONTHS, month_order, split_code

NAMES = {
    "NVDA": "엔비디아", "TSLA": "테슬라", "AAPL": "애플", "MSFT": "마이크로소프트",
    "META": "메타", "AMZN": "아마존", "AMD": "AMD", "ANT": "앤트로픽",
    "GOOGL": "알파벳", "GOOG": "알파벳", "AVGO": "브로드컴", "NFLX": "넷플릭스",
    "PLTR": "팔란티어", "MU": "마이크론", "INTC": "인텔", "QCOM": "퀄컴",
    "ORCL": "오라클", "CRM": "세일즈포스", "ADBE": "어도비", "CSCO": "시스코",
    "IBM": "IBM", "TXN": "텍사스인스트루먼트", "AMAT": "어플라이드머티리얼즈",
    "LRCX": "램리서치", "NOW": "서비스나우", "UBER": "우버", "COIN": "코인베이스",
    "HOOD": "로빈후드", "MSTR": "스트래티지", "JPM": "JP모건", "BAC": "뱅크오브아메리카",
    "WFC": "웰스파고", "C": "씨티그룹", "GS": "골드만삭스", "MS": "모건스탠리",
    "V": "비자", "MA": "마스터카드", "AXP": "아메리칸익스프레스", "PYPL": "페이팔",
    "BLK": "블랙록", "WMT": "월마트", "COST": "코스트코", "HD": "홈디포", "LOW": "로우스",
    "TGT": "타깃", "MCD": "맥도날드", "SBUX": "스타벅스", "NKE": "나이키",
    "KO": "코카콜라", "PEP": "펩시코", "PG": "프록터앤드갬블", "PM": "필립모리스",
    "DIS": "디즈니", "LLY": "일라이릴리", "UNH": "유나이티드헬스", "JNJ": "존슨앤드존슨",
    "PFE": "화이자", "MRK": "머크", "ABBV": "애브비", "ABT": "애보트", "AMGN": "암젠",
    "TMO": "써모피셔", "XOM": "엑슨모빌", "CVX": "셰브론", "COP": "코노코필립스",
    "BA": "보잉", "CAT": "캐터필러", "GE": "GE에어로스페이스", "HON": "허니웰",
    "LMT": "록히드마틴", "RTX": "RTX", "UPS": "UPS", "F": "포드", "GM": "GM",
    "T": "AT＆T", "VZ": "버라이즌", "TMUS": "T모바일", "CMCSA": "컴캐스트",
    "NEM": "뉴몬트", "LIN": "린데", "ZT": "미국채 2년", "ZF": "미국채 5년", "ZN": "미국채 10년",
    "ZB": "미국채 30년", "UB": "미국채 울트라",
}
CODE = re.compile(rf"(?<![A-Za-z0-9])(?:[SX][A-Z][A-Z0-9]{{3}}|{'|'.join(BONDS)})[{MONTHS}]\d{{1,2}}(?![A-Za-z0-9])")
STORED = re.compile(rf"(?<![A-Za-z0-9])([A-Z][A-Z0-9]*) ([{MONTHS}]\d{{1,2}})(?![A-Za-z0-9])")


def leg_kind(ticker, kind):
    """주문 다리 이름. 국채는 마이크로가 없어 구분하지 않는다."""
    return "선물" if ticker in BONDS else "본주" if kind == "M" else "마이크로"


def stock_name(ticker):
    """이름표에 없는 종목은 티커를 그대로 쓴다."""
    return NAMES.get(ticker, ticker)


def find_ticker(text):
    """입력한 한글 이름이나 티커를 티커로 바꾼다. 모르는 한글이면 빈 문자열."""
    text = text.strip().replace(" ", "").upper()
    for ticker, name in NAMES.items():
        if name.upper() == text:
            return ticker
    return text if text.isascii() and text.isalnum() else ""


def month_text(part, today=None):
    """H27 -> 3월. 1년 넘게 남아 같은 달과 헷갈리는 월물만 28년 3월로 쓴다."""
    order = month_order(part)
    if order is None:
        return ""
    today = today or date.today()
    year, month = order
    if len(part) == 3 and (year - today.year % 100) * 12 + month - today.month >= 12:
        return f"{year}년 {month}월"
    return f"{month}월"


def contract_name(ticker, part):
    month = month_text(part)
    return f"{stock_name(ticker)}-{month}" if month else stock_name(ticker)


def leg_name(code):
    """SNVDAH27 -> 본주 엔비디아-3월."""
    parts = split_code(code)
    if not parts:
        return "선택한 선물"
    kind, ticker, part = parts
    if ticker in BONDS:
        return contract_name(ticker, part)
    return f"{'본주' if kind == 'S' else '마이크로'} {contract_name(ticker, part)}"


def readable(text):
    """문장 속 종목코드와 저장된 "NVDA H27" 표기를 화면용 이름으로 바꾼다."""
    text = CODE.sub(lambda m: leg_name(m[0]), str(text))
    return STORED.sub(lambda m: contract_name(m[1], m[2]), text)


def split_label(label):
    """"NVDA H27 본주 매수 1, TSLA H27 ..." -> (종목들, 개수들). 거래가 아니면 (문구, "")."""
    names, counts = [], []
    for part in label.split(", "):
        match = STORED.match(part)
        if not match:
            return label, ""
        names.append(contract_name(match[1], match[2]))
        counts.append(part[match.end():].strip())
    return ", ".join(dict.fromkeys(names)), ", ".join(counts)
