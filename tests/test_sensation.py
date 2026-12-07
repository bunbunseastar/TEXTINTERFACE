"""运动感知（P18）：体感的累积、扩散、衰减，触觉读出按在哪里，「你身上的感觉」，按住够久叫醒她。"""
from __future__ import annotations

import json

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
import pytest
from test_app_smoke import make_app, make_settings  # noqa: F401 - make_app 是测试夹具

from ati.body.sensation import NEIGHBOURS, REGIONS, BodyFeel, FeelSettings
from ati.body.terminal.touch import (
    HTCAPTION,
    MOVE_TOLERANCE_PX,
    TouchSense,
    place_in,
    region_of_hit,
    title_part,
)
from ati.core.agent import build_observation
from ati.core.events import WINDOW_EVENTS, WINDOW_PRESSED
from ati.settings.manager import MotionSection


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def feel_at(clock: Clock, **settings) -> BodyFeel:
    return BodyFeel(FeelSettings(**settings), clock=clock)


# ---- 体感 ----


def test_regions_are_connected_both_ways():
    for region, others in NEIGHBOURS.items():
        assert others, region
        for other in others:
            assert region in NEIGHBOURS[other]
    assert set(NEIGHBOURS) == set(REGIONS)


def test_pressure_builds_slowly_while_held():
    clock = Clock()
    feel = feel_at(clock)
    feel.press("title_left")
    values = []
    for _ in range(6):
        clock.now += 1
        feel.advance()
        values.append(feel.pressure["title_left"])
    assert values == sorted(values) and values[0] < 0.5 < values[-1] < 1.0  # 不是一按就满（迟滞）


def test_pressure_spreads_to_neighbours_only_gradually():
    clock = Clock()
    feel = feel_at(clock)
    feel.press("title_left")
    clock.now += 5
    feel.advance()
    near = feel.pressure.get("top_left", 0.0)
    far = feel.pressure.get("bottom_right", 0.0)
    assert 0.05 < near < feel.pressure["title_left"]
    assert far < near


def test_pressure_lingers_after_release_then_fades():
    clock = Clock()
    feel = feel_at(clock, pressure_half_life=20.0)
    feel.press("left")
    clock.now += 5
    assert feel.release("left") == (5.0, 0.0)
    after = feel.pressure["left"]
    clock.now += 2
    feel.advance()
    assert 0 < feel.pressure["left"] < after  # 还有，在退
    assert feel.active()
    clock.now += 300
    feel.advance()
    assert not feel.active()
    assert feel.describe_for_model() == ""


def test_description_says_where_how_much_and_trend_without_numbers():
    clock = Clock()
    feel = feel_at(clock)
    feel.press("title_left")
    clock.now += 4
    text = feel.describe_for_model()
    assert "标题栏左边正被按着（按了 4 秒）" in text and "连带着" in text and "在跟着变强" in text
    feel.release("title_left")
    clock.now += 10
    text = feel.describe_for_model()
    assert "标题栏左边 10 秒前被按过" in text and "在退" in text
    assert "0." not in text and "压感" not in text  # 不报数值


def test_drag_shake_and_fling_are_felt_and_fade():
    clock = Clock()
    feel = feel_at(clock, dizzy_half_life=10.0)
    feel.dragged(1500, 1.0)
    feel.shaken(4)
    feel.flung(0.6)
    text = feel.describe_for_model()
    assert "刚被拖着走过" in text and "刚被晃过，还晕着" in text and "刚被甩出去" in text
    clock.now += 20
    assert all(not line.startswith(" ") for line in feel.describe_for_model().splitlines())
    assert "20 秒前被晃过" in feel.describe_for_model()
    clock.now += 600
    assert feel.describe_for_model() == ""


def test_slow_drag_is_felt_less_than_a_fast_one():
    slow, fast = feel_at(Clock()), feel_at(Clock())
    slow.dragged(100, 1.0)
    fast.dragged(2000, 1.0)
    assert 0 < slow.drag < fast.drag


