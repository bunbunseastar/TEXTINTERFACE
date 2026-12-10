"""两个角色的窗口碰来碰去（P26，1.28.0）：撞、挤（挤到屏幕边上挤小）、贴上一起动、分开、拉拽，
被躲开以后再追（最多几次）、每分钟上限、用户拖着时碰不了。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。人设是临时目录里的两个测试人设。
"""
from __future__ import annotations

import re

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.body.base import ScreenArea, WindowController, WindowState
from ati.core.capabilities import CapabilityManager, capabilities_up_to
from ati.core.events import HOUSEMATE_SPOKE, HOUSEMATE_TOUCHED, Event
from ati.housemate import (
    CODE_CHASE_LIMIT,
    CODE_DRAG_INTERVAL,
    CODE_OTHER_UNAVAILABLE,
    CODE_TOUCH_LIMIT,
    CODE_USER_HOLDING,
    HousemateSettings,
    HousemateStore,
    Resident,
    Room,
)
from ati.window_touch import (
    BUMP_WINDOW,
    CODE_STUCK,
    DRAG_OTHER_WINDOW,
    SQUEEZE_WINDOW,
    STICK_TO_WINDOW,
    TOUCH_ACTIONS,
    UNSTICK_WINDOW,
    Rect,
    contact,
    direction,
    gap_between,
    keep_inside,
    push,
)
from test_app_smoke import send, settled
from test_companion import make_main, two_settings  # noqa: F401 - pytest 的 fixture
from test_housemate import WITH_TALK, _fast

#: 测试里 permissions.toml 允许 talk_to 和碰窗口的五个动作（和程序自带的 config/permissions.toml 一样）
WITH_TOUCH = WITH_TALK.model_copy(update={"actions": {**WITH_TALK.actions, **{name: True for name in TOUCH_ACTIONS}}})

AREA = ScreenArea(x=0, y=0, width=1000, height=800)

# ---- 纯计算 ----


def test_direction_and_contact():
    me, other = Rect(100, 100, 200, 150), Rect(600, 120, 200, 150)
    assert direction(me, other) == ("x", 1)
    assert direction(other, me) == ("x", -1)
    assert direction(Rect(100, 100, 200, 150), Rect(120, 500, 200, 150)) == ("y", 1)
    # 撞过去：边对边挨着
    reach = contact(me, other, "x", 1)
    assert (reach.x + reach.w, reach.y) == (600, 100) and gap_between(reach, other) == 0
    # 上下错开的：挪过来一点，保证有一段边对着
    far = contact(Rect(100, 600, 200, 150), Rect(600, 0, 200, 150), "x", 1)
    assert far.y <= 150 - 60 and gap_between(far, Rect(600, 0, 200, 150)) == 0
    assert gap_between(Rect(0, 0, 100, 100), Rect(130, 0, 100, 100)) == 30
    assert keep_inside(Rect(950, -20, 200, 150), AREA) == Rect(800, 0, 200, 150)


def test_push_stops_at_the_edge_or_squeezes_her_smaller():
    other = Rect(700, 100, 250, 200)
    # 撞：推到屏幕边上就停
    pushed, moved, shrunk = push(other, "x", 1, 140, AREA)
    assert (pushed.x, moved, shrunk) == (750, 50, 0) and pushed.w == 250
    # 挤：到了边上剩下的把窗口挤小（右边贴着屏幕边不动）
    pushed, moved, shrunk = push(other, "x", 1, 140, AREA, minimum=(100, 100))
    assert (moved, shrunk) == (50, 90) and pushed.w == 160 and pushed.x + pushed.w == 1000
    # 不小于最小尺寸
    pushed, moved, shrunk = push(Rect(800, 100, 200, 200), "x", 1, 500, AREA, minimum=(150, 100))
    assert (moved, shrunk, pushed.w, pushed.x) == (0, 50, 150, 850)
    # 往左、往上：左（上）边贴着屏幕边，右（下）边往里缩
    pushed, moved, shrunk = push(Rect(30, 100, 200, 200), "x", -1, 100, AREA, minimum=(100, 100))
    assert (pushed.x, moved, shrunk, pushed.w) == (0, 30, 70, 130)
    pushed, moved, shrunk = push(Rect(100, 650, 200, 150), "y", 1, 50, AREA, minimum=(100, 100))
    assert (moved, shrunk, pushed.h, pushed.y + pushed.h) == (0, 50, 100, 800)


