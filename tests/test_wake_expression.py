"""自主唤醒的窗口表达偏好：请求里可以建议，只有模型返回的动作才会执行。"""
from __future__ import annotations

import pytest
from agent_rig import SILENCE, act, decision

from ati.actions import ActionResult, build_observation
from ati.core.conversation import Turn
from ati.core.events import APP_STARTED, SCHEDULED_WAKE, TASK_DUE, USER_MESSAGE, WINDOW_RESIZED
from ati.core.scheduler import FOLLOW_UP_REASON
from ati.settings import AutonomySection

ON = AutonomySection(wake_on_start=False)
LABEL = "这次醒来的表达偏好"
TARGETS = {"set_font_size", "set_text_color", "resize_window"}


def message(r, event=SCHEDULED_WAKE, *, history=(), details=(), window=None):
    body = build_observation(r.body, r.permissions)
    if window:
        body = body.model_copy(update={"body": body.body.model_copy(update={
            "window": body.body.window.model_copy(update=window)})})
    turn = Turn(2, event, ("[测试] 消息",) if event == USER_MESSAGE else (), details=details)
    return r.builder.build(turn, list(history), body).messages[-1].content


def test_preference_only_offers_current_capabilities(rig):
    r = rig(autonomy=ON)
    text = message(r)
    assert LABEL in text and all(name in text for name in TARGETS)
    # 两层权限（配置上限和能力开关）都影响推荐；没有开放观察时不透露窗口数值。
    r.permissions.set_enabled("set_text_color", False)
    r.permissions.set_granted_check(lambda name: name not in {"resize_window", "observe_body"})
    text = message(r)
    assert "set_font_size" in text and "resize_window" not in text and "set_text_color" not in text
    assert "身体状态" not in text
    for name in ("type_text", "append_text"):
        r.permissions.set_enabled(name, False)
    assert LABEL not in message(r)
    r.permissions.set_granted_check(None)
    assert LABEL in message(r) and "resize_window" in message(r) and "set_font_size" not in message(r)


@pytest.mark.parametrize(("event", "details", "state"), [
    (USER_MESSAGE, (), None), (APP_STARTED, (), None), (WINDOW_RESIZED, (), None), (TASK_DUE, (), None),
    (SCHEDULED_WAKE, (FOLLOW_UP_REASON.format(actions="recall"),), None),
    (SCHEDULED_WAKE, (), {"minimized": True}), (SCHEDULED_WAKE, (), {"visible": False}),
])
def test_other_events_hidden_windows_and_followups_are_not_prompted(rig, event, details, state):
    assert LABEL not in message(rig(autonomy=ON), event, details=details, window=state)


def test_does_not_prompt_to_undo_manual_resize_or_repeat_a_success(rig):
    r = rig(autonomy=ON)
    for text in (message(r, history=[Turn(1, WINDOW_RESIZED, ())]), message(r, window={"maximized": True})):
        assert "resize_window" not in text and "set_text_color" in text
    prev = Turn(1, SCHEDULED_WAKE, ())
    for status in ("denied", "ok"):
        prev.results = [ActionResult(batch_id=1, index=0, action="set_text_color", status=status, code=status)]
        assert (LABEL in message(r, history=[prev])) == (status == "denied")


def test_reminder_highlights_unused_options_without_withdrawing_other_actions(rig):
    r = rig(autonomy=ON)
    history = []
    for name, expected in (("set_text_color", {"set_font_size", "resize_window"}),
                           ("set_font_size", {"resize_window"}), ("resize_window", TARGETS)):
        result = ActionResult(batch_id=1, index=0, action=name, status="ok", code="ok")
        history.extend([Turn(1, SCHEDULED_WAKE, (), results=[result]), Turn(2, SCHEDULED_WAKE, ())])
        cue = message(r, history=history).split(LABEL, 1)[1]
        assert {n for n in TARGETS if n in cue} == expected
        assert TARGETS.issubset(r.builder.enabled_actions())
    # 全部用过了，优先列最久没用的，不要求依次执行。
    assert cue.index("set_text_color") < cue.index("set_font_size") < cue.index("resize_window")


def test_one_scheduled_request_can_style_new_text_resize_or_leave_everything_alone(rig, wait_until):
    styled = decision(act("set_font_size", size=20), act("set_text_color", color="#ffd58a"),
                      act("resize_window", width=456, height=280), act("append_text", text="新字"))
    r = rig(SILENCE, styled, autonomy=ON)
    r.body.append_text("旧字")
    display = r.body.window.display
    assert wait_until(lambda: "旧字" in r.shown())
    before = build_observation(r.body, r.permissions).body
    assert r.scheduler.wake_now("[测试] 第一次")
    assert wait_until(lambda: len(r.provider.requests) == 1 and r.settled())
    assert LABEL in r.last_user_message() and r.agent.conversation.turns[-1].results == []
    assert build_observation(r.body, r.permissions).body == before

    assert r.scheduler.wake_now("[测试] 第二次")
    assert wait_until(lambda: len(r.provider.requests) == 2 and r.settled() and "新字" in r.shown())
    assert all(result.ok for result in r.agent.conversation.turns[-1].results)
    state = build_observation(r.body, r.permissions).body
    assert (state.window.width, state.window.height) == (456, 280)
    for word, size, color in (("旧字", before.font_size, before.text_color), ("新字", 20, "#ffd58a")):
        fmt = display.document().find(word).charFormat()
        # 没单独设置过的文字继承文档字号，QTextCharFormat 的原始字号为 0。
        painted_size = fmt.font().resolve(display.document().defaultFont()).pointSizeF()
        assert (painted_size, fmt.foreground().color().name()) == (size, color)
    assert r.scheduler.status().calls_today == 2
