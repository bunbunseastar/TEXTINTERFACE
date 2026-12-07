"""「设置」→「聊天记录」：按天翻看全部聊天记录、搜索、放大看。只读。"""
from __future__ import annotations

import datetime as dt
import json

from PySide6.QtWidgets import QApplication

from ati.core.agent import CHOICE_MESSAGE, PICTURE_MESSAGE
from ati.core.conversation import Turn
from ati.dev.chat_page import UNFINISHED, ChatHistoryPage
from ati.dev.text_viewer import TextViewer
from ati.memory.database import MemoryDatabase
from ati.memory.store import MemoryStore
from test_app_smoke import make_settings
from test_memory_app import make_app  # noqa: F401 - 测试工具


def at(day: int, hour: int, minute: int = 0) -> float:
    return dt.datetime(2026, 12, day, hour, minute).timestamp()


def say(store: MemoryStore, when: float, role: str, text: str, complete: bool = True) -> None:
    event = store.record_event("user_message", at=when)
    store.conn.execute(
        "INSERT INTO messages (at, role, text, event_id, complete) VALUES (?, ?, ?, ?, ?)",
        (when, role, text, event, 1 if complete else 0),
    )


def make_store(tmp_path):
    database = MemoryDatabase(tmp_path)
    store = MemoryStore(database)
    store.start_session("test")
    say(store, at(3, 21, 5), "user", "[测试] 晚上好")
    say(store, at(3, 21, 6), "character", "[测试] 嗯，晚上好")
    say(store, at(5, 2, 17), "user", "[测试] 我下周三要去拔智齿")
    say(store, at(5, 2, 18), "character", "[测试] 拔智齿就几秒，", complete=False)
    say(store, at(5, 2, 19), "user", "[测试] 楼下的烤红薯好香")
    return database, store


def test_store_reads_messages_by_day(tmp_path):
    database, store = make_store(tmp_path)
    try:
        assert store.message_days() == [("2026-12-05", 3), ("2026-12-03", 2)]
        assert [row["text"] for row in store.messages_on("2026-12-03")] == ["[测试] 晚上好", "[测试] 嗯，晚上好"]
        counts = store.message_counts()
        assert (counts["total"], counts["user"], counts["character"]) == (5, 3, 2)
        assert counts["first"] == at(3, 21, 5) and counts["last"] == at(5, 2, 19)
        # 搜索只要原样包含的，最新的在前；一两个字也能找
        assert [row["text"] for row in store.find_messages("拔智齿")] == ["[测试] 拔智齿就几秒，", "[测试] 我下周三要去拔智齿"]
        assert [row["text"] for row in store.find_messages("香")] == ["[测试] 楼下的烤红薯好香"]
        assert store.find_messages("没有说过的话") == [] and store.find_messages("  ") == []
    finally:
        database.close()


def test_chat_page_shows_days_search_and_viewer(qapp, tmp_path):
    database, store = make_store(tmp_path)
    page = ChatHistoryPage(store, names=lambda: ("阿禾", "阿岚"))
    try:
        assert "一共 5 条（阿禾 3 条，阿岚 2 条）" in page.summary.text()
        assert page.day_list.count() == 2 and "2026-12-05（星期六）　3 条" == page.day_list.item(0).text()
        # 一打开就是最近的一天，带时间和谁说的；没说完的有标记
        text = page.text.toPlainText()
        assert text.splitlines()[0] == "02:17　阿禾：[测试] 我下周三要去拔智齿"
        assert f"02:18　阿岚：[测试] 拔智齿就几秒，{UNFINISHED}" in text
        assert "晚上好" not in text

        page.day_list.setCurrentRow(1)
        assert page.text.toPlainText() == "21:05　阿禾：[测试] 晚上好\n21:06　阿岚：[测试] 嗯，晚上好"

        # 搜索：带日期，最新的在前
        page.search_box.setText("拔智齿")
        page.search_button.click()
        assert "找「拔智齿」：2 条" in page.title.text()
        lines = [line for line in page.text.toPlainText().splitlines() if line]
        assert lines == [f"2026-12-05 02:18　阿岚：[测试] 拔智齿就几秒，{UNFINISHED}", "2026-12-05 02:17　阿禾：[测试] 我下周三要去拔智齿"]
        page.search_box.setText("没有说过的话")
        page.search()
        assert "没有找到" in page.title.text()

        # 放大看：标题写着找的是什么
        viewer = page.view_in_window()
        assert isinstance(viewer, TextViewer) and viewer.windowTitle() == "聊天记录 · 搜索：没有说过的话"
        viewer.close()

        # 清空搜索框再找：回到按天看；新的聊天刷新后出现
        page.search_box.setText("")
        page.search()
        say(store, at(6, 9, 30), "user", "[测试] 早上好")
        page.refresh()
        assert page.day_list.count() == 3 and "早上好" in page.text.toPlainText()
        page.day_list.setCurrentRow(2)
        page.view_button.click()
        [viewer] = [v for v in page.findChildren(TextViewer) if v.isVisible()]
        assert viewer.windowTitle() == "聊天记录 · 2026-12-03" and "嗯，晚上好" in viewer.text.toPlainText()
        viewer.close()
    finally:
        page.close()
        database.close()


