import os
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parents[1]))

from PyQt5.QtWidgets import QApplication

import app as app_module
from broker import Broker, KiwoomBroker, Order
from history import History, Snapshot
from core import BUY, SELL, Plan

qt = QApplication.instance() or QApplication([])


def plan(**changes):
    values = dict(side=BUY, main_qty=1, micro_qty=3, price=D("180.00"),
                  base_leverage=D(5), main_fee=D("1.99"), micro_fee=D("0.99"),
                  bid=D("179.99"), ask=D("180.01"))
    return Plan(**{**values, **changes})


def test_leverage_includes_micro_margin():
    assert round(plan().leverage, 2) == D("2.69")
    assert round(plan(main_qty=2, micro_qty=6).leverage, 2) == D("2.69")
    assert plan(micro_qty=0).leverage == 5


def test_costs():
    p = plan()
    assert p.fees == D("9.92")  # 2 x (1.99 + 3 x 0.99)
    assert p.spread_cost == D("2.6")  # 2틱 x (1 + 0.3)
    assert p.total_cost == D("12.52")
    assert p.net_tick_value == D("0.7")


def test_exposure():
    p = plan()
    assert (p.main_exposure, p.micro_exposure) == (18000, 5400)
    assert (p.net_exposure, p.net_shares) == (12600, 70)
    assert p.margin == D(4680)
    assert round(p.margin * p.leverage, 6) == p.net_exposure


def test_rejects_bad_plans():
    assert not plan().errors()
    assert plan(micro_qty=10).errors()
    assert plan(price=D("180.005")).errors()


class FakeOcx:
    def __init__(self, results=()):
        self.calls, self.results = [], list(results)

    def dynamicCall(self, name, *args):
        self.calls.append((name, *args))
        return self.results.pop(0) if self.results else 0


def kiwoom(results=()):
    broker = KiwoomBroker.__new__(KiwoomBroker)
    Broker.__init__(broker)
    broker.ocx, broker.known_order_nos = FakeOcx(results), set()
    return broker


def order(side=BUY, qty=3):
    return Order("T1", "ACC", "XNVDAH27", side, qty, D("180.00"))


def test_kiwoom_order_codes_are_overseas_ones():
    broker = kiwoom()
    broker.send(order(BUY))
    broker.send(order(SELL))
    buy, sell = (c[1] for c in broker.ocx.calls)
    assert buy == ["T1", "2001", "ACC", 2, "XNVDAH27", 3, "180.00", "0", "2", ""]
    assert sell[3] == 1


def test_fill_and_cancel_tracking():
    broker, o = kiwoom(), order()
    broker.send(o)
    broker.apply_chejan("XNVDAH27", "77", 3, 3, None, "접수")
    assert (o.order_no, o.filled, o.done) == ("77", 0, False)
    broker.apply_chejan("XNVDAH27", "88", 3, 0, 3, "체결")  # 다른 주문
    assert o.filled == 0
    broker.apply_chejan("XNVDAH27", "77", 3, 2, 1, "체결")
    assert (o.filled, o.done) == (1, False)
    broker.cancel(o)
    assert broker.ocx.calls[-1][1][3] == 4
    assert broker.ocx.calls[-1][1][5] == 2
    broker.apply_chejan("XNVDAH27", "77", 3, 0, 1, "확인")
    assert (o.filled, o.done) == (1, True)


CODES = {"SNVDA": "SNVDAH27;SNVDAM27", "XNVDA": "XNVDAH27",
         "STSLA": "STSLAH27", "XTSLA": "XTSLAH27"}


@pytest.fixture
def window(tmp_path, monkeypatch):
    def make(broker):
        broker.codes_for = lambda product: CODES[product].split(";")
        settings = app_module.QSettings(
            str(tmp_path / "s.ini"), app_module.QSettings.IniFormat)
        monkeypatch.setattr(app_module, "HISTORY_FILE", tmp_path / "h.jsonl")
        monkeypatch.setattr(app_module, "TRADES_FILE", tmp_path / "t.jsonl")
        w = app_module.Window(settings)
        w.attach(broker)
        w.on_connected(["ACC"])
        w.on_quote("SNVDAH27", D("179.99"), D("180.01"))
        broker.ocx.calls.clear()
        return w
    return make


