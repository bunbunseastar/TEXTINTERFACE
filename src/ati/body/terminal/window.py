"""文字窗口：一个独立的桌面窗口，上面是文字显示区，下面是输入框。

使用系统原生的标题栏和边框，因此拖动、缩放、最小化、恢复由系统提供。
窗口里不放任何管理功能；置顶和暂停放在右键菜单和托盘菜单中。
"""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QIcon, QMoveEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import QFrame, QMenu, QVBoxLayout, QWidget

from ati.body.terminal.display import TerminalDisplay
from ati.body.terminal.gestures import (
    CLICK_GAP_MS,
    GESTURE_SETTLE_MS,
    Sample,
    describe_clicks,
    describe_gesture,
)
from ati.body.terminal.input_widget import InputWidget
from ati.body.terminal.native_frame import apply_title_bar_colors
from ati.settings.manager import AppearanceSection, WindowSection

PAUSED_SUFFIX = " · 已暂停"

#: 程序或角色改变窗口之后，这么长时间内的变化不算用户的操作
PROGRAMMATIC_GRACE_SECONDS = 0.8

WINDOW_RESIZED = "window_resized"
WINDOW_MINIMIZED = "window_minimized"
WINDOW_RESTORED = "window_restored"


def build_stylesheet(appearance: AppearanceSection) -> str:
    bg = appearance.background
    return f"""
        TerminalWindow {{ background: {bg}; }}
        QTextEdit, QPlainTextEdit {{
            background: {bg};
            color: {appearance.text_color};
            border: none;
            selection-background-color: #2f4a3c;
            selection-color: #eaf6ec;
        }}
        QPlainTextEdit {{ color: {appearance.user_text_color}; }}
        #separator {{ background: #2a322d; border: none; }}
        QScrollBar:vertical {{ background: {bg}; width: 8px; margin: 0; }}
        QScrollBar::handle:vertical {{ background: #2c3830; min-height: 24px; border-radius: 4px; }}
        QScrollBar::handle:vertical:hover {{ background: #3d4f44; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
    """


