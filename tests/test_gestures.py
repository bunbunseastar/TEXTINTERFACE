"""把用户对窗口的一连串操作归纳成一句事实（不需要真的窗口）。"""
from __future__ import annotations

from ati.body.terminal.gestures import (
    WINDOW_CLICKED,
    WINDOW_MOVED,
    WINDOW_RESIZED,
    WINDOW_SHAKEN,
    Sample,
    count_reversals,
    describe_clicks,
    describe_gesture,
)
from ati.core import events


def path(points, *, size=(360, 240), step=0.1):
    return [Sample(i * step, x, y, *size) for i, (x, y) in enumerate(points)]


def sizes(geometries, step=0.2):
    return [Sample(i * step, x, y, w, h) for i, (x, y, w, h) in enumerate(geometries)]


def test_reversals_ignore_small_jitter():
    assert count_reversals([0, 50, 0, 50, 0]) == 3
    assert count_reversals([0, 5, 0, 5, 0, 5]) == 0  # 手抖不算
    assert count_reversals([0, 30, 60, 90]) == 0
    assert count_reversals([7]) == 0


def test_a_straight_drag_is_a_move():
    kind, text = describe_gesture(path([(100, 100), (150, 120), (200, 140)]))
    assert kind == WINDOW_MOVED
    assert "从 (100, 100) 到了 (200, 140)" in text and "拖了 0.2 秒" in text and "来回" not in text


def test_back_and_forth_is_a_shake():
    kind, text = describe_gesture(path([(100, 100), (200, 100), (100, 100), (200, 110), (110, 100)]))
    assert kind == WINDOW_SHAKEN
    assert "来回换了 3 次方向（左右 3 次）" in text and "离开始的地方不远" in text


def test_dragging_the_bottom_right_corner():
    kind, text = describe_gesture(sizes([
        (10, 10, 360, 240), (10, 10, 400, 260), (10, 10, 700, 500), (10, 10, 500, 300), (10, 10, 600, 400),
    ]))
    assert kind == WINDOW_RESIZED
    assert "拖着窗口的右下角调整大小，持续了 0.8 秒" in text
    assert "从 360×240 像素变成了 600×400 像素" in text
    assert "中途最大拉到 700×500" in text and "忽大忽小来回了 2 次" in text


def test_dragging_the_left_edge():
    _kind, text = describe_gesture(sizes([(100, 10, 360, 240), (80, 10, 380, 240), (40, 10, 420, 240)]))
    assert "左边" in text


def test_maximize_and_quick_changes():
    kind, text = describe_gesture(sizes([(10, 10, 360, 240), (0, 0, 1920, 1000)]), maximized=True)
    assert kind == WINDOW_RESIZED and "最大化" in text
    _kind, text = describe_gesture([Sample(0, 0, 0, 360, 240), Sample(0, 0, 0, 380, 250)])
    assert text == "用户调整了窗口的大小：内容区域从 360×240 像素变成了 380×250 像素。"


def test_nothing_changed():
    assert describe_gesture(path([(5, 5), (5, 5)])) is None
    assert describe_gesture(path([(5, 5)])) is None


def test_clicks():
    assert describe_clicks(2, 0.3, {"输入框"}) is None
    kind, text = describe_clicks(6, 1.24, {"输入框", "文字区"})
    assert kind == WINDOW_CLICKED and text == "用户在窗口的文字区和输入框上连着点了 6 下（1.2 秒内）。"


def test_event_types_match_the_core():
    assert (events.WINDOW_MOVED, events.WINDOW_SHAKEN, events.WINDOW_CLICKED) == (
        WINDOW_MOVED, WINDOW_SHAKEN, WINDOW_CLICKED,
    )
    assert {WINDOW_MOVED, WINDOW_SHAKEN, WINDOW_CLICKED} <= events.WINDOW_EVENTS
    assert WINDOW_MOVED in events.QUIET_OBSERVED_EVENTS
    assert WINDOW_SHAKEN not in events.QUIET_OBSERVED_EVENTS and WINDOW_CLICKED not in events.QUIET_OBSERVED_EVENTS
    for kind in (WINDOW_MOVED, WINDOW_SHAKEN, WINDOW_CLICKED):
        assert kind in events.EVENT_DESCRIPTIONS
