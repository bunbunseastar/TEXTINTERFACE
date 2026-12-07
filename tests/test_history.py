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


# ---- 1.15.1：照当时的顺序、字号、颜色放回 ----


def shown_pieces(app) -> list[tuple[str, str, float]]:
    """窗口里每一段字：(文字, 颜色, 字号)。图是一个占位字符。没有单独设过字号的是 0。"""
    pieces = []
    block = app.body.window.display.document().begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            iterator += 1
            if fragment.isValid() and fragment.text().strip():
                fmt = fragment.charFormat()
                pieces.append((fragment.text(), fmt.foreground().color().name(), fmt.fontPointSize()))
        block = block.next()
    return pieces


def look_of(app, text: str) -> tuple[str, float]:
    found = [(color, size) for piece, color, size in shown_pieces(app) if text in piece]
    assert len(found) == 1, (text, found)
    return found[0]


def with_history_limit(settings, limit: int):
    window = settings.app.window.model_copy(update={"history_on_start": limit})
    return dataclasses.replace(settings, app=settings.app.model_copy(update={"window": window}))


PICTURE_MARK = chr(0xFFFC)
#: 这几项测试里她还能画图、给选项、喊一句
WITH_EVERYTHING = WITH_MEMORY.model_copy(
    update={"actions": {**WITH_MEMORY.actions, "draw_picture": True, "offer_choices": True, "shout": True}}
)


def test_reopening_keeps_each_line_in_the_color_and_size_it_had(make_app, tmp_path, wait_until):  # noqa: F811
    settings = make_settings(tmp_path, permissions=WITH_EVERYTHING)
    first = make_app(settings)
    first.runner.set_provider(ScriptedProvider(
        decision(
            say("[测试] 原来的样子"), act("set_text_color", color="#ff8800"), say("[测试] 橙色的"),
            act("set_font_size", size=22), say("[测试] 橙色大字"),
        ),
        decision(
            act("shout", text="[测试] 喊一句", size=40), say("[测试] 喊完了"),
            act("set_text_color", color="#00aaff"), say("[测试] 最后是蓝的"),
        ),
    ))
    send(first, "[测试] 一")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 1 and settled(first))
    send(first, "[测试] 二")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 2 and settled(first))
    appearance = first.settings.app.appearance
    plain = (appearance.text_color.lower(), float(appearance.font_size))
    user_look = look_of(first, "[测试] 一")
    assert look_of(first, "[测试] 喊一句") == ("#ff8800", 40.0)  # 当时窗口里的样子
    first.shutdown()

    second = make_app(settings)
    # 她现在还是上次最后的样子：蓝色、22 号（窗口记住了）
    state = second.body.observe()
    assert (state.text_color, state.font_size) == ("#00aaff", 22)
    # 以前的每一句是当时的样子，不跟着变蓝
    assert look_of(second, "[测试] 原来的样子") == plain
    assert look_of(second, "[测试] 橙色的") == ("#ff8800", plain[1])
    assert look_of(second, "[测试] 橙色大字") == ("#ff8800", 22.0)
    assert look_of(second, "[测试] 喊一句") == ("#ff8800", 40.0)  # 喊的那句也放回来了
    assert look_of(second, "[测试] 喊完了") == ("#ff8800", 22.0)
    assert look_of(second, "[测试] 最后是蓝的") == ("#00aaff", 22.0)
    assert look_of(second, "[测试] 一")[0] == user_look[0]
    order = [piece for piece, _color, _size in shown_pieces(second)]
    assert [text for text in order if text.startswith("[测试]")] == [
        "[测试] 原来的样子", "[测试] 橙色的", "[测试] 橙色大字", "[测试] 喊一句", "[测试] 喊完了", "[测试] 最后是蓝的",
    ]
    # 放完以后她新说的话用她现在的样子
    second.runner.set_provider(ScriptedProvider(decision(say("[测试] 新的一句"))))
    send(second, "[测试] 三")
    assert wait_until(lambda: len(second.conversation.finished_turns()) == 1 and settled(second))
    assert look_of(second, "[测试] 新的一句") == ("#00aaff", 22.0)