class TerminalWindow(QWidget):
    #: 用户发送了一条消息
    message_submitted = Signal(str)
    #: 用户在右键菜单中切换了暂停
    pause_requested = Signal(bool)
    #: 置顶状态改变
    always_on_top_changed = Signal(bool)
    #: 用户点了关闭按钮，窗口被隐藏到托盘
    hidden_to_tray = Signal()
    #: 窗口真正关闭（程序应当退出）
    closed = Signal()
    #: 用户亲自操作了窗口：(种类, 说明)。见 BodySignals.window_event。
    user_window_event = Signal(str, object)

    def __init__(
        self,
        window: WindowSection,
        appearance: AppearanceSection,
        icon: QIcon | None = None,
    ) -> None:
        super().__init__()
        self._base_title = window.title
        self._appearance = appearance
        #: 标题栏深色配色是否生效（取决于操作系统是否支持）
        self.title_bar_styled = False
        self._paused = False
        self._force_close = False
        #: 关闭按钮是否改为隐藏到托盘。只有托盘图标真的可用时才由程序打开。
        self.close_to_tray = False
        #: 用户主动关闭（隐藏）了窗口
        self.hidden_by_user = False
        #: 在这个时间（time.monotonic()）之前发生的窗口变化是程序或角色造成的
        self._programmatic_until = 0.0
        #: 窗口静止时的位置和大小（用来说明用户把窗口从哪儿拖到哪儿、从多大调成了多大）
        self._resting: Sample | None = None
        #: 用户正在拖动或缩放：这一次动作里窗口经过的位置和大小。停下来之后归纳成一句话（见 gestures.py）
        self._gesture: list[Sample] = []
        self._gesture_timer = QTimer(self)
        self._gesture_timer.setSingleShot(True)
        self._gesture_timer.setInterval(GESTURE_SETTLE_MS)
        self._gesture_timer.timeout.connect(self._finish_gesture)
        #: 用户正在连着点：点了几下、第一下的时间、点在哪里
        self._clicks = 0
        self._clicks_started = 0.0
        self._click_places: set[str] = set()
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(CLICK_GAP_MS)
        self._click_timer.timeout.connect(self._finish_clicks)

        self.setWindowTitle(window.title)
        if icon is not None:
            self.setWindowIcon(icon)
        self.setMinimumSize(window.min_width, window.min_height)
        self.resize(window.width, window.height)
        if window.always_on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self.display = TerminalDisplay(appearance, self)
        self.separator = QFrame(self)
        self.separator.setObjectName("separator")
        self.separator.setFixedHeight(1)
        self.input = InputWidget(appearance, self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.display, 1)
        layout.addWidget(self.separator)
        layout.addWidget(self.input)

        self.setStyleSheet(build_stylesheet(appearance))

        # 只是看用户点了哪里，不拦下任何点击
        self.display.viewport().installEventFilter(self)
        self.input.viewport().installEventFilter(self)

        self.display.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.display.customContextMenuRequested.connect(self._show_context_menu)
        self.input.submitted.connect(self.message_submitted)

    # ---- 置顶 ----

    @property
    def is_always_on_top(self) -> bool:
        return bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

    def set_always_on_top(self, enabled: bool) -> None:
        if enabled == self.is_always_on_top:
            return
        was_visible = self.isVisible()
        was_minimized = self.isMinimized()
        self.mark_programmatic_change()
        # 修改窗口标志会让 Qt 重新创建系统窗口并把它隐藏，需要重新显示
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            if was_minimized:
                self.showMinimized()
            else:
                self.show()
        self.always_on_top_changed.emit(enabled)

    # ---- 暂停指示 ----

    def set_paused_indicator(self, paused: bool) -> None:
        """在标题栏上标出暂停状态。"""
        self._paused = paused
        self.setWindowTitle(self._base_title + (PAUSED_SUFFIX if paused else ""))

    # ---- 右键菜单 ----

    def build_context_menu(self) -> QMenu:
        menu = QMenu(self)

        copy_action = QAction("复制", menu)
        copy_action.setEnabled(self.display.textCursor().hasSelection())
        copy_action.triggered.connect(self.display.copy)
        menu.addAction(copy_action)

        select_all_action = QAction("全选", menu)
        select_all_action.triggered.connect(self.display.selectAll)
        menu.addAction(select_all_action)

        menu.addSeparator()

        pin_action = QAction("窗口置顶", menu)
        pin_action.setCheckable(True)
        pin_action.setChecked(self.is_always_on_top)
        # 切换置顶会重建系统窗口，等菜单完全关闭后再执行
        pin_action.triggered.connect(
            lambda checked: QTimer.singleShot(0, lambda: self.set_always_on_top(checked))
        )
        menu.addAction(pin_action)

        pause_action = QAction("暂停", menu)
        pause_action.setCheckable(True)
        pause_action.setChecked(self._paused)
        pause_action.triggered.connect(self.pause_requested)
        menu.addAction(pause_action)

        return menu

    def _show_context_menu(self, position) -> None:
        menu = self.build_context_menu()
        menu.exec(self.display.viewport().mapToGlobal(position))
        menu.deleteLater()

    # ---- 用户对窗口的操作 ----

    def mark_programmatic_change(self) -> None:
        """程序或角色马上要改变窗口：接下来一小段时间里的变化不算用户的操作。"""
        self._programmatic_until = time.monotonic() + PROGRAMMATIC_GRACE_SECONDS

    def _programmatic(self) -> bool:
        return time.monotonic() < self._programmatic_until

    def report_reshown(self) -> None:
        """用户把关闭（隐藏）到托盘的窗口重新打开了。"""
        self.user_window_event.emit(WINDOW_RESTORED, ("用户之前关闭了窗口，刚刚把它重新打开了。",))

    def _sample(self) -> Sample:
        return Sample(time.monotonic(), self.x(), self.y(), self.width(), self.height())

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._geometry_changed()

    def moveEvent(self, event: QMoveEvent) -> None:  # noqa: N802
        super().moveEvent(event)
        self._geometry_changed()

    def _geometry_changed(self) -> None:
        """位置或大小变了。用户拖着的时候记下经过的每一处；程序或角色改的不算。"""
        if not self.isVisible() or self.isMinimized() or self._programmatic() or self._resting is None:
            self._resting = self._sample()
            self._gesture.clear()
            self._gesture_timer.stop()
            return
        if not self._gesture:
            resting = self._resting
            self._gesture.append(Sample(time.monotonic(), resting.x, resting.y, resting.width, resting.height))
        self._gesture.append(self._sample())
        self._gesture_timer.start()

    def _finish_gesture(self) -> None:
        samples, self._gesture = self._gesture, []
        self._resting = self._sample()
        if self.isMinimized() or not self.isVisible():
            return
        result = describe_gesture(samples, maximized=self.isMaximized())
        if result is not None:
            kind, detail = result
            self.user_window_event.emit(kind, (detail,))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick) and (
            event.button() == Qt.MouseButton.LeftButton
        ):
            if watched is self.display.viewport():
                # 点她给的选项是在回答她，不算「点窗口」
                if not self.display.is_choice_at(event.position().toPoint()):
                    self._count_click("文字区")
            elif watched is self.input.viewport():
                self._count_click("输入框")
        return super().eventFilter(watched, event)

    def _count_click(self, place: str) -> None:
        if not self._click_timer.isActive():
            self._clicks = 0
            self._clicks_started = time.monotonic()
            self._click_places = set()
        self._clicks += 1
        self._click_places.add(place)
        self._click_timer.start()

    def _finish_clicks(self) -> None:
        result = describe_clicks(self._clicks, time.monotonic() - self._clicks_started - CLICK_GAP_MS / 1000,
                                 self._click_places)
        self._clicks = 0
        self._click_places = set()
        if result is not None and self.isVisible():
            kind, detail = result
            self.user_window_event.emit(kind, (detail,))

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() != QEvent.Type.WindowStateChange or self._programmatic() or not self.isVisible():
            return
        old = event.oldState()
        was_minimized = bool(old & Qt.WindowState.WindowMinimized)
        if self.isMinimized() and not was_minimized:
            self._gesture_timer.stop()
            self._gesture.clear()
            self.user_window_event.emit(WINDOW_MINIMIZED, ())
        elif was_minimized and not self.isMinimized():
            self.user_window_event.emit(WINDOW_RESTORED, ("用户把窗口从最小化恢复了。",))

    # ---- 显示与关闭 ----

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt 命名
        if not event.spontaneous():
            # 程序调用的显示：随之而来的大小变化（例如高分屏缩放）不算用户的操作
            self.mark_programmatic_change()
        super().showEvent(event)
        # 每次显示都重新设置：切换置顶会重建系统窗口，之前的设置随之失效
        self.title_bar_styled = apply_title_bar_colors(
            int(self.winId()), self._appearance.title_bar_color, self._appearance.title_bar_text_color
        )
        self.input.setFocus()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.close_to_tray and not self._force_close:
            # 用户点了关闭按钮：只隐藏窗口，程序留在托盘。退出由托盘菜单负责。
            event.ignore()
            self.hidden_by_user = True
            self.hide()
            self.hidden_to_tray.emit()
            return
        event.accept()
        self.closed.emit()

    def force_close(self) -> None:
        """程序退出时调用：无论是否开启了隐藏到托盘，都真正关闭窗口。"""
        self._force_close = True
        self.close()