# ---- 房间：碰的规矩（假的窗口，不用程序）----


class FakeController(WindowController):
    """只记位置的假窗口。"""

    def __init__(self, x: int, y: int, w: int = 300, h: int = 200) -> None:
        self.x, self.y, self.w, self.h = x, y, w, h
        self.visible, self.minimized, self.maximized, self.moving = True, False, False, False

    def state(self) -> WindowState:
        return WindowState(
            x=self.x, y=self.y, width=self.w, height=self.h, frame_width=self.w, frame_height=self.h,
            visible=self.visible, minimized=self.minimized, maximized=self.maximized, always_on_top=False,
            opacity=1.0, hidden_by_user=False,
        )

    def move(self, x: int, y: int) -> None:
        self.x, self.y = int(x), int(y)

    def resize(self, width: int, height: int) -> None:
        self.w, self.h = int(width), int(height)

    def user_is_moving(self) -> bool:
        return self.moving

    def work_area(self, x=None, y=None) -> ScreenArea:
        return ScreenArea(x=0, y=0, width=1600, height=900)

    def minimum_size(self) -> tuple[int, int]:
        return 120, 80

    # 用不到的
    def show(self): ...
    def show_passive(self): ...
    def hide(self): ...
    def minimize(self): ...
    def restore(self): ...
    def restore_passive(self): ...
    def set_always_on_top(self, enabled): ...
    def last_user_pin(self): return None
    def pin_reversals(self): return []
    def set_always_on_top_by_her(self, enabled): ...
    def bring_to_front(self): ...
    def set_opacity(self, opacity): ...
    def hide_reversals(self): return []


class Housemate:
    def __init__(self, name: str, controller: FakeController) -> None:
        self.name = name
        self.controller = controller
        self.delivered: list[tuple[Event, bool]] = []
        self.paused = False
        self.is_asleep = False

    def resident(self) -> Resident:
        return Resident(
            name=lambda: self.name, user_name=lambda: "测试员",
            deliver=lambda event, wake: self.delivered.append((event, wake)),
            asleep=lambda: self.is_asleep, wake_block=lambda: None, wake_up=lambda cause: None,
            window=lambda: self.controller,
            touch_block=lambda: "用户给她按了暂停" if self.paused else None,
        )


@pytest.fixture
def pair(tmp_path):
    def _pair(**settings) -> tuple[Room, Housemate, Housemate, list[float]]:
        now = [1_000_000.0]
        store = HousemateStore(tmp_path)
        if settings:
            store.save(HousemateSettings(**settings))
        room = Room(store, clock=lambda: now[0])
        a, b = Housemate("甲甲", FakeController(100, 100)), Housemate("乙乙", FakeController(800, 100))
        room.join("alpha", a.resident())
        room.join("beta", b.resident())
        return room, a, b, now

    return _pair


def test_touch_defaults():
    settings = HousemateSettings()
    assert (settings.touches_per_minute, settings.bump_px, settings.squeeze_px) == (4, 80, 120)
    assert (settings.drag_px, settings.drag_interval_seconds, settings.chases) == (200, 30, 3)


