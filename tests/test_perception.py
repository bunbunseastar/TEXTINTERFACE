"""环境感知（Phase 6）：时间、电脑空闲状态、动作 get_time / get_idle_state、IdleMonitor 的去重和限频。

空闲时间用假的来源（不读真实电脑），时间用假的时钟。
"""
from __future__ import annotations

import datetime as dt
import sys

from ati.actions.registry import ActionRegistry
from ati.core.environment import (
    GET_IDLE_STATE,
    GET_TIME,
    WEEKDAYS,
    Environment,
    IdleMonitor,
    register_environment_actions,
    system_idle_seconds,
)
from ati.core.events import USER_RETURNED, EventBus

# 2026-12-04 15:20:30（本地时间）
NOW = dt.datetime(2026, 12, 4, 15, 20, 30).timestamp()


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_environment(idle=lambda: 12.0, last=lambda: None, clock=None, away=300) -> Environment:
    return Environment(away_after_seconds=away, last_user_message_at=last, idle_source=idle, clock=clock or Clock())


def test_time_data():
    clock = Clock(NOW - 3700)
    environment = make_environment(clock=clock)
    clock.now = NOW
    data = environment.time_data()
    assert data.now == "2026-12-04 15:20:30" and data.date == "2026-12-04" and data.time == "15:20:30"
    assert data.weekday == WEEKDAYS[dt.date(2026, 12, 4).weekday()] == "星期五"
    assert data.uptime_seconds == 3700 and data.uptime
    assert data.timezone.startswith("UTC")


def test_idle_data_present_and_away():
    environment = make_environment(idle=lambda: 12.4, last=lambda: NOW - 90)
    data = environment.idle_data()
    assert data.supported and data.idle_seconds == 12 and data.user_away is False
    assert data.last_user_message_seconds_ago == 90 and data.last_user_message == "12-04 15:19"

    away = make_environment(idle=lambda: 900.0).idle_data()
    assert away.user_away is True and away.last_user_message is None and away.last_user_message_seconds_ago is None


def test_idle_data_when_unknown():
    data = make_environment(idle=lambda: None).idle_data()
    assert data.supported is False and data.idle_seconds is None and data.user_away is None
    assert "不知道" in data.idle


def test_describe_only_what_is_granted():
    environment = make_environment(idle=lambda: 900.0)
    assert environment.describe_for_model(show_time=False, show_idle=False) == ""
    time_only = environment.describe_for_model(show_time=True, show_idle=False)
    assert "2026-12-04 星期五 15:20:30" in time_only and "电脑前" not in time_only
    idle_only = environment.describe_for_model(show_time=False, show_idle=True)
    assert "可能不在电脑前" in idle_only and "2026" not in idle_only
    assert "读不到" in make_environment(idle=lambda: None).describe_for_model(show_time=False, show_idle=True)
    assert "最近一次键盘或鼠标操作" in make_environment().describe_for_model(show_time=False, show_idle=True)


def test_actions_are_registered_and_return_data(qapp):
    registry = ActionRegistry()
    environment = make_environment(idle=lambda: 30.0)
    register_environment_actions(registry, environment)
    assert registry.names() == [GET_TIME, GET_IDLE_STATE]
    # 只有状态，不读内容
    assert "不知道操作的内容" in registry.get(GET_IDLE_STATE).description


def test_actions_run_through_the_executor(rig, wait_until):
    from agent_rig import act

    r = rig()
    register_environment_actions(r.executor.registry, make_environment(idle=lambda: 42.0))
    for name in (GET_TIME, GET_IDLE_STATE):
        r.executor.permissions.set_enabled(name, True)
    results = []
    r.executor.action_finished.connect(results.append)
    r.executor.submit([act(GET_TIME), act(GET_IDLE_STATE)])
    assert wait_until(lambda: len(results) == 2)
    assert [result.status for result in results] == ["ok", "ok"]
    assert results[0].data["date"] == "2026-12-04" and results[1].data["idle_seconds"] == 42


def test_system_idle_seconds_is_a_number_or_none():
    value = system_idle_seconds()
    if sys.platform == "win32":
        assert value is None or value >= 0
    else:
        assert value is None


# ---- IdleMonitor ----


class Idle:
    def __init__(self) -> None:
        self.value: float | None = 0.0

    def __call__(self) -> float | None:
        return self.value


def make_monitor(qapp, *, enabled=lambda: True, min_interval=600.0):
    clock = Clock()
    idle = Idle()
    environment = make_environment(idle=idle, clock=clock)
    bus = EventBus()
    published = []
    bus.published.connect(published.append)
    monitor = IdleMonitor(bus, environment, enabled=enabled, min_interval_seconds=min_interval, clock=clock)
    return monitor, clock, idle, published


def test_user_returned_once_after_being_away(qapp):
    monitor, clock, idle, published = make_monitor(qapp)
    idle.value = 100.0
    monitor.poll()
    assert not monitor.away
    clock.now += 400
    idle.value = 500.0
    monitor.poll()
    assert monitor.away and published == []
    monitor.poll()  # 还是没有人：不重复
    clock.now += 60
    idle.value = 2.0
    monitor.poll()
    assert not monitor.away
    assert [event.type for event in published] == [USER_RETURNED]
    assert "不知道是谁、做了什么" in published[0].details[0]
    # 有人在：不再发
    monitor.poll()
    assert len(published) == 1


def test_user_returned_is_throttled(qapp):
    monitor, clock, idle, published = make_monitor(qapp, min_interval=600.0)

    def away_and_back(minutes_away: float) -> None:
        idle.value = 400.0
        monitor.poll()
        clock.now += minutes_away * 60
        idle.value = 1.0
        monitor.poll()

    away_and_back(7)
    clock.now += 60
    away_and_back(1)  # 离上一次不到 10 分钟：不告诉她
    assert len(published) == 1
    clock.now += 700
    away_and_back(7)
    assert len(published) == 2


def test_user_returned_is_not_told_without_the_capability(qapp):
    monitor, clock, idle, published = make_monitor(qapp, enabled=lambda: False)
    idle.value = 400.0
    monitor.poll()
    clock.now += 100
    idle.value = 1.0
    monitor.poll()
    assert published == [] and not monitor.away


def test_monitor_does_not_start_without_idle_source(qapp):
    clock = Clock()
    environment = make_environment(idle=lambda: None, clock=clock)
    monitor = IdleMonitor(EventBus(), environment, enabled=lambda: True, clock=clock)
    monitor.start()
    assert not monitor._timer.isActive()
    monitor.poll()  # 读不到也不出错
    assert not monitor.away
