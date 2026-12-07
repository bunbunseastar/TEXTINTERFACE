"""TerminalBody：以桌面文字窗口作为角色的身体。

把窗口、显示区、输入框和逐字输出引擎组合起来，对外只暴露 Body 接口。
"""
from __future__ import annotations

from PySide6.QtGui import QIcon

from ati.body.base import Body, BodySignals, BodyState, InteractionSurface, WindowController
from ati.body.picture import MAX_PICTURE_PIXELS, history_picture
from ati.body.terminal.display import CHARACTER, NOTICE, USER
from ati.body.terminal.interaction import TerminalInteraction
from ati.body.terminal.typing_engine import TypingEngine
from ati.body.terminal.window import TerminalWindow
from ati.body.terminal.window_controller import TerminalWindowController
from ati.settings.manager import AppConfig

USER_PREFIX = "> "
USER_CONTINUATION = "  "
#: 放回窗口的聊天记录结束的地方（程序提示，不是角色的话）
HISTORY_END_NOTICE = "[以上是之前的聊天记录，最后一条在 {ended}]"
#: 以前她说到一半被取消的话
HISTORY_CUT_MARK = " [没说完]"


def format_user_echo(text: str) -> str:
    """用户输入在显示区里的样子：首行以 "> " 开头，续行缩进对齐。"""
    lines = text.split("\n")
    return "\n".join(
        (USER_PREFIX if index == 0 else USER_CONTINUATION) + line for index, line in enumerate(lines)
    )