def test_touch_rules(pair):
    room, a, b, now = pair()
    for _ in range(4):
        assert room.begin_touch("alpha", BUMP_WINDOW) is None
    code, message = room.begin_touch("alpha", BUMP_WINDOW)
    assert code == CODE_TOUCH_LIMIT and "4 次" in message
    assert room.begin_touch("beta", BUMP_WINDOW) is None  # 每人各算各的
    now[0] += 61
    assert room.begin_touch("alpha", SQUEEZE_WINDOW) is None
    # 对方被暂停、收起来了、最大化着；用户正拖着任何一个
    b.paused = True
    assert room.begin_touch("alpha", BUMP_WINDOW)[0] == CODE_OTHER_UNAVAILABLE
    b.paused = False
    b.controller.minimized = True
    assert "收起来" in room.begin_touch("alpha", BUMP_WINDOW)[1]
    b.controller.minimized = False
    a.controller.moving = True
    assert room.begin_touch("alpha", BUMP_WINDOW)[0] == CODE_USER_HOLDING
    a.controller.moving = False
    b.controller.moving = True
    assert room.begin_touch("alpha", BUMP_WINDOW)[0] == CODE_USER_HOLDING
    b.controller.moving = False
    # 拉拽：两次之间至少隔 30 秒
    now[0] += 61
    assert room.begin_touch("alpha", DRAG_OTHER_WINDOW) is None
    now[0] += 10
    code, message = room.begin_touch("alpha", DRAG_OTHER_WINDOW)
    assert code == CODE_DRAG_INTERVAL and "20 秒" in message
    now[0] += 21
    assert room.begin_touch("alpha", DRAG_OTHER_WINDOW) is None
    # 用户设成 0：不让碰
    room.apply(HousemateSettings(touches_per_minute=0))
    assert room.begin_touch("beta", STICK_TO_WINDOW)[0] == CODE_TOUCH_LIMIT


def test_touch_counts_like_talking_and_wakes_her(pair):
    room, a, b, now = pair(rounds_per_chat=1)
    note = room.touched("alpha", "甲甲撞了你一下。", turn=3, contact_kind=BUMP_WINDOW)
    # 同一轮里又说话：还是一次，等这一轮做完一起知道
    assert room.talk("alpha", "[测试] 哈", turn=3) == note and "做完她才知道" in note
    assert b.delivered == []
    room.finish_turn("alpha", 3)
    [(event, wake)] = b.delivered
    assert event.type == HOUSEMATE_SPOKE and wake and "甲甲撞了你一下。" in event.details
    assert event.heard == ("甲甲对你说：[测试] 哈",)
    assert room._segment == 1
    # 只碰不说：「被碰了」
    room.touched("beta", "乙乙挤了你一下。", contact_kind=SQUEEZE_WINDOW)
    event, wake = a.delivered[-1]
    assert event.type == HOUSEMATE_TOUCHED and event.details == ("乙乙挤了你一下。",) and wake
    # 一段的来回满了：碰了她也知道，但不马上醒
    room.touched("alpha", "甲甲又撞了你一下。", contact_kind=BUMP_WINDOW)
    assert b.delivered[-1][1] is False


