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
import margins
import rates
from contracts import month_choices, product_code, split_code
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


def test_cancel_follows_the_official_example():
    broker, o = kiwoom(), order(BUY)
    o.order_no = "200061"
    broker.cancel(o)  # 가이드: SendOrder(..., 4, 종목, 수량, "0", "0", "0", 원주문번호)
    assert broker.ocx.calls[-1][1][3:] == [4, "XNVDAH27", 3, "0", "0", "0", "200061"]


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


CODES = {"SNVDA": "SNVDAH27;SNVDAM27", "XNVDA": "XNVDAH27;XNVDAM27",
         "STSLA": "STSLAH27", "XTSLA": "XTSLAH27"}


@pytest.fixture
def window(tmp_path, monkeypatch):
    def make(broker, table=None):
        broker.codes_for = lambda product: CODES[product].split(";")
        settings = app_module.QSettings(
            str(tmp_path / "s.ini"), app_module.QSettings.IniFormat)
        monkeypatch.setattr(app_module, "HISTORY_FILE", tmp_path / "h.jsonl")
        monkeypatch.setattr(app_module, "TRADES_FILE", tmp_path / "t.jsonl")
        w = app_module.Window(settings)
        w.margins = table or {}  # 표가 없으면 예전처럼 직접 넣은 배수(기본 5배)로 계산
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
    assert w.big_leverage.text() == "약 2.1배"
    w.side_buttons[SELL].click()
    main, micro = (c[1] for c in broker.ocx.calls)
    assert (main[3], main[5], micro[3], micro[5]) == (1, 2, 2, 8)
    assert main[6] == micro[6] == "179.99"


def test_five_buttons_follow_each_tickers_leverage(window):
    w = window(kiwoom())

    def labels():
        return [b.text().split("배")[0] for b in w.leverage_group.buttons()[:5]]

    w.base.setValue(3)
    assert labels() == ["3", "약 2.5", "2", "약 1.6", "약 1.3"]
    w.ticker_buttons["TSLA"].click()
    assert labels() == ["5", "약 4.1", "약 3.3", "약 2.7", "약 2.1"]
    w.ticker_buttons["NVDA"].click()
    assert labels()[0] == "3"


def test_micro_only_sends_one_micro_order(window):
    broker = kiwoom()
    w = window(broker)
    w.leverage_group.button(app_module.MICRO_ONLY).click()
    assert not w.side_buttons[BUY].isEnabled()  # 마이크로 시세가 아직 없다
    w.on_quote("XNVDAH27", D("179.97"), D("180.02"))
    w.only_qty.setValue(4)
    assert w.main_qty.value() == 1
    assert w.big_leverage.text() == "5배"
    assert w.big_exposure.text() == "$7,201"  # 40주 x 180.02
    assert w.big_cost.text() == "$9.92"  # 수수료 4 x 0.99 x 2 + 스프레드 0.05 x 40
    w.side_buttons[BUY].click()
    (call,) = broker.ocx.calls
    assert call[1][3:7] == [2, "XNVDAH27", 4, "180.02"]
    fill(w)
    assert balance(w)[0][:4] == ["엔비디아-3월", "매수", "-", "매수 4"]
    assert balance(w)[0][4:] == ["5배", "약 $1,440", "$0.00", "+0.00%"]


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
    assert balance(w)[0][:4] == ["엔비디아-3월", "매수", "매수 1", "-"]
    assert balance(w)[0][4] == "5배" and w.warning.text()
    fill(w)
    # 증거금 180.01 x 130 / 5. 사자마자는 스프레드를 손실로 잡지 않는다
    assert balance(w) == [["엔비디아-3월", "매수", "매수 1", "매도 3", "약 2.7배",
                           "약 $4,680", "$0.00", "+0.00%"]]
    w.on_quote("XNVDAH27", D("179.99"), D("180.01"))
    assert balance(w)[0][6:] == ["$0.00", "+0.00%"]
    w.on_last("SNVDAH27", D("180.00"))  # 본주 현재가만 1틱 하락
    assert balance(w)[0][6:] == ["-$1.00", "-0.02%"]
    assert not w.warning.text()

    # 다른 종목으로 바꿔도 잔고는 남고, 보유 종목 시세로 계속 평가된다.
    w.ticker_buttons["TSLA"].click()
    w.on_quote("SNVDAH27", D("189.99"), D("190.01"))
    w.on_quote("STSLAH27", D("400.00"), D("400.02"))
    w.on_quote("XNVDAH27", D("189.99"), D("190.01"))
    w.on_last("SNVDAH27", D("190.01"))
    w.on_last("XNVDAH27", D("190.01"))
    assert balance(w)[0][6:] == ["+$700.00", "+14.96%"]  # 본주 +1000, 마이크로 -300
    w.side_buttons[SELL].click()
    fill(w)
    assert [row[:4] for row in balance(w)] == [
        ["엔비디아-3월", "매수", "매수 1", "매도 3"], ["테슬라-3월", "매도", "매도 1", "매수 3"]]

    # 반대 버튼으로 청산하면 잔고에서 사라진다.
    w.side_buttons[BUY].click()
    fill(w)
    assert [row[0] for row in balance(w)] == ["엔비디아-3월"]


def test_choosing_month_switches_both_codes_and_splits_balance(window):
    broker = kiwoom()
    w = window(broker)
    assert [w.month.itemText(i) for i in range(w.month.count())] == [
        "3월", "6월"]
    w.side_buttons[BUY].click()
    fill(w)

    w.month.setCurrentIndex(1)
    w.month.activated.emit(1)
    assert w.codes() == ("SNVDAM27", "XNVDAM27")
    assert not w.side_buttons[SELL].isEnabled()  # 새 월물 시세를 기다린다
    w.on_quote("SNVDAM27", D("181.00"), D("181.02"))
    w.side_buttons[SELL].click()
    fill(w)
    # 다른 월물의 반대 주문은 청산이 아니다.
    assert [row[:4] for row in balance(w)] == [
        ["엔비디아-3월", "매수", "매수 1", "매도 3"], ["엔비디아-6월", "매도", "매도 1", "매수 3"]]

    w.micro_code.setEditText("XNVDAH27")
    w.subscribe()
    assert w.month.currentIndex() == -1


def test_month_choices():
    from contracts import month_choices
    assert month_choices(["SNVDAZ26", "SNVDAF27", "SNVDAX26"],
                         ["XNVDAX26", "XNVDAZ26"], "NVDA") == [
        ("X26", "", "SNVDAX26", "XNVDAX26"),
        ("Z26", "", "SNVDAZ26", "XNVDAZ26"),
        ("F27", " (마이크로 없음)", "SNVDAF27", "")]


