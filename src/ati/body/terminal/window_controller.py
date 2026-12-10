"""文字窗口的控制器：上层通过它控制窗口，而不直接接触窗口对象。

这里只负责照做。数值范围、屏幕边界和权限由动作系统在调用之前处理。
"""
from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QEasingCurve, QPoint, Qt, QVariantAnimation
from PySide6.QtGui import QGuiApplication

from ati.body.base import ScreenArea, WindowController, WindowState
from ati.body.terminal.native_frame import bring_to_front_without_activating, restore_without_activating
from ati.body.terminal.window import TerminalWindow

#: Qt 的 Windows 平台插件在显示窗口时读取这个属性，决定是否激活窗口
_SHOW_WITHOUT_ACTIVATING = "_q_showWithoutActivating"


class TerminalWindowController(WindowController):
    def __init__(self, window: TerminalWindow, animation_ms: int = 0) -> None:
        self._window = window
        #: 移动、缩放动画的时长（毫秒）；0 表示直接到位
        self.animation_ms = animation_ms
        self._animation: QVariantAnimation | None = None
        self._animation_done: Callable[[], None] | None = None
        self._animation_target: tuple[int, int, int, int] = (0, 0, 0, 0)

    def show(self) -> None:
        window = self._window
        reshown = window.hidden_by_user and not window.isVisible()
        reopened = window.hidden_by_her and not window.isVisible()
        window.hidden_by_user = False
        window.hidden_by_her = False
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()
        if reshown:
            window.report_reshown()
        elif reopened:
            window.report_reopened_after_her_hide()

    def show_passive(self) -> None:
        window = self._window
        window.hidden_by_user = False
        window.hidden_by_her = False
        if window.isVisible():
            return
        window.mark_programmatic_change()
        # 不抢走用户正在使用的窗口的键盘焦点。
        # 系统窗口已经创建之后，WA_ShowWithoutActivating 不再起作用，需要直接设置窗口属性。
        window.winId()  # 确保系统窗口已经创建
        handle = window.windowHandle()
        if handle is not None:
            handle.setProperty(_SHOW_WITHOUT_ACTIVATING, True)
        try:
            window.setVisible(True)
        finally:
            if handle is not None:
                handle.setProperty(_SHOW_WITHOUT_ACTIVATING, False)

    def hide(self) -> None:
        self._window.hidden_by_her = self._window.isVisible() or self._window.hidden_by_her
        self._window.hide()

    def hide_reversals(self) -> list[float]:
        return list(self._window.hide_reversals)

    def minimize(self) -> None:
        self._window.mark_programmatic_change()
        self._window.showMinimized()

    def restore(self) -> None:
        window = self._window
        if window.isMinimized():
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
        if window.isVisible():
            window.raise_()
            window.activateWindow()

    def restore_passive(self) -> None:
        window = self._window
        if not window.isMinimized():
            return
        window.mark_programmatic_change()
        # Qt 自己的恢复会顺带激活窗口，所以在真实的 Windows 桌面上交给系统处理。
        # 这时 Qt 要到下一轮事件处理才知道窗口已经恢复。
        if window.isVisible() and QGuiApplication.platformName() == "windows":
            if restore_without_activating(int(window.winId())):
                return
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)

    def set_always_on_top(self, enabled: bool) -> None:
        self._window.set_always_on_top(enabled)

    def last_user_pin(self) -> tuple[bool, float] | None:
        return self._window.user_pin_choice

    def pin_reversals(self) -> list[float]:
        return list(self._window.pin_reversals)

    def set_always_on_top_by_her(self, enabled: bool) -> None:
        self._window.set_always_on_top(enabled)
        self._window.her_pin = bool(enabled)

    def bring_to_front(self) -> None:
        window = self._window
        if not window.isVisible() or window.isMinimized():
            return
        # 真实的 Windows 桌面上交给系统（不激活窗口）；别的平台用 Qt 的 raise_()，也不激活
        if QGuiApplication.platformName() == "windows" and bring_to_front_without_activating(
            int(window.winId()), keep_on_top=window.is_always_on_top
        ):
            return
        window.raise_()

    def resize(self, width: int, height: int) -> None:
        self._window.mark_programmatic_change()
        self._leave_maximized()
        self._window.resize(int(width), int(height))

    def move(self, x: int, y: int) -> None:
        self._window.mark_programmatic_change()
        self._leave_maximized()
        self._window.move(int(x), int(y))

    def clear_programmatic_grace(self) -> None:
        """之后的窗口变化又算用户的了（见 TerminalWindow.clear_programmatic_grace）。"""
        self._window.clear_programmatic_grace()

    def animate_geometry(
        self, x: int, y: int, width: int, height: int, on_finished: Callable[[], None]
    ) -> Callable[[], None]:
        # 前一个动画还没结束（例如「动作测试」页连续操作）：让它直接到位，再开始新的
        self._finish_animation(jump=True)
        window = self._window
        self._leave_maximized()
        start = self.state()
        target = (int(x), int(y), int(width), int(height))
        origin = (start.x, start.y, start.width, start.height)
        if self.animation_ms <= 0 or origin == target or not window.isVisible() or window.isMinimized():
            # 看不见的窗口没有必要做动画
            super().animate_geometry(*target, on_finished)
            return lambda: None

        animation = QVariantAnimation(window)
        animation.setDuration(self.animation_ms)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        def step(progress: float) -> None:
            values = [round(a + (b - a) * float(progress)) for a, b in zip(origin, target)]
            window.mark_programmatic_change()
            if (values[2], values[3]) != (window.width(), window.height()):
                window.resize(values[2], values[3])
            window.move(values[0], values[1])

        animation.valueChanged.connect(step)
        animation.finished.connect(lambda: self._finish_animation(jump=True))
        self._animation = animation
        self._animation_done = on_finished
        self._animation_target = target
        animation.start()

        def cancel() -> None:
            if self._animation is animation:
                self._finish_animation(jump=False)

        return cancel

    def _finish_animation(self, *, jump: bool) -> None:
        """结束正在进行的动画。jump=True 时窗口到达目标并通知完成；否则停在原地。"""
        animation, done = self._animation, self._animation_done
        if animation is None:
            return
        self._animation = None
        self._animation_done = None
        animation.stop()
        animation.deleteLater()
        if jump:
            x, y, width, height = self._animation_target
            self.resize(width, height)
            self.move(x, y)
            if done is not None:
                done()

    def set_opacity(self, opacity: float) -> None:
        # 系统用 0–255 表示不透明度。向上取整，保证实际值不会略低于要求的值。
        level = math.ceil(max(0.0, min(float(opacity), 1.0)) * 255 - 1e-9)
        self._window.setWindowOpacity(level / 255)

    def minimum_size(self) -> tuple[int, int]:
        return self._window.minimumWidth(), self._window.minimumHeight()

    def work_area(self, x: int | None = None, y: int | None = None) -> ScreenArea:
        screen = None
        if x is not None and y is not None:
            screen = QGuiApplication.screenAt(QPoint(int(x), int(y)))
        if screen is None:
            screen = self._window.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        return ScreenArea(x=area.x(), y=area.y(), width=area.width(), height=area.height())

    def state(self) -> WindowState:
        window = self._window
        geometry = window.geometry()
        frame = window.frameGeometry()
        return WindowState(
            x=frame.x(),
            y=frame.y(),
            width=geometry.width(),
            height=geometry.height(),
            frame_width=frame.width(),
            frame_height=frame.height(),
            visible=window.isVisible(),
            minimized=window.isMinimized(),
            maximized=window.isMaximized() or window.isFullScreen(),
            always_on_top=window.is_always_on_top,
            opacity=round(float(window.windowOpacity()), 2),
            hidden_by_user=window.hidden_by_user,
        )

    def user_is_moving(self) -> bool:
        return self._window.user_is_moving()

    def _leave_maximized(self) -> None:
        """最大化或全屏时先回到普通状态，否则无法调整大小和位置。"""
        window = self._window
        special = Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen
        if window.windowState() & special:
            window.setWindowState(window.windowState() & ~special)
