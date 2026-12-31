"""총 자산 추이 선 그래프. 점 위에 마우스를 올리면 값이 보인다."""
from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import QWidget

SURFACE, GRID = QColor("#14171c"), QColor("#3a424e")
INK, MUTED, LINE = QColor("#f2f4f7"), QColor("#b9c1cc"), QColor("#3987e5")


def money(value, sign=False):
    mark = "-" if value < 0 else "+" if sign else ""
    return f"{mark}${abs(value):,.2f}"


class AssetChart(QWidget):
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
        return metrics.horizontalAdvance("₩000,000,000"), metrics.height() + 4

    def points(self):
        plot, values = self._plot(), [float(r.total) for r in self.rows]
        low, high = min(values), max(values)
        margin = (high - low) * 0.1 or abs(high) * 0.01 or 1
        low, high = low - margin, high + margin
        gap = plot.width() / max(len(values) - 1, 1)
        return low, high, [
            QPointF(plot.left() + i * gap if len(values) > 1 else plot.center().x(),
                    plot.bottom() - (v - low) / (high - low) * plot.height())
            for i, v in enumerate(values)]

    def mouseMoveEvent(self, event):
        if self.rows:
            points = self.points()[2]
            self.hover = min(range(len(points)),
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
                       f"₩{low + (high - low) * i / 3:,.0f}")
        ends = {0: Qt.AlignLeft, len(points) - 1: Qt.AlignRight}
        for i, align in ends.items():
            box = QRectF(plot.left(), plot.bottom() + 6, plot.width(), line)
            p.drawText(box, align if len(points) > 1 else Qt.AlignHCenter,
                       self.rows[i].when[:16])

        p.setPen(QPen(LINE, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for a, b in zip(points, points[1:]):
            p.drawLine(a, b)
        self._dot(p, points[-1])
        p.setPen(INK)
        p.drawText(QRectF(points[-1].x() + 10, points[-1].y() - line / 2, side + 10, line),
                   Qt.AlignLeft | Qt.AlignVCenter, f"₩{self.rows[-1].total:,.0f}")
        if self.hover is not None:
            self._tooltip(p, plot, points[self.hover], self.rows[self.hover])

    def _dot(self, p, point):
        p.setPen(QPen(SURFACE, 2))
        p.setBrush(LINE)
        p.drawEllipse(point, 5, 5)
        p.setBrush(Qt.NoBrush)

    def _tooltip(self, p, plot, point, row):
        p.setPen(QPen(MUTED, 1))
        p.drawLine(QPointF(point.x(), plot.top()), QPointF(point.x(), plot.bottom()))
        self._dot(p, point)
        lines = [row.when, *filter(None, (row.label, row.count)), f"총 자산 ₩{row.total:,.0f}"]
        if row.percent is not None:
            lines.append(f"{money(row.change, True)} (증거금 대비 {row.percent:+.2f}%)")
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
