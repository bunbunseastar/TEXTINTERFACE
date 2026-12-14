"""「设置」窗口里的「电脑」页（P17）：她能看的文件夹、每天的次数、打开网页前问不问、ffmpeg、闹钟清单和记录。

这是给用户用的工具，角色碰不到这里的任何东西。
- 设置保存在 <数据目录>/computer.json，config/app.toml 不会被改动；
- 每一样能不能用，在「能力」页逐项开放（L7「电脑」）。
"""
from __future__ import annotations

import datetime as dt
import logging
import sys
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ati.computer import media
from ati.computer.alarms import when_text
from ati.dev.text_viewer import open_viewer
from ati.llm.base import CancelToken
from ati.settings.manager import ComputerSection

log = logging.getLogger("ati.dev")

INTRO = (
    "她能不能用这些，由两处决定：permissions.toml 允许，并且在「能力」页开放（L7「电脑」，每一样可以单独开放）。"
    "她只能看下面这个文件夹里的东西；文件内容先由一次没有任何动作可用的模型调用摘录（文字）或描述（图片、视频），她只看到摘录或描述。"
    "图片和视频要在「模型配置」里给「看图」选一个能看图的模型。"
)
KIND_TEXT = {"list": "看文件夹", "read": "读文件", "lock": "锁屏", "alarm": "闹钟", "open_url": "打开网页", "ffmpeg": "下载 ffmpeg"}
STATUS_TEXT = {"ok": "成功", "blocked": "拦下了", "declined": "你没同意", "failed": "没成", "budget": "次数用完"}
ALARM_STATUS = {"pending": "等着响", "rang": "响过了", "missed": "错过了", "cancelled": "取消了"}
LOG_ROWS = 200


def format_entry(row: dict[str, Any]) -> str:
    at = dt.datetime.fromtimestamp(row["at"]).strftime("%Y-%m-%d %H:%M:%S")
    parts = [f"{at}  {KIND_TEXT.get(row['kind'], row['kind'])}  {STATUS_TEXT.get(row['status'], row['status'])}",
             f"  对象：{row['target']}"]
    if row.get("purpose"):
        parts.append(f"  为了：{row['purpose']}")
    if row.get("detail"):
        parts.append(f"  说明：{row['detail']}")
    return "\n".join(parts)


