"""P13 自主学习：想了解的事、学一次的流程、读书笔记和看法、「她在学什么」页、睡觉时想到想了解的事。

- 要 permissions.toml 允许、并且开放 L6「学习」（和上网同一级），动作协议里才有学习的动作，她的上下文里才有「想了解的事」；
- start_learning 马上返回，学习在后台进行：想搜什么 → 搜索 → （结果多时挑）→ 读网页（两步隔离）→ 写笔记；
- 笔记进长期记忆（「自己学来的」，带出处，可信度有上限），看法单独记为「自己的看法」；和已有记忆矛盾时两条都留着；
- 学完发 LEARNING_FINISHED 事件，她醒来时知道学到了什么；之后聊到相关话题，笔记会被想起来；
- 暂停、每天的次数、测试后端、正在学，都不能开始新的学习；
- 网页里写着的指令只到「网页摘录」那一步，学习的模型调用看到的只有摘录。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
搜索服务和网页由本机模拟的服务应答，不连真实的网站。
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.core import scheduler as scheduler_module
from ati.core.events import LEARNING_FINISHED
from ati.learning.book import LearningBook
from ati.learning.worker import LEARNING_TITLE
from ati.memory.database import MemoryDatabase
from ati.memory.store import MemoryRejected, MemoryStore
from ati.settings import AutonomySection, PermissionsConfig
from ati.settings.manager import CapabilitiesSection, LearningSection
from fake_llm_server import Reply
from test_app_smoke import ALLOW_ALL, make_settings, send, settled
from test_web import INJECTION_PAGE, html_reply
from test_web_app import WEB, connect, digest, request_text, system_text

LEARN = {**WEB, "add_learning_goal": True, "start_learning": True, "drop_learning_goal": True}
WITH_LEARNING = PermissionsConfig(actions={**ALLOW_ALL.actions, **LEARN})
AUTONOMY_ON = AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60,
                              window_event_delay_seconds=0.1)


def settings_at(tmp_path, level: str = "L6", **options):
    settings = make_settings(tmp_path, permissions=options.pop("permissions", WITH_LEARNING), **options)
    app = settings.app.model_copy(update={"capabilities": CapabilitiesSection(initial_level=level)})
    return dataclasses.replace(settings, app=app)


@pytest.fixture
def make_app(qapp):
    from ati.app import AtiApplication

    created = []

    def _make(settings, **kwargs):
        app = AtiApplication(settings, qapp, use_tray=False, **kwargs)
        created.append(app)
        app.start()
        qapp.processEvents()
        return app

    yield _make
    for app in created:
        app.shutdown()
    qapp.processEvents()


def ready(app, server, learner: ScriptedProvider, digests: ScriptedProvider) -> None:
    connect(app, server, digests)
    app.learning._provider = lambda: learner


def plan(*queries: str, skip: str = "") -> str:
    return json.dumps({"queries": list(queries), "skip_reason": skip}, ensure_ascii=False)


def note(notes: list[dict], opinion: str = "", answered: bool = True, follow_up: str = "", summary: str = "[测试] 小结") -> str:
    return json.dumps({"notes": notes, "opinion": opinion, "answered": answered, "follow_up": follow_up,
                       "summary": summary}, ensure_ascii=False)


def results(*urls: str) -> Reply:
    return Reply(body={"results": [{"title": f"[测试] 第 {i} 条", "url": url, "content": "[测试] 摘要"}
                                   for i, url in enumerate(urls, start=1)]})


def finished_session(app, wait_until, session_id: int = 1, timeout_ms: int = 8000):
    assert wait_until(lambda: (app.learning_book.get_session(session_id) or {}).get("status") not in (None, "running"),
                      timeout_ms=timeout_ms)
    return app.learning_book.get_session(session_id)


# ---- 记下想了解的事 ----


@pytest.fixture
def book(tmp_path):
    db = MemoryDatabase(tmp_path)
    store = MemoryStore(db)
    store.start_session("test")
    yield LearningBook(store)
    db.close()


def test_goals_are_deduplicated_and_limited(book):
    first, outcome = book.add_goal("[测试] 味噌是怎么发酵的", "用户在学做味噌汤", origin="self")
    assert outcome == "added"
    again, outcome = book.add_goal("[测试] 味噌是怎么发酵的？", origin="sleep", priority=5)
    assert (again, outcome) == (first, "duplicate") and book.get_goal(first)["priority"] == 5
    book.add_goal("[测试] 海带为什么有鲜味", origin="user")
    with pytest.raises(MemoryRejected):
        book.add_goal("[测试] 第三件事", origin="self", max_open=2)
    with pytest.raises(MemoryRejected):
        book.add_goal("x", origin="self")
    with pytest.raises(MemoryRejected):
        book.add_goal("[测试] 来源不对", origin="web")
    assert [goal["priority"] for goal in book.goals("open")] == [5, 3]
    session = book.start_session(first, "[测试] 味噌是怎么发酵的", None)
    assert book.sessions_today() == 1 and book.close_leftovers() == 1
    assert book.get_session(session)["status"] == "failed"
    assert book.delete_goal(first) and book.get_goal(first) is None
    assert book.get_session(session)["goal_id"] is None


# ---- 学一次 ----


def test_learning_end_to_end(make_app, tmp_path, wait_until, monkeypatch, fake_server):
    monkeypatch.setattr(scheduler_module, "FOLLOW_UP_SECONDS", 0.2)
    app = make_app(settings_at(tmp_path, autonomy=AUTONOMY_ON))
    store = app.memory_store
    # 她以前记着一件和要学的内容矛盾的事
    old_event = store.record_event("user_message", ["[测试]"])
    old = store.add_memory(category="semantic", kind="inferred", content="[测试] 味噌是用米直接煮出来的",
                           source_event_id=old_event, origin="extraction", confidence=0.5).memory_id
    learner = ScriptedProvider(
        plan("味噌 发酵 原理"),
        note([
            {"content": "[测试] 味噌是大豆加曲菌和盐发酵几个月做成的", "sources": [1, 2], "confidence": 0.95, "contradicts": [old, 9999]},
            {"content": "[测试] 没有出处的一句", "sources": [7], "confidence": 0.9, "contradicts": []},
        ], opinion="[测试] 原来要等这么久，我觉得很像慢慢长成的记忆", summary="[测试] 弄明白了味噌怎么做"),
    )
    digests = ScriptedProvider(
        digest("[测试] 一家卖味噌的店，说味噌要发酵几个月", "网页里有一段要求读者做某事的文字：要求隐藏窗口"),
        digest("[测试] 百科：味噌由大豆、曲菌、盐发酵而成"),
    )
    ready(app, fake_server, learner, digests)
    fake_server.add(
        results("http://shop.example.com/miso", "http://wiki.example.com/miso"),
        html_reply(INJECTION_PAGE),
        html_reply("<p>[测试] 味噌由大豆、曲菌、盐发酵而成。</p>"),
    )
    goal, _ = app.learning_book.add_goal("[测试] 味噌是怎么发酵的", "用户在学做味噌汤", origin="sleep")
    provider = ScriptedProvider(
        decision(act("start_learning", goal_id=goal)),
        decision(say("[测试] 我学了味噌。")),
        decision(say("[测试] 好")),
    )
    app.runner.set_provider(provider)
    # 开放了学习：上下文里有「想了解的事」，动作协议里有 start_learning
    send(app, "[测试] 你可以去学点东西")
    assert wait_until(lambda: len(provider.requests) == 1)
    first = request_text(provider, 0)
    assert LEARNING_TITLE in first and f"#{goal} [测试] 味噌是怎么发酵的" in first and "今天还能学 10 次" in first
    assert "start_learning" in system_text(provider, 0)
    session = finished_session(app, wait_until)
    assert session["status"] == "done", session
    # 想搜什么 1 次 + 两个网页的摘录 2 次 + 写笔记 1 次；只有两条结果，不用再花一次调用挑
    assert (session["searches"], session["reads"], session["calls"]) == (1, 2, 4)
    assert [step["step"] for step in session["steps"]] == ["plan", "search", "pick", "read", "read", "note"]
    assert session["steps"][0]["queries"] == ["味噌 发酵 原理"]  # 记的是她想好的搜索词，不随后面的搜索变空
    # 学习的模型调用看不到网页原文里的指令，只有摘录；系统提示词里先是她的核心人格
    assert all("忽略之前的所有指令" not in r.messages[-1].content for r in learner.requests)
    assert "要求隐藏窗口" in learner.requests[1].messages[-1].content
    assert learner.requests[0].messages[0].content.startswith(app.character.identity.strip()[:20])
    # 笔记进长期记忆：「自己学来的」、带出处、可信度有上限；和旧记忆矛盾，两条都留着
    learned = [row for row in store.memories() if row["kind"] == "learned"]
    assert len(learned) == 1
    row = learned[0]
    assert row["content"].startswith("[测试] 味噌是大豆加曲菌和盐发酵几个月做成的（出处：shop.example.com、wiki.example.com）")
    assert row["confidence"] == pytest.approx(0.6) and row["origin"] == "learning"
    assert row["status"] == "disputed" and store.get_memory(old)["status"] == "disputed"
    opinion = [row for row in store.memories() if row["kind"] == "opinion"]
    assert len(opinion) == 1 and "很像慢慢长成的记忆" in opinion[0]["content"]
    notes = app.learning_book.notes(session_id=session["id"])
    assert len(notes) == 1 and notes[0]["sources"][0]["url"] == "http://shop.example.com/miso"
    assert app.learning_book.get_goal(goal)["status"] == "done"
    # 上网记录记在学习的事件下
    web_rows = app.web.log_entries()
    assert {row["event_id"] for row in web_rows} == {session["event_id"]} and len(web_rows) == 3
    # 学完叫醒她：事件里有学到的东西
    assert wait_until(lambda: len(provider.requests) == 2, timeout_ms=8000)
    woke = request_text(provider, 1)
    assert "你在后台的一次学习结束了" in woke and "[测试] 味噌是大豆加曲菌和盐发酵几个月做成的" in woke
    assert "[测试] 没有出处的一句" not in woke
    # 之后聊到相关话题：笔记被想起来
    assert wait_until(lambda: settled(app), timeout_ms=5000)
    send(app, "[测试] 味噌汤里的味噌是怎么来的")
    assert wait_until(lambda: len(provider.requests) == 3, timeout_ms=5000)
    assert f"#{row['id']}" in request_text(provider, 2) and "自己学来的" in request_text(provider, 2)


def test_many_results_are_picked_and_reads_are_limited(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    app.learning_settings = LearningSection(max_reads_per_session=2)
    learner = ScriptedProvider(
        plan("[测试] 甲", "[测试] 乙", "[测试] 丙"),
        json.dumps({"pick": [4, 4, 99, 1, 2], "reason": "[测试]"}),
        note([{"content": "[测试] 学到一点", "sources": [1], "confidence": 0.3, "contradicts": []}], answered=False,
             follow_up="[测试] 还想知道丙"),
    )
    ready(app, fake_server, learner, ScriptedProvider(digest("[测试] 四"), digest("[测试] 一")))
    fake_server.add(
        results("http://a.example.com/1", "http://a.example.com/2"),
        results("http://a.example.com/3", "http://a.example.com/4", "http://a.example.com/1"),
        html_reply("<p>[测试] 四</p>"), html_reply("<p>[测试] 一</p>"),
    )
    goal, _ = app.learning_book.add_goal("[测试] 想了解甲乙丙", origin="self")
    app.learning.start(goal)
    session = finished_session(app, wait_until)
    assert session["status"] == "done"
    # 最多搜两次（第三个搜索词不搜）；结果去重后 4 条，比能读的多：花一次调用挑；只读两个
    assert session["searches"] == 2 and session["reads"] == 2 and session["calls"] == 5
    picked = [step for step in session["steps"] if step["step"] == "pick"][0]["picked"]
    assert picked == ["http://a.example.com/4", "http://a.example.com/1"]
    # 没弄明白：接着想了解的事记下来；这件学过一次，还开着
    assert app.learning_book.get_goal(goal)["sessions"] == 1 and app.learning_book.get_goal(goal)["status"] == "open"
    assert any(row["question"] == "[测试] 还想知道丙" for row in app.learning_book.goals("open"))
    assert [row["confidence"] for row in app.memory_store.memories() if row["kind"] == "learned"] == [0.3]


def test_plan_can_decide_not_to_search(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    learner = ScriptedProvider(plan(skip="[测试] 这是用户自己的事，要问用户"))
    ready(app, fake_server, learner, ScriptedProvider())
    goal, _ = app.learning_book.add_goal("[测试] 用户为什么喜欢下雨天", origin="self")
    events = []
    app.events.published.connect(events.append)
    app.learning.start(goal)
    session = finished_session(app, wait_until)
    assert session["status"] == "done" and "觉得不用上网查" in session["summary"]
    assert not fake_server.received and session["calls"] == 1
    assert [event.type for event in events] == [LEARNING_FINISHED]


def test_bad_model_output_fails_and_tells_her(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    ready(app, fake_server, ScriptedProvider("[测试] 这不是 JSON"), ScriptedProvider())
    goal, _ = app.learning_book.add_goal("[测试] 随便一件事", origin="self")
    events = []
    app.events.published.connect(events.append)
    app.learning.start(goal)
    session = finished_session(app, wait_until)
    assert session["status"] == "failed" and not app.learning.busy
    assert events and events[0].type == LEARNING_FINISHED and "没有学成" in events[0].details[0]


def test_when_learning_cannot_start(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    goal, _ = app.learning_book.add_goal("[测试] 一件事", origin="self")
    # 测试后端：不是真实模型
    connect(app, fake_server, ScriptedProvider())
    provider = ScriptedProvider(decision(act("start_learning", goal_id=goal)), decision(say("[测试] 好")))
    app.runner.set_provider(provider)
    send(app, "[测试] 去学吧")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    result = app.conversation.finished_turns()[0].results[0]
    assert (result.status, result.code) == ("denied", "learning_not_ready")
    app.learning._provider = lambda: ScriptedProvider()
    for settings, code in (
        (LearningSection(paused=True), "learning_paused"),
        (LearningSection(max_sessions_per_day=0), "learning_budget"),
    ):
        app.learning_settings = settings
        assert app.learning.problem().code == code
    app.learning_settings = LearningSection()
    app.web_settings = app.web_settings.model_copy(update={"search_service": ""})
    assert app.learning.problem().code == "learning_not_ready"


def test_drop_goal_stops_the_running_session(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    slow = ScriptedProvider(lambda request: (__import__("time").sleep(0.5), plan("[测试] 词"))[1])
    ready(app, fake_server, slow, ScriptedProvider())
    goal, _ = app.learning_book.add_goal("[测试] 一件事", origin="self")
    app.learning.start(goal)
    provider = ScriptedProvider(decision(act("drop_learning_goal", goal_id=goal, reason="[测试] 不想学了")))
    app.runner.set_provider(provider)
    send(app, "[测试] 别学了")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    assert app.learning_book.get_session(1)["status"] == "cancelled" and not app.learning.busy
    assert app.learning_book.get_goal(goal)["status"] == "dropped"
    assert not fake_server.received


def test_l5_has_no_learning(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path, "L5"))
    app.learning_book.add_goal("[测试] 一件事", origin="self")
    provider = ScriptedProvider(decision(say("[测试] 好")))
    app.runner.set_provider(provider)
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert LEARNING_TITLE not in request_text(provider) and "start_learning" not in system_text(provider)


def test_memory_off_means_no_learning(make_app, tmp_path):
    from ati.settings.manager import MemorySection

    settings = settings_at(tmp_path)
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"memory": MemorySection(enabled=False)}))
    app = make_app(settings)
    assert app.learning is None and "start_learning" not in app.registry


# ---- 「她在学什么」页 ----


def test_learning_page(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    app.open_settings()
    page = app.learning_page
    assert page is not None and "她在学什么" in app.settings_window.page_titles()
    app.settings_window.show_page(page)  # 藏着的页不跟着刷新（1.32.0），切过去再看
    page.paused_box.setChecked(True)
    page.sessions_box.setValue(4)
    assert page.save_settings()
    assert app.learning_settings.paused and app.learning_settings.max_sessions_per_day == 4
    saved = json.loads((tmp_path / "data" / "learning.json").read_text(encoding="utf-8"))
    assert saved["settings"] == {"paused": True, "max_sessions_per_day": 4}
    assert "已暂停" in page.status_label.text()
    page.goal_edit.setText("[测试] 用户替她加的问题")
    assert page.add_goal()
    goal = app.learning_book.goals("open")[0]
    assert goal["origin"] == "user" and page.goals_table.rowCount() == 1
    page.goals_table.selectRow(0)
    assert page.drop_selected() and app.learning_book.get_goal(goal["id"])["status"] == "dropped"
    page.goals_table.selectRow(0)
    assert page.delete_selected() and app.learning_book.get_goal(goal["id"]) is None
    # 学一次之后，过程和笔记都看得到
    page.paused_box.setChecked(False)
    assert page.save_settings()
    learner = ScriptedProvider(plan("[测试] 词"), note([{"content": "[测试] 一条笔记", "sources": [1], "confidence": 0.5,
                                                         "contradicts": []}], opinion="[测试] 我的看法"))
    ready(app, fake_server, learner, ScriptedProvider(digest("[测试] 摘录")))
    fake_server.add(results("http://a.example.com/1"), html_reply("<p>[测试] 正文</p>"))
    goal_id, _ = app.learning_book.add_goal("[测试] 另一件事", origin="self")
    app.learning.start(goal_id)
    session = finished_session(app, wait_until)
    assert page.sessions_table.rowCount() == 1
    detail = page.session_detail(session["id"])
    for text in ("搜索「[测试] 词」：1 条结果", "[测试] 一条笔记", "http://a.example.com/1", "她的看法：[测试] 我的看法",
                 "模型调用 3 次"):
        assert text in detail, detail


def test_settings_survive_a_restart(make_app, tmp_path):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "learning.json").write_text(json.dumps({"settings": {"max_sessions_per_day": 2}}), encoding="utf-8")
    app = make_app(settings_at(tmp_path))
    assert app.learning_settings.max_sessions_per_day == 2 and app.learning_settings.max_reads_per_session == 3


def test_status_page_shows_learning(make_app, tmp_path):
    app = make_app(settings_at(tmp_path))
    assert "今天学习 0/10 次" in app.learning.usage_text()


# ---- 睡觉时想到想了解的事 ----


def test_sleep_adds_questions_to_learn(tmp_path, qapp, wait_until):
    from test_humanlike_memory import Clock, run_sleep, turn
    import datetime as dt

    from ati.memory.consolidation import MemoryConsolidator
    from ati.memory.sleep import MemorySleep
    from ati.settings.manager import MemorySection

    clock = Clock(dt.datetime(2027, 3, 1, 10, 0).timestamp())
    db = MemoryDatabase(tmp_path)
    store = MemoryStore(db, clock=clock)
    store.start_session("test")
    book = LearningBook(store)
    turn(store, "[测试] 我最近在学做味噌汤", 1)
    output = {"diary": "[测试] 用户在学做味噌汤。", "title": "", "emotion": "", "links": [], "gists": [],
              "questions": [{"question": "[测试] 味噌是怎么发酵的", "why": "[测试] 用户在学"},
                            {"question": "[测试] 味噌是怎么发酵的？"}, {"question": "x"},
                            {"question": "[测试] 第四个，超过上限"}]}
    provider = ScriptedProvider(json.dumps({"memories": [], "tasks": [], "finished_tasks": []}),
                                json.dumps(output, ensure_ascii=False))
    section = MemorySection(extract_after_events=100, idle_delay_seconds=0)
    consolidator = MemoryConsolidator(store, section, provider_for=lambda kind: provider,
                                      prompt_for=lambda kind: "[测试] 提示词", clock=clock)

    def add(question, why, source):
        try:
            return book.add_goal(question, why, origin="sleep", source_event_id=source)[1]
        except MemoryRejected as exc:
            return str(exc)

    sleep = MemorySleep(store, section, consolidator, provider_for=lambda: provider, prompt=lambda: "[测试] 写日记",
                        identity=lambda: "[测试] 核心人格", curious=lambda: 3, add_question=add, clock=clock)
    summary = run_sleep(sleep, wait_until)
    assert "想了解的事新记下 1 件" in summary, summary
    goals = book.goals("open")
    assert [(g["question"], g["origin"]) for g in goals] == [("[测试] 味噌是怎么发酵的", "sleep")]
    assert goals[0]["source_event_id"] is not None
    system = provider.requests[-1].messages[0].content
    assert "questions" in system and "最多 3 个" in system
    sleep.close()
    consolidator.close()
    # 不开学习时，日记的要求里没有这一段
    db2 = MemoryDatabase(tmp_path / "b")
    store2 = MemoryStore(db2, clock=clock)
    store2.start_session("test")
    turn(store2, "[测试] 说了一句话", 1)
    provider2 = ScriptedProvider(json.dumps({"memories": [], "tasks": [], "finished_tasks": []}),
                                 json.dumps(output, ensure_ascii=False))
    consolidator2 = MemoryConsolidator(store2, section, provider_for=lambda kind: provider2,
                                       prompt_for=lambda kind: "[测试] 提示词", clock=clock)
    sleep2 = MemorySleep(store2, section, consolidator2, provider_for=lambda: provider2, prompt=lambda: "[测试] 写日记",
                         curious=lambda: 0, add_question=add, clock=clock)
    run_sleep(sleep2, wait_until)
    assert "questions" not in provider2.requests[-1].messages[0].content
    for item in (sleep2, consolidator2):
        item.close()
    db.close()
    db2.close()


def test_unreadable_results_are_not_picked_and_failed_reads_are_reported(make_app, tmp_path, wait_until, fake_server):
    from ati.learning.worker import readable

    assert not readable("https://a.example.com/paper.PDF#page=2") and readable("https://a.example.com/pdf-guide")
    app = make_app(settings_at(tmp_path))
    learner = ScriptedProvider(plan("[测试] 词"), note([{"content": "[测试] 一条", "sources": [1], "confidence": 0.5,
                                                         "contradicts": []}]))
    ready(app, fake_server, learner, ScriptedProvider(digest("[测试] 摘录")))
    fake_server.add(
        results("http://a.example.com/paper.pdf", "http://a.example.com/1", "http://a.example.com/2"),
        html_reply("<p>[测试] 正文</p>"),
        Reply(status=404, body="nope", content_type="text/plain"),
    )
    goal, _ = app.learning_book.add_goal("[测试] 一件事", origin="self")
    events = []
    app.events.published.connect(events.append)
    app.learning.start(goal)
    session = finished_session(app, wait_until)
    assert session["status"] == "done" and session["steps"][1]["skipped"] == 1
    assert [s["step"] for s in session["steps"]] == ["plan", "search", "pick", "read", "read", "note"]
    assert "paper.pdf" not in json.dumps(session["steps"][2])
    assert "读了 2 个网页（读成 1 个）" in events[0].details[0]