class TerminalBody(Body):
    body_type = "terminal"

    def __init__(self, config: AppConfig, icon: QIcon | None = None) -> None:
        self.signals = BodySignals()
        self.window = TerminalWindow(config.window, config.appearance, icon, motion=config.motion)
        self.engine = TypingEngine(config.typing.chars_per_second, parent=self.window)
        self._controller = TerminalWindowController(self.window, config.window.animation_ms)

        display = self.window.display
        self.engine.job_started.connect(lambda _job_id: display.begin_entry())
        self.engine.text_ready.connect(display.append_text)
        self.engine.job_finished.connect(self.signals.output_finished)
        self.engine.job_cancelled.connect(self.signals.output_cancelled)

        self.window.message_submitted.connect(self._on_user_submitted)
        self.window.input.textChanged.connect(self._on_input_changed)
        self.window.pause_requested.connect(self.set_paused)
        self.window.user_window_event.connect(self.signals.window_event)

        self._interaction = TerminalInteraction(display, self._echo_user)
        display.choice_clicked.connect(self.signals.choice_clicked)

    # ---- Body 接口 ----

    @property
    def window_controller(self) -> WindowController:
        return self._controller

    def describe_feel(self) -> str:
        return self.window.touch.describe_for_model()

    @property
    def interaction(self) -> InteractionSurface:
        return self._interaction

    def type_text(self, text: str, chars_per_second: float | None = None) -> int:
        return self.engine.enqueue(text, chars_per_second)

    def append_text(self, text: str) -> int:
        return self.engine.enqueue(text, instant=True)

    def cancel_output(self, output_id: int | None = None) -> list[int]:
        if output_id is None:
            return self.engine.cancel_all()
        return [output_id] if self.engine.cancel(output_id) else []

    def clear_text(self) -> None:
        self.window.display.clear_all()
        self._interaction.forget()

    def set_font_size(self, size: int) -> None:
        self.window.display.set_character_font_size(size)

    def set_text_color(self, color: str) -> None:
        self.window.display.set_character_color(color)

    def show_asleep(self, asleep: bool) -> None:
        self.window.set_asleep_indicator(asleep)

    def set_paused(self, paused: bool) -> None:
        if paused == self.engine.is_paused:
            return
        if paused:
            self.engine.pause()
        else:
            self.engine.resume()
        self.window.set_paused_indicator(paused)
        self.signals.paused_changed.emit(paused)

    @property
    def is_paused(self) -> bool:
        return self.engine.is_paused

    def observe(self) -> BodyState:
        return BodyState(
            body_type=self.body_type,
            window=self._controller.state(),
            paused=self.engine.is_paused,
            typing=self.engine.is_active and not self.engine.is_paused,
            pending_outputs=self.engine.pending_count,
            font_size=self.window.display.character_font_size,
            text_color=self.window.display.character_color,
        )

    # ---- 文字窗口特有 ----

    def show_notice(self, text: str) -> None:
        """立即显示一条程序提示。提示不是角色说的话，用单独的颜色显示。"""
        self.window.display.append_entry(text, NOTICE)

    def show_history(self, entries: list[tuple[float, str, str, bool]], ended: str) -> None:
        """把以前的聊天记录放回窗口：(时间 time.time(), 谁说的 "user"/"character", 文字, 有没有说完)。
        这些只是给用户看的，不会再交给模型（她的近期记忆由记忆系统另外提供）。
        和平时一样：前后两条隔得久（blank_line_after_seconds），中间空一行。"""
        self.show_chat_history([dict(kind="message", at=at, role=role, text=text, complete=complete)
                                for at, role, text, complete in entries], ended)

    def show_chat_history(self, entries: list[dict], ended: str) -> None:
        """照当时的样子放回只读的记录，不启动互动，也不触发模型。entries 是 MemoryStore.recent_window_history 的写法：
        她的话用当时的字号和颜色（没记下来的用设置里默认的），图按当时的字号画，选项是点过以后的样子
        （chosen：点了第几个）；用户的话有 shown 时显示 shown（点选项、点图时窗口里显示的那句）。
        放完以后她现在的字号和颜色不变。"""
        display = self.window.display
        gap = display.blank_line_after_seconds
        previous: float | None = None
        for index, entry in enumerate(entries, 1):
            kind = entry["kind"]
            if kind not in ("message", "picture", "choices"):
                continue
            at = entry["at"]
            with display.as_before(entry.get("font_size"), entry.get("color")):
                if previous is not None and gap > 0 and at - previous >= gap:
                    display.add_blank_line()
                previous = at
                if kind == "picture":
                    image = history_picture(entry, self._picture_cell(entry.get("font_size")), self._picture_room())
                    if image is None:
                        display.append_entry("[图片记录无法读取]", NOTICE)
                    else:
                        # 历史图片用负编号，避免本次新画的图覆盖同名文档资源。
                        display.append_picture(-index, image, clickable=False, label=entry["label"])
                elif kind == "choices":
                    display.append_closed_choices([str(option) for option in entry["options"]], entry.get("chosen"))
                elif entry["role"] == "user":
                    display.append_entry(format_user_echo(entry.get("shown") or entry["text"]), USER)
                else:
                    display.append_entry(entry["text"], CHARACTER)
                    if not entry["complete"]:
                        display.append_note(HISTORY_CUT_MARK)
        if entries:
            display.append_entry(HISTORY_END_NOTICE.format(ended=ended), NOTICE)
            display.add_blank_line()

    def _picture_cell(self, font_size: object) -> int:
        """图的一格多大：和画的时候一样，跟着她当时的字号。"""
        sized = isinstance(font_size, (int, float)) and not isinstance(font_size, bool) and font_size > 0
        return max(4, round((font_size if sized else self.window.display.default_font_size()) * 0.75))

    def _picture_room(self) -> int:
        """图的最长边：和画的时候一样，不超过 MAX_PICTURE_PIXELS，也不超过窗口里能放下的宽度。"""
        return max(64, min(MAX_PICTURE_PIXELS, self.window.display.viewport().width() - 24))

    def _on_user_submitted(self, text: str) -> None:
        # 用户的输入立即显示，不排在角色尚未输出完的文字后面
        self._echo_user(text)
        self.signals.user_message.emit(text)

    def _on_input_changed(self) -> None:
        # 只告诉别人「还在打字」，不把没发出去的内容交出去
        if self.window.input.toPlainText().strip():
            self.signals.user_typing.emit()

    def _echo_user(self, text: str) -> None:
        self.window.display.append_entry(format_user_echo(text), USER)
