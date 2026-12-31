"""종목코드에서 월물을 읽는다. 예: SNVDAH27 = S(본주) + NVDA + H27(2027년 3월), ZBH27 = 30년 국채."""
import re
from dataclasses import dataclass
from decimal import Decimal

MONTHS = "FGHJKMNQUVXZ"  # 1월~12월


@dataclass(frozen=True)
class Product:
    main: int  # 가격이 1 움직일 때 1계약의 손익($). 주식은 주식 수와 같다
    micro: int  # 마이크로 1계약. 없으면 0
    tick: Decimal

    @property
    def decimals(self):
        return -self.tick.as_tuple().exponent


STOCK = Product(100, 10, Decimal("0.01"))
# CME 규정: 액면 10만 달러(2년물만 20만), 호가 단위는 1/32의 1, 1/2, 1/4, 1/8
BONDS = {"ZT": Product(2000, 0, Decimal(1) / 256), "ZF": Product(1000, 0, Decimal(1) / 128),
         "ZN": Product(1000, 0, Decimal(1) / 64), "ZB": Product(1000, 0, Decimal(1) / 32),
         "UB": Product(1000, 0, Decimal(1) / 32)}


def product(ticker):
    return BONDS.get(ticker, STOCK)


def price_text(ticker, price):
    """화면용 가격. 국채는 시장 표기대로 32분의 1 단위: 105.28125 -> 105'09, 110.515625 -> 110'165."""
    if ticker not in BONDS:
        return str(price)
    eighths = Decimal(price) * 256
    if eighths != int(eighths):  # 평균 체결가처럼 호가 단위가 아닌 값
        return f"{price:.4f}"
    whole, rest = divmod(int(eighths), 256)
    last = "" if BONDS[ticker].tick == Decimal(1) / 32 else "01235678"[rest % 8]
    return f"{whole}'{rest // 8:02d}{last}"


def parse_price(text):
    """105'09 같은 32분의 1 표기를 소수로 바꾼다. 형식이 다르면 None."""
    match = re.fullmatch(r"(\d+)'(\d\d)([01235678]?)", text.strip())
    if not match or int(match[2]) > 31:
        return None
    return int(match[1]) + (int(match[2]) + Decimal("01235678".index(match[3] or "0")) / 8) / 32


def product_code(prefix, ticker):
    """품목코드는 5자리다. NVDA -> SNVDA, ANT -> SANT0, PG -> SPG00, GOOGL -> SGOOG. 국채는 ZB 그대로."""
    if ticker in BONDS:
        return ticker if prefix == "S" else ""
    return prefix + ticker.ljust(4, "0")[:4]


def split_code(code):
    """SANT0H27 -> ("S", "ANT", "H27"). 미국 주식선물 코드가 아니면 None.

    국채선물은 본주로 다룬다: ZBH27 -> ("S", "ZB", "H27").
    """
    bond = re.fullmatch(rf"({'|'.join(BONDS)})([{MONTHS}]\d{{1,2}})", code)
    if bond:
        return "S", bond[1], bond[2]
    match = re.fullmatch(rf"([SX])([A-Z][A-Z0-9]{{3}})([{MONTHS}]\d{{1,2}})", code)
    return (match[1], match[2].rstrip("0"), match[3]) if match else None


def month_part(code, ticker):
    """SNVDAH27 -> H27. 앞 글자(S/X)와 티커를 뗀 나머지."""
    if ticker in BONDS:
        return code[len(ticker):]
    if code[:5] == product_code(code[:1], ticker):
        return code[5:]
    return code[1 + len(ticker):] if code[1:].startswith(ticker) else code[1:]


def month_order(part):
    """(연도, 월). 월물 형식이 아니면 None."""
    match = re.fullmatch(rf"([{MONTHS}])(\d{{1,2}})", part)
    if not match:
        return None
    return int(match[2]), MONTHS.index(match[1]) + 1


def month_choices(mains, micros, ticker):
    """가까운 월물부터 [(월물, 설명, 본주 코드, 마이크로 코드 또는 빈 값)]."""
    main = {month_part(c, ticker): c for c in mains}
    micro = {month_part(c, ticker): c for c in micros}
    parts = sorted({*main, *micro},
                   key=lambda p: (month_order(p) is None, month_order(p) or (), p))
    result = []
    for part in parts:
        note = ("" if ticker in BONDS or part in main and part in micro
                else " (마이크로 없음)" if part in main else " (본주 없음)")
        result.append((part, note, main.get(part, ""),
                       micro.get(part, "")))
    return result
