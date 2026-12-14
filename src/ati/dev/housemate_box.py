"""「人设」页里的「两个人在一起时」（P25）：她俩聊天的上限、旁听时醒不醒、一晚上能被吵醒几次，
碰对方窗口的上限（P26），以及你写的「她眼中的对方」。只有叫了第二个角色出来时才显示。

这是给用户用的工具，角色碰不到这里的任何东西。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from ati.housemate import MAX_KNOWS_CHARS, HousemateSettings, Room, read_knows, save_knows

log = logging.getLogger("ati.dev")

GREY = "#808080"


class HousemateBox(QGroupBox):
    def __init__(
        self,
        room: Room,
        *,
        characters_dir: Path,
        backup_dir: Path,
        pair: Callable[[], tuple[tuple[str, str], tuple[str, str]] | None],
    ) -> None:
        """pair()：((主角色 ID, 名字), (第二个角色 ID, 名字))；没有第二个角色时为 None。"""
        super().__init__("两个人在一起时")
        self._room = room
        self._characters_dir = Path(characters_dir)
        self._backup_dir = backup_dir
        self._pair = pair
        self._shown: tuple[str, str] | None = None

        layout = QVBoxLayout(self)
        intro = QLabel(
            "你在一个窗口里说话，另一个也听得到（输入框旁边的「悄」开着时只有这个窗口的她听到）。"
            "她俩能对对方说话，话打在各自的窗口里，还能撞、挤、贴上对方的窗口（碰一下和说一句一样算一个来回里的一次）。"
            "每次醒来都要调用一次模型，所以有上限。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {GREY};")
        layout.addWidget(intro)

        form = QFormLayout()
        self.rounds_per_chat = QSpinBox()
        self.rounds_per_chat.setRange(1, 50)
        self.rounds_per_chat.setSuffix(" 个来回")
        self.rounds_per_chat.setToolTip("她俩一段最多聊几个来回（每人各说一次算一个）。到了就停，等你说话或者她们下次自己醒来再接着聊。")
        self.rounds_per_day = QSpinBox()
        self.rounds_per_day.setRange(1, 500)
        self.rounds_per_day.setSuffix(" 个来回")
        self.overhear_wake = QCheckBox("你对一个说完、她回完以后，另一个醒一次（自己决定插不插话）")
        self.wakes_per_night = QSpinBox()
        self.wakes_per_night.setRange(0, 20)
        self.wakes_per_night.setSuffix(" 次")
        self.wakes_per_night.setToolTip("一个睡着时，对方对她说话能把她吵醒。你按的暂停、免打扰吵不醒。0 就是吵不醒。")
        form.addRow("一段最多聊", self.rounds_per_chat)
        form.addRow("每天最多聊", self.rounds_per_day)
        form.addRow(self.overhear_wake)
        form.addRow("一晚上最多被对方吵醒", self.wakes_per_night)

        # P26：碰对方的窗口
        def spin(low: int, high: int, suffix: str, tip: str = "") -> QSpinBox:
            box = QSpinBox()
            box.setRange(low, high)
            box.setSuffix(suffix)
            if tip:
                box.setToolTip(tip)
            return box

        self.touches_per_minute = spin(0, 20, " 次", "撞、挤、贴上、拉拽加起来，每人每分钟最多几次。0 就是不让她们碰对方的窗口。")
        self.bump_px = spin(10, 400, " 像素", "撞的力道「中」把对方推开多远；「轻」一半，「重」1.75 倍。")
        self.squeeze_px = spin(10, 600, " 像素", "挤一次最多推开多远。对方被挤到屏幕边上时，剩下的就把她的窗口挤小（不小于最小尺寸）。")
        self.drag_px = spin(10, 1000, " 像素", "拉拽对方的窗口一次最多多远。拉拽还要在「能力」页单独勾上「拉拽对方」，默认不开。")
        self.drag_interval_seconds = spin(5, 3600, " 秒")
        self.chases = spin(0, 10, " 次", "撞、挤、贴过去被对方躲开以后，一段里最多再追几次。对方把窗口收起来就不能追了。")
        form.addRow("每人每分钟最多碰对方", self.touches_per_minute)
        form.addRow("撞一下（中）推开", self.bump_px)
        form.addRow("挤一次最多推开", self.squeeze_px)
        form.addRow("拉拽一次最多", self.drag_px)
        form.addRow("两次拉拽至少隔", self.drag_interval_seconds)
        form.addRow("被躲开以后最多再追", self.chases)
        layout.addLayout(form)
        self.usage = QLabel()
        self.usage.setStyleSheet(f"color: {GREY};")
        layout.addWidget(self.usage)
        self.save_button = QPushButton("保存这些数字")
        self.save_button.clicked.connect(self.save_settings)
        layout.addWidget(self.save_button)

        knows_intro = QLabel(
            "她眼中的对方：你来写，算你给的设定；没写她就只知道对方叫什么。两边可以写得不一样。"
            "她们相处下来记住的事在各自的记忆里，不会改这里。存在 characters/<她>/knows/<对方>.md。"
        )
        knows_intro.setWordWrap(True)
        knows_intro.setStyleSheet(f"color: {GREY};")
        layout.addWidget(knows_intro)
        self.first_label = QLabel()
        self.first_knows = QPlainTextEdit()
        self.second_label = QLabel()
        self.second_knows = QPlainTextEdit()
        for edit in (self.first_knows, self.second_knows):
            edit.setPlaceholderText("例如：两人什么关系、她平时怎么看对方、怎么称呼对方")
            edit.setMaximumHeight(110)
        layout.addWidget(self.first_label)
        layout.addWidget(self.first_knows)
        layout.addWidget(self.second_label)
        layout.addWidget(self.second_knows)
        self.knows_button = QPushButton("保存这两段")
        self.knows_button.clicked.connect(self.save_knows)
        layout.addWidget(self.knows_button)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        room.changed.connect(self._show_usage)
        self.refresh()

    def refresh(self) -> None:
        pair = self._pair()
        if pair is None or self.parentWidget() is not None:  # 还没有父窗口时不能 setVisible(True)：Windows 会给它单独弹一个小窗口，闪一下（1.32.0）
            self.setVisible(pair is not None)
        settings = self._room.settings
        self.rounds_per_chat.setValue(settings.rounds_per_chat)
        self.rounds_per_day.setValue(settings.rounds_per_day)
        self.overhear_wake.setChecked(settings.overhear_wake)
        self.wakes_per_night.setValue(settings.wakes_per_night)
        for name in ("touches_per_minute", "bump_px", "squeeze_px", "drag_px", "drag_interval_seconds", "chases"):
            getattr(self, name).setValue(getattr(settings, name))
        self._show_usage()
        if pair is None:
            self._shown = None
            return
        (first_id, first_name), (second_id, second_name) = pair
        if self._shown != (first_id, second_id):
            self._shown = (first_id, second_id)
            self.first_knows.setPlainText(read_knows(self._characters_dir, first_id, second_id))
            self.second_knows.setPlainText(read_knows(self._characters_dir, second_id, first_id))
            self.status.clear()
        self.first_label.setText(f"{first_name}眼中的{second_name}")
        self.second_label.setText(f"{second_name}眼中的{first_name}")

    @Slot()
    def _show_usage(self) -> None:
        room = self._room
        self.usage.setText(f"今天她俩聊了 {room.rounds_today} 个来回；这一段 {room.segment_rounds} 个。")

    @Slot()
    def save_settings(self) -> None:
        try:
            settings = HousemateSettings(
                rounds_per_chat=self.rounds_per_chat.value(),
                rounds_per_day=self.rounds_per_day.value(),
                overhear_wake=self.overhear_wake.isChecked(),
                wakes_per_night=self.wakes_per_night.value(),
                touches_per_minute=self.touches_per_minute.value(),
                bump_px=self.bump_px.value(),
                squeeze_px=self.squeeze_px.value(),
                drag_px=self.drag_px.value(),
                drag_interval_seconds=self.drag_interval_seconds.value(),
                chases=self.chases.value(),
            )
        except ValidationError as exc:
            self.status.setText(f"没有保存：{exc.errors()[0].get('msg', exc)}")
            return
        self._room.apply(settings)
        self.status.setText("已保存，马上生效。")

    @Slot()
    def save_knows(self) -> None:
        pair = self._pair()
        if pair is None:
            return
        (first_id, _), (second_id, _) = pair
        try:
            for me, other, edit in ((first_id, second_id, self.first_knows), (second_id, first_id, self.second_knows)):
                save_knows(self._characters_dir, me, other, edit.toPlainText(), backup_dir=self._backup_dir)
        except (OSError, ValueError) as exc:
            self.status.setText(f"没有保存：{exc}")
            return
        log.info("用户保存了「她眼中的对方」（%s ↔ %s）", first_id, second_id)
        self.status.setText(f"已保存，下一次她们想事情时就用（每段最多 {MAX_KNOWS_CHARS} 字；原来的复制到了备份文件夹）。")