def test_dodging_and_chasing_up_to_three_times(pair):
    room, a, b, now = pair(rounds_per_chat=50)
    # 甲甲撞过去：两个窗口挨着
    a.controller.move(500, 100)
    b.controller.move(800, 100)
    assert room.begin_touch("alpha", BUMP_WINDOW) is None
    room.touched("alpha", "甲甲撞了你一下。", contact_kind=BUMP_WINDOW)
    # 乙乙这一轮没躲：不告诉甲甲
    room.finish_turn("beta", 1)
    assert not any(event.type == HOUSEMATE_TOUCHED for event, _ in a.delivered)
    for attempt in range(1, 4):
        now[0] += 61
        room.touched("alpha", "甲甲又撞了你一下。", contact_kind=BUMP_WINDOW)
        b.controller.move(b.controller.x + 300, 100)  # 乙乙躲开
        room.finish_turn("beta", attempt + 1)
        event, wake = a.delivered[-1]
        assert event.type == HOUSEMATE_TOUCHED and "躲开了你" in event.details[0]
        left = 3 - (attempt - 1)
        assert f"还可以再追她 {left} 次" in event.details[0] and wake
        assert room.begin_touch("alpha", STICK_TO_WINDOW) is None  # 追过去（第 attempt 次）
        b.controller.move(800, 100)
        a.controller.move(500, 100)
    # 第三次追过去又被躲开：这一段不能再追了，也不为此叫醒她
    room.touched("alpha", "甲甲贴了过来。", contact_kind=STICK_TO_WINDOW)
    b.controller.move(1200, 500)
    room.finish_turn("beta", 9)
    event, wake = a.delivered[-1]
    assert "不能再追她了" in event.details[0] and not wake
    now[0] += 61
    code, message = room.begin_touch("alpha", BUMP_WINDOW)
    assert code == CODE_CHASE_LIMIT and "3 次" in message
    # 拉拽不算「追」；用户说话（新的一段）以后又可以了
    assert room.begin_touch("alpha", DRAG_OTHER_WINDOW) is None
    room.new_segment("用户说话了")
    assert room.begin_touch("alpha", BUMP_WINDOW) is None


def test_chase_ends_when_she_puts_her_window_away(pair):
    room, a, b, now = pair()
    room.touched("alpha", "甲甲撞了你一下。", contact_kind=BUMP_WINDOW)
    b.controller.move(1300, 600)
    room.finish_turn("beta", 1)
    b.controller.minimized = True
    assert room.begin_touch("alpha", BUMP_WINDOW)[0] == CODE_OTHER_UNAVAILABLE
    assert room._chase is None


def test_stuck_windows_move_together_and_come_apart(pair, wait_until, qapp):
    room, a, b, now = pair()
    a.controller.move(500, 100)
    b.controller.move(800, 100)
    room.stick("alpha")
    assert room.is_stuck("alpha") and room.is_stuck("beta")
    qapp.processEvents()
    # 甲甲挪了（自己挪、抖）：乙乙跟着
    a.controller.move(450, 150)
    assert wait_until(lambda: (b.controller.x, b.controller.y) == (750, 150), timeout_ms=1000)
    # 乙乙被拉着挪：甲甲跟着
    b.controller.move(760, 170)
    assert wait_until(lambda: (a.controller.x, a.controller.y) == (460, 170), timeout_ms=1000)
    # 跟着挪不出屏幕（假屏幕 1600 宽，离边留 3 像素）
    a.controller.move(1100, 170)
    assert wait_until(lambda: b.controller.x == 1297, timeout_ms=1000)
    # 用户拖开其中一个：分开，两人都知道（不为此醒来）
    b.controller.moving = True
    assert wait_until(lambda: room.stuck is None, timeout_ms=1000)
    assert "用户把你们的窗口拖开了" in a.delivered[-1][0].details[0] and a.delivered[-1][1] is False
    assert "用户把你们的窗口拖开了" in b.delivered[-1][0].details[0]
    b.controller.moving = False
    # 她自己分开：对方知道；她正被追着时算躲开了
    room.stick("alpha")
    room.touched("alpha", "甲甲贴了过来。", contact_kind=STICK_TO_WINDOW)
    assert room.begin_touch("alpha", BUMP_WINDOW)[0] == CODE_STUCK
    assert room.unstick("beta") == "你们分开了" and room.stuck is None
    assert "乙乙和你分开了" in a.delivered[-2][0].details[0]
    assert "躲开了你" in a.delivered[-1][0].details[0]
    # 谁把窗口收起来了：也分开
    room.stick("alpha")
    a.controller.minimized = True
    assert wait_until(lambda: room.stuck is None, timeout_ms=1000)


# ---- 在程序里 ----


def _two(make_main, settings, **housemate):
    main = make_main(settings)
    main.companions.room.apply(HousemateSettings(overhear_wake=False, **housemate))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    return main, beta