def test_one_click_sends_opposite_legs_at_same_price(window):
    broker = kiwoom()
    w = window(broker)
    w.side_buttons[BUY].click()
    main, micro = (c[1] for c in broker.ocx.calls)
    assert (main[3], main[4], main[5]) == (2, "SNVDAH27", 1)
    assert (micro[3], micro[4], micro[5]) == (1, "XNVDAH27", 3)
    assert main[6] == micro[6] == "180.01"
    assert not w.side_buttons[SELL].isEnabled()  # 중복 전송 방지


def test_sell_and_leverage_button(window):
    broker = kiwoom()
    w = window(broker)
    w.main_qty.setValue(2)
    w.leverage_group.button(4).click()
    assert w.big_leverage.text() == "2.14배"
    w.side_buttons[SELL].click()
    main, micro = (c[1] for c in broker.ocx.calls)
    assert (main[3], main[5], micro[3], micro[5]) == (1, 2, 2, 8)
    assert main[6] == micro[6] == "179.99"


def test_five_buttons_follow_each_tickers_leverage(window):
    w = window(kiwoom())

    def labels():
        return [b.text().split("배")[0] for b in w.leverage_group.buttons()[:5]]

    w.main_fee.setValue(2.5)
    assert w.base_notice.text()  # 수수료만 바꿔서는 입력된 것으로 보지 않는다
    w.base.setValue(3)
    assert labels() == ["3.00", "2.45", "2.00", "1.62", "1.29"]
    assert not w.base_notice.text()
    w.ticker_buttons["TSLA"].click()
    assert labels() == ["5.00", "4.09", "3.33", "2.69", "2.14"]
    assert w.base_notice.text()
    w.ticker_buttons["NVDA"].click()
    assert labels()[0] == "3.00"


def test_micro_only_sends_one_micro_order(window):
    broker = kiwoom()
    w = window(broker)
    w.leverage_group.button(app_module.MICRO_ONLY).click()
    assert not w.side_buttons[BUY].isEnabled()  # 마이크로 시세가 아직 없다
    w.on_quote("XNVDAH27", D("179.97"), D("180.02"))
    w.only_qty.setValue(4)
    assert w.main_qty.value() == 1
    assert w.big_leverage.text() == "5.00배"
    assert w.big_exposure.text() == "$7,201"  # 40주 x 180.02
    assert w.big_cost.text() == "$9.92"  # 수수료 4 x 0.99 x 2 + 스프레드 0.05 x 40
    w.side_buttons[BUY].click()
    (call,) = broker.ocx.calls
    assert call[1][3:7] == [2, "XNVDAH27", 4, "180.02"]
    fill(w)
    assert balance(w)[0][:4] == ["NVDA", "매수", "+0", "+4"]
    assert balance(w)[0][5:] == ["5.00배", "$9.92"]


def test_manual_price_keeps_two_decimals(window):
    broker = kiwoom()
    w = window(broker)
    w.price_mode.setCurrentIndex(app_module.MANUAL)
    w.price.setValue(180)
    w.side_buttons[BUY].click()
    assert broker.ocx.calls[0][1][6] == "180.00"


def test_ticker_click_switches_codes_and_waits_for_new_quote(window):
    broker = kiwoom()
    w = window(broker)
    w.ticker_buttons["TSLA"].click()
    assert w.codes() == ("STSLAH27", "XTSLAH27")
    assert not w.side_buttons[BUY].isEnabled()
    w.on_quote("STSLAH27", D("400.00"), D("400.02"))
    assert w.side_buttons[BUY].isEnabled()


def balance(w):
    return [[w.balance.item(r, c).text() for c in range(w.balance.columnCount())]
            for r in range(w.balance.rowCount())]


def fill(w, *legs):
    for leg in legs or w.active:
        leg.filled, leg.done = leg.qty, True
    w.show_orders()