def test_order_book_from_kiwoom_and_price_click(window):
    broker = kiwoom()
    w = window(broker)
    values = {41: "-180.01", 42: "-180.02", 61: "7", 62: "12",
              51: "+179.99", 52: "+179.98", 71: "5", 72: "9"}
    broker.ocx.dynamicCall = lambda name, *args: values.get(args[-1], "")
    broker._on_real("SNVDAH27", "해외선물호가", "")
    book = w.books[0]
    rows = [[book.item(r, c).text() for c in range(3)] for r in range(3, 7)]
    assert rows == [["12", "180.02", ""], ["7", "180.01", ""],
                    ["", "179.99", "5"], ["", "179.98", "9"]]
    assert w.books[1].prices == [None] * 10
    book.cellClicked.emit(6, 1)
    assert w.order_price(BUY) == w.order_price(SELL) == D("179.98")
    assert not w.active  # 가격만 들어가고 주문은 나가지 않는다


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
    assert balance(w)[0][:4] == ["엔비디아-3월", "매수", "매수 1", "매도 3"]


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


def snap(time, usd, label="거래", opened=0, closed=0, profit="NaN"):
    return Snapshot(time, "ACC", label, D(1_000_000), D(usd), D(1000), D(opened), D(closed),
                    True, D(profit))


def test_history_by_day_by_trade_and_period(tmp_path):
    history = History(tmp_path / "h.jsonl")
    for item in (snap("2026-12-01T09:00:00", 9000, "접속 (시작 자산)"),
                 snap("2026-12-01T10:00:00", 8995, opened=4000, profit=-5),
                 snap("2026-12-01T10:30:00", 90000, "접속 (입출금/외부 거래 등)"),  # 큰 입금
                 snap("2026-12-01T11:00:00", 90500, closed=4000, profit=205),  # 입금이 섞여도
                 snap("2026-12-09T10:00:00", 90550)):  # 손익이 없는 예전 기록
        history.add(item)
    history = History(tmp_path / "h.jsonl")  # 다시 켜도 남는다
    trades = history.by_trade("ACC")
    assert [r.profit for r in trades] == [-5, 205, 50]
    assert [r.percent for r in trades] == [D("-0.125"), D("5.125"), None]
    assert [r.cumulative for r in trades] == [-5, 200, 250]
    days = history.by_day("ACC")
    assert [(r.when, r.count, r.profit, r.margin, r.percent, r.cumulative) for r in days] == [
        ("2026-12-01", "거래 2건", 200, 4000, 5, 200), ("2026-12-09", "거래 1건", 50, None, None, 250)]
    now = app_module.datetime(2026, 12, 9, 12)
    assert [history.since("ACC", n, now) for n in (1, 7, 30, None)] == [50, 50, 250, 250]
    assert history.by_day("OTHER") == [] and history.since("OTHER", None) == 0


def funds(broker, usd, krw=1_000_000, margin="3600.00"):
    broker.funds.emit("ACC", "KRW", {"deposit": D(krw), "margin": None,
                                     "maintenance": None})
    broker.funds.emit("ACC", "USD", {"deposit": D(usd), "margin": D(margin),
                                     "maintenance": D("3200.00")})


def test_kiwoom_funds_are_recorded(window):
    broker = kiwoom()
    w = window(broker)
    w.set_rate(1400)
    funds(broker, 10000, margin="0.00")
    assert w.fund_labels["total"].text() == "₩15,000,000"
    assert w.fund_labels["margin"].text() == "$0.00"
    assert not w.fund_notice.text()
    funds(broker, 10000, margin="0.00")  # 달라진 것이 없으면 늘리지 않는다
    assert [s.label for s in w.history.items] == ["접속 (시작 자산)"]

    w.side_buttons[BUY].click()
    fill(w)
    w.show_orders()
    funds(broker, 10000, margin="0.00")  # 아직 체결이 반영되지 않은 응답은 기록하지 않는다
    assert len(w.history.items) == 1
    funds(broker, "9995.04")
    assert w.history.items[-1].label == "NVDA H27 본주 매수 1 / 마이크로 매도 3"
    assert len(w.history.items) == 2
    assert [round(r.cumulative, 2) for r in w.chart.rows] == [D("-4.96")]
    assert history_row(w)[1:6] == [
        "엔비디아-3월", "본주 매수 1 / 마이크로 매도 3", "$3,600.00", "-$4.96", "-0.14%"]
    assert "오늘 -$4.96" in w.period.text()


def history_row(w, row=0):
    return [w.history_table.item(row, c).text() for c in range(w.history_table.columnCount())]


def test_close_is_measured_against_its_own_margin_without_fx(window):
    broker = kiwoom()
    w = window(broker)
    w.set_rate(1400)
    funds(broker, 10000, margin="0.00")
    w.side_buttons[BUY].click()
    fill(w)
    w.show_orders()
    funds(broker, 10000 - 5)
    w.set_rate(1500)  # 환율이 올라도 거래 손익이 아니다
    w.balance.cellClicked.emit(0, 0)
    w.on_quote("SNVDAH27", D("181.00"), D("181.02"))
    w.price.setValue(181.01)
    w.close_btn.click()
    fill(w)
    w.show_orders()
    funds(broker, 10000 - 5, margin="0.00")  # 청산 손익이 아직 반영되지 않은 응답
    assert len(w.history.items) == 2
    funds(broker, 50000, margin="0.00")  # 그 사이 입금이 있어도 손익은 체결가로 계산한다
    assert history_row(w)[1:6] == [
        "엔비디아-3월", "본주 매도 1 / 마이크로 매수 3", "$3,600.00", "+$65.04", "+1.81%"]
    w.view.setCurrentIndex(1)
    assert history_row(w)[1:6] == ["엔비디아-3월", "거래 2건", "$3,600.00", "+$60.08", "+1.67%"]


def test_traded_margin_splits_partial_close():
    from core import Leg, Position, traded_margin
    before = Position(Leg(100, 1, D(180)), Leg(10, -3, D(180)), D(5), None, None, D(4500))
    after = Position(Leg(100, 1, D(180)), Leg(10, -1, D(180)), D(5), None, None)
    opened, closed = traded_margin(before, after, [("X", 2, D(181))])
    assert opened == 0 and round(closed, 2) == D("692.31")  # 13분의 2
    assert traded_margin(None, before, [("M", 1, D(180)), ("X", -3, D(180))])[0].quantize(D("0.01")) == 4500


def test_missing_funds_are_not_shown_as_numbers(window):
    broker = kiwoom()
    w = window(broker)
    w.set_rate(1400)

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
    assert row == ["엔비디아-3월", "매수", "+1", "-3", "$180.01", "$3.00", "키움 체결값"]
    assert w.fees == {"M": D("1.5"), "X": D("0.5"), "B": D("7.5")}
    assert w.big_cost.text() == "$8.60"  # 수수료 6.00 + 스프레드 2.60
    assert window(kiwoom()).trade_table.rowCount() == 1


