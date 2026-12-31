"""미국 주식선물 빠른 주문: 종목 선택 -> 레버리지 선택 -> 매수/매도 한 번."""
import json
import re
import sys
import threading
import time
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from PyQt5.QtCore import QSettings, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QValidator
from PyQt5.QtWidgets import (
    QApplication, QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QMessageBox,
    QPushButton, QSizePolicy, QSpinBox, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from broker import KiwoomBroker, Order, SimBroker
from core import (
    BUY, SELL, Leg, Plan, Position, leverage_of, mark_price, opposite, traded_margin,
    traded_profit, kiwoom_profit, with_real_margin)
from carry import bond_cost, delivery_month, fetch_bonds, fetch_stock, live_stock
from chart import ProfitChart, money
from contracts import (
    BONDS, MONTHS, month_choices, month_order, month_part, parse_price, price_text, product, product_code, split_code)
from entry import EntryMargins
from history import History, Snapshot, Store, Trade
from margins import DEFAULT, fetch_margins
from names import (
    NAMES, contract_name, find_ticker, leg_kind, leg_name, month_text, readable, split_label,
    stock_name)
from orderbook import OrderBook
from rates import fetch_rate

SETTINGS_FILE = Path(__file__).with_name("settings.ini")
HISTORY_FILE = Path(__file__).with_name("history.jsonl")
TRADES_FILE = Path(__file__).with_name("trades.jsonl")
DEFAULT_TICKERS = ["NVDA", "TSLA"]
# 본주 1계약당 마이크로 최대 수. 5개부터는 마이크로만 사는 편이 비용과 증거금이 덜 든다.
MAX_MICRO = 4
MICRO_ONLY = MAX_MICRO + 1  # "마이크로만" 버튼 번호
TAKE, JOIN, MANUAL = range(3)  # 가격 방식
MAX_SPREAD = 11  # 시장가를 허용하는 종목별 매수/매도 호가 차이(틱)
TICK = Decimal("0.01")
GAIN, LOSS = QColor("#ff6b74"), QColor("#6ea8ff")  # 이익 빨강, 손실 파랑

STYLE = """
QWidget { background: #14171c; color: #f2f4f7; font-size: 15px;
          font-family: "Malgun Gothic", "맑은 고딕", "WenQuanYi Zen Hei"; }
QGroupBox { border: 1px solid #3a424e; border-radius: 6px; margin-top: 12px;
            padding-top: 12px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; color: #b9c1cc; }
QPushButton { background: #252b34; border: 1px solid #39414d; border-radius: 5px;
              padding: 7px 10px; }
QPushButton:hover { background: #303845; }
QPushButton:checked { background: #f2f4f7; color: #14171c; font-weight: bold; }
QPushButton:disabled { background: #1b1f26; color: #8d97a5; }
QPushButton#buy, QPushButton#sell { font-size: 21px; font-weight: bold;
                                    color: white; border: none; }
QPushButton#buy { background: #c9323e; }
QPushButton#sell { background: #2467d1; }
QPushButton#buy:disabled, QPushButton#sell:disabled { background: #252b34;
                                                      color: #8d97a5; }
QPushButton#connect { background: #ffb020; color: #14171c; font-weight: bold; }
QPushButton#connect:disabled { background: #1b1f26; color: #8d97a5; }
QPushButton#market:checked { background: #ffb020; color: #14171c; }
QPushButton#close { background: #ffb020; color: #14171c; font-weight: bold;
                    font-size: 17px; padding: 10px; }
QPushButton#close:disabled { background: #252b34; color: #b9c1cc; }
QPushButton#cancel { background: #5a2a2f; padding: 2px; margin: 2px 6px; }
QPushButton#cancel:hover { background: #7a353c; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget {
    background: #1b1f26; border: 1px solid #39414d; border-radius: 4px;
    padding: 4px; }
QHeaderView::section { background: #1b1f26; color: #b9c1cc; border: none;
                       padding: 4px 8px; }
QTableWidget::item { padding: 0 8px; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1px solid #b9c1cc;
                       border-radius: 3px; }
QCheckBox::indicator:checked { background: #ffb020; }
QLabel#big { font-size: 34px; font-weight: bold; }
QLabel#money { font-size: 21px; font-weight: bold; }
QTabBar::tab { background: #1b1f26; padding: 7px 22px; }
QTabBar::tab:selected { background: #39414d; font-weight: bold; }
QTabWidget::pane { border: none; }
QLabel#caption { color: #b9c1cc; }
QLabel#warning { color: #ffb020; font-weight: bold; }
"""


def scaled_style(scale):
    return re.sub(r"(\d+)px", lambda m: f"{max(round(int(m[1]) * scale), 1)}px", STYLE)


def money_box(value, decimals=2, maximum=1_000_000, step=0.01):
    box = QDoubleSpinBox()
    box.setDecimals(decimals)
    box.setRange(0, maximum)
    box.setSingleStep(step)
    box.setValue(value)
    return box


class PriceBox(QDoubleSpinBox):
    """주문 가격 칸. 국채는 105'09처럼 32분의 1 단위로 보여주고 받는다."""

    ticker = ""

    def set_ticker(self, ticker):
        self.ticker = ticker
        self.setDecimals(product(ticker).decimals)
        self.setSingleStep(float(product(ticker).tick))

    def textFromValue(self, value):
        if self.ticker in BONDS:
            return price_text(self.ticker, Decimal(value))
        return super().textFromValue(value)

    def valueFromText(self, text):
        return float(parse_price(text) or 0) if "'" in text else super().valueFromText(text)

    def validate(self, text, position):
        if self.ticker in BONDS and re.fullmatch(r"\d+'\d{0,3}", text):
            return (QValidator.Acceptable if parse_price(text) else QValidator.Intermediate,
                    text, position)
        return super().validate(text, position)


def dec(box):
    return Decimal(f"{box.value():.{box.decimals()}f}")


def label(name="", text=""):
    widget = QLabel(text)
    widget.setObjectName(name)
    return widget


def leverage_text(value):
    """주문 전 배수. 딱 떨어지면 정수, 아니면 어림값임을 알 수 있게 '약'을 붙인다."""
    value = round(Decimal(value), 6)
    return f"{value:.0f}배" if value == int(value) else f"약 {value:.1f}배"


def signed_dollars(value):
    return f"{'+' if value > 0 else '-' if value < 0 else ''}${abs(value):,.2f}"


def fill_text(ticker, average):
    """평균 체결가."""
    return price_text(ticker, average if ticker in BONDS else average.quantize(TICK))


def order_state(order):
    if order.filled >= order.qty:
        return "체결"
    if order.done or order.cancel_requested:
        partial = f" ({order.filled}/{order.qty} 체결)" if order.filled else ""
        return order.status + partial
    return f"일부 체결 {order.filled}/{order.qty}" if order.filled else "미체결"


def make_table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def whole_dollars(value):
    return f"{'-' if value < 0 else '+'}${abs(value):,.0f}"


class Window(QWidget):
    rate_found = pyqtSignal(object, str, str)
    margins_found = pyqtSignal(object)
    carry_found = pyqtSignal(object, object)  # (티커, 월물) 또는 "국채", 결과

    def __init__(self, settings=None):
        super().__init__()
        self.setWindowTitle("미국 주식선물 빠른 주문")
        self.settings = settings or QSettings(str(SETTINGS_FILE), QSettings.IniFormat)
        self.broker = None
        self.ticker = ""
        self.quotes = {}  # 주문에 쓰는 시세. 종목을 바꾸거나 끊기면 비운다.
        self.marks = {}  # 잔고 평가용 마지막 호가
        self.lasts = {}  # 잔고 평가용 현재가
        self.seen_fills = {}  # 주문 tag -> 현재가에 반영한 체결 수량
        self.sent = []  # 이번 실행에서 보낸 모든 주문
        self.active = []
        self.picked = None  # 호가창에서 고른 매수/매도
        self.auto_mode = TAKE  # 직접 입력을 풀면 돌아갈 가격 방식
        self.history, self.trades = History(), Store()
        self.funds = {}  # 통화 -> 마지막 조회값
        self.funds_new = set()  # 이번 요청에서 응답이 온 통화
        self.record_tries = 0
        self.pending = []  # 다음 조회 결과와 함께 기록할 거래
        self.recorded = None  # 이미 기록 예약한 주문 묶음
        # 편도 수수료($/계약). 체결 통보에 키움 값이 오면 그 값으로 바뀐다.
        self.fees = {"M": Decimal(self.settings.value("fee_M", "1.99")),
                     "X": Decimal(self.settings.value("fee_X", "0.99")),
                     "B": Decimal(self.settings.value("fee_B", "7.5"))}  # 국채
        saved = json.loads(self.settings.value("margins", "null"))
        self.margins, self.margins_when = saved or [DEFAULT, "2026-12-31 (저장된 값)"]
        self.contract_margins = {}  # 종목코드 -> API가 알려준 월물별 (위탁, 유지)
        self.prices = {}  # 티커 -> 마지막 본주 중간 호가
        self.name_products()
        self.margins_found.connect(self.on_margins)
        self.margins_timer = QTimer(self)  # 켜 둔 채로도 매일 새 값이 되게 6시간마다
        self.margins_timer.timeout.connect(self.load_margins)
        self.margins_timer.start(21_600_000)
        self.usd_divide = 1  # 키움 달러 금액이 센트로 오면 100
        self.rate = Decimal(str(self.settings.value("rate", "0")))
        self.rate_found.connect(self.set_rate)
        self.rate_timer = QTimer(self)
        self.rate_timer.timeout.connect(self.load_rate)
        self.rate_timer.start(3_600_000)
        self.online = False  # start_feeds()를 부르기 전에는 인터넷 조회를 하지 않는다
        self.carry, self.live_rates = {}, {}  # (티커, 월물) -> 이자 비용, 최근 실시간 값들
        self.bond_days = json.loads(self.settings.value("bond_days", "{}"))
        self.carry_busy = set()
        self.carry_found.connect(self.on_carry)
        self.carry_timer = QTimer(self)
        self.carry_timer.timeout.connect(lambda: self.load_carry([self.ticker]))
        self.carry_timer.start(30_000)
        self.carry_all_timer = QTimer(self)
        self.carry_all_timer.timeout.connect(self.load_all_carry)
        self.carry_all_timer.start(1_800_000)
        self.held = None  # 키움이 알려준 잔고. 아직 못 받았으면 None
        self.counted = {}  # 주문 tag -> 위 잔고에 이미 들어간 체결 수량
        self.held_codes = []  # 잔고에 있는 종목코드
        self.leg_codes = {}  # (티커, 월물) -> {"M": 본주 코드, "X": 마이크로 코드}
        self.closing = None  # 잔고에서 고른 (티커, 월물)
        self.asked_fills = None  # 잔고를 요청한 시점의 체결 수량
        self.entry = EntryMargins()
        self.before = None  # 마지막 주문 직전의 증거금 상태
        self.settle_tries = 0
        # 증거금이 바뀌면(시세, 증거금률) 주문 직전 값도 낡으므로 가끔 다시 받는다.
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_funds)
        self.refresh_timer.start(60_000)
        self.positions_timer = QTimer(self)
        self.positions_timer.setSingleShot(True)
        self.positions_timer.timeout.connect(self.request_positions)
        self.funds_timer = QTimer(self)
        self.funds_timer.setSingleShot(True)
        self.funds_timer.timeout.connect(self.request_funds)
        self.micro_per_main = 3
        self._build()
        tickers = self.settings.value("tickers") or DEFAULT_TICKERS
        for ticker in [*([tickers] if isinstance(tickers, str) else tickers), *BONDS]:
            self.add_ticker(ticker)
        self.select_ticker(next(iter(self.ticker_buttons)))

    # ---------- 화면 ----------
    def _build(self):
        self.mode = QComboBox()
        self.mode.addItems(["연습 (주문 안 나감)", "키움 OpenAPI-W"])
        self.connect_btn = QPushButton("접속")
        self.connect_btn.setObjectName("connect")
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
        self.new_ticker.setPlaceholderText("종목 추가 후 Enter")
        self.new_ticker.returnPressed.connect(self.on_new_ticker)
        self.bond_row = QHBoxLayout()
        self.bond_row.addWidget(QLabel("국채"))
        ticker_line = QHBoxLayout()
        ticker_line.addLayout(self.ticker_row)
        ticker_line.addWidget(self.new_ticker)
        ticker_line.addStretch()
        self.month = QComboBox()
        self.month.setMinimumWidth(170)
        self.month.activated.connect(self.on_month)
        self.book_toggle = QPushButton("호가창")
        self.book_toggle.setCheckable(True)
        self.book_toggle.setChecked(self.settings.value("book", "1") == "1")
        self.book_toggle.toggled.connect(self.toggle_book)
        for w in (QLabel("월물"), self.month, self.book_toggle):
            ticker_line.addWidget(w)
        # 키움 종목코드는 내부에서만 쓰고 화면에 붙이지 않는다.
        self.main_code, self.micro_code = QComboBox(), QComboBox()
        self.main_quote, self.micro_quote = QLabel("-"), QLabel("-")
        quote_grid, self.quote_titles = QGridLayout(), []
        for box in (self.main_code, self.micro_code):
            box.setEditable(True)
        for row, (name, quote) in enumerate((("본주", self.main_quote),
                                             ("마이크로", self.micro_quote))):
            title = QLabel(name)
            self.quote_titles.append(title)
            quote_grid.addWidget(title, 0, row * 2)
            quote_grid.addWidget(quote, 0, row * 2 + 1)
            quote_grid.setColumnStretch(row * 2 + 1, 1)
        ticker_box = QGroupBox("1. 종목")
        ticker_layout = QVBoxLayout(ticker_box)
        self.bond_row.addStretch()
        ticker_layout.addLayout(ticker_line)
        ticker_layout.addLayout(self.bond_row)
        ticker_layout.addLayout(quote_grid)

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
        self.market = QPushButton("시장가")  # 실수로 켜진 채 시작하지 않게 저장하지 않는다
        self.market.setObjectName("market")
        self.market.setCheckable(True)
        self.market.setFocusPolicy(Qt.NoFocus)
        self.market.toggled.connect(self.on_market)
        self.market_notice = label("caption")
        self.price_mode = QComboBox()
        self.price_mode.addItems(["상대호가", "내 호가", "직접 입력"])
        self.price = PriceBox()
        self.price.setRange(0, 1_000_000)
        self.base = QSpinBox()  # 증거금표에 없는 종목에서만 보인다
        self.base.setRange(1, 50)
        self.base_notice = label("warning")
        base_row = QHBoxLayout()
        self.base_label = QLabel()
        for w in (self.base_label, self.base, self.base_notice):
            base_row.addWidget(w)
        base_row.addStretch()
        size_row = QHBoxLayout()
        self.price_widgets = [self.price_mode, self.price]
        for w in (self.qty_label, self.main_qty, self.only_qty, self.market, QLabel("가격"),
                  self.price_mode, self.price):
            size_row.addWidget(w)
        for text, ticks in (("▲", 1), ("▼", -1)):
            button = QPushButton(text)
            button.setAutoRepeat(True)  # 누르고 있으면 계속 움직인다
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(lambda _, n=ticks: self.step_price(n))
            self.price_widgets.append(button)
            size_row.addWidget(button)
        self.release_btn = QPushButton("선택 해제")
        self.release_btn.setFocusPolicy(Qt.NoFocus)
        self.release_btn.clicked.connect(self.release_price)
        size_row.addWidget(self.release_btn)
        size_row.addStretch()
        leverage_box = QGroupBox("2. 레버리지")
        leverage_layout = QVBoxLayout(leverage_box)
        leverage_layout.addLayout(base_row)
        leverage_layout.addLayout(leverage_row)
        leverage_layout.addLayout(size_row)
        leverage_layout.addWidget(self.market_notice)

        # 3. 익스포저
        self.big_leverage, self.big_exposure = label("big"), label("big")
        self.big_cost, self.big_margin = label("big"), label("big")
        self.sub_margin = label("caption")
        self.sub_leverage, self.sub_exposure = label("caption"), label("caption")
        self.sub_cost = label("caption")
        figures = QGridLayout()
        figures.setHorizontalSpacing(24)
        columns = (("레버리지", self.big_leverage, self.sub_leverage),
                   ("순 익스포저", self.big_exposure, self.sub_exposure),
                   ("필요 증거금 (위탁)", self.big_margin, self.sub_margin),
                   ("예상 왕복 거래비용", self.big_cost, self.sub_cost))
        for column, (title, big, sub) in enumerate(columns):
            figures.addWidget(label("caption", title), 0, column)
            figures.addWidget(big, 1, column)
            figures.addWidget(sub, 2, column)
            figures.setColumnStretch(column, 1)
        self.carry_line = label("caption")
        self.carry_line.setWordWrap(True)
        self.problems = label("warning")
        figure_box = QGroupBox("익스포저")
        figure_layout = QVBoxLayout(figure_box)
        figure_layout.addLayout(figures)
        figure_layout.addWidget(self.carry_line)
        figure_layout.addWidget(self.problems)

        # 4. 주문
        self.side_buttons = {}
        order_row = QHBoxLayout()
        for side, name in ((BUY, "buy"), (SELL, "sell")):
            button = QPushButton()
            button.setObjectName(name)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setFocusPolicy(Qt.NoFocus)  # 스페이스/엔터로 잘못 눌리지 않게
            button.setAutoRepeat(False)
            button.clicked.connect(lambda _, s=side: self.send_orders(s))
            self.side_buttons[side] = button
            order_row.addWidget(button, 3)

        self.warning = label("warning")
        self.balance = make_table(
            ["종목", "방향", "본주", "마이크로", "레버리지", "증거금",
             "손익", "손익률"])
        self.balance_box = QGroupBox("잔고")
        self.balance.setFocusPolicy(Qt.NoFocus)
        self.balance.setSelectionMode(QTableWidget.NoSelection)
        self.balance.cellClicked.connect(self.choose_position)
        self.close_btn = QPushButton()
        self.close_btn.setObjectName("close")
        self.close_btn.setFocusPolicy(Qt.NoFocus)
        self.close_btn.clicked.connect(self.close_position)
        balance_layout = QVBoxLayout(self.balance_box)
        balance_layout.addWidget(self.balance)
        balance_layout.addWidget(self.close_btn)
        self.table = make_table(["종목", "방향", "수량", "가격", "상태", ""])
        for table in (self.balance, self.table):
            table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        orders_box = QGroupBox("주문 상태")
        QVBoxLayout(orders_box).addWidget(self.table)

        self.status = label("caption")  # 마지막 안내 한 줄
        self.status.setWordWrap(True)

        outer = QVBoxLayout(self)
        outer.setSizeConstraint(QLayout.SetNoConstraint)  # 큰 글자일 때도 창을 줄일 수 있게
        self.setMinimumSize(1160, 660)
        outer.addLayout(top)
        outer.addLayout(self._build_funds())
        tabs = QTabWidget()
        order_page = QWidget()
        tabs.addTab(order_page, "주문")
        tabs.addTab(self._build_trades(), "거래 내역")
        tabs.addTab(self._build_assets(), "손익")
        tabs.addTab(self._build_margins(), "증거금")
        tabs.addTab(self._build_carry(), "이자 비용")
        outer.addWidget(tabs, 1)
        outer.addWidget(self.status)
        page_columns = QHBoxLayout(order_page)
        page_columns.setContentsMargins(0, 6, 0, 0)
        # 넓은 창에서는 주문 | 잔고 | 호가창, 좁은 창에서는 주문 아래에 잔고를 둔다.
        self.body = QBoxLayout(QBoxLayout.TopToBottom)
        page_columns.addLayout(self.body, 1)
        page_columns.addWidget(self._build_books())
        controls, tables = QVBoxLayout(), QVBoxLayout()
        for w in (ticker_box, leverage_box, figure_box):
            controls.addWidget(w)
        controls.addLayout(order_row)
        controls.addWidget(self.warning)
        controls.addStretch()
        tables.addWidget(self.balance_box, 1)
        tables.addWidget(orders_box, 1)
        self.body.addLayout(controls)
        self.body.addLayout(tables, 1)
        self.scale = None
        self.resize_timer = QTimer(self)  # 끌어서 조절하는 동안 매번 다시 그리지 않게
        self.resize_timer.setSingleShot(True)
        self.resize_timer.timeout.connect(self.fit_window)
        self.resize(1200, 1060)
        self.fit_window()

        self.price_mode.currentIndexChanged.connect(self.on_price_mode)
        self.price.valueChanged.connect(self.on_price_edited)
        self.account.currentIndexChanged.connect(self.on_account_changed)
        self.show_funds()
        self.show_history()
        for box in (self.main_qty, self.only_qty):
            box.valueChanged.connect(self.refresh)
        self.base.setKeyboardTracking(False)
        self.base.valueChanged.connect(self.save_base)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_timer.start(80)

    def fit_window(self):
        """창 크기에 맞춰 글자와 칸을 함께 키우고, 넓으면 좌우로 배치한다."""
        width, height = self.width(), self.height()
        wide = width > height * 1.3
        self.body.setDirection(
            QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
        base = (1800, 940) if wide else (1200, 1220)
        scale = round(min(max(min(width / base[0], height / base[1]), 0.65), 2.5), 2)
        if scale == self.scale:
            return
        self.scale = scale
        self.setStyleSheet(scaled_style(scale))
        self.books_panel.setFixedWidth(round(280 * scale))
        for book in self.books:
            book.set_row_height(round(27 * scale))
        for table in (self.balance, self.table, self.trade_table, self.history_table,
                      self.carry_table, self.margin_table):
            table.verticalHeader().setDefaultSectionSize(round(34 * scale))
        for button in self.side_buttons.values():
            button.setFixedHeight(round(84 * scale))
        for box, size in ((self.account, 150), (self.month, 175),
                          (self.new_ticker, 175)):
            box.setMinimumWidth(round(size * scale))

    def _build_funds(self):
        grid = QGridLayout()
        self.fund_labels = {}
        titles = (("krw", "원화"), ("usd", "달러"), ("total", "총 자산"),
                  ("margin", "묶인 증거금"), ("maintenance", "필요 유지증거금"),
                  ("available", "주문 가능(달러)"))
        for column, (key, title) in enumerate(titles):
            grid.addWidget(label("caption", title), 0, column)
            self.fund_labels[key] = label("money", "-")
            grid.addWidget(self.fund_labels[key], 1, column)
            grid.setColumnStretch(column, 1)
        reload_btn = QPushButton("새로고침")
        reload_btn.clicked.connect(self.request_funds)
        grid.addWidget(reload_btn, 0, len(titles), 2, 1)
        self.fund_notice = label("warning")
        grid.addWidget(self.fund_notice, 2, 0, 1, len(titles) + 1)
        return grid

    def _build_books(self):
        self.books_panel = QWidget()
        layout = QVBoxLayout(self.books_panel)
        layout.setContentsMargins(6, 0, 0, 0)
        self.books, self.book_titles = [], []
        for _ in range(2):  # 본주, 마이크로
            title, book = QLabel(), OrderBook()
            book.picked.connect(
                lambda price, side, own=book: self.pick(own, price, side))
            book.stepped.connect(self.step_price)
            layout.addWidget(title)
            layout.addWidget(book)
            self.book_titles.append(title)
            self.books.append(book)
        layout.addWidget(label("caption", "왼쪽 칸 매도, 오른쪽 칸 매수로 입력\n휠이나 ↑↓ 키로 1틱씩 조절"))
        layout.addStretch()
        self.books_panel.setVisible(self.book_toggle.isChecked())
        return self.books_panel

    def toggle_book(self, shown):
        self.settings.setValue("book", "1" if shown else "0")
        self.books_panel.setVisible(shown)

    def pick(self, book, price, side):
        """호가창에서 누른 방향과 가격을 입력한다. 주문은 매수/매도 버튼으로 낸다."""
        if self.market.isChecked():
            self.note("시장가가 켜져 있어 가격을 고르지 않습니다. 가격을 정하려면 시장가를 끄세요.")
            return
        if side and book is self.books[1] and not self.micro_only:
            side = opposite(side)  # 마이크로는 본주의 반대 방향이다
        self.picked = None if self.closing else side  # 청산할 때는 가격만 쓴다
        self.price_mode.setCurrentIndex(MANUAL)
        self.price.setValue(float(price))
        self.price.setFocus()  # 바로 위아래 키로 조절할 수 있게
        self.refresh()

    def on_market(self, on):
        if on:  # 고른 가격은 쓰지 않는다. 청산하려고 고른 포지션은 그대로 둔다.
            self.picked = None
            if self.price_mode.currentIndex() == MANUAL:
                self.price_mode.setCurrentIndex(self.auto_mode)
        for widget in self.price_widgets:
            widget.setEnabled(not on)
        self.refresh()

    def spread_ticks(self, code):
        quote = self.quotes.get(code)
        return None if not quote or not all(quote) else int((quote[1] - quote[0]) / self.tick_of(code))

    def tick_of(self, code):
        parts = split_code(code)
        return product(parts[1] if parts else "").tick

    def market_block(self, codes):
        """시장가를 내면 안 되는 이유. 괜찮으면 빈 문자열."""
        for code in codes:
            ticks = self.spread_ticks(code)
            if ticks is None:
                return f"{leg_name(code)} 시세가 없어 시장가를 낼 수 없습니다."
            if ticks > MAX_SPREAD or ticks < 0:
                return (f"{leg_name(code)} 스프레드가 {ticks}틱이라 시장가를 낼 수 없습니다 "
                        f"({MAX_SPREAD}틱 이하만).")
        return ""

    def take_price(self, code, side):
        """바로 체결될 가격: 매수는 매도1호가, 매도는 매수1호가."""
        quote = self.quotes.get(code)
        return Decimal(0) if not quote else quote[1 if side == BUY else 0]

    def step_price(self, ticks):
        if self.market.isChecked():
            return
        if self.price.value():
            self.price.stepBy(ticks)
            self.price.setFocus()

    def release_price(self):
        self.picked = self.closing = None
        if self.price_mode.currentIndex() == MANUAL:
            self.price_mode.setCurrentIndex(self.auto_mode)
        self.refresh()

    def on_price_mode(self, mode):
        if mode != MANUAL:
            self.auto_mode, self.picked = mode, None
        self.refresh()

    def on_price_edited(self, *_):
        """가격을 직접 바꾸면(입력, 휠, 위아래 키) 시세를 따라가지 않게 고정한다."""
        self.price_mode.setCurrentIndex(MANUAL)
        self.refresh()

    def _build_trades(self):
        self.trade_table = make_table(
            ["일시", "종목", "방향", "본주", "마이크로", "가격",
             "편도 수수료", "수수료 기준"])
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(self.trade_table)
        return page

    def _build_assets(self):
        self.rate_label = label("caption")
        self.rate_label.setOpenExternalLinks(True)
        self.period = label("money")
        self.view = QComboBox()
        self.view.addItems(["거래별", "날짜별"])
        self.view.currentIndexChanged.connect(self.show_history)
        head = QHBoxLayout()
        head.addWidget(self.view)
        head.addWidget(self.period, 1)
        head.addWidget(self.rate_label)
        self.history_table = make_table(
            ["일시", "종목", "개수", "증거금", "손익", "손익률", "누적 손익"])
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addLayout(head)
        self.chart = ProfitChart()
        layout.addWidget(self.chart, 1)
        layout.addWidget(self.history_table, 1)
        return page

    def _build_margins(self):
        self.margin_table = make_table(
            ["종목", "본주 위탁", "원화", "본주 유지", "마이크로 위탁", "원화", "마이크로 유지"])
        self.margin_info = label("caption")
        self.margin_info.setWordWrap(True)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(self.margin_info)
        layout.addWidget(self.margin_table, 1)
        return page

    def _build_carry(self):
        self.carry_table = make_table(
            ["종목", "현물 가격", "선물 가격", "기준", "만기까지", "연 이자", "레버리지",
             "증거금 대비 연 이자", "증거금 대비 3개월 이자", "3개월 이자 (1계약)", "검증"])
        info = label("caption", "매수 기준입니다. -는 내는 이자, +는 받는 이자이고 매도는 반대입니다. "
                     "가격이 그대로일 때의 값이며, 가격이 움직인 손익은 들어 있지 않습니다.\n"
                     "국채는 앞이 단기금리로 구한 보수적인 값, 뒤가 선물 만기에 실제로 인도되는 국채의 재무부 "
                     "마감가와 비교한 최근 5거래일 평균입니다.")
        info.setWordWrap(True)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(info)
        layout.addWidget(self.carry_table, 1)
        return page

    def note(self, text):
        self.status.setText(f"{time.strftime('%H:%M:%S')}  {readable(text)}")

    def margin_of(self, ticker, kind="M", part=None):
        """1계약의 (위탁증거금, 유지증거금). API가 준 월물 값, 키움 증거금표 순. 없으면 None."""
        product_name = product_code("S" if kind == "M" else "X", ticker)
        if part is None and ticker == self.ticker:
            part = month_part(self.codes()[0] or self.codes()[1], ticker)
        found = self.contract_margins.get(f"{product_name}{part}") or self.margins.get(product_name)
        return found and tuple(Decimal(str(v)) for v in found[:2])

    def base_of(self, ticker, price=None, part=None):
        """본주 레버리지 = 계약 금액 / 위탁증거금. 증거금을 모르는 종목만 직접 넣은 값(기본 5배)."""
        margin, price = self.margin_of(ticker, part=part), price or self.prices.get(ticker)
        if margin and price:
            return price * product(ticker).main / margin[0]
        return Decimal(int(self.settings.value(f"{ticker}/leverage", 0))
                       or (25 if ticker in BONDS else 5))

    def mixed_base(self, ticker, main, micro, notional, part=None):
        """본주와 마이크로 각각의 위탁증거금을 더해 구한 배수 (계약 금액 합계 / 위탁증거금 합계)."""
        margins = [(self.margin_of(ticker, kind, part), abs(qty))
                   for kind, qty in (("M", main), ("X", micro)) if qty]
        if notional and margins and all(m for m, _ in margins):
            return notional / sum(m[0] * qty for m, qty in margins)
        return self.base_of(ticker, part=part)

    def update_base(self):
        known = bool(self.margin_of(self.ticker))
        self.base.setVisible(not known)
        base = self.base_of(self.ticker)
        if not self.base.hasFocus():
            self.base.blockSignals(True)
            self.base.setValue(int(base))
            self.base.blockSignals(False)
        name = stock_name(self.ticker) + ("" if self.ticker in BONDS else " 본주")
        margin = self.margin_of(self.ticker)
        self.base_label.setText(f"{name} 레버리지(배)" if not known else
                                f"{name} 레버리지 {leverage_text(base)}  ·  1계약 위탁증거금 "
                                f"${margin[0]:,.0f}  ·  유지증거금 ${margin[1]:,.0f}")
        self.base_notice.setText(
            "" if known or int(self.settings.value(f"{self.ticker}/leverage", 0))
            else "키움 증거금표에 없는 종목입니다. 레버리지를 직접 입력하세요 (지금은 5배로 계산)")

    def save_base(self, *_):
        self.settings.setValue(f"{self.ticker}/leverage", self.base.value())
        self.refresh()

    # ---------- 증거금 ----------
    def load_margins(self):
        if self.online:
            threading.Thread(target=lambda: self.margins_found.emit(fetch_margins()),
                             daemon=True).start()

    def on_margins(self, found):
        if found:
            self.margins = found
            self.margins_when = datetime.now().strftime("%Y-%m-%d %H:%M")
            self.settings.setValue("margins", json.dumps([found, self.margins_when]))
            self.name_products()
        else:
            self.note("키움 증거금표를 받지 못해 마지막으로 받은 값을 씁니다.")
        self.show_margins()
        self.show_carry()
        self.refresh()

    def name_products(self):
        """이름표에 없는 종목은 키움이 준 한글 이름을 쓴다."""
        for code, values in self.margins.items():
            ticker = code[1:].rstrip("0")
            if len(values) > 2 and code[0] == "S" and len(code) == 5:
                NAMES.setdefault(ticker, values[2])

    def on_contract_margin(self, code, initial, maintenance):
        """API의 종목정보에 월물별 증거금이 있으면 그 값을 쓴다. 표와 너무 다르면 버린다."""
        parts = split_code(code)
        table = parts and self.margins.get(product_code(parts[0], parts[1]))
        if not table:
            return
        initial = initial or maintenance * Decimal("1.1")
        maintenance = maintenance or initial / Decimal("1.1")
        if Decimal("0.6") < initial / Decimal(str(table[0])) < Decimal("1.6") and initial >= maintenance:
            self.contract_margins[code] = (initial, maintenance)
            self.show_margins()
            self.refresh()

    def show_margins(self):
        """전 종목의 1계약 증거금. 등록한 종목과 국채가 위에 온다."""
        self.margin_info.setText(
            f"키움 증거금표 기준 1계약에 필요한 돈입니다. {self.margins_when} 갱신 "
            "(프로그램을 켤 때와 6시간마다 자동).\n위탁은 처음 주문할 때 필요한 돈, 유지는 "
            "보유하는 동안 밑돌면 안 되는 돈입니다. 월물에 따라 실제 값과 조금 다를 수 있습니다.")
        listed = [*self.ticker_buttons, *sorted(
            (code[1:].rstrip("0") for code in self.margins if len(code) == 5 and code[0] == "S"),
            key=stock_name)]
        known = {product_code("S", t): t for t in reversed(listed)}
        tickers = [t for t in dict.fromkeys(known[product_code("S", t)] for t in listed)
                   if self.margin_of(t)]
        self.margin_table.setRowCount(len(tickers))
        for row, ticker in enumerate(tickers):
            cells = [stock_name(ticker)]
            for kind in "MX":
                margin = self.margin_of(ticker, kind) if product(ticker).micro or kind == "M" else None
                cells += ["-"] * 3 if not margin else [
                    f"${margin[0]:,.0f}", self.won(margin[0]), f"${margin[1]:,.0f}"]
            for column, value in enumerate(cells):
                self.margin_table.setItem(row, column, QTableWidgetItem(value))

    def won(self, dollars):
        return f"약 {dollars * self.rate / 10000:,.0f}만원" if self.rate else "-"

    def order_margin(self, plan):
        """주문 전체의 (위탁, 유지) 증거금. 본주와 마이크로를 더한다."""
        legs = ([("X", plan.main_qty)] if self.micro_only
                else [("M", plan.main_qty), ("X", plan.micro_qty)])
        margins = [(self.margin_of(self.ticker, kind), qty) for kind, qty in legs if qty]
        if not all(m for m, _ in margins):
            return plan.margin, None
        return tuple(sum(m[i] * qty for m, qty in margins) for i in (0, 1))

    # ---------- 자산 ----------
    @property
    def practice(self):
        return isinstance(self.broker, SimBroker)

    def load_rate(self):
        """환율을 뒤에서 조회한다. 실패하면 마지막으로 받은 값을 계속 쓴다."""
        def work():
            found = fetch_rate()
            if found:
                self.rate_found.emit(*found)

        threading.Thread(target=work, daemon=True).start()

    def set_rate(self, rate, date="", source=""):
        first, self.rate = not self.rate, Decimal(rate)
        self.settings.setValue("rate", str(self.rate))
        self.settings.setValue("rate_info", f"{date} · {source}")
        self.show_funds()
        self.show_margins()
        if first:  # 계좌 금액이 환율보다 먼저 왔으면 이제 기록한다
            self.record_assets()

    def start_feeds(self):
        self.online = True
        self.load_rate()
        self.load_margins()
        self.load_all_carry()

    def carry_key(self, ticker):
        """이자 비용을 볼 월물. 보고 있는 종목은 고른 월물, 나머지는 마지막에 본 월물. 국채는 None."""
        if ticker in BONDS:
            return None
        code = (self.codes()[0] or self.codes()[1] if ticker == self.ticker
                else self.settings.value(f"{ticker}/S", ""))
        part = month_part(code, ticker) if code else ""
        if not month_text(part):
            first = delivery_month(date.today())
            part = f"{MONTHS[first.month - 1]}{first.year % 100:02d}"  # 다가오는 분기 월물
        return (ticker, part) if month_text(part) else None

    def load_all_carry(self):
        self.load_carry(list(self.ticker_buttons))
        if self.online and "국채" not in self.carry_busy:
            self.carry_busy.add("국채")
            days = dict(self.bond_days)
            threading.Thread(target=lambda: self.carry_found.emit("국채", fetch_bonds(days)),
                             daemon=True).start()

    def load_carry(self, tickers):
        """현물과 선물 가격을 뒤에서 받아 이자 비용을 구한다."""
        keys = [key for key in map(self.carry_key, tickers) if key and key not in self.carry_busy]
        if not self.online or not keys:
            return
        self.carry_busy.update(keys)

        def work():
            for key in keys:
                self.carry_found.emit(key, fetch_stock(*key))

        threading.Thread(target=work, daemon=True).start()

    def on_carry(self, key, found):
        self.carry_busy.discard(key)
        if key == "국채":
            self.bond_days = found
            self.settings.setValue("bond_days", json.dumps(found))
        elif found:
            cost, spot = found
            if key == self.carry_key(self.ticker) and not self.practice:
                quotes = [(name, self.quotes[code]) for name, code in
                          zip(("본주", "마이크로"), self.codes()) if all(self.quotes.get(code, (0,)))]
                live = live_stock(cost, spot, quotes, time.time(), key[1])
                if live is not cost:  # 호가가 한 틱씩 움직이는 흔들림은 최근 값의 중간으로 줄인다
                    rates = self.live_rates.setdefault(key, [])
                    rates.append(live.rate)
                    del rates[:-9]
                    cost = replace(live, rate=sorted(rates)[len(rates) // 2])
            if cost:
                self.carry[key] = cost
        self.show_carry()

    def show_carry(self):
        def spread(cost, times, digits):
            values = {cost.rate, cost.rate if cost.safe is None else cost.safe}
            return " ~ ".join(f"{-v * times:+.{digits}f}"
                              for v in sorted(values, reverse=True)) + "%"

        def dollars(cost, amount):
            values = {cost.rate, cost.rate if cost.safe is None else cost.safe}
            return " ~ ".join(whole_dollars(-v / 400 * amount)
                              for v in sorted(values, reverse=True))

        rows = []
        for ticker in self.ticker_buttons:
            key = self.carry_key(ticker)
            cost = self.carry.get(key)
            if cost:
                rows.append((contract_name(*key), ticker, cost, float(self.base_of(
                    ticker, Decimal(cost.future), key[1])), cost.future * 100))
        for ticker in BONDS:
            cost = bond_cost(ticker, self.bond_days)
            if cost:
                month = int(self.bond_days[max(self.bond_days)]["first"][5:7])
                rows.append((f"{stock_name(ticker)}-{month}월", ticker, cost,
                             float(self.base_of(ticker, Decimal(cost.future))),
                             cost.future * product(ticker).main))
        self.carry_table.setRowCount(len(rows))
        for row, (name, ticker, cost, times, amount) in enumerate(rows):
            cells = (name, f"${cost.spot:,.2f}" + (f" ({cost.detail})" if cost.detail else ""),
                     price_text(ticker, Decimal(cost.future)) if ticker in BONDS
                     else f"${cost.future:,.2f}", cost.when, f"{cost.days}일",
                     spread(cost, 1, 1),
                     f"약 {times:.0f}배",
                     spread(cost, times, 0), spread(cost, times / 4, 1), dollars(cost, amount),
                     cost.check)
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if column in (5, 7, 8, 9):  # 내는 이자 빨강, 받는 이자 파랑
                    item.setForeground(GAIN if cost.rate > 0 else LOSS)
                self.carry_table.setItem(row, column, item)
        self.show_carry_line()

    def show_carry_line(self):
        """고른 레버리지(본주 + 마이크로)로 매수할 때의 이자 비용."""
        cost = (bond_cost(self.ticker, self.bond_days) if self.ticker in BONDS
                else self.carry.get(self.carry_key(self.ticker)))
        self.carry_line.setVisible(bool(cost))
        if cost:
            plan = self.plan(BUY)
            rate = cost.rate if cost.safe is None else cost.safe  # 국채는 보수적인 값
            whole = -rate * float(plan.leverage)  # 내는 이자는 -
            quarter = whole_dollars(whole / 400 * float(plan.margin))
            self.carry_line.setText(
                f"연 이자 {-rate:+.1f}%  →  증거금 대비 연 {whole:+.1f}%, "
                f"3개월마다 {whole / 4:+.1f}% ({quarter})  (매수 기준, 매도는 반대)\n"
                f"현물 ${cost.spot:,.2f} · 선물 ${cost.future:,.2f} · 만기 {cost.days}일 · {cost.when}"
                + ("" if cost.ok else " · 두 값이 달라 참고만"))

    def detect_usd_unit(self):
        """키움 달러 금액이 센트 단위 정수로 왔는지 판단한다.

        소수점이 있으면 달러, 없으면 센트가 붙은 값으로 본다. 보유 종목이 있으면
        계산한 증거금과 맞는 쪽이 우선이다.
        """
        values = [v for v in self.funds.get("USD", {}).values() if v]
        if self.practice or not values:
            self.usd_divide = 1 if self.practice else self.usd_divide
            return
        self.usd_divide = 1 if any(v.as_tuple().exponent < 0 for v in values) else 100
        margin = self.funds["USD"].get("margin")
        estimated = sum(p.estimated_margin for p in self.positions().values())
        if margin and estimated:
            for divide in (1, 100):
                if Decimal("0.5") <= margin / divide / estimated <= Decimal("1.5"):
                    self.usd_divide = divide

    def on_account_changed(self, *_):
        self.funds.clear()
        self.held, self.counted, self.before = None, {}, None
        self.closing = self.asked_fills = None
        self.entry = EntryMargins(
            "{}" if self.practice else self.settings.value(self.entry_key(), "{}"))
        self.pending.clear()
        self.show_funds()
        self.show_history()
        self.show_trades()
        self.request_funds()

    def request_funds(self, *_):
        account = self.account.currentText()
        if self.broker and account:
            self.funds_new.clear()
            self.broker.request_funds(account)
            self.positions_timer.start(400)

    def refresh_funds(self):
        if not self.has_open_orders():
            self.request_funds()

    def entry_key(self):
        return f"entry_margin/{self.account.currentText()}"

    def settle_entry(self):
        """체결 뒤 증거금이 들어오면 늘어난 만큼을 그 종목의 진입 증거금으로 저장한다."""
        if self.before is None or self.has_open_orders():
            return
        positions = self.positions()
        done = self.entry.settle(
            self.before, self.assets()[2], positions.get(self.before.key))
        self.settle_tries += 1
        if done:
            self.before = None
            if not self.practice:
                self.settings.setValue(self.entry_key(), self.entry.dump())
        elif self.settle_tries >= 4:  # 끝내 맞지 않으면 어림값으로 둔다
            self.before = None
        else:
            self.funds_timer.start(2000)

    def request_positions(self):
        if self.broker and self.account.currentText():
            self.asked_fills = self.fills()
            self.broker.request_positions(self.account.currentText())

    def fills(self):
        return {o.tag: o.filled for o in self.sent if o.account == self.account.currentText()}

    def on_positions(self, account, held):
        """키움 계좌의 실제 잔고. 영웅문에서 산 것과 이전에 산 것도 들어 있다."""
        if account != self.account.currentText():
            return
        # 빈 응답은 항목을 못 읽은 것일 수도 있어, 한 번이라도 읽힌 뒤에만 믿는다.
        if not held and self.held is None:
            return
        # 요청하고 답이 오는 사이에 체결됐으면 체결 전 잔고일 수 있어 다시 묻는다.
        if self.asked_fills not in (None, self.fills()):
            self.positions_timer.start(1500)
            return
        self.held, self.counted = held, self.fills()
        before = set(self.held_codes)
        self.positions()
        if set(self.held_codes) - before:
            self.watch()
        self.detect_usd_unit()
        self.show_funds()
        self.show_positions()

    def on_funds(self, account, currency, values):
        if account != self.account.currentText():
            return
        self.funds[currency] = values
        self.funds_new.add(currency)
        if currency == "USD":
            self.detect_usd_unit()
            self.settle_entry()
        self.show_funds()
        self.show_positions()
        if self.funds_new == {"KRW", "USD"}:
            self.funds_new.clear()
            self.record_assets()

    def assets(self):
        """(원화, 달러, 묶인 증거금$, 유지증거금$, 주문가능$). 모르는 값은 None."""
        krw, usd = self.funds.get("KRW", {}), self.funds.get("USD", {})
        dollars = [None if usd.get(k) is None else usd[k] / self.usd_divide
                   for k in ("deposit", "margin", "maintenance", "available")]
        return (krw.get("deposit"), *dollars)

    def show_funds(self):
        krw, usd, margin, maintenance, available = self.assets()
        rate = self.rate
        total = (krw + usd * rate
                 if krw is not None and usd is not None and rate else None)
        missing = "조회 안 됨" if self.funds else "-"
        texts = {
            "krw": missing if krw is None else f"₩{krw:,.0f}",
            "usd": missing if usd is None else f"${usd:,.2f}",
            "margin": missing if margin is None else f"${margin:,.2f}",
            "maintenance":
                missing if maintenance is None else f"${maintenance:,.2f}",
            "available": missing if available is None else f"${available:,.2f}",
            "total": "-" if total is None else f"₩{total:,.0f}",
        }
        for key, text in texts.items():
            self.fund_labels[key].setText(text)
        notices = []
        if self.funds and not rate:
            notices.append("환율을 아직 받지 못해 총 자산을 계산할 수 없습니다. 인터넷 연결을 확인하세요.")
        info = self.settings.value("rate_info", "")
        self.rate_label.setText(
            f"환율 {rate:,.2f}원 · {info}" if rate else "")
        self.fund_notice.setText(" ".join(notices))
        self.fund_notice.setVisible(bool(notices))

    def record_assets(self):
        """거래가 있었으면 그 거래로, 없었는데 금액이 달라졌으면 '접속'으로 기록한다."""
        krw, usd, *_ = self.assets()
        rate, account = self.rate, self.account.currentText()
        if krw is None or usd is None or not rate:
            return
        if self.before is not None and not self.practice:
            return  # 체결이 계좌에 반영되고 증거금이 확인된 뒤에 기록한다
        past = self.history.of(account)
        if (self.pending and past and (past[-1].krw, past[-1].usd) == (krw, usd)
                and self.record_tries < 4):  # 손익과 수수료가 아직 반영되지 않았다
            self.record_tries += 1
            self.funds_timer.start(2000)
            return
        self.record_tries = 0
        opened, closed, exact, profit = Decimal(0), Decimal(0), True, Decimal(0)
        if self.pending:
            text = ", ".join(label for label, *_ in self.pending)
            positions = self.positions()
            for _, before, filled in self.pending:
                key = (filled[0].ticker, filled[0].month)
                after = positions.get(key)
                fills = [(o.tag[0], o.filled if o.side == BUY else -o.filled, o.average)
                         for o in filled]
                kind = product(key[0])
                new, old = traded_margin(before, after, fills, (kind.main, kind.micro))
                profit += sum(self.order_profit(o, before, f) for o, f in zip(filled, fills))
                opened, closed = opened + new, closed + old
                exact = exact and not (new and not after.exact or old and not before.exact)
        elif not past:
            text = "접속 (시작 자산)"
        elif (past[-1].krw, past[-1].usd) != (krw, usd):
            text = "접속 (입출금/외부 거래 등)"
        else:
            return
        self.pending.clear()
        self.history.add(Snapshot(
            datetime.now().isoformat(timespec="seconds"), account, text,
            krw, usd, rate, opened, closed, exact, profit))
        self.show_history()

    @staticmethod
    def fee_key(order):
        return "B" if order.ticker in BONDS else order.tag[0]

    def order_profit(self, order, before, fill):
        """주문의 손익$. 키움이 통보한 실현손익을 쓰고, 없거나 이상하면 체결가로 계산한다."""
        kind = product(order.ticker)
        computed = traded_profit(before, [fill], (kind.main, kind.micro))
        told = kiwoom_profit(order.profits, computed)
        if told is None and (computed or order.profits) and not self.practice:
            self.note("키움 실현손익이 " + ("계산과 크게 달라" if order.profits else "오지 않아")
                      + " 체결가로 계산한 손익을 기록했습니다.")
        return (computed if told is None else told) - order.filled * self.fees[self.fee_key(order)]

    def queue_trade_record(self):
        """주문 묶음이 끝나면 잠시 뒤 계좌를 다시 조회해 한 건으로 기록한다."""
        if self.recorded is self.active or self.has_open_orders():
            return
        filled = [o for o in self.active if o.filled]
        if filled:
            self.recorded = self.active
            self.add_trade(filled)
            legs = " / ".join(
                f"{leg_kind(o.ticker, o.tag[0])} {o.side} {o.filled}"
                for o in filled)
            self.pending.append((
                f"{filled[0].ticker} {filled[0].month} {legs}",
                self.before.position if self.before else None, filled))
            self.funds_timer.start(1500)

    def learn_fee(self, order):
        """키움이 통보한 수수료를 계약당 값으로 바꿔 이후 계산에 쓴다. 성공하면 True."""
        if order.whole_fee is None:
            return False
        name = "국채" if order.ticker in BONDS else leg_kind(order.ticker, order.tag[0])
        if order.whole_fee == self.fees[self.fee_key(order)]:  # 이미 계약당 값으로 온 경우
            return True
        fee = abs(order.whole_fee) / order.qty
        if not Decimal("0.1") <= fee <= 20:  # 단위가 달러가 아닌 것으로 보인다
            self.note(f"키움 {name} 수수료 값({order.kiwoom_fee})이 이상해 "
                      "기존 값을 그대로 씁니다.")
            return False
        fee, old = fee.quantize(Decimal("0.01")), self.fees[self.fee_key(order)]
        if fee != old:
            self.fees[self.fee_key(order)] = fee
            self.settings.setValue(f"fee_{self.fee_key(order)}", str(fee))
            self.note(f"{name} 편도 수수료를 키움 값으로 변경: ${old} → ${fee}")
            self.refresh()
        return True

    def add_trade(self, filled):
        learned = [self.learn_fee(order) for order in filled]
        counts, fee = {"M": 0, "X": 0}, Decimal(0)
        for order in filled:
            kind = order.tag[0]
            counts[kind] += order.filled * (1 if order.side == BUY else -1)
            fee += order.filled * self.fees[self.fee_key(order)]
        self.trades.add(Trade(
            datetime.now().isoformat(timespec="seconds"), filled[0].account,
            f"{filled[0].ticker} {filled[0].month}", counts["M"], counts["X"],
            filled[0].average.quantize(TICK) if filled[0].market else filled[0].price, fee,
            " / ".join(o.kiwoom_fee for o in filled) if all(learned) else ""))
        self.show_trades()

    def show_trades(self):
        trades = self.trades.of(self.account.currentText())
        self.trade_table.setRowCount(len(trades))
        for i, t in enumerate(reversed(trades)):  # 최신이 위
            cells = (t.time.replace("T", " "), readable(t.ticker),
                     BUY if t.main * 10 + t.micro > 0 else SELL,
                     f"{t.main:+d}" if t.main else "-",
                     f"{t.micro:+d}" if t.micro else "-",
                     (price_text(t.ticker.split()[0], t.price) if t.ticker.split()[0] in BONDS
                      else f"${t.price}"), f"${t.fee:.2f}", "키움 체결값" if t.kiwoom_fee else "기본값")
            for column, value in enumerate(cells):
                self.trade_table.setItem(i, column, QTableWidgetItem(value))

    def show_history(self, *_):
        account = self.account.currentText()
        rows = (self.history.by_day if self.view.currentIndex()
                else self.history.by_trade)(account)
        named = [split_label(row.label) for row in rows]
        rows = [replace(row, label=name, count=row.count or count)
                for row, (name, count) in zip(rows, named)]
        self.chart.set_rows(rows)
        self.history_table.setRowCount(len(rows))

        for i, row in enumerate(reversed(rows)):  # 최신이 위
            margin = "-" if row.margin is None else (
                ("" if row.exact else "약 ") + money(row.margin))
            cells = (row.when, row.label, row.count, margin, money(row.profit, True),
                     "-" if row.percent is None else f"{row.percent:+.2f}%",
                     money(row.cumulative, True))
            for column, value in enumerate(cells):
                self.history_table.setItem(i, column, QTableWidgetItem(value))
        periods = (("오늘", 1), ("1주", 7), ("1개월", 30), ("전체", None))
        self.period.setText("손익    " + "    ".join(
            f"{name} {money(self.history.since(account, days), True)}"
            for name, days in periods))

    # ---------- 접속 ----------
    def connect_broker(self):
        try:
            broker = KiwoomBroker() if self.mode.currentIndex() else SimBroker(self.margin_of)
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
        broker.last.connect(self.on_last)
        broker.depth.connect(self.on_depth)
        broker.order_changed.connect(lambda _: self.show_orders())
        broker.message.connect(self.note)
        broker.funds.connect(self.on_funds)
        broker.positions.connect(self.on_positions)
        broker.margin.connect(self.on_contract_margin)
        broker.account_changed.connect(lambda: self.positions_timer.start(1500))
        self.history = History(None if self.practice else HISTORY_FILE)
        self.trades = Store(None if self.practice else TRADES_FILE)

    def on_connected(self, accounts):
        self.account.blockSignals(True)
        self.account.clear()
        self.account.addItems(accounts)
        self.account.blockSignals(False)
        self.note("접속됨" if accounts else "접속됐지만 계좌 목록이 비어 있습니다.")
        self.select_ticker(self.ticker)
        self.on_account_changed()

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
        button = QPushButton(stock_name(ticker))
        button.setCheckable(True)
        button.clicked.connect(lambda: self.select_ticker(ticker))
        self.ticker_group.addButton(button)
        self.ticker_buttons[ticker] = button
        if ticker in BONDS:
            self.bond_row.insertWidget(self.bond_row.count() - 1, button)
        else:
            self.ticker_row.addWidget(button)

    def on_new_ticker(self):
        typed = self.new_ticker.text().strip()
        ticker = find_ticker(typed)
        self.new_ticker.clear()
        if typed and not ticker:
            self.note(f"'{typed}' 이름을 모르는 종목입니다. 영문 티커로 넣어 주세요 (예: NVDA).")
        if ticker:
            self.add_ticker(ticker)
            self.settings.setValue("tickers", [t for t in self.ticker_buttons if t not in BONDS])
            self.select_ticker(ticker)

    def select_ticker(self, ticker):
        """종목을 고르면 코드 조회와 실시간 시세 연결까지 한 번에 한다."""
        self.ticker = ticker
        self.ticker_buttons[ticker].setChecked(True)
        self.quotes.clear()
        self.price.set_ticker(ticker)
        if ticker in BONDS:  # 국채선물에는 짝이 되는 마이크로가 없다
            self.micro_per_main = 0
        else:
            self.micro_per_main = self.leverage_group.checkedId()
        micro = bool(product(ticker).micro)
        for n in range(MICRO_ONLY + 1):
            self.leverage_group.button(n).setVisible(micro)
        self.quote_titles[0].setText("본주" if micro else "선물")
        for widget in (self.quote_titles[1], self.micro_quote, self.books[1], self.book_titles[1]):
            widget.setVisible(micro)
        for book in self.books:
            book.price_text = lambda price, own=ticker: price_text(own, price)
        found = {}
        for prefix, box in (("S", self.main_code), ("X", self.micro_code)):
            found[prefix] = self.codes_for(prefix, ticker)
            box.clear()
            box.addItems(found[prefix])
            if self.broker and not found[prefix] and product_code(prefix, ticker):
                box.setEditText(self.settings.value(f"{ticker}/{prefix}", ""))
                self.note(f"키움에서 {stock_name(ticker)} "
                          f"{'본주' if prefix == 'S' else '마이크로'} 선물을 찾지 못했습니다.")
        self.month.clear()
        choices = month_choices(found["S"], found["X"], ticker)
        for part, extra, main, micro in choices:
            self.month.addItem((month_text(part) or "기본") + extra, (main, micro))
        # 본주와 마이크로가 모두 있는 가장 가까운 월물을 기본으로 고른다.
        # 국채는 실물 인도가 가까운 월물을 건너뛴다.
        soon = delivery_month(date.today())
        best = next((i for i, c in enumerate(choices) if (
            month_order(c[0]) or (0, 0)) >= (soon.year % 100, soon.month)
            ), 0) if ticker in BONDS else next(
            (i for i, c in enumerate(choices) if c[2] and c[3]), 0)
        if choices:
            self.month.setCurrentIndex(best)
            self.set_codes(*choices[best][2:])
        self.subscribe()

    def codes_for(self, prefix, ticker):
        if not self.broker or not product_code(prefix, ticker):
            return []
        return (self.broker.codes_for(product_code(prefix, ticker))
                or self.broker.codes_for(prefix + ticker))

    def on_month(self, index):
        self.set_codes(*self.month.itemData(index))
        self.subscribe()

    def set_codes(self, main, micro):
        self.main_code.setCurrentText(main)
        self.micro_code.setCurrentText(micro)

    def codes(self):
        return (self.main_code.currentText().strip().upper(),
                self.micro_code.currentText().strip().upper())

    def subscribe(self, *_):
        codes = self.codes()
        self.closing = None
        self.quotes.clear()
        self.release_price()  # 다른 종목/월물에서 고른 가격을 쓰지 않도록
        # 코드를 직접 바꿨으면 월물 표시도 맞춘다. 짝이 맞지 않으면 비운다.
        self.month.setCurrentIndex(next(
            (i for i in range(self.month.count()) if self.month.itemData(i) == codes),
            -1))
        for name, code, title, book in zip(
                ("본주", "마이크로"), codes, self.book_titles, self.books):
            title.setText(contract_name(self.ticker, month_part(code, self.ticker))
                          if code and self.ticker in BONDS else f"{name} {contract_name(self.ticker, month_part(code, self.ticker))}"
                          if code else f"{name} 없음")
            book.show_depth([], [])
        if self.broker and any(codes):
            for prefix, code in zip("SX", codes):
                self.settings.setValue(f"{self.ticker}/{prefix}", code)
            self.watch()
        self.load_carry([self.ticker])
        self.show_carry()
        self.refresh()

    def watch(self):
        """보고 있는 종목과 보유 종목의 시세를 함께 받는다."""
        self.positions()
        wanted = dict.fromkeys(c for c in (*self.codes(), *self.held_codes) if c)
        self.broker.subscribe(list(wanted))

    def on_quote(self, code, bid, ask):
        self.quotes[code] = self.marks[code] = (bid, ask)
        parts = split_code(code)
        if code == self.codes()[0] or parts and parts[0] == "S":
            self.prices[self.ticker if code == self.codes()[0] else parts[1]] = (bid + ask) / 2
        self.refresh()

    def on_last(self, code, price):
        self.lasts[code] = price
        self.show_positions()

    def on_depth(self, code, asks, bids):
        for own, book in zip(self.codes(), self.books):
            if own == code and self.book_toggle.isChecked():
                book.show_depth(asks, bids)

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
        if self.market.isChecked():
            return self.take_price(self.lead_code(), side)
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
        price, kind = self.order_price(side), product(self.ticker)
        if self.micro_only:  # 틱 가치와 수수료가 마이크로 값인 한 다리 주문
            return Plan(
                side, self.only_qty.value(), 0, price,
                self.mixed_base(self.ticker, 0, 1, price * kind.micro),
                self.fees["X"], Decimal(0), bid, ask,
                main_tick_value=Decimal("0.1"))
        return Plan(
            side, self.main_qty.value(), self.main_qty.value() * self.micro_per_main, price,
            self.mixed_base(self.ticker, 1, self.micro_per_main,
                            price * (kind.main + kind.micro * self.micro_per_main)),
            self.fees["B" if self.ticker in BONDS else "M"], self.fees["X"], bid, ask,
            tick_size=kind.tick, main_tick_value=kind.tick * kind.main,
            micro_tick_value=kind.tick * kind.micro)

    def positions(self):
        """현재 계좌의 잔고를 종목과 월물별로 묶는다.

        키움 잔고가 있으면 그것에 그 뒤의 체결만 더하고, 없으면 이 프로그램의 체결로 만든다.
        """
        account, held = self.account.currentText(), {}

        def add(key, kind, code, signed, price):
            legs, codes = held.setdefault(
                key, ({"M": Leg(product(key[0]).main), "X": Leg(product(key[0]).micro)}, {}))
            legs[kind], _ = legs[kind].fill(signed, price)
            codes[kind] = code

        names = {product_code("S", t): t for t in self.ticker_buttons}
        for code, signed, price in self.held or ():
            parts = split_code(code)
            if parts:  # 주식과 국채 선물이 아닌 상품은 레버리지를 묶어 계산할 수 없어 뺀다
                prefix, ticker, month = parts
                ticker = names.get(product_code("S", ticker), ticker)
                add((ticker, month), "M" if prefix == "S" else "X", code, signed, price)
        for order in self.sent:
            filled = order.filled - self.counted.get(order.tag, 0)
            if order.account == account and filled > 0:
                add((order.ticker, order.month), order.tag[0], order.code,
                    filled * (1 if order.side == BUY else -1), order.average)
        self.leg_codes = {key: codes for key, (_, codes) in held.items()}
        self.held_codes = [code for legs, codes in held.values()
                           for kind, code in codes.items() if legs[kind].qty]
        positions = {
            (ticker, month): Position(
                legs["M"], legs["X"],
                self.mixed_base(ticker, legs["M"].qty, legs["X"].qty,
                                legs["M"].notional + legs["X"].notional, month),
                *(mark_price(self.lasts.get(codes.get(k)),
                             self.marks.get(codes.get(k))) for k in "MX"))
            for (ticker, month), (legs, codes) in held.items()
            if legs["M"].qty or legs["X"].qty}
        return with_real_margin(positions, self.assets()[2], {
            key: self.entry.get(key, p) for key, p in positions.items()})

    def show_positions(self):
        self.show_close_button()

        def held(qty):
            return f"{BUY if qty > 0 else SELL} {abs(qty)}" if qty else "-"

        positions = self.positions()
        partial = positions and self.held is None and not self.practice
        self.balance_box.setTitle(
            "잔고 (키움 잔고를 못 받아 이 프로그램 주문만 표시)" if partial else "잔고")
        self.balance.setRowCount(len(positions))
        for row, ((ticker, month), p) in enumerate(positions.items()):
            profit, percent = p.profit, p.profit_percent
            cells = (contract_name(ticker, month), p.side, held(p.main.qty), held(p.micro.qty),
                     f"{p.leverage:.2f}배" if p.exact else leverage_text(p.leverage),
                     f"${p.margin:,.2f}" if p.exact else f"약 ${p.margin:,.0f}",
                     "시세 대기" if profit is None else signed_dollars(profit),
                     "-" if percent is None else f"{percent:+.2f}%")
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if (ticker, month) == self.closing:
                    item.setBackground(QColor("#4a3a12"))
                if column >= 6 and profit:
                    item.setForeground(GAIN if profit > 0 else LOSS)
                self.balance.setItem(row, column, item)

    def choose_position(self, row, _column):
        """잔고 줄을 누르면 그 종목의 호가창을 띄우고 청산할 포지션으로 고른다."""
        key = list(self.positions())[row]
        if key == self.closing:  # 다시 누르면 취소
            self.closing = None
            self.refresh()
            return
        self.positions()
        codes = self.leg_codes[key]
        self.add_ticker(key[0])
        if self.ticker != key[0]:
            self.select_ticker(key[0])
        index = next((i for i in range(self.month.count())
                      if set(codes.values()) & set(self.month.itemData(i))), None)
        if index is not None:
            self.set_codes(*self.month.itemData(index))
        else:
            self.set_codes(codes.get("M", ""), codes.get("X", ""))
        self.subscribe()  # 앞서 고른 가격은 지워진다
        self.closing = key
        self.refresh()

    def closing_orders(self):
        """고른 포지션을 모두 없애는 반대 주문. 본주와 마이크로를 같은 가격으로 낸다."""
        position = self.positions().get(self.closing)
        if position is None:
            return []
        codes, stamp = self.leg_codes[self.closing], str(time.time_ns())
        market = self.market.isChecked()
        return [Order(kind + stamp, self.account.currentText(), codes[kind],
                      side := SELL if leg.qty > 0 else BUY, abs(leg.qty),
                      self.take_price(codes[kind], side) if market else dec(self.price),
                      *self.closing, market=market)
                for kind, leg in (("M", position.main), ("X", position.micro)) if leg.qty]

    def show_close_button(self):
        orders = self.closing_orders()
        if not orders:
            self.closing = None
        market = self.market.isChecked()
        blocked = self.market_block([o.code for o in orders]) if market else ""
        priced = market or self.price_picked()
        busy = self.has_open_orders()
        legs = " + ".join(
            f"{leg_kind(o.ticker, o.tag[0])} {o.qty} {o.side}" for o in orders)
        name = contract_name(*self.closing) if self.closing else ""
        self.close_btn.setText(
            "청산: 위에서 포지션을 누르세요" if not orders
            else "미체결 주문을 먼저 취소하거나 체결을 기다리세요" if busy
            else blocked if blocked
            else f"{name} 선택됨: 청산할 가격을 고르세요 (다시 누르면 취소)" if not priced
            else f"{name} 전체 청산  {'시장가' if market else price_text(self.closing[0], dec(self.price))}  ({legs})")
        self.close_btn.setEnabled(bool(orders) and priced and not busy and not blocked)

    def price_picked(self):
        return self.price_mode.currentIndex() == MANUAL and self.price.value() > 0

    def close_position(self):
        orders = self.closing_orders()
        if not orders or self.has_open_orders():
            return
        if self.market.isChecked():
            self.dispatch(orders, [])
        elif self.price_picked():
            self.dispatch(orders, self.price_cautions(orders[0].code, orders[0].price))

    def refresh(self, *_):
        for code, widget in zip(self.codes(), (self.main_quote, self.micro_quote)):
            quote = self.quotes.get(code)
            widget.setText("매수 {}   매도 {}".format(*(price_text(self.ticker, p) for p in quote)) if quote else "시세 없음")
        self.update_base()
        manual = self.price_mode.currentIndex() == MANUAL
        live = self.order_price(BUY)
        if not manual and live:  # 자동일 때는 현재 주문 가격을 보여준다
            self.price.blockSignals(True)
            self.price.setValue(float(live))
            self.price.blockSignals(False)
        self.release_btn.setVisible(manual)
        for book in self.books:
            book.mark(dec(self.price) if manual else None)
        price = self.prices.get(self.ticker) or Decimal(0)
        for n in range(MAX_MICRO + 1):
            base = self.mixed_base(self.ticker, 1, n, price * (100 + 10 * n))
            self.leverage_group.button(n).setText(
                leverage_text(leverage_of(base, Decimal(n) / 10)) + f"\n마이크로 {n}")
        self.leverage_group.button(MICRO_ONLY).setText(
            f"{leverage_text(self.mixed_base(self.ticker, 0, 1, price * 10))}\n마이크로만")
        bond = self.ticker in BONDS
        self.qty_label.setText(
            "계약 수" if bond else "마이크로 계약 수" if self.micro_only else "본주 계약 수")
        self.main_qty.setVisible(not self.micro_only)
        self.only_qty.setVisible(self.micro_only)

        p = self.plan(self.picked or BUY)
        self.big_leverage.setText(leverage_text(p.leverage))
        legs = (f"{p.main_qty}계약" if bond else f"마이크로 {p.main_qty}계약만" if self.micro_only
                else f"본주 {p.main_qty} : 마이크로 {p.micro_qty} 반대")
        self.sub_leverage.setText(
            f"{legs}\n위탁증거금 기준")
        initial, maintenance = self.order_margin(p)
        self.big_margin.setText(f"${initial:,.0f}")
        self.sub_margin.setText(
            f"{self.won(initial)}\n" + (f"유지 ${maintenance:,.0f}" if maintenance else "어림값"))
        self.show_carry_line()
        self.big_exposure.setText(f"${p.net_exposure:,.0f}")
        parts = ("계약 금액" if bond else f"마이크로 ${p.main_exposure:,.0f}" if self.micro_only else
                 f"본주 ${p.main_exposure:,.0f} − 마이크로 ${p.micro_exposure:,.0f}")
        self.sub_exposure.setText(
            f"{parts}\n"
            + (f"1틱 ${p.net_tick_value:,.2f}" if bond else f"{p.net_shares:.0f}주 상당"))
        if p.total_cost is None:
            self.big_cost.setText(f"${p.fees:.2f}+")
            self.sub_cost.setText("수수료만 계산됨\n시세를 받으면 스프레드 포함")
        else:
            self.big_cost.setText(f"${p.total_cost:.2f}")
            self.sub_cost.setText(
                f"수수료 ${p.fees:.2f} + 스프레드 ${p.spread_cost:.2f}\n"
                f"손익분기 {p.breakeven_ticks:.1f}틱")

        self.show_positions()
        market = self.market.isChecked()
        codes = [self.lead_code()] if self.micro_only or not p.micro_qty else self.codes()
        blocked = self.market_block(codes) if market else ""
        self.market_notice.setVisible(market)
        if market:
            self.market_notice.setText(blocked or "시장가로 바로 체결합니다. 스프레드 " + " · ".join(
                f"{leg_name(code)} {self.spread_ticks(code)}틱" for code in codes))
        busy = self.has_open_orders()
        errors = p.errors()
        self.problems.setText(" ".join(errors) if self.broker else "먼저 접속하세요.")
        for side, button in self.side_buttons.items():
            price = self.order_price(side)
            legs = (f"{p.main_qty}계약" if bond else
                    f"마이크로 {p.main_qty}계약만" if self.micro_only else
                    f"본주 {p.main_qty} {side} + 마이크로 {p.micro_qty} {opposite(side)}"
                    if p.micro_qty else f"본주 {p.main_qty}계약만")
            mark = "▶ " if self.picked == side else ""
            button.setText(f"{mark}{side}  {('시장가 약 ' if market else '') + price_text(self.ticker, price) if price else '-'}\n{legs}")
            button.setEnabled(
                bool(self.account.currentText()) and not busy
                and not self.closing  # 청산하려다 포지션을 늘리지 않게
                and self.picked in (None, side)
                and not blocked and not self.plan(side).errors())

    # ---------- 주문 ----------
    def has_open_orders(self):
        return any(not o.done for o in self.active)

    def cautions(self, plan):
        found = []
        main, micro = self.codes()
        if plan.micro_qty and main[1:] != micro[1:]:
            found.append("본주와 마이크로의 종목 또는 월물이 다릅니다.")
        return found + self.price_cautions(self.lead_code(), plan.price)

    def price_cautions(self, code, price):
        found, quote = [], self.quotes.get(code)
        parts = split_code(code)
        if parts and parts[1] in BONDS and not self.broker.bond_confirmed:
            found.append("국채 첫 주문입니다. 가격이 영웅문에 보이는 가격과 같은지 확인하세요.")
        if not quote:
            found.append("실시간 시세 없이 주문합니다.")
        elif abs(price - quote[0]) > quote[0] * Decimal("0.03"):
            found.append(f"주문 가격이 현재 호가({self.code_price(code, quote[0])})와 3% 넘게 차이 납니다.")
        return found

    @staticmethod
    def code_price(code, price):
        parts = split_code(code)
        return price_text(parts[1] if parts else "", price)

    def send_orders(self, side):
        plan, micro = self.plan(side), self.codes()[1]
        account = self.account.currentText()
        if plan.errors() or self.has_open_orders() or not account:
            return
        lead = self.lead_code()
        if not lead or (plan.micro_qty and not micro):
            self.note("주문할 선물이 없습니다. 종목과 월물을 다시 고르세요.")
            return
        stamp = str(time.time_ns())
        kind = "X" if self.micro_only else "M"
        orders = [Order(kind + stamp, account, lead, side, plan.main_qty, plan.price,
                        self.ticker, month_part(lead, self.ticker),
                        market=self.market.isChecked())]
        if plan.micro_qty:
            orders.append(Order("X" + stamp, account, micro, opposite(side),
                                plan.micro_qty,
                                self.take_price(micro, opposite(side))
                                if self.market.isChecked() else plan.price,
                                self.ticker, month_part(micro, self.ticker),
                                market=self.market.isChecked()))
        self.dispatch(orders, self.cautions(plan))

    def dispatch(self, orders, cautions):
        """필요하면 확인을 받고 주문을 이어서 전송한다."""
        if (self.confirm.isChecked() or cautions) and not self.ask(orders, cautions):
            return
        # 확인창을 보는 사이에도 호가가 벌어질 수 있어 보내기 직전에 다시 본다.
        blocked = orders[0].market and self.market_block([o.code for o in orders])
        if blocked:
            self.note(f"주문하지 않았습니다. {blocked}")
            self.refresh()
            return
        key = (orders[0].ticker, orders[0].month)
        self.before = self.entry.before(
            key, self.assets()[2], self.positions().get(key))
        self.settle_tries = 0
        self.active = orders
        self.sent += orders
        for i, order in enumerate(orders):
            if self.broker.send(order) != 0:
                self.note(f"{leg_name(order.code)} 주문 {order.status}")
                for rest in orders[i + 1:]:
                    rest.status, rest.done = "보내지 않음", True
                break
        if self.picked or self.closing:
            self.release_price()
        self.show_orders()

    def ask(self, orders, cautions):
        text = "\n".join(f"{leg_name(o.code)}  {o.side} {o.qty}계약  "
                         + (f"시장가 (약 {self.code_price(o.code, o.price)})" if o.market
                            else f"지정가 {self.code_price(o.code, o.price)}")
                         for o in orders)
        text = f"계좌 {orders[0].account}\n\n{text}"
        if cautions:
            text += "\n\n[주의]\n" + "\n".join(cautions)
        return QMessageBox.question(
            self, "주문 확인", text, QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No) == QMessageBox.Yes

    def cancel_order(self, order):
        if not order.done:
            self.broker.cancel(order)

    def show_orders(self):
        for o in self.active:  # 내 체결도 시장의 최근 체결이다
            if o.filled and self.seen_fills.get(o.tag) != o.filled:
                self.seen_fills[o.tag] = o.filled
                self.lasts[o.code] = o.average
        self.table.setRowCount(len(self.active))
        for row, o in enumerate(self.active):
            cells = (contract_name(o.ticker, o.month),
                     f"{leg_kind(o.ticker, o.tag[0])} {o.side}", o.qty, "시장가" if o.market and not o.filled
                     else fill_text(o.ticker, o.average) if o.market
                     else price_text(o.ticker, o.price), order_state(o))
            for column, value in enumerate(cells):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))
            old = self.table.cellWidget(row, 5)
            if old:
                old.hide()  # 삭제가 늦어져 잔상이 남지 않게
            if o.done:
                self.table.removeCellWidget(row, 5)
                continue
            self.table.item(row, 4).setForeground(QColor("#ffb020"))
            # 취소 요청이 거부되면 다시 누를 수 있도록 끝날 때까지 버튼을 남긴다.
            button = QPushButton("다시 취소" if o.cancel_requested else "취소")
            button.setObjectName("cancel")
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(lambda _, order=o: self.cancel_order(order))
            self.table.setCellWidget(row, 5, button)
        ratios = {Decimal(o.filled) / o.qty for o in self.active}
        self.warning.setText(
            "한쪽만 체결되어 레버리지가 계획과 다릅니다." if len(ratios) > 1 else "")
        self.queue_trade_record()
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
    # 4K처럼 배율을 키운 화면에서도 글자가 윈도우 배율만큼 커지게 한다.
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    window = Window()
    window.showMaximized()
    window.start_feeds()
    sys.exit(app.exec_())
