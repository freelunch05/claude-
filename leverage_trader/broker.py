"""주문 창구: 연습용 SimBroker 와 키움 해외파생 OpenAPI-W 용 KiwoomBroker."""
import random
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from PyQt5.QtCore import QObject, QTimer, pyqtSignal

from core import BUY


@dataclass
class Order:
    tag: str
    account: str
    code: str
    side: str
    qty: int
    price: Decimal
    ticker: str = ""
    order_no: str = ""
    filled: int = 0
    status: str = "전송"
    done: bool = False
    cancel_requested: bool = False


class Broker(QObject):
    connected = pyqtSignal(list)  # 계좌 목록
    disconnected = pyqtSignal(str)
    quote = pyqtSignal(str, object, object)  # 종목코드, 매수1호가, 매도1호가
    order_changed = pyqtSignal(object)
    message = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.orders = {}


class SimBroker(Broker):
    """실제 주문이 나가지 않는 연습 모드. 가격은 난수로 움직인다."""

    def __init__(self):
        super().__init__()
        self.mid = Decimal("180.00")
        self.codes = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.step)

    def connect_server(self):
        self.connected.emit(["연습계좌"])
        self.timer.start(700)

    def close(self):
        self.timer.stop()

    def codes_for(self, product):
        return [product + "-SIM"]

    def subscribe(self, codes):
        self.codes = codes

    @property
    def book(self):
        return self.mid - Decimal("0.01"), self.mid + Decimal("0.01")

    def step(self):
        self.mid += Decimal(random.randint(-3, 3)) / 100
        bid, ask = self.book
        for code in self.codes:
            self.quote.emit(code, bid, ask)
        for order in list(self.orders.values()):
            if order.done:
                continue
            if order.price >= ask if order.side == BUY else order.price <= bid:
                order.filled, order.status, order.done = order.qty, "체결", True
                self.order_changed.emit(order)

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
    LIMIT = "2"
    QUOTE_TR = "opt10001"  # 종목정보조회. 조회한 종목은 실시간 시세가 이어서 들어온다.
    FID_ASK1, FID_BID1 = 41, 51
    CHEJAN_CODE, CHEJAN_ORDER_NO, CHEJAN_QTY = 9001, 9203, 900
    CHEJAN_REMAIN, CHEJAN_FILL_QTY, CHEJAN_STATUS = 902, 911, 913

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
        def price(fid):
            raw = self.ocx.dynamicCall(
                "GetCommRealData(QString, int)", _real_type, fid)
            try:  # 부호는 전일 대비 등락 표시라 떼어 낸다.
                return abs(Decimal(str(raw).strip()))
            except InvalidOperation:
                return None

        if str(_real_type).strip() != "해외선물호가":
            return
        bid, ask = price(self.FID_BID1), price(self.FID_ASK1)
        if bid and ask:
            self.quote.emit(str(code).strip(), bid, ask)

    def _send(self, order, kind, qty, price, original):
        args = [order.tag, "2001", order.account, kind, order.code, qty,
                price, "0", self.LIMIT, original]
        return self.ocx.dynamicCall(
            "SendOrder(QString, QString, QString, int, QString, int, "
            "QString, QString, QString, QString)", args)

    def send(self, order):
        self.orders[order.tag] = order
        result = self._send(
            order, self.NEW[order.side], order.qty, str(order.price), "")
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
                            order.qty - order.filled, "0", order.order_no)
        if result == 0:
            order.cancel_requested, order.status = True, "취소 요청"
        else:
            self.message.emit(f"{order.code} 취소 요청 실패 (코드 {result})")
        self.order_changed.emit(order)
        return result

    def _on_tr(self, _screen, rq_name, tr_code, record, *_):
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
        if str(gubun).strip() != "0":  # 0: 주문체결, 1: 잔고
            return

        def text(fid):
            return str(self.ocx.dynamicCall("GetChejanData(int)", fid) or "").strip()

        self.apply_chejan(
            text(self.CHEJAN_CODE), text(self.CHEJAN_ORDER_NO),
            _int(text(self.CHEJAN_QTY)), _int(text(self.CHEJAN_REMAIN)),
            _int(text(self.CHEJAN_FILL_QTY)), text(self.CHEJAN_STATUS))

    def apply_chejan(self, code, number, qty, remain, fill_qty, status):
        order = self._match(code, number, qty)
        self.known_order_nos.add(number)
        if order is None:
            return
        order.order_no = order.order_no or number
        if fill_qty and remain is not None and not order.cancel_requested:
            order.filled = max(order.filled, order.qty - remain)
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

    def _on_msg(self, _screen, _rq, _tr, text):
        self.message.emit(str(text))


def _same_number(a, b):
    return a.lstrip("0") == b.lstrip("0")


def _int(text):
    try:
        return abs(int(Decimal(text)))
    except InvalidOperation:
        return None
