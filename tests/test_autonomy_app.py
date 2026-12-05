"""整个程序里的自主活动：启动时醒来、设置的保存、托盘控制、开发者面板「自主活动」页、退出。

这里的「模型」是 Mock 测试后端：它对自主唤醒的回显带 [mock] 标记，并写明事件类型，
只用来确认调度器确实唤醒了一次，不是角色的台词。
"""
from __future__ import annotations

import json

import pytest
from test_app_smoke import display_text, make_settings, send, settled

from ati.app import AtiApplication, parse_args
from ati.core.activity_log import FILENAME as ACTIVITY_FILE
from ati.core.events import APP_SHUTDOWN
from ati.llm.mock_provider import MOCK_TAG
from ati.settings import AutonomySection
from ati.settings.autonomy_store import AutonomyStore

ON = AutonomySection(wake_on_start=True)


@pytest.fixture
def make_app(qapp):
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


def autonomous_turns(app: AtiApplication) -> list:
    return [turn for turn in app.conversation.turns if turn.event != "user_message"]


def test_character_wakes_once_at_start(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, autonomy=ON))
    assert wait_until(lambda: len(autonomous_turns(app)) == 1 and settled(app))
    assert f"{MOCK_TAG} #1 回显：（没有用户消息，事件：app_started）" in display_text(app)

    # 次数记进 data/autonomy.json，活动记录写了一行
    store = AutonomyStore(app.settings.data_dir)
    assert app.scheduler.status().calls_today == 1
    assert json.loads(store.path.read_text(encoding="utf-8"))["usage"]["calls"] == 1
    records = [json.loads(line) for line in (app.settings.log_dir / ACTIVITY_FILE).read_text(encoding="utf-8").splitlines()]
    assert [record["trigger"] for record in records] == ["app_started"]
    # 下一次唤醒已经安排
    assert app.scheduler.status().next_wake_at is not None


def test_no_autonomy_option_and_disabled_setting(make_app, tmp_path, qapp, wait_until):
    app = make_app(make_settings(tmp_path / "a", autonomy=ON), autonomy=False)
    other = make_app(make_settings(tmp_path / "b", autonomy=AutonomySection(enabled=False)))
    for _ in range(20):
        qapp.processEvents()
    assert autonomous_turns(app) == [] and autonomous_turns(other) == []
    assert app.scheduler.status().next_wake_at is None and other.scheduler.status().next_wake_at is None
    # 用户的消息照常回应
    send(app, "[测试] 用户消息")
    assert wait_until(lambda: settled(app) and len(app.conversation) == 1)
    # --no-autonomy 不改变保存的设置
    assert not AutonomyStore(app.settings.data_dir).path.exists()
    assert parse_args(["--no-autonomy"]).no_autonomy is True
    assert parse_args([]).no_autonomy is False


def test_turning_autonomy_off_is_remembered(make_app, tmp_path, qapp):
    settings = make_settings(tmp_path, autonomy=AutonomySection(wake_on_start=False))
    app = make_app(settings)
    assert app.scheduler.status().next_wake_at is not None
    app.set_autonomy_enabled(False)
    assert app.scheduler.status().next_wake_at is None
    app.shutdown()

    again = make_app(settings)
    assert again.scheduler.settings.enabled is False
    assert again.scheduler.status().next_wake_at is None


def test_do_not_disturb_and_stop_from_the_app(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, autonomy=AutonomySection(wake_on_start=False), latency_ms=3000))
    app.set_do_not_disturb(30)
    assert app.scheduler.do_not_disturb
    assert app.scheduler.wake_now("[测试]") is False
    app.scheduler.clear_do_not_disturb()

    assert app.scheduler.wake_now("[测试]") is True
    assert wait_until(lambda: app.agent.state == "thinking")
    app.stop_current_activity()
    assert app.agent.state == "idle"
    assert app.conversation.turns[-1].failure is not None


def test_shutdown_is_recorded_without_calling_the_model(make_app, tmp_path, qapp):
    app = make_app(make_settings(tmp_path, autonomy=AutonomySection(wake_on_start=False)))
    seen = []
    app.events.published.connect(lambda event: seen.append(event.type))
    calls = app.provider.call_count
    app.shutdown()
    qapp.processEvents()
    assert APP_SHUTDOWN in seen
    assert app.provider.call_count == calls
    assert app.scheduler.blocked_reason() is not None


def test_autonomy_page_saves_settings(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, autonomy=AutonomySection(wake_on_start=False)))
    app.open_settings()
    page = app.autonomy_page
    assert page is not None

    page.default_spin.setValue(900)
    page.budget_spin.setValue(20)
    assert page.save() is True
    assert app.scheduler.settings.default_wake_seconds == 900
    assert app.scheduler.settings.daily_call_budget == 20
    saved = json.loads(AutonomyStore(app.settings.data_dir).path.read_text(encoding="utf-8"))["settings"]
    assert saved == {"default_wake_seconds": 900, "daily_call_budget": 20}

    # 不合理的设置不保存，原来的设置不变
    page.min_spin.setValue(1200)
    assert page.save() is False and "没有保存" in page.message_label.text()
    assert app.scheduler.settings.min_wake_seconds == 60

    page.reset()
    assert app.scheduler.settings == app.settings.app.autonomy


def test_autonomy_page_wake_button_and_status(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, autonomy=AutonomySection(wake_on_start=False)))
    app.open_settings()
    page = app.autonomy_page
    page.refresh()
    assert "自主活动：开启" in page.status_label.text()
    assert "下一次唤醒" in page.status_label.text()

    page.wake_button.click()
    assert wait_until(lambda: len(autonomous_turns(app)) == 1 and settled(app))
    page.refresh()
    assert "今天的自主调用：1 次" in page.status_label.text()
    assert "scheduled_wake" in page.recent_view.toPlainText()

    app.body.set_paused(True)
    page.refresh()
    assert not page.wake_button.isEnabled()
    assert "已暂停" in page.status_label.text()


def test_expression_checkbox_changes_next_wake_and_survives_restart(make_app, tmp_path):
    from ati.actions import build_observation
    from ati.core.conversation import Turn
    from ati.core.events import SCHEDULED_WAKE

    def preference_is_in_request(app):
        req = app.context_builder.build(Turn(1, SCHEDULED_WAKE, ()), [], build_observation(app.body, app.permissions))
        return "这次醒来的表达偏好" in req.messages[-1].content

    settings = make_settings(tmp_path, autonomy=AutonomySection(wake_on_start=False))
    app = make_app(settings)
    app.open_settings()
    page = app.autonomy_page
    assert page.expression_box.isChecked() and preference_is_in_request(app)
    scheduled = app.scheduler.status().next_wake_at
    page.expression_box.click()
    page.save_button.click()
    assert not preference_is_in_request(app)
    assert app.scheduler.status().next_wake_at == scheduled and app.provider.call_count == 0
    app.shutdown()

    again = make_app(settings)
    again.open_settings()
    assert not again.autonomy_page.expression_box.isChecked() and not preference_is_in_request(again)
    again.autonomy_page.reset_button.click()
    assert again.autonomy_page.expression_box.isChecked() and preference_is_in_request(again)
