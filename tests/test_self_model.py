"""P11：独立的人设外层、实际经历的日期、两道审批门以及可逆历史。"""
import datetime as dt
import json

import pytest
from pydantic import ValidationError

from ati.memory.database import MIGRATIONS, MemoryDatabase, latest_version
from ati.memory.export import export_memories
from ati.memory.store import MemoryRejected, MemoryStore
from ati.self_model.schema import KINDS, GrowthSection, Proposal, Review
from ati.self_model.store import DAY, SUMMARY_CHARS, SelfModel

START = dt.datetime(2026, 11, 10, 12).timestamp()
IDEA = "[测试] 我习惯在借出的书里夹上纸签。"
CORE = "[测试] 角色是档案馆的守夜人，从未出海。"
YES = Review(verdict="compatible", touches_core=False, reason="[测试] 这只是整理书籍的习惯")
MAYBE = Review(verdict="uncertain", touches_core=False, reason="[测试] 不确定习惯是否稳定")


@pytest.fixture
def book(tmp_path):
    now = [START]
    db = MemoryDatabase(tmp_path)
    memory = MemoryStore(db, clock=lambda: now[0])
    b = SelfModel(memory, GrowthSection(), clock=lambda: now[0])
    b.configure(CORE, tuple(KINDS))
    yield b, now
    db.close()


def evidence(memory, dates=(START - DAY, START - DAY, START)):
    texts = ("[测试] 还画册时从内页取出了黄纸签。", "[测试] 在乐谱上夹一张归还日期卡。", "[测试] 帮忙收回那本诗集里的借条。")
    ids = []
    for when, text in zip(dates, texts, strict=True):
        source = memory.record_event("user_message", at=when)
        ids.append(memory.add_memory(category="episodic", kind="observed", content=text,
                                     source_event_id=source, origin="extraction").memory_id)
    assert len(set(ids)) == 3
    return ids


def propose(b, ids, text=IDEA):
    return b.from_sleep(Proposal(kind="habit", content=text, evidence=ids, reason="[测试] 借还时反复做过"),
                        {r["id"]: r for r in b.material()})


def explicit(b, content=IDEA, verdict=YES):
    item = b.from_user("habit", content, "测试者")
    b.reviewed(item, verdict, b.core_version)
    return item


def test_review_approval_evidence_and_next_context(book):
    b, now = book
    ids = evidence(b.memory)
    item = propose(b, ids)
    assert not b.automatic and b.get(item)["status"] == "review" and not b.summary()
    with pytest.raises(MemoryRejected):
        b.approve(item)
    b.reviewed(item, YES, b.core_version)
    assert b.get(item)["status"] == "pending" and not b.summary()
    b.approve(item)
    assert IDEA in b.summary() and {r["id"] for r in b.evidence(item)} == set(ids)
    strength = b.effective()[0]["strength"]
    now[0] += 10 * DAY
    assert b.effective()[0]["strength"] > strength
    b.withdraw(item)
    assert not b.summary()
    assert propose(b, ids) == item and b.get(item)["status"] == "retired"
    assert [r["event"] for r in reversed(b.history(item))] == ["submit", "review", "activate", "withdraw"]


@pytest.mark.parametrize("bad_ids", [[1, 1, 1], [1, 2], [1, 2, 999]])
def test_proposal_must_cite_distinct_shown_evidence(book, bad_ids):
    b, _ = book
    evidence(b.memory)
    with pytest.raises(MemoryRejected):
        propose(b, bad_ids)
    assert b.items() == []


def test_dates_are_experiences_not_time_of_extraction(book):
    b, now = book
    ids = evidence(b.memory, (START, START, START))
    now[0] += DAY * 3
    with pytest.raises(MemoryRejected, match="不同的日子"):
        propose(b, ids)


def test_changed_or_deleted_evidence_cannot_be_approved_or_leak(book):
    b, _ = book
    ids = evidence(b.memory)
    item = propose(b, ids)
    b.reviewed(item, YES, b.core_version)
    b.memory.set_status(ids[0], "disputed")
    with pytest.raises(MemoryRejected, match="证据"):
        b.approve(item)
    b.memory.set_status(ids[0], "active")
    b.approve(item)
    assert b.memory.delete_memory(ids[0])
    assert b.get(item)["status"] == "active" and not b.summary()
    row = b.memory.get_memory(ids[1])
    b.memory.edit_memory(ids[1], content="[测试] 改过了", category=row["category"], kind=row["kind"],
                         importance=3, confidence=0.8)
    assert sum(r["content"] is None for r in b.evidence(item)) == 2


def test_core_kind_and_reviewer_even_for_user_and_automatic(book):
    b, _ = book
    b.set_automatic(True)
    b.configure(CORE, ["habit"])
    with pytest.raises(MemoryRejected):
        b.from_user("interest", "[测试] 阅读", "测试者")
    with pytest.raises(ValidationError):
        Proposal(kind="identity", content="名字", reason="理由", evidence=[1])
    for text, review in (
        ("[测试] 我的真名是另一个名字。", None),
        ("[测试] 这些年我一直在海上领航。", Review(verdict="conflict", touches_core=False, reason="和从未出海冲突")),
        ("[测试] 我与前任馆长有亲子关系。", Review(verdict="compatible", touches_core=True, reason="属于家人关系")),
    ):
        item = b.from_user("habit", text, "测试者")
        if review:
            b.reviewed(item, review, b.core_version)
        assert b.get(item)["status"] == "rejected"
        with pytest.raises(MemoryRejected):
            b.approve(item)
    item = explicit(b, verdict=MAYBE)
    assert b.get(item)["status"] == "pending" and not b.summary()
    b.approve(item)
    assert b.get(item)["reason"] == "测试者告诉我的" and IDEA in b.summary()


