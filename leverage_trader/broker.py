"""주문 창구: 연습용 SimBroker 와 키움 해외파생 OpenAPI-W 용 KiwoomBroker."""
import random
from datetime import date
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from PyQt5.QtCore import QObject, QTimer, pyqtSignal

from contracts import BONDS, MONTHS, parse_price, product, split_code
from core import BUY, Leg


@dataclass
class Order:
    tag: str
    account: str
    code: str
    side: str
    qty: int
    price: Decimal
    ticker: str = ""
    month: str = ""  # 월물 (예: H27)
    order_no: str = ""
    filled: int = 0
    status: str = "전송"
    done: bool = False
    kiwoom_fee: str = ""  # 통보받은 값 그대로
    fill_value: Decimal = Decimal(0)  # 체결가 x 수량의 합 (0이면 체결가 모름)
    whole_fee: Decimal | None = None  # 한 번에 전량 체결됐을 때의 주문 수수료
    profits: list = field(default_factory=list)  # 체결 통보마다 받은 실현손익
    cancel_requested: bool = False
    market: bool = False  # 시장가. 이때 price는 주문 순간의 상대호가(참고값)

    @property
    def average(self):
        """평균 체결가. 체결가를 받지 못했으면 주문가격."""
        return self.fill_value / self.filled if self.fill_value else self.price


class Broker(QObject):
    connected = pyqtSignal(list)  # 계좌 목록
    disconnected = pyqtSignal(str)
    quote = pyqtSignal(str, object, object)  # 종목코드, 매수1호가, 매도1호가
    last = pyqtSignal(str, object)  # 종목코드, 현재가(마지막 체결가)
    depth = pyqtSignal(str, list, list)  # 종목코드, 매도/매수 [(가격, 잔량)] 1호가부터
    order_changed = pyqtSignal(object)
    message = pyqtSignal(str)
    # 계좌, 통화(KRW/USD), {"deposit", "margin", "maintenance", "available"} (못 찾은 값은 None)
    funds = pyqtSignal(str, str, dict)
    # 계좌, [(종목코드, 매수 + / 매도 - 수량, 평균가)]
    positions = pyqtSignal(str, list)
    margin = pyqtSignal(str, object, object)  # 종목코드, 1계약 위탁증거금, 유지증거금($)
    account_changed = pyqtSignal()  # 다른 곳에서 낸 주문을 포함해 체결이나 잔고가 바뀜

    def __init__(self):
        super().__init__()
        self.orders = {}
        self.bond_confirmed = False  # 키움이 접수한 국채 주문가격이 보낸 가격과 같았는지
        self.bond_lasts = {}  # 국채 종목코드 -> 단위를 확인한 현재가

    def request_positions(self, account):
        """계좌의 실제 잔고를 요청한다. 연습 모드에는 다른 잔고가 없다."""


