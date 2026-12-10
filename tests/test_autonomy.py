"""Phase 4 自主活动：事件、调度器、每日次数、免打扰、用户消息优先、失败退避、只记录的事件。

「模型」由按脚本返回内容的假后端扮演（见 agent_rig.py）。这里检查的是：程序在什么时候
叫醒角色、叫醒时告诉它什么、什么时候绝不调用模型——不是模型醒来之后说了什么。

调度器的时钟由测试手动推进（FakeClock），到点时直接调用调度器的计时器回调，
所以不需要真的等上几分钟。
"""
from __future__ import annotations

import json
import math
import time

import pytest
from agent_rig import SILENCE, act, decision, say

from ati.core.agent import FAILURE_STOPPED, FAILURE_YIELDED, PENDING_CANCELLED_NOTICE
from ati.core.events import (
    HOUSEMATE_SPOKE,
    ACTION_COMPLETED,
    APP_SHUTDOWN,
    APP_STARTED,
    SCHEDULED_WAKE,
    USER_MESSAGE,
    WINDOW_MINIMIZED,
    WINDOW_RESIZED,
    WINDOW_RESTORED,
    Event,
    primary_type,
)
from ati.core.scheduler import BLOCK_BUDGET, BLOCK_DISABLED, BLOCK_DND, BLOCK_HIDDEN, BLOCK_PAUSED, HOUSEMATE_REPLY_SECONDS
from ati.llm.base import LLMProviderError
from ati.settings import AutonomySection
from ati.settings.autonomy_store import AutonomyStore

AUTH_ERROR = LLMProviderError("[测试] 密钥无效", kind="auth")


class FakeClock:
    def __init__(self, start: float | None = None) -> None:
        self.now = start if start is not None else time.time()

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def autonomy(**overrides) -> AutonomySection:
    values = dict(wake_on_start=False, min_wake_seconds=60, default_wake_seconds=300, max_wake_seconds=3600)
    values.update(overrides)
    return AutonomySection(**values)


@pytest.fixture
def auto_rig(rig, tmp_path):
    """带调度器的测试台。返回 (rig, clock)。"""

    def _make(*steps, settings: AutonomySection | None = None, store: bool = True, **options):
        clock = FakeClock()
        r = rig(
            *steps,
            autonomy=settings or autonomy(),
            store=AutonomyStore(tmp_path) if store else None,
            wall_clock=clock,
            **options,
        )
        return r, clock

    return _make


def seconds_until_wake(r, clock) -> float | None:
    status = r.scheduler.status()
    return None if status.next_wake_at is None else status.next_wake_at - clock.now


def fire(r, clock) -> None:
    """把时钟推进到下一次唤醒的时间，并触发调度器的计时器。"""
    wait = seconds_until_wake(r, clock)
    assert wait is not None, "没有安排下一次唤醒"
    clock.advance(wait + 0.1)
    r.scheduler._on_timer()


def settled(r) -> bool:
    return r.settled() and r.agent.pending_events == 0


# ---- 事件 ----


def test_record_only_events_do_not_wake():
    assert Event(SCHEDULED_WAKE).wakes and Event(WINDOW_RESIZED).wakes and Event(APP_STARTED).wakes
    assert not Event(ACTION_COMPLETED).wakes
    assert not Event(APP_SHUTDOWN).wakes


def test_primary_type_prefers_the_more_specific_event():
    assert primary_type([Event(SCHEDULED_WAKE), Event(WINDOW_RESIZED)]) == WINDOW_RESIZED
    assert primary_type([Event(WINDOW_RESIZED), Event(WINDOW_RESTORED)]) == WINDOW_RESTORED
    assert primary_type([Event(SCHEDULED_WAKE), Event(APP_STARTED)]) == APP_STARTED
    assert primary_type([]) == SCHEDULED_WAKE


# ---- 设置与保存 ----


def test_interval_settings_must_be_ordered():
    with pytest.raises(ValueError):
        AutonomySection(min_wake_seconds=600, default_wake_seconds=300)
    with pytest.raises(ValueError):
        AutonomySection(default_wake_seconds=7200, max_wake_seconds=3600)
    with pytest.raises(ValueError):
        AutonomySection(min_wake_seconds=1)  # 低于下限：不允许把间隔设得太短
    with pytest.raises(ValueError):
        AutonomySection(daily_call_budget=-1)


