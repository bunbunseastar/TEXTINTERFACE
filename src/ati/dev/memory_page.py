"""「设置」窗口里的「记忆」页：看角色记住了什么、修改、删除、整理、备份、恢复和导出。

这是给用户用的工具，角色碰不到这里的任何东西。
记忆保存在 <数据目录>/memory.sqlite3，备份在 <数据目录>/backups。
- 「标记为失效」不删除，随时可以恢复；
- 「修改…」直接改内容、类别、来源、重要程度、可信度；
- 「删除…」真的从数据库里去掉。删除之前先问一次，并自动备份一份（文件名以 -before-delete 结尾），删错了可以从备份恢复；
- 「导出…」把记忆另存成 Markdown（给人读）或 JSON（完整数据，含交流记录），不改动记忆库。
- 每条记忆的「强度」：常想起、常提起的强，很久没碰的弱；弱到一定程度变「模糊」，她只记得大意，这里照样能看到原文。
- 「日记」：她每天睡一觉时写的日记、周记、章节。「现在睡一觉」不管到没到时间，马上睡一次。
- 记忆、事项、日记：双击（或者选中后点「查看…」）在一个可以拉大的窗口里看全文和详细情况。
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QDate, QStandardPaths, Qt, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ati.dev.table_fill import filling
from ati.memory.consolidation import EXTRACTION, REFLECTION, MemoryConsolidator
from ati.memory.database import MemoryDatabase
from ati.dev.text_viewer import TextViewer, open_viewer
from ati.memory.dynamics import EMOTIONS, describe_strength, retention, stability_of
from ati.memory.export import export_memories
from ati.memory.service import period_text
from ati.memory.store import (
    CATEGORIES,
    DIARY_LEVELS,
    KINDS,
    LINK_RELATIONS,
    STATUSES,
    MemoryRejected,
    MemoryStore,
    date_start,
)

log = logging.getLogger("ati.dev")

#: 列表里最多显示多少条记忆
MEMORY_ROWS = 500
_ORIGINS = {"extraction": "空闲整理", "reflection": "经验总结", "remember": "她自己记的", "user": "你添加的"}
#: 筛选：(文字, 包含哪些状态)
FILTERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("有效和有争议的", ("active", "disputed")),
    ("全部（包括已失效、已被取代的）", tuple(STATUSES)),
    ("只看已失效、已被取代的", ("invalid", "superseded")),
)
MEMORY_COLUMNS = ("编号", "内容", "类别", "来源", "可信度", "状态", "怎么记下的", "时间", "强度", "情绪")
TASK_COLUMNS = ("编号", "事情", "记下时间", "定在哪天", "现在")
#: 做完了、不做了的事项在表里（划掉）留多久
FINISHED_TASK_DAYS = 30
#: 用户在这一页里标记事项时写的说明（用来分出是谁标的）
USER_TASK_NOTE = "用户在「设置」窗口里修改"
#: 事项表至少显示几行
TASK_ROWS_VISIBLE = 6
#: 日记列表最多显示多少篇
DIARY_ROWS = 300


def _datetime(timestamp: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp)) if timestamp else ""


def _choose_export_path(parent: QWidget, suggested: str) -> Path | None:
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation) or str(Path.home())
    path, _filter = QFileDialog.getSaveFileName(
        parent, "导出记忆", str(Path(folder) / suggested), "Markdown（给人读）(*.md);;JSON（完整数据）(*.json)"
    )
    return Path(path) if path else None


def _confirm(parent: QWidget, title: str, text: str) -> bool:
    answer = QMessageBox.question(parent, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    return answer == QMessageBox.StandardButton.Yes


class MemoryEditDialog(QDialog):
    """修改一条记忆（或一件事项：task=True 时只有内容）。"""

    def __init__(self, parent: QWidget | None, values: dict, *, task: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("修改事项" if task else "修改记忆")
        self.resize(520, 300)
        form = QFormLayout(self)
        self.content = QPlainTextEdit(values.get("content", ""))
        form.addRow("内容", self.content)
        self.category = QComboBox()
        self.kind = QComboBox()
        self.importance = QSpinBox()
        self.confidence = QDoubleSpinBox()
        if not task:
            for key, label in CATEGORIES.items():
                self.category.addItem(label, key)
            self.category.setCurrentIndex(max(0, self.category.findData(values.get("category"))))
            for key, label in KINDS.items():
                self.kind.addItem(label, key)
            self.kind.setCurrentIndex(max(0, self.kind.findData(values.get("kind"))))
            self.importance.setRange(1, 5)
            self.importance.setValue(int(values.get("importance", 3)))
            self.confidence.setRange(0.0, 1.0)
            self.confidence.setSingleStep(0.1)
            self.confidence.setDecimals(2)
            self.confidence.setValue(float(values.get("confidence", 0.7)))
            form.addRow("类别", self.category)
            form.addRow("来源", self.kind)
            form.addRow("重要程度（1–5）", self.importance)
            form.addRow("可信度（0–1）", self.confidence)
            self.gist = QLineEdit(values.get("gist") or "")
            self.gist.setPlaceholderText("过了很久以后她还记得的轮廓，一句很短的话")
            form.addRow("大意", self.gist)
            self.emotion = QComboBox()
            self.emotion.addItem("（没有）", "")
            for key, label in EMOTIONS.items():
                self.emotion.addItem(label, key)
            self.emotion.setCurrentIndex(max(0, self.emotion.findData(values.get("emotion") or "")))
            self.intensity = QDoubleSpinBox()
            self.intensity.setRange(0.0, 1.0)
            self.intensity.setSingleStep(0.1)
            self.intensity.setDecimals(2)
            self.intensity.setValue(float(values.get("emotion_intensity") or 0.0))
            form.addRow("情绪", self.emotion)
            form.addRow("情绪强度（0–1）", self.intensity)
        else:
            self.has_due = QCheckBox("定了日子（到了那天叫醒她一次）")
            self.due = QDateEdit()
            self.due.setCalendarPopup(True)
            self.due.setDisplayFormat("yyyy-MM-dd")
            due = values.get("due_at")
            self.has_due.setChecked(bool(due))
            day = dt.date.fromtimestamp(due) if due else dt.date.today()
            self.due.setDate(QDate(day.year, day.month, day.day))
            self.due.setEnabled(bool(due))
            self.has_due.toggled.connect(self.due.setEnabled)
            form.addRow(self.has_due)
            form.addRow("日子", self.due)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._task = task

    def values(self) -> dict:
        result = {"content": self.content.toPlainText()}
        if not self._task:
            result.update(
                category=self.category.currentData(),
                kind=self.kind.currentData(),
                importance=self.importance.value(),
                confidence=round(self.confidence.value(), 2),
                gist=self.gist.text().strip(),
                emotion=self.emotion.currentData(),
                emotion_intensity=round(self.intensity.value(), 2),
            )
        else:
            day = self.due.date()
            result["due"] = dt.date(day.year(), day.month(), day.day()).isoformat() if self.has_due.isChecked() else None
        return result


def _emotion(row: dict) -> str:
    emotion = EMOTIONS.get(row["emotion"] or "", "")
    return f"{emotion} {row['emotion_intensity']:.1f}" if emotion else ""


def _diary_text(entry: dict) -> str:
    """一篇日记（周记、章节）：开头一行是哪一段时间、题目、情绪，然后是正文。"""
    feeling = EMOTIONS.get(entry["emotion"], "")
    head = f"{DIARY_LEVELS.get(entry['level'], entry['level'])}　{period_text(entry)}"
    if entry["title"]:
        head += f"　「{entry['title']}」"
    if feeling:
        head += f"　{feeling}"
    return head + "\n\n" + entry["content"]


def _task_state(task: dict) -> str:
    """表里「现在」那一列：还没做 / 做完了（什么时候，谁标的）。"""
    if task["status"] == "open":
        return "还没做"
    who = "你标的" if task["note"] == USER_TASK_NOTE else "她标的"
    word = "做完了" if task["status"] == "done" else "不做了"
    return f"{word}（{time.strftime('%m-%d %H:%M', time.localtime(task['updated_at']))}，{who}）"


def _task_detail(task: dict) -> str:
    lines = [task["content"], "", f"记下时间：{_datetime(task['created_at'])}"]
    if task["due_at"]:
        due = f"定在哪天：{time.strftime('%Y-%m-%d', time.localtime(task['due_at']))}"
        if task["reminded_at"]:
            due += f"（{_datetime(task['reminded_at'])} 叫醒过她）"
        lines.append(due)
    else:
        lines.append("定在哪天：没有定日子")
    lines.append(f"现在：{_task_state(task)}")
    if task["status"] != "open" and task["note"] and task["note"] != USER_TASK_NOTE:
        lines.append(f"她写的：{task['note']}")
    return "\n".join(lines)


def _edit_dialog(parent: QWidget, values: dict, task: bool) -> dict | None:
    dialog = MemoryEditDialog(parent, values, task=task)
    return dialog.values() if dialog.exec() == QDialog.DialogCode.Accepted else None


class MemoryPage(QWidget):
    def __init__(
        self,
        store: MemoryStore,
        database: MemoryDatabase,
        consolidator: MemoryConsolidator | None,
        *,
        restore: Callable[[Path], str],
        confirm: Callable[[QWidget, str, str], bool] = _confirm,
        edit: Callable[[QWidget, dict, bool], dict | None] = _edit_dialog,
        choose_export_path: Callable[[QWidget, str], Path | None] = _choose_export_path,
        semantic=None,
        semantic_problem: Callable[[], str] = lambda: "",
        sleep=None,
        parent: QWidget | None = None,
    ) -> None:
        """restore(备份路径)：用这份备份替换现在的记忆，返回说明（由程序提供，会顺便重新开始一次运行记录）。
        confirm：做不可撤销的事之前问用户；edit(父窗口, 原来的值, 是否事项)：让用户修改，取消时返回 None。
        choose_export_path(父窗口, 建议的文件名)：让用户选导出到哪里，取消时返回 None。
        这几个在测试时替换掉。
        semantic：ati.memory.semantic.SemanticMemory（按意思想起来）；semantic_problem() 是向量模型用不了的原因。
        sleep：ati.memory.sleep.MemorySleep（每天睡一觉）。"""
        super().__init__(parent)
        self._sleep = sleep
        self._semantic = semantic
        self._semantic_problem = semantic_problem
        self._store = store
        self._database = database
        self._consolidator = consolidator
        self._restore = restore
        self._confirm = confirm
        self._edit = edit
        self._choose_export_path = choose_export_path

        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.summary)

        # ---- 长期记忆 ----
        memories = QGroupBox("长期记忆")
        box = QVBoxLayout(memories)
        row = QHBoxLayout()
        self.filter = QComboBox()
        for text, _statuses in FILTERS:
            self.filter.addItem(text)
        self.filter.currentIndexChanged.connect(self.refresh)
        row.addWidget(QLabel("显示："))
        row.addWidget(self.filter)
        row.addStretch(1)
        self.invalidate_button = QPushButton("标记为失效")
        self.invalidate_button.setToolTip("她以后不会再想起这条。不会删除，可以恢复。")
        self.invalidate_button.clicked.connect(lambda: self._set_selected_status("invalid"))
        self.activate_button = QPushButton("恢复为有效")
        self.activate_button.clicked.connect(lambda: self._set_selected_status("active"))
        self.view_button = QPushButton("查看…")
        self.view_button.setToolTip("在一个可以拉大的窗口里看这一条的全文和详细情况（也可以直接双击）")
        self.view_button.clicked.connect(lambda _checked=False: self.view_selected_memory())
        self.edit_button = QPushButton("修改…")
        self.edit_button.clicked.connect(self._edit_selected_memory)
        self.delete_button = QPushButton("删除…")
        self.delete_button.setToolTip("真的删掉这一条。删除前会问一次，并自动备份。")
        self.delete_button.clicked.connect(self._delete_selected_memory)
        row.addWidget(self.view_button)
        row.addWidget(self.invalidate_button)
        row.addWidget(self.activate_button)
        row.addWidget(self.edit_button)
        row.addWidget(self.delete_button)
        box.addLayout(row)
        self.memory_table = self._table(MEMORY_COLUMNS, stretch=1)
        self.memory_table.itemSelectionChanged.connect(self._sync_buttons)
        self.memory_table.itemDoubleClicked.connect(lambda _item: self.view_selected_memory())
        box.addWidget(self.memory_table)
        layout.addWidget(memories, 3)

        # ---- 还没做完的事 ----
        tasks = QGroupBox(f"还没做完的事（做完了、不做了的划掉显示，留 {FINISHED_TASK_DAYS} 天）")
        box = QVBoxLayout(tasks)
        self.task_table = self._table(TASK_COLUMNS, stretch=1)
        # 至少看得到好几行（以前和别的几块分高度，常常只剩一行）
        row_height = self.task_table.fontMetrics().height() + 12
        self.task_table.setMinimumHeight(row_height * (TASK_ROWS_VISIBLE + 1) + 8)
        self.task_table.itemSelectionChanged.connect(self._sync_buttons)
        self.task_table.itemDoubleClicked.connect(lambda _item: self.view_selected_task())
        box.addWidget(self.task_table)
        row = QHBoxLayout()
        row.addStretch(1)
        self.done_button = QPushButton("标记为做完了")
        self.done_button.clicked.connect(lambda: self._finish_selected_task("done"))
        self.drop_button = QPushButton("标记为不做了")
        self.drop_button.clicked.connect(lambda: self._finish_selected_task("dropped"))
        self.reopen_button = QPushButton("改回没做完")
        self.reopen_button.setToolTip("标错了：这件事还没做完")
        self.reopen_button.clicked.connect(lambda: self._finish_selected_task("open"))
        self.task_view_button = QPushButton("查看…")
        self.task_view_button.setToolTip("在一个可以拉大的窗口里看这件事（也可以直接双击）")
        self.task_view_button.clicked.connect(lambda _checked=False: self.view_selected_task())
        row.addWidget(self.task_view_button)
        self.task_edit_button = QPushButton("修改…")
        self.task_edit_button.clicked.connect(self._edit_selected_task)
        self.task_delete_button = QPushButton("删除…")
        self.task_delete_button.clicked.connect(self._delete_selected_task)
        row.addWidget(self.done_button)
        row.addWidget(self.drop_button)
        row.addWidget(self.reopen_button)
        row.addWidget(self.task_edit_button)
        row.addWidget(self.task_delete_button)
        box.addLayout(row)
        layout.addWidget(tasks, 2)

        # ---- 日记 ----
        diary = QGroupBox("她写的日记")
        box = QHBoxLayout(diary)
        self.diary_list = QListWidget()
        self.diary_list.itemSelectionChanged.connect(self._show_selected_diary)
        self.diary_list.itemDoubleClicked.connect(lambda _item: self.view_selected_diary())
        self.diary_list.setToolTip("双击在一个可以拉大的窗口里看这一篇")
        box.addWidget(self.diary_list, 1)
        right = QVBoxLayout()
        self.diary_text = QPlainTextEdit()
        self.diary_text.setReadOnly(True)
        self.diary_text.setMinimumHeight(120)
        right.addWidget(self.diary_text, 1)
        self.sleep_status = QLabel()
        self.sleep_status.setWordWrap(True)
        self.sleep_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.addWidget(self.sleep_status)
        row = QHBoxLayout()
        row.addStretch(1)
        self.sleep_button = QPushButton("现在睡一觉")
        self.sleep_button.setToolTip(
            "不管到没到时间，马上睡一次：整理新记忆、写日记（攒够了写周记、章节）、整理连线、更新记忆强度。会调用几次模型。"
        )
        self.sleep_button.clicked.connect(self._sleep_now)
        self.diary_delete_button = QPushButton("删除这篇…")
        self.diary_delete_button.clicked.connect(self._delete_selected_diary)
        self.diary_view_button = QPushButton("放大看…")
        self.diary_view_button.setToolTip("在一个可以拉大的窗口里看这一篇（也可以在左边双击）")
        self.diary_view_button.clicked.connect(lambda _checked=False: self.view_selected_diary())
        row.addWidget(self.diary_view_button)
        row.addWidget(self.sleep_button)
        row.addWidget(self.diary_delete_button)
        right.addLayout(row)
        box.addLayout(right, 2)
        layout.addWidget(diary, 2)

        # ---- 整理、备份 ----
        bottom = QHBoxLayout()
        work = QGroupBox("整理")
        box = QVBoxLayout(work)
        self.consolidation_status = QLabel()
        self.consolidation_status.setWordWrap(True)
        box.addWidget(self.consolidation_status)
        row = QHBoxLayout()
        self.extract_button = QPushButton("现在整理记忆")
        self.extract_button.setToolTip("把还没整理过的经历交给模型，记下值得长期记住的事。会调用一次模型。")
        self.extract_button.clicked.connect(lambda: self._run_now(EXTRACTION))
        self.reflect_button = QPushButton("现在总结经验")
        self.reflect_button.setToolTip("把还没总结过的动作结果交给模型，总结经验。会调用一次模型。")
        self.reflect_button.clicked.connect(lambda: self._run_now(REFLECTION))
        row.addWidget(self.extract_button)
        row.addWidget(self.reflect_button)
        box.addLayout(row)
        # 按意思想起来（向量）
        self.semantic_status = QLabel()
        self.semantic_status.setWordWrap(True)
        self.semantic_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.semantic_status)
        row = QHBoxLayout()
        self.rebuild_button = QPushButton("重新计算向量")
        self.rebuild_button.setToolTip(
            "删掉现在这个向量模型算的全部向量，在后台从头再算一遍。一般用不着：新记的、改过的、换了模型的，程序都会自己补算。"
        )
        self.rebuild_button.clicked.connect(self._rebuild_vectors)
        row.addWidget(self.rebuild_button)
        row.addStretch(1)
        box.addLayout(row)
        bottom.addWidget(work, 1)

        backups = QGroupBox("备份")
        box = QVBoxLayout(backups)
        self.backup_list = QListWidget()
        self.backup_list.itemSelectionChanged.connect(self._sync_buttons)
        box.addWidget(self.backup_list)
        row = QHBoxLayout()
        self.backup_button = QPushButton("立即备份")
        self.backup_button.clicked.connect(self._backup_now)
        self.restore_button = QPushButton("从选中的备份恢复")
        self.restore_button.clicked.connect(self._restore_selected)
        self.export_button = QPushButton("导出…")
        self.export_button.setToolTip("另存成 Markdown（给人读）或 JSON（完整数据，含交流记录）。不改动记忆。")
        self.export_button.clicked.connect(self.export)
        row.addWidget(self.backup_button)
        row.addWidget(self.restore_button)
        row.addWidget(self.export_button)
        box.addLayout(row)
        bottom.addWidget(backups, 1)
        layout.addLayout(bottom, 1)

        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        if consolidator is not None:
            consolidator.finished.connect(self._on_consolidated)
        if sleep is not None:
            sleep.finished.connect(self._on_slept)
            sleep.status_changed.connect(self._show_sleep_status)
        if semantic is not None:
            semantic.status_changed.connect(self._show_semantic_status)
        self.refresh()

    @staticmethod
    def _table(columns: tuple[str, ...], *, stretch: int) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(list(columns))
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setWordWrap(True)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
        return table

    # ---- 显示 ----

    @Slot()
    def refresh(self) -> None:
        try:
            self._refresh()
        except Exception as exc:  # noqa: BLE001 - 读不出来时说明原因，不让面板崩掉
            log.exception("「记忆」页读取记忆库失败")
            self.message.setText(f"读取记忆库失败：{exc}")

    def _refresh(self) -> None:
        counts = self._store.counts()
        self.summary.setText(
            f"记忆保存在 {self._database.path}。"
            f"一共记录了 {counts['events']} 次事件、{counts['messages']} 条交流；"
            f"长期记忆 {counts['memories']} 条（其中有争议 {counts['disputed']} 条、模糊了 {counts['blurred']} 条，"
            f"连线 {counts['links']} 条），还没做完的事 {counts['tasks']} 件，日记 {counts['diary']} 篇。"
        )

        _text, statuses = FILTERS[max(0, self.filter.currentIndex())]
        selected = self.selected_memory_id()
        rows = self._store.memories(statuses=statuses, limit=MEMORY_ROWS)
        links = self._store.links_by_memory([row["id"] for row in rows])
        with filling(self.memory_table):
            self.memory_table.setRowCount(len(rows))
            now = time.time()
            for position, row in enumerate(rows):
                status = STATUSES.get(row["status"], row["status"])
                if row["status"] == "disputed":
                    others = "、".join(f"#{other}" for other in self._store.conflicts_of(row["id"]))
                    status += f"（和 {others} 矛盾）" if others else ""
                values = (
                    str(row["id"]),
                    row["content"],
                    CATEGORIES.get(row["category"], row["category"]),
                    KINDS.get(row["kind"], row["kind"]),
                    f"{row['confidence']:.1f}",
                    status,
                    _ORIGINS.get(row["origin"], row["origin"]),
                    _datetime(row["created_at"]),
                    describe_strength(retention(row, now), bool(row["blurred_at"])),
                    _emotion(row),
                )
                tip = self._memory_tooltip(row, links.get(row["id"], []))
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, row["id"])
                    if tip:
                        item.setToolTip(tip)
                    if row["status"] in ("invalid", "superseded"):
                        item.setForeground(Qt.GlobalColor.gray)
                    self.memory_table.setItem(position, column, item)
                if row["id"] == selected:
                    self.memory_table.selectRow(position)

        selected_task = self.selected_task_id()
        tasks = self._store.open_tasks(limit=200)
        finished = self._store.finished_tasks(time.time() - FINISHED_TASK_DAYS * 86400)
        with filling(self.task_table):
            self.task_table.setRowCount(len(tasks) + len(finished))
            for position, task in enumerate(tasks + finished):
                due = time.strftime("%Y-%m-%d", time.localtime(task["due_at"])) if task["due_at"] else ""
                if due and task["reminded_at"]:
                    due += "（已经叫醒过她）"
                values = (str(task["id"]), task["content"], _datetime(task["created_at"]), due, _task_state(task))
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, task["id"])
                    if task["status"] != "open":
                        font = item.font()
                        font.setStrikeOut(column != 4)
                        item.setFont(font)
                        item.setForeground(QColor("#8a8a8a"))
                    if column == 1:
                        item.setToolTip(task["content"])
                    self.task_table.setItem(position, column, item)
                if task["id"] == selected_task:
                    self.task_table.selectRow(position)

        self.backup_list.clear()
        for path in self._database.list_backups():
            item = QListWidgetItem(f"{path.name}（{_datetime(path.stat().st_mtime)}）")
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self.backup_list.addItem(item)

        selected_diary = self.selected_diary_id()
        self.diary_list.clear()
        for entry in self._store.diary_entries(limit=DIARY_ROWS):
            title = f"「{entry['title']}」" if entry["title"] else ""
            item = QListWidgetItem(f"{DIARY_LEVELS.get(entry['level'], entry['level'])} {period_text(entry)}{title}")
            item.setData(Qt.ItemDataRole.UserRole, entry["id"])
            self.diary_list.addItem(item)
            if entry["id"] == selected_diary:
                item.setSelected(True)
        self._show_selected_diary()

        self._show_consolidation_status()
        self._show_sleep_status()
        self._show_semantic_status()
        self._sync_buttons()
        if self._semantic is not None:
            self._semantic.schedule_sync()  # 用户可能刚改过、删过记忆：过一会儿补算

    @Slot()
    def _show_semantic_status(self) -> None:
        semantic = self._semantic
        if semantic is None:
            self.semantic_status.setText("按意思想起来：长期记忆没有打开。")
            self.rebuild_button.setEnabled(False)
            return
        if not semantic.available:
            problem = self._semantic_problem()
            self.semantic_status.setText(
                "按意思想起来：没有用（只按字面找）。"
                + (f"原因：{problem}" if problem else "要用的话，在「模型配置」里给「记忆库向量」选一个向量模型。")
            )
            self.rebuild_button.setEnabled(False)
            return
        try:
            status = semantic.status()
        except Exception as exc:  # noqa: BLE001
            self.semantic_status.setText(f"按意思想起来：读取进度失败：{exc}")
            return
        lines = [
            f"按意思想起来：用 {status.model}。"
            f"已经算好记忆 {status.memories_done} / {status.memories_total} 条、资料库 {status.lore_done} / {status.lore_total} 条"
            f"、日记 {status.diary_done} / {status.diary_total} 篇、自我认识 {status.growth_done} / {status.growth_total} 条"
            f"（今天请求了 {status.requests_today} / {status.request_limit} 次）。"
        ]
        if status.syncing:
            lines.append("正在算……")
        if status.error:
            lines.append(f"上一次出错：{status.error}（过一会儿会自己再试）")
        self.semantic_status.setText("\n".join(lines))
        self.rebuild_button.setEnabled(not status.syncing)

    def _memory_tooltip(self, row: dict, links: list[dict]) -> str:
        lines = []
        if row["gist"]:
            lines.append(f"大意：{row['gist']}" + ("（她现在只记得这个）" if row["blurred_at"] else ""))
        elif row["blurred_at"]:
            lines.append("模糊了，但还没有大意（下次睡觉时补上）")
        for link in links:
            relation = LINK_RELATIONS.get(link["relation"], link["relation"])
            lines.append(f"{relation}：#{link['other']}")
        return "\n".join(lines)

    def selected_diary_id(self) -> int | None:
        items = self.diary_list.selectedItems()
        return int(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    @Slot()
    def _show_selected_diary(self) -> None:
        diary_id = self.selected_diary_id()
        entry = self._store.get_diary(diary_id) if diary_id is not None else None
        if entry is None:
            self.diary_text.setPlainText("" if self.diary_list.count() else "还没有日记。她每天睡一觉时写一篇。")
        else:
            self.diary_text.setPlainText(_diary_text(entry))
        if hasattr(self, "diary_delete_button"):
            self.diary_delete_button.setEnabled(entry is not None)
            self.diary_view_button.setEnabled(entry is not None)

    # ---- 在弹窗里看全文 ----

    def view_selected_memory(self) -> TextViewer | None:
        memory_id = self.selected_memory_id()
        row = self._store.get_memory(memory_id) if memory_id is not None else None
        if row is None:
            return None
        return open_viewer(self, f"记忆 #{row['id']}", self._memory_detail(row))

    def view_selected_task(self) -> TextViewer | None:
        task_id = self.selected_task_id()
        task = self._store.get_task(task_id) if task_id is not None else None
        if task is None:
            return None
        return open_viewer(self, f"还没做完的事 #{task['id']}", _task_detail(task))

    def view_selected_diary(self) -> TextViewer | None:
        diary_id = self.selected_diary_id()
        entry = self._store.get_diary(diary_id) if diary_id is not None else None
        if entry is None:
            return None
        title = f"{DIARY_LEVELS.get(entry['level'], entry['level'])} {period_text(entry)}"
        return open_viewer(self, title, _diary_text(entry))

    def _memory_detail(self, row: dict) -> str:
        """一条记忆的全文和详细情况（给人看的）。"""
        now = time.time()
        status = STATUSES.get(row["status"], row["status"])
        if row["status"] == "disputed":
            others = "、".join(f"#{other}" for other in self._store.conflicts_of(row["id"]))
            status += f"（和 {others} 矛盾）" if others else ""
        lines = [row["content"], ""]
        if row["gist"]:
            lines.append(f"大意：{row['gist']}" + ("（她现在只记得这个）" if row["blurred_at"] else ""))
        elif row["blurred_at"]:
            lines.append("大意：还没有（模糊了，下次睡觉时补上）")
        feeling = _emotion(row)
        if feeling:
            lines.append(f"情绪：{feeling}")
        lines.append(
            f"强度：{describe_strength(retention(row, now), bool(row['blurred_at']))}"
            f"（稳定度 {stability_of(row):.1f} 天）"
        )
        lines += [
            "",
            f"类别：{CATEGORIES.get(row['category'], row['category'])}",
            f"来源：{KINDS.get(row['kind'], row['kind'])}",
            f"重要程度：{row['importance']}　可信度：{row['confidence']:.1f}",
            f"状态：{status}",
            f"怎么记下的：{_ORIGINS.get(row['origin'], row['origin'])}",
            f"记下时间：{_datetime(row['created_at'])}",
            f"上一次想起来：{_datetime(row['last_accessed_at'])}（一共想起过 {row['access_count']} 次）"
            if row["last_accessed_at"] else "还没有被想起来过",
        ]
        links = self._store.links_of(row["id"])
        if links:
            lines += ["", "和别的记忆的关系："]
            for link in links:
                relation = LINK_RELATIONS.get(link["relation"], link["relation"])
                other = self._store.get_memory(link["other"])
                text = other["content"] if other is not None else "（已经删掉了）"
                lines.append(f"- {relation}：#{link['other']} {text}")
        return "\n".join(lines)

    @Slot()
    def _show_sleep_status(self) -> None:
        sleep = self._sleep
        if sleep is None:
            self.sleep_status.setText("每天睡一觉：没有启用（要开着长期记忆）。")
            self.sleep_button.setEnabled(False)
            return
        settings = sleep.settings
        line = (
            f"每天睡一觉：{'开' if sleep.active else '关'}（过了 {settings.sleep_hour} 点、她空闲的时候"
            + (f"；或者 {settings.sleep_after_quiet_hours:g} 小时没人说话" if settings.sleep_after_quiet_hours else "")
            + "）。"
        )
        lines = [line]
        last = sleep.last()
        if sleep.is_running:
            lines.append(f"正在睡……（{sleep.step}）")
        elif last.get("at"):
            lines.append(f"上一次：{_datetime(last['at'])}，{last.get('summary', '')}")
        self.sleep_status.setText("\n".join(lines))
        self.sleep_button.setEnabled(not sleep.is_running)

    def _sleep_now(self) -> None:
        if self._sleep is None:
            return
        result = self._sleep.run_now()
        log.info("用户在「设置」窗口里要求现在睡一觉：%s", result)
        self.message.setText(result)
        self._show_sleep_status()

    @Slot(str)
    def _on_slept(self, summary: str) -> None:
        self.message.setText(f"睡了一觉：{summary}")
        self.refresh()

    def _delete_selected_diary(self) -> None:
        diary_id = self.selected_diary_id()
        entry = self._store.get_diary(diary_id) if diary_id is not None else None
        if entry is None:
            return
        name = DIARY_LEVELS.get(entry["level"], entry["level"])
        if not self._confirm(
            self, f"删除{name}", f"删除这篇{name}（{period_text(entry)}）？她再也想不起这一篇。删除之前会自动备份一份。"
        ):
            return
        backup = self._backup_before_delete()
        if backup is None:
            return
        self._store.delete_diary(diary_id)
        log.info("用户在「设置」窗口里删除了%s #%d（删除前备份：%s）", name, diary_id, backup)
        self.message.setText(f"{name}已删除。删除前的备份：{backup}")
        self.refresh()

    def _rebuild_vectors(self) -> None:
        if self._semantic is None:
            return
        if not self._confirm(self, "重新计算向量", "删掉现在算好的全部向量，在后台从头再算一遍？记忆本身不受影响。"):
            return
        self.message.setText(self._semantic.rebuild())
        self._show_semantic_status()

    def _show_consolidation_status(self) -> None:
        consolidator = self._consolidator
        if consolidator is None:
            self.consolidation_status.setText("记忆整理没有启用。")
            return
        settings = consolidator.settings
        lines = [
            ("空闲时自动整理：开（" if consolidator.active else "空闲时自动整理：关（")
            + f"今天调用了 {consolidator.calls_today()} / {settings.max_calls_per_day} 次）",
            f"还没整理的事件 {len(consolidator.pending(EXTRACTION))} 个，"
            f"攒够 {settings.extract_after_events} 个、她空闲 {settings.idle_delay_seconds} 秒后整理一次。",
        ]
        if consolidator.is_running:
            lines.append("正在整理……")
        elif consolidator.last_result:
            lines.append(f"上一次：{consolidator.last_result}")
        self.consolidation_status.setText("\n".join(lines))

    def selected_memory_id(self) -> int | None:
        items = self.memory_table.selectedItems()
        return int(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    def selected_task_id(self) -> int | None:
        items = self.task_table.selectedItems()
        return int(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    @Slot()
    def _sync_buttons(self) -> None:
        memory_id = self.selected_memory_id()
        memory = self._store.get_memory(memory_id) if memory_id is not None else None
        self.invalidate_button.setEnabled(memory is not None and memory["status"] in ("active", "disputed"))
        self.activate_button.setEnabled(memory is not None and memory["status"] in ("invalid", "superseded"))
        self.edit_button.setEnabled(memory is not None)
        self.delete_button.setEnabled(memory is not None)
        task_id = self.selected_task_id()
        task = self._store.get_task(task_id) if task_id is not None else None
        self.view_button.setEnabled(memory is not None)
        for button in (self.task_view_button, self.task_edit_button, self.task_delete_button):
            button.setEnabled(task is not None)
        open_task = task is not None and task["status"] == "open"
        self.done_button.setEnabled(open_task)
        self.drop_button.setEnabled(open_task)
        self.reopen_button.setEnabled(task is not None and not open_task)
        self.restore_button.setEnabled(bool(self.backup_list.selectedItems()))
        running = self._consolidator is not None and self._consolidator.is_running
        self.extract_button.setEnabled(self._consolidator is not None and not running)
        self.reflect_button.setEnabled(self._consolidator is not None and not running)

    # ---- 操作 ----

    def _set_selected_status(self, status: str) -> None:
        memory_id = self.selected_memory_id()
        if memory_id is None:
            return
        self._store.set_status(memory_id, status, note="用户在「设置」窗口里修改")
        log.info("用户把记忆 #%d 标记为 %s", memory_id, status)
        self.message.setText(f"记忆 #{memory_id} 已标记为「{STATUSES[status]}」。")
        self.refresh()

    def _finish_selected_task(self, status: str) -> None:
        task_id = self.selected_task_id()
        if task_id is None:
            return
        self._store.finish_task(task_id, status, USER_TASK_NOTE)
        log.info("用户把事项 #%d 标记为 %s", task_id, status)
        word = {"done": "做完了", "dropped": "不做了", "open": "没做完"}[status]
        self.message.setText(f"事项 #{task_id} 已标记为「{word}」。")
        self.refresh()

    def _edit_selected_memory(self) -> None:
        memory_id = self.selected_memory_id()
        memory = self._store.get_memory(memory_id) if memory_id is not None else None
        if memory is None:
            return
        values = self._edit(self, memory, False)
        if values is None:
            return
        try:
            self._store.edit_memory(memory_id, **values)
        except MemoryRejected as exc:
            self.message.setText(f"没有保存：{exc}")
            return
        log.info("用户在「设置」窗口里修改了记忆 #%d", memory_id)
        self.message.setText(f"记忆 #{memory_id} 已修改。")
        self.refresh()

    def _delete_selected_memory(self) -> None:
        memory_id = self.selected_memory_id()
        memory = self._store.get_memory(memory_id) if memory_id is not None else None
        if memory is None:
            return
        if not self._confirm(
            self,
            "删除记忆",
            f"删除记忆 #{memory_id}？\n\n{memory['content']}\n\n"
            "删除后她再也想不起这一条。删除之前会自动备份一份，删错了可以从备份恢复。"
            "\n（只想让她暂时想不起来的话，用「标记为失效」就行，不用删除。）",
        ):
            return
        backup = self._backup_before_delete()
        if backup is None:
            return
        self._store.delete_memory(memory_id)
        log.info("用户在「设置」窗口里删除了记忆 #%d（删除前备份：%s）", memory_id, backup)
        self.message.setText(f"记忆 #{memory_id} 已删除。删除前的备份：{backup}")
        self.refresh()

    def _edit_selected_task(self) -> None:
        task_id = self.selected_task_id()
        task = self._store.get_task(task_id) if task_id is not None else None
        if task is None:
            return
        values = self._edit(self, task, True)
        if values is None:
            return
        due = values.get("due", ...)
        try:
            if due is ...:
                self._store.edit_task(task_id, values["content"])
            else:
                self._store.edit_task(
                    task_id, values["content"], due_at=date_start(dt.date.fromisoformat(due)) if due else None
                )
        except (MemoryRejected, ValueError) as exc:
            self.message.setText(f"没有保存：{exc}")
            return
        log.info("用户在「设置」窗口里修改了事项 #%d", task_id)
        self.message.setText(f"事项 #{task_id} 已修改。")
        self.refresh()

    def _delete_selected_task(self) -> None:
        task_id = self.selected_task_id()
        task = self._store.get_task(task_id) if task_id is not None else None
        if task is None:
            return
        if not self._confirm(
            self,
            "删除事项",
            f"删除事项 #{task_id}？\n\n{task['content']}\n\n删除之前会自动备份一份。"
            "\n（只是做完了或不做了的话，用「标记为做完了 / 不做了」就行。）",
        ):
            return
        backup = self._backup_before_delete()
        if backup is None:
            return
        self._store.delete_task(task_id)
        log.info("用户在「设置」窗口里删除了事项 #%d（删除前备份：%s）", task_id, backup)
        self.message.setText(f"事项 #{task_id} 已删除。删除前的备份：{backup}")
        self.refresh()

    def _backup_before_delete(self) -> str | None:
        """删除之前先备份。备份失败就不删。"""
        try:
            return self._database.backup(reason="before-delete").name
        except Exception as exc:  # noqa: BLE001
            log.exception("删除前备份记忆失败")
            self.message.setText(f"删除前备份失败，没有删除：{exc}")
            return None

    def _run_now(self, kind: str) -> None:
        if self._consolidator is None:
            return
        result = self._consolidator.run_now(kind)
        log.info("用户在「设置」窗口里要求现在%s：%s", "整理记忆" if kind == EXTRACTION else "总结经验", result)
        self.message.setText(result)
        self.refresh()

    @Slot(str, str)
    def _on_consolidated(self, kind: str, summary: str) -> None:
        self.message.setText(f"{'整理记忆' if kind == EXTRACTION else '总结经验'}结束：{summary}")
        self.refresh()

    def _backup_now(self) -> None:
        try:
            path = self._database.backup(reason="manual")
        except Exception as exc:  # noqa: BLE001
            log.exception("手动备份记忆失败")
            self.message.setText(f"备份失败：{exc}")
            return
        log.info("用户手动备份了记忆：%s", path.name)
        self.message.setText(f"已备份为 {path.name}。")
        self.refresh()

    def export(self) -> None:
        suggested = f"记忆导出-{dt.datetime.now():%Y%m%d-%H%M}.md"
        path = self._choose_export_path(self, suggested)
        if path is None:
            return
        if path.suffix.lower() not in (".md", ".markdown", ".json"):
            path = path.with_name(path.name + ".md")
        try:
            counts = export_memories(self._store, path)
        except Exception as exc:  # noqa: BLE001
            log.exception("导出记忆失败")
            self.message.setText(f"导出失败：{exc}")
            return
        log.info("用户导出了记忆：%s（%s）", path, counts)
        detail = f"记忆 {counts['memories']} 条，事项 {counts['tasks']} 件"
        if path.suffix.lower() == ".json":
            detail += f"，交流记录 {counts['messages']} 条"
        self.message.setText(f"已导出到 {path}（{detail}）。")

    def _restore_selected(self) -> None:
        items = self.backup_list.selectedItems()
        if not items:
            return
        path = Path(items[0].data(Qt.ItemDataRole.UserRole))
        if not self._confirm(
            self,
            "从备份恢复记忆",
            f"用 {path.name} 替换现在的记忆？\n\n那之后新记下的东西会不见。"
            "恢复之前，现在的记忆会先自动备份一份，需要时可以再恢复回来。",
        ):
            return
        result = self._restore(path)
        self.message.setText(result)
        self.refresh()
