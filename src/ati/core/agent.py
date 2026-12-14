"""Agent：角色核心（Agent Runtime）。收到事件 → 组装上下文 → 调用模型 → 校验 → 交给动作系统执行。

事件有两种来源：用户发来的文字，以及调度器的自主唤醒（到了时间、程序启动、用户操作了窗口）。
Agent 自己不决定角色说什么、做什么：说什么、做哪些动作、要不要保持沉默，全部来自模型的输出。
Agent 只负责：

- 把模型的输出解析成动作，格式不对时让模型改正（次数有限）；
- 把合法的动作交给动作执行器，由执行器做权限检查、数值限制和实际执行；
- 处理失败：超时、连接失败、无效输出、取消。重试有上限，不会无限重试；
- 保证同一时间只有一个模型请求、一批动作在进行，所以不会有两个请求同时改变角色的状态；
- 用户消息优先：自主唤醒还在等模型回应时收到用户消息，就放弃这次唤醒，先处理用户消息；
- 用户暂停时立刻取消正在进行的模型请求，暂停期间不调用模型；
- 自主唤醒的每一次模型请求都先问调度器还能不能调用（开关、免打扰、每日次数）。

模型的原始输出、思考过程和错误细节只进入日志和「动作测试」页，不会显示在角色窗口里。
窗口里可能出现的程序提示（以 [ 开头）是程序说的话，不是角色的台词。
"""
from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ati.actions.executor import ActionExecutor
from ati.actions.handlers import build_observation
from ati.actions.schemas import (
    CODE_CANCELLED_BY_NEW_EVENT,
    CODE_CANCELLED_BY_PAUSE,
    CODE_CANCELLED_BY_SHUTDOWN,
    CODE_PAUSED,
    CODE_SHUTTING_DOWN,
    ActionResult,
)
from ati.body.base import CHOICES, Body, Interaction
from ati.core.context import ContextBuilder
from ati.core.conversation import Conversation, Turn
from ati.core.events import EVENT_DESCRIPTIONS, OBSERVED_EVENTS, USER_MESSAGE, Event, only_recent_looks, primary_type
from ati.core.model_runner import ModelRunner
from ati.core.plain_talk import REDO_TEXT as PLAIN_TALK_REDO, PlainTalkGuard
from ati.core.protocol import ModelDecision, ModelOutputError, parse_model_output, validate_actions
from ati.llm.base import LLMMessage, LLMProviderError, LLMRequest, LLMResponse
from ati.settings.manager import AgentSection

log = logging.getLogger("ati.agent")

STATE_IDLE = "idle"
STATE_THINKING = "thinking"
STATE_ACTING = "acting"

#: 统计模型调用频率的时间窗口（秒）
CALL_WINDOW_SECONDS = 60.0
#: 让模型改正时，最多把它上一次输出的多少个字符还给它看
MAX_ECHOED_OUTPUT_CHARS = 4000

# ---- 程序提示（程序说的话，不是角色台词） ----
MODEL_ERROR_NOTICE = "[错误] 模型后端调用失败，详细原因已写入日志。"
PAUSED_NOTICE = "[已暂停] 暂停期间不会有输出。取消暂停后重新发送。"
PAUSE_CANCELLED_NOTICE = "[已暂停] 没有输出完的内容已取消。"
PENDING_CANCELLED_NOTICE = "[已暂停] 还没有得到回应的消息已取消。取消暂停后重新发送。"
ACTION_FAILED_NOTICE = "[未执行] {message}"
INVALID_OUTPUT_NOTICE = "[错误] 模型返回的内容不符合动作协议，这次没有执行任何动作。详细原因已写入日志。"
CALL_LIMIT_NOTICE = "[未执行] 模型调用太频繁，请稍等一会儿再发送。"
PAUSED_CHOICE_NOTICE = "[已暂停] 暂停期间点了也不会有回应。选项还留着，取消暂停后再点。"

#: 用户点了她给的选项、她画的图：程序把这件事写成一条用户消息交给她（不是用户的原话）
CHOICE_MESSAGE = "（点了你给的选项「{option}」）"
PICTURE_MESSAGE = "（点了你画的图{label}）"

ERROR_NOTICES = {
    "connection": "[错误] 连接不上模型后端。详细原因已写入日志。",
    "timeout": "[错误] 模型后端没有在规定时间内回应。",
    "auth": "[错误] 模型后端拒绝了密钥，请检查密钥是否正确。",
    "rate_limit": "[错误] 模型后端提示请求太频繁或额度不足。",
    "billing": "[错误] 模型后端提示账户余额不足或欠费。",
    "refused": "[错误] 模型拒绝回应这次请求，没有返回内容。",
    "config": "[错误] 模型后端的配置不正确。详细原因已写入日志。",
}

#: 写进对话记录、之后会告诉模型的原因（不含技术细节）
FAILURE_MODEL_ERROR = "模型后端调用失败"
FAILURE_INVALID_OUTPUT = "模型的输出不符合动作协议"
FAILURE_PAUSED = "用户暂停了程序"
FAILURE_CALL_LIMIT = "模型调用过于频繁"
FAILURE_YIELDED = "用户发来了消息，这次自主唤醒让给了用户的消息"
FAILURE_STOPPED = "用户停止了这次活动"
FAILURE_AUTONOMY_BLOCKED = "自主活动受到限制"

