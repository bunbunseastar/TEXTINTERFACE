"""重新打开程序时，窗口里放回之前的聊天记录（从长期记忆里取）。

放回的只是给用户看的；她的近期记忆由记忆系统另外提供，不会因为窗口里多了这些字而重复交给模型。
"""
from __future__ import annotations

import dataclasses
import time

from agent_rig import ScriptedProvider, act, decision, say
from PySide6.QtCore import QUrl
from PySide6.QtGui import QTextDocument
from ati.body.terminal.terminal_body import HISTORY_CUT_MARK, TerminalBody
from test_app_smoke import display_text, make_settings, send, settled
from test_memory_app import WITH_MEMORY, make_app  # noqa: F401 - 夹具


def test_body_shows_history_with_gaps_and_cut_marks(qapp, fast_config):
    body = TerminalBody(fast_config)
    try:
        now = time.time()
        body.show_history(
            [
                (now - 7200, "user", "[测试] 早上好", True),
                (now - 7190, "character", "[测试] 早", True),
                (now - 60, "user", "[测试] 我回来了\n[测试] 第二行", True),
                (now - 50, "character", "[测试] 说到一半", False),
            ],
            "12-05 09:30",
        )
        text = body.window.display.plain_text()
        assert text.startswith("> [测试] 早上好\n[测试] 早\n\n> [测试] 我回来了\n  [测试] 第二行\n")
        assert f"[测试] 说到一半{HISTORY_CUT_MARK}" in text
        assert text.rstrip("\n").endswith("[以上是之前的聊天记录，最后一条在 12-05 09:30]")
        # 新的提示接在空行后面
        body.show_notice("[提示] 新的一次")
        assert text.rstrip("\n") + "\n\n[提示] 新的一次" == body.window.display.plain_text()
    finally:
        body.window.force_close()
        body.window.deleteLater()


def test_reopening_shows_the_previous_chat(make_app, tmp_path, wait_until):  # noqa: F811
    first = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    first.runner.set_provider(ScriptedProvider(decision(say("[测试] 第一句"), say("[测试] 第二句"))))
    send(first, "[测试] 你好")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 1 and settled(first))
    first.shutdown()

    second = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    shown = display_text(second)
    assert shown.startswith("> [测试] 你好\n[测试] 第一句\n[测试] 第二句\n[以上是之前的聊天记录，最后一条在 ")
    # 放回窗口的字不算这一次的对话：她这一次还没有说过话
    assert second.conversation.finished_turns() == []


def test_history_can_be_turned_off(make_app, tmp_path, wait_until):  # noqa: F811
    first = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    first.runner.set_provider(ScriptedProvider(decision(say("[测试] 第一句"))))
    send(first, "[测试] 你好")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 1 and settled(first))
    first.shutdown()

    settings = make_settings(tmp_path, permissions=WITH_MEMORY)
    window = settings.app.window.model_copy(update={"history_on_start": 0})
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"window": window}))
    second = make_app(settings)
    assert "[测试] 你好" not in display_text(second)


def test_picture_survives_restart_in_place_and_does_not_reopen_interaction(make_app, tmp_path, wait_until):
    permissions = WITH_MEMORY.model_copy(update={"actions": {**WITH_MEMORY.actions, "draw_picture": True}})
    settings = make_settings(tmp_path, permissions=permissions)
    first = make_app(settings)
    pic = act("draw_picture", rows=["1.", ".2"], colors=["#fa283c", "#367ada"], clickable=True, label="两格")
    first.runner.set_provider(ScriptedProvider(decision(say("前文"), pic, say("后文"))))
    send(first, "[测试] 画一张")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 1 and settled(first))
    assert first.body.interaction.current is not None
    first.shutdown()

    second = make_app(settings)
    shown = display_text(second)
    assert shown.index("前文") < shown.index("\ufffc") < shown.index("后文")
    assert second.body.interaction.current is None and not second.conversation.turns
    doc = second.body.window.display.document()
    fmt = doc.find("\ufffc").charFormat().toImageFormat()
    assert fmt.toolTip() == "两格" and not fmt.isAnchor()
    def saved_image():
        return doc.resource(QTextDocument.ResourceType.ImageResource, QUrl(fmt.name()))
    image = saved_image()
    end = image.width() - 1
    assert image.pixelColor(0, 0).name() == "#fa283c" and image.pixelColor(end, end).name() == "#367ada"
    assert image.pixelColor(end, 0).alpha() == 0
    # 新画一张不同颜色的图：旧图的文档资源仍在，不能和本轮的互动编号冲突。
    second.body.interaction.show_picture(("1",), ("#ffffff",), clickable=True, label="新图")
    assert saved_image() == image and second.body.interaction.current is not None
    assert [i["kind"] for i in second.memory_store.recent_window_history(1)] == ["picture", "message"]
    assert second.memory_store.recent_window_history(0) == []


def test_picture_only_history_ignores_unsuccessful_drawings(make_app, tmp_path):
    from test_chat_history import act as record_action
    settings = make_settings(tmp_path, permissions=WITH_MEMORY)
    first = make_app(settings)
    event = first.memory_store.record_event("scheduled_wake")
    p = {"rows": ["1"], "colors": ["#178bbe"]}
    record_action(first.memory_store, event, time.time(), "draw_picture", p)
    record_action(first.memory_store, event, time.time(), "draw_picture", p, status="denied")
    first.shutdown()
    reopened = make_app(settings)
    assert display_text(reopened).count("\ufffc") == 1 and not reopened.conversation.turns


def test_only_the_last_messages_are_shown(make_app, tmp_path, wait_until):  # noqa: F811
    settings = make_settings(tmp_path, permissions=WITH_MEMORY)
    window = settings.app.window.model_copy(update={"history_on_start": 2})
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"window": window}))
    first = make_app(settings)
    first.runner.set_provider(ScriptedProvider(decision(say("[测试] 回一")), decision(say("[测试] 回二"))))
    send(first, "[测试] 一")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 1 and settled(first))
    send(first, "[测试] 二")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 2 and settled(first))
    first.shutdown()

    shown = display_text(make_app(settings))
    assert shown.startswith("> [测试] 二\n[测试] 回二\n[以上是")
    assert "[测试] 回一" not in shown
