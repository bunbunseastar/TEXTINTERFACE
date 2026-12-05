"""用户亲自操作窗口时产生的事件：调整大小、最小化、恢复、从托盘重新打开。

程序或角色通过 WindowController 做的改变不算用户的操作，不能产生这些事件，
否则角色自己调整窗口会被当成「用户调整了窗口」，再次唤醒角色，形成循环。
"""
from __future__ import annotations

import time

import pytest

from ati.body.terminal import TerminalBody
from ati.body.terminal import window as window_module
from PySide6.QtCore import Qt

from ati.core.events import (
    QUIET_OBSERVED_EVENTS,
    WINDOW_CLICKED,
    WINDOW_MINIMIZED,
    WINDOW_MOVED,
    WINDOW_RESIZED,
    WINDOW_RESTORED,
    WINDOW_SHAKEN,
)


@pytest.fixture
def body(qapp, fast_config, monkeypatch):
    # 测试里把「程序操作后的保护时间」和「拖动停下来的等待」缩短，避免每个测试都要等将近一秒
    monkeypatch.setattr(window_module, "PROGRAMMATIC_GRACE_SECONDS", 0.05)
    created = TerminalBody(fast_config)
    created.window._gesture_timer.setInterval(50)
    created.window._click_timer.setInterval(80)
    created.window_controller.show()
    qapp.processEvents()
    yield created
    created.window.force_close()
    created.window.deleteLater()
    qapp.processEvents()


@pytest.fixture
def events(body):
    received: list[tuple[str, tuple[str, ...]]] = []
    body.signals.window_event.connect(lambda kind, details: received.append((kind, tuple(details))))
    return received


def settle(qapp, seconds: float = 0.25) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)


def test_user_resize_is_reported_once_after_dragging_stops(body, events, qapp):
    settle(qapp)
    window = body.window
    start = window.size()
    # 用户拖动边框：连续几次变化，只在停下来之后报告一次
    for step in range(1, 4):
        window.resize(start.width() + 20 * step, start.height() + 10 * step)
        qapp.processEvents()
    settle(qapp)
    assert [kind for kind, _ in events] == [WINDOW_RESIZED]
    detail = events[0][1][0]
    assert f"从 {start.width()}×{start.height()} 像素" in detail
    assert f"变成了 {start.width() + 60}×{start.height() + 30} 像素" in detail


def test_resizing_through_the_controller_is_not_a_user_event(body, events, qapp):
    settle(qapp)
    body.window_controller.resize(500, 320)
    body.window_controller.move(40, 40)
    settle(qapp)
    assert events == []
    # 之后用户再调整时，说明里的「原来的大小」是程序调整之后的大小
    body.window.resize(520, 330)
    settle(qapp)
    assert events and "从 500×320 像素" in events[0][1][0]


def test_user_minimize_and_restore(body, events, qapp):
    settle(qapp)
    body.window.showMinimized()
    settle(qapp)
    body.window.showNormal()
    settle(qapp)
    assert [kind for kind, _ in events] == [WINDOW_MINIMIZED, WINDOW_RESTORED]


def test_minimize_through_the_controller_is_not_a_user_event(body, events, qapp):
    settle(qapp)
    body.window_controller.minimize()
    settle(qapp)
    body.window_controller.restore_passive()
    settle(qapp)
    assert events == []


def test_reopening_from_tray_after_user_closed_the_window(body, events, qapp):
    body.window.close_to_tray = True
    body.window.close()
    assert body.window_controller.state().hidden_by_user
    settle(qapp)
    assert events == []  # 关闭本身不唤醒角色：窗口关着的时候本来就不会自主唤醒

    body.window_controller.show()
    assert [kind for kind, _ in events] == [WINDOW_RESTORED]
    assert "关闭了窗口" in events[0][1][0]
    # 本来就显示着的窗口再点「显示窗口」不算
    body.window_controller.show()
    settle(qapp)
    assert len(events) == 1


# ---- 拖着来回晃、挪地方、连着点 ----


def drag_through(qapp, window, points, pause: float = 0.02) -> None:
    """模拟用户拖着窗口经过这些位置（每一步之间停一小会儿）。"""
    for x, y in points:
        window.move(x, y)
        settle(qapp, pause)


def test_dragging_the_window_back_and_forth_is_a_shake(body, events, qapp):
    settle(qapp)
    window = body.window
    x, y = window.x(), window.y()
    drag_through(qapp, window, [(x + 80, y), (x, y), (x + 80, y), (x, y), (x + 80, y), (x + 10, y)])
    settle(qapp)
    assert [kind for kind, _ in events] == [WINDOW_SHAKEN]
    detail = events[0][1][0]
    assert "来回换了" in detail and "左右" in detail and "离开始的地方不远" in detail


def test_moving_the_window_once_is_a_quiet_move(body, events, qapp):
    settle(qapp)
    window = body.window
    x, y = window.x(), window.y()
    drag_through(qapp, window, [(x + 30, y + 10), (x + 60, y + 20), (x + 90, y + 30)])
    settle(qapp)
    assert [kind for kind, _ in events] == [WINDOW_MOVED]
    assert f"到了 ({x + 90}, {y + 30})" in events[0][1][0]
    assert WINDOW_MOVED in QUIET_OBSERVED_EVENTS  # 只是挪个地方：不单独叫醒她


def test_moving_through_the_controller_is_not_a_user_event(body, events, qapp):
    settle(qapp)
    for step in range(4):
        body.window_controller.move(100 + 50 * (step % 2), 100)
        qapp.processEvents()
    settle(qapp)
    assert events == []


def test_dragging_a_corner_for_a_while(body, events, qapp):
    settle(qapp)
    window = body.window
    w, h = window.width(), window.height()
    for dw, dh in [(40, 20), (120, 60), (200, 100), (100, 50), (160, 80)]:
        window.resize(w + dw, h + dh)
        settle(qapp, 0.03)
    settle(qapp)
    assert [kind for kind, _ in events] == [WINDOW_RESIZED]
    detail = events[0][1][0]
    assert "右下角" in detail and "持续了" in detail
    assert f"中途最大拉到 {w + 200}×{h + 100}" in detail and "忽大忽小来回了" in detail


def click(qapp, widget, times: int) -> None:
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    for _ in range(times):
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(10, 10))
        settle(qapp, 0.03)


def test_clicking_several_times_is_told(body, events, qapp):
    settle(qapp)
    click(qapp, body.window.display.viewport(), 5)
    settle(qapp, 0.3)
    assert [kind for kind, _ in events] == [WINDOW_CLICKED]
    assert "文字区上连着点了 5 下" in events[0][1][0]


def test_one_or_two_clicks_are_ordinary(body, events, qapp):
    settle(qapp)
    click(qapp, body.window.input.viewport(), 2)  # 点进输入框、双击选字：平常的操作
    settle(qapp, 0.3)
    assert events == []
