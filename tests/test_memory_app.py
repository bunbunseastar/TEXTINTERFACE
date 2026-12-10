"""长期记忆接进程序之后：保存、重启后想起来、记忆动作、回想之后很快再醒来、空闲时整理。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.core import scheduler as scheduler_module
from ati.core.context import CARRIER_FACTS_WITH_MEMORY
from ati.core.conversation import Turn
from ati.memory.actions import RememberParams
from ati.memory.consolidation import EXTRACTION, REFLECTION, MemoryConsolidator
from ati.memory.database import MemoryDatabase
from ati.memory.service import MEMORIES_TITLE, PREVIOUS_TITLE, TASKS_TITLE, MemoryService
from ati.memory.store import MemoryRejected, MemoryStore
from ati.settings import AppConfig, AutonomySection, PermissionsConfig
from ati.settings.manager import MemorySection
from test_app_smoke import ALLOW_ALL, display_text, make_settings, send, settled

MEMORY_ACTIONS = {"remember": True, "recall": True, "finish_task": True}
WITH_MEMORY = PermissionsConfig(actions={**ALLOW_ALL.actions, **MEMORY_ACTIONS})
AUTONOMY_ON = AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60)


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


def last_user_message(provider: ScriptedProvider, index: int = -1) -> str:
    return provider.requests[index].messages[-1].content


def system_message(provider: ScriptedProvider, index: int = -1) -> str:
    return provider.requests[index].messages[0].content


# ---- 程序里 ----


def test_memory_survives_a_restart(make_app, tmp_path, wait_until):
    remember = act(
        "remember", content="[测试] 用户养了一只叫团子的猫", category="semantic", kind="user_stated", importance=4
    )
    first = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    provider = ScriptedProvider(decision(say("[测试] 记住了"), remember))
    first.runner.set_provider(provider)
    send(first, "[测试] 我养了一只猫，叫团子")
    assert wait_until(lambda: len(first.conversation.finished_turns()) == 1 and settled(first))
    results = first.conversation.finished_turns()[0].results
    assert [r.status for r in results] == ["ok", "ok"] and results[1].data["saved_as"] == "memory"
    # 有记忆时，「当前载体的实际情况」换成说明记忆的写法
    assert CARRIER_FACTS_WITH_MEMORY in system_message(provider)
    first.shutdown()

    # 重新启动：同一个数据目录
    second = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    provider = ScriptedProvider(decision(say("[测试] 团子很好")))
    second.runner.set_provider(provider)
    send(second, "[测试] 团子最近怎么样")
    assert wait_until(lambda: len(second.conversation.finished_turns()) == 1 and settled(second))
    request = last_user_message(provider)
    assert MEMORIES_TITLE in request and "[测试] 用户养了一只叫团子的猫" in request
    # 刚启动：附上上一次运行最后的交流，包括双方说过的话
    assert PREVIOUS_TITLE in request
    assert "用户：[测试] 我养了一只猫，叫团子" in request and "你：[测试] 记住了" in request
    assert second.memory_store.counts()["memories"] == 1
    assert second.memory_store.conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2


def test_switching_backend_keeps_memory(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    app.runner.set_provider(
        ScriptedProvider(decision(act("remember", content="[测试] 用户喜欢蓝色", category="semantic", kind="user_stated")))
    )
    send(app, "[测试] 我喜欢蓝色")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    replacement = ScriptedProvider(decision(say("[测试] 好")), model="another-model")
    app.runner.set_provider(replacement)
    send(app, "[测试] 我喜欢什么颜色")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 2 and settled(app))
    assert "[测试] 用户喜欢蓝色" in last_user_message(replacement)


def test_memory_actions_need_permission(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path))  # ALLOW_ALL 只有身体动作
    provider = ScriptedProvider(decision(act("remember", content="[测试] 内容", category="semantic")))
    app.runner.set_provider(provider)
    send(app, "[测试] 记一下")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    assert app.conversation.finished_turns()[0].results[0].status == "denied"
    assert app.memory_store.counts()["memories"] == 0
    # 没有允许的动作不出现在动作协议里
    assert '"remember"' not in system_message(provider) and "- remember" not in system_message(provider)


def test_recall_wakes_again_soon_with_the_result(make_app, tmp_path, wait_until, monkeypatch):
    monkeypatch.setattr(scheduler_module, "FOLLOW_UP_SECONDS", 0.2)
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY, autonomy=AUTONOMY_ON))
    app.memory_store.add_memory(
        category="episodic", kind="observed", content="[测试] 上周一起看了流星雨",
        source_event_id=app.memory_store.record_event("user_message"), origin="user",
    )
    provider = ScriptedProvider(
        decision(act("recall", query="流星雨")),
        decision(act("recall", query="流星雨")),  # 再查一次也不会连着再醒
    )
    app.runner.set_provider(provider)
    send(app, "[测试] 还记得那天晚上吗")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 2 and settled(app), timeout_ms=5000)
    follow_up = app.conversation.finished_turns()[1]
    assert follow_up.event != "user_message"
    assert any("你上一次用了 recall，结果在上一次动作的执行结果里" in detail for detail in follow_up.details)
    request = last_user_message(provider)
    assert "你上一次动作的执行结果" in request and "[测试] 上周一起看了流星雨" in request
    # 第二次 recall 之后按正常间隔，不会再连着醒
    assert not app.scheduler.status().next_wake_reason.startswith("你上一次用了")


def test_memory_off_in_settings(make_app, tmp_path, wait_until):
    settings = make_settings(tmp_path, permissions=WITH_MEMORY)
    settings = type(settings)(
        root=settings.root,
        app=settings.app.model_copy(update={"memory": MemorySection(enabled=False)}),
        models=settings.models,
        permissions=settings.permissions,
    )
    app = make_app(settings)
    assert app.memory is None and app.consolidator is None
    assert "remember" not in app.registry.names()
    assert not (tmp_path / "data" / "memory.sqlite3").exists()
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))


def test_unusable_database_does_not_stop_the_program(make_app, tmp_path, wait_until):
    data = tmp_path / "data"
    data.mkdir()
    db = MemoryDatabase(data)
    db.open()
    db.conn.execute("INSERT INTO schema_version VALUES (99, 0, '[测试] 未来的版本')")
    db.close()
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    assert app.memory is None
    assert "长期记忆这一次没有打开" in display_text(app)
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))


def test_backup_on_start_and_restore(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    source = store.record_event("user_message")
    store.add_memory(category="semantic", kind="observed", content="[测试] 第一条", source_event_id=source, origin="user")
    app.shutdown()

    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    backups = app.memory_db.list_backups()
    assert len(backups) == 1 and backups[0].stem.endswith("-auto")
    store = app.memory_store
    store.add_memory(
        category="semantic", kind="observed", content="[测试] 备份之后才有的",
        source_event_id=store.record_event("user_message"), origin="user",
    )
    message = app.restore_memory(backups[0])
    assert message.startswith("已经从")
    assert [m["content"] for m in store.memories()] == ["[测试] 第一条"]
    # 恢复之后照常保存
    app.runner.set_provider(ScriptedProvider(decision(say("[测试] 好"))))
    send(app, "[测试] 恢复之后")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    assert store.search_messages("恢复之后")


# ---- MemoryService ----


@pytest.fixture
def store(tmp_path):
    db = MemoryDatabase(tmp_path)
    store = MemoryStore(db)
    store.start_session("test")
    yield store
    db.close()


def test_user_stated_only_while_answering_the_user(store):
    current: list[Turn] = [Turn(1, "autonomous_wake", ())]
    service = MemoryService(store, current_turn=lambda: current[0])
    params = RememberParams(content="[测试] 用户说的", category="semantic", kind="user_stated")
    with pytest.raises(MemoryRejected):
        service.remember(params)
    data = service.remember(params.model_copy(update={"kind": "inferred"}))
    assert data.saved_as == "memory" and store.get_memory(data.id)["kind"] == "inferred"

    current[0] = Turn(2, "user_message", ("[测试] 我说的",))
    assert service.remember(RememberParams(content="[测试] 用户明说的事", category="semantic", kind="user_stated")).outcome == "added"
    task = service.remember(RememberParams(content="[测试] 明天提醒用户喝水", category="task"))
    assert task.saved_as == "task" and store.open_tasks()[0]["content"] == "[测试] 明天提醒用户喝水"
    # 这一轮结束时，提前登记的事件被更新而不是重复
    service.record_turn(current[0])
    assert store.last_event_id() == 2


def test_no_current_turn_is_rejected(store):
    service = MemoryService(store)
    with pytest.raises(MemoryRejected):
        service.remember(RememberParams(content="[测试] 内容", category="semantic"))


def test_context_sections_and_recall(store):
    service = MemoryService(store)
    source = store.record_event("user_message")
    store.add_memory(category="semantic", kind="user_stated", content="[测试] 用户在学大提琴", source_event_id=source, origin="user")
    store.add_task("[测试] 下次问问用户的演出", source_event_id=source, origin="remember")
    sections = dict(service.context_sections("大提琴练得怎么样", []))
    assert "[测试] 用户在学大提琴" in sections[MEMORIES_TITLE]
    assert "[测试] 下次问问用户的演出" in sections[TASKS_TITLE]
    assert PREVIOUS_TITLE not in sections  # 没有上一次运行

    data = service.recall("大提琴", 5)
    assert [m.content for m in data.memories] == ["[测试] 用户在学大提琴"]
    task_id = service.recall("演出", 5).tasks[0].id
    assert service.finish_task(task_id, "done") and store.open_tasks() == []
    assert not service.finish_task(999, "done")


# ---- 记忆整理 ----


def consolidator_for(store, qapp, provider, **settings):
    section = MemorySection(extract_after_events=2, reflect_after_actions=100, idle_delay_seconds=0, **settings)
    return MemoryConsolidator(
        store, section, provider_for=lambda kind: provider, prompt_for=lambda kind: f"[测试] {kind} 提示词"
    )


def add_user_turns(store, *texts):
    return [store.record_turn(Turn(number, "user_message", (text,))) for number, text in enumerate(texts, start=1)]


def test_extraction_saves_only_well_sourced_items(store, qapp, wait_until):
    first, second = add_user_turns(store, "[测试] 我下周去旅行", "[测试] 回来再聊")
    wake = store.record_event("autonomous_wake")
    output = {
        "memories": [
            {"category": "episodic", "kind": "user_stated", "content": "[测试] 用户下周去旅行", "source_event_id": first},
            {"category": "semantic", "kind": "observed", "content": "[测试] 来源不在这次的事件里", "source_event_id": 9999},
            {"category": "semantic", "kind": "user_stated", "content": "[测试] 没有用户说话的事件", "source_event_id": wake},
        ],
        "tasks": [{"content": "[测试] 用户回来后问问旅行", "source_event_id": second}],
        "finished_tasks": [],
    }
    provider = ScriptedProvider(json.dumps(output, ensure_ascii=False))
    consolidator = consolidator_for(store, qapp, provider)
    done: list[tuple[str, str]] = []
    consolidator.finished.connect(lambda kind, summary: done.append((kind, summary)))

    assert consolidator.check()
    assert wait_until(lambda: bool(done))
    assert done[0][0] == EXTRACTION and "新记下 1 条" in done[0][1] and "没有采用 2 条" in done[0][1]
    assert [m["content"] for m in store.memories()] == ["[测试] 用户下周去旅行"]
    assert store.memories()[0]["origin"] == "extraction"
    assert [t["content"] for t in store.open_tasks()] == ["[测试] 用户回来后问问旅行"]
    # 进度往前移：同样的事件不会再整理一次
    assert consolidator.pending(EXTRACTION) == []
    request = provider.requests[0]
    assert request.messages[0].content.startswith("[测试] extraction 提示词")
    assert "[测试] 我下周去旅行" in request.messages[1].content
    consolidator.close()


def test_unusable_output_keeps_the_events(store, qapp, wait_until):
    add_user_turns(store, "[测试] 一", "[测试] 二")
    consolidator = consolidator_for(store, qapp, ScriptedProvider("[测试] 不是 JSON"))
    done: list[str] = []
    consolidator.finished.connect(lambda kind, summary: done.append(summary))
    assert consolidator.check()
    assert wait_until(lambda: bool(done))
    assert "无法使用" in done[0]
    assert len(consolidator.pending(EXTRACTION)) == 2  # 下次还会整理
    consolidator.close()


def test_consolidation_limits(store, qapp):
    add_user_turns(store, "[测试] 只有一件事")
    consolidator = consolidator_for(store, qapp, ScriptedProvider())
    assert not consolidator.check()  # 还没攒够
    add_user_turns(store, "[测试] 第二件事")

    # 测试后端：不整理，说明原因
    mock = consolidator_for(store, qapp, None)
    assert not mock.check() and "测试后端" in mock.last_result

    # 今天的次数用完了
    limited = consolidator_for(store, qapp, ScriptedProvider(), max_calls_per_day=0)
    assert not limited.check()

    # 角色正忙：稍后再看
    busy = MemoryConsolidator(
        store, MemorySection(extract_after_events=2, idle_delay_seconds=60),
        provider_for=lambda kind: ScriptedProvider(), prompt_for=lambda kind: "[测试]", agent_idle=lambda: False,
    )
    assert not busy.check()
    # 关掉自动整理
    off = consolidator_for(store, qapp, ScriptedProvider(), consolidate=False)
    assert not off.check()
    assert off.run_now(REFLECTION) == "没有新的事件需要整理"
    for item in (consolidator, mock, limited, busy, off):
        item.close()


def test_reflection_saves_experience(store, qapp, wait_until):
    turn = Turn(1, "autonomous_wake", ())
    event = store.record_turn(turn)
    store.conn.execute(
        "INSERT INTO action_history (at, event_id, action, params, status, code, message) VALUES (0, ?, 'move_window', '{}', 'ok', 'ok', '')",
        (event,),
    )
    output = {"experiences": [{"content": "[测试] 移动窗口之前先看看屏幕范围", "source_event_id": event}]}
    consolidator = consolidator_for(store, qapp, ScriptedProvider(json.dumps(output, ensure_ascii=False)))
    done: list[str] = []
    consolidator.finished.connect(lambda kind, summary: done.append(kind))
    assert consolidator.run_now(REFLECTION) == "已开始整理"
    assert wait_until(lambda: bool(done))
    memory = store.memories()[0]
    assert (memory["kind"], memory["category"], memory["origin"]) == ("experience", "procedural", "reflection")
    consolidator.close()


def test_app_config_has_memory_defaults():
    memory = AppConfig().memory
    assert memory.enabled and memory.consolidate and memory.backup_on_start


# ---- 工作台「记忆」页 ----


def test_memory_page(make_app, tmp_path, wait_until):
    app =make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    source = store.record_event("user_message")
    first = store.add_memory(category="semantic", kind="observed", content="[测试] 第一条", source_event_id=source, origin="user").memory_id
    store.add_task("[测试] 一件事", source_event_id=source, origin="remember")
    app.open_settings()
    page = app.memory_page
    assert page is not None and app.settings_window.has_page(page)
    page.refresh()
    assert page.memory_table.rowCount() == 1 and page.memory_table.item(0, 1).text() == "[测试] 第一条"
    assert page.task_table.rowCount() == 1
    assert "长期记忆 1 条" in page.summary.text()

    # 标记失效：默认筛选里看不到了，但没有删除
    page.memory_table.selectRow(0)
    assert page.invalidate_button.isEnabled() and not page.activate_button.isEnabled()
    page.invalidate_button.click()
    assert store.get_memory(first)["status"] == "invalid" and page.memory_table.rowCount() == 0
    page.filter.setCurrentIndex(1)
    page.memory_table.selectRow(0)
    page.activate_button.click()
    assert store.get_memory(first)["status"] == "active"

    page.task_table.selectRow(0)
    assert page.done_button.isEnabled() and not page.reopen_button.isEnabled()
    assert page.task_table.item(0, 4).text() == "还没做"
    page.done_button.click()
    # 做完了：不再算没做完，但还留在表里、划掉，写明是谁什么时候标的
    assert store.open_tasks() == [] and page.task_table.rowCount() == 1
    assert page.task_table.item(0, 1).font().strikeOut() and page.task_table.item(0, 4).text().startswith("做完了（")
    assert page.task_table.item(0, 4).text().endswith("你标的）")
    assert not page.done_button.isEnabled() and page.reopen_button.isEnabled()
    page.reopen_button.click()  # 标错了，改回来
    assert len(store.open_tasks()) == 1 and not page.task_table.item(0, 1).font().strikeOut()
    page.task_table.selectRow(0)
    page.done_button.click()
    assert page.task_table.minimumHeight() >= page.task_table.fontMetrics().height() * 7

    # 测试后端：整理不了，说明原因
    page.extract_button.click()
    assert "测试后端" in page.message.text() or "没有新的事件" in page.message.text()

    # 备份，再恢复（先问用户）
    page.backup_button.click()
    assert page.backup_list.count() == 1 and "manual" in page.backup_list.item(0).text()
    store.add_memory(category="semantic", kind="observed", content="[测试] 备份之后", source_event_id=source, origin="user")
    asked: list[str] = []
    page._confirm = lambda parent, title, text: asked.append(text) or False
    page.backup_list.setCurrentRow(0)
    page.restore_button.click()
    assert asked and store.counts()["memories"] == 2  # 用户点了「否」
    page._confirm = lambda parent, title, text: True
    page.restore_button.click()
    assert "已经从" in page.message.text() and store.counts()["memories"] == 1
    assert page.backup_list.count() == 2  # 多了恢复之前自动做的那份



def test_experience_and_tasks_come_back_after_restart(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    source = store.record_event("autonomous_wake")
    store.add_memory(
        category="procedural", kind="experience", content="[测试] 窗口移得太快用户会吓一跳，慢一点比较好",
        source_event_id=source, origin="reflection",
    )
    store.add_task("[测试] 等用户考完试问问结果", source_event_id=source, origin="extraction")
    app.shutdown()

    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    provider = ScriptedProvider(decision(say("[测试] 好")))
    app.runner.set_provider(provider)
    send(app, "[测试] 移动窗口的时候要注意什么")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    request = last_user_message(provider)
    assert "[测试] 窗口移得太快用户会吓一跳" in request and "经验" in request
    assert TASKS_TITLE in request and "[测试] 等用户考完试问问结果" in request


def test_filling_a_table_measures_the_columns_once(qapp):
    """1.19.3：填表时把「按内容」的列先定住，填完恢复；填的内容、列宽和直接填的一样。"""
    from PySide6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

    from ati.dev.table_fill import filling

    def make() -> QTableWidget:
        table = QTableWidget(0, 3)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        return table

    def fill(table: QTableWidget) -> None:
        table.setRowCount(50)
        for row in range(50):
            for column in range(3):
                table.setItem(row, column, QTableWidgetItem(f"[测试] {row}-{column}" + "长" * (row % 7)))

    plain, fast = make(), make()
    fill(plain)
    with filling(fast):
        assert fast.horizontalHeader().sectionResizeMode(0) == QHeaderView.ResizeMode.Fixed
        assert fast.horizontalHeader().sectionResizeMode(1) == QHeaderView.ResizeMode.Stretch
        assert not fast.updatesEnabled()
        fill(fast)
    header = fast.horizontalHeader()
    assert [header.sectionResizeMode(c) for c in range(3)] == [
        QHeaderView.ResizeMode.ResizeToContents, QHeaderView.ResizeMode.Stretch, QHeaderView.ResizeMode.ResizeToContents
    ]
    assert fast.updatesEnabled() and fast.rowCount() == 50 and fast.item(49, 2).text() == plain.item(49, 2).text()
    assert header.sectionSize(0) == plain.horizontalHeader().sectionSize(0)


def test_memory_page_edits_and_deletes(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    source = store.record_event("user_message")
    memory_id = store.add_memory(category="semantic", kind="observed", content="[测试] 用户说她不吃香菜", source_event_id=source, origin="extraction").memory_id
    task_id = store.add_task("[测试] 问问用户考试", source_event_id=source, origin="remember").memory_id
    app.open_settings()
    page = app.memory_page
    page.refresh()
    assert not page.edit_button.isEnabled() and not page.delete_button.isEnabled()

    # 修改：对话框里改了什么就存什么；取消就不改
    page.memory_table.selectRow(0)
    assert page.edit_button.isEnabled() and page.delete_button.isEnabled()
    shown: list[dict] = []
    page._edit = lambda parent, values, task: shown.append(values) or None
    page.edit_button.click()
    assert shown[0]["content"] == "[测试] 用户说她不吃香菜" and store.get_memory(memory_id)["content"] == "[测试] 用户说她不吃香菜"
    page._edit = lambda parent, values, task: {
        "content": "[测试] 阿禾说她不吃香菜", "category": "relational", "kind": "user_stated", "importance": 4, "confidence": 0.9,
    }
    page.edit_button.click()
    row = store.get_memory(memory_id)
    assert row["content"] == "[测试] 阿禾说她不吃香菜" and row["category"] == "relational" and row["importance"] == 4
    assert page.memory_table.item(0, 1).text() == "[测试] 阿禾说她不吃香菜"
    # 不合规定的不保存，说明原因
    page.memory_table.selectRow(0)
    page._edit = lambda parent, values, task: {"content": "x", "category": "semantic", "kind": "observed", "importance": 3, "confidence": 0.5}
    page.edit_button.click()
    assert "没有保存" in page.message.text() and store.get_memory(memory_id)["content"] == "[测试] 阿禾说她不吃香菜"

    # 删除：先问；点「否」不删；点「是」先备份再删
    page.memory_table.selectRow(0)
    asked: list[str] = []
    page._confirm = lambda parent, title, text: asked.append(text) or False
    page.delete_button.click()
    assert asked and "阿禾说她不吃香菜" in asked[0] and store.get_memory(memory_id) is not None
    page._confirm = lambda parent, title, text: True
    page.delete_button.click()
    assert store.get_memory(memory_id) is None and page.memory_table.rowCount() == 0
    backups = [path.name for path in app.memory_db.list_backups()]
    assert any(name.endswith("-before-delete.sqlite3") for name in backups)
    assert "已删除" in page.message.text()

    # 事项：修改和删除
    page.task_table.selectRow(0)
    assert page.task_edit_button.isEnabled() and page.task_delete_button.isEnabled()
    page._edit = lambda parent, values, task: {"content": "[测试] 问问阿禾考试"} if task else None
    page.task_edit_button.click()
    assert store.get_task(task_id)["content"] == "[测试] 问问阿禾考试"
    page.task_table.selectRow(0)
    page.task_delete_button.click()
    assert store.get_task(task_id) is None and page.task_table.rowCount() == 0


def test_memory_edit_dialog_returns_the_values(qapp):
    from ati.dev.memory_page import MemoryEditDialog

    dialog = MemoryEditDialog(
        None,
        {"content": "[测试] 原来", "category": "procedural", "kind": "experience", "importance": 2, "confidence": 0.4,
         "gist": "[测试] 大概", "emotion": "sadness", "emotion_intensity": 0.6},
    )
    assert dialog.values() == {
        "content": "[测试] 原来", "category": "procedural", "kind": "experience", "importance": 2, "confidence": 0.4,
        "gist": "[测试] 大概", "emotion": "sadness", "emotion_intensity": 0.6,
    }
    dialog.content.setPlainText("[测试] 改了")
    assert dialog.values()["content"] == "[测试] 改了"
    # 事项：内容和日子
    assert MemoryEditDialog(None, {"content": "[测试] 事"}, task=True).values() == {"content": "[测试] 事", "due": None}
    task = MemoryEditDialog(None, {"content": "[测试] 事", "due_at": 1_800_000_000.0}, task=True)
    assert task.has_due.isChecked() and task.values()["due"] == dt.date.fromtimestamp(1_800_000_000.0).isoformat()
    task.has_due.setChecked(False)
    assert task.values()["due"] is None


# ---- 记忆里的称呼 ----


def test_memory_naming_follows_settings(store, qapp, wait_until):
    from ati.memory.consolidation import content_rule

    rule = content_rule(MemorySection(user_name="阿禾", self_name="我"))
    assert "她自己写成「我」" in rule and "用户写成「阿禾」" in rule and "「用户」就是阿禾" in rule
    assert "第三人称" not in rule
    add_user_turns(store, "[测试] 一", "[测试] 二")
    provider = ScriptedProvider(json.dumps({"memories": [], "tasks": [], "finished_tasks": []}))
    consolidator = consolidator_for(store, qapp, provider, user_name="阿禾")
    done: list[str] = []
    consolidator.finished.connect(lambda kind, summary: done.append(summary))
    assert consolidator.check()
    assert wait_until(lambda: bool(done))
    system = provider.requests[0].messages[0].content
    assert "用户写成「阿禾」" in system and "{content_rule}" not in system
    consolidator.close()


def test_remember_description_uses_the_names(make_app, tmp_path):
    settings = make_settings(tmp_path, permissions=WITH_MEMORY)
    memory = settings.app.memory.model_copy(update={"user_name": "阿禾"})
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"memory": memory}))
    app = make_app(settings)
    description = app.registry.get("remember").description
    # 示例人设的 persona.toml 写了称呼，它比 app.toml 的 [memory] 优先
    assert "你自己写成「我」，用户写成「阿青」" in description


def test_real_config_calls_the_user_by_the_chosen_name(project_root):
    from ati.settings import SettingsManager

    memory = SettingsManager(project_root).load().app.memory
    # 人设的 persona.toml 没写称呼时才用这里的
    assert memory.user_name == "用户" and memory.self_name == "我"


# ---- 导出 ----


def test_export_memories_to_markdown_and_json(tmp_path):
    import datetime as dt

    from ati.memory.export import export_memories

    db = MemoryDatabase(tmp_path / "data")
    db.open()
    store = MemoryStore(db)
    source = store.record_event("user_message")
    store.record_turn(Turn(number=1, event="user_message", texts=("[测试] 你好",)), event_id=source)
    kept = store.add_memory(category="semantic", kind="user_stated", content="[测试] 阿禾不吃香菜", source_event_id=source, origin="remember").memory_id
    gone = store.add_memory(category="episodic", kind="observed", content="[测试] 一件过时的事", source_event_id=source, origin="extraction").memory_id
    store.set_status(gone, "invalid", "[测试] 不对")
    store.add_task("[测试] 问问考试", source_event_id=source, origin="remember")
    before = store.counts()
    now = dt.datetime(2026, 12, 4, 15, 0)

    counts = export_memories(store, tmp_path / "out" / "导出.md", now=now)
    assert counts["memories"] == 2 and counts["tasks"] == 1
    text = (tmp_path / "out" / "导出.md").read_text(encoding="utf-8")
    assert "# 记忆导出" in text and "导出时间：2026-12-04 15:00" in text
    assert f"[#{kept}] [测试] 阿禾不吃香菜" in text and "### 语义记忆" in text
    assert "[测试] 问问考试" in text
    assert text.index("[测试] 一件过时的事") > text.index("## 已失效或被取代的记忆")

    export_memories(store, tmp_path / "out" / "导出.json", now=now)
    payload = json.loads((tmp_path / "out" / "导出.json").read_text(encoding="utf-8"))
    assert payload["format"] == "ati-memory-export" and payload["exported_at"] == "2026-12-04T15:00:00"
    assert {memory["status"] for memory in payload["memories"]} == {"active", "invalid"}
    assert payload["tasks"][0]["content"] == "[测试] 问问考试"
    assert payload["messages"][0]["text"] == "[测试] 你好"

    with pytest.raises(ValueError):
        export_memories(store, tmp_path / "out" / "导出.txt")
    assert store.counts() == before  # 导出不改动记忆库
    assert not list((tmp_path / "out").glob("*.tmp"))
    db.close()


def test_memory_page_exports(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    source = store.record_event("user_message")
    store.add_memory(category="semantic", kind="observed", content="[测试] 要导出的一条", source_event_id=source, origin="user")
    app.open_settings()
    page = app.memory_page

    suggested: list[str] = []
    page._choose_export_path = lambda parent, name: suggested.append(name) or None
    page.export_button.click()  # 取消：什么都不做
    assert suggested[0].startswith("记忆导出-") and suggested[0].endswith(".md")
    assert not list(tmp_path.glob("**/*.md"))

    target = tmp_path / "导出" / "我的记忆"  # 没写后缀时补上 .md
    page._choose_export_path = lambda parent, name: target
    page.export_button.click()
    written = target.with_name("我的记忆.md")
    assert "[测试] 要导出的一条" in written.read_text(encoding="utf-8")
    assert "已导出到" in page.message.text() and "记忆 1 条" in page.message.text()

    page._choose_export_path = lambda parent, name: tmp_path / "导出" / "全部.json"
    page.export_button.click()
    assert "交流记录" in page.message.text()
    assert json.loads((tmp_path / "导出" / "全部.json").read_text(encoding="utf-8"))["memories"][0]["content"] == "[测试] 要导出的一条"


def test_finished_tasks_stay_crossed_out_for_a_while(make_app, tmp_path):
    import time as _time

    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    source = store.record_event("user_message")
    mine = store.add_task("[测试] 她自己做完的", source_event_id=source, origin="remember").memory_id
    old = store.add_task("[测试] 很久以前做完的", source_event_id=source, origin="remember").memory_id
    store.add_task("[测试] 还没做的", source_event_id=source, origin="remember")
    store.finish_task(mine, "done", "[测试] 已经提醒过了")
    store.finish_task(old, "dropped", "[测试] 不用了")
    store.conn.execute("UPDATE pending_tasks SET updated_at = ? WHERE id = ?", (_time.time() - 31 * 86400, old))
    app.open_settings()
    page = app.memory_page
    page.refresh()
    texts = [page.task_table.item(row, 1).text() for row in range(page.task_table.rowCount())]
    assert texts == ["[测试] 还没做的", "[测试] 她自己做完的"]  # 没做完的在前；30 天前的不显示
    assert page.task_table.item(1, 4).text().endswith("她标的）") and page.task_table.item(1, 1).font().strikeOut()
    page.task_table.selectRow(1)
    viewer = page.view_selected_task()
    assert "她写的：[测试] 已经提醒过了" in viewer.text.toPlainText()
    viewer.close()