CORRECTION_TEXT = (
    "程序说明：你上一次的输出无法执行，没有任何动作被执行。原因：\n"
    "{problems}\n"
    "请重新返回一个符合动作协议的 JSON 对象。"
)
TRUNCATED_HINT = "输出因为达到长度上限被截断了，请缩短内容"

#: 这些结果不需要用「未执行」提示打扰用户
_SILENT_CODES = frozenset(
    {CODE_CANCELLED_BY_SHUTDOWN, CODE_SHUTTING_DOWN, CODE_CANCELLED_BY_PAUSE, CODE_CANCELLED_BY_NEW_EVENT, CODE_PAUSED}
)



class _LabeledLog(logging.LoggerAdapter):
    """在每一行前面加上「【名字】」。"""

    def process(self, msg, kwargs):
        return f"【{self.extra['label']}】{msg}", kwargs

    def __init__(self, logger: logging.Logger, label: str) -> None:
        super().__init__(logger, {"label": label})

class Agent(QObject):
    #: 状态变化：idle / thinking / acting
    state_changed = Signal(str)
    #: 需要显示一条程序提示
    notice = Signal(str)
    #: 新的一轮开始了：(Turn)
    turn_started = Signal(object)
    #: 模型返回了内容：(Turn, 原始输出, 问题说明——没有问题时为空)。只给「动作测试」页和日志用。
    model_output = Signal(object, str, str)
    #: 模型调用失败：(Turn, 错误说明, 是否还会重试)
    model_failed = Signal(object, str, bool)
    #: 一轮结束了：(Turn)
    turn_finished = Signal(object)
    #: 向模型发出了一次请求：(Turn)。调度器用它统计每日次数。
    request_sent = Signal(object)
    #: 一轮作废了：她还在想，用户又发来了消息，合在一起重新想。(Turn)。这一轮不会再有 turn_finished。
    turn_discarded = Signal(object)
    #: 收下了用户的一条消息（点选项、点图也算，文字是交给她的那句）：在这条消息的那一轮做决定之前发出
    user_input = Signal(str)


    #: 写日志用的（第二个角色的那一份会换成标着她名字的，见 set_log_label）
    _log: "logging.Logger | logging.LoggerAdapter" = log

    def set_log_label(self, label: str) -> None:
        """两个角色写同一个日志时（P24）：这一份写的每一行前面标上「【名字】」。"""
        self._log = _LabeledLog(log, label)
    def __init__(
        self,
        body: Body,
        executor: ActionExecutor,
        runner: ModelRunner,
        builder: ContextBuilder,
        conversation: Conversation | None = None,
        config: AgentSection | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        autonomy_gate: Callable[[], str | None] | None = None,
        observations: Callable[[], list[Event]] | None = None,
        prepare: Callable[[tuple[str, ...], list[Turn], Callable[[], None]], None] | None = None,
        plain_talk: PlainTalkGuard | None = None,
        reminder: Callable[[list], str | None] | None = None,
        sleep_gate: Callable[[str | None], bool] | None = None,
        message_filter: Callable[[str], bool] | None = None,
        parent: QObject | None = None,
    ) -> None:
        """autonomy_gate：自主唤醒发出请求前调用，返回不能调用的原因（可以时返回 None）。
        reminder：她的决定执行之前给它看一眼（决定里的动作）；它返回一段事实（例如「你说要去睡了，动作里却没有
        go_to_sleep」，见 ati.emotion.slumber），就把这段话告诉她、让她重新输出一次。一轮最多一次；
        重新输出的那次没成，就用原来那次。
        sleep_gate：收到用户消息（None：用户点了她的选项）时先问一下；返回 True 表示她睡着了、这条先收着
        （1.15.0，见 ati.emotion.slumber），这里就不处理、不调用模型。
        observations：开始处理用户消息时调用，取走还没告诉角色的窗口事件。
        prepare：开始一轮之前要先在后台做好的事（按意思想起来，见 ati.core.recall.Recollection.prepare）：
        (用户这次发来的文字, 之前的对话, 做好了调用的函数)。做好之前她还是「空闲」，不调用模型。"""
        super().__init__(parent)
        self._prepare = prepare
        self._sleep_gate = sleep_gate
        #: 用户发来的消息先给它看：返回 True 表示这条是给程序的（附加包的关键词，见 ati/addons.py），不交给她
        self._message_filter = message_filter
        #: 正在准备的、已经准备好的是哪一轮：("user", 文字) 或 ("auto", 之前有几轮)
        self._preparing_key: tuple | None = None
        self._prepared_key: tuple | None = None
        self._in_prepare_call = False
        self._body = body
        self._executor = executor
        self._runner = runner
        self._builder = builder
        self._conversation = conversation if conversation is not None else Conversation()
        self._config = config or AgentSection()
        self._clock = clock
        self._autonomy_gate = autonomy_gate
        self._observations = observations
        #: 去 AI 腔（1.13.0）：她的话显示之前查一遍，毛病多就让她重说一次
        self._plain_talk = plain_talk
        #: 这一轮第一次的决定（让她重说的时候留着）：(决定, 分数, 回应)
        self._first_try: tuple[ModelDecision, float, LLMResponse] | None = None
        #: 说了却没做（1.19.1）：见 __init__ 的说明。这一轮提醒过没有；提醒之前的那次决定（重新输出没成时用它）
        self._reminder = reminder
        self._reminded = False
        self._before_reminder: tuple[ModelDecision, LLMResponse] | None = None

        self._state = STATE_IDLE
        self._closed = False
        #: 已经收到、还没有开始处理的用户消息
        self._pending: list[str] = []
        #: 这一批还没处理的用户消息里，第一条是什么时候收到的（self._clock 的时间）
        self._first_pending_at: float | None = None
        #: 正在回的这几条用户消息里，第一条是什么时候收到的；这一轮带上的窗口事件。重新想的时候用
        self._turn_first_at: float | None = None
        self._turn_observed: list[Event] = []
        #: 已经收到、还没有开始处理的自主唤醒事件
        self._pending_events: list[Event] = []
        #: 没能单独告诉角色的窗口事件，下一轮一并告诉它
        self._carry: list[Event] = []
        #: 自主唤醒失败时已经提示过用户的错误种类（同一种错误不反复提示，成功一次后重新计）
        self._autonomous_errors_shown: set[str] = set()
        self._turn: Turn | None = None
        #: 本轮最初的请求，以及当前（可能带有改正说明的）请求
        self._base_request: LLMRequest | None = None
        self._current_request: LLMRequest | None = None
        self._request_id: int | None = None
        #: 本轮已经调用了几次模型
        self._attempts = 0
        self._batch_id: int | None = None
        #: 正在执行的动作：(批次, 序号, 名称)
        self._running_action: tuple[int, int, str] | None = None
        self._call_times: deque[float] = deque()

        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._resend)
        #: 收到用户消息后先等一会儿再回：用户可能还要接着发（见 AgentSection.reply_delay_seconds）
        self._reply_timer = QTimer(self)
        self._reply_timer.setSingleShot(True)
        self._reply_timer.timeout.connect(self._begin_turn)

        body.signals.user_message.connect(self.handle_user_message)
        body.signals.choice_clicked.connect(self.handle_choice)
        body.signals.user_typing.connect(self._on_user_typing)
        body.signals.paused_changed.connect(self._on_paused_changed)
        runner.succeeded.connect(self._on_response)
        runner.failed.connect(self._on_failure)
        executor.action_started.connect(self._on_action_started)
        executor.action_finished.connect(self._on_action_finished)
        executor.batch_finished.connect(self._on_batch_finished)

    # ---- 对外 ----

    @property
    def state(self) -> str:
        return self._state

    @property
    def conversation(self) -> Conversation:
        return self._conversation

    @property
    def pending_messages(self) -> int:
        return len(self._pending)

    @property
    def pending_events(self) -> int:
        return len(self._pending_events)

    @property
    def current_turn(self) -> Turn | None:
        return self._turn

    @property
    def max_attempts(self) -> int:
        """一轮中最多调用模型的次数：第一次加上允许的重试次数。"""
        return 1 + self._config.max_retries

    @Slot(str)
    def handle_user_message(self, text: str) -> None:
        if self._closed:
            return
        if self._body.is_paused:
            # 暂停意味着停止一切活动，所以连模型都不调用
            self.notice.emit(PAUSED_NOTICE)
            return
        if self._message_filter is not None and self._message_filter(text):
            return  # 这条是给程序的，不是给她的
        if self._sleep_gate is not None and self._sleep_gate(text):
            return  # 她睡着了：消息先收着，醒来再看
        self._accept_user_input(text)

    def handle_held_messages(self, texts: list[str]) -> None:
        """她睡着时收着的几条用户消息，醒来一起交给她：当作连着发来的几条，一轮里回（1.15.0）。"""
        if self._closed or not texts:
            return
        for text in texts[:-1]:
            self.user_input.emit(text)
            self._pending.append(text)
            if self._first_pending_at is None:
                self._first_pending_at = self._clock()
        self._accept_user_input(texts[-1])

    def carry(self, event: Event) -> None:
        """把一件事留到下一轮一并告诉她（例如她刚睡醒，马上要处理睡着时收着的用户消息）。"""
        if not self._closed and event.type in OBSERVED_EVENTS:
            self._carry.append(event)

    @Slot(int, int)
    def handle_choice(self, interaction_id: int, index: int) -> None:
        """用户点了她给的选项或她画的图：和用户发来一条消息一样处理。"""
        if self._closed:
            return
        surface = self._body.interaction
        if surface is None:
            return
        if self._body.is_paused:
            # 暂停时不调用模型；选项留着，取消暂停后还能点
            self.notice.emit(PAUSED_CHOICE_NOTICE)
            return
        if self._sleep_gate is not None and self._sleep_gate(None):
            return  # 她睡着了：选项留着，醒来还能点
        chosen = surface.resolve(interaction_id, index)
        if chosen is None:
            return
        self._log.info("用户点了互动 #%d 的第 %d 项（%s）", interaction_id, index + 1, chosen.kind)
        self._accept_user_input(choice_message(chosen))

    @property
    def waiting_for_more(self) -> bool:
        """收到了用户消息，正在等用户接着发完再回。"""
        return bool(self._pending) and self._reply_timer.isActive()

    def _reply_wait_ms(self) -> int:
        """收到用户消息后还要再等多久（毫秒）才开始想。0 表示不用等。"""
        delay = self._config.reply_delay_seconds
        if delay <= 0 or self._first_pending_at is None:
            return 0
        left = self._config.max_reply_delay_seconds - (self._clock() - self._first_pending_at)
        return max(0, int(min(delay, left) * 1000))

    @Slot()
    def _on_user_typing(self) -> None:
        """用户还在输入框里打字：再等一会儿，等这几条都发完（从第一条算起不超过上限）。"""
        if not self.waiting_for_more:
            return
        wait = self._reply_wait_ms()
        if wait > self._reply_timer.remainingTime():
            self._reply_timer.start(wait)

    def _accept_user_input(self, text: str) -> None:
        self.user_input.emit(text)
        if self._state == STATE_THINKING and self._can_rethink():
            self._rethink_with_new_message()
        self._pending.append(text)
        if self._first_pending_at is None:
            self._first_pending_at = self._clock()
        wait = self._reply_wait_ms()
        if wait:
            self._reply_timer.start(wait)  # 又来了一条：从这条开始重新等
        else:
            self._reply_timer.stop()
        self._log.debug("收到用户消息（%d 个字符），当前状态 %s，%d 毫秒后开始回", len(text), self._state, wait)
        self._start_preparing()
        if self._state == STATE_IDLE:
            self._begin_turn()
        elif self._state == STATE_THINKING and self._is_autonomous(self._turn):
            self._yield_to_user()
        elif self._state == STATE_ACTING:
            if self._is_autonomous(self._turn) and self._batch_id is not None:
                # 用户消息优先：自主活动中还没开始的动作不再执行，正在输出的那一段让它说完
                cancelled = self._executor.cancel_queued_in_batch(self._batch_id, CODE_CANCELLED_BY_NEW_EVENT)
                if cancelled:
                    self._log.info("收到用户消息：自主活动中还没开始的 %d 个动作不再执行", cancelled)
            self._interrupt_wait()

    def _can_rethink(self) -> bool:
        """她在想怎么回用户、还没开口，用户又发来了一条：能不能放下这次，合在一起重新想。

        从第一条消息算起超过 max_reply_delay_seconds 就不再重来（不能一直重来、一直调用模型），
        让她回完这几条，后来的留到下一轮一起回。reply_delay_seconds 是 0 时和以前一样，不重来。"""
        turn = self._turn
        if turn is None or self._is_autonomous(turn) or self._turn_first_at is None:
            return False
        if self._config.reply_delay_seconds <= 0:
            return False
        return self._clock() - self._turn_first_at < self._config.max_reply_delay_seconds

    def _rethink_with_new_message(self) -> None:
        turn = self._turn
        assert turn is not None
        self._retry_timer.stop()
        if self._request_id is not None:
            self._runner.cancel(self._request_id)
            self._request_id = None
        self._conversation.discard(turn)
        self._pending[:0] = list(turn.texts)
        self._carry[:0] = self._turn_observed
        self._first_pending_at = self._turn_first_at
        self._turn = None
        self._turn_observed = []
        self._base_request = None
        self._current_request = None
        self._before_reminder = None
        self._batch_id = None
        self._log.info("第 %d 轮：她还没开口，用户又发来了消息：放下这次的请求，等用户发完合在一起重新想", turn.number)
        self._set_state(STATE_IDLE)
        self.turn_discarded.emit(turn)

    @Slot(object)
    def wake(self, events: tuple[Event, ...] | list[Event]) -> None:
        """调度器唤醒角色。正在处理别的事件时排队，处理完再开始。"""
        if self._closed:
            return
        events = [event for event in events if event.wakes]
        if not events:
            return
        if self._body.is_paused or self._state != STATE_IDLE:
            # 暂停中，或者正在处理别的事件：不另外唤醒。窗口事件留到下一轮一并告诉角色；
            # 定时唤醒不需要补上——这一轮结束后调度器会重新安排下一次。
            self._log.info("%s，这次自主唤醒不单独处理", "暂停中" if self._body.is_paused else "正在处理别的事件")
            self._carry.extend(event for event in events if event.type in OBSERVED_EVENTS)
            return
        self._pending_events.extend(events)
        self._begin_turn()

    def stop_current(self) -> None:
        """用户要求立即停止：取消正在等待的模型回应和正在执行的动作，丢弃还没开始的自主唤醒。

        用户已经发出、还没得到回应的消息不受影响。
        """
        if self._closed:
            return
        self._retry_timer.stop()
        self._pending_events.clear()
        turn = self._turn
        if turn is None:
            return
        if self._state == STATE_THINKING:
            if self._request_id is not None:
                self._runner.cancel(self._request_id)
                self._request_id = None
            self._log.info("用户停止了当前活动：取消了正在等待的模型回应")
            self._fail_turn(FAILURE_STOPPED, None)
        elif self._state == STATE_ACTING and self._batch_id is not None:
            self._log.info("用户停止了当前活动：取消正在执行的动作")
            self._executor.cancel_batch(self._batch_id)

    @staticmethod
    def _is_autonomous(turn: Turn | None) -> bool:
        return turn is not None and turn.event != USER_MESSAGE

    def _yield_to_user(self) -> None:
        """自主唤醒还在等模型回应时收到了用户消息：放弃这次唤醒，先处理用户消息。"""
        self._retry_timer.stop()
        if self._request_id is not None:
            self._runner.cancel(self._request_id)
            self._request_id = None
        self._log.info("收到用户消息：放弃正在进行的自主唤醒")
        self._fail_turn(FAILURE_YIELDED, None)

    def shutdown(self) -> None:
        """程序退出：取消正在进行的模型请求，之后不再处理任何事件。"""
        if self._closed:
            return
        self._closed = True
        self._retry_timer.stop()
        self._reply_timer.stop()
        if self._request_id is not None:
            self._runner.cancel(self._request_id)
            self._request_id = None

    # ---- 一轮的开始与结束 ----

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.state_changed.emit(state)

    @Slot()
    def _begin_turn(self) -> None:
        if self._closed or self._state != STATE_IDLE:
            return
        if not self._pending and not self._pending_events:
            return
        if self._pending and self._reply_timer.isActive():
            return  # 用户可能还要接着发：等完再一起回（自主唤醒也先等着，到时候一并处理）
        if self._body.is_paused:
            self._drop_pending()
            self._carry.extend(event for event in self._pending_events if event.type in OBSERVED_EVENTS)
            self._pending_events.clear()
            return
        history = self._conversation.finished_turns()
        if not self._ready_for_turn(history):
            return  # 先在后台想一想（按意思想起来），想好了再接着开始
        self._prepared_key = None
        if self._pending:
            # 用户消息优先。排着队的自主唤醒不再单独处理：窗口事件一并告诉角色，其余的丢弃。
            texts = tuple(self._pending)
            self._pending.clear()
            self._turn_first_at = self._first_pending_at
            self._first_pending_at = None
            observed = self._take_observations()
            self._turn_observed = list(observed)
            observed = only_recent_looks(observed)
            dropped = [event.type for event in self._pending_events if event.type not in OBSERVED_EVENTS]
            if dropped:
                self._log.info("先处理用户消息，排队中的自主唤醒不再单独处理：%s", "、".join(dropped))
            self._pending_events.clear()
            turn = self._conversation.begin(
                USER_MESSAGE, texts, tuple(describe_event(e) for e in observed), _heard(observed)
            )
            turn.peer_id = _last_peer(observed)
        else:
            events = self._carry + self._pending_events
            self._pending_events.clear()
            reason = self._autonomy_gate() if self._autonomy_gate is not None else None
            if reason is not None:
                self._log.info("不处理自主唤醒：%s", reason)
                self._carry = [event for event in events if event.type in OBSERVED_EVENTS]
                return
            self._carry = []
            events = only_recent_looks(events)
            self._turn_first_at = None
            self._turn_observed = []
            turn = self._conversation.begin(primary_type(events), (), tuple(describe_event(e) for e in events), _heard(events))
            turn.peer_id = _last_peer(events)
        self._turn = turn
        self._attempts = 0
        self._first_try = None
        self._reminded = False
        self._before_reminder = None
        self._batch_id = None
        observation = build_observation(self._body, self._executor.permissions)
        self._base_request = self._builder.build(turn, history, observation)
        self._set_state(STATE_THINKING)
        self.turn_started.emit(turn)
        self._send(self._base_request)

    # ---- 开始一轮之前的准备 ----

    def _preparation_key(self, history: list[Turn]) -> tuple:
        if self._pending:
            return ("user", tuple(self._pending))
        return ("auto", len(history))

    def _ready_for_turn(self, history: list[Turn]) -> bool:
        """这一轮要用的东西准备好了没有。没有的话开始准备，好了会再调用 _begin_turn。"""
        if self._prepare is None:
            return True
        if not self._pending and self._autonomy_gate is not None and self._autonomy_gate() is not None:
            return True  # 这次自主唤醒不会真的开始：不用准备，交给下面照旧处理
        key = self._preparation_key(history)
        if key == self._prepared_key:
            return True
        self._start_preparing(history)
        return key == self._prepared_key  # 有时马上就准备好了（例如没有向量模型）

    def _start_preparing(self, history: list[Turn] | None = None) -> None:
        """开始为下一轮做准备。用户消息一到就开始（她等用户发完的那几秒里正好做完）。"""
        if self._prepare is None or self._closed or self._body.is_paused:
            return
        if history is None:
            history = self._conversation.finished_turns()
        key = self._preparation_key(history)
        if key in (self._preparing_key, self._prepared_key):
            return
        self._preparing_key = key
        self._in_prepare_call = True
        try:
            self._prepare(tuple(self._pending), list(history), lambda: self._on_prepared(key))
        except Exception:  # noqa: BLE001 - 准备不了也要能接着回话
            self._log.exception("开始一轮之前的准备出错，这一次不等它")
            self._on_prepared(key)
        finally:
            self._in_prepare_call = False

    def _on_prepared(self, key: tuple) -> None:
        if key != self._preparing_key:
            return  # 准备的是已经过时的那一轮（又来了新消息）
        self._preparing_key = None
        self._prepared_key = key
        if not self._in_prepare_call and not self._closed:
            self._begin_turn()

    def _finish_turn(self) -> None:
        turn = self._turn
        if turn is None:
            return
        turn.finished = True
        self._turn = None
        self._base_request = None
        self._current_request = None
        self._request_id = None
        self._batch_id = None
        self._running_action = None
        self._retry_timer.stop()
        self._set_state(STATE_IDLE)
        self.turn_finished.emit(turn)
        if (self._pending or self._pending_events) and not self._closed:
            # 等这一轮的收尾全部完成之后再开始下一轮
            QTimer.singleShot(0, self._begin_turn)

    def _fail_turn(self, reason: str, notice: str | None) -> None:
        turn = self._turn
        if turn is None:
            return
        turn.failure = reason
        self._log.warning("第 %d 轮没有得到有效的决定：%s", turn.number, reason)
        if notice:
            self.notice.emit(notice)
        self._finish_turn()

    def _take_observations(self) -> list[Event]:
        events = list(self._carry)
        self._carry = []
        if self._observations is not None:
            events += self._observations()
        events += [event for event in self._pending_events if event.type in OBSERVED_EVENTS]
        return sorted(events, key=lambda event: event.at)

    def _drop_pending(self) -> None:
        """暂停时，把还没来得及处理的消息记为「没有得到回应」。"""
        self._reply_timer.stop()
        self._first_pending_at = None
        if not self._pending:
            return
        turn = self._conversation.begin("user_message", tuple(self._pending))
        turn.failure = FAILURE_PAUSED
        turn.finished = True
        self._pending.clear()
        self.notice.emit(PENDING_CANCELLED_NOTICE)

    # ---- 调用模型 ----

    def _consume_call_budget(self) -> bool:
        now = self._clock()
        while self._call_times and now - self._call_times[0] >= CALL_WINDOW_SECONDS:
            self._call_times.popleft()
        if len(self._call_times) >= self._config.max_model_calls_per_minute:
            return False
        self._call_times.append(now)
        return True

    def _send(self, request: LLMRequest) -> None:
        turn = self._turn
        if turn is None or self._closed:
            return
        autonomous = self._is_autonomous(turn)
        if autonomous and self._autonomy_gate is not None:
            reason = self._autonomy_gate()
            if reason is not None:
                if self._use_first_try(turn, f"不能再调用（{reason}）"):
                    return
                self._fail_turn(f"{FAILURE_AUTONOMY_BLOCKED}：{reason}", None)
                return
        if not self._consume_call_budget():
            if self._use_first_try(turn, "调用次数用完了"):
                return
            self._fail_turn(FAILURE_CALL_LIMIT, None if autonomous else CALL_LIMIT_NOTICE)
            return
        self._attempts += 1
        turn.attempts += 1
        self._current_request = request
        self._request_id = self._runner.submit(request)
        self._log.info(
            "第 %d 轮（%s）：向模型后端 %s 发出请求（第 %d/%d 次，%d 条消息）",
            turn.number,
            turn.event,
            self._runner.provider.describe(),
            self._attempts,
            self.max_attempts,
            len(request.messages),
        )
        self.request_sent.emit(turn)

    @Slot()
    def _resend(self) -> None:
        if self._state == STATE_THINKING and self._current_request is not None and self._request_id is None:
            self._send(self._current_request)

    @Slot(int, object)
    def _on_response(self, request_id: int, response: LLMResponse) -> None:
        turn = self._turn
        if request_id != self._request_id or turn is None:
            return
        self._request_id = None
        if response.usage is not None:
            turn.prompt_tokens += response.usage.prompt_tokens or 0
            turn.completion_tokens += response.usage.completion_tokens or 0
            turn.cached_tokens += response.usage.cached_tokens or 0

        decision: ModelDecision | None = None
        try:
            decision = parse_model_output(response.text, max_actions=self._config.max_actions_per_decision)
            problems = validate_actions(self._executor.registry, decision.actions)
        except ModelOutputError as exc:
            problems = [str(exc)]
        if problems and response.truncated:
            problems.append(TRUNCATED_HINT)

        self._log.debug("第 %d 轮：模型原始输出：%s", turn.number, response.text)
        self.model_output.emit(turn, response.text, "；".join(problems))

        if problems and self._use_first_try(turn, "无法执行：" + "；".join(problems)):
            return
        if problems:
            self._log.warning("第 %d 轮：模型的输出无法执行：%s", turn.number, "；".join(problems))
            if self._attempts < self.max_attempts:
                self._send(self._correction_request(response.text, problems))
            else:
                self._fail_turn(FAILURE_INVALID_OUTPUT, self._notice_for(turn, "invalid", INVALID_OUTPUT_NOTICE))
            return

        assert decision is not None
        self._before_reminder = None
        if self._remind(turn, decision, response):
            return  # 把事实告诉她了，等她重新输出
        if self._plain_talk is not None:
            chosen = self._review_plain_talk(turn, decision, response)
            if chosen is None:
                return  # 让她重说了，等回应
            decision, response = chosen
        self._accept(turn, decision, response)

    def _remind(self, turn: Turn, decision: ModelDecision, response: LLMResponse) -> bool:
        """说了却没做：有要告诉她的事实，就附在这次输出后面让她重新输出一次。返回 True 表示已经发出去了。"""
        if self._reminder is None or self._reminded or self._first_try is not None:
            return False
        try:
            note = self._reminder(list(decision.actions))
        except Exception:  # noqa: BLE001 - 查不了就当没有
            self._log.exception("第 %d 轮：检查她是不是说了却没做时出错", turn.number)
            return False
        if not note:
            return False
        self._reminded = True
        self._before_reminder = (decision, response)
        self._log.info("第 %d 轮：她说了却没做，把这件事告诉她，让她重新输出一次：%s", turn.number, " ".join(note.split())[:80])
        assert self._base_request is not None
        messages = list(self._base_request.messages)
        messages.append(LLMMessage(role="assistant", content=response.text.strip()[:MAX_ECHOED_OUTPUT_CHARS]))
        messages.append(LLMMessage(role="user", content=note))
        self._send(self._base_request.model_copy(update={"messages": messages}))
        return True

    def _review_plain_talk(
        self, turn: Turn, decision: ModelDecision, response: LLMResponse
    ) -> tuple[ModelDecision, LLMResponse] | None:
        """去 AI 腔：查一遍。毛病多、还没重说过：让她重说（返回 None）；重说过了：两次里取毛病少的。"""
        assert self._plain_talk is not None
        review = self._plain_talk.review(decision.actions, "\n".join(turn.texts))
        if review is None:
            return decision, response
        score, findings = review
        first = self._first_try
        if first is None:
            turn.plain_talk = {"score": score, "findings": [item.text for item in findings], "redone": False}
            if findings and self._plain_talk.needs_redo(score):
                self._first_try = (decision, score, response)
                turn.plain_talk["redone"] = True
                self._log.info("第 %d 轮：话里的 AI 腔 %.1f 分（%s），让她重说一次",
                         turn.number, score, "；".join(item.text for item in findings))
                self._send(self._plain_talk_request(response.text, findings))
                return None
            return decision, response
        self._first_try = None
        turn.plain_talk = {**(turn.plain_talk or {}), "score_after": score,
                           "findings_after": [item.text for item in findings]}
        if first[1] < score:
            self._log.info("第 %d 轮：重说的那次 %.1f 分，比第一次（%.1f 分）还多，用第一次的", turn.number, score, first[1])
            turn.plain_talk["used"] = "first"
            return first[0], first[2]
        self._log.info("第 %d 轮：重说之后 %.1f 分（第一次 %.1f 分）", turn.number, score, first[1])
        turn.plain_talk["used"] = "second"
        return decision, response

    def _use_first_try(self, turn: Turn, why: str) -> bool:
        """让她重说的那次发不出去或没成：用第一次的。没有在等重说就返回 False。"""
        if self._first_try is None:
            before = self._before_reminder
            if before is None:
                return False
            self._before_reminder = None
            self._log.warning("第 %d 轮：让她重新输出的那次没成（%s），用原来那次", turn.number, why)
            self._accept(turn, before[0], before[1])
            return True
        self._log.warning("第 %d 轮：重说的那次没成（%s），用第一次的", turn.number, why)
        decision, _score, response = self._first_try
        self._first_try = None
        if turn.plain_talk is not None:
            turn.plain_talk["used"] = "first"
        self._accept(turn, decision, response)
        return True

    def _plain_talk_request(self, raw_output: str, findings) -> LLMRequest:
        assert self._base_request is not None
        note = PLAIN_TALK_REDO.format(findings="\n".join(f"- {item.text}" for item in findings))
        messages = list(self._base_request.messages)
        messages.append(LLMMessage(role="assistant", content=raw_output.strip()[:MAX_ECHOED_OUTPUT_CHARS]))
        messages.append(LLMMessage(role="user", content=note))
        return self._base_request.model_copy(update={"messages": messages})

    def _accept(self, turn: Turn, decision: ModelDecision, response: LLMResponse) -> None:
        if self._plain_talk is not None:
            polished = self._plain_talk.polish(decision.actions)
            if polished != decision.actions:
                decision = decision.model_copy(update={"actions": polished})
        if self._is_autonomous(turn):
            self._autonomous_errors_shown.clear()
        turn.decision = decision
        turn.provider = f"{response.provider}/{response.model}"
        usage = response.usage
        self._log.info(
            "第 %d 轮：模型决定执行 %d 个动作%s（输入 %d / 输出 %d tokens，输入里缓存命中 %d）",
            turn.number,
            len(decision.actions),
            "：" + "、".join(_action_name(item) for item in decision.actions) if decision.actions else "（保持沉默）",
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
            usage.cached_tokens if usage else 0,
        )
        if decision.is_silent:
            self._finish_turn()
            return
        self._set_state(STATE_ACTING)
        try:
            state = self._body.observe()
            turn.style = (state.font_size, state.text_color)
        except Exception:  # noqa: BLE001 - 只是聊天记录的样子，读不到就算了
            turn.style = None
        self._batch_id = self._executor.submit(decision.actions)

    def _correction_request(self, raw_output: str, problems: list[str]) -> LLMRequest:
        """在本轮最初的请求后面附上「上次输出哪里不对」，让模型改正。"""
        assert self._base_request is not None
        correction = CORRECTION_TEXT.format(problems="\n".join(f"- {problem}" for problem in problems))
        messages = list(self._base_request.messages)
        echoed = raw_output.strip()[:MAX_ECHOED_OUTPUT_CHARS]
        if echoed:
            messages.append(LLMMessage(role="assistant", content=echoed))
            messages.append(LLMMessage(role="user", content=correction))
        else:
            last = messages[-1]
            messages[-1] = LLMMessage(role=last.role, content=f"{last.content}\n\n{correction}")
        return self._base_request.model_copy(update={"messages": messages})

    @Slot(int, object)
    def _on_failure(self, request_id: int, error: LLMProviderError) -> None:
        turn = self._turn
        if request_id != self._request_id or turn is None:
            return
        self._request_id = None
        if self._use_first_try(turn, f"请求失败：{error}"):
            return
        will_retry = error.retryable and self._attempts < self.max_attempts
        self._log.warning(
            "第 %d 轮：模型请求失败（第 %d/%d 次，%s）：%s",
            turn.number, self._attempts, self.max_attempts, error.kind, error,
        )
        self.model_failed.emit(turn, f"[{error.kind}] {error}", will_retry)
        if will_retry:
            delay = self._config.retry_backoff_seconds * (2 ** (self._attempts - 1))
            self._retry_timer.start(int(delay * 1000))
            return
        self._fail_turn(
            FAILURE_MODEL_ERROR, self._notice_for(turn, error.kind, ERROR_NOTICES.get(error.kind, MODEL_ERROR_NOTICE))
        )

    def _notice_for(self, turn: Turn, kind: str, notice: str) -> str | None:
        """自主唤醒失败时，同一种错误只提示一次，避免每隔几分钟在窗口里出现一条同样的提示。"""
        if not self._is_autonomous(turn):
            return notice
        if kind in self._autonomous_errors_shown:
            return None
        self._autonomous_errors_shown.add(kind)
        return notice + "（自主活动时发生。之后同样的错误只记入日志。）"

    # ---- 动作执行 ----

    @Slot(int, int, str)
    def _on_action_started(self, batch_id: int, index: int, name: str) -> None:
        self._running_action = (batch_id, index, name)
        if self._pending and batch_id == self._batch_id and name == "wait":
            QTimer.singleShot(0, self._interrupt_wait)

    @Slot(object)
    def _on_action_finished(self, result: ActionResult) -> None:
        # 同一批里排队的动作被取消时也会发出这个通知，所以要核对序号
        if self._running_action is not None and self._running_action[:2] == (result.batch_id, result.index):
            self._running_action = None

    @Slot()
    def _interrupt_wait(self) -> None:
        """用户发来新消息时，如果角色正在「等待」，就结束等待（等待不应该让用户的消息被搁置）。

        正在输出的文字不会被打断，只有 wait 和排在它后面的动作会被取消，
        并且会如实告诉模型这些动作没有执行。
        """
        if (
            self._state == STATE_ACTING
            and self._pending
            and self._batch_id is not None
            and self._running_action is not None
            and self._running_action[0] == self._batch_id
            and self._running_action[2] == "wait"
        ):
            self._log.info("等待期间收到用户消息：结束等待，取消这一批中尚未执行的动作")
            self._executor.cancel_batch(self._batch_id, CODE_CANCELLED_BY_NEW_EVENT)

    @Slot(int, object)
    def _on_batch_finished(self, batch_id: int, results: list[ActionResult]) -> None:
        turn = self._turn
        if batch_id != self._batch_id or turn is None:
            return
        turn.results = list(results)
        if not self._closed:
            codes = {result.code for result in results if not result.ok}
            if CODE_CANCELLED_BY_PAUSE in codes:
                self.notice.emit(PAUSE_CANCELLED_NOTICE)
            elif CODE_PAUSED in codes:
                self.notice.emit(PAUSED_NOTICE)
            for result in results:
                if not result.ok and result.code not in _SILENT_CODES:
                    self.notice.emit(ACTION_FAILED_NOTICE.format(message=result.message))
        failed = sum(1 for result in results if not result.ok)
        self._log.info("第 %d 轮：%d 个动作执行结束，其中 %d 个没有成功", turn.number, len(results), failed)
        self._finish_turn()
        if self._body.is_paused:
            self._drop_pending()

    # ---- 暂停 ----

    @Slot(bool)
    def _on_paused_changed(self, paused: bool) -> None:
        if not paused or self._closed:
            return
        self._retry_timer.stop()
        if self._state == STATE_THINKING and self._turn is not None:
            if self._request_id is not None:
                self._runner.cancel(self._request_id)
                self._request_id = None
            self._log.info("用户暂停：取消了正在进行的模型请求")
            notice = None if self._pending or self._is_autonomous(self._turn) else PENDING_CANCELLED_NOTICE
            self._fail_turn(FAILURE_PAUSED, notice)
        self._drop_pending()
        self._carry.extend(event for event in self._pending_events if event.type in OBSERVED_EVENTS)
        self._pending_events.clear()


def choice_message(chosen: Interaction) -> str:
    """用户点了之后交给她的那条消息。"""
    if chosen.kind == CHOICES:
        return CHOICE_MESSAGE.format(option=chosen.options[0])
    return PICTURE_MESSAGE.format(label=f"「{chosen.label}」" if chosen.label else "")


def _last_peer(events: list[Event]) -> str | None:
    return next((event.peer_id for event in reversed(events) if event.peer_id), None)


def _heard(events) -> tuple[str, ...]:
    """这些事件里她听到的话（P25）。"""
    return tuple(line for event in events for line in getattr(event, "heard", ()))


def describe_event(event: Event) -> str:
    """把一个事件写成给模型看的一行：时间、发生了什么、程序补充的事实。"""
    clock = time.strftime("%H:%M:%S", time.localtime(event.at))
    text = f"{clock} {EVENT_DESCRIPTIONS.get(event.type, event.type)}"
    if event.details:
        text += " " + " ".join(event.details)
    return text


def _action_name(item: object) -> str:
    name = getattr(item, "action", None)
    if name is None and isinstance(item, dict):
        name = item.get("action")
    return name if isinstance(name, str) else "?"
