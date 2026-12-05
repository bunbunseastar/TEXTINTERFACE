"""「设置」窗口里的「提示词」页：查看和修改发给模型的每一部分提示词。

左边按请求里的顺序列出各部分，灰字是它对应的文件。右边可以直接修改，点「保存」写回文件，
下一次请求就开始使用（不需要重新启动）。保存之前，旧的内容会复制一份到
<数据目录>/backups/prompts/，改坏了可以从那里找回来。

程序生成的部分（动作协议、载体的实际情况）只能看，不能在这里改：它们描述的是程序真实的能力，
随代码一起变化。

内置的提示词（说话和行动的规则、决策提示词、记忆整理、经验总结）没改过时显示程序自带的内容；
改了保存，就在数据文件夹的 prompts/ 里存一份同名文件，以后用这一份（程序更新也不会动它）。
「恢复内置」把这份文件挪进备份目录，回到程序自带的内容。

这是给用户用的工具，角色碰不到这里的任何东西。
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

log = logging.getLogger("ati.dev")

GREY = "#808080"


@dataclass(frozen=True)
class PromptPart:
    #: 显示的名称
    title: str
    #: 一句话说明它在什么时候、怎样被使用
    description: str
    #: 对应的文件；程序生成的部分为 None
    path: Path | None = None
    #: 灰字显示的位置（相对项目目录）
    label: str = ""
    #: 不能是空的（空了程序无法启动）
    required: bool = False
    #: 程序生成的部分：返回当前的内容
    generated: Callable[[], str] | None = None
    #: 内置提示词的原文：path 那个文件不存在时显示和使用它
    builtin: str | None = None

    @property
    def editable(self) -> bool:
        return self.path is not None

    @property
    def overridden(self) -> bool:
        """内置的提示词被用户改过（数据文件夹里有自己的一份）。"""
        return self.builtin is not None and self.path is not None and self.path.is_file()

    @property
    def location(self) -> str:
        """灰字显示的来源。"""
        if self.builtin is not None:
            return f"已改：{self.label}" if self.overridden else "内置（没改过）"
        return self.label or ("程序生成" if self.generated else "")


def read_part(part: PromptPart) -> str:
    if part.generated is not None:
        return part.generated()
    assert part.path is not None
    if not part.path.is_file():
        return part.builtin or ""
    return part.path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")


def _backup_file(path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / f"{path.stem}-{stamp}{path.suffix}"
    counter = 1
    while backup.exists():
        counter += 1
        backup = backup_dir / f"{path.stem}-{stamp}-{counter}{path.suffix}"
    backup.write_bytes(path.read_bytes())
    return backup


def restore_builtin(part: PromptPart, backup_dir: Path) -> Path | None:
    """删掉用户改过的那份（先复制到备份目录），回到内置的。返回备份的路径（本来就没改过时为 None）。"""
    assert part.builtin is not None and part.path is not None
    if not part.path.is_file():
        return None
    backup = _backup_file(part.path, backup_dir)
    part.path.unlink()
    return backup


def save_part(part: PromptPart, text: str, backup_dir: Path) -> Path | None:
    """把 text 写进 part 对应的文件。原来的内容先复制到 backup_dir。返回备份的路径（原来没有文件时为 None）。"""
    assert part.path is not None
    if part.builtin is not None and not text.strip():
        raise ValueError(f"「{part.title}」不能是空的。想用程序自带的，点「恢复内置」。")
    if part.required and not text.strip():
        raise ValueError(f"「{part.title}」不能是空的，否则程序无法启动。")
    backup = None
    if part.path.is_file():
        backup = _backup_file(part.path, backup_dir)
    part.path.parent.mkdir(parents=True, exist_ok=True)
    temporary = part.path.with_name(part.path.name + ".saving")
    temporary.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8", newline="\n")
    os.replace(temporary, part.path)
    return backup


class PromptsPage(QWidget):
    def __init__(
        self,
        parts: list[PromptPart],
        *,
        backup_dir: Path,
        on_saved: Callable[[], str | None] | None = None,
    ) -> None:
        """on_saved：保存之后让程序重新读取提示词；返回出错说明，没有问题时返回 None。"""
        super().__init__()
        self.parts = parts
        self._backup_dir = backup_dir
        self._on_saved = on_saved
        #: 还没保存的修改：序号 → 文字
        self._drafts: dict[int, str] = {}
        self._current = -1
        self._loading = False

        self.list = QListWidget()
        self.list.setMinimumWidth(190)
        self._labels: list[QLabel] = []
        for part in parts:
            item = QListWidgetItem()
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setContentsMargins(6, 4, 6, 4)
            self._labels.append(label)
            self.list.addItem(item)
            self.list.setItemWidget(item, label)
        self._refresh_labels()

        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.RichText)
        self.title.setWordWrap(True)
        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.editor.textChanged.connect(self._on_text_changed)
        self.count = QLabel()
        self.count.setStyleSheet(f"color: {GREY};")
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.save_button = QPushButton("保存")
        self.save_button.clicked.connect(self.save_current)
        self.revert_button = QPushButton("撤销修改")
        self.revert_button.clicked.connect(self.revert_current)
        self.restore_button = QPushButton("恢复内置")
        self.restore_button.setToolTip("不用自己改过的这份了，回到程序自带的（改过的那份会放进备份目录）")
        self.restore_button.clicked.connect(self.restore_current)

        buttons = QHBoxLayout()
        buttons.addWidget(self.count)
        buttons.addStretch(1)
        buttons.addWidget(self.restore_button)
        buttons.addWidget(self.revert_button)
        buttons.addWidget(self.save_button)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(self.title)
        right_layout.addWidget(self.editor, 1)
        right_layout.addLayout(buttons)
        right_layout.addWidget(self.status)

        splitter = QSplitter()
        splitter.addWidget(self.list)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        layout = QVBoxLayout(self)
        note = QLabel(
            "发给模型的提示词，按请求里的顺序排列。灰字是对应的文件。保存后下一次请求就开始使用；"
            "保存前的旧内容会复制到备份目录。标着「内置」的是程序自带的通用部分，改了就用你的版本，"
            "随时可以「恢复内置」；里面的 {name}、{user_name}、{pronoun} 会换成「人设」页里写的名字和称呼。"
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {GREY};")
        layout.addWidget(note)
        layout.addWidget(splitter, 1)

        self.list.currentRowChanged.connect(self._show)
        if parts:
            self.list.setCurrentRow(0)

    # ---- 显示 ----

    def _refresh_labels(self) -> None:
        for index, (part, label) in enumerate(zip(self.parts, self._labels)):
            mark = " *" if index in self._drafts else ""
            where = part.location
            label.setText(f"{part.title}{mark}<br><span style='color:{GREY}; font-size:small'>{where}</span>")
            item = self.list.item(index)
            item.setSizeHint(label.sizeHint())

    @Slot(int)
    def _show(self, index: int) -> None:
        if not 0 <= index < len(self.parts):
            return
        self._current = index
        part = self.parts[index]
        where = part.location or "程序生成"
        suffix = "" if part.editable else "（程序生成，这里只能查看）"
        self.title.setText(
            f"<b>{part.title}</b>{suffix}<br><span style='color:{GREY}'>{where}</span>"
            f"<br><span style='color:{GREY}'>{part.description}</span>"
        )
        self._loading = True
        self.editor.setPlainText(self._drafts.get(index, read_part(part)))
        self._loading = False
        self.editor.setReadOnly(not part.editable)
        self.status.clear()
        self._update_buttons()

    def _update_buttons(self) -> None:
        part = self.parts[self._current] if self._current >= 0 else None
        modified = self._current in self._drafts
        self.save_button.setEnabled(bool(part and part.editable and modified))
        self.revert_button.setEnabled(modified)
        self.restore_button.setVisible(bool(part and part.builtin is not None))
        self.restore_button.setEnabled(bool(part and part.overridden))
        self.count.setText(f"{len(self.editor.toPlainText())} 字")

    @Slot()
    def _on_text_changed(self) -> None:
        if self._loading or self._current < 0:
            return
        part = self.parts[self._current]
        if not part.editable:
            return
        text = self.editor.toPlainText()
        if text == read_part(part):
            self._drafts.pop(self._current, None)
        else:
            self._drafts[self._current] = text
        self._refresh_labels()
        self._update_buttons()

    # ---- 操作 ----

    def has_unsaved_changes(self) -> bool:
        return bool(self._drafts)

    @Slot()
    def save_current(self) -> None:
        index = self._current
        if index not in self._drafts:
            return
        part = self.parts[index]
        try:
            backup = save_part(part, self._drafts[index], self._backup_dir)
        except (ValueError, OSError) as exc:
            self.status.setText(f"没有保存：{exc}")
            return
        del self._drafts[index]
        log.info("用户在「设置」窗口里修改了提示词：%s（旧内容备份在 %s）", part.label, backup)
        problem = self._on_saved() if self._on_saved is not None else None
        if problem:
            self.status.setText(f"已保存，但程序没能使用新的内容：{problem}")
        else:
            backup_note = f"旧内容备份在 {backup}。" if backup else ""
            self.status.setText(f"已保存，下一次请求开始使用。{backup_note}")
        self._refresh_labels()
        self._update_buttons()

    @Slot()
    def revert_current(self) -> None:
        self._drafts.pop(self._current, None)
        self._refresh_labels()
        self._show(self._current)
        self.status.setText("已撤销没有保存的修改。")

    @Slot()
    def restore_current(self) -> None:
        index = self._current
        if index < 0:
            return
        part = self.parts[index]
        if not part.overridden:
            return
        try:
            backup = restore_builtin(part, self._backup_dir)
        except OSError as exc:
            self.status.setText(f"没有恢复：{exc}")
            return
        self._drafts.pop(index, None)
        log.info("用户在「设置」窗口里把提示词恢复成内置的：%s（改过的那份备份在 %s）", part.title, backup)
        problem = self._on_saved() if self._on_saved is not None else None
        self._refresh_labels()
        self._show(index)
        if problem:
            self.status.setText(f"已恢复内置，但程序没能使用：{problem}")
        else:
            self.status.setText(f"已恢复成内置的，下一次请求开始使用。改过的那份备份在 {backup}。")
