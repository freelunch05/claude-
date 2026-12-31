"""종목별로 진입할 때 실제로 들어간 증거금.

키움은 계좌 전체 증거금만 알려주므로, 주문 직전과 체결 직후의 차이를 그 종목 몫으로 저장한다.
"""
import json
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Before:
    """주문 직전 상태."""

    key: tuple  # (티커, 월물)
    total: Decimal | None  # 계좌 전체 증거금
    position: object  # Position 또는 None
    margin: Decimal | None  # 이미 저장돼 있던 증거금


def quantities(position):
    return [position.main.qty, position.micro.qty]


class EntryMargins:
    def __init__(self, raw="{}"):
        self.items = json.loads(raw or "{}")  # "NVDA H27" -> [증거금, 본주 수량, 마이크로 수량]

    def dump(self):
        return json.dumps(self.items)

    def get(self, key, position):
        """저장된 증거금. 그 뒤 다른 곳에서 수량이 바뀌었으면 쓰지 않는다."""
        margin, *held = self.items.get(" ".join(key), (None, 0, 0))
        return Decimal(margin) if margin and held == quantities(position) else None

    def before(self, key, total, position):
        return Before(key, total, position, self.get(key, position) if position else None)

    def settle(self, before, total, position):
        """체결 뒤의 계좌 증거금으로 저장값을 고친다. 아직 반영 전으로 보이면 False."""
        name, old = " ".join(before.key), before.position
        if position is None:
            self.items.pop(name, None)
            return True
        if old and before.margin is None:  # 원래 있던 몫을 몰라 합계도 알 수 없다
            self.items.pop(name, None)
            return True
        was = old.estimated_margin if old else Decimal(0)
        added = position.estimated_margin - was
        if added <= 0:  # 일부 청산: 남은 비율만큼
            margin = before.margin * position.estimated_margin / was
        else:
            if before.total is None or total is None:
                return False
            change = total - before.total
            if not Decimal("0.3") <= change / added <= Decimal("1.5"):
                return False
            margin = (before.margin or Decimal(0)) + change
        self.items[name] = [str(margin), *quantities(position)]
        return True
