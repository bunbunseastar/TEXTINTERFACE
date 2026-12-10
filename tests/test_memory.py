"""记忆数据库与记忆库：持久化、迁移、损坏恢复、备份、去重、矛盾、检索。"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

import pytest

from ati.actions import ActionResult
from ati.core.protocol import parse_model_output
from ati.memory.database import KEEP_AUTO_BACKUPS, MIGRATIONS, DatabaseError, MemoryDatabase, Migration, latest_version
from ati.memory.store import MemoryRejected, MemoryStore
from ati.memory.text import similarity


class Clock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    db = MemoryDatabase(tmp_path / "data")
    db.open()
    instance = MemoryStore(db, clock=clock)
    instance.start_session("test")
    yield instance
    db.close()


def event(store: MemoryStore) -> int:
    return store.record_event("user_message", ["[测试] 说明"])


# ---- 数据库：打开、迁移 ----


def test_new_database_has_latest_schema(tmp_path):
    db = MemoryDatabase(tmp_path)
    db.open()
    assert db.version() == latest_version()
    tables = {row[0] for row in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"events", "messages", "action_history", "memories", "pending_tasks", "agent_state", "sessions"} <= tables
    assert db.problem == "" and db.list_backups() == []  # 新建时没有东西要备份
    db.close()


def test_data_survives_reopening(tmp_path, clock):
    db = MemoryDatabase(tmp_path)
    db.open()
    store = MemoryStore(db, clock=clock)
    store.start_session("test")
    source = event(store)
    store.add_memory(category="semantic", kind="user_stated", content="[测试] 阿禾喜欢喝咖啡", source_event_id=source, origin="extraction")
    store.set_state("k", {"a": 1})
    store.end_session()
    db.close()

    again = MemoryDatabase(tmp_path)
    again.open()
    reopened = MemoryStore(again, clock=clock)
    reopened.start_session("other-model")
    assert [m["content"] for m in reopened.memories()] == ["[测试] 阿禾喜欢喝咖啡"]
    assert reopened.get_state("k") == {"a": 1}
    previous = reopened.previous_session()
    assert previous["provider"] == "test" and previous["ended_at"] == clock.now
    again.close()


def test_migration_to_a_new_version_backs_up_first_and_keeps_data(tmp_path, clock):
    db = MemoryDatabase(tmp_path)
    db.open()
    store = MemoryStore(db, clock=clock)
    store.start_session("test")
    store.add_memory(category="semantic", kind="observed", content="[测试] 迁移前的记忆", source_event_id=event(store), origin="extraction")
    db.close()

    def v2(conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE memories ADD COLUMN [测试新列] TEXT NOT NULL DEFAULT 'x'")

    upgraded = MemoryDatabase(tmp_path, migrations=(*MIGRATIONS, Migration(latest_version() + 1, "[测试] v2", v2)))
    upgraded.open()
    assert upgraded.version() == latest_version() + 1
    assert [b.name for b in upgraded.list_backups() if f"before-v{latest_version() + 1}" in b.name]
    row = upgraded.conn.execute("SELECT content, [测试新列] FROM memories").fetchone()
    assert tuple(row) == ("[测试] 迁移前的记忆", "x")
    upgraded.close()

    # 用旧程序打开新版本的数据库：拒绝，不做任何修改
    before = (tmp_path / "memory.sqlite3").read_bytes()
    with pytest.raises(DatabaseError):
        MemoryDatabase(tmp_path).open()
    assert (tmp_path / "memory.sqlite3").read_bytes() == before


def test_messages_and_actions_are_found_by_event_through_an_index(tmp_path, clock):
    """1.19.3：按事件取消息和动作要走索引。没有它，记录一多，整理记忆和打开「设置」都要翻整张表。"""
    old = MemoryDatabase(tmp_path, migrations=MIGRATIONS[:10])  # 1.19.2 的库
    old.open()
    store = MemoryStore(old, clock=clock)
    store.start_session("test")
    first = event(store)
    store.conn.execute("INSERT INTO messages (at, role, text, event_id) VALUES (?, 'user', ?, ?)", (clock(), "[测试] 一句话", first))
    old.close()

    db = MemoryDatabase(tmp_path)
    conn = db.open()
    assert db.version() == latest_version() >= 11
    assert [b.name for b in db.list_backups() if f"before-v{latest_version()}" in b.name]
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"messages_event", "action_history_event"} <= names
    for table, index in (("messages", "messages_event"), ("action_history", "action_history_event")):
        plan = " ".join(str(tuple(row)) for row in conn.execute(
            f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE event_id = ? ORDER BY id", (first,)
        ))
        assert index in plan
    assert MemoryStore(db, clock=clock).events_after(0)[0]["messages"][0]["text"] == "[测试] 一句话"
    db.close()


def test_failed_migration_leaves_database_unchanged(tmp_path):
    db = MemoryDatabase(tmp_path)
    db.open()
    db.close()

    def broken(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE [测试半成品] (x)")
        raise RuntimeError("[测试] 迁移出错")

    bad = MemoryDatabase(tmp_path, migrations=(*MIGRATIONS, Migration(latest_version() + 1, "坏的", broken)))
    with pytest.raises(RuntimeError):
        bad.open()
    bad.close()
    check = MemoryDatabase(tmp_path)
    check.open()
    assert check.version() == latest_version()
    names = {row[0] for row in check.conn.execute("SELECT name FROM sqlite_master")}
    assert "测试半成品" not in names
    check.close()


# ---- 损坏、备份、恢复 ----


def test_corrupt_database_is_kept_and_restored_from_backup(tmp_path, clock):
    db = MemoryDatabase(tmp_path)
    db.open()
    store = MemoryStore(db, clock=clock)
    store.start_session("test")
    store.add_memory(category="semantic", kind="observed", content="[测试] 备份里的记忆", source_event_id=event(store), origin="extraction")
    db.backup()
    db.close()
    (tmp_path / "memory.sqlite3").write_bytes(b"[test] this is not a database" * 100)

    recovered = MemoryDatabase(tmp_path)
    recovered.open()
    assert "已经从备份" in recovered.problem
    assert [row["content"] for row in recovered.conn.execute("SELECT content FROM memories")] == ["[测试] 备份里的记忆"]
    corrupt = list(tmp_path.glob("memory.corrupt-*.sqlite3"))
    assert len(corrupt) == 1 and corrupt[0].read_bytes().startswith(b"[test] this is not")
    recovered.close()


def test_corrupt_database_without_backup_starts_empty_but_keeps_the_file(tmp_path):
    tmp_path.joinpath("memory.sqlite3").write_bytes(b"garbage" * 200)
    db = MemoryDatabase(tmp_path)
    db.open()
    assert "没有可用的备份" in db.problem
    assert db.version() == latest_version()
    assert len(list(tmp_path.glob("memory.corrupt-*.sqlite3"))) == 1
    db.close()


def test_backup_and_restore(tmp_path, clock):
    db = MemoryDatabase(tmp_path)
    db.open()
    store = MemoryStore(db, clock=clock)
    store.start_session("test")
    source = event(store)
    store.add_memory(category="semantic", kind="observed", content="[测试] 第一条", source_event_id=source, origin="extraction")
    snapshot = db.backup(reason="manual")
    store.add_memory(category="semantic", kind="observed", content="[测试] 备份之后才有的另一件事", source_event_id=source, origin="extraction")

    safety = db.restore(snapshot)
    assert [m["content"] for m in store.memories()] == ["[测试] 第一条"]
    # 恢复之前的数据也备份了一份，可以再恢复回去
    db.restore(safety)
    assert len(store.memories()) == 2
    db.close()


def test_restore_refuses_broken_or_newer_backups(tmp_path):
    db = MemoryDatabase(tmp_path)
    db.open()
    broken = tmp_path / "broken.sqlite3"
    broken.write_bytes(b"x" * 500)
    with pytest.raises(DatabaseError):
        db.restore(broken)

    newer = tmp_path / "newer.sqlite3"
    conn = sqlite3.connect(str(newer))
    conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at REAL, description TEXT)")
    conn.execute("INSERT INTO schema_version VALUES (99, 0, 'future')")
    conn.commit()
    conn.close()
    with pytest.raises(DatabaseError):
        db.restore(newer)
    assert db.version() == latest_version()
    db.close()


def test_only_recent_auto_backups_are_kept(tmp_path):
    db = MemoryDatabase(tmp_path)
    db.open()
    manual = db.backup(reason="manual")
    for _ in range(KEEP_AUTO_BACKUPS + 3):
        db.backup()
    backups = db.list_backups()
    assert len([b for b in backups if b.stem.endswith("-auto")]) == KEEP_AUTO_BACKUPS
    assert manual in backups
    db.close()


# ---- 原始记录 ----


@dataclass
class FakeTurn:
    number: int
    event: str
    texts: tuple[str, ...]
    details: tuple[str, ...] = ()
    at: float = 1_800_000_000.0
    decision: Any = None
    results: list = field(default_factory=list)


def _result(action: str, status: str = "ok", code: str = "ok") -> ActionResult:
    return ActionResult(batch_id=1, index=0, action=action, status=status, code=code)


def test_record_turn_keeps_what_really_appeared(store):
    turn = FakeTurn(
        1,
        "user_message",
        ("[测试] 你好",),
        decision=parse_model_output(
            '{"actions": [{"action": "type_text", "params": {"text": "[测试] 嗯"}},'
            ' {"action": "type_text", "params": {"text": "[测试] 没权限"}},'
            ' {"action": "type_text", "params": {"text": "[测试] 打了一半"}},'
            ' {"action": "move_window", "params": {"x": 1, "y": 2}}]}'
        ),
        results=[
            _result("type_text"),
            _result("type_text", "denied", "denied"),
            _result("type_text", "cancelled", "cancelled_by_user"),
            _result("move_window"),
        ],
    )
    event_id = store.record_turn(turn)
    messages = [(m["role"], m["text"], m["complete"]) for m in store.recent_messages()]
    assert messages == [("user", "[测试] 你好", 1), ("character", "[测试] 嗯", 1), ("character", "[测试] 打了一半", 0)]
    history = store.events_after(0)
    assert history[0]["id"] == event_id and history[0]["type"] == "user_message"
    actions = history[0]["actions"]
    assert [a["action"] for a in actions] == ["type_text", "type_text", "type_text", "move_window"]
    assert '"characters": 6' in actions[0]["params"] and "[测试] 嗯" not in actions[0]["params"]  # 文字只存一份
    assert actions[1]["status"] == "denied"


def test_search_messages_finds_long_and_short_queries(store):
    for text in ("[测试] 明天要去买蘑菇和豆腐", "[测试] 今天下雨", "[测试] 猫"):
        store.record_turn(FakeTurn(1, "user_message", (text,)))
    assert [m["text"] for m in store.search_messages("蘑菇和豆腐")] == ["[测试] 明天要去买蘑菇和豆腐"]
    assert [m["text"] for m in store.search_messages("猫")] == ["[测试] 猫"]  # 一个字也能找
    assert store.search_messages("%") == [] and store.search_messages("  ") == []


def test_recent_messages_before_a_session(store, clock):
    store.record_turn(FakeTurn(1, "user_message", ("[测试] 上次说的",)))
    store.end_session()
    store.start_session("test")
    store.record_turn(FakeTurn(1, "user_message", ("[测试] 这次说的",)))
    assert [m["text"] for m in store.recent_messages(before_session=store.session_id)] == ["[测试] 上次说的"]


# ---- 长期记忆 ----


def test_memory_must_come_from_a_real_event(store):
    with pytest.raises(MemoryRejected):
        store.add_memory(category="semantic", kind="observed", content="[测试] 凭空的经历", source_event_id=999, origin="extraction")
    source = event(store)
    for bad in (
        dict(category="core", kind="observed"),
        dict(category="semantic", kind="dream"),
        dict(category="semantic", kind="observed", importance=9),
        dict(category="semantic", kind="observed", confidence=1.5),
        dict(category="semantic", kind="observed", content="x"),
        dict(category="semantic", kind="observed", origin="model"),
    ):
        params = dict(content="[测试] 内容", source_event_id=source, origin="extraction") | bad
        with pytest.raises(MemoryRejected):
            store.add_memory(**params)
    assert store.memories() == []


def test_duplicates_are_merged_not_added(store):
    source = event(store)
    first = store.add_memory(category="semantic", kind="user_stated", content="[测试] 阿禾不吃香菜", source_event_id=source, origin="extraction", importance=2, confidence=0.6)
    again = store.add_memory(category="semantic", kind="user_stated", content="[测试] 阿禾不吃香菜。", source_event_id=source, origin="extraction", importance=4, confidence=0.9)
    assert again.outcome == "duplicate" and again.memory_id == first.memory_id
    memory = store.get_memory(first.memory_id)
    assert (memory["seen_count"], memory["importance"], memory["confidence"]) == (2, 4, 0.9)
    # 不同类别的同样内容不算重复
    other = store.add_memory(category="relational", kind="user_stated", content="[测试] 阿禾不吃香菜", source_event_id=source, origin="extraction")
    assert other.outcome == "added"


def test_conflicts_keep_both_and_resolve_when_one_is_invalidated(store):
    source = event(store)
    old = store.add_memory(category="semantic", kind="user_stated", content="[测试] 阿禾周三休息", source_event_id=source, origin="extraction")
    new = store.add_memory(category="semantic", kind="inferred", content="[测试] 阿禾好像周四才休息", source_event_id=source, origin="extraction", conflicts_with=[old.memory_id])
    assert {store.get_memory(i)["status"] for i in (old.memory_id, new.memory_id)} == {"disputed"}
    assert store.conflicts_of(old.memory_id) == [new.memory_id]
    store.set_status(new.memory_id, "invalid", "[测试] 用户说不对")
    assert store.get_memory(old.memory_id)["status"] == "active"
    assert store.get_memory(new.memory_id)["note"] == "[测试] 用户说不对"
    assert [m["id"] for m in store.memories()] == [old.memory_id]


def test_replacing_follows_the_rules(store):
    source = event(store)
    guess = store.add_memory(category="semantic", kind="inferred", content="[测试] 阿禾应该喜欢猫", source_event_id=source, origin="extraction", confidence=0.4)
    fact = store.add_memory(category="semantic", kind="user_stated", content="[测试] 阿禾说她喜欢狗", source_event_id=source, origin="extraction", replaces=[guess.memory_id])
    assert store.get_memory(guess.memory_id)["status"] == "superseded"
    assert store.get_memory(guess.memory_id)["replaced_by"] == fact.memory_id
    # 推测不能取代用户明确说的事：改为标记矛盾
    doubt = store.add_memory(category="semantic", kind="inferred", content="[测试] 也许她其实更喜欢鸟", source_event_id=source, origin="extraction", replaces=[fact.memory_id])
    assert store.get_memory(fact.memory_id)["status"] == "disputed"
    assert "改为标记矛盾" in store.get_memory(doubt.memory_id)["note"]


def test_search_prefers_relevant_important_memories_within_budget(store, clock):
    source = event(store)
    store.add_memory(category="semantic", kind="user_stated", content="[测试] 阿禾喜欢吃火锅，尤其是蘑菇", source_event_id=source, origin="extraction", importance=3)
    store.add_memory(category="episodic", kind="observed", content="[测试] 有一天下了很大的雨", source_event_id=source, origin="extraction", importance=2)
    store.add_memory(category="relational", kind="user_stated", content="[测试] 阿禾说过她永远不会离开", source_event_id=source, origin="extraction", importance=5)
    found = [m["content"] for m in store.search_memories("晚上吃火锅吗")]
    assert found[0] == "[测试] 阿禾喜欢吃火锅，尤其是蘑菇"
    assert "[测试] 阿禾说过她永远不会离开" in found  # 最重要的记忆总会带上
    assert "[测试] 有一天下了很大的雨" not in found
    assert store.get_memory(1)["access_count"] == 1
    small = store.search_memories("火锅 雨", max_chars=20)
    assert sum(len(m["content"]) for m in small) <= 20 or len(small) == 1


def test_tasks(store):
    source = event(store)
    task = store.add_task("[测试] 明天提醒阿禾吃药", source_event_id=source, origin="remember")
    assert store.add_task("[测试] 明天提醒阿禾吃药。", source_event_id=source, origin="remember").outcome == "duplicate"
    assert [t["content"] for t in store.open_tasks()] == ["[测试] 明天提醒阿禾吃药"]
    assert store.finish_task(task.memory_id, "done", "[测试] 提醒过了")
    assert store.open_tasks() == [] and store.get_task(task.memory_id)["status"] == "done"
    assert not store.finish_task(999)
    with pytest.raises(MemoryRejected):
        store.add_task("[测试] 没有来源", source_event_id=999, origin="remember")


def test_similarity_is_symmetric_and_bounded():
    assert similarity("[测试] 阿禾不吃香菜", "[测试] 阿禾不吃香菜！") == 1.0
    assert similarity("火锅", "下雨") == 0.0
    a, b = "我喜欢在冬天吃火锅", "冬天我最喜欢吃火锅"
    assert similarity(a, b) == similarity(b, a) and 0 < similarity(a, b) < 1


def test_transaction_rolls_back_a_half_recorded_turn(store):
    class Broken(FakeTurn):
        @property
        def results(self):  # type: ignore[override]
            raise RuntimeError("[测试] 中途出错")

        @results.setter
        def results(self, value):
            pass

    with pytest.raises(RuntimeError):
        store.record_turn(Broken(1, "user_message", ("[测试] 不应该留下",)))
    assert store.recent_messages() == [] and store.last_event_id() == 0


# ---- 用户在工作台里修改、删除 ----


def test_user_can_edit_a_memory(store):
    source = event(store)
    memory_id = store.add_memory(category="semantic", kind="inferred", content="[测试] 原来的", source_event_id=source, origin="extraction").memory_id
    assert store.edit_memory(memory_id, content="  [测试]  改过的 ", category="relational", kind="user_stated", importance=5, confidence=1.0)
    row = store.get_memory(memory_id)
    assert (row["content"], row["category"], row["kind"], row["importance"], row["confidence"]) == (
        "[测试] 改过的", "relational", "user_stated", 5, 1.0,
    )
    assert row["note"] == "用户在「设置」窗口里修改过" and row["origin"] == "extraction"
    with pytest.raises(MemoryRejected):
        store.edit_memory(memory_id, content="x", category="semantic", kind="observed", importance=3, confidence=0.5)
    with pytest.raises(MemoryRejected):
        store.edit_memory(memory_id, content="[测试] 好的", category="nope", kind="observed", importance=3, confidence=0.5)
    assert store.get_memory(memory_id)["content"] == "[测试] 改过的"
    assert store.edit_memory(9999, content="[测试] 没有这条", category="semantic", kind="observed", importance=3, confidence=0.5) is False


def test_user_can_delete_a_memory_and_its_conflicts_are_resolved(store):
    source = event(store)
    old = store.add_memory(category="semantic", kind="observed", content="[测试] 她喜欢绿色", source_event_id=source, origin="extraction").memory_id
    new = store.add_memory(
        category="semantic", kind="observed", content="[测试] 完全不同的另一种说法", source_event_id=source,
        origin="extraction", conflicts_with=[old],
    ).memory_id
    assert store.get_memory(old)["status"] == "disputed"
    replaced = store.add_memory(category="episodic", kind="inferred", content="[测试] 推测一件事", source_event_id=source, origin="extraction").memory_id
    replacer = store.add_memory(
        category="episodic", kind="observed", content="[测试] 实际是另一回事", source_event_id=source,
        origin="extraction", confidence=0.9, replaces=[replaced],
    ).memory_id
    assert store.get_memory(replaced)["status"] == "superseded"

    assert store.delete_memory(new) is True
    assert store.get_memory(new) is None
    assert store.get_memory(old)["status"] == "active" and store.conflicts_of(old) == []
    assert store.delete_memory(replacer) is True
    row = store.get_memory(replaced)
    assert row["status"] == "superseded" and row["replaced_by"] is None and f"#{replacer}" in row["note"]
    assert store.delete_memory(new) is False


def test_user_can_edit_and_delete_tasks(store):
    source = event(store)
    task_id = store.add_task("[测试] 原来的事", source_event_id=source, origin="remember").memory_id
    assert store.edit_task(task_id, "[测试] 改过的事")
    assert store.get_task(task_id)["content"] == "[测试] 改过的事"
    with pytest.raises(MemoryRejected):
        store.edit_task(task_id, "x")
    assert store.delete_task(task_id) and store.get_task(task_id) is None
    assert store.delete_task(task_id) is False
