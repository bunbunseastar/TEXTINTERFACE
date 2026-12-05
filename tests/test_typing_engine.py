"""逐字输出引擎。

大部分测试直接调用 advance() 推进时间，结果完全确定；最后几项用真实定时器。
"""
from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QTimer

from ati.body.terminal.typing_engine import MAX_CPS, TypingEngine, split_clusters


class Recorder:
    """记录引擎发出的所有通知。"""

    def __init__(self, engine: TypingEngine) -> None:
        self.chunks: list[str] = []
        self.events: list[tuple[str, int]] = []
        self.idle_count = 0
        engine.text_ready.connect(self.chunks.append)
        engine.job_started.connect(lambda i: self.events.append(("started", i)))
        engine.job_finished.connect(lambda i: self.events.append(("finished", i)))
        engine.job_cancelled.connect(lambda i: self.events.append(("cancelled", i)))
        engine.became_idle.connect(self._on_idle)

    def _on_idle(self) -> None:
        self.idle_count += 1

    @property
    def text(self) -> str:
        return "".join(self.chunks)


@pytest.fixture
def engine(qapp):
    eng = TypingEngine(default_cps=10)
    yield eng
    eng.cancel_all()
    eng.deleteLater()


def manual(engine: TypingEngine) -> None:
    """排入文字后停掉真实定时器，改为手动推进。"""
    engine._timer.stop()


# ---- 文字拆分 ----


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("你好", ["你", "好"]),
        ("ab c", ["a", "b", " ", "c"]),
        ("一\n二", ["一", "\n", "二"]),
        ("(｡･ω･｡)", list("(｡･ω･｡)")),
        ("ಠ_ಠ", ["ಠ", "_", "ಠ"]),
        ("éx", ["é", "x"]),  # 组合重音符
        ("( ͡° ͜ʖ ͡°)", ["(", " ͡", "°", " ͜", "ʖ", " ͡", "°", ")"]),
        ("❤️!", ["❤️", "!"]),  # 带变体选择符的心形
        ("\U0001f468‍\U0001f469‍\U0001f467", ["\U0001f468‍\U0001f469‍\U0001f467"]),  # 家庭 emoji
        ("\U0001f44b\U0001f3fd", ["\U0001f44b\U0001f3fd"]),  # 带肤色的挥手
        ("\U0001f1e8\U0001f1f3\U0001f1ef\U0001f1f5", ["\U0001f1e8\U0001f1f3", "\U0001f1ef\U0001f1f5"]),  # 两面旗
        ("", []),
    ],
)
def test_split_clusters(text: str, expected: list[str]):
    clusters = split_clusters(text)
    assert clusters == expected
    assert "".join(clusters) == text


def test_split_never_loses_text():
    text = "中文 English 123 :) ( ͡° ͜ʖ ͡°) ¯\\_(ツ)_/¯ 😀👨‍👩‍👧\n\t尾"
    assert "".join(split_clusters(text)) == text


# ---- 推进 ----


def test_first_character_appears_immediately(engine):
    rec = Recorder(engine)
    job = engine.enqueue("你好吗")
    manual(engine)

    engine.advance(0)

    assert rec.text == "你"
    assert rec.events == [("started", job)]


def test_speed_follows_chars_per_second(engine):
    rec = Recorder(engine)
    engine.enqueue("0123456789abcdefghij", chars_per_second=10)
    manual(engine)

    engine.advance(0)        # 第 1 个字
    engine.advance(100)      # 10 字/秒 × 0.1 秒 = 1 个字
    assert rec.text == "01"
    engine.advance(200)
    engine.advance(200)
    assert rec.text == "012345"


def test_each_job_can_have_its_own_speed(engine):
    rec = Recorder(engine)
    engine.enqueue("aaaaaaaaaa", chars_per_second=10)
    manual(engine)
    engine.advance(0)
    engine.advance(100)
    slow = len(rec.text)

    engine.cancel_all()
    rec.chunks.clear()
    engine.enqueue("bbbbbbbbbb", chars_per_second=50)
    manual(engine)
    engine.advance(0)
    engine.advance(100)

    assert slow == 2
    assert len(rec.text) == 6


def test_job_finishes_and_reports(engine):
    rec = Recorder(engine)
    job = engine.enqueue("abc", chars_per_second=1000)
    manual(engine)

    engine.advance(50)

    assert rec.text == "abc"
    assert rec.events == [("started", job), ("finished", job)]
    assert rec.idle_count == 1
    assert not engine.is_active


