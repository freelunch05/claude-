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
CURVE = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
         "?data=daily_treasury_yield_curve&field_tdr_date_value_month=")
FAILURES = (URLError, OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError)


@dataclass(frozen=True)
class Bond:
    name: str
    symbol: str
    shortest: int  # 인도 가능한 잔존 만기(개월): shortest 이상 longest 미만
    longest: int
    margin: int  # 1계약 유지증거금($). 2026년 12월 웹 검색에 나온 공개값


# CME 규정: 30년 국채선물은 잔존 15~25년, 울트라는 25년 이상. 계약 금액은 가격 x 1000달러.
BONDS = (Bond("미국채 30년", "ZB", 180, 300, 3700), Bond("미국채 울트라", "UB", 300, 999, 5150))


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
    return add_months(maturity, months), add_months(maturity, months + 6)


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


def conversion_factor(coupon, maturity, first):
    """CME 전환계수: 인도월 첫날 기준 6% 수익률이 되는 가격(1달러당)."""
    months = (maturity.year - first.year) * 12 + maturity.month - first.month
    years, rest = divmod(months, 12)
    rest = rest // 3 * 3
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


def cheapest(bonds, future, first, on, shortest, longest):
    """(숨은 조달 금리 %, 쿠폰, 만기, 현물가, 만기 수익률 %, 남은 날) 중 조달 금리가 가장 높은 채권."""
    settle = on + timedelta(1)
    while settle.weekday() > 4:
        settle += timedelta(1)
    last = add_months(first, 1) - timedelta(1)
    while last.weekday() > 4:
        last -= timedelta(1)
    days, best = (last - settle).days, None
    for coupon, maturity, price in bonds:
        months = (maturity.year - first.year) * 12 + maturity.month - first.month
        if not shortest <= months < longest:
            continue
        paid = price + accrued(coupon, maturity, settle)
        gain = (future * conversion_factor(coupon, maturity, first)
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
    """재무부 FedInvest 표에서 [(쿠폰, 만기, 마감가)]. 마감가가 아직 없는 날은 빈 목록."""
    found = []
    for row in re.findall(r"<tr.*?</tr>", page, re.S):
        cells = [html.unescape(re.sub("<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        if len(cells) == 8 and cells[1] == "MARKET BASED BOND" and float(cells[7]) > 0:
            month, day, year = map(int, cells[3].split("/"))
            found.append((float(cells[2].rstrip("%")) / 100, date(year, month, day),
                          float(cells[7])))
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
    """{날짜: (3개월 금리, 30년 금리)}."""
    found = {}
    for month in (on, add_months(on.replace(day=1), -1)):
        for entry in http(CURVE + f"{month:%Y%m}").split("<entry>")[1:]:
            day = re.search(r"NEW_DATE[^>]*>(\d{4}-\d\d-\d\d)", entry)
            rates = [re.search(rf"<d:{key}[^>]*>([\d.]+)<", entry)
                     for key in ("BC_3MONTH", "BC_30YEAR")]
            if day and all(rates):
                found[day[1]] = tuple(float(r[1]) for r in rates)
    return found


def daily(symbol, kind):
    meta, bars = chart(symbol, "range=1mo&interval=1d", kind)
    return {datetime.fromtimestamp(t + meta["gmtoffset"], timezone.utc).date().isoformat(): c
            for t, c in bars.items()}


def bond_day(bonds, on, cboe, curve, futures, first):
    """하루치 계산. 30년물 수익률이 출처 세 곳에서 0.05%p 안으로 맞지 않으면 버린다."""
    coupon, maturity, price = max(bonds, key=lambda b: b[1])
    own = bond_yield(coupon, maturity, price, on + timedelta(1))
    if max(own, cboe, curve[1]) - min(own, cboe, curve[1]) > 0.05:
        raise ValueError("출처마다 채권 가격이 다르다")
    result = {"check": [own, cboe, curve[1]], "bill": curve[0], "first": first.isoformat()}
    for bond in BONDS:
        repo, coupon, maturity, price, ytm, days = cheapest(
            bonds, futures[bond.symbol], first, on, bond.shortest, bond.longest)
        result[bond.symbol] = [repo - ytm, price, futures[bond.symbol], days, coupon * 100,
                               maturity.isoformat(), repo, ytm,
                               conversion_factor(coupon, maturity, first)]
    return result


def fetch_bonds(cache, today=None):
    """최근 5거래일을 계산해 {날짜: 결과}로 돌려준다. 이미 계산한 날은 다시 받지 않는다."""
    today = today or date.today()
    first = delivery_month(today)
    part = f"{'FGHJKMNQUVXZ'[first.month - 1]}{first.year % 100:02d}"
    try:
        futures = {b.symbol: daily(f"{b.symbol}{part}.CBT", "FUTURE") for b in BONDS}
        cboe, curve = daily("%5ETYX", "INDEX"), treasury_curve(today)
    except FAILURES:
        return cache
    kept = {}
    for day in sorted(set(cboe) & set(curve) & set.intersection(*map(set, futures.values())),
                      reverse=True)[:8]:
        if cache.get(day, {}).get("first") == first.isoformat():
            kept[day] = cache[day]
        else:
            try:
                on = date.fromisoformat(day)
                bonds = treasury_prices(on)
                if bonds:
                    kept[day] = bond_day(bonds, on, cboe[day], curve[day],
                                         {s: f[day] for s, f in futures.items()}, first)
            except FAILURES:
                continue
        if len(kept) == 5:
            break
    return kept or cache


def bond_cost(bond, days):
    """최근 거래일들의 평균. 하루 값은 마감 시각 차이로 흔들려 그대로 쓰지 않는다."""
    if not days:
        return None
    latest = max(days)
    rates = [d[bond.symbol][0] for d in days.values()]
    # 인도할 국채를 고를 권리가 매도자에게 있어 실제 가격 비교는 이자가 더 유리해 보인다.
    _, price, future, left, coupon, maturity, _, _, factor = days[latest][bond.symbol]
    rate, simple = sum(rates) / len(rates), days[latest]["bill"] - days[latest]["check"][0]
    good = len(rates) >= 3 and abs(rate - simple) <= 1.5
    check = (f"국채 수익률 3곳 {' / '.join(f'{c:.2f}' for c in days[latest]['check'])}% 일치"
             + ("" if good else " (참고만)"))
    return Cost(price / factor, future, f"{latest[5:]} 마감", left, rate, check, good, simple,
                f"{coupon:g}% {maturity[:4]}년 {int(maturity[5:7])}월 만기, 실제 ${price:.2f}")