def test_practice_mode_end_to_end(window):
    w = window(kiwoom())
    w.connect_broker()
    w.set_rate(1400)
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
    assert w.fees["X"] == D("0.99")
    assert w.trade_table.item(0, 6).text() == "$2.97"


def test_each_order_row_has_state_and_its_own_cancel(window):
    broker = kiwoom()
    w = window(broker)
    w.side_buttons[BUY].click()
    main, micro = w.active

    def state(row):
        return w.table.item(row, 4).text()

    assert (state(0), state(1)) == ("미체결", "미체결")
    broker.apply_chejan(main.code, "11", 1, 0, 1, "체결")
    broker.apply_chejan(micro.code, "22", 3, 2, 1, "체결")
    assert (state(0), state(1)) == ("체결", "일부 체결 1/3")
    assert w.table.cellWidget(0, 5) is None

    broker.ocx.calls.clear()
    w.table.cellWidget(1, 5).click()
    (call,) = broker.ocx.calls  # 누른 주문 하나만 남은 수량만큼 취소
    assert (call[1][3], call[1][4], call[1][5], call[1][9]) == (3, micro.code, 2, "22")
    assert w.table.cellWidget(1, 5).text() == "다시 취소"
    broker.apply_chejan(micro.code, "22", 3, 0, 1, "확인")
    assert w.table.cellWidget(1, 5) is None
    assert "1/3 체결" in state(1)
    assert w.side_buttons[BUY].isEnabled()


def test_practice_cancel_button(window):
    w = window(kiwoom())
    w.connect_broker()
    w.broker.step()
    w.price_mode.setCurrentIndex(app_module.JOIN)
    w.side_buttons[BUY].click()
    w.table.cellWidget(1, 5).click()
    qt.processEvents()
    assert w.table.item(0, 4).text() == "미체결"
    assert w.table.item(1, 4).text() == "취소"
    assert not w.active[0].done


def test_book_click_enters_side_and_price_then_ticks(window):
    broker = kiwoom()
    w = window(broker)
    w.on_quote("XNVDAH27", D("179.99"), D("180.01"))
    asks, bids = [(D("180.01"), 7), (D("180.02"), 3)], [(D("179.99"), 5)]
    for code in w.codes():
        w.on_depth(code, asks, bids)
    book, micro_book = w.books

    book.cellClicked.emit(3, 2)  # 매도호가 줄의 비어 있는 매수 칸
    assert not broker.ocx.calls  # 입력만 된다
    assert w.picked == BUY and w.order_price(BUY) == D("180.02")
    assert w.side_buttons[BUY].isEnabled() and not w.side_buttons[SELL].isEnabled()
    book.stepped.emit(-1)
    w.price.stepBy(-1)
    assert w.order_price(BUY) == D("180.00")
    w.on_quote("SNVDAH27", D("180.05"), D("180.07"))
    assert w.order_price(BUY) == D("180.00")  # 고른 가격은 시세를 따라가지 않는다
    w.side_buttons[BUY].click()
    main, micro = (c[1] for c in broker.ocx.calls)
    assert (main[3], main[6], micro[3], micro[6]) == (2, "180.00", 1, "180.00")
    assert w.picked is None and w.order_price(BUY) == D("180.07")
    fill(w)

    book.cellClicked.emit(5, 0)
    assert w.picked == SELL
    micro_book.cellClicked.emit(5, 0)  # 마이크로 매도 = 본주 매수
    assert w.picked == BUY
    w.release_btn.click()
    assert w.picked is None and w.side_buttons[SELL].isEnabled()


def test_changing_price_box_fixes_price_and_ticker_change_releases_it(window):
    w = window(kiwoom())
    assert w.price.value() == 180.01  # 자동일 때 현재 가격 표시
    w.price.stepBy(1)
    assert w.price_mode.currentIndex() == app_module.MANUAL
    assert w.order_price(SELL) == D("180.02")
    w.ticker_buttons["TSLA"].click()
    assert w.price_mode.currentIndex() == app_module.TAKE
    assert w.order_price(BUY) == 0


def test_average_uses_fill_prices(window):
    broker = kiwoom()
    w = window(broker)
    w.side_buttons[BUY].click()
    main, micro = w.active
    broker.apply_chejan(main.code, "1", 1, 0, 1, "체결", "", "+180.00")
    broker.apply_chejan(micro.code, "2", 3, 2, 1, "체결", "", "180.01")
    broker.apply_chejan(micro.code, "2", 3, 0, 3, "체결", "", "180.04")
    assert main.average == D("180.00") and micro.average == D("180.03")
    other = order()
    broker.send(other)
    broker.apply_chejan(other.code, "3", 3, 0, 3, "체결", "", "18000")
    assert other.average == other.price  # 단위가 다른 값은 쓰지 않는다


def test_mark_price_stays_inside_current_book():
    from core import mark_price
    quote = (D("179.99"), D("180.01"))
    assert mark_price(D("180.00"), quote) == D("180.00")
    assert mark_price(D("175.00"), quote) == D("179.99")  # 오래된 현재가
    assert mark_price(None, quote) == D("180.00")
    assert mark_price(D("175.00"), None) == D("175.00")


def test_kiwoom_last_price_signal():
    broker, seen = kiwoom(), []
    broker.last.connect(lambda *a: seen.append(a))
    broker.ocx.dynamicCall = lambda name, *args: {10: "-181.25"}.get(args[-1], "")
    broker._on_real("SNVDAH27", "해외선물시세", "")
    assert seen == [("SNVDAH27", D("181.25"))]
    broker.ocx.dynamicCall = lambda name, *args: {10: "181'08", 140: "-181.50"}.get(args[-1], "")
    broker._on_real("SNVDAH27", "해외선물시세", "")
    assert seen[-1] == ("SNVDAH27", D("181.50"))  # 진법 표기가 아닌 현재가를 쓴다


def test_balance_uses_real_margin_from_kiwoom(window):
    broker = kiwoom()
    w = window(broker)
    w.set_rate(1400)
    w.side_buttons[BUY].click()
    fill(w)
    w.on_last("SNVDAH27", D("180.46"))
    w.on_quote("SNVDAH27", D("180.45"), D("180.47"))

    def answer(margin):
        broker.funds.emit("ACC", "USD", {"deposit": D("10000.00"), "margin": D(margin)})
        return balance(w)[0][4:]

    assert answer("4500.00") == ["2.80배", "$4,500.00", "+$45.00", "+1.00%"]
    assert answer("0")[1] == "약 $4,680"  # 아직 갱신 전
    assert answer("12000.00")[1] == "약 $4,680"  # 다른 포지션이 섞인 금액


def test_dollar_unit_is_detected(window):
    broker = kiwoom()
    w = window(broker)

    def shown(deposit, margin="0"):
        broker.funds.emit("ACC", "USD", {"deposit": D(deposit), "margin": D(margin)})
        return w.fund_labels["usd"].text()

    assert shown("12345.67") == "$12,345.67"
    assert shown("1234567") == "$12,345.67"  # 센트가 붙은 정수
    w.side_buttons[BUY].click()
    fill(w)
    assert shown("1234567", "450000") == "$12,345.67"
    assert shown("12345", "4500") == "$12,345.00"  # 증거금이 맞는 쪽이 우선


