"""「设置」窗口里的「她的情绪」页（P15）：现在的心情、精力、无聊；某一天的曲线；每一次变化的时间、原因、前后的数。

这是给用户看的面板，她的窗口里不显示。能做的只有一件事：让她回到平静（会记一行「用户调的」，她也看得到）。
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QDate, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDateEdit,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ati.dev.table_fill import filling
from ati.dev.text_viewer import open_viewer
from ati.emotion.model import DIM_LABEL, RADAR, EmotionState, active_combos, dim_max, drift, label, signed
from ati.emotion.service import KINDS, EmotionService, state_of
from ati.memory.store import date_start

INTRO = (
    "心情（−100 到 100）、精力（0 到 100）、无聊（0 到 100）由程序按发生的事和时间计算：你理她、点了她的选项，心情会好一点；"
    "很久没人理会越来越无聊；动作被拒绝、模型出错会让心情变差；精力跟一天里的时间走，夜里低。"
    "她也可以在决定里自己说现在什么心情，程序把它算进去，但不完全照搬。"
    "开放了「能力」页 L1 里的「感受自己的情绪」，她每次做决定时才看得到这些数；没有开放时照样计算，只是她不知道。"
    "思路借自 dsh-emotion（MIT 许可）；九种情绪、组合和雷达图借自 dsh-emotion-state（MIT 许可）。"
    "「孤单」和「困意」是后来自己加的：你在电脑前却很久不理她、或者很久没打开程序，孤单会往上走；"
    "困意醒着慢慢涨，她自己去睡觉（「能力」页 L1 的「自己去睡觉」）才掉，睡着时不回话，晃、点、按窗口好几次才醒。"
)
COLUMNS = ("时间", "怎么变的", "原因", "心情", "精力", "无聊")
SERIES = (("心情", "#e0a030"), ("精力", "#40a0e0"), ("无聊", "#a070d0"))


def _pair(before: float | None, after: float, *, sign: bool = False) -> str:
    text = signed(after) if sign else str(round(after))
    if before is None or round(before) == round(after):
        return text
    return f"{signed(before) if sign else round(before)} → {text}"


class EmotionCurve(QWidget):
    """一天的曲线：横轴 0–24 点；心情画在 −100–100，精力和无聊画在 0–100（同一个高度范围的上半部分）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(200)
        self.points: list[tuple[float, float, float, float]] = []
        self.day_start = 0.0

    def set_points(self, day_start: float, points: list[tuple[float, float, float, float]]) -> None:
        self.day_start = day_start
        self.points = points
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 的名字
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        metrics = painter.fontMetrics()
        left = metrics.horizontalAdvance("−100") + 8
        top = metrics.height() + 8
        rect = self.rect().adjusted(left, top, -10, -(metrics.height() + 8))
        # 界面是亮色（1.16.1）时用白底，深色时照旧
        light = self.palette().window().color().lightness() > 128
        back, line, faint, strong = (
            ("#ffffff", "#d0d0d0", "#666666", "#222222") if light else ("#1e1e1e", "#444444", "#aaaaaa", "#dddddd")
        )
        painter.fillRect(self.rect(), QColor(back))
        grid = QPen(QColor(line))
        painter.setPen(grid)
        mid = rect.top() + rect.height() / 2
        painter.drawLine(QPointF(rect.left(), mid), QPointF(rect.right(), mid))
        painter.drawRect(rect)
        painter.setPen(QColor(faint))
        for hour in range(0, 25, 3):
            x = rect.left() + rect.width() * hour / 24
            text = str(hour)
            painter.drawText(QPointF(x - metrics.horizontalAdvance(text) / 2, rect.bottom() + metrics.height() + 2), text)
        for value, y in (("100", rect.top()), ("0", mid), ("−100", rect.bottom())):
            painter.drawText(QPointF(left - 4 - metrics.horizontalAdvance(value), y + metrics.ascent() / 2), value)
        # 图例放在曲线上面，不压着线
        x = rect.left()
        for name, color in SERIES:
            painter.fillRect(int(x), int(top / 2 - 4), 14, 8, QColor(color))
            painter.setPen(QColor(strong))
            painter.drawText(QPointF(x + 18, top / 2 + metrics.ascent() / 2 - 1), name)
            painter.setPen(QColor(faint))
            x += 18 + metrics.horizontalAdvance(name) + 16
        if not self.points:
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "这一天没有记录")
            return

        def x_of(at: float) -> float:
            return rect.left() + rect.width() * min(max((at - self.day_start) / 86400, 0.0), 1.0)

        def y_of(value: float) -> float:  # −100–100 → 下到上
            return rect.bottom() - rect.height() * (value + 100) / 200

        for index, (name, color) in enumerate(SERIES):
            path = QPainterPath()
            for position, point in enumerate(self.points):
                value = point[index + 1]
                target = QPointF(x_of(point[0]), y_of(value))
                if position == 0:
                    path.moveTo(target)
                else:
                    path.lineTo(target)
            pen = QPen(QColor(color))
            pen.setWidthF(2.0)
            painter.setPen(pen)
            painter.drawPath(path)