def test_empty_history(qapp, tmp_path):
    database = MemoryDatabase(tmp_path)
    store = MemoryStore(database)
    page = ChatHistoryPage(store)
    try:
        assert page.summary.text() == "还没有聊天记录。" and page.day_list.count() == 0 and page.text.toPlainText() == ""
    finally:
        page.close()
        database.close()


def test_chat_page_is_in_the_settings_window(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    store = app.memory_store
    store.record_turn(Turn(1, "user_message", ("[测试] 你好",)))
    app.open_settings()
    titles = app.settings_window.page_titles()
    assert titles.index("聊天记录") == titles.index("记忆") + 1
    page = app.chat_page
    app.settings_window.show_page(page)
    QApplication.processEvents()
    you = app.naming.user_name
    assert f"{you}：[测试] 你好" in page.text.toPlainText()


# ---- 她给的选项、画的图 ----


def act(store: MemoryStore, event: int, when: float, action: str, params: dict, status: str = "ok", code: str = "") -> None:
    store.conn.execute(
        "INSERT INTO action_history (at, event_id, action, params, status, code, message) VALUES (?, ?, ?, ?, ?, ?, '')",
        (when, event, action, json.dumps(params, ensure_ascii=False), status, code),
    )


def message(store: MemoryStore, event: int, when: float, role: str, text: str) -> None:
    store.conn.execute(
        "INSERT INTO messages (at, role, text, event_id, complete) VALUES (?, ?, ?, ?, 1)", (when, role, text, event)
    )


def with_interactions(tmp_path):
    """和 record_turn 记下的一样：一轮里先记用户的话，她的话和动作结果按动作顺序一起记，时间都是这一轮结束的时间。"""
    database = MemoryDatabase(tmp_path)
    store = MemoryStore(database)
    first = store.record_event("user_message", at=at(7, 20, 0))
    message(store, first, at(7, 20, 0), "user", "[测试] 晚饭吃什么")
    done = at(7, 20, 1)
    message(store, first, done, "character", "[测试] 你选一个。")
    act(store, first, done, "type_text", {"characters": 9})
    act(store, first, done, "offer_choices", {"options": ["[测试] 面条", "[测试] 米饭"]})
    act(store, first, done, "type_text", {"characters": 5})
    message(store, first, done, "character", "[测试] 快点。")
    act(store, first, done, "offer_choices", {"options": ["没成功的"]}, status="rejected", code="out_of_range")
    second = store.record_event("user_message", at=at(7, 20, 2))
    message(store, second, at(7, 20, 2), "user", CHOICE_MESSAGE.format(option="[测试] 米饭"))
    done = at(7, 20, 3)
    act(store, second, done, "draw_picture", {"rows": ["1.1", ".2."], "colors": ["#ff0000", "#00ff00"], "label": "[测试] 一碗饭", "clickable": True})
    act(store, second, done, "type_text", {"characters": 4})
    message(store, second, done, "character", "[测试] 给。")
    third = store.record_event("user_message", at=at(7, 20, 4))
    message(store, third, at(7, 20, 4), "user", PICTURE_MESSAGE.format(label="「[测试] 一碗饭」"))
    return database, store


def test_chat_on_keeps_the_order_of_words_choices_and_pictures(tmp_path):
    database, store = with_interactions(tmp_path)
    try:
        items = store.chat_on("2026-12-07")
        kinds = [(item["kind"], item.get("text") or item.get("options") or item.get("label")) for item in items]
        assert kinds == [
            ("message", "[测试] 晚饭吃什么"),
            ("message", "[测试] 你选一个。"),
            ("choices", ["[测试] 面条", "[测试] 米饭"]),
            ("message", "[测试] 快点。"),
            ("message", CHOICE_MESSAGE.format(option="[测试] 米饭")),
            ("picture", "[测试] 一碗饭"),
            ("message", "[测试] 给。"),
            ("message", PICTURE_MESSAGE.format(label="「[测试] 一碗饭」")),
        ]
        # 没成功的选项不算；条数里算上选项和图
        assert store.message_days() == [("2026-12-07", 8)]
    finally:
        database.close()


def test_chat_page_draws_choices_and_pictures(qapp, tmp_path):
    database, store = with_interactions(tmp_path)
    page = ChatHistoryPage(store, names=lambda: ("阿禾", "阿岚"))
    try:
        assert page.day_list.item(0).text() == "2026-12-07（星期一）　8 条"
        html_text = page.text.toHtml()
        plain = page.text.toPlainText()
        assert "[ [测试] 面条 ]" in plain and "[ [测试] 米饭 ]" in plain and "（阿岚给的选项）" in plain
        assert "（阿岚画的图「[测试] 一碗饭」，你点了它）" in plain
        # 点过的那个深色，没点的灰色
        assert html_text.count("#5b7d63") == 1
        # 图真的放进去了：3×2 格，每格 14 像素
        image = page._images["chatpic:0"]
        assert (image.width(), image.height()) == (42, 28)
        assert image.pixelColor(0, 0).name() == "#ff0000" and image.pixelColor(20, 0).alpha() == 0
        assert image.pixelColor(20, 20).name() == "#00ff00"
        # 放大看：也有图
        viewer = page.view_in_window()
        assert "[ [测试] 面条 ]" in viewer.text.toPlainText()
        assert "chatpic:0" in viewer.text.toHtml()
        viewer.close()
    finally:
        page.close()
        database.close()


def test_choices_nobody_clicked_and_a_broken_picture(qapp, tmp_path):
    database = MemoryDatabase(tmp_path)
    store = MemoryStore(database)
    event = store.record_event("autonomous_wake", at=at(8, 9, 0))
    act(store, event, at(8, 9, 0), "offer_choices", {"options": ["[测试] 好", "[测试] 不好"]})
    act(store, event, at(8, 9, 0), "draw_picture", {"rows": ["9"], "colors": ["#123456"]})  # 只有一种颜色却写了 9
    page = ChatHistoryPage(store, names=lambda: ("阿禾", "阿岚"))
    try:
        plain = page.text.toPlainText()
        assert "（阿岚给的选项，没有点）" in plain and "#5b7d63" not in page.text.toHtml()
        assert "（阿岚画的图，画法读不出来）" in plain
        assert page.day_list.count() == 1 and page.day_list.item(0).text().endswith("2 条")
    finally:
        page.close()
        database.close()


def test_chat_keeps_her_size_color_and_window_moves(qapp, tmp_path):
    """1.12.8，用户：「聊天记录里还想保留她的字号，颜色，以及窗口动作（晃动，放大缩小，调透明度）」。"""
    from ati.actions import ActionResult
    from ati.core.protocol import parse_model_output
    from ati.dev.chat_page import render_chat

    database = MemoryDatabase(tmp_path)
    store = MemoryStore(database, clock=lambda: at(8, 10, 1))
    store.start_session("test")
    try:
        def result(action, data=None, status="ok", code="ok"):
            return ActionResult(batch_id=1, index=0, action=action, status=status, code=code, data=data)

        actions = [
            {"action": "type_text", "params": {"text": "[测试] 平常的一句"}},
            {"action": "set_font_size", "params": {"size": 99}},
            {"action": "set_text_color", "params": {"color": "#FF8800"}},
            {"action": "type_text", "params": {"text": "[测试] 大一点的橙字"}},
            {"action": "wiggle", "params": {"kind": "shake", "times": 3}},
            {"action": "resize_window", "params": {"width": 9000, "height": 500}},
            {"action": "set_opacity", "params": {"opacity": 0.6}},
            {"action": "shout", "params": {"text": "[测试] 喂！"}},
            {"action": "pin_window", "params": {"on": True}},
            {"action": "set_opacity", "params": {"opacity": 0.01}},
        ]
        turn = Turn(number=1, event="user_message", texts=("[测试] 来",), at=at(8, 10))
        turn.decision = parse_model_output(json.dumps({"actions": actions}, ensure_ascii=False))
        turn.style = (11, "#b8e6bd")
        turn.results = [
            result("type_text", {"characters": 9}),
            result("set_font_size", {"size": 72, "requested_size": 99, "clamped": True}),
            result("set_text_color", {"color": "#ff8800"}),
            result("type_text", {"characters": 11}),
            result("wiggle", {"kind": "shake", "times": 3}),
            result("resize_window", {"width": 1700, "height": 500, "requested_width": 9000, "requested_height": 500, "clamped": True}),
            result("set_opacity", {"opacity": 0.6, "requested_opacity": 0.6, "clamped": False}),
            result("shout", {"characters": 6, "size": 160, "requested_size": None, "clamped": False, "font_size_after": 72}),
            result("pin_window", {"on": True, "changed": True, "used_this_hour": 1, "per_hour": 6}),
            result("set_opacity", status="denied", code="nope"),
        ]
        store.record_turn(turn)
        items = store.chat_on("2026-12-08")
        said = [item for item in items if item["kind"] == "message" and item["role"] == "character"]
        assert [(i["text"], i["font_size"], i["color"]) for i in said] == [
            ("[测试] 平常的一句", 11, "#b8e6bd"),
            ("[测试] 大一点的橙字", 72, "#ff8800"),  # 实际生效的字号（被限制到 72）
            ("[测试] 喂！", 160, "#ff8800"),
        ]
        assert said[-1]["shout"] is True
        moves = [item["action"] for item in items if item["kind"] == "window"]
        assert moves == ["wiggle", "resize_window", "set_opacity", "pin_window"]  # 被拒绝的不算

        html_text, _ = render_chat(items, ("阿禾", "阿岚"), with_date=False)
        assert "font-size:11pt; color:#b8e6bd; background-color:#101411;" in html_text
        assert "font-size:48pt; color:#ff8800" in html_text  # 喊的那句太大，缩到 48pt
        for words in ("（阿岚把窗口左右晃了 3 下）", "（阿岚把窗口调成 1700×500）", "（阿岚把窗口透明度调到 0.6）", "（阿岚把窗口置顶）", "（喊）"):
            assert words in html_text, words
    finally:
        database.close()


def test_old_records_get_their_style_from_the_days_changes(tmp_path):
    """1.12.8 之前的记录没有记字号颜色：按那天改字号、改颜色的先后推算。"""
    database = MemoryDatabase(tmp_path)
    store = MemoryStore(database)
    store.start_session("test")
    try:
        first = store.record_event("user_message", at=at(9, 9))
        message(store, first, at(9, 9), "character", "[测试] 改之前")
        act(store, first, at(9, 9), "type_text", {"characters": 6})
        act(store, first, at(9, 9), "set_text_color", {"color": "#AABBCC"})
        second = store.record_event("user_message", at=at(9, 10))
        message(store, second, at(9, 10), "character", "[测试] 改之后")
        act(store, second, at(9, 10), "type_text", {"characters": 6})
        said = [(i["text"], i["color"]) for i in store.chat_on("2026-12-09") if i["kind"] == "message"]
        assert said == [("[测试] 改之前", None), ("[测试] 改之后", "#aabbcc")]
    finally:
        database.close()
