"""미국 주식선물 빠른 주문: 종목 선택 -> 레버리지 선택 -> 매수/매도 한 번."""
import sys
import time
from decimal import Decimal
from pathlib import Path

from PyQt5.QtCore import QSettings, Qt
from PyQt5.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout,
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from broker import KiwoomBroker, Order, SimBroker
from core import BUY, SELL, Plan, Position, leverage_of, opposite

SETTINGS_FILE = Path(__file__).with_name("settings.ini")
DEFAULT_TICKERS = ["NVDA", "TSLA"]
# 본주 1계약당 마이크로 최대 수. 5개부터는 마이크로만 사는 편이 비용과 증거금이 덜 든다.
MAX_MICRO = 4
MICRO_ONLY = MAX_MICRO + 1  # "마이크로만" 버튼 번호
TAKE, JOIN, MANUAL = range(3)  # 가격 방식

STYLE = """
QWidget { background: #14171c; color: #e6e8eb; font-size: 13px; }
QGroupBox { border: 1px solid #2c323b; border-radius: 6px; margin-top: 10px;
            padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; color: #98a1ad; }
QPushButton { background: #252b34; border: 1px solid #39414d; border-radius: 5px;
              padding: 7px 10px; }
QPushButton:hover { background: #303845; }
QPushButton:checked { background: #e6e8eb; color: #14171c; font-weight: bold; }
QPushButton:disabled { background: #1b1f26; color: #5d6673; }
QPushButton#buy, QPushButton#sell { font-size: 19px; font-weight: bold;
                                    color: white; border: none; }
QPushButton#buy { background: #c9323e; }
QPushButton#sell { background: #2467d1; }
QPushButton#buy:disabled, QPushButton#sell:disabled { background: #252b34;
                                                      color: #5d6673; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTableWidget {
    background: #1b1f26; border: 1px solid #39414d; border-radius: 4px;
    padding: 4px; }
QHeaderView::section { background: #1b1f26; color: #98a1ad; border: none;
                       padding: 4px; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1px solid #98a1ad;
                       border-radius: 3px; }
QCheckBox::indicator:checked { background: #ffb020; }
QLabel#big { font-size: 30px; font-weight: bold; }
QLabel#caption { color: #98a1ad; }
QLabel#warning { color: #ffb020; font-weight: bold; }
"""


def money_box(value, decimals=2, maximum=1_000_000, step=0.01):
    box = QDoubleSpinBox()
    box.setDecimals(decimals)
    box.setRange(0, maximum)
    box.setSingleStep(step)
    box.setValue(value)
    return box


def dec(box):
    return Decimal(f"{box.value():.{box.decimals()}f}")


def label(name="", text=""):
    widget = QLabel(text)
    widget.setObjectName(name)
    return widget


def make_table(headers, height):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.horizontalHeader().setStretchLastSection(True)
    table.setFixedHeight(height)
    return table


