"""「设置」窗口的「启动与退出」页：开机自动启动、数据放在哪里、安全退出。"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from ati.system.autostart import Autostart, AutostartError

EXIT_TEXT = (
    "关闭角色窗口只是把它藏到托盘（屏幕右下角的图标），程序还在运行。"
    "要真正退出，用托盘菜单里的「退出」，或者下面这个按钮。\n"
    "退出时会先停下正在做的动作、丢弃还没返回的模型请求、保存记忆，然后再关闭。"
)
SINGLE_TEXT = "同一时间只运行一个：再双击启动一次，会把已经在运行的窗口叫出来，不会开第二个。"


def _confirm(parent: QWidget, title: str, text: str) -> bool:
    answer = QMessageBox.question(parent, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    return answer == QMessageBox.StandardButton.Yes


def _open_folder(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class StartupPage(QWidget):
    def __init__(
        self,
        autostart: Autostart,
        *,
        program_dir: Path,
        data_dir: Path,
        quit_app: Callable[[], None],
        confirm: Callable[[QWidget, str, str], bool] = _confirm,
        open_folder: Callable[[Path], None] = _open_folder,
    ) -> None:
        super().__init__()
        self._autostart = autostart
        self._data_dir = Path(data_dir)
        self._quit_app = quit_app
        self._confirm = confirm
        self._open_folder = open_folder

        layout = QVBoxLayout(self)

        # ---- 开机启动 ----
        group = QGroupBox("开机启动")
        box = QVBoxLayout(group)
        self.autostart_box = QCheckBox("登录 Windows 后自动启动")
        self.autostart_box.setEnabled(autostart.is_supported())
        self.autostart_box.toggled.connect(self._on_toggled)
        box.addWidget(self.autostart_box)
        self.autostart_status = QLabel()
        self.autostart_status.setWordWrap(True)
        self.autostart_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.autostart_status)
        row = QHBoxLayout()
        self.update_button = QPushButton("改成现在的位置")
        self.update_button.setToolTip("程序挪过位置以后，开机启动的命令要更新一次。")
        self.update_button.clicked.connect(self._update_command)
        row.addWidget(self.update_button)
        row.addStretch(1)
        box.addLayout(row)
        layout.addWidget(group)

        # ---- 位置 ----
        group = QGroupBox("位置")
        box = QVBoxLayout(group)
        self.location_label = QLabel(f"程序：{program_dir}\n数据（设置、角色资料、提示词、记忆、日志）：{self._data_dir}")
        self.location_label.setWordWrap(True)
        self.location_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.location_label)
        row = QHBoxLayout()
        self.folder_button = QPushButton("打开数据文件夹")
        self.folder_button.clicked.connect(lambda: self._open_folder(self._data_dir))
        row.addWidget(self.folder_button)
        row.addStretch(1)
        box.addLayout(row)
        layout.addWidget(group)

        # ---- 退出 ----
        group = QGroupBox("退出")
        box = QVBoxLayout(group)
        text = QLabel(EXIT_TEXT + "\n" + SINGLE_TEXT)
        text.setWordWrap(True)
        box.addWidget(text)
        row = QHBoxLayout()
        self.quit_button = QPushButton("安全退出")
        self.quit_button.clicked.connect(self._quit)
        row.addWidget(self.quit_button)
        row.addStretch(1)
        box.addLayout(row)
        layout.addWidget(group)

        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        layout.addStretch(1)
        self.refresh()

    def refresh(self) -> None:
        autostart = self._autostart
        if not autostart.is_supported():
            self.autostart_status.setText("只有 Windows 上可以设置开机启动。")
            self.update_button.setVisible(False)
            return
        current = autostart.current()
        self.autostart_box.blockSignals(True)
        self.autostart_box.setChecked(current is not None)
        self.autostart_box.blockSignals(False)
        stale = current is not None and current != autostart.command
        self.update_button.setVisible(stale)
        if current is None:
            self.autostart_status.setText("现在没有开启。")
        elif stale:
            self.autostart_status.setText(
                f"已开启，但启动命令指向别的位置（程序可能挪过地方）：\n{current}\n点「改成现在的位置」更新。"
            )
        else:
            self.autostart_status.setText(f"已开启。登录时执行：\n{current}")

    def _on_toggled(self, checked: bool) -> None:
        try:
            if checked:
                self._autostart.enable()
                self.message.setText("已开启开机启动。")
            else:
                self._autostart.disable()
                self.message.setText("已关闭开机启动。")
        except AutostartError as exc:
            self.message.setText(str(exc))
        self.refresh()

    def _update_command(self) -> None:
        try:
            self._autostart.enable()
            self.message.setText("开机启动已改成现在的位置。")
        except AutostartError as exc:
            self.message.setText(str(exc))
        self.refresh()

    def _quit(self) -> None:
        if self._confirm(self, "安全退出", "现在退出程序？她这次运行就到这里，记忆会保存好。"):
            self._quit_app()
