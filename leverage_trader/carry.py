"""선물 가격에 들어 있는 연 이자 비용. 현물과 선물을 같은 시각의 실제 가격으로 비교한다.

주식: (선물 / 현물 - 1)을 만기까지 남은 날로 나눠 1년으로 환산한다.
국채: 선물 만기에 실제로 인도되는 국채 중 가장 유리한 것(최저가 인도 채권)을 재무부 가격으로
사서 인도할 때의 수익률(선물에 숨은 조달 금리)에서, 그 국채의 만기 수익률을 뺀다. 마이너스면
조달 비용보다 채권 이자가 많다는 뜻이다. 계좌 정보는 보내지 않는다.
"""
import html
import json
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from http.cookiejar import CookieJar
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

from contracts import month_order, product_code

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
FEDINVEST = "https://www.treasurydirect.gov/GA-FI/FedInvest/selectSecurityPriceDate"
SECURITIES = ("https://www.treasurydirect.gov/TA_WS/securities/search?format=json&type=Note"
              "&dateFieldName=maturityDate&startDate={}&endDate={}")
CURVE = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
         "?data=daily_treasury_yield_curve&field_tdr_date_value_month=")
FAILURES = (URLError, OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError)


@dataclass(frozen=True)
class Bond:
    symbol: str
    shortest: int  # 인도 가능한 잔존 만기(개월): shortest 이상 longest 미만
    longest: int
    original: int  # 발행 때 만기의 최대(년)
    tenor: int  # 가격을 다른 출처와 대조할 때 쓰는 만기(년)
    index: str  # 같은 만기의 Cboe 수익률 지수. 없으면 재무부 공시 금리와만 대조한다


# CME 규정(18, 19, 20, 21, 40장). 2년과 5년은 5년 3개월 이하로 발행된 국채만 인도할 수 있다.
BONDS = (Bond("ZT", 21, 25, 5, 2, ""), Bond("ZF", 50, 64, 5, 5, "%5EFVX"),
         Bond("ZN", 78, 96, 10, 10, "%5ETNX"), Bond("ZB", 180, 300, 30, 30, "%5ETYX"),
         Bond("UB", 300, 999, 30, 30, "%5ETYX"))
SHORT = ("ZT", "ZF")  # 전환계수를 1개월 단위로 구하고, 인도가 다음 달 초까지인 종목


@dataclass(frozen=True)
class Cost:
    spot: float
    future: float
    when: str
    days: int
    rate: float  # 연 %. 매수한 쪽이 내면 +, 받으면 -
    check: str  # 검증 결과. 화면에 나가는 글자라 내는 이자가 -
    ok: bool = True
    safe: float | None = None  # 국채: 단기금리로 구한 보수적인 값
    detail: str = ""  # 비교한 현물 국채. spot은 선물 기준(전환계수)으로 환산한 값


def http(url, data=None, opener=None):
    request = Request(url, data, {"User-Agent": "Mozilla/5.0"})
    with (opener or build_opener()).open(request, timeout=20) as response:
        return response.read().decode("utf-8", "replace")


def chart(symbol, query, kind):
    """야후 시세. 선물을 현물로(또는 반대로) 잘못 받지 않게 상품 종류를 확인한다."""
    found = json.loads(http(f"{YAHOO}{symbol}?{query}"))["chart"]["result"][0]
    if found["meta"]["instrumentType"] != kind:
        raise ValueError(f"{symbol}은 {kind}가 아니다")
    closes = found.get("indicators", {}).get("quote", [{}])[0].get("close", [])
    return found["meta"], {t: c for t, c in zip(found.get("timestamp", []), closes) if c}


# ---------- 주식 ----------
def expiry(part):
    """월물의 만기: 셋째 금요일 오후 4시(뉴욕, 여름 시간 차이 1시간은 무시)."""
    year, month = month_order(part)
    first = date(2000 + year, month, 1)
    day = first + timedelta((4 - first.weekday()) % 7 + 14)
    return datetime(day.year, day.month, day.day, 21, tzinfo=timezone.utc).timestamp()


def annual(future, spot, at, part):
    days = (expiry(part) - at) / 86400
    if days < 3 or spot <= 0:
        raise ValueError("만기가 너무 가깝다")
    return (future / spot - 1) * 36500 / days