class SimBroker(Broker):
    """실제 주문이 나가지 않는 연습 모드. 가격은 난수로 움직인다."""

    def __init__(self, margin_of=None):
        super().__init__()
        self.margin_of = margin_of or (lambda *_: None)  # (티커, 다리, 월물) -> 1계약 증거금
        self.mid = Decimal("180.00")
        self.bond_confirmed = True  # 연습 모드에는 확인할 단위가 없다
        self.bond_mids = {t: Decimal(p) for t, p in (
            ("ZT", "101.5"), ("ZF", "103.5"), ("ZN", "104.75"), ("ZB", "105.25"), ("UB", "106.5"))}
        self.codes = []
        self.cash = Decimal(10000)
        self.held = {}  # 종목코드 -> Leg
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.step)

    def connect_server(self):
        self.connected.emit(["연습계좌"])
        self.timer.start(700)

    def close(self):
        self.timer.stop()

    def codes_for(self, product):
        today = date.today()  # 다가오는 분기 월물 3개
        months = [(today.year + (today.month + i - 1) // 12, (today.month + i - 1) % 12)
                  for i in range(1, 12)]
        quarters = [(y, m) for y, m in months if m % 3 == 2][:3]
        return [f"{product}{MONTHS[m]}{y % 100:02d}" for y, m in quarters]

    def subscribe(self, codes):
        self.codes = codes

    @property
    def book(self):
        return self.mid - Decimal("0.01"), self.mid + Decimal("0.01")

    def book_of(self, code):
        """(매수1호가, 매도1호가, 호가 단위)."""
        ticker = split_code(code)[1] if split_code(code) else ""
        if ticker not in BONDS:
            return *self.book, Decimal("0.01")
        tick = BONDS[ticker].tick
        return self.bond_mids[ticker], self.bond_mids[ticker] + tick, tick

    def step(self):
        self.mid += Decimal(random.randint(-3, 3)) / 100
        for ticker in self.bond_mids:
            self.bond_mids[ticker] += random.randint(-1, 1) * BONDS[ticker].tick
        for code in self.codes:
            bid, ask, tick = self.book_of(code)
            self.quote.emit(code, bid, ask)
            self.last.emit(code, random.choice((bid, ask)))
            self.depth.emit(code, *(
                [(price + sign * i * tick, random.randint(1, 80))
                 for i in range(5)] for price, sign in ((ask, 1), (bid, -1))))
        for order in list(self.orders.values()):
            if order.done:
                continue
            bid, ask, _ = self.book_of(order.code)
            if order.market:
                order.price = ask if order.side == BUY else bid
            if order.price >= ask if order.side == BUY else order.price <= bid:
                order.filled, order.status, order.done = order.qty, "체결", True
                self._settle(order)
                self.order_changed.emit(order)

    def _settle(self, order):
        """연습 계좌의 실현손익과 수수료를 달러 예수금에 반영한다."""
        kind = product(order.ticker)
        shares, fee = (kind.main, "7.5" if order.ticker in BONDS else "1.99") \
            if order.tag[0] == "M" else (kind.micro, "0.99")
        leg, realized = self.held.get(order.code, Leg(shares)).fill(
            order.qty if order.side == BUY else -order.qty, order.price)
        self.held[order.code] = leg
        self.cash += realized - Decimal(fee) * order.qty

    def request_funds(self, account):
        initial = maintenance = Decimal(0)
        for code, leg in self.held.items():
            prefix, ticker, month = split_code(code)
            one = self.margin_of(ticker, "M" if prefix == "S" else "X", month)
            if not one:  # 증거금을 모르는 종목은 5배(국채 25배)로 연습한다
                full = leg.average * leg.shares / (25 if ticker in BONDS else 5)
                one = full, full * Decimal("0.9")
            initial += one[0] * abs(leg.qty)
            maintenance += one[1] * abs(leg.qty)
        zero = Decimal(0)
        self.funds.emit(account, "KRW", {
            "deposit": Decimal(10_000_000), "margin": zero, "maintenance": zero,
            "available": Decimal(10_000_000)})
        self.funds.emit(account, "USD", {
            "deposit": self.cash, "margin": initial,
            "maintenance": maintenance,
            "available": max(self.cash - initial, zero)})

    def send(self, order):
        order.order_no, order.status = str(len(self.orders) + 1), "접수"
        self.orders[order.tag] = order
        return 0

    def cancel(self, order):
        order.status, order.done = "취소", True
        self.order_changed.emit(order)
        return 0


class KiwoomBroker(Broker):
    """키움 해외파생 OpenAPI-W (32비트 Windows ActiveX).

    주의: 주문유형 번호가 국내 주식 OpenAPI+ 와 반대다.
    해외파생 1=신규매도, 2=신규매수 / 국내 1=신규매수, 2=신규매도
    """

    PROG_ID = "KFOPENAPI.KFOpenAPICtrl.1"
    NEW = {"매도": 1, "매수": 2}
    CANCEL = {"매도": 3, "매수": 4}
    MARKET, LIMIT, NO_PRICE = "1", "2", "0"  # NO_PRICE: 가이드의 취소 예시 값
    QUOTE_TR = "opt10001"  # 종목정보조회. 조회한 종목은 실시간 시세가 이어서 들어온다.
    FUNDS_TR = "opw30009"  # 예수금및증거금현황조회
    # 출력 항목 이름은 확인되지 않은 후보다. 없는 이름이면 빈 값이 와서 None이 된다.
    FUNDS_FIELDS = {
        "deposit": ("외화예수금", "예수금", "예수금액"),
        "margin": ("위탁증거금", "주문증거금", "증거금"),
        "maintenance": ("유지증거금",),
        "available": ("주문가능금액", "주문가능금", "주문가능현금"),
    }
    POSITIONS_TR = "opw30003"  # 미결제잔고내역조회. 항목 이름은 역시 미확인 후보
    POSITION_FIELDS = {
        "code": ("종목코드",),
        "side": ("매도수구분", "매매구분", "구분"),
        "qty": ("수량", "잔고수량", "미결제수량", "보유수량", "청산가능수량"),
        "average": ("평균단가", "평균가", "평균가격", "약정단가", "약정가", "매입단가",
                    "체결평균가", "체결가격"),
    }
    # 종목정보조회에 월물별 증거금이 들어 있으면 쓴다. 이름은 미확인 후보
    MARGIN_FIELDS = (("위탁증거금", "개시증거금", "시작증거금"), ("유지증거금",))
    FID_LAST, FID_LAST_RAW = 140, 10  # 현재가, 현재가(진법)
    # 1~5호가는 번호가 이어진다: 가격 41~45 / 51~55, 잔량 61~65 / 71~75
    FID_ASK1, FID_BID1, FID_ASK_QTY1, FID_BID_QTY1 = 41, 51, 61, 71
    CHEJAN_CODE, CHEJAN_ORDER_NO, CHEJAN_QTY = 9001, 9203, 900
    CHEJAN_REMAIN, CHEJAN_FILL_QTY, CHEJAN_STATUS = 902, 911, 913
    CHEJAN_FILL_PRICE = 910
    CHEJAN_PRICE = 901  # 주문가격
    # 키움 개발가이드 8.4의 체결 수수료, 실현손익. 단위와 누적 여부는 적혀 있지 않다.
    CHEJAN_FEE, CHEJAN_PROFIT = 935, 8018

    def __init__(self):
        super().__init__()
        from PyQt5.QAxContainer import QAxWidget  # Windows 전용

        self.ocx = QAxWidget()
        if not self.ocx.setControl(self.PROG_ID):
            raise RuntimeError(
                "키움 해외파생 OpenAPI-W를 찾을 수 없습니다. "
                "OpenAPI-W 설치 여부와 32비트 파이썬인지 확인하세요."
            )
        self.ocx.OnEventConnect.connect(self._on_connect)
        self.ocx.OnReceiveTrData.connect(self._on_tr)
        self.ocx.OnReceiveRealData.connect(self._on_real)
        self.ocx.OnReceiveChejanData.connect(self._on_chejan)
        self.ocx.OnReceiveMsg.connect(self._on_msg)
        self.known_order_nos = set()

    def connect_server(self):
        self.ocx.dynamicCall("CommConnect(int)", 1)

    def close(self):
        self.ocx.clear()

    def _on_connect(self, code):
        if code:
            self.disconnected.emit(f"로그인 실패 또는 연결 끊김 (코드 {code})")
            return
        raw = self.ocx.dynamicCall("GetLoginInfo(QString)", "ACCNO") or ""
        self.connected.emit([a for a in str(raw).split(";") if a.strip()])

    def codes_for(self, product):
        raw = self.ocx.dynamicCall("GetGlobalFutureCodelist(QString)", product) or ""
        return [c.strip() for c in str(raw).split(";") if c.strip()]

    def subscribe(self, codes):
        for i, code in enumerate(codes):
            screen = str(1001 + i)
            self.ocx.dynamicCall("DisconnectRealData(QString)", screen)
            self.ocx.dynamicCall("SetInputValue(QString, QString)", "종목코드", code)
            result = self.ocx.dynamicCall(
                "CommRqData(QString, QString, QString, QString)",
                f"시세_{code}", self.QUOTE_TR, "", screen)
            if result:
                self.message.emit(f"{code} 시세 요청 실패 (코드 {result})")

    def _on_real(self, code, _real_type, _data):
        code = str(code).strip()
        parts = split_code(code)
        bond = parts and parts[1] in BONDS

        def text(fid):
            return str(self.ocx.dynamicCall(
                "GetCommRealData(QString, int)", _real_type, fid) or "").strip()

        def number(fid):
            value = _decimal(text(fid))
            return value and abs(value)  # 부호는 전일 대비 등락 표시라 떼어 낸다.

        def price(fid):
            if bond:
                return self.bond_price(code, text(fid), self.bond_lasts.get(code))
            return number(fid)

        def levels(price_fid, qty_fid):
            found = [(price(price_fid + i), int(number(qty_fid + i) or 0))
                     for i in range(5)]
            return [level for level in found if level[0]]

        kind = str(_real_type).strip()
        if kind == "해외선물시세":
            if bond:
                last = self.bond_last(code, text(self.FID_LAST), text(self.FID_LAST_RAW))
                self.bond_lasts[code] = last
            else:
                last = price(self.FID_LAST) or price(self.FID_LAST_RAW)
            if last:
                self.last.emit(code, last)
        if kind != "해외선물호가":
            return
        bid, ask = price(self.FID_BID1), price(self.FID_ASK1)
        if bid and ask:
            self.quote.emit(code, bid, ask)
            self.depth.emit(code,
                            levels(self.FID_ASK1, self.FID_ASK_QTY1),
                            levels(self.FID_BID1, self.FID_BID_QTY1))

    # ---------- 국채 가격 ----------
    # 105.25가 소수 105.25인지 105와 25/32인지 글자만 봐서는 모른다. 그래서 두 해석을 모두 구해
    # 기준 가격(가이드에 단위가 적힌 현재가)에 가까운 쪽을 쓰고, 정할 수 없으면 쓰지 않는다.
    def bond_readings(self, code, raw):
        """[소수로 읽은 값, 32분의 1 단위로 읽은 값]. 호가 단위에 맞지 않으면 None."""
        tick = BONDS[split_code(code)[1]].tick
        raw = raw.lstrip("+-")

        def snap(value):
            if not value or not 50 < value < 250:
                return None
            near = round(value / tick) * tick
            return near if abs(near - value) <= tick / 4 else None

        converted = _decimal(str(self.ocx.dynamicCall(
            "GetConvertPrice(QString, QString, int)", code, raw, 0) or "")) if raw else None
        return snap(_decimal(raw)), parse_price(raw) or snap(converted)

    def bond_last(self, code, plain, raw):
        """현재가(140, 소수)와 현재가(10, 진법)를 대조한다. 어긋나면 None."""
        decimal, based = self.bond_readings(code, plain)[0], self.bond_readings(code, raw)[1]
        if decimal and based and decimal != based:
            self.message.emit(f"{code} 가격 단위가 서로 맞지 않아 시세를 쓰지 않습니다.")
            return None
        return decimal or based

    def bond_price(self, code, raw, near):
        found = {v for v in self.bond_readings(code, raw) if v}
        if len(found) == 1:
            return found.pop()
        return min(found, key=lambda v: abs(v - near)) if found and near else None

    def check_bond_price(self, order, told):
        """키움이 접수한 주문가격이 보낸 가격과 다르면 바로 취소하고 국채 주문을 멈춘다."""
        if order.market or not told.strip("+-0."):
            return
        if order.price == self.bond_readings(order.code, told)[0]:
            self.bond_confirmed = True
            return
        self.bond_blocked = True
        self.message.emit(f"{order.code}: 키움에 접수된 가격({told})이 보낸 가격과 달라 취소합니다. "
                          "국채 주문을 멈췄으니 영웅문에서 확인하세요.")
        if not order.done and not order.cancel_requested:
            self.cancel(order)

    bond_blocked = False

    def _send(self, order, kind, qty, price, original, hoga=LIMIT):
        args = [order.tag, "2001", order.account, kind, order.code, qty,
                price, "0", hoga, original]
        return self.ocx.dynamicCall(
            "SendOrder(QString, QString, QString, int, QString, int, "
            "QString, QString, QString, QString)", args)

    def send(self, order):
        self.orders[order.tag] = order
        price = str(order.price)
        if order.ticker in BONDS:
            if self.bond_blocked:
                order.status, order.done = "국채 가격 단위가 달라 보내지 않음", True
                return -1
            price = format(order.price.normalize(), "f")
        result = self._send(
            order, self.NEW[order.side], order.qty,
            "0" if order.market else price, "",
            self.MARKET if order.market else self.LIMIT)
        if result != 0:
            order.status, order.done = f"전송 실패 (코드 {result})", True
        return result

    def cancel(self, order):
        if not order.order_no:
            self.message.emit(
                f"{order.code}: 주문번호를 받지 못해 취소할 수 없습니다. "
                "영웅문 글로벌에서 직접 취소하세요.")
            return -1
        result = self._send(order, self.CANCEL[order.side],
                            order.qty - order.filled, "0", order.order_no,
                            self.NO_PRICE)
        if result == 0:
            order.cancel_requested, order.status = True, "취소 요청"
        else:
            self.message.emit(f"{order.code} 취소 요청 실패 (코드 {result})")
        self.order_changed.emit(order)
        return result

    def request_funds(self, account):
        for i, currency in enumerate(("KRW", "USD")):
            for name, value in (("계좌번호", account), ("비밀번호", ""),
                                ("비밀번호입력매체", "00"), ("통화코드", currency)):
                self.ocx.dynamicCall("SetInputValue(QString, QString)", name, value)
            result = self.ocx.dynamicCall(
                "CommRqData(QString, QString, QString, QString)",
                f"계좌|{account}|{currency}", self.FUNDS_TR, "", str(3001 + i))
            if result:
                self.message.emit(f"{currency} 계좌 조회 실패 (코드 {result})")

    def request_positions(self, account):
        for name, value in (("계좌번호", account), ("비밀번호", ""),
                            ("비밀번호입력매체", "00"), ("통화코드", "USD")):
            self.ocx.dynamicCall("SetInputValue(QString, QString)", name, value)
        result = self.ocx.dynamicCall(
            "CommRqData(QString, QString, QString, QString)",
            f"잔고|{account}", self.POSITIONS_TR, "", "3003")
        if result:
            self.message.emit(f"잔고 조회 실패 (코드 {result})")

    def _receive_positions(self, account, tr_code, record):
        def text(row, key):
            found = (str(self.ocx.dynamicCall(
                "GetCommData(QString, QString, int, QString)",
                tr_code, record, row, name) or "").strip()
                for name in self.POSITION_FIELDS[key])
            return next((t for t in found if t), "")

        held = []
        for row in range(100):
            code = text(row, "code")
            if not code:
                break
            qty = _decimal(text(row, "qty"))
            average = parse_price(text(row, "average")) or _decimal(text(row, "average"))
            side = text(row, "side")
            sign = (-1 if "매도" in side or side == "1" or (qty and qty < 0)
                    else 1 if "매수" in side or side == "2" else 0)
            if qty == 0:
                continue
            if not (qty and average and sign):  # 반쪽 정보로 잔고를 보여주지 않는다
                self.message.emit("키움 잔고 형식을 읽지 못했습니다. "
                                  "이 프로그램에서 낸 주문만 표시합니다.")
                return
            held.append((code, sign * abs(int(qty)), abs(average)))
        if not held and _int(str(self.ocx.dynamicCall(
                "GetRepeatCnt(QString, QString)", tr_code, record) or "")):
            self.message.emit("키움 잔고 항목을 찾지 못했습니다. "
                              "이 프로그램에서 낸 주문만 표시합니다.")
            return
        self.positions.emit(account, held)

    def _receive_funds(self, account, currency, tr_code, record):
        def text(row, name):
            return str(self.ocx.dynamicCall(
                "GetCommData(QString, QString, int, QString)",
                tr_code, record, row, name) or "").strip()

        # 통화별로 여러 줄이 오는 경우 요청한 통화의 줄을 고른다.
        row = next((r for r in range(10) if text(r, "통화코드") == currency), None)
        if row is None:
            if text(0, "통화코드"):
                self.message.emit(f"계좌 조회 응답에 {currency} 줄이 없습니다.")
                return
            row = 0
        values = {}
        for key, names in self.FUNDS_FIELDS.items():
            found = (_decimal(text(row, name)) for name in names)
            values[key] = next((v for v in found if v is not None), None)
        self.funds.emit(account, currency, values)

    def _on_tr(self, _screen, rq_name, tr_code, record, *_):
        if str(rq_name).startswith("계좌|"):
            _, account, currency = str(rq_name).split("|")
            self._receive_funds(account, currency, tr_code, record)
            return
        if str(rq_name).startswith("잔고|"):
            self._receive_positions(str(rq_name).split("|")[1], tr_code, record)
            return
        if str(rq_name).startswith("시세_"):
            found = [next((v for v in (_decimal(str(self.ocx.dynamicCall(
                "GetCommData(QString, QString, int, QString)", tr_code, record, 0, name)
                or "").strip()) for name in names) if v), None) for names in self.MARGIN_FIELDS]
            if any(found):
                self.margin.emit(str(rq_name)[3:], *found)
            return
        order = self.orders.get(str(rq_name))
        if order is None or order.order_no:
            return
        number = str(self.ocx.dynamicCall(
            "GetCommData(QString, QString, int, QString)",
            tr_code, record, 0, "주문번호") or "").strip()
        if number.strip("0"):
            order.order_no = number
            self.known_order_nos.add(number)
            self.order_changed.emit(order)

    def _on_chejan(self, gubun, _count, _fids):
        self.account_changed.emit()
        if str(gubun).strip() != "0":  # 0: 주문체결, 1: 잔고
            return

        def text(fid):
            return str(self.ocx.dynamicCall("GetChejanData(int)", fid) or "").strip()

        self.apply_chejan(
            text(self.CHEJAN_CODE), text(self.CHEJAN_ORDER_NO),
            _int(text(self.CHEJAN_QTY)), _int(text(self.CHEJAN_REMAIN)),
            _int(text(self.CHEJAN_FILL_QTY)), text(self.CHEJAN_STATUS),
            text(self.CHEJAN_FEE), text(self.CHEJAN_FILL_PRICE),
            text(self.CHEJAN_PROFIT))
        order = self._match(text(self.CHEJAN_CODE), text(self.CHEJAN_ORDER_NO), None)
        if order and order.ticker in BONDS:
            self.check_bond_price(order, text(self.CHEJAN_PRICE))

    def apply_chejan(self, code, number, qty, remain, fill_qty, status, fee="",
                     fill_price="", profit=""):
        order = self._match(code, number, qty)
        self.known_order_nos.add(number)
        if order is None:
            return
        order.order_no = order.order_no or number
        if fee.strip("0."):
            order.kiwoom_fee = fee
            # 나눠 체결되면 누적값인지 건별 값인지 알 수 없어 한 번에 체결된 것만 쓴다.
            if not order.filled and fill_qty == order.qty and remain == 0:
                order.whole_fee = _decimal(fee)
        if fill_qty and remain is not None and not order.cancel_requested:
            added = max(order.qty - remain - order.filled, 0)
            price = abs((self.bond_price(code, fill_price, order.price)
                         if order.ticker in BONDS else _decimal(fill_price)) or Decimal(0))
            if abs(price - order.price) > order.price / 10:
                price = order.price  # 빈 값이거나 단위가 다른 값
            order.fill_value += price * added
            order.filled += added
            if added and _decimal(profit):
                order.profits.append(_decimal(profit))
        # 취소 후에도 미체결이 0이 되므로, 취소 요청 뒤에는 체결로 단정하지 않는다.
        if order.cancel_requested:
            order.status = f"취소 요청 (통보: {status or '-'}, 영웅문에서 확인)"
            order.done = remain == 0
        else:
            order.done = order.filled >= order.qty
            order.status = "체결" if order.done else (status or "접수")
        self.order_changed.emit(order)

    def _match(self, code, number, qty):
        for order in self.orders.values():
            if order.order_no and _same_number(order.order_no, number):
                return order
        if number in self.known_order_nos:
            return None
        for order in self.orders.values():
            if (not order.order_no and not order.done and order.code == code
                    and qty in (None, order.qty)):
                return order
        return None

    def _on_msg(self, _screen, rq_name, _tr, text):
        # 조회 성공 안내가 주문 거부 같은 중요한 메시지를 덮지 않게 한다.
        text = str(text)
        if str(rq_name) in self.orders or not ("완료" in text or "정상" in text):
            self.message.emit(text)


def _same_number(a, b):
    return a.lstrip("0") == b.lstrip("0")


def _decimal(text):
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _int(text):
    try:
        return abs(int(Decimal(text)))
    except InvalidOperation:
        return None