def test_balance_groups_both_legs(window):
    w = window(kiwoom())
    w.side_buttons[BUY].click()
    assert balance(w) == []
    fill(w, w.active[0])
    assert balance(w)[0][:4] == ["NVDA", "매수", "+1", "+0"]
    assert balance(w)[0][5] == "5.00배" and w.warning.text()
    fill(w)
    assert balance(w) == [["NVDA", "매수", "+1", "-3", "+12,600달러 (+70주)",
                           "2.69배", "$12.52"]]
    assert not w.warning.text()

    # 다른 종목으로 바꿔도 잔고는 남고, 보유 종목 시세로 계속 평가된다.
    w.ticker_buttons["TSLA"].click()
    w.on_quote("SNVDAH27", D("189.99"), D("190.01"))
    w.on_quote("STSLAH27", D("400.00"), D("400.02"))
    assert balance(w)[0][4] == "+13,300달러 (+70주)"
    w.side_buttons[SELL].click()
    fill(w)
    assert [row[:4] for row in balance(w)] == [
        ["NVDA", "매수", "+1", "-3"], ["TSLA", "매도", "-1", "+3"]]

    # 반대 버튼으로 청산하면 잔고에서 사라진다.
    w.side_buttons[BUY].click()
    fill(w)
    assert [row[0] for row in balance(w)] == ["NVDA"]


def test_balance_survives_reconnect(window):
    w = window(kiwoom())
    w.side_buttons[BUY].click()
    fill(w)
    w.broker.close = lambda: None
    w.on_disconnected("끊김")
    broker = kiwoom()
    broker.codes_for = lambda product: CODES[product].split(";")
    w.attach(broker)
    w.on_connected(["ACC"])
    assert balance(w)[0][:4] == ["NVDA", "매수", "+1", "-3"]


def test_micro_not_sent_when_main_fails(window):
    broker = kiwoom()
    w = window(broker)
    broker.ocx.results = [-300]
    w.side_buttons[BUY].click()
    assert len(broker.ocx.calls) == 1
    assert not w.has_open_orders()


def test_mismatched_expiry_forces_confirmation(window, monkeypatch):
    broker = kiwoom()
    w = window(broker)
    w.micro_code.setEditText("XNVDAM27")
    asked = []
    monkeypatch.setattr(app_module.QMessageBox, "question",
                        lambda *a: asked.append(a) or app_module.QMessageBox.No)
    w.side_buttons[BUY].click()
    assert asked and not broker.ocx.calls


def snap(time, usd, label="거래"):
    return Snapshot(time, "ACC", label, D(1_000_000), D(usd), D(1000))


def test_history_by_day_by_trade_and_period(tmp_path):
    history = History(tmp_path / "h.jsonl")
    for item in (snap("2026-12-01T09:00:00", 9000, "접속 (시작 자산)"),
                 snap("2026-12-01T10:00:00", 9500),
                 snap("2026-12-01T11:00:00", 9250),
                 snap("2026-12-09T10:00:00", 10000)):
        history.add(item)
    history = History(tmp_path / "h.jsonl")  # 다시 켜도 남는다
    days = history.by_day("ACC")
    assert [(r.when, r.label, r.total) for r in days] == [
        ("2026-12-01", "거래 2건", 10_250_000), ("2026-12-09", "거래 1건", 11_000_000)]
    assert days[0].percent == D("2.5")
    assert (days[1].change, days[1].cumulative) == (750_000, 10)
    trades = history.by_trade("ACC")
    assert trades[0].change is None
    assert [r.change for r in trades[1:]] == [500_000, -250_000, 750_000]
    now = app_module.datetime(2026, 12, 9, 12)
    assert round(history.since("ACC", 7, now), 2) == D("7.32")
    assert history.since("ACC", 30, now) is None
    assert history.since("ACC", None, now) == 10
    assert history.by_day("OTHER") == []


def funds(broker, usd, krw=1_000_000):
    broker.funds.emit("ACC", "KRW", {"deposit": D(krw), "margin": None,
                                     "maintenance": None})
    broker.funds.emit("ACC", "USD", {"deposit": D(usd), "margin": D(3600),
                                     "maintenance": D(3200)})


def test_kiwoom_funds_recorded_only_after_verification(window):
    broker = kiwoom()
    w = window(broker)
    w.rate.setValue(1400)
    funds(broker, 10000)
    assert w.fund_labels["total"].text() == "₩15,000,000"
    assert w.fund_labels["margin"].text() == "$3,600.00"
    assert "미확인" in w.fund_notice.text()
    assert not w.history.items

    w.verified.setChecked(True)
    funds(broker, 10000)
    funds(broker, 10000)  # 달라진 것이 없으면 늘리지 않는다
    assert [s.label for s in w.history.items] == ["접속 (시작 자산)"]

    w.side_buttons[BUY].click()
    fill(w)
    w.show_orders()
    funds(broker, "9995.04")
    assert w.history.items[-1].label == "NVDA 본주 매수 1 / 마이크로 매도 3"
    assert len(w.history.items) == 2
    assert len(w.chart.rows) == 2 and w.chart.rows[-1].total == 14_993_056
    assert w.history_table.item(0, 3).text() == "-6,944"