def test_rate_limit_survives_withdrawal_and_only_auto_queue_advances(book):
    b, now = book
    manual = explicit(b)
    b.set_automatic(True)
    auto = [explicit(b, f"[测试] 采用不同的编号 {i}") for i in range(4)]
    assert b.get(manual)["status"] == "pending"
    assert [b.get(i)["status"] for i in auto] == ["active", "active", "active", "pending"]
    b.withdraw(auto[0])
    with pytest.raises(MemoryRejected, match="名额"):
        b.approve(manual)
    now[0] += 7 * DAY
    b.release_waiting()
    assert b.get(auto[-1])["status"] == "active" and b.get(manual)["status"] == "pending"


def test_rollback_changes_only_effective_layer_and_survives_restart(book, tmp_path):
    b, now = book
    first = explicit(b)
    b.approve(first)
    day = dt.date.fromtimestamp(now[0])
    now[0] += DAY
    b.withdraw(first)
    second = explicit(b, "[测试] 我更喜欢另一个办法")
    b.approve(second)
    ids = evidence(b.memory)
    b.save_checkup(["题目"], ["回答"], "测试模型")
    counts = b.memory.counts()
    assert b.rollback(day) == 2 and b.rollback(day) == 0
    assert b.get(first)["status"] == "active" and b.get(second)["status"] == "retired"
    assert b.history(first)[0]["event"] == "rollback"
    assert b.memory.counts() == counts and b.memory.get_memory(ids[0]) and b.checkups()[0]["responses"]["题目"] == "回答"
    b.memory.db.close()
    db = MemoryDatabase(tmp_path)
    try:
        reopened = SelfModel(MemoryStore(db), GrowthSection(), clock=lambda: now[0])
        reopened.configure(CORE, KINDS)
        assert IDEA in reopened.summary() and reopened.get(second)["status"] == "retired"
    finally:
        db.close()


def test_changed_canon_invalidates_old_verdict_even_during_review_or_rollback(book):
    b, now = book
    item = explicit(b)
    b.approve(item)
    before, old = dt.date.fromtimestamp(now[0]), b.core_version
    now[0] += DAY
    b.configure(CORE + " [测试] 正式设定已更新", KINDS)
    assert not b.summary()
    with pytest.raises(MemoryRejected):
        b.reviewed(item, YES, old)
    b.reviewed(item, MAYBE, b.core_version)
    with pytest.raises(MemoryRejected):
        b.rollback(before)
    assert b.get(item)["status"] == "pending"


def test_bounded_topic_ranked_summary_and_persona_filter(book):
    b, now = book
    ids = []
    for i, ch in enumerate("甲乙丙丁戊己"):
        now[0] += 3 * DAY
        ids.append(explicit(b, "[测试]" + ch * 215))
        b.approve(ids[-1])
    text = b.summary("甲甲", {ids[-1]: 0.99})
    assert len(text) <= SUMMARY_CHARS and "甲甲" in text and "己己" in text
    b.configure(CORE, ["interest"])
    assert not b.effective()


def test_v3_migration_backup_restore_and_export(tmp_path):
    old = MemoryDatabase(tmp_path, migrations=MIGRATIONS[:3])
    memory = MemoryStore(old)
    ids = evidence(memory)
    old.close()
    db = MemoryDatabase(tmp_path)
    try:
        store = MemoryStore(db)
        b = SelfModel(store, GrowthSection())
        b.configure(CORE, KINDS)
        # 从 v3 一次升到最新版（P12 加了 v5），升级前备份一次
        assert db.version() == latest_version() and b.items() == []
        backup = next(p for p in db.list_backups() if f"before-v{latest_version()}" in p.name)
        item = propose(b, ids)
        b.reviewed(item, YES, b.core_version)
        b.approve(item)
        b.save_checkup(["题目"], ["回答"], "测试模型")
        export_memories(store, tmp_path / "export.json")
        out = json.loads((tmp_path / "export.json").read_text("utf-8"))
        assert out["self_model_history"][-1]["event"] == "activate" and out["personality_checkups"][0]["responses"] == {"题目": "回答"}
        assert len(out["self_model_evidence"]) == 3
        safety = db.restore(backup)
        assert not b.items() and [r["id"] for r in b.material()]
        db.restore(safety)
        assert b.get(item)["status"] == "active" and len(b.evidence(item)) == 3
    finally:
        db.close()


def test_restoring_an_old_backup_cannot_enable_automatic_approval(book):
    b, _ = book
    b.set_automatic(True)
    backup = b.memory.db.backup(reason="manual")
    b.set_automatic(False)
    b.memory.db.restore(backup)
    assert not SelfModel(b.memory, b.settings).automatic
    b._mode.path.write_text('{"automatic":true', encoding="utf-8")
    assert not SelfModel(b.memory, b.settings).automatic
