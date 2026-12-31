"""거래 내역, 그리고 거래마다 남기는 자산 기록과 증감률."""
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
    total: Decimal
    change: Decimal | None  # 직전 행 대비 증감액
    percent: Decimal | None
    cumulative: Decimal | None  # 첫 기록 대비 %


def percent(new, old):
    return (new - old) / old * 100 if old > 0 else None


class Store:
    """한 줄에 한 건씩 저장하는 기록. path가 없으면 저장하지 않는다 (연습 모드)."""

    kind = Trade

    def __init__(self, path=None):
        self.path, self.items = path, []
        numbers = [f.name for f in fields(self.kind) if f.type is Decimal]
        if path and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                raw = json.loads(line)
                raw.update({key: Decimal(raw[key]) for key in numbers})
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

    def by_trade(self, account):
        items = self.of(account)
        return _rows([(s.time.replace("T", " "), s.label, s.total) for s in items],
                     items)

    def by_day(self, account):
        """하루의 마지막 자산을 전날 마지막 자산과 비교한다. 첫날은 첫 기록과 비교한다."""
        items, days = self.of(account), {}
        for s in items:
            total, trades = days.get(s.day, (None, 0))
            days[s.day] = (s.total, trades + (not s.label.startswith("접속")))
        return _rows([(day, f"거래 {trades}건", total)
                      for day, (total, trades) in days.items()],
                     items, first_base=True)

    def since(self, account, days, now=None):
        """days일 전의 자산 대비 증감률. 그만큼 오래된 기록이 없으면 None."""
        items = self.of(account)
        if not items:
            return None
        if days is None:
            return percent(items[-1].total, items[0].total)
        limit = ((now or datetime.now()) - timedelta(days=days)).date().isoformat()
        old = [s for s in items if s.day <= limit]
        return percent(items[-1].total, old[-1].total) if old else None


def _rows(entries, items, first_base=False):
    rows, first = [], items[0].total if items else None
    previous = first if first_base else None
    for when, label, total in entries:
        rows.append(Row(
            when, label, total,
            None if previous is None else total - previous,
            None if previous is None else percent(total, previous),
            percent(total, first)))
        previous = total
    return rows
