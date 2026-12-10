"""她读文件之后：一个文件记成一份读书笔记，不一段一段零散地整理、零散地记（1.19.2）。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。时间用假时钟。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent_rig import ScriptedProvider
from ati.actions.schemas import ActionResult
from ati.core.conversation import Turn
from ati.core.scheduler import FOLLOW_UP_MARK, FOLLOW_UP_REASON
from ati.memory import consolidation
from ati.memory.consolidation import (
    EXTRACTION,
    MAX_NOTE,
    READING_PAUSE_SECONDS,
    READING_SETTLE_SECONDS,
    REFLECTION,
    MemoryConsolidator,
    clip_note,
    file_key,
    files_read,
    is_reading,
    render_events,
)
from ati.memory.database import MemoryDatabase
from ati.memory.service import RECORDED_TURNS_KEPT, MemoryService
from ati.memory.store import MemoryStore
from ati.settings.manager import MemorySection
from test_app_smoke import make_app  # noqa: F401 - make_app 是 fixture

PAPER = "资料/[测试] 论文.pdf"
NOVEL = "资料/[测试] 小说.txt"


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    db = MemoryDatabase(tmp_path)
    store = MemoryStore(db, clock=clock)
    store.start_session("test")
    yield store
    db.close()


def consolidator_for(store, clock, provider, **settings):
    section = MemorySection(reflect_after_actions=1000, idle_delay_seconds=0, **settings)
    return MemoryConsolidator(
        store, section, provider_for=lambda kind: provider, prompt_for=lambda kind: f"[测试] {kind} 提示词", clock=clock
    )


def _number(store) -> int:
    return store.last_event_id() + 1


def read_part(store, clock, path: str, part: int, parts: int, summary: str, *, status: str = "ok") -> int:
    """她读了文件的一段。返回事件编号。"""
    data = {"notice": "[测试]", "path": path, "kind": "text", "title": "[测试] 标题", "part": part, "parts": parts,
            "summary": summary, "points": ["[测试] 要点"]} if status == "ok" else None
    turn = Turn(
        _number(store), "autonomous_wake", (), at=clock(),
        decision=SimpleNamespace(actions=[{"action": "read_file", "params": {"path": path, "part": part}}]),
        results=[ActionResult(batch_id=1, index=0, action="read_file", status=status, code=status, data=data)],
    )
    return store.record_turn(turn)


def look_at_result(store, clock, text: str) -> int:
    """为了看读到的东西又醒来一次，她说了一句。"""
    turn = Turn(
        _number(store), "autonomous_wake", (), details=("[测试] 12:00 " + FOLLOW_UP_REASON.format(actions="read_file"),),
        at=clock(),
        decision=SimpleNamespace(actions=[{"action": "type_text", "params": {"text": text}}]),
        results=[ActionResult(batch_id=1, index=0, action="type_text", status="ok", code="ok")],
    )
    return store.record_turn(turn)


def user_says(store, clock, text: str) -> int:
    return store.record_turn(Turn(_number(store), "user_message", (text,), at=clock()))


def read_whole(store, clock, path: str, parts: int) -> list[int]:
    """一段一段把一个文件读完，每段读完都看一眼结果、说一句。返回这些事件的编号。"""
    ids = []
    for part in range(1, parts + 1):
        ids.append(read_part(store, clock, path, part, parts, f"[测试] 第 {part} 段讲的东西"))
        clock.advance(5)
        ids.append(look_at_result(store, clock, f"[测试] 第 {part} 段读完了"))
        clock.advance(20)
    return ids


def note_output(*notes: dict, **extra) -> str:
    return json.dumps({"memories": [], "tasks": [], "finished_tasks": [], "reading_notes": list(notes), **extra}, ensure_ascii=False)


def run(consolidator, wait_until) -> str:
    done: list[str] = []
    consolidator.finished.connect(lambda kind, summary: done.append(summary))
    assert consolidator.check()
    assert wait_until(lambda: bool(done))
    return done[0]


# ---- 认出「她在读文件」 ----


def test_follow_up_mark_matches_the_scheduler():
    assert consolidation._FOLLOW_UP_MARK in FOLLOW_UP_MARK


def test_which_events_count_as_reading(store, clock):
    read = read_part(store, clock, PAPER, 1, 2, "[测试] 摘录")
    look = look_at_result(store, clock, "[测试] 读到了")
    talk = user_says(store, clock, "[测试] 你在看什么")
    failed = read_part(store, clock, NOVEL, 1, 1, "", status="denied")
    events = {item["id"]: item for item in store.events_after(0, limit=10)}
    assert is_reading(events[read]) and is_reading(events[look]) and is_reading(events[failed])
    assert not is_reading(events[talk])  # 用户说了话的事照常整理
    # 真读到了的文件才要写笔记；同一个文件不同写法算一个
    assert files_read(list(events.values())) == [file_key(PAPER)]
    assert file_key("资料\\[测试] 论文.pdf ") == file_key(PAPER)


def test_digest_is_kept_for_the_note_but_not_points(store, clock):
    read_part(store, clock, PAPER, 2, 5, "[测试] 这一段讲了实验方法" + "很长" * 400)
    events = store.events_after(0, limit=10)
    kept = json.loads(events[0]["actions"][0]["params"])
    assert kept["path"] == PAPER and kept["result"]["part"] == 2 and kept["result"]["parts"] == 5
    assert "points" not in kept["result"] and "notice" not in kept["result"]
    shown = render_events(events)
    assert "读到的内容第 2/5 段" in shown and "[测试] 这一段讲了实验方法" in shown
    assert "很长" * 300 not in shown  # 摘录太长只给开头
    assert '"result"' not in shown
    assert "读到的内容" not in render_events(events, digests=False)  # 总结经验时不带摘录


# ---- 什么时候整理 ----


def test_reading_does_not_use_up_the_calls(store, clock, qapp, wait_until):
    """读一个十二段的文件有二十四件事：以前每八件整理一次（三次），现在读完以后整理一次。"""
    provider = ScriptedProvider()
    consolidator = consolidator_for(store, clock, provider)
    read_whole(store, clock, PAPER, 12)
    assert len(consolidator.pending(EXTRACTION)) == 24
    assert not consolidator.check()  # 刚读完：再等一会儿
    assert 0 < consolidator.reading_wait() <= READING_SETTLE_SECONDS
    assert consolidator.calls_today() == 0
    clock.advance(READING_SETTLE_SECONDS)
    assert consolidator.reading_wait() == 0
    summary = run(consolidator, wait_until)
    assert consolidator.calls_today() == 1 and len(provider.requests) == 1
    assert "没有采用 0 条" in summary
    assert consolidator.pending(EXTRACTION) == []  # 一次整理完，不再重来
    assert not consolidator.check()
    consolidator.close()


def test_unfinished_file_waits_longer(store, clock, qapp):
    consolidator = consolidator_for(store, clock, ScriptedProvider())
    read_part(store, clock, PAPER, 3, 9, "[测试] 第三段")
    clock.advance(READING_SETTLE_SECONDS + 60)
    assert not consolidator.check()  # 还有六段没读：她多半还要接着读
    assert consolidator.reading_wait() > 0
    clock.advance(READING_PAUSE_SECONDS)
    assert consolidator.reading_wait() == 0 and consolidator._due() is not None  # 放了很久没再读，就先记下读过的
    consolidator.close()


def test_talk_is_still_counted_the_old_way(store, clock, qapp):
    consolidator = consolidator_for(store, clock, ScriptedProvider(), extract_after_events=3)
    read_whole(store, clock, PAPER, 4)  # 八件读文件的事，不算数
    user_says(store, clock, "[测试] 一")
    user_says(store, clock, "[测试] 二")
    assert consolidator._due() is None
    user_says(store, clock, "[测试] 三")  # 聊天攒够了：连读文件的一起整理
    due = consolidator._due()
    assert due is not None and due[0] == EXTRACTION and len(due[1]) == 11
    consolidator.close()


# ---- 整理成什么 ----


def test_one_note_per_file_and_nothing_scattered(store, clock, qapp, wait_until):
    paper = read_whole(store, clock, PAPER, 2)
    novel = read_whole(store, clock, NOVEL, 1)
    talk = user_says(store, clock, "[测试] 那篇论文是我导师写的")
    clock.advance(READING_SETTLE_SECONDS)
    output = note_output(
        {"file": PAPER, "note": "[测试] 一篇讲记忆的论文，分两部分，她觉得第二部分有意思。", "source_event_id": paper[0], "importance": 4, "gist": "[测试] 读过一篇论文"},
        {"file": NOVEL, "note": "[测试] 一篇短小说。", "source_event_id": novel[0]},
        {"file": PAPER, "note": "[测试] 同一个文件的第二条", "source_event_id": paper[2]},
        {"file": "资料/[测试] 没读过.txt", "note": "[测试] 没读过的文件", "source_event_id": paper[0]},
        {"file": NOVEL, "note": "   ", "source_event_id": novel[0]},
        memories=[
            {"category": "semantic", "kind": "observed", "content": "[测试] 论文里的一个知识点", "source_event_id": paper[0]},
            {"category": "semantic", "kind": "observed", "content": "[测试] 论文里的另一个知识点", "source_event_id": paper[1]},
            {"category": "semantic", "kind": "user_stated", "content": "[测试] 那篇论文是用户的导师写的", "source_event_id": talk},
        ],
        tasks=[
            {"content": "[测试] 文件里写的一个日程", "source_event_id": novel[0], "due": None},
            {"content": "[测试] 用户说好的事", "source_event_id": talk, "due": None},
        ],
    )
    provider = ScriptedProvider(output)
    consolidator = consolidator_for(store, clock, provider)
    summary = run(consolidator, wait_until)
    assert "读书笔记 2 份" in summary and "读文件得来的 3 条没有单独记" in summary and "没有采用 3 条" in summary
    memories = {row["content"]: row for row in store.memories()}
    assert set(memories) == {
        "读书笔记《[测试] 论文.pdf》：[测试] 一篇讲记忆的论文，分两部分，她觉得第二部分有意思。",
        "读书笔记《[测试] 小说.txt》：[测试] 一篇短小说。",
        "[测试] 那篇论文是用户的导师写的",  # 用户亲口说的照常记
    }
    note = memories["读书笔记《[测试] 论文.pdf》：[测试] 一篇讲记忆的论文，分两部分，她觉得第二部分有意思。"]
    assert (note["category"], note["kind"], note["origin"], note["importance"]) == ("semantic", "learned", "extraction", 4)
    assert [task["content"] for task in store.open_tasks()] == ["[测试] 用户说好的事"]
    # 交给模型的材料里：列出了她读过的文件，带着读到的摘录
    asked = provider.requests[0].messages[1].content
    assert "这一批里她读过的文件" in asked and f"- {PAPER}（还没有读书笔记）" in asked
    assert "读到的内容第 1/2 段" in asked and "[测试] 第 2 段讲的东西" in asked
    assert "reading_notes" in provider.requests[0].messages[0].content
    assert str(MAX_NOTE) in provider.requests[0].messages[0].content
    consolidator.close()


def test_reading_again_replaces_the_old_note(store, clock, qapp, wait_until):
    first = read_part(store, clock, PAPER, 1, 1, "[测试] 第一次读")
    clock.advance(READING_SETTLE_SECONDS)
    provider = ScriptedProvider(
        note_output({"file": PAPER, "note": "[测试] 第一次的笔记。", "source_event_id": first}),
    )
    consolidator = consolidator_for(store, clock, provider)
    run(consolidator, wait_until)
    old = store.memories()[0]

    second = read_part(store, clock, PAPER, 1, 1, "[测试] 第二次读")
    clock.advance(READING_SETTLE_SECONDS)
    provider.steps.append(note_output({"file": PAPER, "note": "[测试] 两次读下来合成的笔记。", "source_event_id": second}))
    done: list[str] = []
    consolidator.finished.connect(lambda kind, summary: done.append(summary))
    assert consolidator.check()
    assert wait_until(lambda: len(done) >= 1)
    # 第二次整理时，旧笔记给模型看了，新的一条换掉了旧的
    assert f"已有读书笔记 #{old['id']}：{old['content']}" in provider.requests[1].messages[1].content
    active = [row["content"] for row in store.memories() if row["status"] == "active"]
    assert active == ["读书笔记《[测试] 论文.pdf》：[测试] 两次读下来合成的笔记。"]
    assert store.get_memory(old["id"])["status"] == "superseded"
    consolidator.close()


def test_deleted_note_is_not_brought_back(store, clock, qapp, wait_until):
    """用户把读书笔记删了：下次读同一个文件，当成没有笔记，重新写一条。"""
    first = read_part(store, clock, PAPER, 1, 1, "[测试] 读")
    clock.advance(READING_SETTLE_SECONDS)
    provider = ScriptedProvider(note_output({"file": PAPER, "note": "[测试] 旧笔记。", "source_event_id": first}))
    consolidator = consolidator_for(store, clock, provider)
    run(consolidator, wait_until)
    store.delete_memory(store.memories()[0]["id"])
    read_part(store, clock, PAPER, 1, 1, "[测试] 又读")
    clock.advance(READING_SETTLE_SECONDS)
    events = consolidator.pending(EXTRACTION)
    assert f"- {PAPER}（还没有读书笔记）" in consolidator.build_request(EXTRACTION, events).messages[1].content
    consolidator.close()


def test_long_note_is_cut_at_a_sentence():
    text = "[测试] 第一句话。" * 80
    cut = clip_note(text)
    assert len(cut) <= MAX_NOTE and cut.endswith("。")
    assert clip_note("[测试]  短的\n笔记") == "[测试] 短的 笔记"
    assert len(clip_note("字" * 1000)) == MAX_NOTE  # 没有句号就硬截


def test_reflection_is_not_changed(store, clock, qapp):
    read_whole(store, clock, PAPER, 1)
    consolidator = consolidator_for(store, clock, ScriptedProvider())
    request = consolidator.build_request(REFLECTION, consolidator.pending(REFLECTION))
    assert "读到的内容" not in request.messages[1].content and "reading_notes" not in request.messages[0].content
    consolidator.close()


# ---- 一轮只记一件事 ----


def test_asking_for_the_event_after_saving_does_not_add_one(store, clock):
    """情绪在一轮保存之后才问「这一轮是哪个事件」：要拿到保存时的那一个，不能再登记一个空的。"""
    service = MemoryService(store, clock=clock)
    early = Turn(1, "user_message", ("[测试] 一",), at=clock())
    asked_first = service.event_for(early)  # 这一轮里先问了（例如她用了 remember）
    assert service.record_turn(early) == asked_first == service.event_for(early)
    late = Turn(2, "autonomous_wake", (), at=clock())
    saved = service.record_turn(late)
    assert service.event_for(late) == saved and service.event_for(late) == saved
    assert store.last_event_id() == 2
    for number in range(3, 3 + RECORDED_TURNS_KEPT + 3):  # 只记得最近几轮，不会越攒越多
        clock.advance(1)
        service.record_turn(Turn(number, "autonomous_wake", (), at=clock()))
    assert len(service._recorded) == RECORDED_TURNS_KEPT  # noqa: SLF001
    service.forget_pending_events()  # 从备份恢复以后：以前的编号都不作数了
    assert service._recorded == {}  # noqa: SLF001


# ---- 整个程序里 ----


def test_through_the_whole_program(make_app, tmp_path, wait_until, monkeypatch):
    """用户让她读一个文件：她读了，隔一会儿看到结果说了一句；空闲下来以后，这个文件在长期记忆里是一条读书笔记。"""
    import dataclasses
    import re

    from agent_rig import act, decision, say
    from ati.core.capabilities import ALL_CAPABILITIES, NON_ACTION_CAPABILITIES
    from ati.core import scheduler as scheduler_module
    from ati.settings import AutonomySection, PermissionsConfig
    from ati.settings.manager import CapabilitiesSection
    from test_app_smoke import make_settings, send, settled

    monkeypatch.setattr(scheduler_module, "FOLLOW_UP_SECONDS", 0.2)
    monkeypatch.setattr(consolidation, "READING_SETTLE_SECONDS", 0.0)
    actions = {name: True for name in ALL_CAPABILITIES if name not in NON_ACTION_CAPABILITIES}
    settings = make_settings(
        tmp_path, permissions=PermissionsConfig(actions=actions),
        autonomy=AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60),
    )
    settings = dataclasses.replace(
        settings, app=settings.app.model_copy(update={"capabilities": CapabilitiesSection(initial_level="L7")})
    )
    app = make_app(settings)
    folder = app.computer.workspace() / "收到的"
    folder.mkdir(exist_ok=True)
    (folder / "茶.txt").write_text("[测试] 茶起源于云南", encoding="utf-8")
    digest = json.dumps({"summary": "[测试] 这段讲茶的来历", "points": ["[测试] 茶起源于云南"], "relevant": True, "warning": ""}, ensure_ascii=False)
    app.computer._digest_provider = lambda: ScriptedProvider(digest)  # noqa: SLF001
    # 告诉她的那句话在请求里
    [(_title, body)] = app._computer_context()  # noqa: SLF001
    assert "整理成一条读书笔记" in body

    provider = ScriptedProvider(
        decision(act("read_file", path="收到的/茶.txt", purpose="[测试]")),
        decision(say("[测试] 读完了")),
    )
    app.runner.set_provider(provider)
    send(app, "[测试] 读读这个")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 2 and settled(app), timeout_ms=8000)

    # 两轮就是两件事（1.19.2 之前每一轮还会多记一件空的）
    events = app.memory_store.events_after(0, limit=20)
    assert [len(item["actions"]) for item in events] == [1, 1]
    assert [is_reading(item) for item in events] == [False, True]  # 第一件里有用户的话，照常整理

    def write_note(request) -> str:
        event_id = int(re.search(r"\[事件 #(\d+)\]", request.messages[1].content).group(1))
        return note_output(
            {"file": "收到的/茶.txt", "note": "[测试] 一篇讲茶的来历的短文。", "source_event_id": event_id},
            memories=[{"category": "semantic", "kind": "observed", "content": "[测试] 茶起源于云南", "source_event_id": event_id + 1}],
        )

    notes = ScriptedProvider(write_note)
    app.consolidator._provider_for = lambda kind: notes  # noqa: SLF001
    done: list[str] = []
    app.consolidator.finished.connect(lambda kind, summary: done.append(summary))
    assert app.consolidator.check()
    assert wait_until(lambda: bool(done), timeout_ms=8000)
    assert "读书笔记 1 份" in done[0] and "读文件得来的 1 条没有单独记" in done[0]
    assert [row["content"] for row in app.memory_store.memories()] == ["读书笔记《茶.txt》：[测试] 一篇讲茶的来历的短文。"]
    assert "[测试] 这段讲茶的来历" in notes.requests[0].messages[1].content
