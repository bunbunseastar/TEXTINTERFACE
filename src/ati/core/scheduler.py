"""调度器：没有用户消息时，决定什么时候让角色醒来。

调度器不决定角色醒来之后做什么——那完全由模型决定，包括什么都不做。它只负责：

- 每一轮结束后安排下一次唤醒。间隔优先采用角色自己建议的 next_wake_seconds，
  并限制在用户设置的最短、最长间隔之内；角色没有建议时用默认间隔。
  自主唤醒连续失败（例如断网）时间隔逐次加倍，避免反复请求。
- 用户调整、最小化、恢复窗口时，把这些情况交给角色。多次调整合并成一次，
  并且同样受最短间隔限制，不会因为用户拖动窗口而连续调用模型。
- 检查每日自主调用次数。次数记在 data/autonomy.json，重新启动不会清零，第二天自动重置。
- 遵守用户的控制：暂停、关闭自主活动、免打扰期间都不会自主唤醒；
  用户关闭（隐藏）窗口后也不会自主唤醒，直到用户重新打开窗口。
- 她自己去睡了（1.15.0，见 ati.emotion.slumber）：睡着的时候不自主唤醒；这期间电脑前有人回来、窗口被动了，
  她不知道，不留着等她醒来再说；到了日子的事、学完了、东西给了这些留着，醒来一并告诉她。

用户的消息不经过调度器，随时都会唤醒角色（暂停时除外）。

只在 GUI 主线程中使用。
"""
from __future__ import annotations

import datetime as dt
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ati.body.base import Body
from ati.core.conversation import Turn
from ati.core.events import (
    APP_STARTED,
    HOUSEMATE_SPOKE,
    HOUSEMATE_TOUCHED,
    OVERHEARD,
    SCHEDULED_WAKE,
    USER_MESSAGE,
    OBSERVED_EVENTS,
    QUIET_OBSERVED_EVENTS,
    WINDOW_EVENTS,
    USER_RETURNED,
    CAPABILITY_UNLOCKED,
    WOKE_UP,
    TASK_DUE,
    LEARNING_FINISHED,
    WISH_ANSWERED,
    ALARM_RANG,
    MUSIC_PLAYING,
    SCREEN_SEEN,
    EXTRA_EVENTS,
    Event,
    EventBus,
)
from ati.settings.autonomy_store import AutonomyStore
from ati.settings.manager import AutonomySection

log = logging.getLogger("ati.scheduler")

#: QTimer 能接受的最长时间（毫秒），超过时分段等待
_MAX_TIMER_MS = 2_000_000_000
#: 每日次数用完之后，第二天零点过多少秒再恢复
_AFTER_MIDNIGHT_SECONDS = 5.0

#: 不唤醒的原因（给用户和日志看）
BLOCK_CLOSED = "程序正在退出"
BLOCK_PAUSED = "已暂停"
BLOCK_DISABLED = "自主活动已关闭"
BLOCK_DND = "免打扰中"
BLOCK_BUDGET = "今天的自主调用次数已经用完"
BLOCK_HIDDEN = "窗口被用户关闭了"
BLOCK_ASLEEP = "她睡着了"

#: 这些失败不是「自主唤醒出了问题」，不应该让间隔加倍
#: 用了 recall 这类「结果要尽快告诉角色」的动作之后，隔几秒再醒来一次
FOLLOW_UP_SECONDS = 2.0
#: 再醒来一次的原因里固定的部分（用来认出「这一轮就是这样醒来的」）
FOLLOW_UP_MARK = "，结果在上一次动作的执行结果里。"
FOLLOW_UP_REASON = "你上一次用了 {actions}" + FOLLOW_UP_MARK
#: 两个角色（P25）：同住的她对你说话时，过这么多秒就醒来接话，不等「最短间隔」——
#: 正在聊的一段要接得上。聊多少由「一段最多几个来回」「每天最多几个来回」和每天的调用次数管着
HOUSEMATE_REPLY_SECONDS = 1.0
#: 上网这类要好几步的动作（搜索 → 读网页 → 再读一个）：结果醒来之后又用了它们，最多再这样接着醒几次。
#: 其余的（recall 等）结果醒来之后不再接着醒（避免一直回想下去）。
MAX_FOLLOW_UP_CHAIN = 3
_NOT_A_FAILURE = ("用户暂停了程序", "用户发来了消息", "用户停止了", "自主活动受到限制")


