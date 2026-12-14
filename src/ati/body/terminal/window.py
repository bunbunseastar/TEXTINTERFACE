"""文字窗口：一个独立的桌面窗口，上面是文字显示区，下面是输入框。

使用系统原生的标题栏和边框，因此拖动、缩放、最小化、恢复由系统提供。
窗口里不放任何管理功能；置顶和暂停放在右键菜单和托盘菜单中。
"""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QCursor, QIcon, QMoveEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMenu, QToolButton, QVBoxLayout, QWidget

from ati.body.terminal.display import TerminalDisplay
from ati.body.terminal.gestures import (
    CLICK_GAP_MS,
    GESTURE_SETTLE_MS,
    WINDOW_SHAKEN,
    Sample,
    count_reversals,
    describe_clicks,
    describe_gesture,
)
from ati.body.terminal.input_widget import InputWidget
from ati.body.terminal.native_frame import apply_title_bar_colors
from ati.body.terminal.glow import GlowLayer
from ati.body.terminal.inertia import Glide, HeavyDrag, glide_target, release_velocity
from ati.body.terminal.touch import TouchSense, place_in, read_ncl_button_down, region_of_hit
from ati.core.events import WINDOW_DRAGGING
from ati.settings.manager import AppearanceSection, MotionSection, WindowSection

PAUSED_SUFFIX = " · 已暂停"
#: 她藏起来、用户又打开：相邻两次不超过这么久算「连着」（只影响告诉她的那句话；能不能再藏看 permissions.toml）
HIDE_STREAK_SECONDS = 30 * 60.0
ASLEEP_SUFFIX = " · 睡着了"

#: 程序或角色改变窗口之后，这么长时间内的变化不算用户的操作
PROGRAMMATIC_GRACE_SECONDS = 0.8

log = logging.getLogger("ati.body.window")

