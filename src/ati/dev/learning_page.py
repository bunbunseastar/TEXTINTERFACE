"""「设置」窗口里的「她在学什么」页（P13）：想了解的事、每一次学习的过程（搜了什么、读了哪些、记了什么笔记）、
花了多少次调用；可以暂停学习、改次数上限、替她加一件想了解的事、让她不学某件事、删掉某件事。

这是给用户用的工具，角色碰不到这里的任何东西。设置保存在 <数据目录>/learning.json，config/app.toml 不会被改动。
"""
from __future__ import annotations

import datetime as dt
import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ati.dev.table_fill import filling
from ati.learning.book import GOAL_ORIGINS, GOAL_STATUSES, SESSION_STATUSES, LearningBook
from ati.learning.worker import LearningWorker
from ati.memory.store import MemoryRejected
from ati.settings.manager import LearningSection

log = logging.getLogger("ati.dev")

INTRO = (
    "她能不能自己学，由三处决定：permissions.toml 允许 start_learning 等动作、「能力」页开放「学习」（L6，和上网是同一级）、「上网」页选好搜索服务、"
    "这里没有暂停。学不学、学什么由她自己决定；学一次大约用 4–8 次模型调用，搜索和读网页也算进「上网」的每天次数。"
    "学到的东西记进长期记忆，标明出处和「自己学来的」，可信度有上限；她的看法单独标为「自己的看法」。"
)
STEP_TEXT = {"plan": "想要搜什么", "search": "搜索", "pick": "挑网页", "read": "读网页", "note": "写笔记"}


def _time(timestamp: float | None) -> str:
    return dt.datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M") if timestamp else ""


def describe_step(step: dict[str, Any]) -> str:
    kind = step.get("step", "")
    name = STEP_TEXT.get(kind, kind)
    if kind == "plan":
        if step.get("queries"):
            return f"{name}：" + "、".join(f"「{q}」" for q in step["queries"])
        return f"{name}：不用搜（{step.get('skip') or '没有说明'}）"
    if kind == "search":
        if step.get("ok"):
            skipped = f"（其中 {step['skipped']} 条是 PDF、图片之类读不了的，没算进去）" if step.get("skipped") else ""
            return f"{name}「{step.get('query', '')}」：{step.get('results', 0)} 条结果{skipped}"
        return f"{name}「{step.get('query', '')}」：没成（{step.get('error', '')}）"
    if kind == "pick":
        picked = step.get("picked") or []
        return f"{name}：" + ("、".join(picked) if picked else "一个也没挑") + (f"（{step['reason']}）" if step.get("reason") else "")
    if kind == "read":
        if step.get("ok"):
            extra = "" if step.get("relevant", True) else "（和想了解的事无关）"
            warning = f"\n    网页里有要求读者做事的文字：{step['warning']}" if step.get("warning") else ""
            return f"{name}：{step.get('title') or step.get('url', '')} {step.get('url', '')}{extra}{warning}"
        return f"{name}：{step.get('url', '')} 没读成（{step.get('error', '')}）"
    if kind == "note":
        text = f"{name}：{step.get('notes', 0)} 条笔记" + ("，有看法" if step.get("opinion") else "")
        text += "，弄明白了" if step.get("answered") else "，还没完全弄明白"
        if step.get("follow_up"):
            text += f"，接着想了解：{step['follow_up']}"
        for problem in step.get("problems") or []:
            text += f"\n    没有采用：{problem}"
        return text
    return str(step)