def test_poke_and_unknown_regions():
    feel = feel_at(Clock())
    feel.poke("text")
    assert feel.pressure["text"] > 0
    feel.press("nowhere")
    feel.poke("nowhere")
    assert "nowhere" not in feel.pressure and not feel.pressing
    assert feel.release("text") is None


# ---- 触觉 ----


def test_title_bar_is_split_in_three_and_hits_map_to_parts():
    assert title_part(10, 0, 300) == "title_left"
    assert title_part(150, 0, 300) == "title_middle"
    assert title_part(290, 0, 300) == "title_right"
    assert region_of_hit(HTCAPTION, 250, 100, 300) == "title_middle"
    assert region_of_hit(13, 0, 0, 300) == "top_left"
    assert region_of_hit(17, 0, 0, 300) == "bottom_right"
    assert region_of_hit(20, 0, 0, 300) == "title_right"  # 关闭按钮
    assert region_of_hit(1, 0, 0, 300) is None  # 客户区由 Qt 自己处理


def sense(qapp, clock: Clock, **settings) -> tuple[TouchSense, list]:
    button = {"down": True}
    touch = TouchSense(MotionSection(**settings), clock=clock, button_down=lambda: button["down"])
    touch.feel.clock = clock
    events = []
    touch.event.connect(lambda kind, details: events.append((kind, details)))
    touch.button = button
    return touch, events


def test_long_press_in_the_text_area_wakes_her(qapp):
    clock = Clock()
    touch, events = sense(qapp, clock)
    touch.client_press("text", 10, 10)
    clock.now += 3
    touch.client_move("text", 14, 12)  # 手抖一下不算挪
    touch.client_release("text")
    assert events == [(WINDOW_PRESSED, ("用户按住你的文字区 3 秒，松开了。",))]
    assert "文字区刚被按过" in touch.describe_for_model()


def test_short_press_or_selecting_text_does_not_wake_her(qapp):
    clock = Clock()
    touch, events = sense(qapp, clock)
    touch.client_press("input", 0, 0)
    clock.now += 0.5
    touch.client_release("input")
    touch.client_press("text", 0, 0)
    clock.now += 3
    touch.client_move("text", MOVE_TOLERANCE_PX + 30, 0)  # 在选字
    touch.client_release("text")
    assert events == []
    assert "text" not in touch.feel.pressing


def test_frame_press_ends_when_the_button_is_let_go(qapp):
    clock = Clock()
    touch, events = sense(qapp, clock)
    touch.frame_press("top_right")
    assert touch.frame_pressed == "top_right"
    clock.now += 2
    touch._check_button()
    assert touch.frame_pressed == "top_right" and events == []
    touch.button["down"] = False
    touch._check_button()
    assert touch.frame_pressed is None
    assert events == [(WINDOW_PRESSED, ("用户按住你的右上角 2 秒，松开了。",))]


def test_dragging_by_the_title_bar_is_not_a_long_press(qapp):
    clock = Clock()
    touch, events = sense(qapp, clock)
    touch.frame_press("title_middle")
    clock.now += 3
    touch.window_moved(200)
    touch.button["down"] = False
    touch._check_button()
    assert events == []
    assert "标题栏中间" in touch.describe_for_model()  # 被拎着走，还是有感觉


def test_switched_off_feels_nothing(qapp):
    clock = Clock()
    touch, events = sense(qapp, clock, enabled=False)
    touch.client_press("text", 0, 0)
    touch.frame_press("left")
    clock.now += 5
    touch.client_release("text")
    assert events == [] and touch.describe_for_model() == "" and touch.frame_pressed is None

    on, _ = sense(qapp, clock)
    on.client_press("text", 0, 0)
    clock.now += 2
    on.set_settings(MotionSection(enabled=False))
    assert not on.feel.active()


def test_pressed_is_a_window_event():
    assert WINDOW_PRESSED in WINDOW_EVENTS