def test_store_overlays_saved_settings_and_keeps_only_differences(tmp_path):
    store = AutonomyStore(tmp_path)
    base = AutonomySection()
    assert store.apply(base) == base  # 没有文件：完全按 app.toml

    changed = base.model_copy(update={"enabled": False, "default_wake_seconds": 600})
    store.save(changed, base)
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["settings"] == {"enabled": False, "default_wake_seconds": 600}
    assert store.apply(base) == changed


def test_store_ignores_broken_or_invalid_content(tmp_path):
    store = AutonomyStore(tmp_path)
    base = AutonomySection()
    store.path.write_text("{不是 JSON", encoding="utf-8")
    assert store.apply(base) == base and store.problem
    assert store.calls_on("2026-12-04") == 0

    store.path.write_text(json.dumps({"settings": {"min_wake_seconds": 5000, "nonsense": 1}}), encoding="utf-8")
    assert store.apply(base) == base and "不合法" in store.problem

    store.path.write_text(json.dumps({"settings": {"nonsense": 1, "enabled": False}}), encoding="utf-8")
    assert store.apply(base).enabled is False and store.problem == ""


def test_daily_calls_survive_restart_and_reset_next_day(tmp_path):
    store = AutonomyStore(tmp_path)
    store.set_calls("2026-12-04", 7)
    assert AutonomyStore(tmp_path).calls_on("2026-12-04") == 7
    assert AutonomyStore(tmp_path).calls_on("2026-12-05") == 0


# ---- 安排下一次唤醒 ----


@pytest.mark.parametrize(
    ("suggested", "expected", "words"),
    [
        (900, 900, "你建议"),
        (5, 60, "短于允许的最短间隔"),
        (99999, 3600, "长于允许的最长间隔"),
        (None, 300, "没有写 next_wake_seconds"),
    ],
)
def test_next_wake_follows_suggestion_within_limits(auto_rig, wait_until, suggested, expected, words):
    extra = {} if suggested is None else {"next_wake_seconds": suggested}
    r, clock = auto_rig(decision(**extra))
    r.send("[测试] 用户消息")
    assert wait_until(lambda: settled(r))

    assert seconds_until_wake(r, clock) == pytest.approx(expected)
    assert words in r.scheduler.status().next_wake_reason


def test_scheduled_wake_calls_model_with_the_facts(auto_rig, wait_until, tmp_path):
    r, clock = auto_rig(decision(next_wake_seconds=120), SILENCE)
    r.send("[测试] 用户消息")
    assert wait_until(lambda: settled(r))

    fire(r, clock)
    assert wait_until(lambda: len(r.provider.requests) == 2 and settled(r))

    turn = r.agent.conversation.turns[-1]
    assert turn.event == SCHEDULED_WAKE and turn.decision is not None and turn.decision.is_silent
    message = r.last_user_message()
    assert "类型：scheduled_wake" in message
    assert "到了自主唤醒的时间" in message
    assert "你建议 2 分钟 后醒来" in message  # 为什么在这个时间醒来
    assert "自主活动" in message and "还剩 150 次" in message  # 组装请求时还没有算上这一次
    # 保持沉默：窗口里什么也没有多出来，也没有程序提示
    assert r.notices == []
    # 用户消息那一轮不算自主调用；这次自主唤醒算一次，并且记进文件
    assert r.scheduler.status().calls_today == 1
    assert json.loads((tmp_path / "autonomy.json").read_text(encoding="utf-8"))["usage"]["calls"] == 1
    # 下一次唤醒已经安排好
    assert seconds_until_wake(r, clock) == pytest.approx(300)


def test_autonomous_decision_can_act(auto_rig, wait_until):
    r, clock = auto_rig(decision(say("[测试] 自主输出"), act("resize_window", width=500, height=300)))
    r.scheduler.wake_now("[测试] 手动唤醒")
    assert wait_until(lambda: settled(r) and r.shown() == "[测试] 自主输出")
    state = r.body.observe()
    assert (state.window.width, state.window.height) == (500, 300)


