"""第 7 阶段的整体测试：整个程序在各种不顺利的情况下的表现。

和各模块自己的测试不同，这里用的是完整的程序（AtiApplication 或真的启动 main.py），覆盖：
- 断网 / 模型服务停了又恢复；
- 暂停和恢复（自主活动开着的时候）；
- 程序被强行结束（相当于崩溃）之后重新启动；
- 记忆数据库损坏时启动；
- 窗口控制的规则（她能动窗口，但用户关掉的窗口她打不开）。
连续快速输入、重启后记得以前的事，在 test_app_smoke.py 和 test_memory_app.py 里已经有整体测试。

模型的回应来自本机模拟的模型服务或 ScriptedProvider（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.app import PAUSED_NOTICE
from ati.core.agent import ERROR_NOTICES
from ati.core.scheduler import BLOCK_HIDDEN
from ati.core.events import USER_MESSAGE
from ati.settings import AutonomySection, PermissionsConfig
from fake_llm_server import FakeServer, openai_reply
from test_app_smoke import ALLOW_ALL, display_text, http_models, make_settings, read_log, send, settled

TEST_KEY = "sk-test-integration-0000000000"
CONNECTION_NOTICE = ERROR_NOTICES["connection"]
WITH_MEMORY = PermissionsConfig(actions={**ALLOW_ALL.actions, "remember": True, "recall": True, "finish_task": True})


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


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def turns_done(app, count: int):
    return lambda: len(app.conversation.finished_turns()) == count and settled(app)


# ---- 断网、模型服务停了又恢复 ----


def test_model_service_goes_down_and_comes_back(make_app, tmp_path, wait_until):
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    app = make_app(
        make_settings(tmp_path, models=http_models("api", url)),
        secrets=lambda name: TEST_KEY if name == "ATI_TEST_KEY" else None,
    )

    # 1. 服务还没开（相当于断网、连不上）：如实告诉用户，重试几次就停，不卡住窗口
    send(app, "[测试] 服务没开的时候")
    assert wait_until(turns_done(app, 1), timeout_ms=20000)
    assert CONNECTION_NOTICE in display_text(app)
    assert app.conversation.finished_turns()[0].decision is None
    assert app.stats.counts.failed_turns == 1

    # 2. 服务开起来了：同一个程序不用重启，接着就能用
    server = FakeServer(port=port)
    try:
        server.add(openai_reply(decision(say("[测试] 连上了"))))
        send(app, "[测试] 服务开了")
        assert wait_until(turns_done(app, 2), timeout_ms=20000)
        assert display_text(app).endswith("[测试] 连上了")
    finally:
        server.close()

    # 3. 服务又停了：再次如实报错；用户在这期间连续发消息，一条都不丢
    for index in range(5):
        send(app, f"[测试] 服务停了以后第 {index} 条")
    assert wait_until(lambda: settled(app) and len(app.conversation.finished_turns()) >= 3, timeout_ms=30000)
    text = display_text(app)
    assert all(f"> [测试] 服务停了以后第 {index} 条" in text for index in range(5))
    assert text.count(CONNECTION_NOTICE) >= 2

    # 4. 再恢复：照常回应，前面失败的那几轮不影响
    server = FakeServer(port=port)
    try:
        server.add(openai_reply(decision(say("[测试] 又好了"))))
        before = len(app.conversation.finished_turns())
        send(app, "[测试] 又开了")
        assert wait_until(turns_done(app, before + 1), timeout_ms=20000)
        assert display_text(app).endswith("[测试] 又好了")
    finally:
        server.close()
    assert app.body.observe().window.visible  # 窗口一直好好的


# ---- 暂停和恢复 ----


def test_pause_and_resume_with_autonomy_on(make_app, tmp_path, wait_until):
    autonomy = AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=600, min_wake_seconds=60)
    app = make_app(make_settings(tmp_path, autonomy=autonomy))
    provider = ScriptedProvider(decision(say("[测试] 第一次")), decision(say("[测试] 恢复以后")), delay=0.3)
    app.runner.set_provider(provider)
    send(app, "[测试] 你好")
    assert wait_until(turns_done(app, 1))
    assert app.scheduler.status().next_wake_at is not None

    # 暂停：自主唤醒停下，用户的消息不送给模型
    app.body.set_paused(True)
    assert app.scheduler.blocked_reason() is not None
    send(app, "[测试] 暂停的时候")
    wait_until(lambda: False, timeout_ms=300)
    assert len(provider.requests) == 1 and PAUSED_NOTICE in display_text(app)

    # 恢复：自主活动接着排，消息照常回应
    app.body.set_paused(False)
    assert app.scheduler.blocked_reason() is None
    assert app.scheduler.status().next_wake_at is not None
    send(app, "[测试] 恢复了")
    assert wait_until(lambda: display_text(app).endswith("[测试] 恢复以后"), timeout_ms=5000)
    assert len(provider.requests) == 2


def test_pause_while_waiting_for_the_model_and_resume(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path))
    provider = ScriptedProvider(decision(say("[测试] 不该出现")), decision(say("[测试] 恢复后的回应")), delay=1.0)
    app.runner.set_provider(provider)
    send(app, "[测试] 慢慢想")
    assert wait_until(lambda: app.agent.state == "thinking")

    app.body.set_paused(True)  # 模型还没回来就暂停：这次请求作废
    assert wait_until(lambda: settled(app), timeout_ms=5000)
    wait_until(lambda: False, timeout_ms=1300)
    assert "[测试] 不该出现" not in display_text(app)

    app.body.set_paused(False)
    send(app, "[测试] 再来")
    assert wait_until(lambda: display_text(app).endswith("[测试] 恢复后的回应"), timeout_ms=5000)


# ---- 强行结束（崩溃）之后重新启动 ----


def test_restart_after_the_process_is_killed(project_root: Path, temp_home: Path):
    env = dict(os.environ, ATI_HOME=str(temp_home), QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
    command = [sys.executable, str(project_root / "main.py"), "--provider", "mock"]
    first = subprocess.Popen(command, cwd=project_root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            log_file = temp_home / "data" / "logs" / "ati.log"
            if log_file.is_file() and "窗口已显示" in read_log(temp_home):
                break
            time.sleep(0.2)
        assert "窗口已显示" in read_log(temp_home)
        time.sleep(1.0)  # 让它把启动时的那一轮写进记忆
    finally:
        first.kill()  # 不给它收尾的机会，相当于崩溃或被任务管理器结束
        first.wait(timeout=10)
    lock = temp_home / "data" / "ati.lock"
    assert lock.exists()  # 留下了锁
    size_before = len(read_log(temp_home))

    second = subprocess.run(
        [*command, "--smoke-test"], cwd=project_root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60
    )

    assert second.returncode == 0, second.stderr
    log_text = read_log(temp_home)[size_before:]
    assert "已经在运行" not in log_text  # 认出了旧的锁是崩溃留下的，正常启动
    assert "窗口已显示" in log_text and "程序正常退出" in log_text
    assert "Traceback" not in log_text and "CRITICAL" not in log_text
    conn = sqlite3.connect(temp_home / "data" / "memory.sqlite3")
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        sessions = conn.execute("SELECT ended_at FROM sessions ORDER BY id").fetchall()
    finally:
        conn.close()
    assert len(sessions) == 2
    assert sessions[0][0] is None and sessions[1][0] is not None  # 被强行结束的那次没有正常收尾，这次有


# ---- 记忆数据库损坏 ----


def test_corrupt_database_at_startup_is_recovered_from_the_backup(make_app, tmp_path, wait_until):
    settings = make_settings(tmp_path, permissions=WITH_MEMORY)
    first = make_app(settings)
    source = first.memory_store.record_event(USER_MESSAGE)
    first.memory_store.add_memory(
        category="semantic", kind="user_stated", content="[测试] 备份里的那条记忆", source_event_id=source, origin="user"
    )
    first.memory_db.backup(reason="manual")
    first.shutdown()
    database = tmp_path / "data" / "memory.sqlite3"
    database.write_bytes(b"[test] not a database any more " * 200)

    second = make_app(settings)

    assert second.memory_store is not None  # 记忆照常打开
    contents = [row["content"] for row in second.memory_store.memories()]
    assert contents == ["[测试] 备份里的那条记忆"]
    assert "备份" in display_text(second)  # 告诉了用户发生了什么
    assert len(list((tmp_path / "data").glob("memory.corrupt-*.sqlite3"))) == 1  # 坏掉的文件留着，没有删
    send(second, "[测试] 坏了以后还能聊吗")
    assert wait_until(turns_done(second, 1))


# ---- 窗口控制 ----


def test_window_control_and_the_users_close(make_app, tmp_path, wait_until, qapp):
    autonomy = AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60)
    app = make_app(make_settings(tmp_path, autonomy=autonomy))
    provider = ScriptedProvider(
        decision(say("[测试] 挪一下"), act("move_window", x=120, y=140), act("resize_window", width=500, height=320)),
        decision(act("show_window"), say("[测试] 我回来了")),
        delay=0.6,
    )
    app.runner.set_provider(provider)
    send(app, "[测试] 动一动")
    assert wait_until(turns_done(app, 1), timeout_ms=5000)
    window = app.body.observe().window
    assert (window.width, window.height) == (500, 320)

    # 她还在想的时候，用户把窗口关掉（有托盘时是藏起来）：她想要重新打开，被拒绝
    send(app, "[测试] 我先关了")
    assert wait_until(lambda: app.agent.state == "thinking")
    app.body.window.close_to_tray = True
    app.body.window.close()
    qapp.processEvents()
    assert app.body.observe().window.hidden_by_user
    assert wait_until(turns_done(app, 2), timeout_ms=5000)
    results = app.conversation.finished_turns()[1].results
    assert results[0].action == "show_window" and not results[0].ok
    assert not app.body.window.isVisible()
    # 窗口关着的时候也不自主醒来
    assert app.scheduler.blocked_reason() == BLOCK_HIDDEN

    app.body.window_controller.show()  # 用户自己点「显示窗口」
    assert app.body.window.isVisible() and app.scheduler.blocked_reason() is None