def test_rate_answer_is_parsed_and_checked():
    raw = '{"rates": {"KRW": 1333.876}, "date": "2026-12-30"}'
    assert rates.parse_rate(raw, "date") == (D("1333.88"), "2026-12-30")
    with pytest.raises(ValueError):
        rates.parse_rate('{"rates": {"KRW": 1.3}}', "date")


TABLE = {"SNVDA": (3926, 3569, "엔비디아"), "XNVDA": (393, 357, "엔비디아"),
         "ZB": (4070, 3700, "미국 30년 채권"), "SPANW": (5000, 4545, "팔로알토")}


def test_leverage_and_margin_use_initial_margin(window):
    w = window(kiwoom(), TABLE)
    w.refresh()
    assert w.leverage_group.button(0).text().startswith("약 4.6배")  # 18,000 / 3,926
    assert w.base.isHidden() and "위탁증거금 $3,926" in w.base_label.text()
    assert w.big_margin.text() == "$5,105" and "유지 $4,640" in w.sub_margin.text()  # 3,926 + 3 x 393
    w.on_quote("SNVDAH27", D("196.29"), D("196.31"))
    assert w.leverage_group.button(0).text().startswith("5배")
    w.broker.margin.emit("SNVDAH27", D("4000"), D("3636"))  # API의 월물별 값이 표보다 우선
    assert w.margin_of("NVDA")[0] == 4000
    w.broker.margin.emit("SNVDAH27", D("400000"), None)  # 단위가 다른 값은 버린다
    assert w.margin_of("NVDA")[0] == 4000


def test_margin_table_lists_everything(window):
    w = window(kiwoom(), TABLE)
    w.rate = D(1300)
    w.on_margins(TABLE)
    rows = {w.margin_table.item(r, 0).text(): [w.margin_table.item(r, c).text() for c in range(1, 7)]
            for r in range(w.margin_table.rowCount())}
    assert rows["미국채 30년"] == ["$4,070", "약 529만원", "$3,700", "-", "-", "-"]
    assert rows["엔비디아"][3] == "$393" and "팔로알토" in rows
    w.on_margins(None)  # 못 받으면 마지막 값을 계속 쓴다
    assert w.margin_of("ZB")[0] == 4070


def test_margin_pages_are_joined(monkeypatch):
    import json
    from io import BytesIO
    def row(code, currency="USD", initial="110"):
        return dict(drv_artc_code=code, drv_artc_nm=code + " 선물", crnc_code=currency,
                    trst_profa=initial, mntn_profa="100")
    pages = [([row("SNVDA")], "Y"), ([row("XNVDA"), row("BAD", initial="9000")], "N"),
             ([row("ZB"), row("FGBL", "EUR")], "N")]
    replies = iter(json.dumps({"rslt": {"g1": g, "cont_gubn": more, "next_data": "x"}}).encode()
                   for g, more in pages)
    monkeypatch.setattr(margins, "urlopen", lambda *a, **k: BytesIO(next(replies)))
    assert margins.fetch_margins() == {c: (110, 100, c) for c in ("SNVDA", "XNVDA", "ZB")}


def bond_window(window):
    broker = kiwoom()
    w = window(broker, TABLE)
    broker.codes_for = lambda product: ["ZBH27", "ZBM27"] if product == "ZB" else []
    w.select_ticker("ZB")
    w.on_quote("ZBH27", D("105.25"), D("105.28125"))
    broker.ocx.calls.clear()
    return broker, w


def test_bond_order_has_one_leg_and_bond_sizes(window, monkeypatch):
    broker, w = bond_window(window)
    asked = []
    monkeypatch.setattr(w, "ask", lambda orders, cautions: asked.append(cautions) or True)
    assert "105'09" in w.side_buttons[BUY].text() and w.big_leverage.text() == "약 25.9배"
    assert w.big_margin.text() == "$4,070" and w.big_exposure.text() == "$105,281"
    assert w.big_cost.text() == "$46.25"  # 7.5 x 2 + 1틱 31.25
    assert all(b.isHidden() for b in w.leverage_group.buttons())
    w.side_buttons[BUY].click()
    (_, args), = broker.ocx.calls
    assert args[3:7] == [2, "ZBH27", 1, "105.28125"] and "첫 주문" in asked[0][0]
    broker.apply_chejan("ZBH27", "7", 1, 0, 1, "체결", "", "105.28125")
    w.on_quote("ZBH27", D("106.25"), D("106.28125"))
    w.on_last("ZBH27", D("106.28125"))
    assert balance(w)[0] == ["미국채 30년-3월", "매수", "매수 1", "-", "약 25.9배", "약 $4,070",
                             "+$1,000.00", "+24.57%"]
    broker.codes_for = lambda product: []
    w.select_ticker("NVDA")
    assert w.micro_per_main == 3 and not w.leverage_group.button(0).isHidden()


def test_bond_steps_and_market_spread_use_bond_ticks(window):
    broker, w = bond_window(window)
    w.pick(w.books[0], D("105.28125"), BUY)
    w.step_price(1)
    assert app_module.dec(w.price) == D("105.3125") and w.price.text() == "105'10"
    assert w.price.valueFromText("105'09") == 105.28125
    assert w.spread_ticks("ZBH27") == 1


class BondOcx(FakeOcx):
    """GetConvertPrice가 "105.09"를 105와 9/32로 바꾸는 키움."""

    def dynamicCall(self, name, *args):
        self.calls.append((name, *args))
        if name.startswith("GetConvertPrice"):
            whole, _, part = args[1].partition(".")
            return str(int(whole) + D(part[:2] or 0) / 32) if part.isdigit() and len(part) == 2 else ""
        if name.startswith("GetCommRealData"):
            return self.real.get(args[1], "")
        return 0


@pytest.mark.parametrize("ask, expected", [
    ("105.09", "105.28125"), ("105'09", "105.28125"), ("105.28125", "105.28125"),
    ("105.25", "105.25")])  # 105.25는 105와 25/32로도 읽히지만 현재가에 가까운 쪽을 쓴다
def test_bond_quotes_resolve_32nds(ask, expected):
    broker = kiwoom()
    broker.ocx = BondOcx()
    seen = []
    broker.quote.connect(lambda *a: seen.append(a[2]))
    broker.ocx.real = {41: ask, 51: ask}
    if ask == "105.25":
        broker._on_real("ZBH27", "해외선물호가", "")
        assert not seen  # 기준이 없으면 짐작하지 않는다
    broker.ocx.real.update({140: "105.28125", 10: "105.09"})
    broker._on_real("ZBH27", "해외선물시세", "")
    broker._on_real("ZBH27", "해외선물호가", "")
    assert seen == [D(expected)]


