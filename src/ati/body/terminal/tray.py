"""系统托盘：显示窗口、暂停、置顶、重启、退出。

托盘菜单属于用户，不属于角色。角色不能操作这里的任何东西。
"""
from __future__ import annotations

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ati.body.terminal.terminal_body import TerminalBody

_ICON_BACKGROUND = "#101411"
_ICON_FOREGROUND = "#b8e6bd"


def draw_icon_pixmap(size: int) -> QPixmap:
    """画一张 size×size 的程序图标：深色圆角方块里一个 ">_"。打包时的 .ico 也用它生成（tools/make_icon.py）。"""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(_ICON_BACKGROUND))
    radius = size * 0.18
    painter.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
    font = QFont()
    font.setFamilies(["Cascadia Mono", "Consolas"])
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setBold(True)
    font.setPixelSize(max(8, int(size * 0.52)))
    painter.setFont(font)
    painter.setPen(QColor(_ICON_FOREGROUND))
    painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, ">_")
    painter.end()
    return pixmap


def make_app_icon() -> QIcon:
    """程序图标。直接绘制，不依赖图片文件。"""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128):
        icon.addPixmap(draw_icon_pixmap(size))
    return icon


class TrayController(QObject):
    #: 用户在托盘菜单中选择了退出
    quit_requested = Signal()
    #: 用户在托盘菜单中选择了重启（1.12.2）
    restart_requested = Signal()

    def __init__(self, body: TerminalBody, app_name: str, icon: QIcon, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._body = body
        self._app_name = app_name
        self._hide_hint_shown = False

        self.menu = QMenu()
        self.show_action = self.menu.addAction("显示窗口")
        self.show_action.triggered.connect(self._show_window)

        self.pause_action = self.menu.addAction("暂停")
        self.pause_action.setCheckable(True)
        self.pause_action.setChecked(body.is_paused)
        self.pause_action.triggered.connect(body.set_paused)

        self.pin_action = self.menu.addAction("窗口置顶")
        self.pin_action.setCheckable(True)
        self.pin_action.setChecked(body.window.is_always_on_top)
        self.pin_action.triggered.connect(body.window.user_set_always_on_top)

        self._extra_separator = self.menu.addSeparator()
        #: 其他部分加入的菜单项放在这条分隔线上方
        self.extra_separator = self._extra_separator
        self.restart_action = self.menu.addAction("重启")
        self.restart_action.triggered.connect(self.restart_requested)
        self.quit_action = self.menu.addAction("退出")
        self.quit_action.triggered.connect(self.quit_requested)

        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)
        self._update_tooltip(body.is_paused)

        body.signals.paused_changed.connect(self._on_paused_changed)
        body.window.always_on_top_changed.connect(self.pin_action.setChecked)
        body.window.hidden_to_tray.connect(self._on_hidden_to_tray)

    @staticmethod
    def is_available() -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    def show(self) -> None:
        self.tray.show()

    def add_action(self, text: str, callback) -> QAction:
        """在「重启」「退出」上方（分隔线上面）增加一个菜单项，并返回它。"""
        action = QAction(text, self.menu)
        action.triggered.connect(lambda _checked=False: callback())
        self.menu.insertAction(self._extra_separator, action)
        return action

    def add_menu(self, title: str) -> QMenu:
        """在「重启」「退出」上方（分隔线上面）增加一个子菜单并返回它。"""
        submenu = QMenu(title, self.menu)
        self.menu.insertMenu(self._extra_separator, submenu)
        return submenu

    def hide(self) -> None:
        self.tray.hide()

    # ---- 内部 ----

    def _show_window(self) -> None:
        self._body.window_controller.show()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_window()

    def _on_paused_changed(self, paused: bool) -> None:
        self.pause_action.setChecked(paused)
        self._update_tooltip(paused)

    def _update_tooltip(self, paused: bool) -> None:
        self.tray.setToolTip(self._app_name + ("（已暂停）" if paused else ""))

    def _on_hidden_to_tray(self) -> None:
        if self._hide_hint_shown:
            return
        self._hide_hint_shown = True
        self.tray.showMessage(
            self._app_name,
            "窗口已隐藏，程序仍在运行。点击托盘图标重新显示，右键可以退出。",
            QSystemTrayIcon.MessageIcon.Information,
            5000,
        )