def _place(app, x: int, y: int, w: int = 300, h: int = 200) -> None:
    window = app.body.window
    window.show()
    controller = app.body.window_controller
    controller.resize(w, h)
    controller.move(x, y)


def test_single_character_sees_no_touch_actions(make_main, two_settings):  # noqa: F811
    main = make_main(two_settings(permissions=WITH_TOUCH))
    enabled = main.context_builder.enabled_actions()
    assert not set(TOUCH_ACTIONS) & set(enabled)


def test_bump_pushes_her_and_she_knows(make_main, two_settings, wait_until, qapp):  # noqa: F811
    main, beta = _two(make_main, _fast(two_settings(permissions=WITH_TOUCH)))
    enabled = main.context_builder.enabled_actions()
    assert {BUMP_WINDOW, SQUEEZE_WINDOW, STICK_TO_WINDOW, UNSTICK_WINDOW} <= set(enabled)
    assert DRAG_OTHER_WINDOW not in enabled  # 拉拽默认不开放
    _place(main, 20, 80, 250)
    _place(beta, 300, 90)
    qapp.processEvents()
    before = beta.body.window_controller.state()
    main_provider = ScriptedProvider(decision(act(BUMP_WINDOW, force="hard")))
    main.runner.set_provider(main_provider)
    beta_provider = ScriptedProvider(decision(say("[测试] 哎")))
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 去撞她")
    assert wait_until(lambda: len(beta_provider.requests) == 1 and settled(main) and settled(beta), timeout_ms=10000)
    after = beta.body.window_controller.state()
    mine = main.body.window_controller.state()
    assert after.x == before.x + 140 and after.y == before.y  # 重：80 × 1.75
    assert mine.x + mine.frame_width < after.x  # 撞上以后弹回来一点
    text = "\n".join(message.content for message in beta_provider.requests[0].messages)
    assert "甲甲用她的窗口从你的左边撞了你一下（力道不小），你的窗口被推开了 140 像素。" in text
    assert main.room._segment == 1
    # 她看得到对方的窗口在哪
    main_text = "\n".join(message.content for message in main_provider.requests[0].messages)
    assert re.search(r"她的窗口在你的右边，隔着 \d+ 像素", main_text)


def test_she_dodges_and_gets_chased_in_the_program(make_main, two_settings, wait_until, qapp):  # noqa: F811
    # 实际运行时发现：撞完对方躲开了，撞的那个没被告知（动作里记的碰法名字和房间认的对不上）
    main, beta = _two(make_main, _fast(two_settings(permissions=WITH_TOUCH)), rounds_per_chat=50)
    _place(main, 20, 80, 250)
    _place(beta, 300, 90)
    qapp.processEvents()
    main_provider = ScriptedProvider(decision(act(BUMP_WINDOW)), decision(act(STICK_TO_WINDOW)))
    main.runner.set_provider(main_provider)
    beta_provider = ScriptedProvider(decision(act("move_window", x=480, y=500)), decision(say("[测试] 好吧")))
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 去撞她")
    assert wait_until(lambda: len(beta_provider.requests) == 2 and main.room.stuck is not None
                      and settled(main) and settled(beta), timeout_ms=15000)
    text = "\n".join(message.content for message in main_provider.requests[1].messages)
    assert "乙乙躲开了你。你这一段还可以再追她 3 次。" in text
    assert main.room._chase["chases"] == 1


