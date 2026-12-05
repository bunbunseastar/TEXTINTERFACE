"""14 个动作在真实文字窗口上的效果（offscreen 平台，屏幕可用区域 800×800）。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtTest import QTest

from ati.actions import ActionExecutor, PermissionManager, build_default_registry
from ati.actions.handlers import EDGE_MARGIN, clamp, clamp_position, clamp_size, inset, usable_area
from ati.actions.schemas import ObserveBodyData
from ati.body.base import ScreenArea
from ati.body.terminal import TerminalBody
from ati.settings import AppConfig, TypingSection


class Rig:
    """真实的文字窗口 + 动作执行器。"""

    def __init__(self, qapp, wait_until, permissions, *, recoverable=True, chars_per_second=2000) -> None:
        self.qapp = qapp
        self._wait_until = wait_until
        self.body = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=chars_per_second)))
        self.controller = self.body.window_controller
        self.permissions = PermissionManager(permissions)
        self.executor = ActionExecutor(
            build_default_registry(), self.permissions, self.body, window_recoverable=lambda: recoverable
        )
        self.results = []
        self.executor.action_finished.connect(self.results.append)
        self.controller.show()
        qapp.processEvents()

    def run(self, *actions, timeout_ms=5000):
        """执行一批动作并等它们全部有结果，返回这一批的结果。"""
        finished = []
        handler = lambda batch_id, results: finished.append((batch_id, results))  # noqa: E731
        self.executor.batch_finished.connect(handler)
        batch_id = self.executor.submit(list(actions))
        assert self._wait_until(lambda: any(b == batch_id for b, _ in finished), timeout_ms), "动作没有在限定时间内完成"
        self.executor.batch_finished.disconnect(handler)
        return next(results for b, results in finished if b == batch_id)

    def one(self, name, **params):
        [result] = self.run({"action": name, "params": params})
        return result

    @property
    def text(self) -> str:
        return self.body.window.display.plain_text()

    def state(self):
        return self.controller.state()

    def close(self):
        self.executor.shutdown()
        self.body.cancel_output()
        self.body.window.force_close()
        self.body.window.deleteLater()
        self.qapp.processEvents()


@pytest.fixture
def make_rig(qapp, wait_until, make_permissions):
    rigs = []

    def _make(*, recoverable=True, chars_per_second=2000, **permission_options):
        rig = Rig(
            qapp, wait_until, make_permissions(**permission_options),
            recoverable=recoverable, chars_per_second=chars_per_second,
        )
        rigs.append(rig)
        return rig

    yield _make
    for rig in rigs:
        rig.close()


@pytest.fixture
def rig(make_rig):
    return make_rig()


def act(name: str, **params) -> dict:
    return {"action": name, "params": params}


def char_format(rig: Rig, needle: str):
    """显示区里某段文字第一个字符的格式。"""
    position = rig.text.index(needle)
    cursor = QTextCursor(rig.body.window.display.document())
    cursor.setPosition(position + 1)
    return cursor.charFormat()


# ---- 纯计算 ----


def test_clamp():
    assert clamp(5, 0, 10) == 5
    assert clamp(-5, 0, 10) == 0
    assert clamp(50, 0, 10) == 10
    assert clamp(50, 10, 0) == 10  # 范围矛盾时以下限为准


def test_clamp_size():
    assert clamp_size(300, 200, minimum=(240, 140), maximum=(1600, 1200)) == (300, 200)
    assert clamp_size(1, 1, minimum=(240, 140), maximum=(1600, 1200)) == (240, 140)
    assert clamp_size(9000, 9000, minimum=(240, 140), maximum=(1600, 1200)) == (1600, 1200)


AREA = ScreenArea(x=0, y=0, width=1920, height=1040)


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ((100, 100), (100, 100)),
        ((0, 0), (0, 0)),
        ((-50, -50), (0, 0)),
        ((1920, 1040), (1520, 740)),  # 整个窗口都必须留在可用区域内
        ((1521, 741), (1520, 740)),
        ((1520, 740), (1520, 740)),
        ((99999, -99999), (1520, 0)),
    ],
)
def test_clamp_position_keeps_whole_window_on_screen(requested, expected):
    assert clamp_position(*requested, 400, 300, AREA) == expected


def test_inset_keeps_a_margin_on_every_side():
    assert inset(AREA, 3) == ScreenArea(x=3, y=3, width=1914, height=1034)
    assert inset(ScreenArea(x=-1920, y=40, width=1920, height=1000), 3) == ScreenArea(x=-1917, y=43, width=1914, height=994)
    tiny = ScreenArea(x=0, y=0, width=4, height=4)
    assert inset(tiny, 3) == tiny  # 区域太小时不再缩小


def test_clamp_position_on_a_screen_with_negative_origin():
    left_monitor = ScreenArea(x=-1920, y=0, width=1920, height=1040)
    assert clamp_position(-5000, 50, 400, 300, left_monitor) == (-1920, 50)
    assert clamp_position(-100, 50, 400, 300, left_monitor) == (-400, 50)


def test_clamp_position_when_window_is_larger_than_screen():
    small = ScreenArea(x=10, y=20, width=300, height=200)
    assert clamp_position(500, 500, 400, 300, small) == (10, 20)  # 标题栏保持可见


# ---- 文字 ----


def test_type_text_shows_text_and_reports_length(rig):
    result = rig.one("type_text", text="你好，世界 :)", speed=20)
    assert result.ok and result.data == {"characters": 8, "speed": 20.0, "clamped": False}
    assert rig.text == "你好，世界 :)"


def test_type_text_speed_is_respected(make_rig):
    rig = make_rig(max_typing_speed=200)
    result = rig.one("type_text", text="x" * 20, speed=100)  # 20 个字符，每秒 100 个，约 0.2 秒
    assert 120 <= result.duration_ms < 1500


def test_type_text_speed_is_capped_so_it_stays_a_typewriter(make_rig):
    """角色要求的速度太快时按上限输出，结果里如实说明。"""
    rig = make_rig(max_typing_speed=20)
    result = rig.one("type_text", text="一二三四五六", speed=2000)  # 6 个字，按每秒 20 个约 0.3 秒
    assert result.ok and result.data == {"characters": 6, "speed": 20.0, "clamped": True}
    assert result.duration_ms >= 200
    # 不指定速度时用 app.toml 的默认速度，不受这个上限影响
    assert rig.one("type_text", text="默认速度").data == {"characters": 4, "speed": None, "clamped": False}


def test_append_text_appears_at_once(make_rig):
    rig = make_rig(chars_per_second=5)  # 默认速度很慢，append_text 不受影响
    result = rig.one("append_text", text="立即出现的一整段文字，不是逐字输出")
    assert result.ok and result.duration_ms < 300
    assert rig.text == "立即出现的一整段文字，不是逐字输出"


def test_each_output_starts_on_its_own_line(rig):
    rig.run(act("type_text", text="第一段"), act("append_text", text="第二段"), act("type_text", text="第三段"))
    assert rig.text == "第一段\n第二段\n第三段"


def test_clear_text(rig):
    rig.run(act("type_text", text="将被清空"), act("clear_text"))
    assert rig.text == ""
    rig.one("type_text", text="清空之后")
    assert rig.text == "清空之后"


def test_unicode_survives_the_action_path(rig):
    sample = "中文 English :) (｡･ω･｡) ¯\\_(ツ)_/¯ 😀 👨‍👩‍👧"
    rig.one("type_text", text=sample)
    assert rig.text == sample


def test_user_input_is_not_blocked_while_actions_run(make_rig, wait_until):
    rig = make_rig(chars_per_second=20)
    rig.executor.submit([act("type_text", text="一段输出得很慢的文字" * 5), act("wait", seconds=30)])
    assert wait_until(lambda: rig.body.observe().typing)

    rig.body.window.input.setPlainText("用户插话")
    QTest.keyClick(rig.body.window.input, Qt.Key.Key_Return)

    assert "> 用户插话" in rig.text
    assert rig.executor.is_busy


# ---- 字号与颜色 ----


def test_font_size_applies_to_later_text_only(rig):
    rig.run(
        act("type_text", text="原来的字号"),
        act("set_font_size", size=24),
        act("type_text", text="变大之后"),
    )
    assert char_format(rig, "原来的字号").fontPointSize() in (0.0, 11.0)  # 0 表示使用默认字号
    assert char_format(rig, "变大之后").fontPointSize() == 24.0
    assert rig.body.observe().font_size == 24


def test_font_size_is_clamped_to_configured_range(rig):
    large = rig.one("set_font_size", size=400)
    assert large.data == {"size": 72, "requested_size": 400, "clamped": True}
    small = rig.one("set_font_size", size=1)
    assert small.data == {"size": 8, "requested_size": 1, "clamped": True}
    assert rig.body.observe().font_size == 8


def test_font_size_does_not_change_user_or_notice_text(rig):
    rig.one("set_font_size", size=30)
    rig.body.show_notice("程序提示")
    rig.body.window.input.setPlainText("用户输入")
    QTest.keyClick(rig.body.window.input, Qt.Key.Key_Return)

    assert char_format(rig, "程序提示").fontPointSize() in (0.0, 11.0)
    assert char_format(rig, "> 用户输入").fontPointSize() in (0.0, 11.0)


def test_text_color_applies_to_later_text_only(rig):
    rig.run(
        act("type_text", text="原来的颜色"),
        act("set_text_color", color="#E6C07B"),
        act("type_text", text="换色之后"),
    )
    assert char_format(rig, "原来的颜色").foreground().color() == QColor("#b8e6bd")
    assert char_format(rig, "换色之后").foreground().color() == QColor("#e6c07b")
    assert rig.body.observe().text_color == "#e6c07b"


def test_clear_text_keeps_font_and_color(rig):
    rig.run(act("set_font_size", size=20), act("set_text_color", color="#ff8800"), act("clear_text"), act("type_text", text="还在"))
    fmt = char_format(rig, "还在")
    assert fmt.fontPointSize() == 20.0 and fmt.foreground().color() == QColor("#ff8800")


# ---- 窗口大小 ----


def test_resize_window(rig):
    result = rig.one("resize_window", width=480, height=300)
    assert result.data == {"width": 480, "height": 300, "requested_width": 480, "requested_height": 300, "clamped": False}
    assert (rig.state().width, rig.state().height) == (480, 300)


def test_resize_is_clamped_to_minimum(rig):
    result = rig.one("resize_window", width=10, height=10)
    assert (result.data["width"], result.data["height"], result.data["clamped"]) == (240, 140, True)
    assert (rig.state().width, rig.state().height) == (240, 140)


def test_resize_never_exceeds_the_screen(rig):
    result = rig.one("resize_window", width=9000, height=9000)
    state, area = rig.state(), rig.controller.work_area()

    assert result.ok and result.data["clamped"] is True
    # 四条边都与屏幕可用区域的边缘保持一点距离
    assert state.x >= area.x + EDGE_MARGIN and state.y >= area.y + EDGE_MARGIN
    assert state.x + state.frame_width <= area.x + area.width - EDGE_MARGIN
    assert state.y + state.frame_height <= area.y + area.height - EDGE_MARGIN


def test_resize_respects_user_limit(make_rig):
    rig = make_rig(max_window_width=500, max_window_height=400)
    result = rig.one("resize_window", width=700, height=700)
    assert (result.data["width"], result.data["height"]) == (500, 400)


def test_growing_near_the_edge_keeps_window_on_screen(rig):
    rig.one("move_window", x=9999, y=9999)  # 先贴到右下角
    rig.one("resize_window", width=600, height=500)
    state, area = rig.state(), rig.controller.work_area()

    assert (state.width, state.height) == (600, 500)
    assert state.x + state.frame_width <= area.x + area.width
    assert state.y + state.frame_height <= area.y + area.height


def test_resize_works_on_a_maximized_window(rig, qapp):
    rig.body.window.showMaximized()
    qapp.processEvents()
    result = rig.one("resize_window", width=400, height=300)
    assert result.ok and rig.state().maximized is False
    assert (rig.state().width, rig.state().height) == (400, 300)


# ---- 窗口位置 ----


def test_move_window(rig):
    result = rig.one("move_window", x=120, y=90)
    assert result.data == {"x": 120, "y": 90, "requested_x": 120, "requested_y": 90, "clamped": False}
    assert (rig.state().x, rig.state().y) == (120, 90)


@pytest.mark.parametrize("target", [(-500, -500), (99999, 99999), (-99999, 400), (400, 99999), (799, 799)])
def test_move_never_leaves_the_screen(rig, target):
    result = rig.one("move_window", x=target[0], y=target[1])
    state, area = rig.state(), rig.controller.work_area()

    assert result.ok and result.data["clamped"] is True
    assert (result.data["x"], result.data["y"]) == (state.x, state.y)
    assert area.x + EDGE_MARGIN <= state.x
    assert state.x + state.frame_width <= area.x + area.width - EDGE_MARGIN
    assert area.y + EDGE_MARGIN <= state.y
    assert state.y + state.frame_height <= area.y + area.height - EDGE_MARGIN


# ---- 透明度 ----


def test_set_opacity(rig):
    result = rig.one("set_opacity", opacity=0.6)
    assert result.data == {"opacity": 0.6, "requested_opacity": 0.6, "clamped": False}
    assert rig.state().opacity == 0.6


@pytest.mark.parametrize("requested", [0, 0.0, 0.01, 0.1, 0.29])
def test_opacity_never_goes_below_the_minimum(rig, requested):
    result = rig.one("set_opacity", opacity=requested)
    assert result.ok and result.data["clamped"] is True and result.data["opacity"] == 0.3
    assert rig.body.window.windowOpacity() >= 0.3  # 真实值不低于下限


def test_opacity_minimum_is_configurable(make_rig):
    rig = make_rig(min_opacity=0.5)
    assert rig.one("set_opacity", opacity=0.3).data["opacity"] == 0.5
    assert rig.one("set_opacity", opacity=1).data == {"opacity": 1.0, "requested_opacity": 1.0, "clamped": False}


# ---- 最小化与恢复 ----


def test_minimize_and_restore(rig):
    minimized = rig.one("minimize")
    assert minimized.data == {"visible": True, "minimized": True, "changed": True}
    assert rig.state().minimized is True

    again = rig.one("minimize")
    assert again.ok and again.data["changed"] is False

    restored = rig.one("restore")
    assert restored.data == {"visible": True, "minimized": False, "changed": True}
    assert rig.one("restore").data["changed"] is False


def test_restore_keeps_window_size(rig):
    rig.one("resize_window", width=500, height=320)
    rig.run(act("minimize"), act("restore"))
    assert (rig.state().width, rig.state().height) == (500, 320)


# ---- 显示与隐藏 ----


def test_hide_and_show_window(rig):
    hidden = rig.one("hide_window")
    assert hidden.data == {"visible": False, "minimized": False, "changed": True}
    assert rig.state().visible is False and rig.state().hidden_by_user is False

    shown = rig.one("show_window")  # 自己隐藏的窗口可以自己再显示
    assert shown.data["visible"] is True and shown.data["changed"] is True
    assert rig.state().visible is True


def test_hide_and_show_when_nothing_changes(rig):
    assert rig.one("show_window").data["changed"] is False  # 本来就可见
    rig.one("hide_window")
    assert rig.one("hide_window").data["changed"] is False


def test_hide_is_denied_when_user_could_not_get_the_window_back(make_rig):
    rig = make_rig(recoverable=False)  # 没有托盘图标
    result = rig.one("hide_window")
    assert (result.status, result.code) == ("denied", "no_way_back")
    assert rig.state().visible is True


def test_window_closed_by_user_cannot_be_reopened_by_actions(rig, qapp):
    rig.body.window.close_to_tray = True
    rig.body.window.close()  # 用户点了关闭按钮
    qapp.processEvents()
    assert rig.state().visible is False and rig.state().hidden_by_user is True

    results = rig.run(act("show_window"), act("restore"), act("minimize"), act("move_window", x=50, y=50), act("show_window"))

    assert (results[0].status, results[0].code) == ("denied", "user_closed_window")
    assert (results[4].status, results[4].code) == ("denied", "user_closed_window")
    assert results[1].data["changed"] is False and results[2].data["changed"] is False
    assert rig.state().visible is False and rig.state().minimized is False

    rig.controller.show()  # 只有用户自己可以重新打开
    assert rig.state().visible is True and rig.state().hidden_by_user is False


def test_user_can_allow_reappearing(make_rig, qapp):
    rig = make_rig(allow_reappear_after_user_close=True)
    rig.body.window.close_to_tray = True
    rig.body.window.close()
    qapp.processEvents()

    result = rig.one("show_window")

    assert result.ok and rig.state().visible is True
    assert rig.state().hidden_by_user is False


def test_typing_continues_while_hidden(rig):
    results = rig.run(act("hide_window"), act("type_text", text="隐藏时写下的文字"), act("show_window"))
    assert [result.ok for result in results] == [True, True, True]
    assert rig.text == "隐藏时写下的文字"


# ---- 观察 ----


def test_observe_body_reports_the_real_state(rig):
    rig.run(
        act("resize_window", width=420, height=260), act("move_window", x=60, y=70),
        act("set_font_size", size=18), act("set_text_color", color="#abcdef"), act("set_opacity", opacity=0.8),
    )
    result = rig.one("observe_body")
    data = ObserveBodyData.model_validate(result.data)

    assert data.body == rig.body.observe()
    window = data.body.window
    assert (window.x, window.y, window.width, window.height) == (60, 70, 420, 260)
    assert (data.body.font_size, data.body.text_color, window.opacity) == (18, "#abcdef", 0.8)
    assert window.visible is True and window.hidden_by_user is False
    assert data.screen == usable_area(rig.controller)
    assert (data.screen.x, data.screen.y, data.screen.width, data.screen.height) == (3, 3, 794, 794)
    assert (data.limits.min_width, data.limits.min_height) == (240, 140)
    assert data.limits.max_width <= 794 and data.limits.min_opacity == 0.3
    assert (data.limits.min_font_size, data.limits.max_font_size) == (8, 72)


def test_observed_limits_are_exactly_what_actions_allow(rig):
    """observe_body 报告的范围就是动作实际允许的范围：照着做不会被调整。"""
    data = ObserveBodyData.model_validate(rig.one("observe_body").data)

    resized = rig.one("resize_window", width=data.limits.max_width, height=data.limits.max_height)
    assert resized.data["clamped"] is False
    moved = rig.one("move_window", x=data.screen.x, y=data.screen.y)
    assert moved.data["clamped"] is False
    assert rig.one("set_opacity", opacity=data.limits.min_opacity).data["clamped"] is False
    assert rig.one("set_font_size", size=data.limits.max_font_size).data["clamped"] is False


def test_observe_body_changes_nothing(rig):
    before = rig.body.observe()
    rig.one("observe_body")
    assert rig.body.observe() == before and rig.text == ""


# ---- 暂停与取消 ----


def test_pause_stops_typing_midway(make_rig, wait_until, qapp):
    rig = make_rig(chars_per_second=20)
    text = "这段文字会在输出到一半的时候被暂停打断，后面的字不应该再出现。"
    rig.executor.submit([act("type_text", text=text), act("resize_window", width=600, height=400)])
    assert wait_until(lambda: len(rig.text) >= 3)

    rig.body.set_paused(True)

    assert [result.code for result in rig.results] == ["cancelled_by_pause"] * 2
    shown = rig.text
    assert 0 < len(shown) < len(text) and text.startswith(shown)
    assert rig.body.observe().pending_outputs == 0

    rig.body.set_paused(False)
    QTest.qWait(200)
    assert rig.text == shown, "取消暂停后，被取消的文字不应继续输出"
    assert rig.state().width != 600


def test_cancel_stops_typing_midway(make_rig, wait_until):
    rig = make_rig(chars_per_second=20)
    rig.executor.submit([act("type_text", text="取消之后剩下的字不再出现" * 4)])
    assert wait_until(lambda: len(rig.text) >= 3)

    assert rig.executor.cancel_all() == 1
    shown = rig.text
    QTest.qWait(200)

    assert rig.text == shown and rig.body.observe().typing is False
    assert rig.one("type_text", text="之后的动作照常执行", speed=2000).ok


# ---- 平滑的移动和缩放 ----


def test_resize_and_move_are_animated(rig, qapp, wait_until):
    """窗口不是一下子跳过去，而是在 animation_ms 里逐渐变化；动画结束后动作才算完成。"""
    assert rig.controller.animation_ms > 0
    start = rig.state()
    seen_sizes = set()
    batch_id = rig.executor.submit([act("resize_window", width=start.width + 200, height=start.height + 100)])
    finished = []
    rig.executor.batch_finished.connect(lambda b, results: finished.append(results))
    while not finished:
        qapp.processEvents()
        seen_sizes.add((rig.state().width, rig.state().height))
        wait_until(lambda: False, timeout_ms=5)
    [result] = finished[0]
    assert result.ok and result.duration_ms >= rig.controller.animation_ms * 0.8
    assert (rig.state().width, rig.state().height) == (start.width + 200, start.height + 100)
    # 中间经过了既不是起点也不是终点的大小
    assert any(size not in {(start.width, start.height), (start.width + 200, start.height + 100)} for size in seen_sizes)
    assert batch_id == 1

    result = rig.one("move_window", x=start.x + 50, y=start.y + 40)
    assert result.ok and result.duration_ms >= rig.controller.animation_ms * 0.8
    assert (rig.state().x, rig.state().y) == (start.x + 50, start.y + 40)


def test_cancel_stops_the_animation_where_it_is(rig, qapp, wait_until):
    start = rig.state()
    target = (start.width + 300, start.height + 200)
    rig.executor.submit([act("resize_window", width=target[0], height=target[1])])
    assert wait_until(lambda: (rig.state().width, rig.state().height) != (start.width, start.height), timeout_ms=2000)
    rig.executor.cancel_all()
    stopped = (rig.state().width, rig.state().height)
    assert stopped != target
    for _ in range(30):
        qapp.processEvents()
        wait_until(lambda: False, timeout_ms=10)
    assert (rig.state().width, rig.state().height) == stopped  # 取消之后不再继续变化


def test_animation_is_not_reported_as_a_user_window_event(rig, qapp, wait_until):
    events = []
    rig.body.signals.window_event.connect(lambda kind, details: events.append(kind))
    start = rig.state()
    assert rig.one("resize_window", width=start.width + 120, height=start.height + 60).ok
    for _ in range(100):  # 超过「拖动停下来」的等待时间
        qapp.processEvents()
        wait_until(lambda: False, timeout_ms=10)
    assert events == []


def test_animation_can_be_turned_off(qapp, wait_until, make_permissions):
    from ati.settings import WindowSection

    body = TerminalBody(AppConfig(window=WindowSection(animation_ms=0)))
    body.window_controller.show()
    qapp.processEvents()
    try:
        done = []
        body.window_controller.animate_geometry(30, 40, 500, 300, lambda: done.append(True))
        state = body.window_controller.state()
        assert done == [True] and (state.width, state.height) == (500, 300)
    finally:
        body.window.force_close()
        body.window.deleteLater()