def test_jobs_run_in_order(engine):
    rec = Recorder(engine)
    first = engine.enqueue("一二", chars_per_second=1000)
    second = engine.enqueue("三四", chars_per_second=1000)
    manual(engine)

    for _ in range(4):
        engine.advance(50)

    assert rec.text == "一二三四"
    assert rec.events == [("started", first), ("finished", first), ("started", second), ("finished", second)]
    assert rec.idle_count == 1


def test_instant_job_is_emitted_whole_but_keeps_its_place(engine):
    rec = Recorder(engine)
    engine.enqueue("慢慢打", chars_per_second=1)
    engine.enqueue("整段出现", instant=True)
    manual(engine)

    engine.advance(0)
    assert rec.text == "慢"  # 整段输出的那一段排在后面，不会插队

    engine.advance(250)
    engine.advance(250)
    assert rec.text == "慢"
    for _ in range(12):
        engine.advance(250)
    assert rec.text == "慢慢打整段出现"
    assert rec.chunks[-1] == "整段出现"


def test_empty_text_starts_and_finishes(engine):
    rec = Recorder(engine)
    job = engine.enqueue("")
    manual(engine)

    engine.advance(0)

    assert rec.chunks == []
    assert rec.events == [("started", job), ("finished", job)]


def test_newlines_are_normalized(engine):
    rec = Recorder(engine)
    engine.enqueue("a\r\nb\rc", instant=True)
    manual(engine)
    engine.advance(0)
    assert rec.text == "a\nb\nc"


def test_speed_is_clamped(engine):
    rec = Recorder(engine)
    engine.enqueue("x" * 10_000, chars_per_second=10**9)
    manual(engine)

    engine.advance(1000)  # 单次推进最多按 250 毫秒计算

    assert len(rec.text) == 1 + int(MAX_CPS * TypingEngine.MAX_STEP_MS / 1000)


def test_pause_stops_output_and_resume_continues(engine):
    rec = Recorder(engine)
    engine.enqueue("abcdef", chars_per_second=10)
    manual(engine)
    engine.advance(0)

    engine.pause()
    engine.advance(250)
    engine.advance(250)
    assert rec.text == "a"
    assert engine.is_paused and engine.is_active

    engine.resume()
    manual(engine)
    engine.advance(200)
    assert rec.text == "abc"


def test_cancel_all(engine):
    rec = Recorder(engine)
    first = engine.enqueue("abcdef", chars_per_second=10)
    second = engine.enqueue("ghi")
    manual(engine)
    engine.advance(0)

    cancelled = engine.cancel_all()
    engine.advance(250)

    assert cancelled == [first, second]
    assert rec.text == "a"  # 已经显示的保留，之后不再输出
    assert ("cancelled", first) in rec.events and ("cancelled", second) in rec.events
    assert ("finished", first) not in rec.events
    assert rec.idle_count == 1
    assert not engine.is_active


def test_cancel_with_nothing_queued(engine):
    rec = Recorder(engine)
    assert engine.cancel_all() == []
    assert rec.idle_count == 0


def test_cancel_from_inside_a_handler(engine):
    """接收方在处理文字时取消输出，引擎不能出错，也不能继续输出。"""
    rec = Recorder(engine)
    engine.enqueue("abcdef", chars_per_second=1000)
    engine.enqueue("ghi", chars_per_second=1000)
    engine.text_ready.connect(lambda _chunk: engine.cancel_all())
    manual(engine)

    engine.advance(100)
    engine.advance(100)

    assert rec.text == "abcdef"  # 第一小段已经交出；取消之后的 "ghi" 不再输出
    assert rec.idle_count == 1
    assert not engine.is_active
    assert not any(kind == "finished" for kind, _ in rec.events)


def test_enqueue_from_finished_handler(engine):
    rec = Recorder(engine)
    first = engine.enqueue("一", chars_per_second=1000)
    queued: list[int] = []

    def chain(job_id: int) -> None:
        if job_id == first:
            queued.append(engine.enqueue("二", chars_per_second=1000))
            manual(engine)

    engine.job_finished.connect(chain)
    manual(engine)

    engine.advance(50)
    engine.advance(50)

    assert rec.text == "一二"
    assert rec.events[-1] == ("finished", queued[0])


def test_job_ids_are_unique_and_increasing(engine):
    ids = [engine.enqueue("x") for _ in range(5)]
    manual(engine)
    assert ids == sorted(set(ids))


# ---- 真实定时器 ----


