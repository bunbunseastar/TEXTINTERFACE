"""运行状态：调用计数、警告和错误、资源占用，以及「设置」窗口里的「运行状态」页。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import sys
from types import SimpleNamespace

import pytest

from ati.core.runtime_stats import (
    ProblemCounter,
    RuntimeStats,
    count_today,
    format_bytes,
    format_uptime,
    path_size,
    read_resources,
)
from ati.dev.status_page import VIEW_LOG, VIEW_PROBLEMS, StatusPage, read_log_tail
from test_app_smoke import make_settings, send, settled


def fake_turn(event="user_message", attempts=1, prompt=100, completion=20, ok=True):
    return SimpleNamespace(
        event=event, attempts=attempts, prompt_tokens=prompt, completion_tokens=completion,
        decision=object() if ok else None,
    )


def test_problem_counter_counts_warnings_and_errors():
    logger = logging.getLogger("ati.test_status")
    counter = ProblemCounter(keep=2)
    logger.addHandler(counter)
    try:
        logger.info("[测试] 普通消息不算")
        logger.warning("[测试] 警告一")
        logger.error("[测试] 错误一")
        logger.critical("[测试] 严重错误")
    finally:
        logger.removeHandler(counter)
    assert counter.warnings == 1 and counter.errors == 2
    assert len(counter.recent) == 2 and "严重错误" in counter.recent[-1]  # 只留最近的


def test_runtime_stats_counts_turns():
    clock = [1000.0]
    stats = RuntimeStats(clock=lambda: clock[0])
    stats.record_turn(fake_turn())
    stats.record_turn(fake_turn("scheduled_wake", attempts=2, prompt=50, completion=5))
    stats.record_turn(fake_turn("scheduled_wake", attempts=3, ok=False))
    stats.record_consolidation("extraction", "")
    clock[0] += 3725
    counts = stats.counts
    assert (counts.turns, counts.model_requests, counts.failed_turns) == (3, 6, 1)
    assert (counts.prompt_tokens, counts.completion_tokens, counts.consolidations) == (250, 45, 1)
    assert counts.by_trigger == {"user_message": 1, "scheduled_wake": 2}
    assert format_uptime(stats.uptime_seconds) == "1 小时 2 分"


def test_count_today_reads_only_todays_records(tmp_path):
    path = tmp_path / "activity.jsonl"
    today = dt.date(2026, 12, 4)

    def line(time_text, **fields):
        record = {"time": time_text, "turn": 1, "trigger": "x", **fields}
        return json.dumps(record, ensure_ascii=False, separators=(",", ":"))

    path.write_text("\n".join([
        line("2026-12-03T23:59:59", attempts=5, prompt_tokens=999),
        line("2026-12-04T00:00:01", attempts=1, prompt_tokens=100, completion_tokens=10, failure=None),
        line("2026-12-04T10:00:00", attempts=2, prompt_tokens=200, completion_tokens=20, failure="超时"),
        '{"time":"2026-12-04T11:00:00", 坏掉的行',
    ]) + "\n", encoding="utf-8")
    counts = count_today(path, today)
    assert (counts.turns, counts.model_requests, counts.failed_turns) == (2, 3, 1)
    assert (counts.prompt_tokens, counts.completion_tokens) == (300, 30)
    assert count_today(tmp_path / "没有这个文件.jsonl", today).turns == 0


def test_read_resources():
    resources = read_resources()
    assert resources.threads >= 1 and resources.cpu_seconds >= 0
    if sys.platform == "win32":
        assert resources.memory_bytes and resources.memory_bytes > 1024 * 1024
        assert resources.peak_memory_bytes >= resources.memory_bytes
        assert resources.private_bytes and resources.handles and resources.handles > 0
        assert resources.gdi_objects is not None and resources.user_objects is not None


def test_sizes_and_formatting(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.bin").write_bytes(b"0" * 1500)
    (tmp_path / "y.bin").write_bytes(b"0" * 500)
    assert path_size(tmp_path) == 2000 and path_size(tmp_path / "y.bin") == 500
    assert path_size(tmp_path / "没有") == 0
    assert format_bytes(None) == "无法读取" and format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.5 KB" and format_bytes(5 * 1024 * 1024) == "5.0 MB"
    assert format_uptime(42) == "42 秒" and format_uptime(90061) == "1 天 1 小时 1 分"


def test_read_log_tail(tmp_path):
    path = tmp_path / "ati.log"
    path.write_text("".join(f"第 {index} 行 [测试]\n" for index in range(5000)), encoding="utf-8")
    tail = read_log_tail(path, lines=3, max_bytes=200)
    assert tail.splitlines() == ["第 4997 行 [测试]", "第 4998 行 [测试]", "第 4999 行 [测试]"]
    assert "读不到" in read_log_tail(tmp_path / "没有.log")


def test_status_page_on_its_own(qapp, tmp_path):
    stats = RuntimeStats()
    stats.record_turn(fake_turn())
    log_path = tmp_path / "logs" / "ati.log"
    log_path.parent.mkdir()
    log_path.write_text("2026-12-04 10:00:00 INFO     ati | [测试] 一行日志\n", encoding="utf-8")
    opened = []
    page = StatusPage(stats, log_path=log_path, sizes={"日志": log_path.parent}, open_folder=opened.append)
    try:
        text = page.summary_label.text()
        assert "本次运行：1 轮，向模型发了 1 次请求" in text and "警告 0 条，错误 0 条" in text
        assert "占用空间：日志" in text
        assert page.view_box.currentText() == VIEW_PROBLEMS
        assert "还没有警告或错误" in page.log_view.toPlainText()
        page.view_box.setCurrentText(VIEW_LOG)
        assert "[测试] 一行日志" in page.log_view.toPlainText()
        page.folder_button.click()
        assert opened == [log_path.parent]
    finally:
        page.stop()
        page.deleteLater()


# ---- 接进程序之后 ----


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


def test_status_page_in_the_app(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path))
    send(app, "[测试] 你好")
    assert wait_until(lambda: settled(app) and app.stats.counts.turns == 1)
    app.open_settings()  # 第一次打开时才创建各页
    app.open_settings(app.status_page)
    page = app.status_page
    assert page is not None and app.settings_window.current_page() is page
    # 系统不给读启动项时，「启动与退出」页会如实记一条警告；测试的是从当前值增加一条。
    before = app.stats.problems.warnings
    logging.getLogger("ati.test_status").warning("[测试] 一条警告")
    page.refresh(force=True)
    text = page.summary_label.text()
    assert "本次运行：1 轮" in text and f"警告 {before + 1} 条" in text
    assert "今天合计：1 轮" in text  # 从活动记录里数出来的
    assert "今天自主醒来调用：0 次" in text and "对话模型：mock" in text
    assert "[测试] 一条警告" in page.log_view.toPlainText()
    assert page._timer.isActive()

    handler = app.stats.problems
    app.shutdown()
    assert not page._timer.isActive()
    assert handler not in logging.getLogger("ati").handlers  # 退出后不再挂在日志上