def test_bond_orders_stop_when_kiwoom_reads_another_price():
    broker = kiwoom()
    broker.ocx = BondOcx()
    first = Order("M1", "ACC", "ZBH27", BUY, 1, D("105.25"), "ZB", "H27", order_no="5")
    broker.check_bond_price(first, "105.25")
    assert broker.bond_confirmed and not broker.bond_blocked
    broker.check_bond_price(first, "105.78125")
    assert broker.bond_blocked and first.cancel_requested
    assert broker.send(Order("M2", "ACC", "ZBH27", BUY, 1, D("105.25"), "ZB", "H27")) == -1


def test_unknown_ticker_asks_for_leverage(window):
    w = window(kiwoom())
    w.add_ticker("CRM")
    w.broker.codes_for = lambda product: []
    w.select_ticker("CRM")
    assert w.base.value() == 5 and w.base_notice.text()
    w.base.setValue(4)
    assert w.base.value() == 4 and not w.base_notice.text()


def test_first_asset_is_recorded_when_rate_arrives_late(window):
    broker = kiwoom()
    w = window(broker)
    funds(broker, 10000)
    assert not w.history.items and "환율" in w.fund_notice.text()
    w.set_rate("1333.88", "2026-12-30", "출처")
    assert len(w.history.items) == 1 and not w.fund_notice.text()


def test_text_grows_with_window(window):
    w = window(kiwoom())

    def fit(width, height):
        w.resize(width, height)
        w.fit_window()
        return w.scale, w.body.direction()

    small, stacked = fit(1200, 1060)
    large, side_by_side = fit(3840, 2060)
    assert large > 2 * small and stacked != side_by_side
    assert fit(1200, 1060) == (small, stacked)  # 다시 줄여도 돌아온다


def test_short_tickers_use_five_character_products():
    assert [product_code("S", t) for t in ("NVDA", "ANT", "PG", "GOOGL")] == [
        "SNVDA", "SANT0", "SPG00", "SGOOG"]
    assert month_choices(["SANT0H27"], ["XANT0H27"], "ANT") == [
        ("H27", "", "SANT0H27", "XANT0H27")]
    assert split_code("SANT0H27") == ("S", "ANT", "H27")
    assert split_code("SIH27") is None and split_code("ESH27") is None  # 은, S&P


def test_balance_includes_positions_from_other_apps(window):
    broker = kiwoom()
    w = window(broker)
    w.add_ticker("GOOGL")
    broker.positions.emit("ACC", [])  # 읽힌 적 없는 빈 응답은 근거가 되지 않는다
    assert w.held is None
    w.side_buttons[BUY].click()
    fill(w)
    assert "이 프로그램 주문만" in w.balance_box.title()
    rows = [("SNVDAH27", 3, D("170.00")), ("XNVDAH27", -3, D("180.01")),
            ("SGOOGH27", -1, D("285.00")), ("ESH27", 1, D("7000"))]
    broker.positions.emit("ACC", rows)
    assert w.balance_box.title() == "잔고"
    assert [r[:4] for r in balance(w)] == [
        ["엔비디아-3월", "매수", "매수 3", "매도 3"], ["알파벳-3월", "매도", "매도 1", "-"]]
    assert any("SGOOGH27" in map(str, c) for c in broker.ocx.calls)  # 시세도 받는다
    w.side_buttons[BUY].click()  # 조회 뒤의 체결은 바로 더해진다
    fill(w)
    assert balance(w)[0][2:4] == ["매수 4", "매도 6"]
    broker.positions.emit("ACC", [])  # 영웅문에서 모두 청산
    assert balance(w) == []


def test_kiwoom_position_answer_is_parsed():
    broker, got, notes = kiwoom(), [], []
    broker.positions.connect(lambda *a: got.append(a))
    broker.message.connect(notes.append)
    rows = [{"종목코드": "SNVDAH27", "매도수구분": "2", "수량": "0001", "평균단가": "180.01"},
            {"종목코드": "XNVDAH27", "매도수구분": "매도", "수량": "3", "평균단가": "180.02"}]

    def answer(name, *args):
        if name.startswith("GetCommData"):
            return rows[args[2]].get(args[3], "") if args[2] < len(rows) else ""
        return len(rows)

    broker.ocx.dynamicCall = answer
    broker._on_tr("3003", "잔고|ACC", "opw30003", "rec")
    assert got == [("ACC", [("SNVDAH27", 1, D("180.01")), ("XNVDAH27", -3, D("180.02"))])]
    del rows[0]["평균단가"]
    broker._on_tr("3003", "잔고|ACC", "opw30003", "rec")
    assert len(got) == 1 and notes  # 못 읽으면 틀린 잔고 대신 안내


def test_entry_margin_is_kept_per_ticker(window):
    broker = kiwoom()
    w = window(broker)

    def total(margin):
        broker.funds.emit("ACC", "USD", {"deposit": D("20000.00"), "margin": D(margin)})
        return {r[0]: r[5] for r in balance(w)}

    def buy(ticker):
        w.ticker_buttons[ticker].click()
        w.on_quote(f"S{ticker}H27", D("179.99"), D("180.01"))
        w.base.setValue(5)
        w.side_buttons[BUY].click()
        fill(w)

    total("0.00")
    buy("NVDA")
    total("0.00")  # 아직 반영 전이면 기다린다
    assert w.before is not None
    assert total("4500.00") == {"엔비디아-3월": "$4,500.00"}
    buy("TSLA")
    assert total("8000.00") == {"엔비디아-3월": "$4,500.00", "테슬라-3월": "$3,500.00"}
    # 증거금률이 바뀌어도 진입할 때 값은 그대로다
    assert total("9000.00") == {"엔비디아-3월": "$4,500.00", "테슬라-3월": "$3,500.00"}

    # 껐다 켜도 남고, 다른 곳에서 산 종목은 나머지를 갖는다
    kiwoom_again = kiwoom()
    w = window(kiwoom_again)
    w.add_ticker("AAPL")
    kiwoom_again.positions.emit("ACC", [
        ("SNVDAH27", 1, D("180.01")), ("XNVDAH27", -3, D("180.01")),
        ("STSLAH27", 1, D("180.01")), ("XTSLAH27", -3, D("180.01")),
        ("SAAPLH27", 1, D("180.00"))])
    kiwoom_again.funds.emit("ACC", "USD", {"deposit": D("20000.00"), "margin": D("11600.00")})
    assert {r[0]: r[5] for r in balance(w)} == {
        "엔비디아-3월": "$4,500.00", "테슬라-3월": "$3,500.00", "애플-3월": "$3,600.00"}
    # 영웅문에서 수량을 바꾸면 저장값을 쓰지 않고 어림값으로 표시한다
    kiwoom_again.positions.emit("ACC", [
        ("SNVDAH27", 2, D("180.01")), ("STSLAH27", 1, D("180.01")),
        ("XTSLAH27", -3, D("180.01")), ("SAAPLH27", 1, D("180.00"))])
    shown = {r[0]: r[5] for r in balance(w)}
    assert shown["테슬라-3월"] == "$3,500.00" and shown["엔비디아-3월"].startswith("약")