def test_finished_actions_do_not_trigger_more_model_calls(auto_rig, wait_until, qapp):
    """动作完成只记录，不会再次调用模型：不会出现「动作完成 → 调用模型 → 又有动作完成」的循环。"""
    r, clock = auto_rig(decision(say("[测试] 一句话"), act("set_font_size", size=18)))
    r.scheduler.wake_now("[测试] 手动唤醒")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)

    r.bus.publish(Event(ACTION_COMPLETED))
    r.bus.publish(Event(APP_SHUTDOWN))
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        qapp.processEvents()
    assert len(r.provider.requests) == 1


def test_app_started_wakes_only_when_allowed(auto_rig, wait_until):
    r, clock = auto_rig(settings=autonomy(wake_on_start=True))
    r.bus.publish(Event(APP_STARTED))
    assert wait_until(lambda: len(r.provider.requests) == 1 and settled(r))
    assert r.agent.conversation.turns[-1].event == APP_STARTED

    quiet, quiet_clock = auto_rig(settings=autonomy(wake_on_start=False))
    quiet.bus.publish(Event(APP_STARTED))
    assert seconds_until_wake(quiet, quiet_clock) == pytest.approx(300)
    assert quiet.provider.requests == []


# ---- 用户的控制 ----


def test_daily_budget_stops_autonomous_calls(auto_rig, wait_until):
    r, clock = auto_rig(settings=autonomy(daily_call_budget=1))
    r.scheduler.wake_now("[测试] 第一次")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    assert r.scheduler.blocked_reason() == BLOCK_BUDGET
    assert r.scheduler.wake_now("[测试] 第二次") is False

    fire(r, clock)
    assert len(r.provider.requests) == 1
    # 次数用完后安排在明天零点之后
    assert "新的一天" in r.scheduler.status().next_wake_reason

    # 用户的消息不受每日次数限制
    r.send("[测试] 用户消息")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 2)


def test_budget_resets_on_a_new_day(auto_rig, wait_until, tmp_path):
    day = {"value": "2026-12-04"}
    r, clock = auto_rig(settings=autonomy(daily_call_budget=1), today=lambda: day["value"])
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    assert r.scheduler.blocked_reason() == BLOCK_BUDGET
    day["value"] = "2026-12-05"
    assert r.scheduler.blocked_reason() is None
    assert r.scheduler.status().calls_today == 0


def test_do_not_disturb_blocks_wakes_but_not_user_messages(auto_rig, wait_until):
    r, clock = auto_rig()
    r.scheduler.set_do_not_disturb(30)
    assert r.scheduler.blocked_reason() == BLOCK_DND
    assert r.scheduler.wake_now("[测试]") is False

    r.send("[测试] 用户消息")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    assert "免打扰：开启中" in r.last_user_message()

    fire(r, clock)  # 用户消息那一轮之后安排的唤醒：免打扰中，不调用
    assert len(r.provider.requests) == 1

    clock.advance(31 * 60)
    assert r.scheduler.blocked_reason() is None  # 到时间自动结束


def test_do_not_disturb_until_turned_off(auto_rig):
    r, clock = auto_rig()
    r.scheduler.set_do_not_disturb(None)
    clock.advance(10 * 24 * 3600)
    assert r.scheduler.status().dnd_until == math.inf
    r.scheduler.clear_do_not_disturb()
    assert r.scheduler.blocked_reason() is None
    assert seconds_until_wake(r, clock) == pytest.approx(300)


def test_disabling_autonomy_stops_the_timer_and_is_saved(auto_rig, tmp_path):
    r, clock = auto_rig()
    r.bus.publish(Event(APP_STARTED))
    assert seconds_until_wake(r, clock) is not None

    r.scheduler.set_enabled(False)
    assert seconds_until_wake(r, clock) is None
    assert r.scheduler.blocked_reason() == BLOCK_DISABLED
    assert AutonomyStore(tmp_path).apply(autonomy()).enabled is False

    r.scheduler.set_enabled(True)
    assert seconds_until_wake(r, clock) == pytest.approx(300)
    assert AutonomyStore(tmp_path).apply(autonomy()).enabled is True


def test_pause_stops_wakes_and_resumes_the_remaining_wait(auto_rig, qapp):
    r, clock = auto_rig()
    r.bus.publish(Event(APP_STARTED))
    clock.advance(100)
    r.body.set_paused(True)
    assert r.scheduler.blocked_reason() == BLOCK_PAUSED
    assert not r.scheduler._timer.isActive()
    assert r.scheduler.wake_now("[测试]") is False

    clock.advance(10_000)
    r.body.set_paused(False)
    assert seconds_until_wake(r, clock) == pytest.approx(200)
    assert r.provider.requests == []


