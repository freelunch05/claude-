"""레버리지 조절 및 거래비용 계산 (GUI/증권사와 무관한 순수 계산)."""
from dataclasses import dataclass
from decimal import Decimal

BUY, SELL = "매수", "매도"


def opposite(side):
    return SELL if side == BUY else BUY


def leverage_of(base, hedge_ratio):
    """hedge_ratio: 본주 대비 반대 방향 마이크로의 비율 (0.3 = 본주 1에 마이크로 3)."""
    return base * (1 - hedge_ratio) / (1 + hedge_ratio)


@dataclass(frozen=True)
class Plan:
    """본주 선물 main_qty 계약 + 반대 방향 마이크로 micro_qty 계약."""

    side: str  # 본주 방향
    main_qty: int
    micro_qty: int
    price: Decimal  # 두 주문에 똑같이 쓰는 지정가
    base_leverage: Decimal
    main_fee: Decimal  # 계약당 편도 수수료($)
    micro_fee: Decimal
    bid: Decimal | None = None
    ask: Decimal | None = None
    tick_size: Decimal = Decimal("0.01")
    main_tick_value: Decimal = Decimal("1")
    micro_tick_value: Decimal = Decimal("0.1")

    def errors(self):
        found = []
        if self.main_qty < 1:
            found.append("본주 계약 수는 1 이상이어야 합니다.")
        if self.micro_qty < 0:
            found.append("마이크로 계약 수는 0 이상이어야 합니다.")
        if self.price <= 0:
            found.append("주문 가격을 입력하세요.")
        elif self.price % self.tick_size:
            found.append(f"주문 가격이 호가 단위({self.tick_size})에 맞지 않습니다.")
        if self.main_qty >= 1 and self.hedge_ratio >= 1:
            found.append("마이크로가 본주를 전부 상쇄하거나 방향을 뒤집습니다.")
        return found

    @property
    def hedge_ratio(self):
        return (self.micro_tick_value * self.micro_qty) / (
            self.main_tick_value * self.main_qty
        )

    @property
    def leverage(self):
        """순 익스포저 / 전체 증거금(본주 + 마이크로, 상계 없음).

        5배, 본주 1 / 마이크로 3 -> 5 x 0.7 / 1.3 = 2.69배.
        """
        return leverage_of(self.base_leverage, self.hedge_ratio)

    @property
    def net_tick_value(self):
        return (
            self.main_tick_value * self.main_qty
            - self.micro_tick_value * self.micro_qty
        )

    def _notional(self, tick_value, qty):
        return self.price / self.tick_size * tick_value * qty

    @property
    def main_exposure(self):
        return self._notional(self.main_tick_value, self.main_qty)

    @property
    def micro_exposure(self):
        return self._notional(self.micro_tick_value, self.micro_qty)

    @property
    def net_exposure(self):
        return self.main_exposure - self.micro_exposure

    @property
    def net_shares(self):
        return self.net_tick_value / self.tick_size

    @property
    def margin(self):
        """두 다리의 증거금 합계 추정치 (기본 레버리지에서 역산, 상계 없음)."""
        return (self.main_exposure + self.micro_exposure) / self.base_leverage

    @property
    def fees(self):
        """왕복 수수료 = 편도 수수료 x 2 (본주 + 마이크로)."""
        return 2 * (self.main_fee * self.main_qty + self.micro_fee * self.micro_qty)

    @property
    def spread_cost(self):
        """진입과 청산을 모두 상대호가로 체결할 때 내는 스프레드. 시세가 없으면 None."""
        if self.bid is None or self.ask is None or self.ask < self.bid:
            return None
        gross = (
            self.main_tick_value * self.main_qty
            + self.micro_tick_value * self.micro_qty
        )
        return (self.ask - self.bid) / self.tick_size * gross

    @property
    def total_cost(self):
        return None if self.spread_cost is None else self.fees + self.spread_cost

    @property
    def breakeven_ticks(self):
        """거래비용을 회수하려면 유리하게 움직여야 하는 틱 수."""
        if self.total_cost is None or self.net_tick_value <= 0:
            return None
        return self.total_cost / self.net_tick_value


@dataclass(frozen=True)
class Position:
    """한 종목의 본주 + 마이크로 묶음 잔고. 계약 수는 매수 +, 매도 -."""

    main: int
    micro: int
    base_leverage: Decimal
    main_fee: Decimal
    micro_fee: Decimal
    bid: Decimal
    ask: Decimal

    @property
    def shares(self):
        return self.main * 100 + self.micro * 10

    @property
    def _gross_shares(self):
        return abs(self.main) * 100 + abs(self.micro) * 10

    @property
    def side(self):
        return BUY if self.shares > 0 else SELL if self.shares < 0 else "중립"

    @property
    def exposure(self):
        return self.shares * (self.bid + self.ask) / 2

    @property
    def leverage(self):
        """순 익스포저 / 전체 증거금(본주 + 마이크로)."""
        return self.base_leverage * abs(self.shares) / self._gross_shares

    @property
    def total_cost(self):
        fees = 2 * (self.main_fee * abs(self.main) + self.micro_fee * abs(self.micro))
        return fees + (self.ask - self.bid) * self._gross_shares