def test_closing_updates_entry_margin(window):
    broker = kiwoom()
    w = window(broker)

    def total(margin):
        broker.funds.emit("ACC", "USD", {"deposit": D("20000.00"), "margin": D(margin)})
        return balance(w)

    total("0.00")
    w.main_qty.setValue(2)
    w.side_buttons[BUY].click()
    fill(w)
    assert total("9000.00")[0][5] == "$9,000.00"
    w.main_qty.setValue(1)
    w.price_mode.setCurrentIndex(app_module.MANUAL)
    w.price.setValue(180.01)
    w.side_buttons[SELL].click()
    fill(w)
    assert total("4600.00")[0][5] == "$4,500.00"  # 진입 증거금의 절반
    w.side_buttons[SELL].click()
    fill(w)
    assert total("0.00") == [] and not w.entry.items


def test_click_balance_pick_price_and_close_everything(window):
    broker = kiwoom()
    w = window(broker)
    broker.positions.emit("ACC", [
        ("SNVDAH27", 1, D("180.00")), ("XNVDAH27", -3, D("180.00")),
        ("STSLAH27", -2, D("400.00"))])
    assert not w.close_btn.isEnabled()
    w.balance.cellClicked.emit(1, 0)  # 다른 종목이면 그 종목 화면으로 바뀐다
    assert w.ticker == "TSLA" and w.closing == ("TSLA", "H27")
    w.balance.cellClicked.emit(0, 0)
    w.on_quote("SNVDAH27", D("181.00"), D("181.02"))
    assert w.ticker == "NVDA" and not w.close_btn.isEnabled()  # 가격을 아직 안 골랐다
    w.on_depth("SNVDAH27", [(D("181.02"), 5)], [(D("181.00"), 5)])
    w.books[0].cellClicked.emit(5, 2)
    assert "본주 1 매도 + 마이크로 3 매수" in w.close_btn.text() and "181.00" in w.close_btn.text()
    assert not any(b.isEnabled() for b in w.side_buttons.values())
    w.close_btn.click()
    assert [(o.code, o.side, o.qty, o.price) for o in w.active] == [
        ("SNVDAH27", SELL, 1, D("181.00")), ("XNVDAH27", BUY, 3, D("181.00"))]
    w.close_btn.click()  # 두 번 눌러도 한 번만 나간다
    assert len(w.sent) == 2 and not w.close_btn.isEnabled()
    fill(w)
    assert [r[0] for r in balance(w)] == ["테슬라-3월"]


def test_closing_selection_is_cleared(window):
    broker = kiwoom()
    w = window(broker)
    broker.positions.emit("ACC", [("SNVDAH27", 1, D("180.00"))])
    w.balance.cellClicked.emit(0, 0)
    w.on_quote("SNVDAH27", D("181.00"), D("181.02"))
    w.price.setValue(181)
    assert w.close_btn.isEnabled()
    w.ticker_buttons["TSLA"].click()
    assert w.closing is None and not w.close_btn.isEnabled()
    w.balance.cellClicked.emit(0, 0)
    w.price.setValue(181)
    broker.positions.emit("ACC", [])  # 그사이 영웅문에서 청산
    w.close_btn.click()
    assert not w.sent and balance(w) == []


def test_entry_buttons_return_after_cancelling_close(window):
    w = window(kiwoom())
    w.broker.positions.emit("ACC", [("SNVDAH27", 1, D("180.00"))])
    w.balance.cellClicked.emit(0, 0)
    w.on_quote("SNVDAH27", D("181.00"), D("181.02"))
    assert not w.side_buttons[BUY].isEnabled()
    w.balance.cellClicked.emit(0, 0)
    assert w.side_buttons[BUY].isEnabled() and w.closing is None


def test_stale_balance_answer_is_asked_again(window):
    broker = kiwoom()
    w = window(broker)
    old = [("SNVDAH27", 1, D("180.00"))]
    broker.positions.emit("ACC", old)
    w.balance.cellClicked.emit(0, 0)
    w.price.setValue(180)
    w.on_quote("SNVDAH27", D("180.00"), D("180.02"))
    w.request_positions()
    w.close_btn.click()
    fill(w)
    broker.positions.emit("ACC", old)  # 청산 전에 요청한 답이 늦게 왔다
    assert balance(w) == []


def test_market_toggle_sends_market_orders_when_spreads_are_tight(window):
    broker = kiwoom()
    w = window(broker)
    w.market.click()
    assert not w.side_buttons[BUY].isEnabled()  # 마이크로 시세가 아직 없다
    w.on_quote("XNVDAH27", D("180.00"), D("180.12"))
    assert not w.side_buttons[BUY].isEnabled() and "12틱" in w.market_notice.text()
    w.on_quote("XNVDAH27", D("180.00"), D("180.11"))
    assert w.side_buttons[BUY].isEnabled()  # 11틱까지 허용
    w.side_buttons[BUY].click()
    sent = [c[1] for c in broker.ocx.calls if c[0].startswith("SendOrder")]
    # 매수 2 / 매도 1, 가격 0, 거래구분 1(시장가)
    assert [(c[3], c[4], c[5], c[6], c[8]) for c in sent] == [
        (2, "SNVDAH27", 1, "0", "1"), (1, "XNVDAH27", 3, "0", "1")]
    assert [o.price for o in w.active] == [D("180.01"), D("180.00")]


def test_market_close_needs_no_price_and_rechecks_spread(window, monkeypatch):
    broker = kiwoom()
    w = window(broker)
    broker.positions.emit("ACC", [("SNVDAH27", 1, D("180.00")), ("XNVDAH27", -3, D("180.00"))])
    w.balance.cellClicked.emit(0, 0)
    w.on_quote("SNVDAH27", D("181.00"), D("181.02"))
    w.on_quote("XNVDAH27", D("181.00"), D("181.03"))
    w.market.click()
    assert w.closing and w.close_btn.isEnabled() and "시장가" in w.close_btn.text()
    w.confirm.setChecked(True)

    def widen(*_):
        w.on_quote("XNVDAH27", D("180.50"), D("181.03"))
        return True

    monkeypatch.setattr(w, "ask", widen)
    w.close_btn.click()
    assert not w.sent and "53틱" in w.status.text()
    w.on_quote("XNVDAH27", D("181.00"), D("181.03"))
    monkeypatch.setattr(w, "ask", lambda *_: True)
    w.close_btn.click()
    assert [(o.code, o.side, o.qty, o.market) for o in w.active] == [
        ("SNVDAH27", SELL, 1, True), ("XNVDAH27", BUY, 3, True)]