class Window(QWidget):
    def __init__(self, settings=None):
        super().__init__()
        self.setWindowTitle("미국 주식선물 빠른 주문")
        self.settings = settings or QSettings(str(SETTINGS_FILE), QSettings.IniFormat)
        self.broker = None
        self.ticker = ""
        self.quotes = {}  # 주문에 쓰는 시세. 종목을 바꾸거나 끊기면 비운다.
        self.marks = {}  # 잔고 평가용 마지막 시세
        self.sent = []  # 이번 실행에서 보낸 모든 주문
        self.active = []
        self.micro_per_main = 3
        self._build()
        tickers = self.settings.value("tickers") or DEFAULT_TICKERS
        for ticker in [tickers] if isinstance(tickers, str) else tickers:
            self.add_ticker(ticker)
        self.select_ticker(next(iter(self.ticker_buttons)))

    # ---------- 화면 ----------
    def _build(self):
        self.setStyleSheet(STYLE)
        self.mode = QComboBox()
        self.mode.addItems(["연습 (주문 안 나감)", "키움 OpenAPI-W"])
        self.connect_btn = QPushButton("접속")
        self.connect_btn.clicked.connect(self.connect_broker)
        self.account = QComboBox()
        self.account.setMinimumWidth(140)
        self.confirm = QCheckBox("주문 전 확인창")
        top = QHBoxLayout()
        for w in (self.mode, self.connect_btn, QLabel("계좌"), self.account):
            top.addWidget(w)
        top.addStretch()
        top.addWidget(self.confirm)

        # 1. 종목
        self.ticker_group = QButtonGroup(self)
        self.ticker_buttons = {}
        self.ticker_row = QHBoxLayout()
        self.new_ticker = QLineEdit()
        self.new_ticker.setPlaceholderText("티커 추가 후 Enter")
        self.new_ticker.setMaximumWidth(150)
        self.new_ticker.returnPressed.connect(self.on_new_ticker)
        ticker_line = QHBoxLayout()
        ticker_line.addLayout(self.ticker_row)
        ticker_line.addWidget(self.new_ticker)
        ticker_line.addStretch()
        self.main_code, self.micro_code = QComboBox(), QComboBox()
        self.main_quote, self.micro_quote = QLabel("-"), QLabel("-")
        code_grid = QGridLayout()
        rows = (("본주", self.main_code, self.main_quote),
                ("마이크로", self.micro_code, self.micro_quote))
        for row, (name, box, quote) in enumerate(rows):
            box.setEditable(True)
            box.setMinimumWidth(150)
            box.activated.connect(self.subscribe)
            box.lineEdit().returnPressed.connect(self.subscribe)
            code_grid.addWidget(QLabel(name), row, 0)
            code_grid.addWidget(box, row, 1)
            code_grid.addWidget(quote, row, 2)
        code_grid.setColumnStretch(2, 1)
        ticker_box = QGroupBox("1. 종목")
        ticker_layout = QVBoxLayout(ticker_box)
        ticker_layout.addLayout(ticker_line)
        ticker_layout.addLayout(code_grid)

        # 2. 레버리지: 본주 1계약당 마이크로 0~4계약
        self.leverage_group = QButtonGroup(self)
        leverage_row = QHBoxLayout()
        for n in range(MICRO_ONLY + 1):
            button = QPushButton()
            button.setCheckable(True)
            button.setChecked(n == self.micro_per_main)
            self.leverage_group.addButton(button, n)
            leverage_row.addWidget(button)
        self.leverage_group.buttonClicked[int].connect(self.set_leverage)
        self.main_qty = QSpinBox()
        self.main_qty.setRange(1, 1000)
        self.only_qty = QSpinBox()  # "마이크로만"일 때의 계약 수
        self.only_qty.setRange(1, 1000)
        self.qty_label = QLabel()
        self.price_mode = QComboBox()
        self.price_mode.addItems(["상대호가", "내 호가", "직접 입력"])
        self.price = money_box(0)
        self.base = money_box(5, 2, 100, 0.5)
        self.base.setMinimum(0.01)
        self.base_notice = label("warning")
        base_row = QHBoxLayout()
        self.base_label = QLabel()
        for w in (self.base_label, self.base, self.base_notice):
            base_row.addWidget(w)
        base_row.addStretch()
        size_row = QHBoxLayout()
        for w in (self.qty_label, self.main_qty, self.only_qty, QLabel("가격"),
                  self.price_mode, self.price):
            size_row.addWidget(w)
        size_row.addStretch()
        leverage_box = QGroupBox("2. 레버리지")
        leverage_layout = QVBoxLayout(leverage_box)
        leverage_layout.addLayout(base_row)
        leverage_layout.addLayout(leverage_row)
        leverage_layout.addLayout(size_row)

        # 3. 익스포저
        self.big_leverage, self.big_exposure = label("big"), label("big")
        self.big_cost = label("big")
        self.sub_leverage, self.sub_exposure = label("caption"), label("caption")
        self.sub_cost = label("caption")
        figures = QGridLayout()
        columns = (("레버리지", self.big_leverage, self.sub_leverage),
                   ("순 익스포저", self.big_exposure, self.sub_exposure),
                   ("왕복 거래비용", self.big_cost, self.sub_cost))
        for column, (title, big, sub) in enumerate(columns):
            figures.addWidget(label("caption", title), 0, column)
            figures.addWidget(big, 1, column)
            figures.addWidget(sub, 2, column)
            figures.setColumnStretch(column, 1)
        self.problems = label("warning")
        figure_box = QGroupBox("익스포저")
        figure_layout = QVBoxLayout(figure_box)
        figure_layout.addLayout(figures)
        figure_layout.addWidget(self.problems)

        # 4. 주문
        self.side_buttons = {}
        order_row = QHBoxLayout()
        for side, name in ((BUY, "buy"), (SELL, "sell")):
            button = QPushButton()
            button.setObjectName(name)
            button.setMinimumHeight(76)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setFocusPolicy(Qt.NoFocus)  # 스페이스/엔터로 잘못 눌리지 않게
            button.setAutoRepeat(False)
            button.clicked.connect(lambda _, s=side: self.send_orders(s))
            self.side_buttons[side] = button
            order_row.addWidget(button, 3)
        self.cancel_btn = QPushButton("미체결\n취소")
        self.cancel_btn.setMinimumHeight(76)
        self.cancel_btn.clicked.connect(self.cancel_orders)
        order_row.addWidget(self.cancel_btn, 1)

        self.warning = label("warning")
        self.balance = make_table(
            ["종목", "방향", "본주", "마이크로", "순 익스포저", "레버리지",
             "왕복 거래비용"], 95)
        for column in range(6):
            self.balance.setColumnWidth(column, 180 if column == 4 else 90)
        balance_box = QGroupBox("잔고 (이 프로그램에서 체결된 주문만)")
        QVBoxLayout(balance_box).addWidget(self.balance)
        self.table = make_table(["종목", "방향", "수량", "가격", "체결", "상태"], 100)

        self.main_fee = money_box(float(self.settings.value("main_fee", 1.99)))
        self.micro_fee = money_box(float(self.settings.value("micro_fee", 0.99)))
        setup = QFormLayout()
        setup.addRow("본주 편도 수수료($/계약)", self.main_fee)
        setup.addRow("마이크로 편도 수수료($/계약)", self.micro_fee)
        setup_box = QGroupBox("설정 (자동 저장)")
        setup_box.setLayout(setup)
        self.log = QPlainTextEdit(readOnly=True)
        bottom = QHBoxLayout()
        bottom.addWidget(setup_box)
        bottom.addWidget(self.log, 1)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        for w in (ticker_box, leverage_box, figure_box):
            layout.addWidget(w)
        layout.addLayout(order_row)
        layout.addWidget(self.warning)
        layout.addWidget(balance_box)
        layout.addWidget(self.table)
        layout.addLayout(bottom)
        self.resize(860, 900)

        self.price_mode.currentIndexChanged.connect(self.refresh)
        for box in (self.main_qty, self.only_qty, self.price):
            box.valueChanged.connect(self.refresh)
        self.base.valueChanged.connect(self.save_base)
        self.base.lineEdit().returnPressed.connect(self.save_base)
        for box in (self.main_fee, self.micro_fee):
            box.valueChanged.connect(self.save_fees)

    def note(self, text):
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")

    def save_base(self, *_):
        self.settings.setValue(f"{self.ticker}/base", self.base.value())
        self.refresh()

    def save_fees(self, *_):
        self.settings.setValue("main_fee", self.main_fee.value())
        self.settings.setValue("micro_fee", self.micro_fee.value())
        self.refresh()

    # ---------- 접속 ----------
    def connect_broker(self):
        try:
            broker = KiwoomBroker() if self.mode.currentIndex() else SimBroker()
        except (ImportError, RuntimeError) as error:
            QMessageBox.critical(self, "접속 실패", str(error))
            return
        self.connect_btn.setEnabled(False)
        self.mode.setEnabled(False)
        self.attach(broker)
        broker.connect_server()

    def attach(self, broker):
        self.broker = broker
        broker.connected.connect(self.on_connected)
        broker.disconnected.connect(self.on_disconnected)
        broker.quote.connect(self.on_quote)
        broker.order_changed.connect(lambda _: self.show_orders())
        broker.message.connect(self.note)

    def on_connected(self, accounts):
        self.account.clear()
        self.account.addItems(accounts)
        self.note("접속됨" if accounts else "접속됐지만 계좌 목록이 비어 있습니다.")
        self.select_ticker(self.ticker)

    def on_disconnected(self, reason):
        self.note(reason)
        self.account.clear()
        self.quotes.clear()  # 끊긴 뒤의 옛 시세로 주문하지 않도록
        if not self.has_open_orders():
            self.broker.close()
            self.broker = None
            self.connect_btn.setEnabled(True)
            self.mode.setEnabled(True)
        self.refresh()

    # ---------- 종목 / 시세 ----------
    def add_ticker(self, ticker):
        if ticker in self.ticker_buttons:
            return
        button = QPushButton(ticker)
        button.setCheckable(True)
        button.clicked.connect(lambda: self.select_ticker(ticker))
        self.ticker_group.addButton(button)
        self.ticker_buttons[ticker] = button
        self.ticker_row.addWidget(button)

    def on_new_ticker(self):
        ticker = self.new_ticker.text().strip().upper()
        self.new_ticker.clear()
        if ticker.isalnum():
            self.add_ticker(ticker)
            self.settings.setValue("tickers", list(self.ticker_buttons))
            self.select_ticker(ticker)

    def select_ticker(self, ticker):
        """종목을 고르면 코드 조회와 실시간 시세 연결까지 한 번에 한다."""
        self.ticker = ticker
        self.ticker_buttons[ticker].setChecked(True)
        self.quotes.clear()
        self.base.blockSignals(True)
        self.base.setValue(float(self.settings.value(f"{ticker}/base", 5)))
        self.base.blockSignals(False)
        found = {}
        for prefix, box in (("S", self.main_code), ("X", self.micro_code)):
            found[prefix] = self.broker.codes_for(prefix + ticker) if self.broker else []
            box.clear()
            box.addItems(found[prefix])
            if self.broker and not found[prefix]:
                box.setEditText(self.settings.value(f"{ticker}/{prefix}", ""))
                self.note(f"{prefix + ticker} 코드를 찾지 못했습니다. "
                          "저장된 코드를 쓰거나 직접 입력 후 Enter를 누르세요.")
        # 두 종목 모두에 있는 가장 앞 만기를 고른다.
        micros = {code[1:]: code for code in found["X"]}
        for code in found["S"]:
            if code[1:] in micros:
                self.main_code.setCurrentText(code)
                self.micro_code.setCurrentText(micros[code[1:]])
                break
        self.subscribe()

    def codes(self):
        return (self.main_code.currentText().strip().upper(),
                self.micro_code.currentText().strip().upper())

    def subscribe(self, *_):
        codes = self.codes()
        self.quotes.clear()
        if self.broker and any(codes):
            for prefix, code in zip("SX", codes):
                self.settings.setValue(f"{self.ticker}/{prefix}", code)
            # 다른 종목을 보고 있어도 보유 종목의 익스포저가 계속 갱신되게 한다.
            held = self.positions()
            held_codes = [o.code for o in self.sent if o.ticker in held]
            wanted = dict.fromkeys(c for c in (*codes, *held_codes) if c)
            self.broker.subscribe(list(wanted))
        self.refresh()

    def on_quote(self, code, bid, ask):
        self.quotes[code] = self.marks[code] = (bid, ask)
        self.refresh()

    # ---------- 계산 ----------
    def set_leverage(self, micro_per_main):
        self.micro_per_main = micro_per_main
        self.refresh()

    @property
    def micro_only(self):
        return self.micro_per_main == MICRO_ONLY

    def lead_code(self):
        """가격 기준이 되는 종목: 보통은 본주, 마이크로만 거래할 때는 마이크로."""
        return self.codes()[1 if self.micro_only else 0]

    def order_price(self, side):
        mode = self.price_mode.currentIndex()
        if mode == MANUAL:
            return dec(self.price)
        quote = self.quotes.get(self.lead_code())
        if not quote:
            return Decimal(0)
        bid, ask = quote
        return ask if (side == BUY) == (mode == TAKE) else bid

    def plan(self, side):
        bid, ask = self.quotes.get(self.lead_code(), (None, None))
        if self.micro_only:  # 틱 가치와 수수료가 마이크로 값인 한 다리 주문
            return Plan(
                side, self.only_qty.value(), 0, self.order_price(side),
                dec(self.base), dec(self.micro_fee), Decimal(0), bid, ask,
                main_tick_value=Decimal("0.1"))
        return Plan(
            side, self.main_qty.value(), self.main_qty.value() * self.micro_per_main,
            self.order_price(side), dec(self.base), dec(self.main_fee),
            dec(self.micro_fee), bid, ask)

    def positions(self):
        """현재 계좌에서 이 프로그램으로 체결된 잔고를 종목별로 묶는다."""
        account, held = self.account.currentText(), {}
        for order in self.sent:
            if order.account != account or not order.filled:
                continue
            signed = order.filled * (1 if order.side == BUY else -1)
            entry = held.setdefault(order.ticker, {"M": 0, "X": 0})
            entry[order.tag[0]] += signed
            if order.tag[0] == "M" or "code" not in entry:
                entry["code"] = order.code
            entry["price"] = order.price
        result = {}
        for ticker, entry in held.items():
            if entry["M"] or entry["X"]:
                # 아직 시세가 없으면 마지막 체결 주문의 가격으로 표시한다.
                bid, ask = self.marks.get(
                    entry["code"], (entry["price"], entry["price"]))
                result[ticker] = Position(
                    entry["M"], entry["X"],
                    Decimal(str(self.settings.value(f"{ticker}/base", 5))),
                    dec(self.main_fee), dec(self.micro_fee), bid, ask)
        return result

    def show_positions(self):
        positions = self.positions()
        self.balance.setRowCount(len(positions))
        for row, (ticker, p) in enumerate(positions.items()):
            cells = (ticker, p.side, f"{p.main:+d}", f"{p.micro:+d}",
                     f"{p.exposure:+,.0f}달러 ({p.shares:+d}주)",
                     f"{p.leverage:.2f}배", f"${p.total_cost:.2f}")
            for column, value in enumerate(cells):
                self.balance.setItem(row, column, QTableWidgetItem(value))

    def refresh(self, *_):
        for code, widget in zip(self.codes(), (self.main_quote, self.micro_quote)):
            quote = self.quotes.get(code)
            widget.setText(f"매수 {quote[0]}   매도 {quote[1]}" if quote else "시세 없음")
        self.base_label.setText(f"{self.ticker} 본주 레버리지(배)")
        self.base_notice.setText(
            "" if self.settings.contains(f"{self.ticker}/base")
            else "이 종목의 레버리지를 입력하고 Enter를 누르세요 (지금은 5배로 계산)")
        self.price.setEnabled(self.price_mode.currentIndex() == MANUAL)
        for n in range(MAX_MICRO + 1):
            self.leverage_group.button(n).setText(
                f"{leverage_of(dec(self.base), Decimal(n) / 10):.2f}배\n마이크로 {n}")
        self.leverage_group.button(MICRO_ONLY).setText(
            f"{dec(self.base):.2f}배\n마이크로만")
        self.qty_label.setText(
            "마이크로 계약 수" if self.micro_only else "본주 계약 수")
        self.main_qty.setVisible(not self.micro_only)
        self.only_qty.setVisible(self.micro_only)

        p = self.plan(BUY)
        self.big_leverage.setText(f"{p.leverage:.2f}배")
        legs = (f"마이크로 {p.main_qty}계약만" if self.micro_only
                else f"본주 {p.main_qty} : 마이크로 {p.micro_qty} 반대")
        self.sub_leverage.setText(
            f"{legs}\n"
            f"전체 증거금 약 ${p.margin:,.0f} 기준")
        self.big_exposure.setText(f"${p.net_exposure:,.0f}")
        parts = (f"마이크로 ${p.main_exposure:,.0f}" if self.micro_only else
                 f"본주 ${p.main_exposure:,.0f} − 마이크로 ${p.micro_exposure:,.0f}")
        self.sub_exposure.setText(
            f"{parts}\n"
            f"{p.net_shares:.0f}주 상당")
        if p.total_cost is None:
            self.big_cost.setText(f"${p.fees:.2f}+")
            self.sub_cost.setText("수수료만 계산됨\n시세를 받으면 스프레드 포함")
        else:
            self.big_cost.setText(f"${p.total_cost:.2f}")
            self.sub_cost.setText(
                f"수수료 ${p.fees:.2f} + 스프레드 ${p.spread_cost:.2f}\n"
                f"손익분기 {p.breakeven_ticks:.1f}틱")

        self.show_positions()
        busy = self.has_open_orders()
        errors = p.errors()
        self.problems.setText(" ".join(errors) if self.broker else "먼저 접속하세요.")
        for side, button in self.side_buttons.items():
            price = self.order_price(side)
            legs = (f"마이크로 {p.main_qty}계약만" if self.micro_only else
                    f"본주 {p.main_qty} {side} + 마이크로 {p.micro_qty} {opposite(side)}"
                    if p.micro_qty else f"본주 {p.main_qty}계약만")
            button.setText(f"{side}  {price if price else '-'}\n{legs}")
            button.setEnabled(
                bool(self.account.currentText()) and not busy
                and not self.plan(side).errors())
        self.cancel_btn.setEnabled(busy)

    # ---------- 주문 ----------
    def has_open_orders(self):
        return any(not o.done for o in self.active)

    def cautions(self, plan):
        found = []
        main, micro = self.codes()
        if plan.micro_qty and main[1:] != micro[1:]:
            found.append("두 종목코드의 티커 또는 만기가 달라 보입니다.")
        quote = self.quotes.get(self.lead_code())
        if not quote:
            found.append("실시간 시세 없이 주문합니다.")
        elif abs(plan.price - quote[0]) > quote[0] * Decimal("0.03"):
            found.append(f"주문 가격이 현재 호가({quote[0]})와 3% 넘게 차이 납니다.")
        return found

    def send_orders(self, side):
        plan, micro = self.plan(side), self.codes()[1]
        account = self.account.currentText()
        if plan.errors() or self.has_open_orders() or not account:
            return
        lead = self.lead_code()
        if not lead or (plan.micro_qty and not micro):
            self.note("종목코드를 입력하세요.")
            return
        stamp = str(time.time_ns())
        kind = "X" if self.micro_only else "M"
        orders = [Order(kind + stamp, account, lead, side, plan.main_qty, plan.price,
                        self.ticker)]
        if plan.micro_qty:
            orders.append(Order("X" + stamp, account, micro, opposite(side),
                                plan.micro_qty, plan.price, self.ticker))
        cautions = self.cautions(plan)
        if (self.confirm.isChecked() or cautions) and not self.ask(orders, cautions):
            return
        self.active = orders
        self.sent += orders
        for i, order in enumerate(orders):
            if self.broker.send(order) != 0:
                self.note(f"{order.code} 주문 {order.status}")
                for rest in orders[i + 1:]:
                    rest.status, rest.done = "보내지 않음", True
                break
        for order in orders:
            self.note(f"{order.code} {order.side} {order.qty} @ {order.price} "
                      f"{order.status}")
        self.show_orders()

    def ask(self, orders, cautions):
        text = "\n".join(f"{o.code}  {o.side} {o.qty}계약  지정가 ${o.price}"
                         for o in orders)
        text = f"계좌 {orders[0].account}\n\n{text}"
        if cautions:
            text += "\n\n[주의]\n" + "\n".join(cautions)
        return QMessageBox.question(
            self, "주문 확인", text, QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No) == QMessageBox.Yes

    def cancel_orders(self):
        for order in self.active:
            if not order.done and not order.cancel_requested:
                self.broker.cancel(order)

    def show_orders(self):
        self.table.setRowCount(len(self.active))
        for row, o in enumerate(self.active):
            cells = (o.code, o.side, o.qty, o.price, o.filled, o.status)
            for column, value in enumerate(cells):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))
        ratios = {Decimal(o.filled) / o.qty for o in self.active}
        self.warning.setText(
            "한쪽만 체결되어 레버리지가 계획과 다릅니다." if len(ratios) > 1 else "")
        self.refresh()

    def closeEvent(self, event):
        if self.has_open_orders() and QMessageBox.question(
                self, "종료", "미체결 주문이 남아 있습니다. 프로그램을 닫아도 "
                "주문은 취소되지 않습니다. 닫을까요?") != QMessageBox.Yes:
            event.ignore()
            return
        if self.broker:
            self.broker.close()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = Window()
    window.show()
    sys.exit(app.exec_())
