"""5단계 호가창. 가격을 누르면 그 가격을 알린다 (주문은 나가지 않는다)."""
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

LEVELS = 5
ASK, BID = QColor("#17263f"), QColor("#3a1c22")  # 매도 파랑, 매수 빨강 (국내 관례)


class OrderBook(QTableWidget):
    price_clicked = pyqtSignal(object)

    def __init__(self):
        super().__init__(LEVELS * 2, 3)
        self.setHorizontalHeaderLabels(["매도잔량", "가격", "매수잔량"])
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(24)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.setEditTriggers(self.NoEditTriggers)
        self.setSelectionMode(self.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFixedHeight(24 * LEVELS * 2 + 36)
        self.prices = [None] * LEVELS * 2
        for row in range(LEVELS * 2):
            for column in range(3):
                item = QTableWidgetItem()
                item.setTextAlignment(Qt.AlignCenter)
                item.setBackground(ASK if row < LEVELS else BID)
                self.setItem(row, column, item)
        self.cellClicked.connect(self._clicked)

    def show_depth(self, asks, bids):
        """asks, bids: 1호가부터 [(가격, 잔량)]. 화면에는 높은 가격이 위로 간다."""
        asks = (list(asks) + [None] * LEVELS)[:LEVELS]
        bids = (list(bids) + [None] * LEVELS)[:LEVELS]
        for row, level in enumerate(asks[::-1] + bids):
            price, qty = level or (None, None)
            self.prices[row] = price
            side = 0 if row < LEVELS else 2
            self.item(row, 1).setText("" if price is None else str(price))
            self.item(row, side).setText("" if qty is None else f"{qty:,}")

    def _clicked(self, row, _column):
        if self.prices[row] is not None:
            self.price_clicked.emit(self.prices[row])