def test_old_pictures_do_not_pile_up_above_the_recent_chat(make_app, tmp_path, wait_until):  # noqa: F811
    settings = with_history_limit(make_settings(tmp_path, permissions=WITH_EVERYTHING), 5)
    first = make_app(settings)

    def picture(label: str) -> dict:
        return act("draw_picture", rows=["1.", ".1"], colors=["#fa283c"], label=label)

    first.runner.set_provider(ScriptedProvider(
        decision(say("[测试] 很早的话"), picture("早的图一"), picture("早的图二")),
        decision(say("[测试] 回二前"), picture("中间的图"), say("[测试] 回二后")),
        decision(say("[测试] 回三")),
    ))
    for number, text in enumerate(("[测试] 一", "[测试] 二", "[测试] 三"), 1):
        send(first, text)
        assert wait_until(lambda: len(first.conversation.finished_turns()) == number and settled(first))
    first.shutdown()

    second = make_app(settings)
    items = second.memory_store.recent_window_history(5)
    assert [item.get("text") or item["label"] for item in items] == [
        "[测试] 二", "[测试] 回二前", "中间的图", "[测试] 回二后", "[测试] 三", "[测试] 回三",
    ]
    shown = display_text(second)
    assert shown.count(PICTURE_MARK) == 1  # 更早的两张图不放回
    assert shown.startswith("> [测试] 二")
    assert shown.index("回二前") < shown.index(PICTURE_MARK) < shown.index("回二后") < shown.index("回三")
    # 上限放宽：早的图回到它原来的位置，在「很早的话」后面
    wide = second.memory_store.recent_window_history(100)
    assert [item.get("text") or item["label"] for item in wide][:4] == ["[测试] 一", "[测试] 很早的话", "早的图一", "早的图二"]


def test_history_cut_in_the_middle_of_a_round_keeps_looks_and_places(make_app, tmp_path, wait_until):  # noqa: F811
    settings = make_settings(tmp_path, permissions=WITH_EVERYTHING)
    first = make_app(settings)
    first.runner.set_provider(ScriptedProvider(decision(
        say("[测试] 甲"), act("set_text_color", color="#ff8800"), say("[测试] 乙"),
        act("draw_picture", rows=["1"], colors=["#fa283c"], label="图"),
        act("set_font_size", size=30), say("[测试] 丙"),
    )))
    send(first, "[测试] 问")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 1 and settled(first))
    store = first.memory_store

    def brief(limit: int) -> list[tuple]:
        return [
            (item["kind"], item.get("text") or item.get("label"), item.get("color"), item.get("font_size"))
            for item in store.recent_window_history(limit)
        ]

    default_size = first.settings.app.appearance.font_size
    default_color = first.settings.app.appearance.text_color.lower()
    assert brief(2) == [
        ("message", "[测试] 乙", "#ff8800", default_size), ("picture", "图", None, default_size),
        ("message", "[测试] 丙", "#ff8800", 30),
    ]
    # 只留最后一句时，它前面紧挨着的图还在（图不算在条数里），图的大小按画它那时候的字号
    assert brief(1) == [("picture", "图", None, default_size), ("message", "[测试] 丙", "#ff8800", 30)]
    assert brief(3)[0] == ("message", "[测试] 甲", default_color, default_size)
    assert [row[1] for row in brief(4)] == ["[测试] 问", "[测试] 甲", "[测试] 乙", "图", "[测试] 丙"]


def test_choices_come_back_closed_with_the_clicked_one_marked(make_app, tmp_path, wait_until):  # noqa: F811
    from ati.core.agent import CHOICE_MESSAGE

    settings = make_settings(tmp_path, permissions=WITH_EVERYTHING)
    first = make_app(settings)
    first.runner.set_provider(ScriptedProvider(
        decision(say("[测试] 晚上吃什么"), act("offer_choices", options=["[测试] 火锅", "[测试] 面条"])),
        decision(say("[测试] 好")),
    ))
    send(first, "[测试] 饿了")
    assert wait_until(lambda: settled(first) and first.body.interaction.current is not None)
    first.body.window.display.choice_clicked.emit(first.body.interaction.current.id, 1)
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 2 and settled(first))
    live = {text: look_of(first, text)[0] for text in ("[ [测试] 火锅 ]", "[ [测试] 面条 ]")}
    first.shutdown()

    second = make_app(settings)
    shown = display_text(second)
    assert shown.index("晚上吃什么") < shown.index("[ [测试] 火锅 ]") < shown.index("> [测试] 面条") < shown.index("[测试] 好")
    assert CHOICE_MESSAGE.format(option="[测试] 面条") not in shown  # 窗口里当时显示的是选项上的字
    # 和点过以后的样子一样：点了的是用户文字的颜色，没点的灰
    assert {text: look_of(second, text)[0] for text in live} == live
    assert live["[ [测试] 火锅 ]"] != live["[ [测试] 面条 ]"]
    assert second.body.interaction.current is None  # 放回来的不能点
    document = second.body.window.display.document()
    assert not document.find("[ [测试] 火锅 ]").charFormat().isAnchor()


def test_with_no_words_at_all_the_latest_pictures_come_back(make_app, tmp_path):  # noqa: F811
    from test_chat_history import act as record_action

    settings = make_settings(tmp_path, permissions=WITH_EVERYTHING)
    first = make_app(settings)
    store = first.memory_store
    for label in ("一", "二", "三"):
        event = store.record_event("scheduled_wake")
        record_action(store, event, time.time(), "draw_picture", {"rows": ["1"], "colors": ["#178bbe"], "label": label})
    assert [item["label"] for item in store.recent_window_history(2)] == ["二", "三"]
    assert [item["label"] for item in store.recent_window_history(10)] == ["一", "二", "三"]
