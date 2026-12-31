"""거래 내역, 그리고 거래마다 남기는 손익 기록. 입출금은 손익에 넣지 않는다."""
import json
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal


@dataclass(frozen=True)
class Snapshot:
    time: str  # PC 현지 시각, ISO 형식
    account: str
    label: str
    krw: Decimal
    usd: Decimal
    rate: Decimal  # 원/달러
    opened: Decimal = Decimal(0)  # 이 거래로 새로 넣은 증거금($). 0이면 없음 또는 모름
    closed: Decimal = Decimal(0)  # 이 거래로 청산한 몫의 증거금($)
    exact: bool = True  # 증거금이 키움 실제 값인지 (아니면 "약")
    profit: Decimal = Decimal("NaN")  # 실현손익 - 수수료($). 예전 기록에는 없다

    @property
    def is_trade(self):
        return not self.label.startswith("접속")

    @property
    def total(self):
        return self.krw + self.usd * self.rate

    @property
    def day(self):
        return self.time[:10]


@dataclass(frozen=True)
class Trade:
    time: str
    account: str
    ticker: str
    main: int  # 체결 계약 수. 매수 +, 매도 -
    micro: int
    price: Decimal  # 주문 가격(지정가)
    fee: Decimal  # 편도 합계($)
    kiwoom_fee: str = ""  # 키움이 통보한 값. 비어 있으면 fee는 설정값 기준


@dataclass(frozen=True)
class Row:
    when: str
    label: str
    margin: Decimal | None  # 거래에 넣었던 증거금($)
    exact: bool
    profit: Decimal  # 손익($)
    percent: Decimal | None  # 증거금 대비 %
    cumulative: Decimal  # 첫 거래부터 쌓인 손익($)
    count: str = ""  # 날짜별 보기의 거래 건수


class Store:
    """한 줄에 한 건씩 저장하는 기록. path가 없으면 저장하지 않는다 (연습 모드)."""

    kind = Trade

    def __init__(self, path=None):
        self.path, self.items = path, []
        numbers = [f.name for f in fields(self.kind) if f.type is Decimal]
        if path and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                raw = json.loads(line)
                raw.update({key: Decimal(raw[key]) for key in numbers if key in raw})
                self.items.append(self.kind(**raw))

    def add(self, item):
        self.items.append(item)
        if self.path:
            with self.path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(asdict(item), default=str,
                                      ensure_ascii=False) + "\n")

    def of(self, account):
        return [s for s in self.items if s.account == account]


class History(Store):
    kind = Snapshot

    def trades(self, account):
        """[(기록, 손익$)]. 손익이 없는 예전 기록은 계좌 금액 차이로 대신한다."""
        items, found = self.of(account), []
        for i, s in enumerate(items):
            if not s.is_trade:
                continue
            profit = s.profit
            if profit.is_nan():
                old = items[i - 1] if i else s
                profit = s.usd - old.usd + (s.krw - old.krw) / s.rate
            found.append((s, profit))
        return found

    def by_trade(self, account):
        return _rows([(s.time.replace("T", " "), s.label, s.opened + s.closed, s.exact,
                       profit, "") for s, profit in self.trades(account)])

    def by_day(self, account):
        """하루 거래를 한 줄로 묶는다."""
        days = {}
        for s, profit in self.trades(account):
            days.setdefault(s.day, []).append((s, profit))
        entries = []
        for day, pairs in days.items():
            items = [s for s, _ in pairs]
            # 같은 증거금을 진입과 청산에서 두 번 세지 않는다.
            margin = max(sum(s.opened for s in items), sum(s.closed for s in items))
            if any(not s.opened + s.closed for s in items):
                margin = 0  # 증거금을 모르는 예전 기록이 섞이면 비율이 틀린다
            entries.append((day, ", ".join(s.label for s in items), margin,
                            all(s.exact for s in items), sum(p for _, p in pairs),
                            f"거래 {len(pairs)}건"))
        return _rows(entries)

    def since(self, account, days, now=None):
        """오늘을 포함한 최근 days일의 손익($). None이면 전체."""
        first = "" if days is None else (
            (now or datetime.now()) - timedelta(days=days - 1)).date().isoformat()
        return sum((p for s, p in self.trades(account) if s.day >= first), Decimal(0))


def _rows(entries):
    rows, total = [], Decimal(0)
    for when, label, margin, exact, profit, count in entries:
        total += profit
        rows.append(Row(when, label, margin or None, exact, profit,
                        profit / margin * 100 if margin else None, total, count))
    return rows