def is_action_follow_up(turn: Turn) -> bool:
    """事件说明前面还有时间和事件名；带这个标记的唤醒专门用于接收动作结果。"""
    return any(FOLLOW_UP_MARK in detail for detail in turn.details)


@dataclass(frozen=True)
class AutonomyStatus:
    """调度器当前的状态，给界面和模型看。"""

    enabled: bool
    paused: bool
    #: 免打扰结束的时间（time.time()）；math.inf 表示直到用户关掉；None 表示没有开启
    dnd_until: float | None
    #: 下一次自主唤醒的时间（time.time()）；None 表示目前不会自主唤醒
    next_wake_at: float | None
    #: 下一次唤醒的原因说明
    next_wake_reason: str
    calls_today: int
    #: 0 表示不限制
    daily_budget: int
    #: 现在不能自主唤醒的原因；None 表示可以
    blocked: str | None
    settings: AutonomySection

    @property
    def remaining_today(self) -> int | None:
        if self.daily_budget <= 0:
            return None
        return max(0, self.daily_budget - self.calls_today)


def format_clock(timestamp: float) -> str:
    return dt.datetime.fromtimestamp(timestamp).strftime("%H:%M:%S")


def format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} 分 {seconds} 秒" if seconds else f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分" if minutes else f"{hours} 小时"



class _LabeledLog(logging.LoggerAdapter):
    """在每一行前面加上「【名字】」。"""

    def process(self, msg, kwargs):
        return f"【{self.extra['label']}】{msg}", kwargs

    def __init__(self, logger: logging.Logger, label: str) -> None:
        super().__init__(logger, {"label": label})

