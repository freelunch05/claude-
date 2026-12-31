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
    opened: Decimal = Decimal(0)  # 이 거래로 새로 넣은 증거금($). 0이면 없음 또는 모름
    closed: Decimal = Decimal(0)  # 이 거래로 청산한 몫의 증거금($)
    exact: bool = True  # 증거금이 키움 실제 값인지 (아니면 "약")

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
    total: Decimal  # 그래프용 총 자산(원)
    margin: Decimal | None  # 거래에 넣었던 증거금($)
    exact: bool
    change: Decimal | None  # 증감액($). 환율 변동은 뺀다
    percent: Decimal | None  # 증거금 대비 %
    cumulative: Decimal | None  # 첫 기록 대비 총 자산 %
    count: str = ""  # 날짜별 보기의 거래 건수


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

    def by_trade(self, account):
        items = self.of(account)
        return [_row(s.time.replace("T", " "), s.label, s, items[0],
                     s.opened + s.closed, s.exact, change)
                for s, change in zip(items, _changes(items))]

    def by_day(self, account):
        """하루 거래를 한 줄로 묶는다. 거래한 날의 증감에는 입출금을 넣지 않는다."""
        items, days = self.of(account), {}
        for s, change in zip(items, _changes(items)):
            days.setdefault(s.day, []).append((s, change))
        rows = []
        for day, pairs in days.items():
            trades = [(s, c) for s, c in pairs if s.is_trade]
            changes = [c for _, c in trades or pairs if c is not None]
            # 같은 증거금을 진입과 청산에서 두 번 세지 않는다.
            margin = max(sum(s.opened for s, _ in trades), sum(s.closed for s, _ in trades))
            if any(not s.opened + s.closed for s, _ in trades):
                margin = 0  # 증거금을 모르는 예전 기록이 섞이면 비율이 틀린다
            rows.append(_row(day, ", ".join(s.label for s, _ in trades), pairs[-1][0],
                             items[0], margin, all(s.exact for s, _ in trades),
                             sum(changes) if changes else None, f"거래 {len(trades)}건"))
        return rows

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


def _changes(items):
    """직전 기록 대비 달러 증감. 환율 변동이 거래 손익으로 보이지 않게 환산은 지금 환율로 한다."""
    return [None] * bool(items) + [
        s.usd - p.usd + (s.krw - p.krw) / s.rate for p, s in zip(items, items[1:])]


def _row(when, label, last, first, margin, exact, change, count=""):
    return Row(when, label, last.total, margin or None, exact, change,
               change / margin * 100 if margin and change is not None else None,
               percent(last.total, first.total), count)