WINDOW_RESIZED = "window_resized"
WINDOW_MINIMIZED = "window_minimized"
WINDOW_RESTORED = "window_restored"
#: 用户亲手在右键菜单或托盘里改了窗口置顶
WINDOW_PINNED = "window_pinned"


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
        #whisper {{ background: {bg}; color: {appearance.notice_color}; border: none; padding: 0 8px; }}
        #whisper:checked {{ color: {appearance.user_text_color}; background: #233029; }}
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
    #: 用户亲手改了这个窗口的置顶（1.29.1：两个角色时另一个窗口跟着改）。跟着改的那个不发
    user_pinned = Signal(bool)
    #: 用户在标题栏、边框上按下了左键（Windows；要拖或者要改大小）。1.20.0：她跟着歌晃时一按就停
    frame_grabbed = Signal()

    def __init__(
        self,
        window: WindowSection,
        appearance: AppearanceSection,
        icon: QIcon | None = None,
        motion: MotionSection | None = None,
    ) -> None:
        super().__init__()
        #: 触觉和体感（P18）：按在哪里、按了多久，身上留下的感觉
        self.touch = TouchSense(motion, parent=self)
        self.touch.event.connect(self.user_window_event)
        #: 同住的另一个角色的名字（1.29.1：用户改置顶时两个窗口一起改，说给她听时用）；没有时是空的
        self.pin_partner = lambda: ""
        self.touch.frame_released.connect(self._on_frame_released)
        #: 甩出去会滑、拖着有分量（P18）
        self._glide = Glide(self._glide_move, time.monotonic, self)
        self._glide.finished.connect(self._glide_done)
        self._gliding = False
        self._heavy = HeavyDrag(lambda: int(self.winId()), self._drag_weight, self)
        #: 这一次拖动已经中途告诉过她了
        self._mid_drag_told = False
        self._base_title = window.title
        self._appearance = appearance
        #: 标题栏深色配色是否生效（取决于操作系统是否支持）
        self.title_bar_styled = False
        self._paused = False
        self._asleep = False
        self._force_close = False
        #: 关闭按钮是否改为隐藏到托盘。只有托盘图标真的可用时才由程序打开。
        self.close_to_tray = False
        #: 用户主动关闭（隐藏）了窗口
        self.hidden_by_user = False
        #: 用户最近一次亲手改置顶：(置顶没有, time.monotonic())；这次运行里没改过时为 None
        self.user_pin_choice: tuple[bool, float] | None = None
        #: 她最近一次自己改成了什么（用户之后又改过就是 None）
        self.her_pin: bool | None = None
        #: 用户连着把她改的置顶改回去的时间（time.monotonic()）。用户改了不是她改的那种，就清空（1.12.6）
        self.pin_reversals: list[float] = []
        #: 窗口是她自己藏起来的（hide_window）；用户把她藏起来的窗口重新打开的时间（time.time()），1.15.0
        self.hidden_by_her = False
        self.hide_reversals: list[float] = []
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
        # 两个角色时（P25）输入框旁边的「悄悄话」：开着时只有这个窗口的角色听到。只有一个角色时藏着
        self.whisper = QToolButton(self)
        self.whisper.setObjectName("whisper")
        self.whisper.setText("悄")
        self.whisper.setCheckable(True)
        self.whisper.setToolTip("悄悄话：开着时你说的话、她在这个窗口里说的话，只有你们两个知道，另一个听不到")
        self.whisper.setCursor(Qt.CursorShape.PointingHandCursor)
        self.whisper.hide()
        self.whisper.toggled.connect(self._on_whisper_toggled)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.display, 1)
        layout.addWidget(self.separator)
        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(0)
        input_row.addWidget(self.input, 1)
        input_row.addWidget(self.whisper)
        layout.addLayout(input_row)

        self.setStyleSheet(build_stylesheet(appearance))

        self.glow = GlowLayer(self, lambda: self.touch.feel, appearance.text_color,
                              lambda: self.input.geometry().top())
        self.glow.set_enabled(self.touch.settings.enabled and self.touch.settings.glow)
        self.touch.stirred.connect(self.glow.kick)

        # 只是看用户点了哪里，不拦下任何点击
        self.display.viewport().installEventFilter(self)
        self.input.viewport().installEventFilter(self)

        self.display.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.display.customContextMenuRequested.connect(self._show_context_menu)
        self.input.submitted.connect(self.message_submitted)

    # ---- 悄悄话（P25）----

    def set_whisper_available(self, available: bool) -> None:
        """有没有另一个角色在：没有时藏起「悄悄话」并关掉它。"""
        if not available:
            self.whisper.setChecked(False)
        self.whisper.setVisible(available)

    @property
    def whispering(self) -> bool:
        return not self.whisper.isHidden() and self.whisper.isChecked()

    def _on_whisper_toggled(self, on: bool) -> None:
        self.input.setPlaceholderText("悄悄话（只有她听得到）..." if on else "输入文字...")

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

    def user_set_always_on_top(self, enabled: bool, *, following: str = "") -> None:
        """用户亲手在右键菜单或托盘里改置顶：用户说了算，记下来（她要隔一会儿才能改回去），也告诉她。

        1.12.6：把她自己改的置顶改回去，算「被关了一次」；连着被关几次由动作那边决定她要等多久。
        1.29.1：两个角色时，用户在一个窗口里改，另一个窗口跟着改（`following` 是用户动的那个窗口里的角色的名字），
        跟着改的也算用户亲手改的。"""
        partner = following or self.pin_partner()
        now = time.monotonic()
        self.user_pin_choice = (bool(enabled), now)
        changed = enabled != self.is_always_on_top
        reversed_her = changed and self.her_pin is not None and self.her_pin != enabled
        if reversed_her:
            self.pin_reversals.append(now)
        elif changed:
            self.pin_reversals.clear()
        self.her_pin = None
        self.set_always_on_top(enabled)
        if changed:
            if reversed_her:
                did = "取消了你设的置顶" if not enabled else "把你取消的置顶又设上了"
                detail = f"用户{did}。"
                if len(self.pin_reversals) > 1:
                    detail += f"（这是连着第 {len(self.pin_reversals)} 次）"
            elif partner:
                detail = f"用户把你和{partner}的窗口都{'设成了置顶' if enabled else '取消了置顶'}。"
            else:
                detail = "用户把窗口设成了置顶。" if enabled else "用户取消了窗口置顶。"
            self.user_window_event.emit(WINDOW_PINNED, (detail,))
        if not following:
            self.user_pinned.emit(bool(enabled))

    # ---- 暂停指示 ----

    def set_paused_indicator(self, paused: bool) -> None:
        """在标题栏上标出暂停状态。"""
        self._paused = paused
        self._update_title()

    def set_asleep_indicator(self, asleep: bool) -> None:
        """在标题栏上标出她睡着了（1.15.0）：用户看得到为什么不回话。"""
        self._asleep = asleep
        self._update_title()

    def _update_title(self) -> None:
        self.setWindowTitle(
            self._base_title + (ASLEEP_SUFFIX if self._asleep else "") + (PAUSED_SUFFIX if self._paused else "")
        )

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
            lambda checked: QTimer.singleShot(0, lambda: self.user_set_always_on_top(checked))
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

    def user_is_moving(self) -> bool:
        """用户正拖着窗口（或者调大小），还没停下（P26）。程序和角色挪的不算。"""
        return bool(self._gesture) and not self._gliding

    def clear_programmatic_grace(self) -> None:
        """之后的变化又算用户的了（1.20.0：她跟着歌晃时每一帧都标成程序改的，用户一按住就要马上算用户的）。"""
        self._programmatic_until = 0.0

    def _programmatic(self) -> bool:
        return time.monotonic() < self._programmatic_until

    def report_reshown(self) -> None:
        """用户把关闭（隐藏）到托盘的窗口重新打开了。"""
        self.user_window_event.emit(WINDOW_RESTORED, ("用户之前关闭了窗口，刚刚把它重新打开了。",))

    def report_reopened_after_her_hide(self) -> None:
        """她自己把窗口藏起来了，用户把它重新打开了（1.15.0）。"""
        self.hide_reversals.append(time.time())
        del self.hide_reversals[:-20]
        detail = "你之前把窗口藏起来了，用户刚刚把它重新打开了。"
        # 连着几次：从这一次往前数，相邻两次不超过半小时
        streak, later = 0, self.hide_reversals[-1]
        for at in reversed(self.hide_reversals):
            if later - at > HIDE_STREAK_SECONDS:
                break
            streak, later = streak + 1, at
        if streak > 1:
            detail += f"（连着第 {streak} 次）"
        self.user_window_event.emit(WINDOW_RESTORED, (detail,))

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
        if self._gliding:
            return  # 甩出去在滑：是程序动的，也不打断这次拖动的记录
        if not self.isVisible() or self.isMinimized() or self._programmatic() or self._resting is None:
            self._resting = self._sample()
            self._gesture.clear()
            self._gesture_timer.stop()
            return
        if not self._gesture:
            resting = self._resting
            self._gesture.append(Sample(time.monotonic(), resting.x, resting.y, resting.width, resting.height))
        previous = self._gesture[-1]
        sample = self._sample()
        self._gesture.append(sample)
        self._gesture_timer.start()
        if self.touch.enabled:
            distance = abs(sample.x - previous.x) + abs(sample.y - previous.y)
            self.touch.window_moved(distance + abs(sample.width - previous.width) + abs(sample.height - previous.height))
            seconds = sample.t - previous.t
            if distance and seconds > 0:
                self.touch.feel.dragged(distance / seconds, seconds)
                self.glow.kick()
            self._maybe_tell_mid_drag()

    def _finish_gesture(self) -> None:
        samples, self._gesture = self._gesture, []
        self._mid_drag_told = False
        self._resting = self._sample()
        if self.isMinimized() or not self.isVisible():
            return
        result = describe_gesture(samples, maximized=self.isMaximized())
        if result is not None:
            kind, detail = result
            if kind == WINDOW_SHAKEN and self.touch.enabled:
                self.touch.feel.shaken(max(count_reversals([s.x for s in samples]), count_reversals([s.y for s in samples])))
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
                    self._touch_press("text", event)
            elif watched is self.input.viewport():
                self._count_click("输入框")
                self._touch_press("input", event)
        elif kind == QEvent.Type.MouseMove and event.buttons() & Qt.MouseButton.LeftButton:
            region = self._touch_region(watched)
            if region is not None:
                point = event.globalPosition().toPoint()
                self.touch.client_move(region, point.x(), point.y())
        elif kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            region = self._touch_region(watched)
            if region is not None:
                self.touch.client_release(region)
        return super().eventFilter(watched, event)

    def _touch_region(self, watched: QObject) -> str | None:
        if watched is self.display.viewport():
            return "text"
        if watched is self.input.viewport():
            return "input"
        return None

    def _touch_press(self, region: str, event) -> None:
        if event.type() != QEvent.Type.MouseButtonPress:
            return
        point = event.globalPosition().toPoint()
        local = self.mapFromGlobal(point)
        widget = self.display if region == "text" else self.input
        box = widget.geometry()
        fx = (local.x() - box.x()) / max(1, box.width())
        fy = (local.y() - box.y()) / max(1, box.height())
        place = place_in(fx, fy) if region == "text" else place_in(fx)
        self.touch.client_press(region, point.x(), point.y(), self._fraction(local), place)

    def _fraction(self, local) -> tuple[float, float]:
        """内容区里的一个点 → 比例（发光画在哪）。在内容区外面的（标题栏、边框）贴到最近的边上。"""
        return (min(1.0, max(0.0, local.x() / max(1, self.width()))),
                min(1.0, max(0.0, local.y() / max(1, self.height()))))

    def nativeEvent(self, event_type, message):  # noqa: N802 - Qt 命名
        """Windows：标题栏、边框上按下左键（Qt 收不到那里的鼠标），只是看；拖着有分量时改窗口的落点。"""
        if event_type == b"windows_generic_MSG":
            try:
                if read_ncl_button_down(message) is not None:
                    self.frame_grabbed.emit()
            except Exception:  # noqa: BLE001 - 读不了就当没按
                log.debug("读标题栏按下没成功", exc_info=True)
        if self.touch.enabled and event_type == b"windows_generic_MSG":
            try:
                if self._heavy.handle(message):
                    return True, 1
            except Exception:  # noqa: BLE001 - 出错就照系统的来
                log.debug("拖着有分量没生效", exc_info=True)
            try:
                pressed = read_ncl_button_down(message)
            except Exception:  # noqa: BLE001 - 读不了就当没按，不影响窗口
                pressed = None
            if pressed is not None:
                # 消息里的坐标是物理像素，窗口的位置是缩放后的：用 Qt 的鼠标位置（同一套单位）
                hit = pressed[0]
                cursor = QCursor.pos()
                frame = self.frameGeometry()
                region = region_of_hit(hit, cursor.x(), frame.x(), frame.width())
                if region is not None:
                    self._glide.stop()
                    self.touch.frame_press(region, self._fraction(self.mapFromGlobal(cursor)))
        return super().nativeEvent(event_type, message)

    # ---- 运动感知：设置、甩出去会滑、拖到一半 ----

    def set_motion(self, section: MotionSection) -> None:
        self.touch.set_settings(section)
        self.glow.set_enabled(section.enabled and section.glow)
        if not (section.enabled and section.heavy_drag):
            self._heavy.stop()

    def _drag_weight(self) -> float:
        settings = self.touch.settings
        return settings.drag_weight if settings.enabled and settings.heavy_drag else 0.0

    def _maybe_tell_mid_drag(self) -> None:
        settings = self.touch.settings
        if self._mid_drag_told or not (settings.enabled and settings.wake_mid_drag) or len(self._gesture) < 2:
            return
        moved = abs(self._gesture[-1].x - self._gesture[0].x) + abs(self._gesture[-1].y - self._gesture[0].y)
        sizes = {(s.width, s.height) for s in self._gesture}
        seconds = self._gesture[-1].t - self._gesture[0].t
        if len(sizes) == 1 and moved > 0 and seconds >= settings.mid_drag_seconds:
            self._mid_drag_told = True
            self.user_window_event.emit(
                WINDOW_DRAGGING, (f"用户拖着你的窗口走了 {seconds:.0f} 秒，还没松手。",)
            )

    def _on_frame_released(self, region: str) -> None:
        """标题栏上的手松开了：松手前拖得够快就顺着滑出去。"""
        settings = self.touch.settings
        if not (settings.enabled and settings.glide) or not region.startswith("title") or not self._gesture:
            return
        sizes = {(s.width, s.height) for s in self._gesture}
        if len(sizes) > 1:
            return  # 在缩放，不是在拖
        velocity = release_velocity(self._gesture, time.monotonic())
        screen = self.screen()
        bounds = screen.availableGeometry() if screen is not None else None
        frame = self.frameGeometry()
        start = frame.topLeft()
        end = glide_target(start, velocity, settings.glide_max_px, bounds, (frame.width(), frame.height()))
        if end is None:
            return
        self._heavy.stop()
        self._gliding = True
        distance = abs(end.x() - start.x()) + abs(end.y() - start.y())
        self.touch.feel.flung(min(1.0, distance / max(1, settings.glide_max_px)))
        self.glow.kick()
        self._glide.start(start, end)

    def _glide_move(self, point) -> None:
        # 不用 mark_programmatic_change：它会把之后 0.8 秒里的变化都当成程序的，紧接着再甩就记不到了。
        # 滑行中的变化由 _gliding 挡掉，这里只留很短的余量给这一帧自己的移动事件
        self._programmatic_until = max(self._programmatic_until, time.monotonic() + 0.03)
        self.move(point)

    def _glide_done(self) -> None:
        self._gliding = False
        self._resting = self._sample()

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
            self.hidden_by_her = False
            self.hide()
            self.hidden_to_tray.emit()
            return
        event.accept()
        self.closed.emit()

    def force_close(self) -> None:
        """程序退出时调用：无论是否开启了隐藏到托盘，都真正关闭窗口。"""
        self._force_close = True
        self.close()
