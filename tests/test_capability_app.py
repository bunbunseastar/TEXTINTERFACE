"""能力和环境感知接进程序之后：

- 没有开放的能力：动作协议里没有、被动感知里没有、用了会被拒绝；
- 运行中开放新能力：叫醒她一次，如实告诉她工具的用法和限制，她可以马上去用；
- 收回能力：不单独叫醒她，下一次事件一并告诉她；
- 不开放「安排下次醒来的时间」时，next_wake_seconds 不起作用；
- 开发者面板「能力」页。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.actions.schemas import CODE_NOT_GRANTED
from ati.core.capabilities import FILENAME, SCHEDULE_WAKE, capabilities_up_to
from ati.core.events import CAPABILITY_REVOKED, CAPABILITY_UNLOCKED
from ati.settings import AutonomySection, PermissionsConfig
from ati.settings.manager import CapabilitiesSection
from test_app_smoke import ALLOW_ALL, make_settings, send, settled

WITH_ENVIRONMENT = PermissionsConfig(
    actions={**ALLOW_ALL.actions, "get_time": True, "get_idle_state": True, "remember": True, "recall": True, "finish_task": True}
)
AUTONOMY_ON = AutonomySection(
    enabled=True,
    wake_on_start=False,
    default_wake_seconds=3600,
    min_wake_seconds=60,
    window_event_delay_seconds=0.2,
)


def settings_at(tmp_path, level: str, **options):
    settings = make_settings(tmp_path, permissions=options.pop("permissions", WITH_ENVIRONMENT), **options)
    app = settings.app.model_copy(update={"capabilities": CapabilitiesSection(initial_level=level)})
    return dataclasses.replace(settings, app=app)


@pytest.fixture
def make_app(qapp):
    from ati.app import AtiApplication

    created: list[AtiApplication] = []

    def _make(settings, **kwargs) -> AtiApplication:
        app = AtiApplication(settings, qapp, use_tray=False, **kwargs)
        created.append(app)
        app.start()
        qapp.processEvents()
        return app

    yield _make
    for app in created:
        app.shutdown()
    qapp.processEvents()


def request_text(provider: ScriptedProvider, index: int = -1) -> str:
    return provider.requests[index].messages[-1].content


def system_text(provider: ScriptedProvider, index: int = -1) -> str:
    return provider.requests[index].messages[0].content


def finished(app, count: int):
    return lambda: len(app.conversation.finished_turns()) == count and settled(app)


def test_everything_is_granted_by_default(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_ENVIRONMENT))
    assert app.capabilities.level == "L5"
    provider = ScriptedProvider(decision(act("get_time"), act("get_idle_state")))
    app.runner.set_provider(provider)
    send(app, "[测试] 现在几点")
    assert wait_until(finished(app, 1))
    system, message = system_text(provider), request_text(provider)
    for name in ("get_time", "get_idle_state", "move_window", "remember"):
        assert f"- {name}：" in system
    assert "next_wake_seconds" in system
    assert "周围" in message and "身体状态" in message and "电脑前有没有人" in message
    results = app.conversation.finished_turns()[0].results
    assert [r.status for r in results] == ["ok", "ok"] and "weekday" in results[0].data


def test_level_zero_has_only_text(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path, "L0"))
    provider = ScriptedProvider(decision(say("[测试] 好"), act("move_window", x=50, y=50)))
    app.runner.set_provider(provider)
    send(app, "[测试] 你好")
    assert wait_until(finished(app, 1))
    system, message = system_text(provider), request_text(provider)
    assert "- type_text：" in system and "- move_window：" not in system and "- get_time：" not in system
    # 不能安排醒来时间时，协议里不提 next_wake_seconds
    assert "next_wake_seconds" not in system
    # 被动感知跟着能力走：没有身体状态、没有周围
    assert "身体状态" not in message and "周围" not in message
    results = app.conversation.finished_turns()[0].results
    assert results[0].status == "ok"
    assert results[1].status == "denied" and results[1].code == CODE_NOT_GRANTED


def test_unlocking_a_capability_wakes_her_with_the_facts(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path, "L0", autonomy=AUTONOMY_ON))
    provider = ScriptedProvider(decision(act("move_window", x=60, y=70)))
    app.runner.set_provider(provider)

    app.capabilities.set_granted("move_window", True)
    assert wait_until(finished(app, 1), timeout_ms=8000)
    turn = app.conversation.finished_turns()[0]
    assert turn.event == CAPABILITY_UNLOCKED
    message = request_text(provider)
    assert "用户给你开放了新的能力" in message
    assert "「移动窗口」：move_window：" in message and "限制：" in message
    # 新开放的动作已经出现在动作协议里，她马上就能用
    assert "- move_window：" in system_text(provider)
    assert turn.results[0].status == "ok"


def test_several_grants_are_merged_into_one_wake(make_app, tmp_path, wait_until, qapp):
    app = make_app(settings_at(tmp_path, "L0", autonomy=AUTONOMY_ON))
    provider = ScriptedProvider(decision())
    app.runner.set_provider(provider)
    app.capabilities.set_granted("get_time", True)
    app.capabilities.set_granted("set_font_size", True)
    assert wait_until(finished(app, 1), timeout_ms=8000)
    qapp.processEvents()
    assert len(provider.requests) == 1
    message = request_text(provider)
    assert "「看时间」" in message and "「改字号」" in message
    # 开放了看时间：从这次起附上「周围」
    assert "周围" in message


def test_revoking_is_told_with_the_next_event(make_app, tmp_path, wait_until, qapp):
    app = make_app(make_settings(tmp_path, permissions=WITH_ENVIRONMENT, autonomy=AUTONOMY_ON))
    provider = ScriptedProvider(decision(), decision(act("move_window", x=10, y=10)))
    app.runner.set_provider(provider)
    app.capabilities.set_granted("move_window", False)
    # 不单独叫醒她
    wait_until(lambda: False, timeout_ms=800)
    assert provider.requests == []
    send(app, "[测试] 在吗")
    assert wait_until(finished(app, 1))
    message = request_text(provider)
    assert "用户收回了你的一些能力" in message and "「移动窗口」（move_window）：之后再用会被拒绝" in message
    assert "- move_window：" not in system_text(provider)


def test_capability_not_allowed_in_permissions_is_not_announced(make_app, tmp_path, qapp):
    permissions = PermissionsConfig(actions={**ALLOW_ALL.actions, "move_window": False})
    app = make_app(settings_at(tmp_path, "L0", permissions=permissions, autonomy=AUTONOMY_ON))
    published = []
    app.events.published.connect(published.append)
    app.capabilities.set_granted("move_window", True)
    assert [event.type for event in published] == []
    assert app.capability_available("move_window") is False
    assert app.capability_available(SCHEDULE_WAKE) is True


def test_schedule_wake_not_granted_ignores_next_wake(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path, "L4", autonomy=AUTONOMY_ON))
    app.capabilities.set_granted(SCHEDULE_WAKE, False)
    provider = ScriptedProvider(decision(next_wake_seconds=120))
    app.runner.set_provider(provider)
    send(app, "[测试] 嗯")
    assert wait_until(finished(app, 1))
    status = app.scheduler.status()
    assert "能力现在没有开放" in status.next_wake_reason
    assert status.next_wake_at is not None
    assert "自主唤醒：程序大约每" in request_text(provider)


def test_grants_survive_a_restart(make_app, tmp_path):
    first = make_app(settings_at(tmp_path, "L0"))
    first.capabilities.set_level("L3")
    first.shutdown()
    saved = json.loads((tmp_path / "data" / FILENAME).read_text(encoding="utf-8"))
    assert saved["granted"] == list(capabilities_up_to("L3"))
    second = make_app(settings_at(tmp_path, "L0"))
    assert second.capabilities.level == "L3" and second.permissions.is_enabled("move_window")


def test_user_returned_reaches_her_when_granted(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_ENVIRONMENT, autonomy=AUTONOMY_ON))
    provider = ScriptedProvider(decision())
    app.runner.set_provider(provider)
    from ati.core.events import USER_RETURNED, Event

    app.events.publish(Event(USER_RETURNED, ("[测试] 电脑有大约 10 分钟没有操作，刚才又有了操作。",)))
    assert wait_until(finished(app, 1), timeout_ms=8000)
    assert app.conversation.finished_turns()[0].event == USER_RETURNED
    assert "电脑前好像有人回来了" in request_text(provider)


# ---- 「设置」窗口的「能力」页 ----


def test_capability_page(make_app, tmp_path):
    permissions = PermissionsConfig(actions={**ALLOW_ALL.actions, "move_window": False, "get_time": True})
    app = make_app(settings_at(tmp_path, "L0", permissions=permissions))
    app.open_settings()
    page = app.capability_page
    assert page is not None
    assert page.boxes["type_text"].isChecked() and not page.boxes["resize_window"].isChecked()
    assert "L0" in page.status_label.text()

    page.level_buttons["L3"].click()
    assert app.capabilities.level == "L3" and page.boxes["resize_window"].isChecked()
    assert "L3" in page.status_label.text()

    page.boxes["get_time"].setChecked(True)
    assert app.capabilities.is_granted("get_time") and app.permissions.is_enabled("get_time")
    assert "自定义" in page.status_label.text()
    page.boxes["get_time"].setChecked(False)
    assert not app.permissions.is_enabled("get_time")

    # permissions.toml 不允许的：灰色并说明原因
    assert page.boxes["move_window"].toolTip() and not page.boxes["resize_window"].toolTip()
    assert "开放" in page.history_view.toPlainText() and "收回" in page.history_view.toPlainText()


def test_events_for_unlock_and_revoke_are_published(make_app, tmp_path):
    app = make_app(settings_at(tmp_path, "L1"))
    published = []
    app.events.published.connect(published.append)
    app.capabilities.set_level("L2")
    app.capabilities.set_level("L1")
    assert [event.type for event in published] == [CAPABILITY_UNLOCKED, CAPABILITY_REVOKED]
    added = set(capabilities_up_to("L2")) - set(capabilities_up_to("L1"))
    # permissions.toml 里没有允许的（这里的测试配置只允许 Phase 2 的动作，没有 shout）不写进去
    assert len(published[0].details) == len([name for name in added if app.permissions.is_configured(name)])


def test_looking_at_the_time_brings_the_result_soon(make_app, tmp_path, wait_until, monkeypatch):
    from ati.core import scheduler as scheduler_module

    monkeypatch.setattr(scheduler_module, "FOLLOW_UP_SECONDS", 0.2)
    app = make_app(make_settings(tmp_path, permissions=WITH_ENVIRONMENT, autonomy=AUTONOMY_ON))
    provider = ScriptedProvider(decision(act("get_time")), decision())
    app.runner.set_provider(provider)
    send(app, "[测试] 现在几点")
    assert wait_until(finished(app, 2), timeout_ms=8000)
    message = request_text(provider)
    assert "你上一次用了 get_time" in message and '"weekday"' in message
