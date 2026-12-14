"""主角色设置里的关系网。线上的按钮代表一个方向，不把另一方的看法交给角色。"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ati.bonds import USER, Bond, BondHistory, peer
from ati.memory.database import MemoryDatabase
from ati.settings.personas import memory_dir
from ati.visits import COMPANION_WINDOW


def label(text="", *, bold=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if bold:
        font = widget.font()
        font.setBold(True)
        if font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() + 1)
        widget.setFont(font)
    return widget


@dataclass
class Edge:
    book: BondHistory
    target: str
    title: str
    value: Bond


class Map(QWidget):
    """左、右是角色，上方是用户。线和箭头只做背景，选择和键盘操作都用原生按钮。"""

    def __init__(self, choose):
        super().__init__()
        self.nodes = {}
        self.edges = {}
        self.selected = ""
        self.buttons = {}
        self.setMinimumWidth(540)
        self.setFixedHeight(max(212, self.fontMetrics().height() * 12))
        for key in ("au", "bu", "ab", "ba"):
            button = QPushButton(self)
            button.setCheckable(True)
            button.setStyleSheet(
                "QPushButton { border: 1px solid palette(mid); border-radius: 7px; "
                "background: palette(base); padding: 6px 9px; }"
                "QPushButton:hover { border-color: palette(highlight); }"
                "QPushButton:checked { background: palette(base); color: palette(text); "
                "border: 2px solid palette(highlight); padding: 5px 8px; }"
            )
            button.clicked.connect(lambda checked=False, key=key: choose(key))
            self.buttons[key] = button

    def render_edges(self, nodes, edges, selected):
        self.nodes, self.edges, self.selected = nodes, edges, selected
        for key, button in self.buttons.items():
            button.setVisible(key in edges)
            if key in edges:
                edge = edges[key]
                text = f"亲近 {edge.value.closeness:+d}   信任 {edge.value.trust:+d}"
                button.setText(text)
                button.setAccessibleName(edge.title + "  " + text)
                button.setToolTip(edge.title + " · 查看变化")
                button.setChecked(key == selected)
                button.setFixedWidth(button.fontMetrics().horizontalAdvance("亲近 +100   信任 +100") + 26)
                button.adjustSize()
        self._place()
        self.update()

    def _positions(self):
        w, h = self.width(), self.height()
        margin = min(117, w * 0.16)
        if "b" not in self.nodes:
            return {"a": QPointF(margin, h / 2), "u": QPointF(w - margin, h / 2)}
        return {"u": QPointF(w / 2, h * 0.13), "a": QPointF(margin, h * 0.77),
                "b": QPointF(w - margin, h * 0.77)}

    def _ends(self, key):
        points = self._positions()
        a, b = points[key[0]], points[key[1]]
        if key[1] != "u":
            offset = self.height() * (-0.092 if key == "ab" else 0.092)
            a.setY(a.y() + offset)
            b.setY(b.y() + offset)
        return a, b

    def _place(self):
        for key in self.edges:
            button = self.buttons[key]
            a, b = self._ends(key)
            center = (a + b) / 2
            button.move(round(center.x() - button.width() / 2), round(center.y() - button.height() / 2))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        line = palette.text().color()
        line.setAlpha(115)
        positions = self._positions()
        width = min(148, self.width() * 0.24)
        height = self.height() * 0.22
        for key in self.edges:
            a, b = self._ends(key)
            color = palette.highlight().color() if key == self.selected else line
            delta = b - a
            direction = delta / math.hypot(delta.x(), delta.y())
            normal = QPointF(-direction.y(), direction.x())
            if key[1] != "u":
                # 水平双向线在节点内分叉。
                a.setY(a.y() + (1 if key == "ab" else -1) * height * 0.12)
                b.setY(a.y())
            distance = min(width / 2 / abs(direction.x()), height / 2 / max(0.001, abs(direction.y())))
            end = b - direction * (distance + 3)
            p.setPen(QPen(color, 2.2 if key == self.selected else 1.5))
            p.drawLine(a, end)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([end, end - direction * 9 + normal * 4, end - direction * 9 - normal * 4]))
        for key, name in self.nodes.items():
            pos = positions[key]
            box = QRectF(pos.x() - width / 2, pos.y() - height / 2, width, height)
            p.setPen(QPen(palette.mid().color(), 1))
            p.setBrush(palette.base())
            p.drawRoundedRect(box, height / 2, height / 2)
            p.setPen(palette.text().color())
            font = p.font()
            font.setBold(True)
            p.setFont(font)
            short = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(width - 16))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, short)
        p.end()


class Correction(QDialog):
    def __init__(self, edge, parent):
        super().__init__(parent)
        self.setWindowTitle("纠正关系")
        self.setMinimumWidth(370)
        layout = QFormLayout(self)
        layout.addRow(label(edge.title, bold=True))
        layout.addRow(label("改的是这一方的感受，不会改动对方的看法或正式设定。"))
        self.closeness, self.trust = QSpinBox(), QSpinBox()
        for title, box, value in (("亲近", self.closeness, edge.value.closeness), ("信任", self.trust, edge.value.trust)):
            box.setRange(-100, 100)
            box.setValue(value)
            layout.addRow(title, box)
        self.reason = QLineEdit()
        self.reason.setMaxLength(100)
        self.reason.setPlaceholderText("选填，下一轮她能看到")
        layout.addRow("原因", self.reason)
        buttons = QDialogButtonBox()
        buttons.addButton("保存纠正", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)


class BondsPage(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.host = main.companions
        self.selected = "au"
        self.edges = {}
        self.books = set()
        self.away = None
        self.away_id = None
        self.pages = [None]
        self.last_id = None
        layout = QVBoxLayout(self)
        layout.setSpacing(9)
        bar = QHBoxLayout()
        bar.addWidget(label("彼此眼里的关系", bold=True), 1)
        self.people = QPushButton("管理同住者")
        self.people.clicked.connect(lambda: main.open_settings(main.persona_page))
        bar.addWidget(self.people)
        layout.addLayout(bar)
        self.status = label()
        layout.addWidget(self.status)
        self.map = Map(self.select)
        layout.addWidget(self.map)
        layout.addWidget(label("点连线上的数字，查看箭头起点那一方的感受。亲近和信任各为 −100 到 +100，0 表示尚无偏向。"))
        heading = QHBoxLayout()
        self.title = label(bold=True)
        heading.addWidget(self.title, 1)
        self.edit = QPushButton("纠正这段关系")
        self.edit.clicked.connect(self.correct)
        heading.addWidget(self.edit)
        layout.addLayout(heading)
        self.summary = label()
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["时间", "亲近", "信任", "经历与变化"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(110)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 118)
        self.table.setColumnWidth(1, 58)
        self.table.setColumnWidth(2, 58)
        layout.addWidget(self.table, 1)
        self.empty = label("还没有变化。相处会留下记录，普通问候不会自动加分。")
        layout.addWidget(self.empty)
        footer = QHBoxLayout()
        self.access = QPushButton("设置拉拽权限")
        self.access.clicked.connect(self.open_access)
        footer.addWidget(self.access)
        footer.addStretch()
        self.newer, self.older = QPushButton("较新"), QPushButton("更早")
        self.newer.clicked.connect(lambda: self.flip(False))
        self.older.clicked.connect(lambda: self.flip(True))
        footer.addWidget(self.newer)
        footer.addWidget(self.older)
        layout.addLayout(footer)
        self.host.changed.connect(self.refresh)
        main.capabilities.changed.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def open_access(self):
        app = self.host.companion if self.selected.startswith("b") else self.main
        if app:
            app.open_settings()
            page = app.capability_page
            app.open_settings(page)
            page.boxes["drag_other_window"].setFocus(Qt.FocusReason.TabFocusReason)

    def refresh(self):
        main, other = self.main, self.host.companion
        target = self.host.character_id or self.host.visits.target()
        if other or target != self.away_id:
            self.away = None
            self.away_id = None
        if target and not other and self.away is None:
            directory = memory_dir(main.settings.data_dir, target, main.settings.app.app.character)
            self.away = BondHistory.absent(MemoryDatabase(directory).path)
            self.away_id = target
        second = other.bonds if other else self.away
        nodes = {"a": main.naming.name or main.character_id, "u": "你"}
        self.edges = {}

        def add(key, book, who):
            title = f"{nodes[key[0]]} → {nodes[key[1]]}"
            self.edges[key] = Edge(book, who, title, book.get(who))

        add("au", main.bonds, USER)
        if target:
            nodes["b"] = (other.naming.name or target) if other else self.host.visits.name(target)
            add("ab", main.bonds, peer(target))
            if second:
                try:
                    add("bu", second, USER)
                    add("ba", second, peer(main.character_id))
                except sqlite3.Error:
                    self.edges.pop("bu", None)
                    second = None
                    self.away = None
        books = {main.bonds}
        if second:
            books.add(second)
        for book in self.books - books:
            book.changed.disconnect(self.refresh)
        for book in books - self.books:
            book.changed.connect(self.refresh)
        if self.books != books:
            self.pages = [None]
        self.books = books
        if not target:
            status = "在「人设」里选一个同住者，点「让她也来」，就能看到她们之间的关系。"
        elif not other:
            status = f"{nodes['b']}现在不在。" + ("仍可查看和纠正她的记录。" if second else "暂时读不到她的记录，先叫她来。")
            if self.host.visits.save_failed:
                status += " 同住状态没能保存，暂不自动叫人。"
            elif self.host.visits.state.reopen == "spent":
                status += " 叫回机会已用完，要等你亲自叫她。"
            elif not main.permissions.is_enabled(COMPANION_WINDOW):
                status += " 主角色的「叫来和送走同住者」未开放。"
            elif self.host.visits.state.reopen == "once":
                status += " 主角色还能再叫她回来一次。"
        else:
            status = "双方各有自己的感受。她们知道自己的变化，看不到对方给的分数。"
        self.map_nodes = nodes
        self.status.setText(status)
        self.select(self.selected if self.selected in self.edges else "au", reset=False)

    def select(self, key, reset=True):
        if reset:
            self.pages = [None]
        self.selected = key
        self.map.render_edges(self.map_nodes, self.edges, key)
        self.show_history()

    def show_history(self):
        edge = self.edges[self.selected]
        self.access.setEnabled(not self.selected.startswith("b") or self.host.companion is not None)
        self.title.setText(f"{edge.title}    ·    相处 {edge.value.contacts} 次")
        self.summary.setText(edge.value.tendency(edge.target != USER))
        try:
            rows = edge.book.changes(edge.target, 11, self.pages[-1])
        except sqlite3.Error:
            self.status.setText("没有读到这段关系的记录，稍后再打开这一页。")
            rows = []
        self.table.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        self.table.setRowCount(min(len(rows), 10))
        self.newer.setEnabled(len(self.pages) > 1)
        self.older.setEnabled(len(rows) > 10)
        self.last_id = rows[9]["id"] if len(rows) > 10 else None
        for i, row in enumerate(rows[:10]):
            stamp = datetime.fromtimestamp(row["at"]).strftime("%m-%d %H:%M")
            prefix = {"owner": "纠正：", "model": ""}.get(row["source"], "经历：")
            for j, text in enumerate((stamp, f"{row['closeness']:+d}", f"{row['trust']:+d}", prefix + row["reason"])):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(i, j, item)
        self.table.resizeRowsToContents()

    def flip(self, older):
        if older and self.last_id:
            self.pages.append(self.last_id)
        elif not older and len(self.pages) > 1:
            self.pages.pop()
        self.show_history()

    def correct(self):
        edge = self.edges[self.selected]
        dialog = Correction(edge, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self.edges.get(self.selected) != edge:
            QMessageBox.information(self, "关系有变化", "刚才又发生了互动，请看过最新记录再改。")
            return
        try:
            self.pages = [None]
            edge.book.correct(edge.target, dialog.closeness.value(), dialog.trust.value(), dialog.reason.text())
        except (sqlite3.Error, ValueError) as error:
            QMessageBox.warning(self, "没有改动", str(error))
