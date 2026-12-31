"""종목코드에서 월물을 읽는다. 예: SNVDAH27 = S(본주) + NVDA + H27(2027년 3월)."""
import re

MONTHS = "FGHJKMNQUVXZ"  # 1월~12월


def product_code(prefix, ticker):
    """품목코드는 5자리다. NVDA -> SNVDA, ANT -> SANT0, PG -> SPG00, GOOGL -> SGOOG."""
    return prefix + ticker.ljust(4, "0")[:4]


def split_code(code):
    """SANT0H27 -> ("S", "ANT", "H27"). 미국 주식선물 코드가 아니면 None."""
    match = re.fullmatch(rf"([SX])([A-Z][A-Z0-9]{{3}})([{MONTHS}]\d{{1,2}})", code)
    return (match[1], match[2].rstrip("0"), match[3]) if match else None


def month_part(code, ticker):
    """SNVDAH27 -> H27. 앞 글자(S/X)와 티커를 뗀 나머지."""
    if code[:5] == product_code(code[:1], ticker):
        return code[5:]
    return code[1 + len(ticker):] if code[1:].startswith(ticker) else code[1:]


def month_order(part):
    """(연도, 월). 월물 형식이 아니면 None."""
    match = re.fullmatch(rf"([{MONTHS}])(\d{{1,2}})", part)
    if not match:
        return None
    return int(match[2]), MONTHS.index(match[1]) + 1


def month_label(part):
    order = month_order(part)
    if order is None:
        return part or "기본"
    year = f"20{order[0]}년" if order[0] > 9 else f"'{order[0]}년"
    return f"{year} {order[1]}월 ({part})"


def month_choices(mains, micros, ticker):
    """가까운 월물부터 [(표시 이름, 본주 코드, 마이크로 코드 또는 빈 값)]."""
    main = {month_part(c, ticker): c for c in mains}
    micro = {month_part(c, ticker): c for c in micros}
    parts = sorted({*main, *micro},
                   key=lambda p: (month_order(p) is None, month_order(p) or (), p))
    result = []
    for part in parts:
        note = ("" if part in main and part in micro
                else " - 마이크로 없음" if part in main else " - 본주 없음")
        result.append((month_label(part) + note, main.get(part, ""),
                       micro.get(part, "")))
    return result
