"""5단계 호가창. 누른 칸의 방향과 가격을 알린다 (주문은 나가지 않는다)."""
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

from core import BUY, SELL

LEVELS = 5
ASK, BID = QColor("#17263f"), QColor("#3a1c22")  # 매도 파랑, 매수 빨강 (국내 관례)
CHOSEN, DARK, INK = QColor("#ffb020"), QColor("#14171c"), QColor("#e6e8eb")


class OrderBook(QTableWidget):
    picked = pyqtSignal(object, object)  # 가격, 방향 (왼쪽 칸 매도, 가격 칸 None, 오른쪽 칸 매수)
    stepped = pyqtSignal(int)  # 휠: 위 +1틱, 아래 -1틱

    def __init__(self):
        super().__init__(LEVELS * 2, 3)
        self.setHorizontalHeaderLabels(["매도잔량", "가격", "매수잔량"])
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.setEditTriggers(self.NoEditTriggers)
        self.setSelectionMode(self.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.prices = [None] * LEVELS * 2
        self.price_text = str  # 가격 표시 방법
        self.marked = None  # 주문 가격으로 고른 값
        for row in range(LEVELS * 2):
            for column in range(3):
                item = QTableWidgetItem()
                item.setTextAlignment(Qt.AlignCenter)
                item.setBackground(ASK if row < LEVELS else BID)
                self.setItem(row, column, item)
        self.cellClicked.connect(self._clicked)

    def set_row_height(self, height):
        for row in range(self.rowCount()):
            self.setRowHeight(row, height)
        self.horizontalHeader().setFixedHeight(height + 4)
        self.setFixedHeight(height * (LEVELS * 2 + 1) + height // 2 + 8)

    def show_depth(self, asks, bids):
        """asks, bids: 1호가부터 [(가격, 잔량)]. 화면에는 높은 가격이 위로 간다."""
        asks = (list(asks) + [None] * LEVELS)[:LEVELS]
        bids = (list(bids) + [None] * LEVELS)[:LEVELS]
        for row, level in enumerate(asks[::-1] + bids):
            price, qty = level or (None, None)
            self.prices[row] = price
            side = 0 if row < LEVELS else 2
            self.item(row, 1).setText("" if price is None else self.price_text(price))
            self.item(row, side).setText("" if qty is None else f"{qty:,}")
        self.mark(self.marked)

    def mark(self, price):
        """주문 가격과 같은 줄의 가격을 노란색으로 표시한다."""
        self.marked = price
        for row, own in enumerate(self.prices):
            chosen = own is not None and own == price
            self.item(row, 1).setBackground(
                CHOSEN if chosen else ASK if row < LEVELS else BID)
            self.item(row, 1).setForeground(DARK if chosen else INK)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.stepped.emit(1 if delta > 0 else -1)
        event.accept()

    def _clicked(self, row, column):
        if self.prices[row] is not None:
            self.picked.emit(self.prices[row], (SELL, None, BUY)[column])
