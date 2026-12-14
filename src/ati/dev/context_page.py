"""「设置」→「对话长度」（1.12.5）：每次给模型多少对话、老对话压不压成摘要，以及大概花多少 token。

在控制开销的同时保持跨会话的连续性。
做法见 core/history_summary.py。这里的 token 数都是估算（中文大约每字 0.6 个 token），
「最近一次调用」那一行是服务商报的真实数字。
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ati.core.history_summary import history_size
from ati.settings.manager import AgentSection

INTRO = (
    "她每次想事情时，程序把这些交给模型：提示词和人设（固定部分）、更早的交流的摘要、最近几轮的原文、"
    "这一次的事情和想起来的记忆。聊得越久原文越多，每说一句花的 token 就越多。\n"
    "原文攒到「最多几轮」时，最早的一半会在后台压进摘要（用「模型配置」里「记忆」的模型，每压一次调用一次），"
    "原文只留后一半。摘要存在记忆里，下次打开接着用，所以关掉程序再打开也接得上。\n"
    "原文是一批一批挪的，两次之间交给模型的开头不变，DeepSeek 这类服务的缓存能命中，命中的部分便宜很多。"
)

REFRESH_MS = 5000


def estimate_tokens(text_or_chars: str | int, *, cjk_share: float | None = None) -> int:
    """大概多少 token：中文（和全角标点）每字约 0.6，其他字符约 0.3。只是估算。"""
    if isinstance(text_or_chars, int):
        return int(text_or_chars * (0.6 if cjk_share is None else 0.3 + 0.3 * cjk_share))
    cjk = sum(1 for ch in text_or_chars if ord(ch) >= 0x2E80)
    return int(cjk * 0.6 + (len(text_or_chars) - cjk) * 0.3)


class ContextPage(QWidget):
    def __init__(
        self,
        *,
        settings: Callable[[], AgentSection],
        defaults: AgentSection,
        save: Callable[[AgentSection], str | None],
        history,
        builder,
        conversation,
    ) -> None:
        super().__init__()
        self._settings = settings
        self._defaults = defaults
        self._save = save
        self._history = history
        self._builder = builder
        self._conversation = conversation

        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        group = QGroupBox("给她多少对话")
        form = QFormLayout(group)
        self.turns_box = QSpinBox()
        self.turns_box.setRange(2, 200)
        self.turns_box.setToolTip("原文攒到这么多轮时，最早的一半压进摘要。平时给的是一半到这么多轮之间。")
        form.addRow("原文最多几轮", self.turns_box)
        self.chars_box = QSpinBox()
        self.chars_box.setRange(1000, 400_000)
        self.chars_box.setSingleStep(1000)
        self.chars_box.setToolTip("原文的字数快到这里时也会提前压一批。")
        form.addRow("原文最多多少字", self.chars_box)
        self.summary_check = QCheckBox("挪出去的老对话压成摘要（关掉就直接不给，和以前一样）")
        form.addRow(self.summary_check)
        self.summary_chars_box = QSpinBox()
        self.summary_chars_box.setRange(200, 6000)
        self.summary_chars_box.setSingleStep(100)
        form.addRow("摘要最多多少字", self.summary_chars_box)
        buttons = QHBoxLayout()
        self.save_button = QPushButton("保存")
        self.save_button.clicked.connect(self.save)
        self.reset_button = QPushButton("恢复 app.toml 里的设置")
        self.reset_button.clicked.connect(self.reset)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.reset_button)
        buttons.addStretch(1)
        form.addRow(buttons)
        for box in (self.turns_box, self.chars_box, self.summary_chars_box):
            box.valueChanged.connect(self.refresh)
        self.summary_check.toggled.connect(self.refresh)
        layout.addWidget(group)

        cost = QGroupBox("大概花多少")
        cost_layout = QVBoxLayout(cost)
        self.cost_label = QLabel()
        self.cost_label.setWordWrap(True)
        cost_layout.addWidget(self.cost_label)
        layout.addWidget(cost)

        summary_group = QGroupBox("现在的摘要")
        summary_layout = QVBoxLayout(summary_group)
        self.summary_state = QLabel()
        self.summary_state.setWordWrap(True)
        summary_layout.addWidget(self.summary_state)
        self.summary_view = QPlainTextEdit()
        self.summary_view.setReadOnly(True)
        self.summary_view.setMaximumHeight(160)
        summary_layout.addWidget(self.summary_view)
        clear_row = QHBoxLayout()
        self.clear_button = QPushButton("清掉摘要")
        self.clear_button.clicked.connect(self.clear_summary)
        clear_row.addWidget(self.clear_button)
        clear_row.addStretch(1)
        summary_layout.addLayout(clear_row)
        layout.addWidget(summary_group, 1)

        self.load(settings())
        history.changed.connect(lambda _text: self.refresh() if self.isVisible() else None)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    # ---- 设置 ----

    def load(self, section: AgentSection) -> None:
        fields = (self.turns_box, self.chars_box, self.summary_check, self.summary_chars_box)
        for field in fields:
            field.blockSignals(True)  # 填一个数就会算一遍花费：都填好了再算一次
        self.turns_box.setValue(section.max_history_turns)
        self.chars_box.setValue(section.max_history_chars)
        self.summary_check.setChecked(section.summarize_history)
        self.summary_chars_box.setValue(section.max_summary_chars)
        for field in fields:
            field.blockSignals(False)
        self.refresh()

    def chosen(self) -> AgentSection:
        return self._settings().model_copy(update={
            "max_history_turns": self.turns_box.value(),
            "max_history_chars": self.chars_box.value(),
            "summarize_history": self.summary_check.isChecked(),
            "max_summary_chars": self.summary_chars_box.value(),
        })

    def save(self) -> None:
        problem = self._save(self.chosen())
        if problem:
            QMessageBox.warning(self, "对话长度", problem)
        self.refresh()

    def reset(self) -> None:
        self.load(self._settings().model_copy(update={
            key: getattr(self._defaults, key)
            for key in ("max_history_turns", "max_history_chars", "summarize_history", "max_summary_chars")
        }))

    def clear_summary(self) -> None:
        answer = QMessageBox.question(
            self, "清掉摘要", "清掉之后，她就不记得摘要里那些更早的交流了（长期记忆不受影响）。清掉吗？"
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._history.clear()
            self.refresh()

    # ---- 显示 ----

    def cost_text(self) -> str:
        chosen = self.chosen()
        finished = self._conversation.finished_turns()
        talked = [turn for turn in finished if turn.decision is not None]
        sizes = [history_size(turn) for turn in talked[-40:]]
        per_turn = sum(sizes) // len(sizes) if sizes else 600
        low_turns = max(1, (chosen.max_history_turns + 1) // 2)
        high_turns = chosen.max_history_turns
        low = min(low_turns * per_turn, chosen.max_history_chars)
        high = min(high_turns * per_turn, chosen.max_history_chars)
        fixed = estimate_tokens(self._builder.build_system())
        summary = estimate_tokens(self._history.text) if chosen.summarize_history else 0
        basis = f"按最近 {len(sizes)} 轮的平均长度（每轮约 {per_turn} 字）算" if sizes else "还没有对话，按每轮约 600 字算"
        lines = [
            f"固定部分（提示词、人设、动作说明）：约 {fixed:,} tokens",
            f"摘要：约 {summary:,} tokens" if chosen.summarize_history else "摘要：关着",
            f"近期原文：平时 {low_turns}–{high_turns} 轮，约 {estimate_tokens(low):,}–{estimate_tokens(high):,} tokens（{basis}）",
            "另外每次还有这一次的事情、想起来的记忆和状态，通常一两千 tokens。",
        ]
        last = next((turn for turn in reversed(finished) if turn.prompt_tokens > 0), None)
        if last is not None:
            share = f"，{last.cached_tokens * 100 // last.prompt_tokens}%" if last.cached_tokens else ""
            lines.append(
                f"最近一次真实调用（第 {last.number} 轮，服务商报的）：输入 {last.prompt_tokens:,} tokens"
                f"（缓存命中 {last.cached_tokens:,}{share}），输出 {last.completion_tokens:,}"
            )
        return "\n".join(lines)

    def refresh(self) -> None:
        self.cost_label.setText(self.cost_text())
        history = self._history
        finished = self._conversation.finished_turns()
        visible = [turn for turn in finished if turn.number > history.cut]
        state = [f"现在给她的原文：{len(visible)} 轮" + (f"（第 {history.cut} 轮以前的不再给原文）" if history.cut else "")]
        state.append(f"摘要 {len(history.text)} 字" if history.text else "还没有摘要")
        if history.busy:
            state.append("正在压一批")
        if history.last_result:
            state.append(f"最近一次：{history.last_result}")
        self.summary_state.setText("；".join(state))
        if self.summary_view.toPlainText() != history.text:
            self.summary_view.setPlainText(history.text)
        self.clear_button.setEnabled(bool(history.text))