class Scheduler(QObject):
    #: 该唤醒角色了：(tuple[Event, ...])
    wake = Signal(object)
    #: 状态变了（给界面刷新用）
    status_changed = Signal()


    #: 写日志用的（第二个角色的那一份会换成标着她名字的，见 set_log_label）
    _log: "logging.Logger | logging.LoggerAdapter" = log

    def set_log_label(self, label: str) -> None:
        """两个角色写同一个日志时（P24）：这一份写的每一行前面标上「【名字】」。"""
        self._log = _LabeledLog(log, label)
    def __init__(
        self,
        bus: EventBus,
        body: Body,
        settings: AutonomySection,
        store: AutonomyStore | None = None,
        *,
        base_settings: AutonomySection | None = None,
        clock: Callable[[], float] = time.time,
        today: Callable[[], str] = lambda: dt.date.today().isoformat(),
        follow_up_actions: frozenset[str] = frozenset(),
        chain_actions: frozenset[str] = frozenset(),
        can_schedule: Callable[[], bool] = lambda: True,
        asleep: Callable[[], bool] = lambda: False,
        parent: QObject | None = None,
    ) -> None:
        """settings：实际生效的设置；base_settings：只来自 app.toml 的设置（保存时用来比较）。
        asleep：她是不是自己去睡了、还没醒（1.15.0）。睡着时不自主唤醒。
        follow_up_actions：执行成功之后要很快再醒来一次、把结果告诉角色的动作（例如 recall）。
        chain_actions：其中可以连着这样醒来的（最多 MAX_FOLLOW_UP_CHAIN 次，例如上网）。"""
        super().__init__(parent)
        self._follow_up_actions = follow_up_actions | chain_actions
        self._chain_actions = chain_actions
        #: 连着为了接收动作结果醒来了几次
        self._follow_up_chain = 0
        #: 「安排下次醒来的时间」这项能力有没有开放（没有时不采用 next_wake_seconds）
        self._can_schedule = can_schedule
        self.asleep = asleep
        self.link_gate = lambda: None
        self._body = body
        self._settings = settings
        self._base_settings = base_settings or settings
        self._store = store
        self._clock = clock
        self._today = today
        self._closed = False

        self._dnd_until: float | None = None
        self._next_wake_at: float | None = None
        self._next_reason = ""
        #: 下一次唤醒是不是因为有窗口事件在等（而不是到了安排的时间）
        self._wake_for_events = False
        #: 暂停时剩下的等待时间
        self._paused_remaining: float | None = None
        #: 等着交给角色的窗口事件
        self._pending: list[Event] = []
        self._last_wake_at: float | None = None
        self._failures = 0
        self._usage_date = today()
        self._calls_today = store.calls_on(self._usage_date) if store is not None else 0

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timer)
        self._dnd_timer = QTimer(self)
        self._dnd_timer.setSingleShot(True)
        self._dnd_timer.timeout.connect(self._on_dnd_timer)

        bus.published.connect(self._on_event)
        body.signals.paused_changed.connect(self._on_paused_changed)

    # ---- 状态 ----

    @property
    def settings(self) -> AutonomySection:
        return self._settings

    def _now(self) -> float:
        return self._clock()

    def _refresh_day(self) -> None:
        today = self._today()
        if today != self._usage_date:
            self._usage_date = today
            self._calls_today = self._store.calls_on(today) if self._store is not None else 0

    def _dnd_active(self) -> bool:
        if self._dnd_until is None:
            return False
        if self._dnd_until != math.inf and self._now() >= self._dnd_until:
            self._dnd_until = None
            return False
        return True

    def blocked_reason(self, *, ignore_hidden: bool = False) -> str | None:
        """现在不能自主调用模型的原因；可以时返回 None。"""
        self._refresh_day()
        if self._closed:
            return BLOCK_CLOSED
        if self._body.is_paused:
            return BLOCK_PAUSED
        if self.asleep():
            return BLOCK_ASLEEP
        if not self._settings.enabled:
            return BLOCK_DISABLED
        if self._dnd_active():
            return BLOCK_DND
        budget = self._settings.daily_call_budget
        if budget > 0 and self._calls_today >= budget:
            return BLOCK_BUDGET
        if not ignore_hidden and self._body.window_controller.state().hidden_by_user:
            return BLOCK_HIDDEN
        return self.link_gate()

    def follow_wake(self, at: float) -> None:
        if not self._closed and not self._body.is_paused and self.settings.enabled and at > self._now():
            if not self._timer.isActive() or abs((self._next_wake_at or 0) - at) > 1:
                self._schedule(at - self._now(), "接续手机上安排的唤醒。")

    def status(self) -> AutonomyStatus:
        blocked = self.blocked_reason()
        return AutonomyStatus(
            enabled=self._settings.enabled,
            paused=self._body.is_paused,
            dnd_until=self._dnd_until if self._dnd_active() else None,
            next_wake_at=self._next_wake_at if self._timer.isActive() else None,
            next_wake_reason=self._next_reason,
            calls_today=self._calls_today,
            daily_budget=self._settings.daily_call_budget,
            blocked=blocked,
            settings=self._settings,
        )

    def describe_for_model(self) -> str:
        """给模型看的自主活动现状（每次事件都附带）。只陈述事实。"""
        status = self.status()
        settings = status.settings
        lines: list[str] = []
        can_schedule = self._can_schedule()
        if not settings.enabled:
            lines.append(
                "自主活动：用户把它关闭了。你只会在用户发来消息时醒来"
                + ("，next_wake_seconds 现在不起作用。" if can_schedule else "。")
            )
        elif can_schedule:
            lines.append(
                f"自主唤醒的间隔：最短 {settings.min_wake_seconds} 秒，最长 {settings.max_wake_seconds} 秒；"
                f"不写 next_wake_seconds 时按 {settings.default_wake_seconds} 秒。"
            )
        else:
            lines.append(f"自主唤醒：程序大约每 {format_duration(settings.default_wake_seconds)}叫醒你一次。")
        if settings.enabled:
            remaining = status.remaining_today
            if remaining is None:
                lines.append(f"今天已经自主醒来过的模型调用次数：{status.calls_today}（用户没有设置每日上限）。")
            else:
                lines.append(
                    f"今天的自主调用次数：已用 {status.calls_today} 次，上限 {status.daily_budget} 次，还剩 {remaining} 次。"
                    "用完之后，到明天之前你只会在用户发来消息时醒来。"
                )
        if status.dnd_until is not None:
            until = "用户手动关闭为止" if status.dnd_until == math.inf else format_clock(status.dnd_until)
            lines.append(f"免打扰：开启中，持续到 {until}。这期间你不会自主醒来，但用户发来消息时仍然会醒来。")
        return "\n".join(lines)

    # ---- 用户的控制 ----

    def set_enabled(self, enabled: bool) -> None:
        if enabled == self._settings.enabled:
            return
        self.apply_settings(self._settings.model_copy(update={"enabled": enabled}))

    def apply_settings(self, settings: AutonomySection, *, save: bool = True) -> None:
        """使用新的设置。save=True 时保存到 data/autonomy.json。"""
        settings = AutonomySection.model_validate(settings.model_dump())
        was_enabled = self._settings.enabled
        self._settings = settings
        if save and self._store is not None:
            self._store.save(settings, self._base_settings)
        self._log.info(
            "自主活动设置：%s，间隔 %d–%d 秒（默认 %d 秒），每日上限 %s",
            "开启" if settings.enabled else "关闭",
            settings.min_wake_seconds,
            settings.max_wake_seconds,
            settings.default_wake_seconds,
            settings.daily_call_budget or "不限",
        )
        if not settings.enabled:
            self._stop_timer()
        elif not was_enabled:
            self._schedule(settings.default_wake_seconds, "用户刚刚开启了自主活动。")
        elif self._timer.isActive() and self._next_wake_at is not None:
            # 间隔范围变了：已经安排好的唤醒也要落在新范围里
            remaining = max(0.0, self._next_wake_at - self._now())
            limited = min(max(remaining, 0.0), float(settings.max_wake_seconds))
            if limited != remaining:
                self._schedule(limited, self._next_reason)
        self.status_changed.emit()

    def set_do_not_disturb(self, minutes: float | None) -> None:
        """开启免打扰。minutes=None 表示直到用户手动关闭。"""
        self._dnd_timer.stop()
        if minutes is None:
            self._dnd_until = math.inf
            self._log.info("免打扰：开启，直到用户手动关闭")
        else:
            self._dnd_until = self._now() + minutes * 60.0
            self._start_long_timer(self._dnd_timer, minutes * 60.0)
            self._log.info("免打扰：开启 %s，到 %s", format_duration(minutes * 60), format_clock(self._dnd_until))
        self.status_changed.emit()

    def clear_do_not_disturb(self) -> None:
        if self._dnd_until is None:
            return
        self._dnd_until = None
        self._dnd_timer.stop()
        self._log.info("免打扰：结束")
        if self._settings.enabled and not self._timer.isActive():
            self._schedule(self._settings.default_wake_seconds, "免打扰刚刚结束。")
        self.status_changed.emit()

    @property
    def do_not_disturb(self) -> bool:
        return self._dnd_active()

    def wake_now(self, note: str) -> bool:
        """立刻唤醒一次（「自主活动」页的「立即唤醒」）。仍然受暂停、开关、免打扰和每日次数限制。"""
        reason = self.blocked_reason()
        if reason is not None:
            self._log.info("没有立即唤醒：%s", reason)
            return False
        self._fire((Event(SCHEDULED_WAKE, (note,)),))
        return True

    def wake_from_sleep(self, event: Event) -> bool:
        """她睡醒了（1.15.0）：把这件事告诉她。能自主唤醒就马上唤醒一次（连同睡着时攒下的事），返回 True；
        现在不能（暂停、自主活动关了、免打扰、次数用完、窗口被用户关了）就留着，下一次事件时一并告诉她。"""
        if self._closed:
            return False
        reason = self.blocked_reason()
        if reason is not None:
            self._log.info("她睡醒了，但现在不单独唤醒：%s", reason)
            self._pending.append(event)
            if self._settings.enabled and not self._timer.isActive() and not self._body.is_paused:
                self._schedule(self._settings.default_wake_seconds, "你睡醒之后的第一次唤醒。")
            return False
        self._fire((event, *self._pending))
        return True

    def stop(self) -> None:
        """程序退出：不再唤醒角色。"""
        self._closed = True
        self._stop_timer()
        self._dnd_timer.stop()

    # ---- 用量 ----

    @Slot(object)
    def record_call(self, turn: Turn) -> None:
        """角色核心每向模型发出一次自主请求（包括重试）就调用一次。"""
        if turn.event == USER_MESSAGE:
            return
        self._refresh_day()
        self._calls_today += 1
        if self._store is not None:
            self._store.set_calls(self._usage_date, self._calls_today)
        self.status_changed.emit()

    # ---- 安排唤醒 ----

    @Slot(object)
    def on_turn_finished(self, turn: Turn) -> None:
        """每一轮结束后安排下一次唤醒（用户消息那一轮也会重新计时）。"""
        if self._closed:
            return
        settings = self._settings
        autonomous = turn.event != USER_MESSAGE
        if autonomous:
            failed = turn.decision is None and not (turn.failure or "").startswith(_NOT_A_FAILURE)
            self._failures = self._failures + 1 if failed else 0

        suggestion = turn.decision.next_wake_seconds if turn.decision is not None else None
        at = format_clock(turn.at)
        ignored_suggestion = suggestion is not None and not self._can_schedule()
        if ignored_suggestion:
            suggestion = None
        if self._failures and autonomous:
            seconds = min(float(settings.max_wake_seconds), settings.default_wake_seconds * 2.0 ** self._failures)
            reason = (
                f"上一次自主唤醒（{at}）没有得到你的回应，已经连续 {self._failures} 次。"
                f"程序把间隔延长到了 {format_duration(seconds)}。"
            )
        elif ignored_suggestion:
            seconds = float(settings.default_wake_seconds)
            reason = (
                f"上一次（{at}）你写了 next_wake_seconds，但「安排下次醒来的时间」这项能力现在没有开放，"
                f"按默认间隔 {format_duration(seconds)}。"
            )
        elif suggestion is None:
            seconds = float(settings.default_wake_seconds)
            reason = f"上一次（{at}）你没有写 next_wake_seconds，按默认间隔 {format_duration(seconds)}。"
        else:
            seconds = min(max(float(suggestion), float(settings.min_wake_seconds)), float(settings.max_wake_seconds))
            if seconds > suggestion:
                reason = (
                    f"上一次（{at}）你建议 {format_duration(suggestion)} 后醒来，"
                    f"短于允许的最短间隔，按 {format_duration(seconds)}。"
                )
            elif seconds < suggestion:
                reason = (
                    f"上一次（{at}）你建议 {format_duration(suggestion)} 后醒来，"
                    f"长于允许的最长间隔，按 {format_duration(seconds)}。"
                )
            else:
                reason = f"上一次（{at}）你建议 {format_duration(seconds)} 后醒来。"
        if turn.decision is None and not autonomous:
            seconds = float(settings.default_wake_seconds)
            reason = f"上一次（{at}）的事件没有得到你的回应，按默认间隔 {format_duration(seconds)}。"

        follow_up = self._follow_up_for(turn)
        if follow_up is not None:
            seconds, reason = FOLLOW_UP_SECONDS, follow_up

        if not settings.enabled:
            self._stop_timer()
            self.status_changed.emit()
            return
        self._schedule(seconds, reason)
        if self._pending:
            self._pull_in_for_events()

    def _follow_up_for(self, turn: Turn) -> str | None:
        """这一轮用了要尽快知道结果的动作：返回再醒来一次的原因。
        这一轮本身就是这样醒来的，就不再接着醒（避免一直回想下去）；
        只有 chain_actions（上网）可以连着这样醒，最多 MAX_FOLLOW_UP_CHAIN 次。"""
        if not self._follow_up_actions:
            return None
        names = sorted({r.action for r in turn.results if r.ok and r.action in self._follow_up_actions})
        if not names:
            self._follow_up_chain = 0
            return None
        if is_action_follow_up(turn):
            if not set(names) & self._chain_actions or self._follow_up_chain >= MAX_FOLLOW_UP_CHAIN:
                self._follow_up_chain = 0
                return None
            self._follow_up_chain += 1
        else:
            self._follow_up_chain = 1
        return FOLLOW_UP_REASON.format(actions="、".join(names))

    def _schedule(self, seconds: float, reason: str) -> None:
        self._next_wake_at = self._now() + max(0.0, seconds)
        self._next_reason = reason
        self._wake_for_events = False
        self._paused_remaining = None
        if self._body.is_paused:
            self._timer.stop()
            self._paused_remaining = max(0.0, seconds)
        else:
            self._start_long_timer(self._timer, seconds)
        self._log.info("下一次自主唤醒：%s 后（%s）", format_duration(seconds), format_clock(self._next_wake_at))
        self.status_changed.emit()

    def _stop_timer(self) -> None:
        self._timer.stop()
        self._next_wake_at = None
        self._wake_for_events = False

    def _start_long_timer(self, timer: QTimer, seconds: float) -> None:
        timer.start(int(min(max(0.0, seconds) * 1000, _MAX_TIMER_MS)))

    def _pull_in_for_events(self) -> None:
        """有窗口事件在等：最早在「事件发生后稍等片刻」且「离上次自主唤醒满最短间隔」时唤醒。"""
        settings = self._settings
        now = self._now()
        types = {event.type for event in self._pending}
        if HOUSEMATE_SPOKE in types or HOUSEMATE_TOUCHED in types:
            # 她俩正在聊：对方说完就接上（P25 用户反馈：等最短间隔太慢，「都要等到对方下一次唤醒才会接上」）；
            # 被对方碰了窗口也一样（P26）
            earliest = now + HOUSEMATE_REPLY_SECONDS
        else:
            earliest = now + settings.window_event_delay_seconds
            if self._last_wake_at is not None:
                earliest = max(earliest, self._last_wake_at + settings.min_wake_seconds)
        if self._timer.isActive() and self._next_wake_at is not None and self._next_wake_at <= earliest:
            return
        self._next_wake_at = earliest
        if WOKE_UP in types:
            self._next_reason = "你睡醒了。"
        elif ALARM_RANG in types:
            self._next_reason = "你定的闹钟到时间了。"
        elif TASK_DUE in types:
            self._next_reason = "到了你记着的某件事的日子。"
        elif LEARNING_FINISHED in types:
            self._next_reason = "你在后台的一次学习结束了。"
        elif WISH_ANSWERED in types:
            self._next_reason = "你想要的东西有了回音。"
        elif SCREEN_SEEN in types:
            self._next_reason = "用户给你看的屏幕又看了一眼。"
        elif HOUSEMATE_SPOKE in types:
            self._next_reason = "和你住在一起的她对你说话了。"
        elif HOUSEMATE_TOUCHED in types:
            self._next_reason = "和你住在一起的她碰了你的窗口。"
        elif OVERHEARD in types:
            self._next_reason = "你在旁边听到了房间里的话。"
        elif MUSIC_PLAYING in types:
            self._next_reason = "用户在放歌。"
        elif extra := next((item for kind, item in EXTRA_EVENTS.items() if kind in types), None):
            self._next_reason = extra.reason  # 附加包登记的事件（见 ati/addons.py）
        elif CAPABILITY_UNLOCKED in types:
            self._next_reason = "用户给你开放了新的能力。"
        elif USER_RETURNED in types and not types & WINDOW_EVENTS:
            self._next_reason = "电脑前好像有人回来了。"
        else:
            self._next_reason = "用户操作了窗口。"
        self._wake_for_events = True
        self._start_long_timer(self._timer, earliest - now)
        self.status_changed.emit()

    @Slot()
    def _on_timer(self) -> None:
        if self._closed:
            return
        if self._next_wake_at is not None and self._now() < self._next_wake_at - 0.05:
            # 很长的等待被分成几段，还没到时间
            self._start_long_timer(self._timer, self._next_wake_at - self._now())
            return
        reason = self.blocked_reason()
        if reason is not None:
            self._on_blocked(reason)
            return
        events = list(self._pending)
        if not self._wake_for_events or not events:
            events.append(Event(SCHEDULED_WAKE, (self._next_reason,) if self._next_reason else ()))
        self._fire(tuple(events))

    def _fire(self, events: tuple[Event, ...]) -> None:
        self._pending.clear()
        self._stop_timer()
        self._next_reason = ""
        self._last_wake_at = self._now()
        self._log.info("自主唤醒：%s", "、".join(event.type for event in events))
        self.wake.emit(events)
        self.status_changed.emit()

    def _on_blocked(self, reason: str) -> None:
        if reason == self.link_gate():
            self._schedule(15, "等待手机的自主活动，断开后接续。")
            return
        self._log.info("到了唤醒时间，但没有唤醒：%s", reason)
        self._stop_timer()
        if reason == BLOCK_BUDGET:
            tomorrow = dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), dt.time())
            wait = tomorrow.timestamp() - self._now() + _AFTER_MIDNIGHT_SECONDS
            self._schedule(wait, "新的一天开始了，自主调用次数已经重置。")
        self.status_changed.emit()

    # ---- 事件 ----

    @Slot(object)
    def _on_event(self, event: Event) -> None:
        if self._closed:
            return
        if event.type == APP_STARTED:
            if self._settings.wake_on_start and self.blocked_reason() is None:
                # 启动时已经在等的事（例如到了日子的事项）一并告诉她
                QTimer.singleShot(0, lambda: self._fire((event, *self._pending)) if not self._closed else None)
            elif self._settings.enabled:
                self._schedule(self._settings.default_wake_seconds, "程序启动后的第一次唤醒。")
            return
        if event.type in OBSERVED_EVENTS:
            extra = EXTRA_EVENTS.get(event.type)
            if self.asleep() and (
                event.type in WINDOW_EVENTS or event.type in (USER_RETURNED, MUSIC_PLAYING, SCREEN_SEEN, OVERHEARD)
                or (extra is not None and extra.lost_when_asleep)
            ):
                return  # 她睡着了，不知道这些；不留到醒来再说
            self._pending.append(event)
            if event.type not in QUIET_OBSERVED_EVENTS and self.blocked_reason(ignore_hidden=True) is None:
                self._pull_in_for_events()

    def hold(self, event: Event) -> None:
        """记下一件事，不为它唤醒（P25：旁听到的话、聊够了以后对方说的话）。下一次醒来、或者用户对她说话时一并告诉她。"""
        if self._closed:
            return
        if self.asleep() and event.type == OVERHEARD:
            return  # 她睡着了，没听到
        self._pending.append(event)

    def take_pending(self) -> list[Event]:
        """把还没交给角色的窗口事件、环境事件拿走（用户消息那一轮会一并告诉角色）。"""
        events, self._pending = self._pending, []
        if self._wake_for_events:
            # 这次唤醒本来就是为了这些事件；用户消息那一轮结束后会重新安排
            self._stop_timer()
        return events

    @Slot(bool)
    def _on_paused_changed(self, paused: bool) -> None:
        if self._closed:
            return
        if paused:
            if self._timer.isActive() and self._next_wake_at is not None:
                self._paused_remaining = max(0.0, self._next_wake_at - self._now())
            self._timer.stop()
            self._log.info("暂停：自主唤醒停止")
        else:
            remaining = self._paused_remaining
            self._paused_remaining = None
            if self._settings.enabled:
                if remaining is None:
                    self._schedule(self._settings.default_wake_seconds, "用户刚刚取消了暂停。")
                else:
                    self._schedule(remaining, self._next_reason)
        self.status_changed.emit()

    @Slot()
    def _on_dnd_timer(self) -> None:
        if self._dnd_until is not None and self._dnd_until != math.inf and self._now() < self._dnd_until - 0.05:
            self._start_long_timer(self._dnd_timer, self._dnd_until - self._now())
            return
        self.clear_do_not_disturb()
