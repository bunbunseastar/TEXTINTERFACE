"""「设置」窗口里的「能力」页：开放给角色哪些能力。

- 等级按钮（L0 …… L6）一下子设成某一级；也可以逐项勾选。
- 改动立刻生效，不用重启，保存在 <数据目录>/capabilities.json。
- config/permissions.toml 是上限：那里没有允许的动作，这里勾了也用不了，显示为灰色。
- 程序更新后多了新的动作、而 permissions.toml 里还没有提到它们时，页面上会出现「允许新动作」：
  用户点了（并确认）才把它们写进 permissions.toml，改之前先备份。
- 开放新能力时，程序会把这项能力的说明和限制如实告诉角色；收回时也会告诉她。

这是给用户用的工具，角色碰不到这里的任何东西。
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from PySide6.QtCore import Slot
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QMessageBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ati.core.capabilities import CAPABILITY_NAMES, LEVELS, CapabilityManager, describe_level
from ati.dev.text_viewer import view_button

UNAVAILABLE_TIP = "config/permissions.toml 没有允许这个动作，或者这项功能这次没有启用（例如长期记忆关了），勾选了她也用不了。"
LEVEL_LABELS = {level.key: f"{level.key} {level.name}" for level in LEVELS}


def capability_label(name: str) -> str:
    return f"{CAPABILITY_NAMES.get(name, name)}（{name}）"


def format_history_item(item: dict) -> str:
    try:
        at = dt.datetime.fromtimestamp(float(item.get("at", 0))).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        at = "?"
    parts = []
    granted = [capability_label(name) for name in item.get("granted") or []]
    revoked = [capability_label(name) for name in item.get("revoked") or []]
    if granted:
        parts.append("开放 " + "、".join(granted))
    if revoked:
        parts.append("收回 " + "、".join(revoked))
    return f"{at}  " + "；".join(parts or ["（没有变化）"])


class CapabilityPage(QWidget):
    def __init__(
        self,
        capabilities: CapabilityManager,
        *,
        available: Callable[[str], bool],
        missing: Callable[[], list[str]] | None = None,
        allow_missing: Callable[[], str] | None = None,
        confirm: Callable[[str], bool] | None = None,
    ) -> None:
        """available：这项能力在 permissions.toml 的上限之内、这次运行里真的能用。
        missing：permissions.toml 完全没有提到的新动作；allow_missing：把它们写进去，返回给用户看的结果。
        confirm：问用户一次（测试时可以替换）。"""
        super().__init__()
        self._capabilities = capabilities
        self._available = available
        self._missing = missing
        self._allow_missing = allow_missing
        self._confirm = confirm or self._ask

        layout = QVBoxLayout(self)
        intro = QLabel(
            "这里决定开放给她哪些能力。改动立刻生效，不用重启。"
            "开放新能力时，程序会把它的用法和限制如实告诉她；之后用不用、怎么用，由她自己决定。"
            "\nconfig/permissions.toml 是上限：那里没有允许的，这里显示为灰色。"
            + (f"\n保存在 {capabilities.path}" if capabilities.path is not None else "")
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        new_row = QHBoxLayout()
        self.missing_label = QLabel()
        self.missing_label.setWordWrap(True)
        self.allow_button = QPushButton("允许新动作")
        self.allow_button.clicked.connect(self.allow_new_actions)
        new_row.addWidget(self.missing_label, 1)
        new_row.addWidget(self.allow_button)
        layout.addLayout(new_row)

        level_row = QHBoxLayout()
        level_row.addWidget(QLabel("设为等级："))
        self.level_buttons: dict[str, QPushButton] = {}
        for level in LEVELS:
            button = QPushButton(LEVEL_LABELS[level.key])
            button.setToolTip(f"{level.description}（包括更低的等级）")
            button.clicked.connect(lambda _checked=False, key=level.key: self.set_level(key))
            level_row.addWidget(button)
            self.level_buttons[level.key] = button
        level_row.addStretch(1)
        layout.addLayout(level_row)

        self.boxes: dict[str, QCheckBox] = {}
        for level in LEVELS:
            group = QGroupBox(f"{LEVEL_LABELS[level.key]}：{level.description}")
            grid = QGridLayout(group)
            for position, name in enumerate(level.capabilities):
                box = QCheckBox(capability_label(name))
                box.toggled.connect(lambda checked, capability=name: self._on_toggled(capability, checked))
                grid.addWidget(box, position // 3, position % 3)
                self.boxes[name] = box
            layout.addWidget(group)

        history_box = QGroupBox("开放和收回的记录")
        history_layout = QVBoxLayout(history_box)
        self.history_view = QPlainTextEdit()
        self.history_view.setReadOnly(True)
        self.history_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        history_layout.addWidget(self.history_view)
        history_row = QHBoxLayout()
        history_row.addStretch(1)
        self.history_view_button = view_button(self, self.history_view, "开放和收回的记录")
        history_row.addWidget(self.history_view_button)
        history_layout.addLayout(history_row)
        layout.addWidget(history_box, 1)

        capabilities.changed.connect(lambda _added, _removed: self.refresh())
        self.refresh()

    # ---- 用户的操作 ----

    @Slot()
    def set_level(self, key: str) -> None:
        self._capabilities.set_level(key)
        self.refresh()

    @Slot()
    def allow_new_actions(self) -> None:
        names = self._missing() if self._missing is not None else []
        if not names or self._allow_missing is None:
            return
        listed = "、".join(capability_label(name) for name in names)
        if not self._confirm(
            f"把这几个新动作写进 permissions.toml，允许她使用？\n\n{listed}\n\n"
            "改之前会先备份原文件。允许之后，还要在下面勾上（或点等级按钮）才算开放给她。"
        ):
            return
        result = self._allow_missing()
        self.missing_label.setText(result)
        self.refresh()

    @staticmethod
    def _ask(text: str) -> bool:
        answer = QMessageBox.question(None, "允许新动作", text)
        return answer == QMessageBox.StandardButton.Yes

    def _on_toggled(self, capability: str, checked: bool) -> None:
        self._capabilities.set_granted(capability, checked)
        self.refresh()

    # ---- 显示 ----

    def refresh(self) -> None:
        granted = set(self._capabilities.granted)
        for name, box in self.boxes.items():
            available = self._available(name)
            box.blockSignals(True)
            box.setChecked(name in granted)
            box.blockSignals(False)
            # 灰色只表示「她用不了」，仍然可以勾选（保存下来，等 permissions.toml 允许了就生效）
            box.setStyleSheet("" if available else "color: gray;")
            box.setToolTip("" if available else UNAVAILABLE_TIP)
        usable = [name for name in self._capabilities.granted if self._available(name)]
        level = describe_level(granted)
        level_text = LEVEL_LABELS.get(level, level)
        self.status_label.setText(
            f"现在：{level_text}，开放了 {len(granted)} 项，其中她真的能用的 {len(usable)} 项。"
        )
        missing = self._missing() if self._missing is not None else []
        self.allow_button.setVisible(bool(missing) and self._allow_missing is not None)
        if missing:
            self.missing_label.setText(
                "permissions.toml 里还没有提到这几个新动作，所以她现在用不了："
                + "、".join(capability_label(name) for name in missing)
            )
        elif not self.missing_label.text().startswith("已经"):
            self.missing_label.setText("")
        self.missing_label.setVisible(bool(self.missing_label.text()))
        history = self._capabilities.history
        self.history_view.setPlainText(
            "\n".join(format_history_item(item) for item in reversed(history)) or "（还没有开放或收回过）"
        )

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt 的命名
        # 「动作测试」页里临时开关的动作会改变「能不能用」，每次看这一页时重新算一遍
        self.refresh()
        super().showEvent(event)