# ---- 在真实窗口和程序里 ----


def test_holding_the_mouse_on_the_window_reaches_her(make_app, tmp_path, monkeypatch):
    app = make_app(make_settings(tmp_path))
    window = app.body.window
    clock = Clock()
    monkeypatch.setattr(window.touch, "_clock", clock)
    window.touch.feel.clock = clock
    seen = []
    app.body.signals.window_event.connect(lambda kind, details: seen.append((kind, details)))
    viewport = window.display.viewport()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    clock.now += 4
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert (WINDOW_PRESSED, ("用户按住你的文字区 4 秒，松开了。",)) in seen

    feel = app.body.describe_feel()
    assert "文字区左上角那块刚被按过" in feel
    turn = app.conversation.begin("scheduled_wake", (), ())
    request = app.context_builder.build(turn, [], build_observation(app.body, app.permissions))
    assert "你身上的感觉" in request.messages[-1].content and "文字区左上角那块刚被按过" in request.messages[-1].content


def test_motion_settings_are_saved_and_apply_at_once(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    assert app.motion_settings.enabled and app.body.window.touch.enabled
    off = app.motion_settings.model_copy(update={"enabled": False, "glide": False})
    assert app.save_motion_settings(off) is None
    saved = json.loads((app.settings.data_dir / "motion.json").read_text(encoding="utf-8"))
    assert saved["settings"] == {"enabled": False, "glide": False}
    assert not app.body.window.touch.enabled
    assert app.body.describe_feel() == ""


def test_a_click_is_not_a_long_press(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    window = app.body.window
    seen = []
    app.body.signals.window_event.connect(lambda kind, details: seen.append(kind))
    viewport = window.display.viewport()
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert WINDOW_PRESSED not in seen


# ---- 甩出去会滑、拖着有分量、拖到一半、发光 ----

from PySide6.QtCore import QRect  # noqa: E402

from ati.body.terminal.gestures import Sample  # noqa: E402
from ati.body.terminal.glow import glow_spots  # noqa: E402
from ati.body.terminal.inertia import (  # noqa: E402
    MIN_GLIDE_SPEED,
    TAU,
    glide_position,
    glide_target,
    lagged,
    release_velocity,
)
from ati.core.events import WINDOW_DRAGGING, WINDOW_MOVED  # noqa: E402


def drag(points, step=0.02, start=10.0, size=(300, 200)):
    return [Sample(start + i * step, x, y, *size) for i, (x, y) in enumerate(points)]


def test_release_velocity_uses_the_last_moment():
    samples = drag([(0, 0), (10, 0), (30, 0), (50, 0), (70, 0)])
    vx, vy = release_velocity(samples, now=samples[-1].t + 0.03)
    assert vx == pytest.approx(875.0) and vy == 0  # 最近 0.12 秒：70 像素 / 0.08 秒
    # 松手前停住了：不滑
    assert release_velocity(samples, now=samples[-1].t + 0.5) == (0.0, 0.0)
    assert release_velocity(samples[:1], now=10.0) == (0.0, 0.0)


def test_glide_target_follows_speed_up_to_the_limit():
    start = QPoint(100, 100)
    assert glide_target(start, (MIN_GLIDE_SPEED / 2, 0), 400, None, (300, 200)) is None
    end = glide_target(start, (1000, 0), 400, None, (300, 200))
    assert end == QPoint(100 + round(1000 * TAU), 100)
    far = glide_target(start, (0, -50000), 400, None, (300, 200))
    assert far == QPoint(100, -300)
    assert glide_target(start, (3000, 0), 0, None, (300, 200)) is None


def test_glide_stays_on_the_screen():
    bounds = QRect(0, 0, 1000, 800)
    end = glide_target(QPoint(600, 100), (5000, 0), 400, bounds, (300, 200))
    assert end == QPoint(700, 100)  # 右边顶到边
    # 已经在外面的，不再往外滑；往里滑可以
    assert glide_target(QPoint(900, 100), (5000, 0), 400, bounds, (300, 200)) is None
    assert glide_target(QPoint(900, 100), (-2000, 0), 400, bounds, (300, 200)) == QPoint(900 - 400, 100)


def test_glide_slows_down():
    start, end = QPoint(0, 0), QPoint(400, 0)
    xs = [glide_position(start, end, t * TAU / 2).x() for t in range(12)]
    steps = [b - a for a, b in zip(xs, xs[1:])]
    assert xs[0] == 0 and xs[-1] == 400
    assert steps[0] > steps[3] > steps[6] >= 0  # 先快后慢


def test_heavy_drag_lags_behind():
    assert lagged(0, 100, 0.0) == 100
    assert lagged(0, 100, 0.35) == 65
    assert lagged(0, 100, 0.8) == 20


def test_fast_release_glides_and_is_not_a_user_move(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path))
    window = app.body.window
    window.move(300, 300)
    app.qt.processEvents() if hasattr(app, "qt") else None
    start = window.frameGeometry().topLeft()
    import time as _time
    now = _time.monotonic()
    width, height = window.width(), window.height()
    window._gesture = [Sample(now - 0.1 + i * 0.02, start.x() - 100 + i * 20, start.y(), width, height) for i in range(6)]
    seen = []
    app.body.signals.window_event.connect(lambda kind, details: seen.append(kind))
    window._on_frame_released("title_middle")
    assert window._gliding
    assert wait_until(lambda: not window._gliding)
    moved = window.frameGeometry().topLeft()
    assert moved.x() > start.x()
    assert "刚被甩出去" in window.touch.describe_for_model()
    assert window._resting.x == window.x()


def test_flinging_again_right_after_a_glide_glides_again(make_app, tmp_path, wait_until):
    """1.14.2，用户：「连续甩动的时候第二次会卡住不滑动了，多次连续甩的时候也要保持每一次都能滑动。」"""
    import time as _time

    app = make_app(make_settings(tmp_path))
    window = app.body.window
    window.move(200, 200)
    glides = 0
    for _ in range(3):
        start = window.frameGeometry().topLeft()
        now = _time.monotonic()
        window._gesture = [Sample(now - 0.1 + i * 0.02, start.x() + i * 20, start.y(), window.width(), window.height())
                           for i in range(6)]
        window._on_frame_released("title_middle")
        assert window._gliding
        assert wait_until(lambda: not window._gliding)
        glides += 1
        # 滑完马上（0.1 秒内）再拖：这一下要记成用户的拖动
        _time.sleep(0.05)
        assert not window._programmatic()
        window._gesture = []
        window.move(window.x() + 5, window.y())
        assert window._gesture, "滑完紧接着的拖动没有记下来"
        window._gesture = []
        window._gesture_timer.stop()
        window.move(200, 200)
        window._resting = window._sample()
    assert glides == 3


def test_glide_can_be_switched_off(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    window = app.body.window
    window.set_motion(MotionSection(glide=False))
    import time as _time
    now = _time.monotonic()
    window._gesture = [Sample(now - 0.1 + i * 0.02, i * 50, 0, window.width(), window.height()) for i in range(6)]
    window._on_frame_released("title_middle")
    assert not window._gliding
    # 拖边框（缩放）也不滑
    window.set_motion(MotionSection())
    window._gesture = [Sample(now - 0.1 + i * 0.02, i * 50, 0, 300 + i, 200) for i in range(6)]
    window._on_frame_released("title_middle")
    assert not window._gliding


def test_mid_drag_wakes_her_once_when_asked(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    window = app.body.window
    seen = []
    app.body.signals.window_event.connect(lambda kind, details: seen.append((kind, details)))
    window._gesture = drag([(0, 0), (50, 0), (90, 20)], step=2.0)
    window._maybe_tell_mid_drag()
    assert seen == []  # 默认关
    window.set_motion(MotionSection(wake_mid_drag=True, mid_drag_seconds=3.0))
    window._maybe_tell_mid_drag()
    window._maybe_tell_mid_drag()
    assert seen == [(WINDOW_DRAGGING, ("用户拖着你的窗口走了 4 秒，还没松手。",))]
    window._finish_gesture()
    assert not window._mid_drag_told


def test_mid_drag_is_not_for_resizing(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    window = app.body.window
    window.set_motion(MotionSection(wake_mid_drag=True))
    seen = []
    app.body.signals.window_event.connect(lambda kind, details: seen.append(kind))
    window._gesture = [Sample(10 + i * 2.0, i * 10, 0, 300 + i * 10, 200) for i in range(3)]
    window._maybe_tell_mid_drag()
    assert WINDOW_DRAGGING not in seen


def test_glow_sits_where_it_was_pressed():
    """1.14.2，用户：「窗口里不管点那个地方都是中心积聚压力，应该点哪里就积在哪里。」"""
    clock = Clock()
    feel = feel_at(clock)
    feel.press("text", at=(0.1, 0.2), place="左上角那块")
    clock.now += 3
    feel.advance()
    [(x, y, value)] = glow_spots(feel, 300, 200)
    assert (x, y) == (30, 40) and 0.5 < value < 1
    feel.release("text")
    feel.press("text", at=(0.9, 0.6))
    clock.now += 1
    feel.advance()
    spots = glow_spots(feel, 300, 200)
    assert len(spots) == 2 and (270, 120) == spots[1][:2]
    # 挨得很近的按压算同一个点
    feel.release("text")
    feel.press("text", at=(0.12, 0.21))
    assert len(feel.spots) == 2
    feel.release("text")
    clock.now += 300
    feel.advance()
    assert glow_spots(feel, 300, 200) == [] and not feel.active()


def test_she_is_told_which_part_of_the_text_area():
    clock = Clock()
    feel = feel_at(clock)
    feel.press("text", at=(0.9, 0.1), place=place_in(0.9, 0.1))
    clock.now += 2
    assert feel.describe_for_model().startswith("文字区右上角那块正被按着")
    assert place_in(0.5, 0.5) == "正中间" and place_in(0.1, 0.5) == "靠左边的地方"
    assert place_in(0.5, 0.9) == "靠下边的地方" and place_in(0.8) == "靠右的地方"


def test_glow_layer_shows_while_pressed_and_can_be_off(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path))
    window = app.body.window
    window.touch.client_press("text", 0, 0, at=(0.3, 0.3))
    window.touch.feel.spots[0].value = 0.6
    window.glow.kick()
    assert window.glow.isVisible()
    window.touch.client_release("text")
    window.set_motion(MotionSection(glow=False))
    assert not window.glow.isVisible()
    window.glow.kick()
    assert not window.glow.isVisible()


def test_motion_page_saves_and_shows_the_feel(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    app.open_settings()
    page = app.motion_page
    assert page is not None and "运动感知" in app.settings_window.page_titles()
    assert page.enabled_box.isChecked() and page.glide_box.isChecked() and page.heavy_box.isChecked()
    assert not page.mid_drag_box.isChecked()
    assert page.feel_label.text() == "现在没什么感觉。"
    app.body.window.touch.feel.shaken(4)
    page.refresh()
    assert "被晃过" in page.feel_label.text()

    page.mid_drag_box.setChecked(True)
    page.weight_box.setValue(0.5)
    page.save()
    saved = json.loads((app.settings.data_dir / "motion.json").read_text(encoding="utf-8"))
    assert saved["settings"] == {"wake_mid_drag": True, "drag_weight": 0.5}
    assert app.body.window.touch.settings.wake_mid_drag

    page.reset()
    assert not page.mid_drag_box.isChecked() and page.weight_box.value() == 0.35
    page.enabled_box.setChecked(False)
    page.save()
    assert page.feel_label.text() == "运动感知关着。" and not app.body.window.glow.enabled