def test_window_closed_by_user_blocks_wakes_until_reopened(auto_rig, wait_until):
    r, clock = auto_rig(settings=autonomy(window_event_delay_seconds=0.0))
    r.body.window.close_to_tray = True
    r.body.window.close()
    assert r.body.window_controller.state().hidden_by_user
    assert r.scheduler.blocked_reason() == BLOCK_HIDDEN
    assert r.scheduler.wake_now("[测试]") is False

    r.body.window_controller.show()  # 用户从托盘重新打开窗口
    assert r.scheduler.blocked_reason() is None
    fire(r, clock)
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    turn = r.agent.conversation.turns[-1]
    assert turn.event == WINDOW_RESTORED
    assert "关闭了窗口，刚刚把它重新打开了" in r.last_user_message()


# ---- 用户消息优先 ----


def test_user_message_takes_over_a_pending_autonomous_request(auto_rig, wait_until):
    r, clock = auto_rig(decision(say("[测试] 自主输出")), decision(say("[测试] 回应用户")), delay=2.0)
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: r.agent.state == "thinking")

    r.send("[测试] 用户消息")
    assert wait_until(lambda: settled(r), timeout_ms=8000)

    autonomous, answered = r.agent.conversation.turns[-2:]
    assert autonomous.event == SCHEDULED_WAKE and autonomous.failure == FAILURE_YIELDED
    assert answered.event == USER_MESSAGE and answered.decision is not None
    # 被放弃的那次唤醒的输出没有出现在窗口里
    assert "[测试] 自主输出" not in r.shown()
    assert r.notices == []
    # 让给用户不算自主唤醒出了问题：间隔不加倍
    assert r.scheduler._failures == 0


def test_user_message_cuts_autonomous_actions_short(auto_rig, wait_until):
    r, clock = auto_rig(
        decision(say("[测试] 先说一句"), act("wait", seconds=30), say("[测试] 等完再说")),
        decision(say("[测试] 回应用户")),
    )
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: r.agent._running_action is not None and r.agent._running_action[2] == "wait")

    r.send("[测试] 用户消息")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 2, timeout_ms=5000)
    assert "[测试] 等完再说" not in r.shown()
    assert r.shown().endswith("[测试] 回应用户")
    autonomous = r.agent.conversation.turns[-2]
    assert [result.status for result in autonomous.results] == ["ok", "cancelled", "cancelled"]


def test_window_events_are_folded_into_the_user_message(auto_rig, wait_until):
    r, clock = auto_rig()
    r.bus.publish(Event(WINDOW_MINIMIZED))
    assert r.scheduler.status().next_wake_reason == "用户操作了窗口。"

    r.send("[测试] 用户消息")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    message = r.last_user_message()
    assert "在这之前还发生了" in message and "用户把窗口最小化了" in message
    # 已经告诉过角色了，不会再为它单独唤醒一次
    assert r.scheduler._pending == []
    assert r.scheduler.status().next_wake_reason != "用户操作了窗口。"


def test_window_events_wake_after_a_short_delay_and_respect_min_interval(auto_rig, wait_until):
    r, clock = auto_rig(settings=autonomy(window_event_delay_seconds=3.0))
    r.bus.publish(Event(WINDOW_RESIZED, ("[测试] 从 360×240 变成 500×300。",)))
    assert seconds_until_wake(r, clock) == pytest.approx(3.0)
    # 拖动窗口产生的连续变化合并成一次
    r.bus.publish(Event(WINDOW_RESIZED, ("[测试] 又变成 520×310。",)))
    fire(r, clock)
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    message = r.last_user_message()
    assert message.count("用户调整了窗口的大小") == 2

    # 刚刚醒来过：再有窗口事件，也要等满最短间隔
    r.bus.publish(Event(WINDOW_MINIMIZED))
    assert seconds_until_wake(r, clock) == pytest.approx(60, abs=0.5)