def ring() -> None:
    """闹钟的声音：Windows 上放系统的提示音（连着三下），别的系统响一下。"""
    if sys.platform == "win32":
        try:
            import winsound

            for delay in (0, 900, 1800):
                QTimer.singleShot(delay, lambda: winsound.PlaySound(
                    "SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC))
            return
        except (ImportError, RuntimeError):
            pass
    QApplication.beep()


class _Downloader(QObject):
    progress = Signal(int, int)
    finished = Signal(bool, str)


def ask_and_download_ffmpeg(parent: QWidget | None, computer) -> None:
    """问用户要不要下载 ffmpeg；同意了就在后台下载，窗口里显示进度。"""
    if not media.can_download_ffmpeg():
        return
    box = QMessageBox(
        QMessageBox.Icon.Question, "她想看视频",
        "她想看工作区里的一段视频。看视频要用 ffmpeg（一个免费的开源程序，用来抽几帧画面），这台电脑上还没有。\n\n"
        f"要下载吗？从 gyan.dev 下载约 120 MB 的压缩包，核对校验码后只留下 ffmpeg.exe，放在数据文件夹的 "
        f"{media.FFMPEG_DIR.as_posix()} 里。\n\n不下载也可以：她这次就看不了视频；"
        "以后也可以在「设置」→「电脑」里下载，或者填一个已经装好的 ffmpeg.exe 的位置。",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent,
    )
    box.button(QMessageBox.StandardButton.Yes).setText("下载")
    box.button(QMessageBox.StandardButton.No).setText("先不下")
    box.setWindowModality(Qt.WindowModality.NonModal)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

    def answered(result: int) -> None:
        if result == QMessageBox.StandardButton.Yes:
            start_ffmpeg_download(computer, parent)
        else:
            computer.log("ffmpeg", "下载 ffmpeg", "declined", "用户先不下")

    box.finished.connect(answered)
    box.show()


def start_ffmpeg_download(computer, parent: QWidget | None, on_done: Callable[[bool, str], None] | None = None) -> None:
    import threading

    from PySide6.QtWidgets import QProgressDialog

    dialog = QProgressDialog("正在下载 ffmpeg……", "取消", 0, 100, parent)
    dialog.setWindowTitle("下载 ffmpeg")
    dialog.setWindowModality(Qt.WindowModality.NonModal)
    dialog.setMinimumDuration(0)
    cancel = CancelToken()
    dialog.canceled.connect(cancel.cancel)
    signals = _Downloader(dialog)

    def progress(done: int, total: int) -> None:
        if total:
            dialog.setValue(int(done * 100 / total))
        dialog.setLabelText(f"正在下载 ffmpeg……{done / 1024 / 1024:.0f} MB" + (f" / {total / 1024 / 1024:.0f} MB" if total else ""))

    def finished(ok: bool, text: str) -> None:
        dialog.reset()
        dialog.close()
        computer.log("ffmpeg", "下载 ffmpeg", "ok" if ok else "failed", text)
        QMessageBox.information(parent, "下载 ffmpeg", "下载好了，她现在能看视频了。" if ok else f"没有下载成功：{text}")
        if on_done is not None:
            on_done(ok, text)

    signals.progress.connect(progress)
    signals.finished.connect(finished)

    def run() -> None:
        try:
            path = media.download_ffmpeg(computer.data_root, cancel=cancel,
                                         progress=lambda d, t: signals.progress.emit(d, t))
        except Exception as exc:  # noqa: BLE001 - 结果一定要交回界面
            text = "取消了" if cancel.cancelled else str(exc)
            ok = False
        else:
            ok, text = True, str(path)
        try:
            signals.finished.emit(ok, text)
        except RuntimeError:
            pass

    dialog.show()
    threading.Thread(target=run, name="ati-ffmpeg-download", daemon=True).start()


class ComputerPage(QWidget):
    def __init__(
        self,
        computer,
        alarms,
        *,
        settings: Callable[[], ComputerSection],
        defaults: ComputerSection,
        save: Callable[[ComputerSection], str | None],
    ) -> None:
        super().__init__()
        self._computer = computer
        self._alarms = alarms
        self._settings = settings
        self._defaults = defaults
        self._save = save
        self._rows: list[dict[str, Any]] = []
        self._alarm_rows: list[dict[str, Any]] = []

        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # ---- 工作区 ----
        files_group = QGroupBox("她能看的文件夹（工作区）")
        files = QFormLayout(files_group)
        folder_row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText(f"空着：用默认的 {computer.default_workspace}")
        choose = QPushButton("选文件夹…")
        choose.clicked.connect(self.choose_folder)
        open_button = QPushButton("打开")
        open_button.clicked.connect(self.open_folder)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(choose)
        folder_row.addWidget(open_button)
        files.addRow("文件夹", folder_row)
        self.reads_box = QSpinBox()
        self.reads_box.setRange(0, 500)
        files.addRow("每天最多读几个文件", self.reads_box)
        self.part_box = QSpinBox()
        self.part_box.setRange(1000, 40000)
        self.part_box.setSingleStep(1000)
        files.addRow("长文件一段多少字", self.part_box)
        self.frames_box = QSpinBox()
        self.frames_box.setRange(1, 8)
        files.addRow("看视频时抽几帧", self.frames_box)
        ffmpeg_row = QHBoxLayout()
        self.ffmpeg_edit = QLineEdit()
        self.ffmpeg_edit.setPlaceholderText("空着：用程序下载的那份，没有就找系统里装的")
        pick = QPushButton("选 ffmpeg…")
        pick.clicked.connect(self.choose_ffmpeg)
        self.download_button = QPushButton("下载 ffmpeg")
        self.download_button.clicked.connect(self.download_ffmpeg)
        if not media.can_download_ffmpeg():  # 还没有父窗口时不能 setVisible(True)：Windows 会给它单独弹一个小窗口，闪一下（1.32.0）
            self.download_button.hide()
        ffmpeg_row.addWidget(self.ffmpeg_edit, 1)
        ffmpeg_row.addWidget(pick)
        ffmpeg_row.addWidget(self.download_button)
        files.addRow("ffmpeg（看视频用）", ffmpeg_row)
        self.ffmpeg_state = QLabel()
        files.addRow("", self.ffmpeg_state)
        layout.addWidget(files_group)

        # ---- 系统动作 ----
        system_group = QGroupBox("锁屏、闹钟、打开网页")
        system = QFormLayout(system_group)
        self.confirm_box = QCheckBox("她用浏览器打开网页之前先问我")
        system.addRow("", self.confirm_box)
        self.urls_box = QSpinBox()
        self.urls_box.setRange(0, 100)
        system.addRow("每天最多打开几个网页", self.urls_box)
        self.locks_box = QSpinBox()
        self.locks_box.setRange(0, 20)
        system.addRow("每天最多锁几次屏", self.locks_box)
        self.alarms_box = QSpinBox()
        self.alarms_box.setRange(0, 100)
        system.addRow("每天最多设几个闹钟", self.alarms_box)
        self.alarm_days_box = QSpinBox()
        self.alarm_days_box.setRange(1, 365)
        system.addRow("闹钟最远设到几天以后", self.alarm_days_box)
        self.sound_box = QCheckBox("闹钟响的时候放声音")
        system.addRow("", self.sound_box)
        layout.addWidget(system_group)

        buttons = QHBoxLayout()
        save_button = QPushButton("保存设置")
        save_button.clicked.connect(self.save_settings)
        reset_button = QPushButton("恢复默认")
        reset_button.clicked.connect(self.reset_to_defaults)
        self.save_state = QLabel()
        buttons.addWidget(save_button)
        buttons.addWidget(reset_button)
        buttons.addWidget(self.save_state, 1)
        layout.addLayout(buttons)

        # ---- 闹钟 ----
        alarm_group = QGroupBox("她设的闹钟")
        alarm_layout = QVBoxLayout(alarm_group)
        self.alarm_table = QTableWidget(0, 3)
        self.alarm_table.setHorizontalHeaderLabels(["什么时候", "为了什么", "现在"])
        self.alarm_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.alarm_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.alarm_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.alarm_table.setMinimumHeight(140)
        alarm_layout.addWidget(self.alarm_table)
        self.cancel_alarm_button = QPushButton("取消选中的闹钟")
        self.cancel_alarm_button.clicked.connect(self.cancel_selected_alarm)
        alarm_layout.addWidget(self.cancel_alarm_button)
        layout.addWidget(alarm_group)

        # ---- 记录 ----
        log_group = QGroupBox("记录（每一次都记，包括被拦下的）")
        log_layout = QVBoxLayout(log_group)
        self.usage_label = QLabel()
        log_layout.addWidget(self.usage_label)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["时间", "做什么", "对象", "为了", "结果"])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setMinimumHeight(180)
        self.table.cellDoubleClicked.connect(lambda row, _column: self.view_entry(row))
        log_layout.addWidget(self.table)
        view_all = QPushButton("放大看全部")
        view_all.clicked.connect(self.view_all)
        log_layout.addWidget(view_all)
        layout.addWidget(log_group)

        computer.logged.connect(self.refresh)
        alarms.changed.connect(self.refresh_alarms)
        self.load(settings())
        self.refresh()
        self.refresh_alarms()

    # ---- 设置 ----

    def load(self, section: ComputerSection) -> None:
        self.folder_edit.setText(section.workspace)
        self.reads_box.setValue(section.max_reads_per_day)
        self.part_box.setValue(section.part_chars)
        self.frames_box.setValue(section.video_frames)
        self.ffmpeg_edit.setText(section.ffmpeg_path)
        self.confirm_box.setChecked(section.confirm_open_url)
        self.urls_box.setValue(section.max_open_urls_per_day)
        self.locks_box.setValue(section.max_locks_per_day)
        self.alarms_box.setValue(section.max_alarms_per_day)
        self.alarm_days_box.setValue(section.max_alarm_days)
        self.sound_box.setChecked(section.alarm_sound)
        self._refresh_ffmpeg_state()

    def collect(self) -> ComputerSection:
        try:
            return ComputerSection.model_validate({
                **self._settings().model_dump(),
                "workspace": self.folder_edit.text().strip(),
                "max_reads_per_day": self.reads_box.value(),
                "part_chars": self.part_box.value(),
                "video_frames": self.frames_box.value(),
                "ffmpeg_path": self.ffmpeg_edit.text().strip(),
                "confirm_open_url": self.confirm_box.isChecked(),
                "max_open_urls_per_day": self.urls_box.value(),
                "max_locks_per_day": self.locks_box.value(),
                "max_alarms_per_day": self.alarms_box.value(),
                "max_alarm_days": self.alarm_days_box.value(),
                "alarm_sound": self.sound_box.isChecked(),
            })
        except ValidationError as exc:
            raise ValueError(exc.errors()[0]["msg"]) from exc

    @Slot()
    def save_settings(self) -> bool:
        try:
            section = self.collect()
        except ValueError as exc:
            self.save_state.setText(f"没有保存：{exc}")
            return False
        problem = self._save(section)
        if problem:
            self.save_state.setText(problem)
            return False
        self.load(section)
        self.save_state.setText("已保存，马上生效。")
        self.refresh()
        return True

    @Slot()
    def reset_to_defaults(self) -> None:
        self.load(self._defaults)
        self.save_state.setText("已经换成默认值，点「保存设置」才会生效。")

    @Slot()
    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选她能看的文件夹", self.folder_edit.text() or "")
        if folder:
            self.folder_edit.setText(folder)
            self.save_state.setText("点「保存设置」才会生效。")

    @Slot()
    def open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._computer.workspace())))

    @Slot()
    def choose_ffmpeg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选 ffmpeg", "", "ffmpeg (ffmpeg.exe ffmpeg);;所有文件 (*)")
        if path:
            self.ffmpeg_edit.setText(path)
            self.save_state.setText("点「保存设置」才会生效。")

    @Slot()
    def download_ffmpeg(self) -> None:
        self.download_button.setEnabled(False)
        start_ffmpeg_download(self._computer, self, lambda ok, text: (self.download_button.setEnabled(True),
                                                                       self._refresh_ffmpeg_state()))

    def _refresh_ffmpeg_state(self) -> None:
        found = self._computer.ffmpeg()
        self.ffmpeg_state.setText(f"现在用：{found}" if found else "还没有 ffmpeg：她看不了视频（第一次想看时会问你要不要下载）")

    # ---- 闹钟 ----

    @Slot()
    def refresh_alarms(self) -> None:
        try:
            self._alarm_rows = self._alarms.recent(50)
        except Exception:  # noqa: BLE001
            log.warning("读取闹钟失败", exc_info=True)
            self._alarm_rows = []
        self.alarm_table.setRowCount(len(self._alarm_rows))
        for index, alarm in enumerate(self._alarm_rows):
            state = ALARM_STATUS.get(alarm["status"], alarm["status"])
            if alarm["status"] == "cancelled" and alarm.get("by"):
                state += f"（{alarm['by']}）"
            for column, value in enumerate((when_text(alarm["ring_at"]), alarm["note"], state)):
                self.alarm_table.setItem(index, column, QTableWidgetItem(value))

    @Slot()
    def cancel_selected_alarm(self) -> bool:
        row = self.alarm_table.currentRow()
        if not 0 <= row < len(self._alarm_rows):
            return False
        alarm = self._alarm_rows[row]
        if alarm["status"] != "pending":
            self.save_state.setText("这个闹钟已经不在等着响了。")
            return False
        return self._alarms.cancel(alarm["id"], "你")

    # ---- 记录 ----

    @Slot()
    def refresh(self) -> None:
        self.usage_label.setText(self._computer.usage_text())
        try:
            self._rows = self._computer.log_entries(LOG_ROWS)
        except Exception:  # noqa: BLE001
            log.warning("读取操控电脑的记录失败", exc_info=True)
            self._rows = []
        self.table.setRowCount(len(self._rows))
        for index, row in enumerate(self._rows):
            at = dt.datetime.fromtimestamp(row["at"]).strftime("%m-%d %H:%M")
            values = [at, KIND_TEXT.get(row["kind"], row["kind"]), row["target"], row["purpose"],
                      STATUS_TEXT.get(row["status"], row["status"])]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(format_entry(row))
                self.table.setItem(index, column, item)

    def view_entry(self, row: int) -> None:
        if 0 <= row < len(self._rows):
            open_viewer(self, "操控电脑的记录", format_entry(self._rows[row]))

    def view_all(self) -> None:
        open_viewer(self, "操控电脑的记录", "\n\n".join(format_entry(r) for r in self._rows) or "（还没有记录）")
