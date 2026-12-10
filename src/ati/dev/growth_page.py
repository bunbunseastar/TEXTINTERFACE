"""设置 → 她的变化。批准、撤回、回滚只从用户界面发起。"""
from __future__ import annotations

import datetime as dt
import sqlite3
from difflib import SequenceMatcher

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox, QPlainTextEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ati.dev.table_fill import filling
from ati.dev.text_viewer import open_viewer, view_button
from ati.self_model.schema import KINDS, STATES, VERDICTS
from ati.self_model.store import SelfModel
from ati.self_model.worker import GrowthWorker


def stamp(at):
    return dt.datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")


def button(text, fn):
    b = QPushButton(text)
    b.clicked.connect(fn)
    return b


def reader():
    w = QPlainTextEdit()
    w.setReadOnly(True)
    return w


class GrowthPage(QWidget):
    changed = Signal()

    def __init__(self, book: SelfModel, worker: GrowthWorker, *, user_name, parent=None):
        super().__init__(parent)
        self.book, self.worker, self.user_name = book, worker, user_name
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)
        page = QWidget()
        self.tabs.addTab(page, "自我认识")
        layout = QVBoxLayout(page)
        top = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItem("逐条由我批准", False)
        self.mode.addItem("审查相容后自动生效", True)
        self.mode.setToolTip("说不准的仍需你批准；与正式设定冲突的一律不采用。")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        top.addWidget(QLabel("生效方式"))
        top.addWidget(self.mode)
        top.addStretch()
        self.add_button = button("亲自写一条…", self._write)
        top.addWidget(self.add_button)
        layout.addLayout(top)

        self.overview = QLabel()
        self.overview.setWordWrap(True)
        layout.addWidget(self.overview)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["状态", "种类", "她怎么看自己"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._details)
        self.table.cellDoubleClicked.connect(lambda *_: open_viewer(self, "提议、证据与历史", self.details.toPlainText()))
        layout.addWidget(self.table, 2)
        actions = QHBoxLayout()
        self.approve = button("同意生效", lambda: self._act(self.book.approve, "已批准，下一轮对话开始使用"))
        self.withdraw = button("不采用", lambda: self._act(self.book.withdraw, "这条认识不再使用，记录仍保留"))
        self.review = button("现在审查", self._review)
        self.details = reader()
        for b in (self.approve, self.withdraw, self.review):
            actions.addWidget(b)
        actions.addStretch()
        actions.addWidget(view_button(self, self.details, "提议、证据与历史"))
        layout.addLayout(actions)
        layout.addWidget(self.details, 2)
        history = QHBoxLayout()
        history.addWidget(QLabel("恢复到这一天结束时"))
        self.date = QDateEdit(QDate.currentDate())
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setCalendarPopup(True)
        self.date.setMaximumDate(QDate.currentDate())
        history.addWidget(self.date)
        history.addWidget(button("恢复自我认识…", self._rollback))
        history.addStretch()
        layout.addLayout(history)

        self._exams = []
        self._exam_page()
        self.notice = QLabel()
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        root.addWidget(self.notice)
        worker.changed.connect(self._progress)
        self.refresh()

    def selected(self):
        cell = self.table.item(self.table.currentRow(), 0)
        return cell.data(Qt.ItemDataRole.UserRole) if cell else None

    def refresh(self, select=None):
        keep = self.selected() if select is None else select
        rows = self.book.items()
        self._effective = {r["id"]: r for r in self.book.effective()}
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(int(self.book.automatic))
        self.mode.blockSignals(False)
        self.overview.setText(f"待你批准 {sum(r['status'] == 'pending' for r in rows)} 条　·　"
                              f"生效中 {len(self._effective)} 条　·　最近七天还可生效 {self.book.week_left()} 条")
        self.table.blockSignals(True)
        with filling(self.table):
            self.table.setRowCount(len(rows))
            selected = 0
            for i, r in enumerate(rows):
                state = STATES[r["status"]] if r["status"] != "active" or r["id"] in self._effective else "暂停使用"
                for j, text in enumerate((state, KINDS[r["kind"]], r["content"])):
                    cell = QTableWidgetItem(text)
                    cell.setData(Qt.ItemDataRole.UserRole, r["id"])
                    self.table.setItem(i, j, cell)
                if r["id"] == keep:
                    selected = i
        if rows:
            self.table.selectRow(selected)
        self.table.blockSignals(False)
        self._details()
        self._refresh_exams()

    def _details(self):
        item = self.selected()
        row = self.book.get(item) if item is not None else None
        status = row["status"] if row else None
        self.approve.setEnabled(status == "pending")
        self.withdraw.setEnabled(status in ("active", "pending", "review"))
        self.withdraw.setText("撤回" if status == "active" else "不采用")
        self.review.setEnabled(status == "review" and not self.worker.busy)
        if not row:
            s = self.book.settings
            self.details.setPlainText(f"还没有提议。睡觉整理时，同一条认识有至少 {s.min_memories} 条记忆、"
                                      f"来自 {s.min_days} 个不同日子作证，才会送来审查。")
            return
        parts = [f"#{item}　{row['content']}", row["reason"]]
        if row["verdict"]:
            parts.append(f"独立审查 · {VERDICTS[row['verdict']]}：{row['review_reason']}")
        if item in self._effective:
            parts.append(f"强度：{self._effective[item]['strength']:.2f}")
        elif status == "active":
            parts.append("有效证据或人设允许的种类已改变，当前不会带入对话。")
        evidence = self.book.evidence(item)
        if evidence:
            parts.append("依据\n" + "\n".join(
                f"#{r['id']}　{stamp(r['at'])}　{r['content']}" + ("" if r["status"] == "active" else "（已非有效记忆）")
                if r["at"] is not None else f"#{r['id']}　原记忆已修改或删除" for r in evidence))
        parts.append("变更历史\n" + "\n".join(f"{stamp(h['at'])}　{STATES[h['status']]} · {h['reason']}"
                                            for h in self.book.history(item)))
        self.details.setPlainText("\n\n".join(parts))

    def _mode_changed(self):
        try:
            self.book.set_automatic(self.mode.currentData())
        except OSError as exc:
            self.refresh()
            self.notice.setText(f"未能更改生效方式：{exc}")
            return
        self.notice.setText("已保存。以后的相容提议可自动生效；说不准的仍等你批准。" if self.book.automatic else
                            "已保存。以后的每条提议都要你批准才生效。")

    def _act(self, fn, success):
        item = self.selected()
        if item is None:
            return
        try:
            fn(item)
        except (ValueError, sqlite3.Error) as exc:
            self.notice.setText(str(exc))
        else:
            self.notice.setText(success)
            self.changed.emit()
        self.refresh()

    def _review(self):
        if self.selected() is not None and not self.worker.review_now(self.selected()):
            self.notice.setText("现在无法审查。请等对话结束，并解除暂停或免打扰后再试。")

    def _write(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("亲自写一条自我认识")
        form = QFormLayout(dialog)
        kinds = QComboBox()
        for k in self.book.allowed:
            kinds.addItem(KINDS[k], k)
        text = QPlainTextEdit()
        form.addRow("种类", kinds)
        form.addRow("用她的口吻写", text)
        buttons = QDialogButtonBox()
        buttons.addButton("提交审查", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            item = self.book.from_user(kinds.currentData(), text.toPlainText(), self.user_name())
        except (ValueError, sqlite3.Error) as exc:
            self.notice.setText(str(exc))
            return
        self.refresh(item)
        self.notice.setText("已记下来源。")
        if self.book.get(item)["status"] == "review":
            self._review()

    def _rollback(self):
        day = self.date.date().toPython()
        if QMessageBox.question(self, "恢复自我认识", f"恢复到 {day} 日末生效的自我认识？\n"
                                "聊天、记忆、日记和体检都保留，恢复操作也会留下记录。",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            n = self.book.rollback(day)
        except (ValueError, sqlite3.Error) as exc:
            self.notice.setText(str(exc))
            return
        self.notice.setText(f"已恢复到 {day} 日末，{n} 条认识改变了状态。")
        self.refresh()
        self.changed.emit()

    def _exam_page(self):
        page = QWidget()
        self.tabs.addTab(page, "人格体检")
        layout = QVBoxLayout(page)
        top = QHBoxLayout()
        self.run_exam = button("现在体检", self._run_exam)
        top.addWidget(self.run_exam)
        top.addWidget(button("加一道题…", self._add_question))
        top.addStretch()
        layout.addLayout(top)
        form = QFormLayout()
        self.runs, self.questions = QComboBox(), QComboBox()
        for box in (self.runs, self.questions):
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        form.addRow("对比哪一次", self.runs)
        form.addRow("问题", self.questions)
        layout.addLayout(form)
        self.difference = QLabel()
        self.difference.setWordWrap(True)
        layout.addWidget(self.difference)
        panels = QHBoxLayout()
        self.first_answer, self.later_answer = reader(), reader()
        self.exam_headers = [QLabel("第一次"), QLabel("所选记录")]
        for label, view in zip(self.exam_headers, (self.first_answer, self.later_answer)):
            col = QVBoxLayout()
            col.addWidget(label)
            col.addWidget(view)
            col.addWidget(view_button(self, view, "体检回答"))
            panels.addLayout(col, 1)
        layout.addLayout(panels, 1)
        self.runs.currentIndexChanged.connect(self._compare)
        self.questions.currentIndexChanged.connect(self._compare)

    def _run_exam(self):
        if not self.worker.checkup_now():
            self.notice.setText("现在无法体检。请等对话结束，并解除暂停或免打扰后再试。")

    def _add_question(self):
        question, ok = QInputDialog.getText(self, "加一道体检题", "以后每次体检都会问：")
        if ok:
            try:
                self.book.add_question(question)
            except (ValueError, sqlite3.Error) as exc:
                self.notice.setText(str(exc))
                return
            self._refresh_exams()
            self.questions.setCurrentText(question.strip())
            self.notice.setText("已加入，下次体检开始提问。")

    def _refresh_exams(self):
        run, q = self.runs.currentData(), self.questions.currentText()
        newest = not self._exams or self._exams[-1]["id"] == run
        self._exams = self.book.checkups()
        self.runs.blockSignals(True)
        self.questions.blockSignals(True)
        self.runs.clear()
        self.questions.clear()
        for row in reversed(self._exams):
            self.runs.addItem(f"第 {row['id']} 次 · {stamp(row['at'])} · {row['model']}", row["id"])
        self.questions.addItems(self.book.questions())
        if not newest and self.runs.findData(run) >= 0:
            self.runs.setCurrentIndex(self.runs.findData(run))
        if q:
            self.questions.setCurrentText(q)
        self.runs.blockSignals(False)
        self.questions.blockSignals(False)
        self.run_exam.setEnabled(not self.worker.busy)
        self._compare()

    def _compare(self):
        first = self._exams[0] if self._exams else None
        later = next((r for r in self._exams if r["id"] == self.runs.currentData()), None)
        q = self.questions.currentText()
        a, b = (r["responses"].get(q, "") if r else "" for r in (first, later))
        self.first_answer.setPlainText(a)
        self.later_answer.setPlainText(b)
        for label, row, title in zip(self.exam_headers, (first, later), ("第一次", "所选记录")):
            label.setText(title + (f" · {stamp(row['at'])}" if row else ""))
            label.setToolTip(row["model"] if row else "")
        if not later:
            note = "还没有体检记录。点「现在体检」留下第一份回答，之后可以逐题对比。"
        elif not a or not b:
            note = "有一期还没有这道题。"
        elif later["id"] == first["id"]:
            note = "这是第一份回答，也是以后对比的基线。"
        elif a == b:
            note = "两次回答相同。"
        elif SequenceMatcher(None, a, b, autojunk=False).ratio() < 0.55:
            note = "措辞变化较大。可以对照读一读，看意思是否也变了。"
        else:
            note = "两次回答的措辞有变化。"
        self.difference.setText(note)

    def _progress(self):
        if self.isVisible():
            self.refresh()
        self.notice.setText(self.worker.message)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