class LearningPage(QWidget):
    def __init__(
        self,
        book: LearningBook,
        worker: LearningWorker,
        *,
        settings: Callable[[], LearningSection],
        defaults: LearningSection,
        save: Callable[[LearningSection], str | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.book = book
        self.worker = worker
        self._settings = settings
        self._defaults = defaults
        self._save = save

        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        status_row = QHBoxLayout()
        status_row.addWidget(self.status_label, 1)
        self.stop_button = QPushButton("停下正在学的")
        self.stop_button.clicked.connect(self.stop_current)
        status_row.addWidget(self.stop_button)
        layout.addLayout(status_row)

        # ---- 设置 ----
        box = QGroupBox("设置")
        form = QFormLayout(box)
        self.paused_box = QCheckBox("暂停学习（她不能开始新的学习；想了解的事照样可以记下）")
        form.addRow(self.paused_box)

        def spin(low: int, high: int) -> QSpinBox:
            widget = QSpinBox()
            widget.setRange(low, high)
            return widget

        self.sessions_box = spin(0, 100)
        self.calls_box = spin(4, 20)
        self.searches_box = spin(1, 5)
        self.reads_box = spin(1, 6)
        self.night_box = spin(0, 5)
        form.addRow("每天最多学几次", self.sessions_box)
        form.addRow("学一次最多调用几次模型", self.calls_box)
        form.addRow("学一次最多搜几次", self.searches_box)
        form.addRow("学一次最多读几个网页", self.reads_box)
        form.addRow("每晚写日记时最多想到几件想了解的事", self.night_box)
        buttons = QHBoxLayout()
        save_button = QPushButton("保存")
        save_button.clicked.connect(self.save_settings)
        reset_button = QPushButton("恢复默认")
        reset_button.clicked.connect(self.reset_settings)
        self.save_state = QLabel()
        buttons.addWidget(save_button)
        buttons.addWidget(reset_button)
        buttons.addWidget(self.save_state, 1)
        form.addRow(buttons)
        layout.addWidget(box)

        splitter = QSplitter(Qt.Orientation.Vertical)
        # ---- 想了解的事 ----
        goals_box = QGroupBox("想了解的事")
        goals_layout = QVBoxLayout(goals_box)
        self.goals_table = QTableWidget(0, 6)
        self.goals_table.setHorizontalHeaderLabels(["编号", "想了解什么", "为什么", "怎么来的", "状态", "学过"])
        self._table_style(self.goals_table, stretch=1)
        goals_layout.addWidget(self.goals_table)
        row = QHBoxLayout()
        self.goal_edit = QLineEdit()
        self.goal_edit.setPlaceholderText("替她加一件想了解的事（一句话的问题）")
        add_button = QPushButton("加上")
        add_button.clicked.connect(self.add_goal)
        drop_button = QPushButton("让她不学这件了")
        drop_button.clicked.connect(self.drop_selected)
        delete_button = QPushButton("删除")
        delete_button.clicked.connect(self.delete_selected)
        row.addWidget(self.goal_edit, 1)
        row.addWidget(add_button)
        row.addWidget(drop_button)
        row.addWidget(delete_button)
        goals_layout.addLayout(row)
        self.goal_state = QLabel()
        goals_layout.addWidget(self.goal_state)
        splitter.addWidget(goals_box)

        # ---- 每次学习 ----
        sessions_box = QGroupBox("每次学习（点一行看过程和笔记）")
        sessions_layout = QVBoxLayout(sessions_box)
        self.sessions_table = QTableWidget(0, 5)
        self.sessions_table.setHorizontalHeaderLabels(["开始", "想了解什么", "结果", "搜 / 读 / 调用", "小结"])
        self._table_style(self.sessions_table, stretch=4)
        self.sessions_table.itemSelectionChanged.connect(self._show_selected_session)
        sessions_layout.addWidget(self.sessions_table)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        sessions_layout.addWidget(self.detail)
        splitter.addWidget(sessions_box)
        layout.addWidget(splitter, 1)

        self.load_settings(settings())
        worker.changed.connect(self._refresh_if_shown)
        self.refresh()

    def _refresh_if_shown(self) -> None:
        """学习有了进展：这一页看得见才重填，藏着时等切过来再填。"""
        if self.isVisible():
            self.refresh()
        else:
            self._stale = True

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        super().showEvent(event)
        if self._stale:
            self.refresh()

    @staticmethod
    def _table_style(table: QTableWidget, *, stretch: int) -> None:
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.verticalHeader().setVisible(False)
        table.setStyleSheet("QTableWidget::item { padding: 0px 8px; }")
        table.setTextElideMode(Qt.TextElideMode.ElideNone)
        header = table.horizontalHeader()
        for column in range(table.columnCount()):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)

    # ---- 设置 ----

    def load_settings(self, section: LearningSection) -> None:
        self.paused_box.setChecked(section.paused)
        self.sessions_box.setValue(section.max_sessions_per_day)
        self.calls_box.setValue(section.max_calls_per_session)
        self.searches_box.setValue(section.max_searches_per_session)
        self.reads_box.setValue(section.max_reads_per_session)
        self.night_box.setValue(section.goals_per_night)

    def save_settings(self) -> bool:
        try:
            section = self._settings().model_copy(update={
                "paused": self.paused_box.isChecked(),
                "max_sessions_per_day": self.sessions_box.value(),
                "max_calls_per_session": self.calls_box.value(),
                "max_searches_per_session": self.searches_box.value(),
                "max_reads_per_session": self.reads_box.value(),
                "goals_per_night": self.night_box.value(),
            })
            section = LearningSection.model_validate(section.model_dump())
        except ValidationError as exc:
            self.save_state.setText(f"没有保存：{exc.errors()[0]['msg']}")
            return False
        problem = self._save(section)
        if problem:
            self.save_state.setText(problem)
            return False
        self.save_state.setText("已保存，马上生效")
        self.refresh()
        return True

    def reset_settings(self) -> None:
        self.load_settings(self._defaults)
        self.save_state.setText("已恢复成默认值，点「保存」才生效")

    # ---- 想了解的事 ----

    def _selected_goal(self) -> int | None:
        rows = self.goals_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.goals_table.item(rows[0].row(), 0)
        return int(item.text()) if item is not None else None

    def add_goal(self) -> bool:
        text = self.goal_edit.text().strip()
        try:
            goal_id, outcome = self.book.add_goal(
                text, "用户替她加的", origin="user", max_open=self._settings().max_open_goals
            )
        except (MemoryRejected, sqlite3.Error) as exc:
            self.goal_state.setText(f"没有加上：{exc}")
            return False
        self.goal_edit.clear()
        self.goal_state.setText(f"加上了 #{goal_id}" if outcome == "added" else f"和 #{goal_id} 差不多，没有重复加")
        self.refresh()
        return outcome == "added"

    def drop_selected(self) -> bool:
        goal_id = self._selected_goal()
        if goal_id is None:
            self.goal_state.setText("先在表里选一件")
            return False
        current = self.worker.current
        if current is not None and current["goal_id"] == goal_id:
            self.worker.cancel("用户让她不学这件事了")
        self.book.set_goal_status(goal_id, "dropped", "用户让她不学了")
        self.goal_state.setText(f"#{goal_id} 标为不学了")
        self.refresh()
        return True

    def delete_selected(self) -> bool:
        goal_id = self._selected_goal()
        if goal_id is None:
            self.goal_state.setText("先在表里选一件")
            return False
        current = self.worker.current
        if current is not None and current["goal_id"] == goal_id:
            self.worker.cancel("用户删掉了这件想了解的事")
        self.book.delete_goal(goal_id)
        self.goal_state.setText(f"#{goal_id} 删掉了（学过的笔记还在长期记忆里，要删去「记忆」页）")
        self.refresh()
        return True

    def stop_current(self) -> bool:
        stopped = self.worker.cancel("用户在「她在学什么」里停下了")
        self.refresh()
        return stopped

    # ---- 显示 ----

    def refresh(self) -> None:
        self._stale = False
        try:
            self._refresh()
        except (sqlite3.Error, AssertionError):
            log.warning("「她在学什么」页读取失败", exc_info=True)

    def _refresh(self) -> None:
        current = self.worker.current
        text = self.worker.usage_text()
        if current is not None:
            text += f"；现在：{current['step']}"
        elif self.worker.last_result:
            text += f"；上一次：{self.worker.last_result}"
        self.status_label.setText(text)
        self.stop_button.setEnabled(current is not None)

        goals = self.book.goals()
        with filling(self.goals_table):
            self.goals_table.setRowCount(len(goals))
            for row, goal in enumerate(goals):
                values = (str(goal["id"]), goal["question"], goal["why"], GOAL_ORIGINS.get(goal["origin"], goal["origin"]),
                          GOAL_STATUSES.get(goal["status"], goal["status"]), str(goal["sessions"]))
                for column, value in enumerate(values):
                    self.goals_table.setItem(row, column, QTableWidgetItem(value))

        selected = self._selected_session()
        sessions = self.book.sessions(limit=200)
        self.sessions_table.blockSignals(True)
        with filling(self.sessions_table):
            self.sessions_table.setRowCount(len(sessions))
            for row, session in enumerate(sessions):
                values = (_time(session["started_at"]), session["question"],
                          SESSION_STATUSES.get(session["status"], session["status"]),
                          f"{session['searches']} / {session['reads']} / {session['calls']}", session["summary"])
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, session["id"])
                    self.sessions_table.setItem(row, column, item)
                if session["id"] == selected:
                    self.sessions_table.selectRow(row)
        self.sessions_table.blockSignals(False)
        self._show_selected_session()

    def _selected_session(self) -> int | None:
        rows = self.sessions_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.sessions_table.item(rows[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _show_selected_session(self) -> None:
        session_id = self._selected_session()
        self.detail.setPlainText(self.session_detail(session_id) if session_id is not None else "")

    def session_detail(self, session_id: int) -> str:
        """一次学习的过程和笔记，写成给人看的文字。"""
        session = self.book.get_session(session_id)
        if session is None:
            return ""
        lines = [
            f"学习 #{session['id']}：{session['question']}",
            f"开始 {_time(session['started_at'])}，结束 {_time(session['ended_at']) or '（还没结束）'}，"
            f"{SESSION_STATUSES.get(session['status'], session['status'])}",
            f"搜索 {session['searches']} 次，读网页 {session['reads']} 个，模型调用 {session['calls']} 次",
        ]
        if session["summary"]:
            lines.append(f"小结：{session['summary']}")
        lines.append("")
        lines.append("过程：")
        lines += [f"  {index}. {describe_step(step)}" for index, step in enumerate(session["steps"], start=1)]
        notes = list(reversed(self.book.notes(session_id=session_id)))
        if notes:
            lines.append("")
            lines.append("读书笔记：")
            for note in notes:
                if note["content"]:
                    memory = f"（记忆 #{note['memory_id']}）" if note["memory_id"] else "（没有记进长期记忆）"
                    lines.append(f"  - {note['content']}  可信度 {note['confidence']:.1f}{memory}")
                    for source in note["sources"]:
                        lines.append(f"      出处：{source.get('title') or source.get('site', '')} {source.get('url', '')}")
                if note["opinion"]:
                    memory = f"（记忆 #{note['opinion_memory_id']}）" if note["opinion_memory_id"] else ""
                    lines.append(f"  她的看法：{note['opinion']}{memory}")
        return "\n".join(lines)
