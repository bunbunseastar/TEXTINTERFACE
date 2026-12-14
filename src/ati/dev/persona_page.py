"""「设置」窗口里的「人设」页：现在用的是哪个人设、她叫什么、怎么称呼你；换一个人设，或者从模板新建一个。

- 名字和称呼存在 characters/<人设>/persona.toml，保存后下一次请求就用（改之前的旧文件复制到备份目录）。
- 换人设记在 <数据目录>/persona.json，重新启动后生效。每个人设的记忆分开保存。
- 人设的大段文字（核心人格、经历、资料库）在「提示词」页里写。

这是给用户用的工具，角色碰不到这里的任何东西。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ati.core.character import CharacterError, PersonaInfo, list_characters, read_persona
from ati.settings.personas import PersonaChoiceStore, create_persona, save_persona

log = logging.getLogger("ati.dev")

GREY = "#808080"
PRONOUNS = ("她", "他", "它")


def _open_folder(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class PersonaPage(QWidget):
    def __init__(
        self,
        *,
        characters_dir: Path,
        data_dir: Path,
        current: str,
        backup_dir: Path,
        on_saved: Callable[[], str | None] | None = None,
        open_folder: Callable[[Path], None] = _open_folder,
        first_run: bool = False,
        companions=None,
        only_naming: bool = False,
    ) -> None:
        """current：这次运行用的人设。on_saved：名字和称呼保存后让程序重新读取提示词；返回出错说明。
        companions：第二个角色（P24，ati.companion.CompanionHost）；有它时列表下面多「让她也来」「让她回去」。
        only_naming：第二个角色自己的「设置」里用：只改她的名字和称呼，不列所有人设。"""
        super().__init__()
        self._companions = companions
        self._characters_dir = Path(characters_dir)
        self._choices = PersonaChoiceStore(data_dir)
        self.current = current
        self._backup_dir = backup_dir
        self._on_saved = on_saved
        self._open_folder = open_folder

        layout = QVBoxLayout(self)
        intro = QLabel(
            "人设就是她是谁：名字、怎么称呼你、核心人格、经历和资料。"
            "说话像真人、怎么用这个窗口这些通用的规则是程序内置的，不用写进人设。"
            "核心人格、经历、资料库这些大段文字在「提示词」页里写。"
            + ("<br>这里只改她自己的名字和称呼；叫谁来、让她回去、换人设在主角色的「设置」→「人设」里。" if only_naming else "")
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {GREY};")
        layout.addWidget(intro)
        if first_run:
            welcome = QLabel(
                "<b>第一次使用：</b>现在用的是程序自带的示例人设「小满」。"
                "可以在下面改名字和称呼，在「提示词」页里把核心人格改成你的角色；"
                "也可以「新建人设」从空白模板开始。"
            )
            welcome.setWordWrap(True)
            layout.addWidget(welcome)

        # ---- 现在这个人设的名字和称呼 ----
        self.current_label = QLabel()
        self.current_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.current_label)

        naming = QGroupBox("名字和称呼")
        form = QFormLayout(naming)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：小满")
        self.pronoun_edit = QComboBox()
        self.pronoun_edit.setEditable(True)
        self.pronoun_edit.addItems(PRONOUNS)
        self.user_name_edit = QLineEdit()
        self.user_name_edit.setPlaceholderText("例如：你的名字或昵称（别写「你」）")
        self.self_name_edit = QLineEdit()
        self.self_name_edit.setPlaceholderText("我")
        form.addRow("她叫什么", self.name_edit)
        form.addRow("代词", self.pronoun_edit)
        form.addRow("她怎么称呼你", self.user_name_edit)
        form.addRow("记忆里她自称", self.self_name_edit)
        self.save_button = QPushButton("保存名字和称呼")
        self.save_button.clicked.connect(self.save_naming)
        form.addRow(self.save_button)
        layout.addWidget(naming)

        # ---- 所有人设 ----
        personas = QGroupBox("所有人设")
        box = QVBoxLayout(personas)
        self.list = QListWidget()
        box.addWidget(self.list)
        row = QHBoxLayout()
        self.use_button = QPushButton("用这个人设")
        self.use_button.setToolTip("重新启动后换成选中的人设。每个人设的记忆分开保存。")
        self.use_button.clicked.connect(self.use_selected)
        self.folder_button = QPushButton("打开人设文件夹")
        self.folder_button.clicked.connect(lambda: self._open_folder(self._characters_dir))
        row.addWidget(self.use_button)
        row.addStretch(1)
        row.addWidget(self.folder_button)
        box.addLayout(row)

        # ---- 第二个角色（P24） ----
        self.call_button = QPushButton("让她也来")
        self.call_button.setToolTip("选中的人设另开一个窗口，和现在的角色同时住着。记忆、能力、作息各是各的。")
        self.call_button.clicked.connect(self.call_selected)
        self.send_back_button = QPushButton("让她回去")
        self.send_back_button.setToolTip("关掉第二个角色的窗口，回到只有一个角色。她的记忆和设置都留着。")
        self.send_back_button.clicked.connect(self.send_back)
        self.companion_label = QLabel()
        self.companion_label.setWordWrap(True)
        self.companion_label.setStyleSheet(f"color: {GREY};")
        companion_row = QHBoxLayout()
        companion_row.addWidget(self.call_button)
        companion_row.addWidget(self.send_back_button)
        companion_row.addStretch(1)
        box.addLayout(companion_row)
        box.addWidget(self.companion_label)
        for widget in (self.call_button, self.send_back_button, self.companion_label):
            widget.setVisible(companions is not None)
        if companions is not None:
            companions.changed.connect(self.refresh)

        new_row = QHBoxLayout()
        self.new_name = QLineEdit()
        self.new_name.setPlaceholderText("新人设的名字，例如：阿檀")
        self.new_id = QLineEdit()
        self.new_id.setPlaceholderText("文件夹名（英文），例如：atan")
        self.new_button = QPushButton("新建人设")
        self.new_button.clicked.connect(self.create_new)
        new_row.addWidget(self.new_name, 2)
        new_row.addWidget(self.new_id, 2)
        new_row.addWidget(self.new_button)
        box.addLayout(new_row)
        layout.addWidget(personas)
        # 第二个角色自己的「设置」里不列所有人设
        personas.setVisible(not only_naming)

        # ---- 两个人在一起时（P25）：叫了第二个角色出来才显示 ----
        self.housemate_box = None
        if companions is not None and not only_naming and getattr(companions, "room", None) is not None:
            from ati.dev.housemate_box import HousemateBox

            self.housemate_box = HousemateBox(
                companions.room, characters_dir=self._characters_dir, backup_dir=backup_dir, pair=self._pair
            )
            layout.addWidget(self.housemate_box)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch(1)

        self.list.currentRowChanged.connect(lambda _row: self._update_buttons())
        self.refresh()

    # ---- 显示 ----

    def _persona_of(self, character_id: str) -> PersonaInfo | None:
        try:
            return read_persona(self._characters_dir / character_id / "persona.toml")
        except CharacterError as exc:
            log.warning("%s", exc)
            return None

    def chosen(self) -> str:
        """下次启动会用的人设。"""
        return self._choices.load() or self.current

    def refresh(self) -> None:
        info = self._persona_of(self.current) or PersonaInfo()
        self.name_edit.setText(info.name or "")
        self.pronoun_edit.setCurrentText(info.pronoun or "她")
        self.user_name_edit.setText(info.user_name or "")
        self.self_name_edit.setText(info.self_name or "")

        chosen = self.chosen()
        text = f"现在用的人设：<b>{info.name or self.current}</b>（{self.current}）"
        if chosen != self.current:
            text += f"<br><span style='color:{GREY}'>重新启动后换成「{chosen}」。</span>"
        self.current_label.setText(text)

        self.list.clear()
        for character_id in list_characters(self._characters_dir):
            persona = self._persona_of(character_id)
            name = persona.name if persona and persona.name else character_id
            marks = []
            if character_id == self.current:
                marks.append("正在用")
            if character_id == chosen and chosen != self.current:
                marks.append("重新启动后用")
            if character_id == self._companion():
                marks.append("也在")
            item = QListWidgetItem(f"{name}（{character_id}）" + (f"  —— {'，'.join(marks)}" if marks else ""))
            item.setData(Qt.ItemDataRole.UserRole, character_id)
            self.list.addItem(item)
        self._update_buttons()
        if getattr(self, "housemate_box", None) is not None:
            self.housemate_box.refresh()

    def _selected(self) -> str | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _name_of(self, character_id: str) -> str:
        persona = self._persona_of(character_id)
        return persona.name if persona and persona.name else character_id

    def _pair(self) -> tuple[tuple[str, str], tuple[str, str]] | None:
        companion = self._companion()
        if companion is None:
            return None
        return (self.current, self._name_of(self.current)), (companion, self._name_of(companion))

    def _companion(self) -> str | None:
        return self._companions.character_id if self._companions is not None else None

    def _update_buttons(self) -> None:
        selected = self._selected()
        self.use_button.setEnabled(selected is not None and selected != self.chosen())
        if self._companions is not None:
            companion = self._companion()
            self.call_button.setEnabled(selected is not None and selected not in (self.current, companion))
            self.send_back_button.setEnabled(companion is not None)
            if companion is None:
                self.companion_label.setText("选中另一个人设，点「让她也来」。以后主角色想见她时，也能自己叫她来。")
            else:
                persona = self._persona_of(companion)
                name = persona.name if persona and persona.name else companion
                self.companion_label.setText(
                    f"「{name}」也在。她的设置在托盘菜单「{name}」→「设置」里。你关掉她的窗口或让她回去后，主角色最多能再叫她回来一次。"
                )

    # ---- 操作 ----

    @Slot()
    def save_naming(self) -> None:
        values = {
            "name": self.name_edit.text().strip() or None,
            "pronoun": self.pronoun_edit.currentText().strip() or None,
            "user_name": self.user_name_edit.text().strip() or None,
            "self_name": self.self_name_edit.text().strip() or None,
        }
        try:
            # 只改称呼，保留同一份卡上用户设的成长种类。
            current = read_persona(self._characters_dir / self.current / "persona.toml")
            saved = current.model_dump(exclude_unset=True) if current is not None else {}
            info = PersonaInfo.model_validate({**saved, **values})
        except CharacterError as exc:
            self.status.setText(f"没有保存：{exc}")
            return
        except ValidationError as exc:
            self.status.setText(f"没有保存：{'；'.join(error['msg'] for error in exc.errors())}")
            return
        directory = self._characters_dir / self.current
        try:
            backup = save_persona(directory, info, backup_dir=self._backup_dir)
        except OSError as exc:
            self.status.setText(f"没有保存：{exc}")
            return
        log.info("用户在「人设」页保存了 %s 的名字和称呼（旧文件备份在 %s）", self.current, backup)
        problem = self._on_saved() if self._on_saved is not None else None
        self.refresh()
        if problem:
            self.status.setText(f"已保存，但程序没能使用：{problem}")
        else:
            self.status.setText("已保存，下一次请求开始使用。" + (f"旧文件备份在 {backup}。" if backup else ""))

    @Slot()
    def use_selected(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        try:
            self._choices.save(selected)
        except (OSError, ValueError) as exc:
            self.status.setText(f"没有换：{exc}")
            return
        log.info("用户在「人设」页选了人设 %s（重新启动后生效）", selected)
        self.refresh()
        if selected == self.current:
            self.status.setText("还是用现在这个人设。")
        else:
            self.status.setText(f"已选好。退出程序再打开，就换成「{selected}」。她的记忆和现在这个人设的分开保存。")

    @Slot()
    def call_selected(self) -> None:
        selected = self._selected()
        if selected is None or self._companions is None:
            return
        problem = self._companions.call(selected)
        self.refresh()
        if problem:
            self.status.setText(f"没有叫来：{problem}")
        else:
            log.info("用户在「人设」页让 %s 也来", selected)
            self.status.setText("她来了：另开了一个窗口。下次启动她还在。")

    @Slot()
    def send_back(self) -> None:
        if self._companions is None:
            return
        self._companions.send_back()
        self.refresh()
        self.status.setText("她回去了。她的记忆和设置都留着，下次再叫她来接着用。")

    @Slot()
    def create_new(self) -> None:
        name = self.new_name.text().strip()
        character_id = self.new_id.text().strip()
        try:
            directory = create_persona(self._characters_dir, character_id, name)
        except (OSError, ValueError) as exc:
            self.status.setText(f"没有新建：{exc}")
            return
        log.info("用户在「人设」页新建了人设 %s（%s）", character_id, directory)
        self.new_name.clear()
        self.new_id.clear()
        self.refresh()
        for row in range(self.list.count()):
            if self.list.item(row).data(Qt.ItemDataRole.UserRole) == character_id:
                self.list.setCurrentRow(row)
        self.status.setText(
            f"已新建「{name}」（{directory}）。点「用这个人设」再重新启动，然后在「提示词」页里写她的核心人格。"
        )