def test_real_timer_types_everything(qapp, wait_until):
    engine = TypingEngine(default_cps=500)
    rec = Recorder(engine)
    text = "你能看到我打的字吗？Can you read this? (｡･ω･｡)\n第二行 :)"

    engine.enqueue(text)

    assert rec.text == ""  # 排入后立即返回，不在调用处输出
    assert wait_until(lambda: not engine.is_active)
    assert rec.text == text
    assert len(rec.chunks) > 3  # 确实是分多次输出的
    assert not engine._timer.isActive()  # 输出完后定时器停止，不空转


def test_real_timer_respects_speed(qapp, wait_until):
    engine = TypingEngine(default_cps=100)
    rec = Recorder(engine)
    start = time.monotonic()

    engine.enqueue("x" * 50)

    assert wait_until(lambda: not engine.is_active)
    elapsed = time.monotonic() - start
    assert rec.text == "x" * 50
    assert 0.35 <= elapsed <= 1.5  # 50 字 ÷ 100 字/秒 ≈ 0.5 秒


def test_long_text_does_not_freeze_event_loop(qapp, wait_until):
    """输出长文本期间，事件循环必须一直能及时响应。"""
    engine = TypingEngine(default_cps=MAX_CPS)
    rec = Recorder(engine)
    text = "这是一段很长的文字。Long text. " * 300  # 约 6000 个字符

    gaps: list[float] = []
    last = [time.monotonic()]

    def beat() -> None:
        now = time.monotonic()
        gaps.append(now - last[0])
        last[0] = now

    heartbeat = QTimer()
    heartbeat.setInterval(5)
    heartbeat.timeout.connect(beat)
    heartbeat.start()

    engine.enqueue(text)
    assert wait_until(lambda: not engine.is_active, timeout_ms=15000)
    heartbeat.stop()

    assert rec.text == text
    assert len(gaps) > 100
    assert max(gaps) < 0.25, f"事件循环最长停顿 {max(gaps):.3f} 秒"


# ---- 按编号取消（Phase 2） ----


def test_cancel_one_job_midway_keeps_the_rest(engine):
    rec = Recorder(engine)
    first = engine.enqueue("abcdef", chars_per_second=10)
    second = engine.enqueue("XYZ", chars_per_second=1000)
    manual(engine)
    engine.advance(0)

    assert engine.cancel(first) is True
    engine.advance(250)

    assert rec.text == "aXYZ"  # 第一段只留下已经显示的部分，第二段照常输出
    assert ("cancelled", first) in rec.events and ("finished", first) not in rec.events
    assert ("finished", second) in rec.events
    assert not engine.is_active and rec.idle_count == 1


def test_cancel_a_queued_job_that_has_not_started(engine):
    rec = Recorder(engine)
    first = engine.enqueue("ab", chars_per_second=1000)
    second = engine.enqueue("不会出现")
    third = engine.enqueue("cd", chars_per_second=1000)
    manual(engine)

    assert engine.cancel(second) is True
    engine.advance(250)
    engine.advance(250)  # 每段文字的后续字符在下一次推进时输出

    assert rec.text == "abcd"
    assert ("started", second) not in rec.events
    assert [event for event in rec.events if event[0] == "finished"] == [("finished", first), ("finished", third)]


def test_cancel_the_only_job_makes_engine_idle(engine):
    rec = Recorder(engine)
    job = engine.enqueue("abcdef", chars_per_second=10)
    manual(engine)
    engine.advance(0)

    assert engine.cancel(job) is True

    assert not engine.is_active and rec.idle_count == 1
    assert not engine._timer.isActive()


def test_cancel_unknown_or_finished_job(engine):
    rec = Recorder(engine)
    job = engine.enqueue("a", chars_per_second=1000)
    manual(engine)
    engine.advance(10)

    assert engine.cancel(job) is False  # 已经输出完了
    assert engine.cancel(9999) is False
    assert ("cancelled", job) not in rec.events


def test_cancel_one_job_from_inside_a_handler(engine):
    rec = Recorder(engine)
    first = engine.enqueue("abcdef", chars_per_second=1000)
    second = engine.enqueue("XY", chars_per_second=1000)
    manual(engine)
    engine.text_ready.connect(lambda chunk: engine.cancel(first) if "a" in chunk else None)

    engine.advance(250)
    engine.advance(250)

    assert ("finished", first) not in rec.events and ("cancelled", first) in rec.events
    assert rec.text.endswith("XY") and ("finished", second) in rec.events
