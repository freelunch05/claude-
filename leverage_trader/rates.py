"""원/달러 환율 자동 조회. 키 없이 쓰는 공개 환율(하루 한 번 갱신)이며 계좌 정보는 보내지 않는다."""
import json
from decimal import Decimal
from urllib.request import Request, urlopen

SOURCES = (
    # (표시할 출처, 주소, 기준일 항목). 첫 서비스는 출처 링크 표시가 이용 조건이다.
    ('<a href="https://www.exchangerate-api.com" style="color:#8fb4ff">'
     "Rates By Exchange Rate API</a>", "https://open.er-api.com/v6/latest/USD",
     "time_last_update_utc"),
    ("유럽중앙은행(Frankfurter)",
     "https://api.frankfurter.dev/v1/latest?base=USD&symbols=KRW", "date"),
)


def parse_rate(raw, date_key):
    data = json.loads(raw, parse_float=Decimal, parse_int=Decimal)
    rate = Decimal(data["rates"]["KRW"]).quantize(Decimal("0.01"))
    if not 500 < rate < 5000:
        raise ValueError(f"이상한 환율 {rate}")
    return rate, str(data.get(date_key, ""))[:16]


def fetch_rate():
    """(환율, 기준일, 출처). 모두 실패하면 None."""
    for name, url, date_key in SOURCES:
        try:
            request = Request(url, headers={"User-Agent": "leverage-trader/1.0"})
            with urlopen(request, timeout=8) as response:
                return (*parse_rate(response.read(), date_key), name)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
            continue
    return None