def test_market_off_returns_to_limit(window):
    w = window(kiwoom())
    w.price.setValue(150)
    w.market.click()
    assert w.price_mode.currentIndex() != app_module.MANUAL and not w.price.isEnabled()
    w.market.click()
    w.side_buttons[BUY].click()
    assert w.price.isEnabled() and not any(o.market for o in w.active)
    assert not window(kiwoom()).market.isChecked()


def shown_texts(w):
    from PyQt5 import QtWidgets as q
    texts = [w.windowTitle()]
    for x in w.findChildren(q.QWidget):
        for name in ("text", "title", "placeholderText", "toolTip"):
            if callable(getattr(x, name, None)):
                texts.append(getattr(x, name)())
        if isinstance(x, q.QComboBox):
            texts += [x.itemText(i) for i in range(x.count())]
        if isinstance(x, q.QTableWidget):
            texts += [x.item(r, c).text() for r in range(x.rowCount())
                      for c in range(x.columnCount()) if x.item(r, c)]
            texts += [x.horizontalHeaderItem(c).text() for c in range(x.columnCount())
                      if x.horizontalHeaderItem(c)]
    return texts + [row.label for row in w.chart.rows]


def test_kiwoom_codes_never_reach_the_screen(window, monkeypatch):
    import re
    broker = kiwoom()
    w = window(broker)
    asked = []
    monkeypatch.setattr(app_module.QMessageBox, "question",
                        lambda *a: asked.append(a[2]) or app_module.QMessageBox.Yes)

    def check():
        for text in [*shown_texts(w), *asked]:
            assert not re.search(r"[SX][A-Z][A-Z0-9]{3}|[FGHJKMNQUVXZ]\d\d|종목코드|NVDA|TSLA", text), text

    w.set_rate(1400)
    funds(broker, 10000, margin="0.00")
    check()
    assert w.book_titles[1].text() == "마이크로 엔비디아-3월"
    assert w.month.currentText() == "3월" and w.ticker_buttons["TSLA"].text() == "테슬라"
    w.confirm.setChecked(True)
    w.market.click()
    check()  # 마이크로 시세 없음 안내
    w.on_quote("XNVDAH27", D("179.90"), D("180.10"))
    check()  # 스프레드 초과 안내
    w.on_quote("XNVDAH27", D("179.99"), D("180.01"))
    check()
    w.side_buttons[BUY].click()
    check()
    assert "본주 엔비디아-3월  매수 1계약" in asked[0]
    assert w.table.item(1, 0).text() == "엔비디아-3월" and w.table.item(1, 1).text() == "마이크로 매도"
    fill(w)
    w.show_orders()
    funds(broker, "9995.04")
    assert w.trade_table.item(0, 1).text() == "엔비디아-3월"
    assert w.history_table.item(0, 1).text() == "엔비디아-3월"
    check()
    w.balance.cellClicked.emit(0, 0)
    check()
    broker.message.emit("SNVDAH27 취소 요청 실패 (코드 -300)")
    assert "본주 엔비디아-3월 취소 요청 실패" in w.status.text()
    check()


def test_names():
    from datetime import date
    from names import contract_name, find_ticker, month_text, readable
    assert contract_name("ANT", "H27") == "앤트로픽-3월" and contract_name("ZZZ", "M27") == "ZZZ-6월"
    assert readable("NVDA H27 본주 매수 1") == "엔비디아-3월 본주 매수 1"  # 예전 기록
    assert readable("SANT0H27 거부") == "본주 앤트로픽-3월 거부"
    assert [find_ticker(x) for x in ("엔비디아", "nvda", "없는회사")] == ["NVDA", "NVDA", ""]
    today = date(2026, 12, 31)
    assert [month_text(p, today) for p in ("H27", "Z27", "H28", "U26")] == ["3월", "27년 12월", "28년 3월", "9월"]


def test_kiwoom_profit_reading():
    from core import kiwoom_profit
    assert kiwoom_profit([D("70")], D("70")) == 70
    assert kiwoom_profit([D("7000")], D("70")) == 70  # 센트
    assert kiwoom_profit([D("-10"), D("-20")], D("-30")) == -30  # 건별
    assert kiwoom_profit([D("-10"), D("-30")], D("-30")) == -30  # 누적
    assert kiwoom_profit([D("85")], D("70")) == 85  # 평균단가 방식 차이는 키움 값
    assert kiwoom_profit([D("90000")], D("70")) is None and kiwoom_profit([], D("70")) is None


@pytest.mark.parametrize("told, shown", [
    (("105.00", "-31.50"), "+$68.54"), (("", ""), "+$65.04"), (("99999999", "-31.50"), "+$63.54")])
def test_close_uses_profit_told_by_kiwoom(window, told, shown):
    broker = kiwoom()
    w = window(broker)
    w.set_rate(1400)
    funds(broker, 10000, margin="0.00")
    w.side_buttons[BUY].click()
    fill(w)
    w.show_orders()
    funds(broker, 9995)
    w.balance.cellClicked.emit(0, 0)
    w.on_quote("SNVDAH27", D("181.00"), D("181.02"))
    w.price.setValue(181.01)
    w.close_btn.click()
    values = dict(zip(("SNVDAH27", "XNVDAH27"), told))
    fids = {9203: "7", 902: "0", 913: "체결", 935: "", 910: "181.01"}
    for number, (code, qty) in enumerate((("SNVDAH27", "1"), ("XNVDAH27", "3"))):
        found = {**fids, 9001: code, 9203: f"9{number}", 900: qty, 911: qty, 8018: values[code]}
        broker.ocx.dynamicCall = lambda _, fid, found=found: found[fid]
        broker._on_chejan("0", 0, "")
    del broker.ocx.dynamicCall
    funds(broker, 10060, margin="0.00")
    assert history_row(w)[4] == shown
    assert ("체결가로 계산한 손익" in w.status.text()) == (shown != "+$68.54")


def minute(hour, minutes, second=0):
    from datetime import datetime, timezone
    return int(datetime(2026, 12, 31, hour, minutes, second, tzinfo=timezone.utc).timestamp())


def test_stock_cost_uses_spot_of_the_same_minute():
    from carry import annual, compare_stock, expiry
    from datetime import datetime, timezone
    assert datetime.fromtimestamp(expiry("H27"), timezone.utc).date().isoformat() == "2027-03-19"
    bars = {minute(20, 4): 134.61, minute(18, 20): 134.26, minute(21, 0): 150.0}
    main = {"regularMarketTime": minute(18, 20, 24), "regularMarketPrice": 135.37}
    micro = {"regularMarketTime": minute(20, 4, 42), "regularMarketPrice": 135.75}
    cost = compare_stock("H27", {}, bars, [("본주", main), ("마이크로", micro)])
    assert (cost.spot, cost.future, cost.ok, round(cost.rate, 1)) == (134.61, 135.75, True, 3.9)
    assert round(annual(101, 100, expiry("H27") - 73 * 86400, "H27"), 6) == 5  # 1% x 5
    far = {"regularMarketTime": minute(20, 4), "regularMarketPrice": 140.0}
    assert not compare_stock("H27", {}, bars, [("본주", main), ("마이크로", far)]).ok
    late = {"regularMarketTime": minute(19, 0), "regularMarketPrice": 135.0}
    assert compare_stock("H27", {}, bars, [("본주", late)]) is None  # 같은 시각의 현물이 없다


