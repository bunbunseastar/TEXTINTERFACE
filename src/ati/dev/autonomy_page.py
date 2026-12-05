"""「设置」窗口里的「自主活动」页：看调度器现在的状态、改设置、手动唤醒一次、查看最近的活动记录。

这是给用户用的工具，角色碰不到这里的任何东西。
设置保存在 <数据目录>/autonomy.json，config/app.toml 不会被改动。
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ati.core.activity_log import ActivityLog
from ati.dev.text_viewer import view_button
from ati.core.scheduler import Scheduler, format_clock, format_duration
from ati.settings.manager import (
    DAILY_BUDGET_CEILING,
    MAX_WAKE_SECONDS_CEILING,
    MIN_WAKE_SECONDS_FLOOR,
    AutonomySection,
)

log = logging.getLogger("ati.dev")

REFRESH_MS = 1000
RECENT_RECORDS = 30
WAKE_NOTE = "用户在「设置」窗口里点了「立即唤醒」。"

_STATUS_TEXT = {"ok": "成功", "invalid": "无效", "denied": "被拒绝", "cancelled": "已取消", "error": "出错"}


def format_record(record: dict[str, Any]) -> str:
    """把一条活动记录写成一行给人看的文字。"""
    time_text = str(record.get("time", "")).replace("T", " ")
    parts = [f"{time_text}  #{record.get('turn', '?')}  {record.get('trigger', '?')}"]
    actions = record.get("actions") or []
    if record.get("failure"):
        parts.append(f"没有回应：{record['failure']}")
    elif not actions:
        parts.append("保持沉默")
    else:
        parts.append(
            "、".join(f"{a.get('action', '?')}（{_STATUS_TEXT.get(a.get('status'), a.get('status', '?'))}）" for a in actions)
        )
    if record.get("next_wake_seconds") is not None:
        parts.append(f"建议 {format_duration(float(record['next_wake_seconds']))} 后醒来")
    parts.append(f"调用 {record.get('attempts', 0)} 次")
    return "  |  ".join(parts)


class AutonomyPage(QWidget):
    def __init__(
        self,
        scheduler: Scheduler,
        base_settings: AutonomySection,
        *,
        activity: ActivityLog | None = None,
        stop_current: Callable[[], None] | None = None,
        store_path: str = "",
    ) -> None:
        super().__init__()
        self._scheduler = scheduler
        self._base = base_settings
        self._activity = activity
        self._stop_current = stop_current

        layout = QVBoxLayout(self)

        intro = QLabel(
            "没有你的消息时，程序会按这里的设置定时叫醒角色；醒来之后做什么（包括什么都不做）由模型决定。"
            "每次醒来都会调用一次模型，会产生费用。"
            + (f"\n设置保存在 {store_path}，config/app.toml 不会被改动。" if store_path else "")
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # ---- 现状 ----
        status_box = QGroupBox("现在")
        status_layout = QVBoxLayout(status_box)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_layout.addWidget(self.status_label)
        row = QHBoxLayout()
        self.wake_button = QPushButton("立即唤醒一次")
        self.wake_button.clicked.connect(self.wake_now)
        row.addWidget(self.wake_button)
        self.stop_button = QPushButton("停止当前活动")
        self.stop_button.setEnabled(stop_current is not None)
        self.stop_button.clicked.connect(lambda: self._stop_current() if self._stop_current else None)
        row.addWidget(self.stop_button)
        self.dnd_button = QPushButton("免打扰 1 小时")
        self.dnd_button.clicked.connect(lambda: scheduler.set_do_not_disturb(60))
        row.addWidget(self.dnd_button)
        self.dnd_off_button = QPushButton("结束免打扰")
        self.dnd_off_button.clicked.connect(scheduler.clear_do_not_disturb)
        row.addWidget(self.dnd_off_button)
        row.addStretch(1)
        status_layout.addLayout(row)
        layout.addWidget(status_box)

        # ---- 设置 ----
        settings_box = QGroupBox("设置")
        form = QFormLayout(settings_box)
        self.enabled_box = QCheckBox("开启自主活动")
        form.addRow(self.enabled_box)
        self.wake_on_start_box = QCheckBox("程序启动时让角色醒来一次")
        form.addRow(self.wake_on_start_box)
        self.expression_box = QCheckBox("自己醒来时，多用字号、字色和窗口大小表达")
        form.addRow(self.expression_box)
        self.min_spin = self._seconds_spin(MIN_WAKE_SECONDS_FLOOR, MAX_WAKE_SECONDS_CEILING)
        form.addRow("最短间隔（秒）", self.min_spin)
        self.default_spin = self._seconds_spin(MIN_WAKE_SECONDS_FLOOR, MAX_WAKE_SECONDS_CEILING)
        form.addRow("默认间隔（秒，角色没有建议时）", self.default_spin)
        self.max_spin = self._seconds_spin(MIN_WAKE_SECONDS_FLOOR, MAX_WAKE_SECONDS_CEILING)
        form.addRow("最长间隔（秒）", self.max_spin)
        self.budget_spin = QSpinBox()
        self.budget_spin.setRange(0, DAILY_BUDGET_CEILING)
        self.budget_spin.setSpecialValueText("不限")
        form.addRow("每天最多自主调用（次，0 = 不限）", self.budget_spin)
        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setRange(0.0, 60.0)
        self.delay_spin.setDecimals(1)
        form.addRow("用户操作窗口后稍等（秒）", self.delay_spin)
        buttons = QHBoxLayout()
        self.save_button = QPushButton("保存设置")
        self.save_button.clicked.connect(self.save)
        buttons.addWidget(self.save_button)
        self.reset_button = QPushButton("恢复为 app.toml 的设置")
        self.reset_button.clicked.connect(self.reset)
        buttons.addWidget(self.reset_button)
        buttons.addStretch(1)
        form.addRow(buttons)
        self.message_label = QLabel()
        self.message_label.setWordWrap(True)
        form.addRow(self.message_label)
        layout.addWidget(settings_box)

        # ---- 最近的活动 ----
        recent_box = QGroupBox("最近的活动（来自活动记录）")
        recent_layout = QVBoxLayout(recent_box)
        self.recent_view = QPlainTextEdit()
        self.recent_view.setReadOnly(True)
        self.recent_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        recent_layout.addWidget(self.recent_view)
        recent_row = QHBoxLayout()
        recent_row.addStretch(1)
        self.recent_view_button = view_button(self, self.recent_view, "最近的活动")
        recent_row.addWidget(self.recent_view_button)
        recent_layout.addLayout(recent_row)
        layout.addWidget(recent_box, 1)

        self.load_settings(scheduler.settings)
        scheduler.status_changed.connect(self.refresh)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self.refresh()

    @staticmethod
    def _seconds_spin(low: int, high: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setSingleStep(30)
        return spin

    # ---- 设置 ----

    def load_settings(self, settings: AutonomySection) -> None:
        self.enabled_box.setChecked(settings.enabled)
        self.wake_on_start_box.setChecked(settings.wake_on_start)
        self.expression_box.setChecked(settings.prefer_window_expression)
        self.min_spin.setValue(settings.min_wake_seconds)
        self.default_spin.setValue(settings.default_wake_seconds)
        self.max_spin.setValue(settings.max_wake_seconds)
        self.budget_spin.setValue(settings.daily_call_budget)
        self.delay_spin.setValue(settings.window_event_delay_seconds)

    def form_settings(self) -> AutonomySection:
        return AutonomySection(
            enabled=self.enabled_box.isChecked(),
            wake_on_start=self.wake_on_start_box.isChecked(),
            prefer_window_expression=self.expression_box.isChecked(),
            min_wake_seconds=self.min_spin.value(),
            default_wake_seconds=self.default_spin.value(),
            max_wake_seconds=self.max_spin.value(),
            daily_call_budget=self.budget_spin.value(),
            window_event_delay_seconds=self.delay_spin.value(),
        )

    @Slot()
    def save(self) -> bool:
        try:
            settings = self.form_settings()
        except ValidationError as exc:
            problems = "；".join(error["msg"] for error in exc.errors())
            self.message_label.setText(f"没有保存：{problems}")
            return False
        try:
            self._scheduler.apply_settings(settings)
        except OSError as exc:
            log.error("保存自主活动设置失败：%s", exc)
            self.message_label.setText(f"没有保存：写入文件失败（{exc}）")
            return False
        self.message_label.setText("已保存，立即生效。")
        return True

    @Slot()
    def reset(self) -> None:
        self.load_settings(self._base)
        self.save()

    # ---- 现状 ----

    @Slot()
    def wake_now(self) -> None:
        if self._scheduler.wake_now(WAKE_NOTE):
            self.message_label.setText("已唤醒。")
        else:
            self.message_label.setText(f"没有唤醒：{self._scheduler.blocked_reason()}")
        self.refresh()

    @Slot()
    def refresh(self) -> None:
        status = self._scheduler.status()
        lines = []
        if not status.enabled:
            lines.append("自主活动：关闭")
        elif status.paused:
            lines.append("自主活动：开启（已暂停，暂停期间不会醒来）")
        else:
            lines.append("自主活动：开启")
        if status.dnd_until is not None:
            until = "你手动结束为止" if status.dnd_until == math.inf else format_clock(status.dnd_until)
            lines.append(f"免打扰：到 {until}")
        if status.next_wake_at is not None:
            lines.append(f"下一次唤醒：{format_clock(status.next_wake_at)}（{status.next_wake_reason}）")
        elif status.enabled:
            lines.append("下一次唤醒：目前没有安排")
        budget = "不限" if status.daily_budget <= 0 else f"{status.daily_budget} 次"
        lines.append(f"今天的自主调用：{status.calls_today} 次（上限 {budget}）")
        if status.blocked is not None:
            lines.append(f"现在不会自主唤醒：{status.blocked}")
        self.status_label.setText("\n".join(lines))
        self.wake_button.setEnabled(status.blocked is None)
        self.dnd_off_button.setEnabled(status.dnd_until is not None)
        if self._activity is not None:
            records = self._activity.read_recent(RECENT_RECORDS)
            text = "\n".join(format_record(record) for record in reversed(records)) or "（还没有记录）"
            if text != self.recent_view.toPlainText():
                self.recent_view.setPlainText(text)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self.load_settings(self._scheduler.settings)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)