class Radar(QWidget):
    """九种情绪的雷达图（dsh-emotion-state 的面板也是这样画的）。每根轴按那种情绪的最大值算满格（吃醋是 40）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(330, 280)
        self.values: dict[str, float] = {}

    def set_state(self, state: EmotionState) -> None:
        self.values = {name: state.dim(name) for name in RADAR}
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 的名字
        import math

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        metrics = painter.fontMetrics()
        margin = metrics.horizontalAdvance("惊讶 100") + 6
        center = QPointF(self.width() / 2, self.height() / 2)
        radius = max(10.0, min(self.width() / 2 - margin, self.height() / 2 - metrics.height() - 4))
        count = len(RADAR)

        def point(index: int, share: float) -> QPointF:
            angle = -math.pi / 2 + 2 * math.pi * index / count
            return QPointF(center.x() + radius * share * math.cos(angle), center.y() + radius * share * math.sin(angle))

        painter.setPen(QPen(QColor("#888888"), 0.8))
        for ring in (0.25, 0.5, 0.75, 1.0):
            painter.drawPolygon(QPolygonF([point(i, ring) for i in range(count)]))
        for i in range(count):
            painter.drawLine(center, point(i, 1.0))
        shape = QPolygonF([
            point(i, min(max(self.values.get(name, 0.0) / dim_max(name), 0.0), 1.0)) for i, name in enumerate(RADAR)
        ])
        fill = QColor("#e0a030")
        fill.setAlpha(90)
        painter.setBrush(fill)
        painter.setPen(QPen(QColor("#e0a030"), 2))
        painter.drawPolygon(shape)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self.palette().windowText().color())
        for i, name in enumerate(RADAR):
            text = f"{DIM_LABEL[name]} {round(self.values.get(name, 0.0))}"
            spot = point(i, 1.0)
            width = metrics.horizontalAdvance(text)
            dx = spot.x() - center.x()
            x = spot.x() - width / 2 if abs(dx) < 4 else (spot.x() + 4 if dx > 0 else spot.x() - width - 4)
            y = spot.y() + metrics.ascent() / 2
            if spot.y() < center.y() - radius * 0.9:
                y = spot.y() - 4
            painter.drawText(QPointF(x, y), text)


class Gauge(QFrame):
    """「现在」里的一个数：名字、大字的数、一根条。"""

    def __init__(self, name: str, color: str, low: int, high: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 8)
        self.name_label = QLabel(name)
        layout.addWidget(self.name_label)
        self.value_label = QLabel()
        font = QFont(self.value_label.font())
        font.setPointSizeF(font.pointSizeF() * 1.8)
        font.setBold(True)
        self.value_label.setFont(font)
        self.value_label.setStyleSheet(f"color: {color};")
        layout.addWidget(self.value_label)
        self.bar = QProgressBar()
        self.bar.setRange(low, high)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; }}")
        layout.addWidget(self.bar)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def set_value(self, value: float, text: str) -> None:
        self.value_label.setText(text)
        self.bar.setValue(round(value))


class EmotionPage(QWidget):
    def __init__(
        self,
        service: EmotionService,
        *,
        granted: Callable[[], bool] = lambda: True,
        slumber=None,
        wake: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """slumber：她睡觉的状态（ati.emotion.slumber.Slumber，1.15.0）；wake：「叫醒她」按钮点了做什么。"""
        super().__init__(parent)
        self.service = service
        self._granted = granted
        self.slumber = slumber
        self._wake = wake

        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # 现在：三个大字的数，下面是标签、她上一次自己说的心情
        now = QGroupBox("现在")
        grid = QGridLayout(now)
        self.mood_gauge = Gauge("心情（−100 到 100）", SERIES[0][1], -100, 100)
        self.energy_gauge = Gauge("精力（0 到 100）", SERIES[1][1], 0, 100)
        self.boredom_gauge = Gauge("无聊（0 到 100）", SERIES[2][1], 0, 100)
        for column, gauge in enumerate((self.mood_gauge, self.energy_gauge, self.boredom_gauge)):
            grid.addWidget(gauge, 0, column)
        self.radar = Radar()
        grid.addWidget(self.radar, 1, 0, 1, 1)
        side = QVBoxLayout()
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        side.addWidget(self.status_label)
        self.combo_label = QLabel()
        self.combo_label.setWordWrap(True)
        self.combo_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        side.addWidget(self.combo_label)
        self.sleep_label = QLabel()
        self.sleep_label.setWordWrap(True)
        self.sleep_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if slumber is None:  # 还没有父窗口时不能 setVisible(True)：Windows 会给它单独弹一个小窗口，闪一下（1.32.0）
            self.sleep_label.hide()
        side.addWidget(self.sleep_label)
        side.addStretch(1)
        self.reset_button = QPushButton("让她回到平静")
        self.reset_button.clicked.connect(self.reset)
        self.wake_button = QPushButton("叫醒她")
        self.wake_button.setToolTip("她自己去睡了的时候，把她叫醒（一定会醒）。")
        if slumber is None:
            self.wake_button.hide()
        self.wake_button.setEnabled(False)
        self.wake_button.clicked.connect(self._wake_clicked)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.wake_button)
        buttons.addWidget(self.reset_button)
        side.addLayout(buttons)
        grid.addLayout(side, 1, 1, 1, 2)
        layout.addWidget(now)

        days = QHBoxLayout()
        days.addWidget(QLabel("日子："))
        self.previous_button = QPushButton("前一天")
        self.previous_button.clicked.connect(lambda: self._shift(-1))
        days.addWidget(self.previous_button)
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_edit.dateChanged.connect(lambda _date: self.refresh())
        days.addWidget(self.date_edit)
        self.next_button = QPushButton("后一天")
        self.next_button.clicked.connect(lambda: self._shift(1))
        days.addWidget(self.next_button)
        self.today_button = QPushButton("今天")
        self.today_button.clicked.connect(lambda: self.date_edit.setDate(QDate.currentDate()))
        days.addWidget(self.today_button)
        days.addStretch(1)
        layout.addLayout(days)

        self.curve = EmotionCurve()

        table_box = QWidget()
        table_layout = QVBoxLayout(table_box)
        table_layout.setContentsMargins(0, 0, 0, 0)
        hint = QHBoxLayout()
        hint.addWidget(QLabel("这一天的每一次变化（最近的在上面；双击一行看详情）："), 1)
        self.detail_button = QPushButton("看详情…")
        self.detail_button.setEnabled(False)
        self.detail_button.clicked.connect(self.show_selected_detail)
        hint.addWidget(self.detail_button)
        table_layout.addLayout(hint)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(self.fontMetrics().horizontalAdvance("+100 → +100") + 12)
        self.table.cellDoubleClicked.connect(lambda row, _column: self.show_detail(row))
        self.table.itemSelectionChanged.connect(
            lambda: self.detail_button.setEnabled(bool(self.table.selectionModel().selectedRows()))
        )
        self.table.setMinimumHeight(160)
        table_layout.addWidget(self.table)

        # 曲线和表之间可以拖动分界
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(self.curve)
        self.splitter.addWidget(table_box)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 2)
        layout.addWidget(self.splitter, 1)
        self.setMinimumHeight(720)

        service.changed.connect(self._refresh_if_shown)
        if slumber is not None:
            slumber.changed.connect(self._refresh_if_shown)
        self.refresh()

    def _refresh_if_shown(self) -> None:
        """她的状态变了：这一页看得见才重填（藏着时等切过来再填，不在后台白忙）。"""
        if self.isVisible():
            self.refresh()
        else:
            self._stale = True

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        super().showEvent(event)
        if self._stale:
            self.refresh()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._stale = True  # 精力、无聊会随时间变：下次切过来重新填

    def selected_day(self) -> dt.date:
        return self.date_edit.date().toPython()

    def _shift(self, days: int) -> None:
        self.date_edit.setDate(self.date_edit.date().addDays(days))

    def refresh(self) -> None:
        self._stale = False
        state = self.service.current()
        self.mood_gauge.set_value(state.mood, signed(state.mood))
        self.energy_gauge.set_value(state.energy, str(round(state.energy)))
        self.boredom_gauge.set_value(state.boredom, str(round(state.boredom)))
        self.radar.set_state(state)
        combos = active_combos(state)
        if combos:
            lines = [f"{c.name}：{DIM_LABEL[c.a]} {round(state.dim(c.a))} + {DIM_LABEL[c.b]} {round(state.dim(c.b))}（{c.look}）"
                     for c in combos]
            self.combo_label.setText("现在的组合（她只看到哪两种同时偏高，看不到名字）：\n" + "\n".join(lines))
        else:
            self.combo_label.setText(f"现在没有组合。压力 {round(state.dim('stress'))}（只用来算「焦躁」）。")
        text = f"现在是：{label(state)}"
        last = self.service.last_feeling()
        if last is not None:
            when = dt.datetime.fromtimestamp(last["at"]).strftime("%m-%d %H:%M")
            text += f"\n她上一次自己说的心情：{when}「{last['feeling']}」" + (f"（{last['why']}）" if last["why"] else "")
        if not self._granted():
            text += "\n「感受自己的情绪」没有开放：她现在看不到这些数，也不能自己说心情。"
        self.status_label.setText(text)
        if self.slumber is not None:
            drowsy = round(state.dim("drowsy"))
            mode = self.slumber.rest_mode()
            line = f"困意 {drowsy}（50 是不困也不特别精神）。{self.slumber.describe()}。"
            if self.slumber.asleep:
                line += f"现在要晃、点、按 {self.slumber.needed()} 次才会醒。"
            elif mode == "none":
                line += "「自己去睡觉」没有开放：她不能睡，困意也不会涨。"
            self.sleep_label.setText(line)
            self.wake_button.setEnabled(self.slumber.asleep)

        day = self.selected_day()
        rows = self.service.rows(day)
        self._fill_table(rows)
        start = date_start(day)
        points = self._points(start, rows)
        self.curve.set_points(start, points)

    def _points(self, start: float, rows: list[dict[str, Any]]) -> list[tuple[float, float, float, float]]:
        """曲线上的点：这一天开始时的数（前一天最后一行按时间算到 0 点）、每一行、今天的话再加上现在。"""
        now = self.service._clock()  # noqa: SLF001 - 和服务同一个时钟
        points: list[tuple[float, float, float, float]] = []
        before = self.service.conn.execute(
            "SELECT * FROM emotion_log WHERE at < ? ORDER BY at DESC, id DESC LIMIT 1", (start,)
        ).fetchone()
        if before is not None and start < now:
            opening = drift(state_of(before), start)
            points.append((start, opening.mood, opening.energy, opening.boredom))
        for row in rows:
            if row["mood_before"] is not None and row["kind"] != "time":
                # 一件事是一下子变的：先画到变化之前的数，再跳上去
                points.append((row["at"], row["mood_before"], row["energy_before"], row["boredom_before"]))
            points.append((row["at"], row["mood"], row["energy"], row["boredom"]))
        if start <= now < start + 86400 and points:
            current = self.service.current(now)
            points.append((now, current.mood, current.energy, current.boredom))
        return points

    def _fill_table(self, rows: list[dict[str, Any]]) -> None:
        rows = list(reversed(rows))  # 最近的在上面
        with filling(self.table):
            self.table.setRowCount(len(rows))
            for index, row in enumerate(rows):
                values = (
                    dt.datetime.fromtimestamp(row["at"]).strftime("%H:%M:%S"),
                    KINDS.get(row["kind"], row["kind"]),
                    row["cause"],
                    _pair(row["mood_before"], row["mood"], sign=True),
                    _pair(row["energy_before"], row["energy"]),
                    _pair(row["boredom_before"], row["boredom"]),
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, row["id"])
                    if column == 2:
                        item.setToolTip(value + "\n（双击看详情）")
                    self.table.setItem(index, column, item)
        self.detail_button.setEnabled(False)

    def show_selected_detail(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self.show_detail(rows[0].row())

    def show_detail(self, row: int):
        """打开一条变化的详情（不挡住「设置」窗口）。返回弹窗。"""
        item = self.table.item(row, 0)
        if item is None:
            return None
        row_id = item.data(Qt.ItemDataRole.UserRole)
        title = f"情绪的变化 · {item.text()}"
        return open_viewer(self, title, self.service.detail(int(row_id)))

    def _wake_clicked(self) -> None:
        if self._wake is not None:
            self._wake()
        self.refresh()

    def reset(self) -> None:
        answer = QMessageBox.question(
            self, "让她回到平静",
            "心情和无聊回到 0，精力回到这个时间的正常值。会记一行「用户调的」，她下次做决定时看得到。要这样做吗？",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.service.reset()
