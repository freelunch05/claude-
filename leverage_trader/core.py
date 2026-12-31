"""레버리지 조절 및 거래비용 계산 (GUI/증권사와 무관한 순수 계산)."""
from dataclasses import dataclass, replace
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
class Leg:
    """한 종목코드의 순보유. qty는 매수 +, 매도 -."""

    shares: int  # 1계약당 주식 수 (본주 100, 마이크로 10)
    qty: int = 0
    average: Decimal = Decimal(0)

    def fill(self, signed, price):
        """체결을 반영한 (새 Leg, 실현손익$)."""
        new, average, realized = self.qty + signed, self.average, Decimal(0)
        if self.qty * signed < 0:
            closing = min(abs(self.qty), abs(signed))
            direction = 1 if self.qty > 0 else -1
            realized = (price - average) * closing * self.shares * direction
            if abs(signed) > abs(self.qty):
                average = price
        elif new:
            average = (average * abs(self.qty) + price * abs(signed)) / abs(new)
        return Leg(self.shares, new, average if new else Decimal(0)), realized

    @property
    def notional(self):
        return abs(self.qty) * self.shares * self.average

    def profit(self, mark):
        """현재가 기준 손익$. 스프레드와 수수료는 거래비용이라 넣지 않는다."""
        if not self.qty:
            return Decimal(0)
        if mark is None:
            return None
        return (mark - self.average) * self.qty * self.shares


def mark_price(last, quote):
    """평가에 쓸 현재가. 체결이 뜸해 오래된 값이면 지금 호가 범위 안으로 맞춘다."""
    if not quote:
        return last
    bid, ask = quote
    return (bid + ask) / 2 if last is None else min(max(last, bid), ask)


@dataclass(frozen=True)
class Position:
    """한 종목의 본주 + 마이크로 묶음 잔고."""

    main: Leg
    micro: Leg
    base_leverage: Decimal
    main_mark: Decimal | None
    micro_mark: Decimal | None
    real_margin: Decimal | None = None  # 키움 조회값. 없으면 계산값을 쓴다
    shared: bool = False  # real_margin이 여러 종목에 비율로 나눈 값

    @property
    def exact(self):
        return self.real_margin is not None and not self.shared

    @property
    def shares(self):
        return self.main.qty * self.main.shares + self.micro.qty * self.micro.shares

    @property
    def side(self):
        return BUY if self.shares > 0 else SELL if self.shares < 0 else "중립"

    @property
    def estimated_margin(self):
        """입력한 레버리지로 진입가에서 역산한 증거금 (상계 없음)."""
        return (self.main.notional + self.micro.notional) / self.base_leverage

    @property
    def margin(self):
        return self.estimated_margin if self.real_margin is None else self.real_margin

    @property
    def profit(self):
        profits = (self.main.profit(self.main_mark),
                   self.micro.profit(self.micro_mark))
        return None if None in profits else sum(profits)

    @property
    def profit_percent(self):
        return None if self.profit is None else self.profit / self.margin * 100

    @property
    def leverage(self):
        """순 익스포저(진입가 기준) / 증거금."""
        net = sum(leg.qty * leg.shares * leg.average for leg in (self.main, self.micro))
        return abs(net) / self.margin


def traded_margin(before, after, fills, sizes=(100, 10)):
    """거래에 (새로 넣은, 청산한) 증거금$. fills는 [("M"/"X", 부호 있는 수량, 체결가)].

    sizes: 본주와 마이크로 1계약의 크기.
    """
    def rate(position):
        gross = position.main.notional + position.micro.notional if position else 0
        return position.margin / gross if gross else Decimal(0)

    opened = closed = Decimal(0)
    for kind, signed, price in fills:
        leg = Leg(sizes[0 if kind == "M" else 1])
        if before:
            leg = before.main if kind == "M" else before.micro
        reduced = min(abs(leg.qty), abs(signed)) if leg.qty * signed < 0 else 0
        closed += reduced * leg.shares * leg.average * rate(before)
        opened += (abs(signed) - reduced) * leg.shares * price * rate(after)
    return opened, closed


def traded_profit(before, fills, sizes=(100, 10)):
    """거래로 실현한 손익$ (수수료 제외). 진입만 했으면 0."""
    total = Decimal(0)
    for kind, signed, price in fills:
        leg = Leg(sizes[0 if kind == "M" else 1])
        if before:
            leg = before.main if kind == "M" else before.micro
        total += leg.fill(signed, price)[1]
    return total


def kiwoom_profit(values, computed):
    """키움이 통보한 실현손익$. 체결가로 계산한 값과 너무 다르면 None.

    나눠 체결될 때 건별 값인지 누적값인지, 달러인지 센트인지 문서에 없어 계산값에 가장
    가까운 해석을 고른다. 평균단가를 잡는 방식이 달라 생기는 차이는 키움 값을 따른다.
    """
    if not values:
        return None
    found = min((value / unit for value in (sum(values), values[-1]) for unit in (1, 100)),
                key=lambda value: abs(value - computed))
    return found if abs(found - computed) <= max(abs(computed) / 2, 20) else None


def with_real_margin(positions, total, entered=None):
    """종목별 증거금을 채운다.

    entered(진입할 때 저장한 증거금)가 있으면 그 값을 쓴다. 없는 종목은 계좌 전체에서
    나머지를 나눠 갖는데, 하나뿐이면 실제 값이고 여럿이면 비율로 나눈 어림값이다.
    계산값과 너무 다르면 갱신 전이거나 다른 상품이 섞인 것이므로 쓰지 않는다.
    """
    entered = entered or {}
    result = {key: replace(p, real_margin=entered.get(key)) for key, p in positions.items()}
    rest = {key: p for key, p in positions.items() if entered.get(key) is None}
    estimated = sum(p.estimated_margin for p in rest.values())
    left = (total or 0) - sum(m for m in entered.values() if m is not None)
    if estimated and Decimal("0.5") <= left / estimated <= Decimal("1.5"):
        for key, p in rest.items():
            result[key] = replace(p, real_margin=left * p.estimated_margin / estimated,
                                  shared=len(rest) > 1)
    return result
