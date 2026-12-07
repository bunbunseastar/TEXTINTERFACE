"""「设置」窗口的「运行状态」页：模型调用量、错误记录、资源占用，以及程序日志。

只读：这一页不改变程序的任何行为。数字在这一页看得见的时候每 2 秒刷新一次；
要读文件的项目（今天的用量、文件大小）每 30 秒或点「刷新」时才重新读。
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from ati.core.runtime_stats import (
    DayCounts,
    RuntimeStats,
    count_today,
    format_bytes,
    format_uptime,
    path_size,
    read_resources,
)
from ati.dev.text_viewer import view_button

REFRESH_MS = 2000
SLOW_REFRESH_SECONDS = 30
LOG_TAIL_LINES = 300
LOG_TAIL_BYTES = 256 * 1024

VIEW_PROBLEMS = "警告和错误（本次运行）"
VIEW_LOG = f"程序日志（最近 {LOG_TAIL_LINES} 行）"


def cache_text(counts) -> str:
    """输入里有多少命中了缓存（服务商没有说时不写）。"""
    cached = int(getattr(counts, "cached_tokens", 0) or 0)
    if cached <= 0 or counts.prompt_tokens <= 0:
        return ""
    return f"（缓存命中 {cached:,}，{cached * 100 // counts.prompt_tokens}%）"


def read_log_tail(path: Path, lines: int = LOG_TAIL_LINES, max_bytes: int = LOG_TAIL_BYTES) -> str:
    """日志文件最后若干行。文件很大时只读结尾的一段。"""
    try:
        with Path(path).open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            data = handle.read()
    except OSError as exc:
        return f"（读不到日志文件 {path}：{exc}）"
    text = data.decode("utf-8", errors="replace").splitlines()
    if size > max_bytes and text:
        text = text[1:]  # 第一行可能只读到半行
    return "\n".join(text[-lines:]) or "（日志是空的）"


class StatusPage(QWidget):
    def __init__(
        self,
        stats: RuntimeStats,
        *,
        scheduler=None,
        activity_path: Path | None = None,
        log_path: Path | None = None,
        sizes: dict[str, Path] | None = None,
        describe_backend: Callable[[], str] | None = None,
        growth_usage: Callable[[], str] | None = None,
        web_usage: Callable[[], str] | None = None,
        learning_usage: Callable[[], str] | None = None,
        open_folder: Callable[[Path], None] | None = None,
    ) -> None:
        super().__init__()
        self._stats = stats
        self._scheduler = scheduler
        self._activity_path = activity_path
        self._log_path = log_path
        self._sizes = dict(sizes or {})
        self._describe_backend = describe_backend
        self._growth_usage = growth_usage
        self._web_usage = web_usage
        self._learning_usage = learning_usage
        self._open_folder = open_folder or (lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
        self._today = DayCounts()
        self._size_values: dict[str, int] = {}
        self._slow_at: float | None = None
        self._last_cpu: tuple[float, float] | None = None
        self._cpu_percent: float | None = None

        mono = QFont()
        mono.setFamilies(["Cascadia Mono", "Consolas", "Microsoft YaHei UI"])
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(10)

        layout = QVBoxLayout(self)
        self.summary_label = QLabel()
        self.summary_label.setFont(mono)
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.summary_label)

        row = QHBoxLayout()
        row.addWidget(QLabel("查看："))
        self.view_box = QComboBox()
        self.view_box.addItems([VIEW_PROBLEMS, VIEW_LOG])
        self.view_box.currentIndexChanged.connect(lambda _index: self.refresh_view())
        row.addWidget(self.view_box, 1)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(lambda: self.refresh(force=True))
        row.addWidget(self.refresh_button)
        self.folder_button = QPushButton("打开日志文件夹")
        self.folder_button.setEnabled(log_path is not None)
        self.folder_button.clicked.connect(self.open_log_folder)
        row.addWidget(self.folder_button)
        layout.addLayout(row)

        self.log_view = QPlainTextEdit()
        self.log_view.setFont(mono)
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.log_view, 1)
        self.log_view_button = view_button(self, self.log_view, "运行状态", mono=True)
        row.insertWidget(row.indexOf(self.refresh_button), self.log_view_button)

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self.refresh(force=True)

    # ---- 刷新 ----

    @Slot()
    def refresh(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or self._slow_at is None or now - self._slow_at >= SLOW_REFRESH_SECONDS:
            self._slow_at = now
            if self._activity_path is not None:
                self._today = count_today(self._activity_path)
            self._size_values = {name: path_size(path) for name, path in self._sizes.items()}
        self.summary_label.setText(self.summary_text())
        if force or self.view_box.currentText() == VIEW_PROBLEMS:
            self.refresh_view()

    def refresh_view(self) -> None:
        if self.view_box.currentText() == VIEW_LOG:
            text = read_log_tail(self._log_path) if self._log_path is not None else "（没有日志文件）"
        else:
            text = "\n".join(self._stats.problems.recent) or "（这次运行还没有警告或错误）"
        if text != self.log_view.toPlainText():
            self.log_view.setPlainText(text)
            self.log_view.moveCursor(self.log_view.textCursor().MoveOperation.End)

    def summary_text(self) -> str:
        stats = self._stats
        counts = stats.counts
        resources = read_resources()
        now = time.monotonic()
        if self._last_cpu is not None and now > self._last_cpu[0]:
            used = resources.cpu_seconds - self._last_cpu[1]
            self._cpu_percent = max(0.0, used / (now - self._last_cpu[0]) / (os.cpu_count() or 1) * 100)
        self._last_cpu = (now, resources.cpu_seconds)

        started = time.strftime("%m-%d %H:%M", time.localtime(stats.started_at))
        lines = [f"已运行 {format_uptime(stats.uptime_seconds)}（{started} 启动）"]
        if self._describe_backend is not None:
            lines.append(f"对话模型：{self._describe_backend()}")
        lines.append(
            f"本次运行：{counts.turns} 轮，向模型发了 {counts.model_requests} 次请求"
            f"（没得到有效决定 {counts.failed_turns} 轮），token 输入 {counts.prompt_tokens:,}{cache_text(counts)} / 输出 {counts.completion_tokens:,}；"
            f"记忆整理 {counts.consolidations} 次"
        )
        today = self._today
        lines.append(
            f"今天合计：{today.turns} 轮，{today.model_requests} 次请求，"
            f"token 输入 {today.prompt_tokens:,}{cache_text(today)} / 输出 {today.completion_tokens:,}"
        )
        if self._scheduler is not None:
            status = self._scheduler.status()
            budget = f"上限 {status.daily_budget} 次" if status.daily_budget > 0 else "不限次数"
            lines.append(f"今天自主醒来调用：{status.calls_today} 次（{budget}）")
        if self._growth_usage is not None:
            lines.append(self._growth_usage())
        if self._web_usage is not None:
            lines.append("上网：" + self._web_usage())
        if self._learning_usage is not None:
            lines.append("学习：" + self._learning_usage())
        problems = stats.problems
        lines.append(f"本次运行的警告 {problems.warnings} 条，错误 {problems.errors} 条")
        cpu = f"{self._cpu_percent:.1f}%" if self._cpu_percent is not None else "…"
        resource_line = (
            f"内存 {format_bytes(resources.memory_bytes)}（最高 {format_bytes(resources.peak_memory_bytes)}，"
            f"私有 {format_bytes(resources.private_bytes)}），CPU {cpu}，线程 {resources.threads}"
        )
        if resources.handles is not None:
            resource_line += f"，句柄 {resources.handles}，GDI {resources.gdi_objects}，USER {resources.user_objects}"
        lines.append(resource_line)
        if self._size_values:
            lines.append("占用空间：" + "，".join(f"{name} {format_bytes(size)}" for name, size in self._size_values.items()))
        return "\n".join(lines)

    # ---- 操作 ----

    def open_log_folder(self) -> None:
        if self._log_path is not None:
            self._open_folder(self._log_path.parent)

    def stop(self) -> None:
        self._timer.stop()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._timer.start()
        self.refresh(force=True)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()