def compare_stock(part, meta, bars, futures):
    """선물이 체결된 바로 그 1분의 현물 가격과 비교한다. futures는 본주와 마이크로의 meta."""
    found = []
    for name, future in futures:
        at, price = future["regularMarketTime"], future["regularMarketPrice"]
        spot = bars.get(at // 60 * 60)
        if spot:
            found.append((name, at, price, spot, annual(price, spot, at, part)))
    if not found:
        return None
    _, at, price, spot, _ = max(found, key=lambda f: f[1])
    rates = [f[4] for f in found]
    check = " / ".join(f"{f[0]} {-f[4]:+.1f}%" for f in found)
    good = len(rates) == 2 and abs(rates[0] - rates[1]) <= 1.5 and all(-3 < r < 15 for r in rates)
    when = datetime.fromtimestamp(at).strftime("%m-%d %H:%M")
    return Cost(spot, price, when, round((expiry(part) - at) / 86400), sum(rates) / len(rates),
                check + ("" if good else " (참고만)"), good)


def fetch_stock(ticker, part):
    """(이자 비용 또는 None, (현물 현재가, 체결 시각)). 현물도 못 받으면 None."""
    try:
        meta, bars = chart(ticker, "range=5d&interval=1m&includePrePost=true", "EQUITY")
    except FAILURES:
        return None
    futures = []
    for prefix, name in (("S", "본주"), ("X", "마이크로")):
        try:
            futures.append((name, chart(f"{product_code(prefix, ticker)}{part}.CME",
                                        "range=1d&interval=1d", "FUTURE")[0]))
        except FAILURES:
            continue
    try:
        cost = compare_stock(part, meta, bars, futures)
    except FAILURES:
        cost = None
    return cost, (meta["regularMarketPrice"], meta["regularMarketTime"])


def live_stock(cost, spot, quotes, now, part):
    """키움 실시간 호가의 중간값과 지금 현물가로 계산한다. 두 시각이 10초 넘게 어긋나면 cost 그대로."""
    price, at = spot
    if not quotes or abs(now - at) > 10:
        return cost
    try:
        rates = [annual(float(bid + ask) / 2, price, now, part) for _, (bid, ask) in quotes]
    except ValueError:
        return cost
    rate = sum(rates) / len(rates)
    check = " / ".join(f"{name} {-r:+.1f}%" for (name, _), r in zip(quotes, rates))
    good = all(-3 < r < 15 for r in rates) and max(rates) - min(rates) <= 1.5
    if cost:  # 다른 출처(야후 선물 체결가)로 구한 값과 대조
        check += f" / 다른 출처 {-cost.rate:+.1f}%"
        good = good and abs(cost.rate - rate) <= 1.5
    bid, ask = quotes[0][1]
    return Cost(price, float(bid + ask) / 2, "실시간", round((expiry(part) - now) / 86400), rate,
                check + ("" if good else " (참고만)"), good)


# ---------- 국채 ----------
def add_months(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def coupon_dates(maturity, on):
    """(직전 이자일, 다음 이자일)."""
    months = 0
    while add_months(maturity, months) > on:
        months -= 6
    dates = add_months(maturity, months), add_months(maturity, months + 6)
    if (maturity + timedelta(1)).day == 1:  # 월말 만기 국채는 이자도 월말에 준다
        dates = tuple(add_months(d.replace(day=1), 1) - timedelta(1) for d in dates)
    return dates


def accrued(coupon, maturity, on):
    last, following = coupon_dates(maturity, on)
    return coupon * 50 * (on - last).days / (following - last).days


def bond_yield(coupon, maturity, price, on):
    """만기 수익률(연 %, 반년 복리)."""
    last, following = coupon_dates(maturity, on)
    part = (following - on).days / (following - last).days
    count = round(((maturity.year - following.year) * 12 + maturity.month - following.month) / 6)
    full, low, high = price + accrued(coupon, maturity, on), 0.0, 0.3
    for _ in range(50):
        middle = (low + high) / 2
        v = 1 / (1 + middle / 2)
        value = sum(coupon * 50 * v ** (part + i) for i in range(count + 1))
        low, high = ((middle, high) if value + 100 * v ** (part + count) > full
                     else (low, middle))
    return low * 100


def conversion_factor(coupon, maturity, first, monthly=False):
    """CME 전환계수: 인도월 첫날 기준 6% 수익률이 되는 가격(1달러당)."""
    months = (maturity.year - first.year) * 12 + maturity.month - first.month
    years, rest = divmod(months, 12)
    rest = rest if monthly else rest // 3 * 3
    v = rest if rest < 7 else rest - 6
    a, b = 1.03 ** (-v / 6), coupon / 2 * (6 - v) / 6
    c = 1.03 ** -(2 * years + (rest >= 7))
    return round(a * (coupon / 2 + c + coupon / 0.06 * (1 - c)) - b, 4)


def delivery_month(on):
    """거래가 몰리는 분기 월물의 첫날. 인도월이 열흘 안으로 다가오면 다음 분기로 넘어간다."""
    first = date(on.year, on.month, 1)
    while first.month % 3 or (first - on).days < 10:
        first = add_months(first, 1)
    return first


def cheapest(bonds, future, first, on, shortest, longest, monthly=False):
    """(숨은 조달 금리 %, 쿠폰, 만기, 현물가, 만기 수익률 %, 남은 날) 중 조달 금리가 가장 높은 채권."""
    settle = on + timedelta(1)
    while settle.weekday() > 4:
        settle += timedelta(1)
    last = add_months(first, 1) - timedelta(1)
    while last.weekday() > 4:
        last -= timedelta(1)
    for _ in range(3 if monthly else 0):  # 셋째 영업일
        last += timedelta(1)
        while last.weekday() > 4:
            last += timedelta(1)
    days, best = (last - settle).days, None
    for coupon, maturity, price in bonds:
        months = (maturity.year - first.year) * 12 + maturity.month - first.month
        if not shortest <= months < longest:
            continue
        paid = price + accrued(coupon, maturity, settle)
        gain = (future * conversion_factor(coupon, maturity, first, monthly)
                + accrued(coupon, maturity, last) - paid)
        money = paid * days / 365
        payday = coupon_dates(maturity, settle)[1]
        if payday <= last:  # 보유 중에 받는 이자
            gain += coupon * 50
            money -= coupon * 50 * (last - payday).days / 365
        found = (gain / money * 100, coupon, maturity, price,
                 bond_yield(coupon, maturity, price, settle), days)
        best = max(best or found, found)
    if best is None:
        raise ValueError("인도 가능한 국채가 없다")
    return best


def parse_prices(page):
    """재무부 FedInvest 표에서 [(쿠폰, 만기, 마감가, CUSIP)]. 마감가가 아직 없는 날은 빈 목록."""
    found = []
    for row in re.findall(r"<tr.*?</tr>", page, re.S):
        cells = [html.unescape(re.sub("<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        if len(cells) == 8 and cells[1] in ("MARKET BASED BOND", "MARKET BASED NOTE") and float(cells[7]) > 0:
            month, day, year = map(int, cells[3].split("/"))
            found.append((float(cells[2].rstrip("%")) / 100, date(year, month, day),
                          float(cells[7]), cells[0]))
    return found


def treasury_prices(on):
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    token = re.search(r'name="_csrf" value="([^"]+)"', http(FEDINVEST, opener=opener))[1]
    page = http(FEDINVEST, urlencode({"priceDate": on.isoformat(), "submit": "Show Prices",
                                      "_csrf": token}).encode(), opener)
    if f"Prices For: {on:%B} {on.day}, {on.year}" not in page:
        raise ValueError("다른 날짜의 가격")
    return parse_prices(page)


def treasury_curve(on):
    """{날짜: {0: 3개월 금리, 2: 2년, 5: 5년, 10: 10년, 30: 30년}}."""
    found = {}
    for month in (on, add_months(on.replace(day=1), -1)):
        for entry in http(CURVE + f"{month:%Y%m}").split("<entry>")[1:]:
            day = re.search(r"NEW_DATE[^>]*>(\d{4}-\d\d-\d\d)", entry)
            rates = {years: re.search(rf"<d:{key}[^>]*>([\d.]+)<", entry) for years, key in (
                (0, "BC_3MONTH"), (2, "BC_2YEAR"), (5, "BC_5YEAR"), (10, "BC_10YEAR"),
                (30, "BC_30YEAR"))}
            if day and all(rates.values()):
                found[day[1]] = {years: float(r[1]) for years, r in rates.items()}
    return found


def daily(symbol, kind):
    meta, bars = chart(symbol, "range=1mo&interval=1d", kind)
    return {datetime.fromtimestamp(t + meta["gmtoffset"], timezone.utc).date().isoformat(): c
            for t, c in bars.items()}


def original_terms(first):
    """{CUSIP: 발행 때 만기(년)}. 2년물과 5년물에 섞인 옛 7년, 10년 국채를 가려낸다."""
    found = {}
    for months, span in ((21, 4), (50, 14)):
        start = add_months(first, months)
        url = SECURITIES.format(*(f"{d:%m/%d/%Y}" for d in (start, add_months(start, span))))
        for note in json.loads(http(url)):
            found[note["cusip"]] = int(note["originalSecurityTerm"].split("-")[0])
    return found


def bond_day(bond, prices, on, checks, bill, future, first, terms):
    """하루치 계산. 같은 만기의 수익률이 다른 출처와 0.05%p 안으로 맞지 않으면 버린다."""
    target = add_months(on, bond.tenor * 12)
    kept = [p for p in prices if bond.symbol not in SHORT or terms.get(p[3], 99) <= bond.original]
    coupon, maturity, price, _ = min(kept, key=lambda p: abs((p[1] - target).days))
    checks = [bond_yield(coupon, maturity, price, on + timedelta(1)), *checks]
    if max(checks) - min(checks) > 0.05:
        raise ValueError("출처마다 채권 가격이 다르다")
    monthly = bond.symbol in SHORT
    repo, coupon, maturity, price, ytm, days = cheapest(
        [p[:3] for p in kept], future, first, on, bond.shortest, bond.longest, monthly)
    return {"rate": repo - ytm, "safe": bill - ytm, "price": price, "future": future,
            "days": days, "coupon": coupon * 100, "maturity": maturity.isoformat(),
            "factor": conversion_factor(coupon, maturity, first, monthly), "check": checks}


def fetch_bonds(cache, today=None):
    """최근 5거래일을 계산해 {날짜: {"first", 종목: 결과}}로 돌려준다. 계산한 날은 다시 받지 않는다."""
    today = today or date.today()
    first = delivery_month(today)
    part = f"{'FGHJKMNQUVXZ'[first.month - 1]}{first.year % 100:02d}"
    try:
        futures = {b.symbol: daily(f"{b.symbol}{part}.CBT", "FUTURE") for b in BONDS}
        indexes = {name: daily(name, "INDEX") for name in {b.index for b in BONDS if b.index}}
        curve = treasury_curve(today)
    except FAILURES:
        return cache
    kept, terms = {}, None
    for day in sorted(set(curve) & set.intersection(
            *map(set, futures.values()), *map(set, indexes.values())), reverse=True)[:8]:
        old = cache.get(day, {})
        if old.get("first") == first.isoformat() and all(b.symbol in old for b in BONDS):
            kept[day] = old
        else:
            try:
                on = date.fromisoformat(day)
                prices = treasury_prices(on)
                if not prices:
                    continue
                terms = terms or original_terms(first)
            except FAILURES:
                continue
            result = {"first": first.isoformat()}
            for bond in BONDS:
                checks = [indexes[bond.index][day]] if bond.index else []
                try:
                    result[bond.symbol] = bond_day(
                        bond, prices, on, [*checks, curve[day][bond.tenor]], curve[day][0],
                        futures[bond.symbol][day], first, terms)
                except FAILURES:
                    continue
            kept[day] = result
        if len(kept) == 5:
            break
    return kept or cache


def bond_cost(symbol, days):
    """최근 거래일들의 평균. 하루 값은 마감 시각 차이로 흔들려 그대로 쓰지 않는다."""
    found = {day: values[symbol] for day, values in days.items()
             if isinstance(values.get(symbol), dict)}
    if not found:
        return None
    latest = max(found)
    last, rates = found[latest], [d["rate"] for d in found.values()]
    rate, safe = sum(rates) / len(rates), last["safe"]
    good = len(rates) >= 3 and abs(rate - safe) <= 1.5
    # 인도할 국채를 고를 권리가 매도자에게 있어 실제 가격 비교는 이자가 더 유리해 보인다.
    check = (f"국채 수익률 {len(last['check'])}곳 {' / '.join(f'{c:.2f}' for c in last['check'])}% 일치"
             + ("" if good else " (참고만)"))
    return Cost(last["price"] / last["factor"], last["future"], f"{latest[5:]} 마감", last["days"],
                rate, check, good, safe,
                f"{last['coupon']:g}% {last['maturity'][:4]}년 {int(last['maturity'][5:7])}월 만기, "
                f"실제 ${last['price']:.2f}")