def test_squeeze_at_the_edge_makes_her_smaller(make_main, two_settings, wait_until, qapp, monkeypatch):  # noqa: F811
    import ati.window_touch as touch

    monkeypatch.setattr(touch, "SQUEEZE_MS", 200)
    main, beta = _two(make_main, _fast(two_settings(permissions=WITH_TOUCH)), squeeze_px=150)
    area = beta.body.window_controller.work_area()
    _place(main, area.x + 40, area.y + 60)
    _place(beta, area.x + area.width - 360, area.y + 60, 320, 220)
    qapp.processEvents()
    before = beta.body.window_controller.state()
    main.runner.set_provider(ScriptedProvider(decision(act(SQUEEZE_WINDOW))))
    beta_provider = ScriptedProvider(decision(say("[测试] 挤什么")))
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 去挤她")
    assert wait_until(lambda: len(beta_provider.requests) == 1 and settled(main) and settled(beta), timeout_ms=10000)
    after = beta.body.window_controller.state()
    assert after.width < before.width and after.width >= beta.body.window_controller.minimum_size()[0]
    assert after.x + after.frame_width <= area.x + area.width
    text = "\n".join(message.content for message in beta_provider.requests[0].messages)
    assert "窗口被挤小了" in text


def test_stuck_in_the_program_and_drag_needs_its_own_level(make_main, two_settings, wait_until, qapp, tmp_path):  # noqa: F811
    main, beta = _two(make_main, _fast(two_settings(permissions=WITH_TOUCH)), rounds_per_chat=50)
    _place(main, 20, 80, 250)
    _place(beta, 300, 90)
    qapp.processEvents()
    main_provider = ScriptedProvider(decision(act(STICK_TO_WINDOW)), decision(act("wiggle", kind="jump", times=1)),
                                     decision(act(DRAG_OTHER_WINDOW, dy=500)))
    main.runner.set_provider(main_provider)
    beta.runner.set_provider(ScriptedProvider(*(decision(say("[测试] 嗯")) for _ in range(5))))
    send(main, "[测试] 贴过去")
    assert wait_until(lambda: main.room.stuck is not None and settled(main) and settled(beta), timeout_ms=10000)
    mine, theirs = main.body.window_controller.state(), beta.body.window_controller.state()
    assert mine.x + mine.frame_width == theirs.x
    # 贴着时她挪（抖）：对方跟着；最后回到原处，还挨着
    send(main, "[测试] 跳一下")
    assert wait_until(lambda: len(main_provider.requests) == 2 and settled(main), timeout_ms=10000)
    for _ in range(20):
        qapp.processEvents()
    mine, theirs = main.body.window_controller.state(), beta.body.window_controller.state()
    assert mine.x + mine.frame_width == theirs.x and mine.y + 10 == theirs.y
    # 拉拽：调到 L7 也没有，要单独勾上
    assert main.capabilities.set_level("L7") is not None
    assert DRAG_OTHER_WINDOW not in main.context_builder.enabled_actions()
    main.capabilities.set_granted(DRAG_OTHER_WINDOW, True)
    assert DRAG_OTHER_WINDOW in main.context_builder.enabled_actions()
    before = beta.body.window_controller.state()
    send(main, "[测试] 拉她")
    assert wait_until(lambda: len(main_provider.requests) == 3 and settled(main), timeout_ms=10000)
    after = beta.body.window_controller.state()
    assert (after.x, after.y - before.y) == (before.x, 200)  # 一次最多 200 像素
    for _ in range(20):
        qapp.processEvents()
    mine = main.body.window_controller.state()
    assert mine.y + 10 == after.y  # 贴着：她跟着被拉过去


def test_new_touch_capabilities_come_with_level_three(tmp_path):
    # 1.27.0 保存的文件（L3 都开放了）：撞、挤、贴上、分开一起开放；拉拽不开
    import json

    granted = [name for name in capabilities_up_to("L5") if name not in TOUCH_ACTIONS]
    seen = [name for name in capabilities_up_to("L7") if name not in TOUCH_ACTIONS]
    (tmp_path / "capabilities.json").write_text(json.dumps({"granted": granted, "seen": seen}), encoding="utf-8")
    manager = CapabilityManager(tmp_path)
    assert all(manager.is_granted(name) for name in TOUCH_ACTIONS if name != DRAG_OTHER_WINDOW)
    assert not manager.is_granted(DRAG_OTHER_WINDOW)
