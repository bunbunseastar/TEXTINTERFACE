"""P10 拟人记忆：强度和遗忘、情绪、大意、联想、日记周记章节、每天睡一觉、事项的日子。

时间用假的时钟往前拨，不用真的等。模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3

import pytest

from agent_rig import ScriptedProvider
from ati.core.conversation import Turn
from ati.core.events import TASK_DUE, Event
from ati.memory import dynamics
from ati.memory.actions import RememberParams
from ati.memory.consolidation import EXTRACTION, MemoryConsolidator, parse_due
from ati.memory.database import MIGRATIONS, MemoryDatabase
from ati.memory.reminders import TaskReminders
from ati.memory.service import BLURRED_MARK, DIARY_TITLE, MEMORIES_TITLE, TASKS_TITLE, MemoryService, render_memory
from ati.memory.sleep import DIARY_CURSOR, MemorySleep, sleep_day
from ati.memory.store import MemoryRejected, MemoryStore, date_start, day_start
from ati.settings.manager import MemorySection

DAY = 86400.0


class Clock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, days: float = 0.0, hours: float = 0.0) -> None:
        self.now += days * DAY + hours * 3600


@pytest.fixture
def clock() -> Clock:
    # 一个固定的白天：2027-03-01 10:00（本地时间）
    return Clock(dt.datetime(2027, 3, 1, 10, 0).timestamp())


@pytest.fixture
def store(tmp_path, clock):
    db = MemoryDatabase(tmp_path)
    store = MemoryStore(db, clock=clock)
    store.start_session("test")
    yield store
    db.close()


def turn(store: MemoryStore, text: str, number: int = 1) -> int:
    """用户说了一句话（时间用假时钟的）。返回事件编号。"""
    return store.record_turn(Turn(number, "user_message", (text,), at=store._clock()))


def source(store: MemoryStore, text: str = "[测试] 用户说的话") -> int:
    return turn(store, text)


def add(store: MemoryStore, content: str, **kwargs) -> int:
    values = {"category": "episodic", "kind": "observed", "origin": "extraction", "importance": 3, "confidence": 0.8}
    values.update(kwargs)
    return store.add_memory(content=content, source_event_id=source(store), **values).memory_id


# ---- 强度的计算 ----


def test_stability_grows_with_importance_and_emotion():
    assert dynamics.initial_stability(1) < dynamics.initial_stability(3) < dynamics.initial_stability(5)
    assert dynamics.initial_stability(3) == pytest.approx(dynamics.BASE_STABILITY_DAYS)
    assert dynamics.initial_stability(3, 1.0) == pytest.approx(2 * dynamics.BASE_STABILITY_DAYS)
    assert dynamics.initial_stability(3, 7.0) == dynamics.initial_stability(3, 1.0)  # 情绪强度最多算 1


def test_retention_follows_the_forgetting_curve():
    row = {"importance": 3, "stability": 7.0, "reinforced_at": 0.0}
    assert dynamics.retention(row, 0.0) == pytest.approx(1.0)
    assert dynamics.retention(row, 7 * DAY) == pytest.approx(math.exp(-1))
    # 升级前的记忆没有存稳定度：按重要程度算；没有巩固时间：按上次想起、或记下的时间
    old = {"importance": 5, "stability": 0, "last_accessed_at": None, "created_at": 0.0}
    assert dynamics.retention(old, 28 * DAY) == pytest.approx(math.exp(-1))


def test_spaced_recall_strengthens_more_than_cramming():
    # 刚想起过又想起：几乎不变；快忘了再想起：涨得多（间隔重复）
    assert dynamics.reinforced_stability(7.0, 0.99, dynamics.RECALL_GAIN) == pytest.approx(7.07)
    assert dynamics.reinforced_stability(7.0, 0.2, dynamics.RECALL_GAIN) == pytest.approx(12.6)
    assert dynamics.reinforced_stability(7.0, 0.2, dynamics.MENTION_GAIN) > dynamics.reinforced_stability(7.0, 0.2, 1.0)
    assert dynamics.reinforced_stability(3000.0, 0.0, 5.0) == dynamics.MAX_STABILITY_DAYS


def test_emotion_names():
    assert dynamics.normalize_emotion("Sadness ") == "sadness"
    assert dynamics.normalize_emotion("难过") == "sadness"
    assert dynamics.normalize_emotion("忧郁的蓝") == ""
    assert dynamics.normalize_emotion(None) == ""
    # 真实运行里模型写过近义的说法
    assert dynamics.normalize_emotion("紧张") == "fear"
    assert dynamics.normalize_emotion("Nervous") == "fear"
    assert dynamics.normalize_emotion("开心") == "joy"


def test_remember_accepts_emotion_synonyms_but_not_nonsense():
    params = RememberParams.model_validate({"content": "考级很紧张", "category": "episodic", "emotion": "紧张"})
    assert params.emotion == "fear"
    with pytest.raises(ValueError):
        RememberParams.model_validate({"content": "考级很紧张", "category": "episodic", "emotion": "忧郁的蓝"})


# ---- 数据库 ----


def test_upgrade_to_v3_keeps_old_memories(tmp_path, clock):
    old = MemoryDatabase(tmp_path, migrations=MIGRATIONS[:2])
    old.open()
    old.conn.execute("INSERT INTO events (id, at, type) VALUES (1, 1, 'user_message')")
    old.conn.execute(
        "INSERT INTO memories (category, kind, content, source_event_id, origin, importance, created_at, updated_at) "
        "VALUES ('semantic', 'user_stated', '[测试] 升级之前就记得的', 1, 'remember', 5, ?, ?)",
        (clock.now - 2 * DAY, clock.now - 2 * DAY),
    )
    old.conn.execute(
        "INSERT INTO pending_tasks (content, origin, created_at, updated_at) VALUES ('[测试] 旧事项', 'remember', 1, 1)"
    )
    old.close()

    db = MemoryDatabase(tmp_path, migrations=MIGRATIONS[:3])
    db.open()
    assert db.version() == 3
    assert any("before-v3" in path.name for path in db.list_backups())
    store = MemoryStore(db, clock=clock)
    row = store.memories()[0]
    assert row["content"] == "[测试] 升级之前就记得的" and row["stability"] == 0 and row["gist"] == ""
    # 重要程度 5、两天没想起：还很清楚
    assert dynamics.retention(row, clock.now) == pytest.approx(math.exp(-2 / 28))
    assert store.open_tasks()[0]["due_at"] is None
    assert store.counts()["diary"] == 0
    db.close()


def test_new_memory_keeps_emotion_and_gist(store):
    memory_id = add(store, "[测试] 用户的猫走丢了三天", emotion="sadness", emotion_intensity=0.8, gist="[测试] 猫走丢过")
    row = store.get_memory(memory_id)
    assert (row["emotion"], row["emotion_intensity"], row["gist"]) == ("sadness", 0.8, "[测试] 猫走丢过")
    assert row["stability"] == pytest.approx(dynamics.initial_stability(3, 0.8))
    # 不认识的情绪当作没有，不会因此不记
    other = store.get_memory(add(store, "[测试] 另一件完全不同的事情", emotion="忧郁的蓝", emotion_intensity=0.9))
    assert (other["emotion"], other["emotion_intensity"]) == ("", 0.0)


# ---- 遗忘、模糊、再次提起 ----


def test_a_forgotten_memory_blurs_but_stays(store, clock):
    memory_id = add(store, "[测试] 用户周二吃了一碗加辣的牛肉面", importance=2, gist="[测试] 用户吃过一次面")
    clock.advance(days=30)
    rows = store.search_memories("牛肉面", include_important=False)
    assert [row["id"] for row in rows] == [memory_id]
    assert rows[0]["recall_strength"] < store.blur_below
    line = render_memory(rows[0])
    assert "[测试] 用户吃过一次面" in line and BLURRED_MARK in line and "加辣" not in line
    # 原文还在：设置里看得到，整理记忆时也给原文
    assert store.get_memory(memory_id)["content"] == "[测试] 用户周二吃了一碗加辣的牛肉面"
    assert "加辣" in render_memory(rows[0], blur=False)
    # 光是想起来补不回细节：刚想起过（强度回到 1）也还是模糊的
    again = store.search_memories("牛肉面", include_important=False)
    assert again[0]["recall_strength"] == pytest.approx(1.0) and again[0]["blurred_at"]
    # 又被提起了一次：重新清楚
    add(store, "[测试] 用户周二吃了一碗加辣的牛肉面", importance=2)
    assert store.get_memory(memory_id)["blurred_at"] is None
    assert store.get_memory(memory_id)["seen_count"] == 2


def test_recall_reinforces(store, clock):
    memory_id = add(store, "[测试] 用户在学大提琴")
    clock.advance(days=7)
    before = store.get_memory(memory_id)["stability"]
    store.search_memories("大提琴", include_important=False)
    after = store.get_memory(memory_id)
    assert after["stability"] > before and after["reinforced_at"] == clock.now and after["access_count"] == 1
    # 不算想起（touch=False）：不变
    clock.advance(days=3)
    store.search_memories("大提琴", include_important=False, touch=False)
    assert store.get_memory(memory_id)["stability"] == after["stability"]


def test_user_edit_makes_it_clear_again(store, clock):
    memory_id = add(store, "[测试] 用户说过一件小事", importance=1)
    clock.advance(days=60)
    assert store.update_strengths() == (1, 1)
    assert store.get_memory(memory_id)["blurred_at"]
    store.edit_memory(
        memory_id, content="[测试] 用户说过一件小事", category="episodic", kind="observed", importance=1, confidence=0.8,
        gist="[测试] 一件小事", emotion="joy", emotion_intensity=0.5,
    )
    row = store.get_memory(memory_id)
    assert row["blurred_at"] is None and row["gist"] == "[测试] 一件小事" and row["emotion"] == "joy"
    assert dynamics.retention(row, clock.now) == pytest.approx(1.0)


def test_blur_can_be_turned_off(store, clock):
    store.blur_below = 0.0
    add(store, "[测试] 用户说过一件小事", importance=1)
    clock.advance(days=365)
    assert store.update_strengths() == (0, 0)


def test_fading_memories_without_gist_are_listed(store, clock):
    fading = add(store, "[测试] 一件快忘了的小事", importance=1)
    add(store, "[测试] 一件快忘了但有大意的事", importance=1, gist="[测试] 有大意")
    add(store, "[测试] 一件重要的事情", importance=5)
    clock.advance(days=3)
    assert [row["id"] for row in store.fading_without_gist()] == [fading]
    assert store.set_gist(fading, "  [测试] 小事  ") and store.get_memory(fading)["gist"] == "[测试] 小事"
    assert not store.set_gist(fading, "")


# ---- 联想 ----


def test_links_are_checked(store):
    a = add(store, "[测试] 阿禾要去拔智齿")
    b = add(store, "[测试] 阿禾特别怕疼")
    assert store.add_link(b, a, "same_person")
    assert not store.add_link(a, b, "same_person")  # 没有方向的关系：反过来也是同一条
    assert store.add_link(b, a, "cause")
    assert {(link["other"], link["relation"]) for link in store.links_of(a)} == {(b, "same_person"), (b, "cause")}
    with pytest.raises(MemoryRejected):
        store.add_link(a, 999, "same_topic")
    with pytest.raises(MemoryRejected):
        store.add_link(a, a, "same_topic")
    with pytest.raises(MemoryRejected):
        store.add_link(a, b, "best_friends")
    store.delete_memory(b)
    assert store.links_of(a) == [] and store.link_count() == 0


def test_recalling_one_memory_brings_up_a_linked_one(store, clock):
    tooth = add(store, "[测试] 阿禾下周三去拔智齿")
    fear = add(store, "[测试] 阿禾特别怕疼，打针都要人陪")
    unrelated = add(store, "[测试] 用户喜欢下雨天")
    store.add_link(tooth, fear, "same_person", weight=0.8)
    store.add_link(tooth, unrelated, "same_topic", weight=0.1)
    rows = store.search_memories("拔智齿", include_important=False, associate=1)
    assert [row["id"] for row in rows] == [tooth, fear]
    assert rows[1]["recall_via"] == (tooth, "same_person")
    assert "由 #%d·同一个人 联想到" % tooth in render_memory(rows[1])
    # 没有 associate 就不联想
    assert [row["id"] for row in store.search_memories("拔智齿", include_important=False)] == [tooth]
    # 联想到的也算想起来了
    assert store.get_memory(fear)["access_count"] == 1


def test_blurred_memories_are_not_associated(store, clock):
    tooth = add(store, "[测试] 阿禾下周三去拔智齿", importance=5)
    fear = add(store, "[测试] 阿禾特别怕疼", importance=1)
    store.add_link(tooth, fear, "same_person")
    clock.advance(days=20)
    store.update_strengths()
    rows = store.search_memories("拔智齿", include_important=False, associate=2)
    assert [row["id"] for row in rows] == [tooth]


def test_associated_memories_are_reinforced_less(store, clock):
    """真实运行里发现：联想来的和直接想起的巩固得一样多，连在一起的记忆就永远不会淡。"""
    piano = add(store, "[测试] 阿禾二十号钢琴考级")
    piano_again = add(store, "[测试] 阿禾每天晚上练钢琴")
    sweet = add(store, "[测试] 楼下新开了一家烤红薯摊")
    store.add_link(piano, sweet, "same_topic")
    clock.advance(days=5)
    rows = store.search_memories("钢琴", include_important=False, associate=2)
    assert {row["id"] for row in rows} == {piano, piano_again, sweet}
    direct = dynamics.stability_of(store.get_memory(piano_again))
    associated = dynamics.stability_of(store.get_memory(sweet))
    assert associated < direct
    assert associated > dynamics.initial_stability(3, 0.0)


def test_replacing_keeps_a_version_chain(store):
    old = add(store, "[测试] 用户在一家书店上班", kind="inferred", confidence=0.5)
    new = store.add_memory(
        category="episodic", kind="user_stated", content="[测试] 用户换工作去了咖啡馆", source_event_id=source(store),
        origin="extraction", replaces=[old],
    ).memory_id
    assert store.get_memory(old)["status"] == "superseded"
    assert {"other": new, "relation": "later_known", "weight": 1.0, "direction": "out"} in store.links_of(old)


# ---- 事项的日子 ----


def test_tasks_with_a_date(store, clock):
    today = day_start(clock.now)
    soon = store.add_task("[测试] 陪阿禾拔智齿", source_event_id=source(store), origin="extraction", due_at=today + 2 * DAY).memory_id
    plain = store.add_task("[测试] 哪天问问用户的演出", source_event_id=source(store), origin="extraction").memory_id
    assert store.due_tasks() == []
    clock.advance(days=2)
    assert [task["id"] for task in store.due_tasks()] == [soon]
    store.mark_reminded([soon])
    assert store.due_tasks() == []
    # 用户改了日子：到了新的日子再叫一次
    store.edit_task(soon, "[测试] 陪阿禾拔智齿", due_at=today + 5 * DAY)
    assert store.get_task(soon)["reminded_at"] is None and store.due_tasks() == []
    clock.advance(days=4)
    assert [task["id"] for task in store.due_tasks()] == [soon]
    # 不传日子就不改；传 None 去掉日子
    store.edit_task(soon, "[测试] 陪阿禾拔智齿（改了说法）")
    assert store.get_task(soon)["due_at"] == today + 5 * DAY
    store.edit_task(soon, "[测试] 陪阿禾拔智齿", due_at=None)
    assert store.get_task(soon)["due_at"] is None
    # 重复提起，这次说了日子
    store.add_task("[测试] 哪天问问用户的演出", source_event_id=source(store), origin="extraction", due_at=today + 9 * DAY)
    assert store.get_task(plain)["due_at"] == today + 9 * DAY


def test_parse_due(clock):
    today = dt.date.fromtimestamp(clock.now)
    assert parse_due(None, clock.now) == (None, "")
    assert parse_due("null", clock.now) == (None, "")
    assert parse_due((today + dt.timedelta(days=3)).isoformat(), clock.now) == (date_start(today + dt.timedelta(days=3)), "")
    assert parse_due(today.isoformat(), clock.now)[0] == date_start(today)
    assert parse_due("下周三", clock.now)[0] is None and "看不懂" in parse_due("下周三", clock.now)[1]
    assert "已经过去" in parse_due((today - dt.timedelta(days=1)).isoformat(), clock.now)[1]
    assert "太远" in parse_due("2099-01-01", clock.now)[1]


def test_reminders_wake_her_once(store, clock, qapp):
    today = day_start(clock.now)
    store.add_task("[测试] 陪阿禾拔智齿", source_event_id=source(store), origin="extraction", due_at=today)
    missed = store.add_task("[测试] 交房租", source_event_id=source(store), origin="extraction", due_at=today - 2 * DAY).memory_id
    store.add_task("[测试] 下个月的事", source_event_id=source(store), origin="extraction", due_at=today + 30 * DAY)
    published: list[Event] = []
    reminders = TaskReminders(store, published.append, clock=clock)
    assert reminders.check() == 2
    assert [event.type for event in published] == [TASK_DUE]
    details = published[0].details
    assert any("今天" in line and "[测试] 陪阿禾拔智齿" in line for line in details)
    assert any(f"#{missed}" in line and "已经过去了" in line for line in details)
    assert reminders.check() == 0 and len(published) == 1  # 只叫一次
    # 长期记忆关掉时不叫
    clock.advance(days=30)
    reminders._enabled = lambda: False
    assert reminders.check() == 0
    reminders.close()


# ---- 给她看的样子 ----


def test_context_shows_dates_gists_and_diary(store, clock):
    service = MemoryService(store, clock=clock)
    store.add_task("[测试] 陪阿禾拔智齿", source_event_id=source(store), origin="extraction", due_at=day_start(clock.now))
    add(store, "[测试] 用户周二吃了一碗加辣的牛肉面", importance=1, gist="[测试] 吃过一次面")
    store.add_diary("day", "[测试] 今天和用户聊了牛肉面。", period_start=clock.now - 3600, period_end=clock.now)
    clock.advance(days=20)
    sections = dict(service.context_sections("牛肉面好吃吗", []))
    assert "[测试] 吃过一次面" in sections[MEMORIES_TITLE] and "加辣" not in sections[MEMORIES_TITLE]
    assert "（定在 " in sections[TASKS_TITLE] and "已经过了" in sections[TASKS_TITLE]
    assert "[测试] 今天和用户聊了牛肉面。" in sections[DIARY_TITLE]


def test_recent_diary_is_remembered_at_the_start(store, clock):
    service = MemoryService(store, clock=clock)
    store.add_diary("day", "[测试] 昨天写的日记。", period_start=clock.now - 3600, period_end=clock.now)
    clock.advance(days=1)
    assert "[测试] 昨天写的日记。" in dict(service.context_sections("完全无关的话题", []))[DIARY_TITLE]
    clock.advance(days=5)
    assert DIARY_TITLE not in dict(service.context_sections("完全无关的话题", []))


def test_recall_action_returns_blur_diary_and_due(store, clock):
    current = [Turn(1, "user_message", ("[测试] 记一下",))]
    service = MemoryService(store, current_turn=lambda: current[0], clock=clock)
    day = (dt.date.fromtimestamp(clock.now) + dt.timedelta(days=3)).isoformat()
    data = service.remember(RememberParams(content="[测试] 陪阿禾拔智齿", category="task", due=day))
    assert store.get_task(data.id)["due_at"] == date_start(dt.date.fromisoformat(day))
    with pytest.raises(MemoryRejected):
        service.remember(RememberParams(content="[测试] 过去的事", category="task", due="2020-01-01"))
    memory = service.remember(
        RememberParams(content="[测试] 阿禾怕拔智齿怕得睡不着", category="episodic", emotion="fear", emotion_intensity=0.7, gist="[测试] 阿禾怕拔牙")
    )
    assert store.get_memory(memory.id)["emotion"] == "fear"
    store.add_diary("week", "[测试] 这一周都在担心阿禾拔智齿。", period_start=clock.now, period_end=clock.now + 3600)
    clock.advance(days=60)
    recalled = service.recall("拔智齿", 5)
    assert recalled.memories[0].blurred and recalled.memories[0].content == "[测试] 阿禾怕拔牙"
    assert recalled.memories[0].emotion == "害怕"
    assert recalled.tasks[0].due and recalled.diary[0].level == "周记"


# ---- 整理时标情绪、大意、连线、日子 ----


def consolidator_for(store, clock, provider, **settings):
    section = MemorySection(extract_after_events=1, idle_delay_seconds=0, **settings)
    return MemoryConsolidator(
        store, section, provider_for=lambda kind: provider, prompt_for=lambda kind: f"[测试] {kind} 提示词", clock=clock
    )


def test_extraction_saves_emotion_gist_links_and_due(store, clock, qapp, wait_until):
    older = add(store, "[测试] 阿禾特别怕疼")
    event = turn(store, "[测试] 我妈下周三要去拔智齿", 2)
    wednesday = dt.date.fromtimestamp(clock.now) + dt.timedelta(days=2)
    output = {
        "memories": [
            {
                "category": "episodic", "kind": "user_stated", "content": "[测试] 用户的妈妈下周三要去拔智齿",
                "source_event_id": event, "emotion": "fear", "emotion_intensity": 0.6, "gist": "[测试] 阿禾拔过智齿",
                "links": [{"to": older, "relation": "same_person"}, {"to": 999, "relation": "same_topic"},
                          {"to": older, "relation": "later_known"}],
            }
        ],
        "tasks": [
            {"content": "[测试] 周三问问阿禾拔牙怎么样", "source_event_id": event, "due": wednesday.isoformat()},
            {"content": "[测试] 日子写错的事项", "source_event_id": event, "due": "下周三"},
        ],
        "finished_tasks": [],
    }
    provider = ScriptedProvider(json.dumps(output, ensure_ascii=False))
    consolidator = consolidator_for(store, clock, provider)
    done: list[str] = []
    consolidator.finished.connect(lambda kind, summary: done.append(summary))
    assert consolidator.check() and wait_until(lambda: bool(done))
    assert "新记下 1 条" in done[0] and "新连线 1 条" in done[0]
    new = [row for row in store.memories() if row["id"] != older][0]
    assert (new["emotion"], new["gist"]) == ("fear", "[测试] 阿禾拔过智齿")
    assert store.links_of(new["id"]) == [{"other": older, "relation": "same_person", "weight": 0.5, "direction": "in"}]
    tasks = {task["content"]: task for task in store.open_tasks()}
    assert tasks["[测试] 周三问问阿禾拔牙怎么样"]["due_at"] == date_start(wednesday)
    assert tasks["[测试] 日子写错的事项"]["due_at"] is None  # 日子看不懂：事项照记，只是不定日子
    # 模型知道今天是哪天，才能把「下周三」换成日期
    system = provider.requests[0].messages[0].content
    assert dt.date.fromtimestamp(clock.now).isoformat() in system and "emotion" in system and "due" in system
    consolidator.close()


# ---- 睡一觉 ----


def sleeper(store, clock, provider, **settings):
    section = MemorySection(extract_after_events=100, idle_delay_seconds=0, **settings)
    consolidator = MemoryConsolidator(
        store, section, provider_for=lambda kind: provider, prompt_for=lambda kind: "[测试] 提示词", clock=clock
    )
    sleep = MemorySleep(
        store, section, consolidator, provider_for=lambda: provider, prompt=lambda: "[测试] 写日记的提示词",
        identity=lambda: "[测试] 核心人格", clock=clock,
    )
    return consolidator, sleep


def run_sleep(sleep, wait_until) -> str:
    done: list[str] = []
    sleep.finished.connect(done.append)
    assert sleep.check()
    assert wait_until(lambda: bool(done), 8000)
    return done[0]


def test_sleep_day_starts_at_the_sleep_hour():
    assert sleep_day(dt.datetime(2027, 3, 2, 2, 0).timestamp(), 3) == "2027-03-01"
    assert sleep_day(dt.datetime(2027, 3, 2, 3, 30).timestamp(), 3) == "2027-03-02"


def test_sleep_writes_the_diary(store, clock, qapp, wait_until):
    fading = add(store, "[测试] 很久以前的一件小事", importance=1)
    clock.advance(days=3)
    event = turn(store, "[测试] 今天我做了一锅咖喱", 5)
    extraction = {
        "memories": [{"category": "episodic", "kind": "user_stated", "content": "[测试] 用户今天做了一锅咖喱", "source_event_id": event}],
        "tasks": [], "finished_tasks": [],
    }

    new_id = fading + 1  # 整理时新记下的那一条
    seen: list[str] = []

    def diary(request):
        # 在后台线程里调用：不能碰数据库
        seen.append(request.messages[1].content)
        return json.dumps({
            "diary": "[测试] 今天用户做了咖喱，我闻不到，但听着就很香。",
            "title": "[测试] 咖喱",
            "emotion": "warmth",
            "links": [{"a": fading, "b": new_id, "relation": "same_topic"}, {"a": new_id, "b": 999, "relation": "cause"}],
            "gists": [{"memory_id": fading, "gist": "[测试] 一件小事"}, {"memory_id": new_id, "gist": "[测试] 不该写这一条"}],
        }, ensure_ascii=False)

    provider = ScriptedProvider(json.dumps(extraction, ensure_ascii=False), diary)
    consolidator, sleep = sleeper(store, clock, provider)
    assert sleep.due() is not None
    summary = run_sleep(sleep, wait_until)
    assert "新记下 1 条" in summary and "写了日记" in summary and "新连线 1 条，补了大意 1 条" in summary
    assert "[测试] 今天我做了一锅咖喱" in seen[0] and f"#{fading}" in seen[0] and f"#{new_id}" in seen[0]
    entry = store.diary_entries("day")[0]
    assert entry["content"].startswith("[测试] 今天用户做了咖喱") and entry["emotion"] == "warmth"
    assert store.get_memory(fading)["gist"] == "[测试] 一件小事"
    assert store.get_memory(new_id)["gist"] == ""  # 不是快要记不清的那几条：不采用
    assert store.get_state(DIARY_CURSOR) == store.last_event_id()
    # 日记用她自己的口吻：系统提示词里先是核心人格
    assert provider.requests[1].messages[0].content.startswith("[测试] 核心人格\n\n[测试] 写日记的提示词")
    # 一天只睡一次
    assert sleep.due() is None and not sleep.check()
    clock.advance(days=1)
    assert sleep.due() is not None
    sleep.close()
    consolidator.close()


def test_nothing_happened_no_model_call(store, clock, qapp, wait_until):
    provider = ScriptedProvider()
    consolidator, sleep = sleeper(store, clock, provider)
    summary = run_sleep(sleep, wait_until)
    assert "没有什么可写的" in summary and provider.requests == []
    assert sleep.last()["day"] == sleep_day(clock.now, 3)
    sleep.close()
    consolidator.close()


def test_sleep_respects_the_daily_limit_and_test_backend(store, clock, qapp, wait_until):
    turn(store, "[测试] 说了一句话")
    provider = ScriptedProvider()
    consolidator, sleep = sleeper(store, clock, provider, max_calls_per_day=0)
    assert "调用次数已经用完" in run_sleep(sleep, wait_until) and provider.requests == []
    sleep.close()
    consolidator.close()
    consolidator, sleep = sleeper(store, clock, None)
    sleep._provider_for = lambda: None
    clock.advance(days=1)
    assert "测试后端" in run_sleep(sleep, wait_until)
    sleep.close()
    consolidator.close()


def test_sleep_early_when_the_user_is_away(store, clock, qapp):
    provider = ScriptedProvider()
    consolidator, sleep = sleeper(store, clock, provider, sleep_after_quiet_hours=4)
    store.set_state("sleep", {"day": sleep_day(clock.now, 3), "at": clock.now})
    spoke = [clock.now]
    sleep._last_user_message_at = lambda: spoke[0]
    turn(store, "[测试] 我出门了")
    clock.advance(hours=13)
    assert sleep.due() is not None and "没人说话" in sleep.due()
    spoke[0] = clock.now - 3600
    assert sleep.due() is None
    sleep.close()
    consolidator.close()


def test_week_and_chapter(store, clock, qapp, wait_until):
    start = clock.now
    for day in range(8):
        store.add_diary("day", f"[测试] 第 {day + 1} 天的日记", period_start=start + day * DAY, period_end=start + day * DAY + 3600)
    clock.advance(days=8)
    important = add(store, "[测试] 这周最要紧的事", importance=5)
    store.conn.execute("UPDATE memories SET created_at = ? WHERE id = ?", (start + DAY, important))
    store.set_state("extraction_cursor", store.last_event_id())  # 没有要整理的新经历，日记也写过了
    store.set_state(DIARY_CURSOR, store.last_event_id())
    week = json.dumps({"content": "[测试] 这一周过得很平静。", "title": "[测试] 平静的一周", "memory_ids": [important, 999]}, ensure_ascii=False)
    provider = ScriptedProvider(week)
    consolidator, sleep = sleeper(store, clock, provider)
    summary = run_sleep(sleep, wait_until)
    assert "写了周记" in summary
    entry = store.diary_entries("week")[0]
    assert entry["title"] == "[测试] 平静的一周" and json.loads(entry["memory_ids"]) == [important]
    assert "[测试] 第 1 天的日记" in provider.requests[0].messages[1].content
    assert "这一周的周记" in provider.requests[0].messages[0].content

    # 再攒三周：凑够四篇周记，写一章
    for week_number in range(1, 4):
        store.add_diary(
            "week", f"[测试] 第 {week_number + 1} 周", period_start=entry["period_end"] + week_number * 7 * DAY,
            period_end=entry["period_end"] + week_number * 7 * DAY + 3600,
        )
    clock.advance(days=25)
    provider.steps.append(json.dumps({"content": "[测试] 刚开始的那个月。", "title": "[测试] 第一章"}, ensure_ascii=False))
    summary = run_sleep(sleep, wait_until)
    assert "写了章节" in summary and store.diary_entries("chapter")[0]["title"] == "[测试] 第一章"
    sleep.close()
    consolidator.close()


def test_one_lonely_diary_waits_before_a_week(store, clock, qapp, wait_until):
    store.add_diary("day", "[测试] 这周唯一的一篇", period_start=clock.now, period_end=clock.now + 3600)
    clock.advance(days=8)
    provider = ScriptedProvider()
    consolidator, sleep = sleeper(store, clock, provider)
    assert "周记" not in run_sleep(sleep, wait_until) and provider.requests == []
    clock.advance(days=7)
    provider.steps.append(json.dumps({"content": "[测试] 这两周只有一件事。"}, ensure_ascii=False))
    assert "写了周记" in run_sleep(sleep, wait_until)
    sleep.close()
    consolidator.close()


def test_failed_diary_tries_again_tomorrow(store, clock, qapp, wait_until):
    from ati.llm.base import LLMProviderError

    turn(store, "[测试] 说了一句话")
    store.set_state("extraction_cursor", store.last_event_id())  # 只剩写日记
    provider = ScriptedProvider(LLMProviderError("[测试] 网断了"))
    consolidator, sleep = sleeper(store, clock, provider)
    assert "模型调用失败" in run_sleep(sleep, wait_until)
    assert store.diary_entries() == [] and store.get_state(DIARY_CURSOR) is None
    sleep.close()
    consolidator.close()


def _diary_reply(request) -> str:
    return json.dumps({"diary": "[测试] 这一天的日记", "title": "", "emotion": "", "links": [], "gists": []}, ensure_ascii=False)


def test_missed_days_are_written_one_diary_per_day(store, clock, qapp, wait_until):
    """1.19.3：漏了几天，按天补写，一次最多三篇，剩下的下一次接着补；凌晨补的时候不写今天的。"""
    start = clock.now  # 2027-03-01 10:00
    store.set_state("sleep", {"day": sleep_day(start, 3), "at": start})
    store.set_state(DIARY_CURSOR, store.last_event_id())
    for day in range(1, 6):  # 03-02 到 03-06，每天说一句
        clock.now = start + day * DAY
        turn(store, f"[测试] 第 {day} 天说的话")
    clock.now = dt.datetime(2027, 3, 7, 4, 0).timestamp()
    turn(store, "[测试] 今天凌晨说的话")
    store.set_state("extraction_cursor", store.last_event_id())  # 只剩写日记
    provider = ScriptedProvider(*[_diary_reply] * 6)
    consolidator, sleep = sleeper(store, clock, provider)

    summary = run_sleep(sleep, wait_until)
    assert summary.count("写了日记") == 3 and len(provider.requests) == 3
    for index, day in enumerate(("2027-03-02", "2027-03-03", "2027-03-04")):
        system, material = provider.requests[index].messages[0].content, provider.requests[index].messages[1].content
        assert f"今天的日记（{day}" in system  # 补写的那一篇写的是那一天
        assert f"第 {index + 1} 天说的话" in material and f"第 {index + 2} 天说的话" not in material
    assert len(store.diary_entries("day")) == 3

    # 第二天夜里：接着补 03-05、03-06，还有 03-07（那时它已经是前一天了）
    clock.advance(days=1)
    summary = run_sleep(sleep, wait_until)
    assert summary.count("写了日记") == 3 and len(store.diary_entries("day")) == 6
    assert "今天凌晨说的话" in provider.requests[-1].messages[1].content
    assert store.get_state(DIARY_CURSOR) == store.last_event_id()
    sleep.close()
    consolidator.close()


def test_ordinary_night_writes_yesterday_and_leaves_today(store, clock, qapp, wait_until):
    """凌晨 3 点以后睡：写的是前一天的日记，3 点以后才发生的事留到下一篇。"""
    store.set_state(DIARY_CURSOR, store.last_event_id())
    turn(store, "[测试] 白天说的话")  # 03-01 10:00
    clock.now = dt.datetime(2027, 3, 2, 3, 30).timestamp()
    turn(store, "[测试] 三点以后说的话")
    store.set_state("extraction_cursor", store.last_event_id())
    provider = ScriptedProvider(_diary_reply, _diary_reply)
    consolidator, sleep = sleeper(store, clock, provider)
    summary = run_sleep(sleep, wait_until)
    assert summary.count("写了日记") == 1
    assert "今天的日记（2027-03-01" in provider.requests[0].messages[0].content
    assert "三点以后说的话" not in provider.requests[0].messages[1].content
    assert store.get_state(DIARY_CURSOR) < store.last_event_id()
    sleep.close()
    consolidator.close()


def test_daytime_consolidation_leaves_calls_for_the_diary(store, clock, qapp, wait_until):
    """1.19.3：平时的自动整理把次数用到只剩留给睡觉的那几次就停；睡完了，今天剩下的又能用。"""
    section = MemorySection(extract_after_events=2, idle_delay_seconds=0, max_calls_per_day=24)
    nothing = json.dumps({"memories": [], "tasks": [], "finished_tasks": []})
    provider = ScriptedProvider(nothing, _diary_reply)
    consolidator = MemoryConsolidator(
        store, section, provider_for=lambda kind: provider, prompt_for=lambda kind: "[测试] 提示词", clock=clock
    )
    sleep = MemorySleep(store, section, consolidator, provider_for=lambda: provider, prompt=lambda: "[测试]", clock=clock)
    assert consolidator.daytime_limit() == 24 - 5  # 今天凌晨那一次还没睡
    for _ in range(19):
        consolidator.count_call()
    for number in range(3):
        turn(store, f"[测试] 第 {number} 句", number + 1)
    assert consolidator._due() is not None and not consolidator.check()  # 平时的停下了
    summary = run_sleep(sleep, wait_until)
    assert "写了日记" in summary and consolidator.calls_today() == 21  # 睡觉照样能用留着的
    assert consolidator.daytime_limit() == 24  # 睡完了：今天不用再留
    sleep.close()
    consolidator.close()


def test_diary_that_failed_is_tried_again_later(store, clock, qapp, wait_until):
    """1.19.3：日记没写成，过一个小时再试；一天最多试三次。"""
    from ati.llm.base import LLMProviderError

    turn(store, "[测试] 说了一句话")
    store.set_state("extraction_cursor", store.last_event_id())
    provider = ScriptedProvider(LLMProviderError("[测试] 网断了"), LLMProviderError("[测试] 网断了"), _diary_reply)
    consolidator, sleep = sleeper(store, clock, provider)
    summary = run_sleep(sleep, wait_until)
    assert "模型调用失败" in summary and "分钟后再试" in summary
    assert sleep.due() is None  # 不马上再试
    assert consolidator.daytime_limit() == 24 - 5  # 还没写成：照样给它留着
    clock.advance(hours=1)
    assert "再试" in (sleep.due() or "")
    run_sleep(sleep, wait_until)
    assert sleep.last()["attempts"] == 2
    clock.advance(hours=1)
    assert "写了日记" in run_sleep(sleep, wait_until)
    assert not sleep.last().get("diary_pending") and sleep.due() is None
    assert consolidator.daytime_limit() == 24

    # 一天里三次都没写成：今天不再试，明天照常
    store.set_state("sleep", {"day": sleep_day(clock.now, 3), "at": clock.now - 7200, "diary_pending": True, "attempts": 3})
    assert sleep.due() is None
    clock.advance(days=1)
    assert sleep.due() is not None
    sleep.close()
    consolidator.close()


# ---- 验收：模拟的一个月 ----


def test_a_simulated_month(store, clock, qapp):
    """常提的事记得牢，一次性的小事变模糊但能查到；到日子她知道那天有事。"""
    service = MemoryService(store, clock=clock)
    often = add(store, "[测试] 用户在准备钢琴考级", importance=3, gist="[测试] 用户在学钢琴")
    once = add(store, "[测试] 用户说楼下新开了一家卖烤红薯的小摊", importance=2, gist="[测试] 楼下有个卖吃的小摊")
    turn(store, "[测试] 楼下新开了一家卖烤红薯的小摊", 9)
    exam = date_start(dt.date.fromtimestamp(clock.now) + dt.timedelta(days=20))
    store.add_task("[测试] 用户钢琴考级那天问问考得怎么样", source_event_id=source(store), origin="extraction", due_at=exam)
    published: list[Event] = []
    reminders = TaskReminders(store, published.append, clock=clock)

    reminded_on = None
    for day in range(1, 31):
        clock.advance(days=1)
        if day % 3 == 0:
            # 每隔几天用户又提起考级（整理时又出现一次）
            add(store, "[测试] 用户在准备钢琴考级")
        if day % 2 == 0:
            # 聊到弹琴的时候想起来
            service.context_sections("今天练琴了吗", [])
        if reminders.check() and reminded_on is None:
            reminded_on = day
        store.update_strengths()  # 每天睡一觉

    strong, faded = store.get_memory(often), store.get_memory(once)
    assert dynamics.retention(strong, clock.now) > 0.8 and not strong["blurred_at"]
    assert faded["blurred_at"] and dynamics.retention(faded, clock.now) < 0.01
    # 模糊了也能查到：记忆里只剩大意，原话在交流记录里
    data = service.recall("烤红薯", 5)
    assert data.memories[0].blurred and data.memories[0].content == "[测试] 楼下有个卖吃的小摊"
    assert any("烤红薯" in message.text for message in data.messages)
    # 到了日子叫醒她一次
    assert reminded_on == 20 and len(published) == 1 and "今天" in published[0].details[0]
    reminders.close()


# ---- 程序里 ----


from test_app_smoke import make_settings  # noqa: E402
from test_memory_app import WITH_MEMORY, make_app  # noqa: E402,F401
from ati.settings import AutonomySection  # noqa: E402


def test_a_due_task_wakes_her_after_start(make_app, tmp_path, wait_until):
    first = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = first.memory_store
    event = store.record_event("user_message")
    store.add_task("[测试] 陪阿禾拔智齿", source_event_id=event, origin="remember", due_at=day_start(store._clock()))
    first.shutdown()

    autonomy = AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, window_event_delay_seconds=0.0)
    second = make_app(make_settings(tmp_path, permissions=WITH_MEMORY, autonomy=autonomy))
    assert wait_until(lambda: len(second.conversation.finished_turns()) >= 1)
    turn = second.conversation.finished_turns()[0]
    assert turn.event == TASK_DUE and any("[测试] 陪阿禾拔智齿" in detail for detail in turn.details)
    assert second.memory_store.open_tasks()[0]["reminded_at"] is not None


def test_memory_page_shows_strength_diary_and_dates(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    event = store.record_event("user_message")
    memory = store.add_memory(
        category="episodic", kind="observed", content="[测试] 一件难过的事", source_event_id=event, origin="user",
        emotion="sadness", emotion_intensity=0.8, gist="[测试] 难过过",
    ).memory_id
    task = store.add_task("[测试] 一件事", source_event_id=event, origin="remember").memory_id
    store.add_diary("day", "[测试] 今天的日记正文", period_start=store._clock() - 60, period_end=store._clock(), title="[测试] 题目")
    app.open_settings()
    page = app.memory_page
    page.refresh()
    assert page.memory_table.item(0, 8).text() == "1.00" and page.memory_table.item(0, 9).text() == "难过 0.8"
    assert "大意：[测试] 难过过" in page.memory_table.item(0, 1).toolTip()
    assert "日记 1 篇" in page.summary.text()
    assert page.diary_list.count() == 1 and "[测试] 题目" in page.diary_list.item(0).text()
    page.diary_list.setCurrentRow(0)
    assert "[测试] 今天的日记正文" in page.diary_text.toPlainText()
    assert "每天睡一觉：开" in page.sleep_status.text()

    # 给事项定日子
    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    page._edit = lambda parent, values, is_task: {"content": values["content"], "due": day} if is_task else None
    page.task_table.selectRow(0)
    page.task_edit_button.click()
    assert store.get_task(task)["due_at"] == date_start(dt.date.fromisoformat(day))
    assert page.task_table.item(0, 3).text() == day

    # 现在睡一觉：测试后端写不了日记，说明原因
    store.record_turn(Turn(1, "user_message", ("[测试] 你好",)))
    page.sleep_button.click()
    assert wait_until(lambda: "睡了一觉" in page.message.text())
    assert "测试后端" in page.message.text() and "记忆强度" in page.message.text()

    # 删除一篇日记（先问，删之前备份）
    page.diary_list.setCurrentRow(0)
    page._confirm = lambda parent, title, text: True
    page.diary_delete_button.click()
    assert store.diary_entries() == [] and "before-delete" in page.message.text()
    assert store.get_memory(memory)["emotion"] == "sadness"


def test_diary_prompt_is_listed_and_can_be_overridden(make_app, tmp_path):
    from test_app_smoke import REAL_PATHS
    from ati.settings.manager import PathsSection

    # 提示词放在临时文件夹里，不碰项目的 prompts/
    paths = PathsSection(characters_dir=REAL_PATHS.characters_dir, prompts_dir=str(tmp_path / "prompts"))
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY, paths=paths))
    titles = [part.title for part in app.prompt_parts()]
    assert "写日记" in titles
    assert app.sleep is not None and "睡觉之前" in app.sleep._prompt()
    (app.settings.prompts_dir).mkdir(parents=True, exist_ok=True)
    (app.settings.prompts_dir / "diary.md").write_text("[测试] 我自己的写日记提示词", encoding="utf-8")
    assert app.sleep._prompt() == "[测试] 我自己的写日记提示词"
