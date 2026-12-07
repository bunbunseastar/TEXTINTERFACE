"""按住的地方发光（P18，1.14.0）：窗口里靠近被按部位的地方出现一圈淡光，压感越强越亮、越大，退了就暗下去。

盖在窗口内容上面的一层透明小部件，不接鼠标。标题栏和边框是系统画的，画不上去，所以画在内容区挨着它们的边上。
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QRadialGradient
from PySide6.QtWidgets import QWidget

from ati.body.sensation import BodyFeel

#: 刷新间隔（毫秒）
FRAME_MS = 50
#: 低于这个压感不画
MIN_SHOWN = 0.04


def glow_spots(feel: BodyFeel, width: int, height: int) -> list[tuple[float, float, float]]:
    """每个发光点：(x, y, 强度)，就在按下的那个点上（1.14.2）。坐标是内容区里的。"""
    return [(spot.x * width, spot.y * height, spot.value) for spot in feel.spots if spot.value >= MIN_SHOWN]


class GlowLayer(QWidget):
    def __init__(self, parent: QWidget, feel: Callable[[], BodyFeel], color: str, input_top: Callable[[], int]) -> None:
        super().__init__(parent)
        self._feel = feel
        self._color = QColor(color)
        self._input_top = input_top
        self.enabled = True
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def kick(self) -> None:
        """有新的刺激：开始刷新（没感觉了自己停）。"""
        if not self.enabled:
            return
        if not self._timer.isActive():
            self._timer.start()
        self._tick()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self._timer.stop()
            self.hide()

    def _tick(self) -> None:
        feel = self._feel()
        feel.advance()
        parent = self.parentWidget()
        self.setGeometry(parent.rect())
        if not self.enabled or not glow_spots(feel, self.width(), self.height()):
            self.hide()
            if not feel.pressing:
                self._timer.stop()
            return
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        spots = glow_spots(self._feel(), self.width(), self.height())
        if not spots:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for x, y, value in spots:
            radius = 20 + 110 * value  # 压感越强、按得越久，光越大（看得见往外扩散）
            gradient = QRadialGradient(QPointF(x, y), radius)
            inner = QColor(self._color)
            inner.setAlphaF(min(0.45, 0.5 * value))
            outer = QColor(self._color)
            outer.setAlphaF(0.0)
            gradient.setColorAt(0.0, inner)
            gradient.setColorAt(1.0, outer)
            painter.setBrush(gradient)
            painter.drawEllipse(QPointF(x, y), radius, radius)
        painter.end()