def test_missing_funds_are_not_shown_as_numbers(window):
    broker = kiwoom()
    w = window(broker)
    w.rate.setValue(1400)
    w.verified.setChecked(True)

    def answer(name, *args):
        return {"통화코드": "USD", "외화예수금": "0000012345.67",
                "주문가능금액": "8000"}.get(args[-1], "")

    broker.ocx.dynamicCall = answer
    broker._on_tr("3002", "계좌|ACC|USD", "opw30009", "rec")
    assert w.fund_labels["usd"].text() == "$12,345.67"
    assert w.fund_labels["available"].text() == "$8,000.00"
    assert w.fund_labels["krw"].text() == "조회 안 됨"
    assert w.fund_labels["margin"].text() == "조회 안 됨"
    assert w.fund_labels["total"].text() == "-"
    assert not w.history.items


def test_practice_account_realizes_profit_and_fees():
    from broker import SimBroker
    sim = SimBroker()

    def trade(tag, side, qty, price):
        sim._settle(Order(tag, "A", tag, side, qty, D(price)))

    trade("M", BUY, 1, "180.00")
    trade("X", SELL, 3, "180.00")
    trade("M", SELL, 1, "181.00")
    trade("X", BUY, 3, "181.00")
    assert sim.cash == 10000 + 100 - 30 - D("9.92")


def test_trade_history_is_kept_after_restart(window):
    broker = kiwoom()
    w = window(broker)
    w.side_buttons[BUY].click()
    main, micro = w.active
    broker.apply_chejan(main.code, "1", 1, 0, 1, "체결", "1.50")
    assert w.trade_table.rowCount() == 0  # 두 주문이 모두 끝나야 한 건
    broker.apply_chejan(micro.code, "2", 3, 0, 3, "체결", "1.50")
    row = [w.trade_table.item(0, c).text() for c in range(1, 8)]
    assert row == ["NVDA", "매수", "+1", "-3", "$180.01", "$3.00", "키움 체결값"]
    assert (w.main_fee.value(), w.micro_fee.value()) == (1.5, 0.5)
    assert w.big_cost.text() == "$8.60"  # 수수료 6.00 + 스프레드 2.60
    assert window(kiwoom()).trade_table.rowCount() == 1


def test_practice_mode_end_to_end(window):
    w = window(kiwoom())
    w.connect_broker()
    w.rate.setValue(1400)
    w.request_funds()
    assert w.fund_labels["usd"].text() == "$10,000.00"
    w.broker.step()
    w.price_mode.setCurrentIndex(app_module.MANUAL)
    w.leverage_group.button(0).click()
    w.price.setValue(float(w.broker.mid) + 1)
    w.side_buttons[BUY].click()
    w.broker.step()
    w.request_funds()
    assert w.fund_labels["usd"].text() == "$9,998.01"
    margin = 100 * w.active[0].price / 5
    assert w.fund_labels["available"].text() == f"${D('9998.01') - margin:,.2f}"
    assert w.trades.path is None and w.history.path is None
    assert len(w.history.items) == 2
    w.chart.grab()


@pytest.mark.parametrize("events", [
    [(2, 1, "0.50"), (0, 2, "1.50")],  # 나눠 체결: 누적인지 건별인지 모름
    [(0, 3, "150000")],  # 달러로 볼 수 없는 값
    [(0, 3, "")],
    [(0, 3, "0.99")],  # 계약당 값으로 온 경우
])
def test_unclear_fee_does_not_change_setting(window, events):
    broker = kiwoom()
    w = window(broker)
    w.leverage_group.button(app_module.MICRO_ONLY).click()
    w.on_quote("XNVDAH27", D("179.99"), D("180.01"))
    w.only_qty.setValue(3)
    w.side_buttons[BUY].click()
    for remain, filled, fee in events:
        broker.apply_chejan("XNVDAH27", "1", 3, remain, filled, "체결", fee)
    assert w.micro_fee.value() == 0.99
    assert w.trade_table.item(0, 6).text() == "$2.97"
