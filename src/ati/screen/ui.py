"""屏幕分享的界面（P23，1.25.0）：圈一块区域、从列表里选一个窗口、开着时屏幕上的标记和「停」按钮。

这些都属于用户，她碰不到。标记（橙色的框）和「停」按钮那一条设成「截屏时看不见」，她看到的画面里没有它们。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ati.screen.capture import WindowInfo, exclude_from_capture

#: 圈的区域至少多大（逻辑像素）
MIN_REGION = (80, 60)
MARK_COLOR = QColor("#ff8c1a")
_OVERLAY_FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)


class _RegionOverlay(QWidget):
    """盖住一块屏幕的半透明层：按住拖出一块。"""

    picked = Signal(QRect)
    cancelled = Signal()

    def __init__(self, screen_geometry: QRect) -> None:
        super().__init__(None, _OVERLAY_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(screen_geometry)
        self._start: QPoint | None = None
        self._end: QPoint | None = None

    def selection(self) -> QRect | None:
        if self._start is None or self._end is None:
            return None
        return QRect(self._start, self._end).normalized()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 110))
        chosen = self.selection()
        if chosen is not None:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(chosen, Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setPen(QPen(MARK_COLOR, 3))
            painter.drawRect(chosen.adjusted(-1, -1, 0, 0))
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(chosen.bottomLeft() + QPoint(4, 18), f"{chosen.width()} × {chosen.height()}")
        painter.setPen(Qt.GlobalColor.white)
        font = painter.font()
        font.setPixelSize(18)
        painter.setFont(font)
        painter.drawText(self.rect().adjusted(0, 40, 0, 0), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                         "按住鼠标拖出一块给她看 · 松开就开始 · Esc 或右键取消")
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt
        if event.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = self._end = event.position().toPoint()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt
        if self._start is not None:
            self._end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt
        if event.button() != Qt.MouseButton.LeftButton or self._start is None:
            return
        chosen = self.selection()
        self._start = self._end = None
        if chosen is None or chosen.width() < MIN_REGION[0] or chosen.height() < MIN_REGION[1]:
            self.update()  # 太小了（多半是点了一下）：重新拖
            return
        self.picked.emit(chosen.translated(self.geometry().topLeft()))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()


class RegionPicker(QWidget):
    """每块屏幕盖一层，用户在哪块屏幕上拖都行。picked(区域，Qt 的逻辑坐标) 或 cancelled 之后自己关掉。"""

    picked = Signal(QRect)
    cancelled = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._overlays: list[_RegionOverlay] = []

    def start(self) -> None:
        for screen in QGuiApplication.screens():
            overlay = _RegionOverlay(screen.geometry())
            overlay.picked.connect(self._picked)
            overlay.cancelled.connect(self._cancelled)
            overlay.show()
            overlay.raise_()
            overlay.activateWindow()
            self._overlays.append(overlay)

    def _close_all(self) -> None:
        overlays, self._overlays = self._overlays, []
        for overlay in overlays:
            overlay.close()

    def _picked(self, rect: QRect) -> None:
        self._close_all()
        self.picked.emit(rect)

    def _cancelled(self) -> None:
        self._close_all()
        self.cancelled.emit()


class WindowChooser(QDialog):
    """从列表里选一个窗口给她看。这个程序自己的窗口不在里面。"""

    def __init__(self, windows: list[WindowInfo], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # 1.25.1：不挡别的窗口、浮在最前面、关了就删。用 show()，不要用 exec()：
        # 挡着别的窗口的对话框藏在后面时，她的窗口和「停」都点不动（用户遇到过）
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("给她看一个窗口")
        self.resize(560, 420)
        layout = QVBoxLayout(self)
        note = QLabel("选一个窗口：她只看这个窗口里的东西（被别的窗口挡着也只看它自己）。"
                      "窗口最小化时不看；窗口关掉就停。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.list = QListWidget()
        for info in windows:
            item = QListWidgetItem(info.label)
            item.setData(Qt.ItemDataRole.UserRole, info)
            self.list.addItem(item)
        if windows:
            self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        layout.addWidget(self.list)
        buttons = QDialogButtonBox()
        self.ok_button = buttons.addButton("给她看这个窗口", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.ok_button.setEnabled(bool(windows))
        layout.addWidget(buttons)

    def chosen(self) -> WindowInfo | None:
        item = self.list.currentItem()
        return None if item is None else item.data(Qt.ItemDataRole.UserRole)


class _Frame(QWidget):
    """圈住给她看的那一块的橙色框。鼠标穿过去，截屏时看不见。"""

    def __init__(self) -> None:
        super().__init__(None, _OVERLAY_FLAGS | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt
        painter = QPainter(self)
        painter.setPen(QPen(MARK_COLOR, 4))
        painter.drawRect(self.rect().adjusted(2, 2, -2, -2))
        painter.end()


class _Bar(QWidget):
    """「她在看」那一条：说明和「停」按钮。可以拖着挪开。截屏时看不见。"""

    stop_clicked = Signal()

    def __init__(self) -> None:
        super().__init__(None, _OVERLAY_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet(
            "QWidget{background:#2a1a08;color:#ffd9b0;font-size:13px}"
            "QPushButton{background:#ff8c1a;color:#1a1005;font-weight:bold;border:none;padding:4px 14px;border-radius:3px}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 6, 4)
        dot = QLabel("●")
        dot.setStyleSheet(f"color:{MARK_COLOR.name()}")
        layout.addWidget(dot)
        self.label = QLabel("她在看你给她的屏幕")
        layout.addWidget(self.label)
        self.stop_button = QPushButton("停")
        self.stop_button.setToolTip("不给她看了")
        self.stop_button.clicked.connect(self.stop_clicked)
        layout.addWidget(self.stop_button)
        self._grab: QPoint | None = None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt
        if self._grab is not None:
            self.move(event.globalPosition().toPoint() - self._grab)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt
        self._grab = None


class ShareMarker(QWidget):
    """开着时屏幕上的标记：给她看的那一块围一圈橙色框，屏幕上方一条「她在看 … 停」。"""

    stop_clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.frame = _Frame()
        self.bar = _Bar()
        self.bar.stop_clicked.connect(self.stop_clicked)
        self._placed_bar = False

    def show_at(self, rect: QRect | None) -> None:
        """框放在 rect（Qt 的逻辑坐标）；None 表示现在没有可框的（窗口最小化了），只留那一条。"""
        if rect is None:
            self.frame.hide()
        else:
            if self.frame.geometry() != rect:
                self.frame.setGeometry(rect)
            if not self.frame.isVisible():
                self.frame.show()
                exclude_from_capture(self.frame)
        if not self._placed_bar:
            self._placed_bar = True
            self.bar.adjustSize()
            screen = QGuiApplication.screenAt(rect.center()) if rect is not None else None
            area = (screen or QGuiApplication.primaryScreen()).availableGeometry()
            self.bar.move(area.center().x() - max(self.bar.width(), 360) // 2, area.top() + 6)
            self.bar.show()
            exclude_from_capture(self.bar)

    def set_text(self, text: str) -> None:
        if self.bar.label.text() != text:
            self.bar.label.setText(text)
            self.bar.adjustSize()

    def close_all(self) -> None:
        self.frame.close()
        self.bar.close()
        self._placed_bar = False