def test_live_cost_needs_prices_of_the_same_moment():
    from carry import Cost, live_stock
    quotes = [("본주", (D("136.00"), D("136.10"))), ("마이크로", (D("136.00"), D("136.12")))]
    old, now = Cost(1, 1, "", 78, 4.0, ""), minute(20, 10)
    assert live_stock(old, (135.0, now - 11), quotes, now, "H27") is old
    live = live_stock(old, (135.0, now - 5), quotes, now, "H27")
    assert live.when == "실시간" and live.ok and 3.5 < live.rate < 4
    assert not live_stock(old, (125.0, now), quotes, now, "H27").ok


def test_spot_and_future_cannot_be_mixed_up(monkeypatch):
    import carry
    page = '{"chart":{"result":[{"meta":{"instrumentType":"FUTURE"}}]}}'
    monkeypatch.setattr(carry, "http", lambda *_: page)
    assert carry.fetch_stock("NVDA", "H27") is None


def test_short_note_rules():
    from datetime import date
    from carry import conversion_factor, coupon_dates
    # 2년, 5년물은 1개월 단위: 2027년 3월물의 3.75% 2028년 12월 말 만기
    assert conversion_factor(0.0375, date(2028, 12, 31), date(2027, 3, 1), True) == 0.9631
    assert coupon_dates(date(2028, 2, 29), date(2027, 3, 5)) == (date(2027, 2, 28), date(2027, 8, 31))


def test_bond_cost_recovers_a_known_financing_rate():
    from datetime import date
    from carry import accrued, bond_yield, cheapest, conversion_factor, delivery_month
    first, maturity = date(2027, 3, 1), date(2047, 3, 15)
    assert conversion_factor(0.06, maturity, first) == 1
    assert conversion_factor(0.04, maturity, first) == pytest.approx(
        bond_price(0.04, 0.06, 40), abs=1e-4)
    assert bond_yield(0.05, date(2046, 12, 31), 100, date(2026, 12, 31)) == pytest.approx(5)
    # 연 4%로 돈을 빌려 산 국채를 만기에 인도하면 본전인 선물 가격 -> 숨은 금리 4%
    on, settle, last, price = date(2026, 12, 29), date(2026, 12, 30), date(2027, 3, 31), 90.0
    paid, coupon_day = price + accrued(0.05, maturity, settle), date(2027, 3, 15)
    owed = paid * (1 + 0.04 * (last - settle).days / 365)
    owed -= 2.5 * (1 + 0.04 * (last - coupon_day).days / 365)
    future = (owed - accrued(0.05, maturity, last)) / conversion_factor(0.05, maturity, first)
    dear = (0.05, date(2048, 3, 15), 99.0)  # 비싼 국채는 고르지 않는다
    outside = (0.05, date(2056, 3, 15), 50.0)  # 인도할 수 없는 국채
    repo, _, chosen, *_ = cheapest([dear, outside, (0.05, maturity, price)], future, first, on, 180, 300)
    assert chosen == maturity and repo == pytest.approx(4)
    assert delivery_month(date(2026, 12, 31)) == first
    assert delivery_month(date(2027, 2, 25)) == date(2027, 6, 1)


def bond_price(coupon, rate, periods):
    v = 1 / (1 + rate / 2)
    return sum(coupon / 2 * v ** i for i in range(1, periods + 1)) + v ** periods


def test_bond_prices_are_closing_ones_and_cross_checked():
    from datetime import date
    from carry import BONDS, bond_day, parse_prices
    row = "<tr>" + "<td>{}</td>" * 8 + "</tr>"
    page = (row.format("A", "MARKET BASED BOND", "5.375%", "11/15/2056", "", "98.6", "98.59", "98.5625")
            + row.format("B", "MARKET BASED BOND", "5%", "05/15/2045", "", "94", "93", "0.000000")
            + row.format("C", "MARKET BASED NOTE", "5%", "05/15/2030", "", "94", "93", "94"))
    prices = parse_prices(page)
    assert prices[0] == (0.05375, date(2056, 11, 15), 98.5625, "A") and len(prices) == 2
    with pytest.raises(ValueError, match="다르다"):  # 다른 출처와 어긋나면 쓰지 않는다
        bond_day(BONDS[3], prices, date(2026, 12, 30), [5.60, 5.47], 4.46, 105, date(2027, 3, 1), {})


def test_carry_is_shown_with_leverage(window):
    from carry import Cost
    w = window(kiwoom())
    w.on_carry(("NVDA", "H27"), (Cost(134.61, 135.75, "12-31 20:04", 78, 4.0, "본주 4.0%"), (0, 0)))
    common = {"days": 90, "check": [5.47, 5.47, 5.47]}
    day = {"first": "2027-03-01",
           "ZB": {**common, "rate": -2.4, "safe": -1.0, "price": 70.47, "future": 105.28125,
                  "coupon": 3.0, "maturity": "2045-11-15", "factor": 0.6675},
           "UB": {**common, "rate": -1.5, "safe": -1.0, "price": 78.97, "future": 106.375,
                  "coupon": 4.0, "maturity": "2052-11-15", "factor": 0.7405}}
    w.on_carry("국채", {"2026-12-28": day, "2026-12-29": day, "2026-12-30": day})
    table = [[w.carry_table.item(r, c).text() for c in range(11)] for r in range(3)]
    assert table[0][8:10] == ["-5.0%", "-$136"]  # 135.75 x 100주 x 4% / 4
    colors = [w.carry_table.item(r, 9).foreground().color().name() for r in (0, 2)]
    assert colors == ["#ff6b74", "#6ea8ff"]  # 내는 이자, 받는 이자
    assert table[2][8:10] == ["+6.2 ~ +9.4%", "+$266 ~ +$399"]
    assert table[0][0] == "엔비디아-3월" and table[0][5:8] == ["-4.0%", "약 5배", "-20%"]
    assert table[2][0] == "미국채 울트라-3월" and table[2][5:8] == ["+1.0 ~ +1.5%", "약 25배", "+25 ~ +38%"]
    assert table[1][1] == "$105.57 (3% 2045년 11월 만기, 실제 $70.47)"
    assert "증거금 대비 연 -10.8%, 3개월마다 -2.7% (-$" in w.carry_line.text()  # 4% x 2.69배
    assert window(kiwoom()).bond_days  # 다시 켜도 남는다
