"""「动作测试」页：手动输入 JSON 动作指令，观察窗口的执行结果。

这一页只在开发者模式（命令行参数 --dev-panel）里出现在「设置」窗口中。
它是给用户（开发者）用的工具，不是角色的一部分：
- 「执行」把输入的指令交给动作执行器，和以后模型输出的指令走完全相同的校验、权限和限制；
- 「暂停」「显示主窗口」是用户本人的操作，所以直接生效，不经过动作系统；
- 「允许的动作」勾选框只在本次运行期间有效，不会修改 config/permissions.toml。
  它对应的是 permissions.toml 这一层上限；开放给角色哪些能力在「能力」页里，两边都允许角色才能用。

示例里的文字都是带 [测试] 标记的测试数据，不是角色台词。

接入了角色核心（Agent）时，面板还会在执行记录里显示每一轮模型的原始输出、
被发现的问题和调用失败的原因。这些「内部信息」只出现在这里和日志里，不会出现在角色窗口中。
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ati.actions.executor import ActionExecutor
from ati.actions.schemas import ActionFormatError, ActionResult, parse_action_payload
from ati.body.base import Body, BodyState

ACTION_PAGE_TITLE = "动作测试"
STATE_REFRESH_MS = 250
LOG_MAX_LINES = 2000
#: 执行记录里最多显示多长的模型原始输出
MODEL_OUTPUT_PREVIEW_CHARS = 3000

AGENT_STATE_LABELS = {"idle": "空闲", "thinking": "等待模型返回", "acting": "正在执行动作"}

STATUS_LABELS = {
    "ok": "成功",
    "invalid": "不合法",
    "denied": "被拒绝",
    "cancelled": "已取消",
    "error": "出错",
}


def _action(name: str, **params: Any) -> dict[str, Any]:
    return {"action": name, "params": params}


def build_examples(initial: BodyState) -> list[tuple[str, Any]]:
    """示例指令。initial 是面板打开时窗口的状态，用于「恢复原来的外观」。"""
    window = initial.window
    return [
        ("type_text　逐字输出", _action("type_text", text="[测试] 这是一段逐字输出的测试文字。", speed=30)),
        ("append_text　立即追加", _action("append_text", text="[测试] 这一行是立即出现的。")),
        ("clear_text　清空显示区域", _action("clear_text")),
        ("resize_window　调整窗口大小", _action("resize_window", width=480, height=300)),
        ("move_window　移动窗口", _action("move_window", x=200, y=150)),
        ("set_font_size　改变字号", _action("set_font_size", size=20)),
        ("set_text_color　改变文字颜色", _action("set_text_color", color="#e6c07b")),
        ("set_opacity　改变透明度", _action("set_opacity", opacity=0.6)),
        ("minimize　最小化", _action("minimize")),
        ("restore　恢复", _action("restore")),
        ("hide_window　隐藏窗口", _action("hide_window")),
        ("show_window　显示窗口", _action("show_window")),
        ("wait　等待", _action("wait", seconds=2)),
        ("observe_body　读取窗口状态", _action("observe_body")),
        ("offer_choices　给选项（点一个试试）", _action("offer_choices", options=["[测试] 火锅", "[测试] 面条", "[测试] 随便"])),
        (
            "draw_picture　画一张可以点的小图",
            _action(
                "draw_picture",
                rows=[".11.11.", "1221111", "1111111", ".11111.", "..111..", "...1..."],
                colors=["#e06c75", "#ffffff"],
                clickable=True,
                label="[测试] 一颗心",
            ),
        ),
        ("withdraw_choices　收回选项", _action("withdraw_choices")),
        (
            "连续动作（按顺序执行）",
            [
                _action("clear_text"),
                _action("type_text", text="[测试] 第一步：逐字输出。", speed=40),
                _action("resize_window", width=520, height=320),
                _action("set_font_size", size=22),
                _action("set_text_color", color="#e6c07b"),
                _action("type_text", text="[测试] 第二步：变大、换颜色之后的文字。", speed=40),
                _action("wait", seconds=1),
                _action("set_opacity", opacity=0.7),
                _action("move_window", x=120, y=120),
                _action("observe_body"),
            ],
        ),
        (
            "最小化 → 等 2 秒 → 恢复",
            [_action("minimize"), _action("wait", seconds=2), _action("restore")],
        ),
        (
            "隐藏 → 等 2 秒 → 显示",
            [_action("hide_window"), _action("wait", seconds=2), _action("show_window")],
        ),
        (
            "长时间等待（用来试「取消」和「暂停」）",
            [_action("wait", seconds=30), _action("append_text", text="[测试] 等待结束。")],
        ),
        (
            "恢复原来的外观",
            [
                _action("set_opacity", opacity=1),
                _action("set_font_size", size=initial.font_size),
                _action("set_text_color", color=initial.text_color),
                _action("resize_window", width=window.width, height=window.height),
            ],
        ),
        (
            "超出范围（会被调整到允许的值）",
            [
                _action("resize_window", width=9000, height=9000),
                _action("move_window", x=-5000, y=-5000),
                _action("set_opacity", opacity=0.01),
                _action("set_font_size", size=400),
            ],
        ),
        (
            "非法参数（应当被拒绝）",
            [
                _action("resize_window", width="很宽", height=-5),
                _action("set_text_color", color="绿色"),
                _action("set_opacity", opacity=3),
                {"action": "type_text", "params": {"text": "[测试]", "volume": 11}},
            ],
        ),
        ("未知动作（应当被拒绝）", _action("run_shell", command="dir")),
    ]


def format_result(result: ActionResult) -> str:
    """把一条执行结果整理成一行给人看的文字。"""
    label = STATUS_LABELS.get(result.status, result.status)
    head = f"#{result.batch_id}.{result.index} {result.action or '（无名称）'}"
    if result.ok:
        data = json.dumps(result.data, ensure_ascii=False) if result.data else ""
        return f"{head}  ✔ {label}  {result.duration_ms} ms  {data}".rstrip()
    return f"{head}  ✘ {label} [{result.code}]  {result.message}".rstrip()


def format_state(state: BodyState, executor: ActionExecutor) -> str:
    window = state.window
    if window.visible:
        visibility = "最小化" if window.minimized else "可见"
    else:
        visibility = "已隐藏（用户关闭）" if window.hidden_by_user else "已隐藏"
    return "\n".join(
        [
            f"窗口　位置 ({window.x}, {window.y})　大小 {window.width}×{window.height}"
            f"　不透明度 {window.opacity:g}　{visibility}",
            f"文字　字号 {state.font_size} pt　颜色 {state.text_color}"
            f"　{'正在输出' if state.typing else '没有输出'}　{'已暂停' if state.paused else '未暂停'}",
            f"动作　正在执行：{executor.current_action or '无'}　等待结果：{executor.pending_count} 条"
            f"　最近一分钟已执行：{executor.permissions.recent_action_count()} 条",
        ]
    )


class ActionPage(QWidget):
    def __init__(
        self,
        executor: ActionExecutor,
        body: Body,
        *,
        agent: Any = None,
        describe_backend: Callable[[], str] | None = None,
    ) -> None:
        super().__init__()
        self._executor = executor
        self._body = body
        self._agent = agent
        self._describe_backend = describe_backend
        self._examples = build_examples(body.observe())


        mono = QFont()
        mono.setFamilies(["Cascadia Mono", "Consolas", "Microsoft YaHei UI"])
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(10)

        layout = QVBoxLayout(self)

        # ---- 指令输入 ----
        example_row = QHBoxLayout()
        example_row.addWidget(QLabel("示例："))
        self.example_box = QComboBox()
        for title, _payload in self._examples:
            self.example_box.addItem(title)
        self.example_box.activated.connect(self.load_example)
        example_row.addWidget(self.example_box, 1)
        layout.addLayout(example_row)

        self.editor = QPlainTextEdit()
        self.editor.setFont(mono)
        self.editor.setPlaceholderText('在这里输入 JSON 动作指令，例如 {"action": "observe_body"}')
        self.editor.setTabChangesFocus(True)
        layout.addWidget(self.editor, 3)

        button_row = QHBoxLayout()
        self.run_button = QPushButton("执行（Ctrl+Enter）")
        self.run_button.clicked.connect(self.run_current)
        button_row.addWidget(self.run_button)
        self.cancel_button = QPushButton("取消全部动作")
        self.cancel_button.clicked.connect(self.cancel_all)
        button_row.addWidget(self.cancel_button)
        self.pause_button = QPushButton("暂停")
        self.pause_button.setCheckable(True)
        self.pause_button.setChecked(body.is_paused)
        self.pause_button.clicked.connect(body.set_paused)
        button_row.addWidget(self.pause_button)
        self.show_button = QPushButton("显示主窗口")
        self.show_button.clicked.connect(lambda: body.window_controller.show())
        button_row.addWidget(self.show_button)
        button_row.addStretch(1)
        self.clear_button = QPushButton("清空记录")
        button_row.addWidget(self.clear_button)
        layout.addLayout(button_row)

        # 快捷键只在「动作测试」这一页里有效，在别的页里按 Ctrl+Enter 不会执行动作
        for keys in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self.run_current)

        # ---- 权限 ----
        group = QGroupBox("允许的动作（只在本次运行期间有效，不修改配置文件）")
        grid = QGridLayout(group)
        self.permission_boxes: dict[str, QCheckBox] = {}
        for position, name in enumerate(executor.registry.names()):
            box = QCheckBox(name)
            box.setChecked(executor.permissions.is_configured(name))
            box.toggled.connect(lambda checked, action=name: self._set_permission(action, checked))
            grid.addWidget(box, position // 4, position % 4)
            self.permission_boxes[name] = box
        layout.addWidget(group)

        # ---- 当前状态 ----
        self.state_label = QLabel()
        self.state_label.setFont(mono)
        self.state_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.state_label)

        self.agent_label = QLabel()
        self.agent_label.setFont(mono)
        self.agent_label.setWordWrap(True)
        self.agent_label.setVisible(agent is not None)
        layout.addWidget(self.agent_label)

        # ---- 执行记录 ----
        self.log_view = QPlainTextEdit()
        self.log_view.setFont(mono)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_LINES)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(self.log_view, 4)
        self.clear_button.clicked.connect(self.log_view.clear)

        executor.action_started.connect(self._on_action_started)
        executor.action_finished.connect(self._on_action_finished)
        executor.batch_finished.connect(self._on_batch_finished)
        body.signals.paused_changed.connect(self._on_paused_changed)
        if agent is not None:
            agent.turn_started.connect(self._on_turn_started)
            agent.model_output.connect(self._on_model_output)
            agent.model_failed.connect(self._on_model_failed)
            agent.turn_finished.connect(self._on_turn_finished)
            agent.turn_discarded.connect(self._on_turn_discarded)
            agent.state_changed.connect(lambda _state: self.refresh_state())

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(STATE_REFRESH_MS)
        self._refresh_timer.timeout.connect(self.refresh_state)

        self.load_example(0)
        self.refresh_state()

    # ---- 操作 ----

    @Slot(int)
    def load_example(self, index: int) -> None:
        if 0 <= index < len(self._examples):
            self.example_box.setCurrentIndex(index)
            payload = self._examples[index][1]
            self.editor.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2))

    @Slot()
    def run_current(self) -> int | None:
        """执行输入框里的指令。返回批次编号；指令无法解析时返回 None。"""
        try:
            items = parse_action_payload(self.editor.toPlainText())
        except ActionFormatError as exc:
            self.log(f"✘ 指令无法解析：{exc}")
            return None
        batch_id = self._executor.submit(items)
        self.log(f"—— 提交第 {batch_id} 批，共 {len(items)} 条动作 ——")
        return batch_id

    @Slot()
    def cancel_all(self) -> None:
        cancelled = self._executor.cancel_all()
        self.log(f"—— 取消全部动作：取消了 {cancelled} 条 ——")

    def stop(self) -> None:
        """程序退出时调用：停止定时刷新。"""
        self._refresh_timer.stop()

    def log(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    @Slot()
    def refresh_state(self) -> None:
        self.state_label.setText(format_state(self._body.observe(), self._executor))
        if self._agent is not None:
            backend = self._describe_backend() if self._describe_backend is not None else ""
            self.agent_label.setText(
                f"角色核心：{AGENT_STATE_LABELS.get(self._agent.state, self._agent.state)}"
                f"　已进行 {len(self._agent.conversation)} 轮"
                + ("\n模型后端：" + backend if backend else "")
            )

    # ---- 内部 ----

    def _set_permission(self, action: str, enabled: bool) -> None:
        self._executor.permissions.set_enabled(action, enabled)
        self.log(f"—— 权限：{action} 现在{'允许' if enabled else '禁止'}（仅本次运行） ——")

    @Slot(int, int, str)
    def _on_action_started(self, batch_id: int, index: int, name: str) -> None:
        self.log(f"#{batch_id}.{index} {name}  … 开始执行")

    @Slot(object)
    def _on_action_finished(self, result: ActionResult) -> None:
        self.log(format_result(result))
        self.refresh_state()

    @Slot(int, object)
    def _on_batch_finished(self, batch_id: int, results: list[ActionResult]) -> None:
        succeeded = sum(1 for result in results if result.ok)
        self.log(f"—— 第 {batch_id} 批结束：{succeeded} 条成功，{len(results) - succeeded} 条没有成功 ——")

    @Slot(bool)
    def _on_paused_changed(self, paused: bool) -> None:
        self.pause_button.setChecked(paused)
        self.log(f"—— 用户{'暂停' if paused else '取消暂停'} ——")
        self.refresh_state()

    # ---- 角色核心 ----

    @Slot(object)
    def _on_turn_started(self, turn: Any) -> None:
        self.log(f"══ 第 {turn.number} 轮开始：{turn.event}（{len(turn.texts)} 条用户消息）→ 调用模型 ══")

    @Slot(object, str, str)
    def _on_model_output(self, turn: Any, raw: str, problems: str) -> None:
        preview = raw if len(raw) <= MODEL_OUTPUT_PREVIEW_CHARS else raw[:MODEL_OUTPUT_PREVIEW_CHARS] + "…（已截断）"
        self.log(f"[模型原始输出] {preview}")
        if problems:
            self.log(f"[无法执行] {problems}")

    @Slot(object, str, bool)
    def _on_model_failed(self, turn: Any, error: str, will_retry: bool) -> None:
        self.log(f"[模型调用失败] {error}" + ("（稍后重试）" if will_retry else "（不再重试）"))

    @Slot(object)
    def _on_turn_discarded(self, turn: Any) -> None:
        self.log(f"══ 第 {turn.number} 轮作废：她还没开口，用户又发来了消息，合在一起重新想 ══")
        self.refresh_state()

    @Slot(object)
    def _on_turn_finished(self, turn: Any) -> None:
        if turn.decision is None:
            outcome = f"没有得到有效的决定（{turn.failure}）"
        elif not turn.decision.actions:
            outcome = "模型选择保持沉默（空动作列表）"
        else:
            succeeded = sum(1 for result in turn.results if result.ok)
            outcome = f"{len(turn.decision.actions)} 个动作，{succeeded} 个成功"
        self.log(f"══ 第 {turn.number} 轮结束：{outcome} ══")
        self.refresh_state()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._refresh_timer.start()
        self.refresh_state()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._refresh_timer.stop()
