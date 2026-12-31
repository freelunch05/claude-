"""누적 손익($) 선 그래프. 첫 거래 전을 0으로 두고 시작한다. 점 위에 마우스를 올리면 값이 보인다."""
from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import QWidget

SURFACE, GRID = QColor("#14171c"), QColor("#3a424e")
INK, MUTED, LINE = QColor("#f2f4f7"), QColor("#b9c1cc"), QColor("#3987e5")


def money(value, sign=False):
    mark = "-" if value < 0 else "+" if sign else ""
    return f"{mark}${abs(value):,.2f}"


class ProfitChart(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(230)
        self.setMouseTracking(True)
        self.rows, self.hover = [], None

    def set_rows(self, rows):
        self.rows, self.hover = rows, None
        self.update()

    def _plot(self):
        side, line = self._text_size()
        return QRectF(side + 10, 14, max(self.width() - side * 2 - 30, 10),
                      self.height() - line - 24)

    def _text_size(self):
        """글자 크기에 맞춘 금액 칸의 너비와 줄 높이."""
        metrics = self.fontMetrics()
        return metrics.horizontalAdvance("-$000,000.00"), metrics.height() + 4

    def points(self):
        plot, values = self._plot(), [0.0] + [float(r.cumulative) for r in self.rows]
        low, high = min(values), max(values)
        margin = (high - low) * 0.1 or 1
        low, high = low - margin, high + margin
        gap = plot.width() / (len(values) - 1)
        return low, high, [
            QPointF(plot.left() + i * gap,
                    plot.bottom() - (v - low) / (high - low) * plot.height())
            for i, v in enumerate(values)]

    def mouseMoveEvent(self, event):
        if self.rows:
            points = self.points()[2]
            self.hover = min(range(1, len(points)),
                             key=lambda i: abs(points[i].x() - event.x()))
            self.update()

    def leaveEvent(self, _event):
        self.hover = None
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), SURFACE)
        if not self.rows:
            p.setPen(MUTED)
            p.drawText(self.rect(), Qt.AlignCenter,
                       "아직 기록이 없습니다. 거래할 때마다 그래프가 이어집니다.")
            return
        plot, (side, line) = self._plot(), self._text_size()
        low, high, points = self.points()
        for i in range(4):
            y = plot.bottom() - plot.height() * i / 3
            p.setPen(QPen(GRID, 1))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(MUTED)
            p.drawText(QRectF(0, y - line / 2, side, line), Qt.AlignRight | Qt.AlignVCenter,
                       money(low + (high - low) * i / 3))
        zero = plot.bottom() - (0 - low) / (high - low) * plot.height()
        p.setPen(QPen(MUTED, 1, Qt.DashLine))  # 손익 0 기준선
        p.drawLine(QPointF(plot.left(), zero), QPointF(plot.right(), zero))
        p.setPen(MUTED)
        box = QRectF(plot.left(), plot.bottom() + 6, plot.width(), line)
        p.drawText(box, Qt.AlignLeft, "시작")
        p.drawText(box, Qt.AlignRight, self.rows[-1].when[:16])

        p.setPen(QPen(LINE, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for a, b in zip(points, points[1:]):
            p.drawLine(a, b)
        self._dot(p, points[-1])
        p.setPen(INK)
        p.drawText(QRectF(points[-1].x() + 10, points[-1].y() - line / 2, side + 10, line),
                   Qt.AlignLeft | Qt.AlignVCenter, money(self.rows[-1].cumulative, True))
        if self.hover is not None:
            self._tooltip(p, plot, points[self.hover], self.rows[self.hover - 1])

    def _dot(self, p, point):
        p.setPen(QPen(SURFACE, 2))
        p.setBrush(LINE)
        p.drawEllipse(point, 5, 5)
        p.setBrush(Qt.NoBrush)

    def _tooltip(self, p, plot, point, row):
        p.setPen(QPen(MUTED, 1))
        p.drawLine(QPointF(point.x(), plot.top()), QPointF(point.x(), plot.bottom()))
        self._dot(p, point)
        percent = "" if row.percent is None else f" (증거금 대비 {row.percent:+.2f}%)"
        lines = [row.when, *filter(None, (row.label, row.count)),
                 f"손익 {money(row.profit, True)}{percent}",
                 f"누적 손익 {money(row.cumulative, True)}"]
        metrics = p.fontMetrics()
        width = max(metrics.horizontalAdvance(t) for t in lines) + 20
        height = metrics.lineSpacing() * (len(lines) + 1)
        x = point.x() + 12
        if x + width > self.width():
            x = max(point.x() - 12 - width, 0)
        box = QRectF(x, plot.top(), width, height)
        p.setPen(QPen(GRID, 1))
        p.setBrush(QColor("#252b34"))
        p.drawRoundedRect(box, 4, 4)
        p.setPen(INK)
        p.drawText(box.adjusted(10, 7, -10, -7), Qt.AlignLeft, "\n".join(lines))
