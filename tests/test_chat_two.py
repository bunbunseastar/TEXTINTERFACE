"""两个角色的聊天记录（1.28.2）：她对另一个角色说的话标「→ 对方」、对方的话用灰字插进她自己的记录，
「看谁的」里可以把两个人的记录合在一起按时间看。用户报告：「两个人对话只有当时会分得清哪句接哪句，看聊天记录就会看不明白了」。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。人设是临时目录里的两个测试人设。
"""
from __future__ import annotations

import json

from agent_rig import ScriptedProvider, decision, say
from ati.dev.chat_page import BOTH, ChatHistoryPage, merged_view, parse_heard
from ati.housemate import HousemateSettings
from test_app_smoke import send, settled
from test_companion import make_main, two_settings  # noqa: F401 - pytest 的 fixture
from test_housemate import WITH_TALK, _fast, _talk


def test_parse_heard():
    assert parse_heard("乙乙对你说：[测试] 你好", "甲甲") == ("乙乙", "甲甲", "[测试] 你好", False)
    assert parse_heard("测试员对乙乙说：[测试] 吃了吗", "甲甲") == ("测试员", "乙乙", "[测试] 吃了吗", True)
    assert parse_heard("乙乙说：[测试] 天黑了", "甲甲") == ("乙乙", "", "[测试] 天黑了", True)
    assert parse_heard("乙乙对你说：[测试] 他说：好", "甲甲")[2] == "[测试] 他说：好"


def test_merged_view_keeps_each_side_in_order_and_says_who_to_whom():
    mine = [
        {"kind": "message", "at": 1.0, "role": "user", "text": "u", "complete": True},
        {"kind": "message", "at": 2.0, "role": "character", "text": "a1", "complete": True, "action": "talk_to"},
        {"kind": "message", "at": 2.0, "role": "character", "text": "a2", "complete": True, "action": "type_text"},
        {"kind": "heard", "at": 3.0, "line": "乙乙对你说：b1"},
    ]
    theirs = [{"kind": "message", "at": 2.5, "role": "character", "text": "b1", "complete": True, "action": "talk_to"}]
    merged = merged_view(mine, theirs, "测试员", "甲甲", "乙乙")
    assert [item["text"] for item in merged] == ["u", "a1", "a2", "b1"]  # 听到的不用（原话在对方那一份里）
    assert [(item["speaker"], item["addressee"]) for item in merged] == [
        ("测试员", "甲甲"), ("甲甲", "乙乙"), ("甲甲", "测试员"), ("乙乙", "甲甲"),
    ]
    assert merged[1]["between"] and not merged[2].get("between")


def _chat(make_main, two_settings):  # noqa: F811
    main = make_main(_fast(two_settings(permissions=WITH_TALK)))
    main.companions.room.apply(HousemateSettings(rounds_per_chat=1, overhear_wake=False))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    main.runner.set_provider(ScriptedProvider(decision(say("[测试] 好的"), _talk("[测试] 乙乙你好")),
                                              decision(_talk("[测试] 你也在啊"))))
    beta.runner.set_provider(ScriptedProvider(decision(_talk("[测试] 甲甲你好"))))
    return main, beta


def _html(page: ChatHistoryPage) -> str:
    return page._html


def test_own_record_marks_who_she_talks_to_and_what_she_heard(make_main, two_settings, wait_until, qapp):  # noqa: F811
    main, beta = _chat(make_main, two_settings)
    send(main, "[测试] 去打个招呼")
    # 甲甲：好的 + 对乙乙说；乙乙醒来对甲甲说；甲甲又说一句（一段 1 个来回到了，乙乙不再为它醒）
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 2 and settled(main) and settled(beta),
                      timeout_ms=15000)
    # 记下了对谁说的
    row = main.memory_store.conn.execute("SELECT params FROM action_history WHERE action = 'talk_to' ORDER BY id").fetchone()
    assert json.loads(row["params"])["to"] == "乙乙"

    page = ChatHistoryPage(main.memory_store, names=lambda: ("测试员", "甲甲"), partner=main._partner_chat)
    assert not page.whose.isHidden() and [page.whose.itemText(i) for i in range(3)] == ["甲甲", "乙乙", "两个人合在一起"]
    html = _html(page)
    assert "<b>甲甲</b> → <b>乙乙</b>" in html and "[测试] 乙乙你好" in html
    assert "<b>甲甲</b>：" in html  # 对你说的照旧
    # 乙乙对她说的话：灰字插在她回话的那一轮前面
    assert "乙乙 → 甲甲：[测试] 甲甲你好（甲甲听到的）" in html
    assert html.index("[测试] 乙乙你好") < html.index("[测试] 甲甲你好") < html.index("[测试] 你也在啊")

    # 看乙乙的
    page.set_whose("theirs")
    html = _html(page)
    assert "<b>乙乙</b> → <b>甲甲</b>" in html and "[测试] 甲甲你好" in html
    assert "甲甲 → 乙乙：[测试] 乙乙你好（乙乙听到的）" in html

    # 两个人合在一起：每句谁对谁说，按时间排成一条
    page.set_whose(BOTH)
    html = _html(page)
    order = [html.index(text) for text in ("[测试] 去打个招呼", "[测试] 乙乙你好", "[测试] 甲甲你好", "[测试] 你也在啊")]
    assert order == sorted(order)
    assert "听到的" not in html  # 不重复
    assert "margin-left:2em" in html
    assert page.title.text().endswith("4 条") or "条" in page.title.text()
    # 合在一起也能找
    page.search_box.setText("你好")
    page.search()
    assert "[测试] 乙乙你好" in _html(page) and "[测试] 甲甲你好" in _html(page)
    page.deleteLater()


def test_single_character_record_looks_as_before(make_main, two_settings, wait_until):  # noqa: F811
    main = make_main(two_settings(permissions=WITH_TALK))
    main.runner.set_provider(ScriptedProvider(decision(say("[测试] 好"))))
    send(main, "[测试] 你好")
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 1 and settled(main))
    page = ChatHistoryPage(main.memory_store, names=lambda: ("测试员", "甲甲"), partner=main._partner_chat)
    assert page.whose.isHidden() and page.whose_label.isHidden()
    html = _html(page)
    assert "<b>测试员</b>：[测试] 你好" in html and "<b>甲甲</b>：" in html and "→" not in html
    page.deleteLater()