def test_housemate_talking_wakes_her_without_the_min_interval(auto_rig, wait_until):
    # P25 用户反馈：她俩聊天要接得上，对方说完约 1 秒就醒，不等「最短间隔」
    r, clock = auto_rig(settings=autonomy(window_event_delay_seconds=3.0))
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    r.bus.publish(Event(WINDOW_MINIMIZED))
    assert seconds_until_wake(r, clock) == pytest.approx(60, abs=0.5)  # 窗口事件还是要等
    r.bus.publish(Event(HOUSEMATE_SPOKE, ("[测试] 乙乙对你说了一句话。",), heard=("[测试] 在吗",)))
    assert seconds_until_wake(r, clock) == pytest.approx(HOUSEMATE_REPLY_SECONDS, abs=0.1)
    fire(r, clock)
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 2)
    message = r.last_user_message()
    assert "[测试] 在吗" in message and "用户把窗口最小化了" in message  # 等着的窗口事件一并告诉她
    # 暂停时不醒
    r.body.set_paused(True)
    r.bus.publish(Event(HOUSEMATE_SPOKE, ("[测试] 又说了一句。",), heard=("[测试] 还在吗",)))
    assert seconds_until_wake(r, clock) is None


# ---- 失败与停止 ----


def test_failed_autonomous_wakes_back_off_and_notify_once(auto_rig, wait_until):
    r, clock = auto_rig(AUTH_ERROR, AUTH_ERROR, AUTH_ERROR)
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 1)
    assert seconds_until_wake(r, clock) == pytest.approx(600)
    assert len(r.notices) == 1 and "自主活动时发生" in r.notices[0]

    fire(r, clock)
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 2)
    assert seconds_until_wake(r, clock) == pytest.approx(1200)
    assert len(r.notices) == 1  # 同样的错误不再在窗口里重复提示

    fire(r, clock)
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 3)
    assert seconds_until_wake(r, clock) == pytest.approx(2400)


def test_backoff_is_capped_and_cleared_by_success(auto_rig, wait_until):
    r, clock = auto_rig(AUTH_ERROR, AUTH_ERROR, AUTH_ERROR, SILENCE, settings=autonomy(max_wake_seconds=1000))
    r.scheduler.wake_now("[测试]")
    for count in (2, 3):
        assert wait_until(lambda: settled(r) and len(r.provider.requests) == count - 1)
        fire(r, clock)
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 3)
    assert seconds_until_wake(r, clock) == pytest.approx(1000)
    fire(r, clock)
    assert wait_until(lambda: settled(r) and len(r.provider.requests) == 4)
    assert r.scheduler._failures == 0
    assert seconds_until_wake(r, clock) == pytest.approx(300)


def test_stop_cancels_a_pending_autonomous_request(auto_rig, wait_until):
    r, clock = auto_rig(decision(say("[测试] 不应出现")), delay=2.0)
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: r.agent.state == "thinking")
    r.agent.stop_current()
    assert r.agent.state == "idle"
    assert r.agent.conversation.turns[-1].failure == FAILURE_STOPPED
    assert wait_until(lambda: r.provider.cancelled == 1, timeout_ms=4000)
    assert "[测试] 不应出现" not in r.shown()
    assert r.notices == []


def test_pause_cancels_autonomous_request_without_user_notice(auto_rig, wait_until):
    r, clock = auto_rig(decision(say("[测试] 不应出现")), delay=2.0)
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: r.agent.state == "thinking")
    r.body.set_paused(True)
    assert r.agent.state == "idle"
    assert PENDING_CANCELLED_NOTICE not in r.notices
    assert wait_until(lambda: r.provider.cancelled == 1, timeout_ms=4000)
    assert len(r.provider.requests) == 1


def test_gate_is_checked_before_every_autonomous_request(auto_rig, wait_until):
    """自主唤醒的重试也要先问调度器：中途开启了免打扰，就不再重试。"""
    retryable = LLMProviderError("[测试] 连不上", kind="connection", retryable=True)
    r, clock = auto_rig(retryable, SILENCE, max_retries=2, delay=0.3)
    r.scheduler.wake_now("[测试]")
    assert wait_until(lambda: len(r.provider.requests) == 1)
    r.scheduler.set_do_not_disturb(30)
    assert wait_until(lambda: settled(r))
    assert len(r.provider.requests) == 1
    assert r.agent.conversation.turns[-1].failure.startswith("自主活动受到限制")
