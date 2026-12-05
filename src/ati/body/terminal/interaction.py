"""文字窗口上的互动：角色给的选项、她画的图。

同一时间最多开着一个互动。放新的时，旧的自动收回（变灰，不能再点）。
用户点了以后，选中的那项换成用户文字的颜色，其余变灰，窗口里再显示一行「> 选项」，
就像用户把它打出来一样。
"""
from __future__ import annotations

from collections.abc import Callable

from ati.body.base import CHOICES, PICTURE, Interaction, InteractionSurface
from ati.body.picture import MAX_PICTURE_PIXELS, fitted_cell, render_picture
from ati.body.terminal.display import TerminalDisplay

#: 用户点了图之后，窗口里显示的那一行（不是角色说的话，也不是用户打的字，只是表示「点了」）
PICTURE_ECHO = "（点了这张图）"


class TerminalInteraction(InteractionSurface):
    def __init__(self, display: TerminalDisplay, echo: Callable[[str], None]) -> None:
        """echo：用户点了之后，像显示用户输入那样显示一行。"""
        self._display = display
        self._echo = echo
        self._next_id = 1
        self._open: Interaction | None = None

    @property
    def current(self) -> Interaction | None:
        return self._open

    def offer_choices(self, options: list[str]) -> tuple[int, int]:
        replaced = self.withdraw()
        interaction = Interaction(self._take_id(), CHOICES, tuple(options))
        self._display.append_choices(interaction.id, list(options))
        self._open = interaction
        return interaction.id, replaced

    def show_picture(
        self, rows: tuple[str, ...], colors: tuple[str, ...], *, clickable: bool, label: str = ""
    ) -> tuple[int, int, bool]:
        replaced = self.withdraw() if clickable else 0
        interaction = Interaction(self._take_id(), PICTURE, (label,), label)
        image = render_picture(rows, colors, fitted_cell(self._cell_size(), rows, self._max_picture_pixels()))
        self._display.append_picture(interaction.id, image, clickable=clickable, label=label)
        if clickable:
            self._open = interaction
        return interaction.id, replaced, clickable

    def withdraw(self) -> int:
        if self._open is None:
            return 0
        self._display.close_interaction(self._open.id)
        self._open = None
        return 1

    def resolve(self, interaction_id: int, index: int) -> Interaction | None:
        current = self._open
        if current is None or current.id != interaction_id or not 0 <= index < len(current.options):
            return None
        self._open = None
        self._display.close_interaction(interaction_id, index)
        self._echo(current.options[index] if current.kind == CHOICES else PICTURE_ECHO)
        return Interaction(current.id, current.kind, (current.options[index],), current.label)

    def forget(self) -> None:
        """窗口里的字被清空了：开着的互动也跟着没了。"""
        self._open = None

    def _take_id(self) -> int:
        number = self._next_id
        self._next_id += 1
        return number

    def _max_picture_pixels(self) -> int:
        """图的最长边：不超过 MAX_PICTURE_PIXELS，也不超过窗口里能放下的宽度。"""
        room = self._display.viewport().width() - 24
        return max(64, min(MAX_PICTURE_PIXELS, room))

    def _cell_size(self) -> int:
        """一格多大：跟着她现在的字号，大约半个字高。"""
        return max(4, round(self._display.character_font_size * 0.75))
