"""两个角色的窗口碰来碰去（P26，1.28.0）：撞、挤、贴上、分开、拉拽对方的窗口。

她只用这里登记的动作碰对方的窗口；对方的窗口由程序照着规则推开（不出屏幕、不小于最小尺寸）。
被碰的那个通过房间（ati.housemate.Room）知道这件事，自己决定躲开、推回去还是不理。

- 撞、挤、贴上、分开：能力等级 L3「窗口身体」里的；拉拽对方的窗口：单独一级（L8），默认不开放。
- 每分钟碰几次、一段几个来回、你正拖着窗口、对方被暂停或收起来了，都由房间先查。
- 两个窗口贴在一起时（Stuck），一个动另一个跟着动；用户拖开其中一个、或者谁收起窗口，就分开。
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import Field
from PySide6.QtCore import QObject, QTimer

from ati.actions.executor import ActionContext, ActionRejected, Completion
from ati.actions.handlers import clamp, usable_area
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import CODE_CANCELLED_BY_USER, ActionData, ActionParams, NoParams
from ati.body.base import ScreenArea, WindowController, WindowState

if TYPE_CHECKING:
    from ati.housemate import Room

log = logging.getLogger("ati.window_touch")

BUMP_WINDOW = "bump_window"
SQUEEZE_WINDOW = "squeeze_window"
STICK_TO_WINDOW = "stick_to_window"
UNSTICK_WINDOW = "unstick_window"
DRAG_OTHER_WINDOW = "drag_other_window"
#: 碰对方窗口的动作（只有另一个角色在时才给她看到）
TOUCH_ACTIONS = (BUMP_WINDOW, SQUEEZE_WINDOW, STICK_TO_WINDOW, UNSTICK_WINDOW, DRAG_OTHER_WINDOW)

#: 撞的力道：相对「中」推开的距离
FORCE_SHARE = {"light": 0.5, "medium": 1.0, "hard": 1.75}
FORCE_NAMES = {"light": "轻轻地", "medium": "", "hard": "力道不小"}
#: 撞上以后自己弹回来多少像素
BOUNCE_PX = 16
#: 分开时自己往外挪多少像素
APART_PX = 24
#: 贴上时两个窗口至少有多长一段边对着
OVERLAP_PX = 60
#: 动画时长（毫秒）
APPROACH_MS = 280
PUSH_MS = 200
SQUEEZE_MS = 1500
STICK_MS = 380
APART_MS = 200
DRAG_MS = 500
#: 动画每一步隔多少毫秒；贴着时多久看一次两个窗口
FRAME_MS = 16

CODE_NO_HOUSEMATE = "no_housemate"
CODE_WINDOW_NOT_SHOWN = "window_not_shown"
CODE_MAXIMIZED = "maximized"
CODE_STUCK = "stuck_together"


# ---- 纯计算：位置 ----


@dataclass(frozen=True)
class Rect:
    """整个窗口（含标题栏和边框）在屏幕上的位置和大小。"""

    x: int
    y: int
    w: int
    h: int

    @staticmethod
    def of(state: WindowState) -> Rect:
        return Rect(state.x, state.y, state.frame_width, state.frame_height)

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.w / 2, self.y + self.h / 2

    def moved(self, dx: int, dy: int) -> Rect:
        return Rect(self.x + dx, self.y + dy, self.w, self.h)


def direction(me: Rect, other: Rect) -> tuple[str, int]:
    """她朝对方去的方向：("x" 或 "y", +1 或 -1)。按两个窗口中心的连线，哪个方向隔得远（按窗口大小折算）就走哪个。"""
    (mx, my), (ox, oy) = me.center, other.center
    dx, dy = ox - mx, oy - my
    if abs(dx) / max(1, me.w + other.w) >= abs(dy) / max(1, me.h + other.h):
        return "x", 1 if dx >= 0 else -1
    return "y", 1 if dy >= 0 else -1


def contact(me: Rect, other: Rect, axis: str, sign: int) -> Rect:
    """她贴到对方那一边时的位置：边对边挨着，并且至少有一段边对着（错开的就挪过来一点）。"""
    if axis == "x":
        x = other.x - me.w if sign > 0 else other.x + other.w
        overlap = min(OVERLAP_PX, me.h, other.h)
        y = clamp(me.y, other.y - me.h + overlap, other.y + other.h - overlap)
        return Rect(x, y, me.w, me.h)
    y = other.y - me.h if sign > 0 else other.y + other.h
    overlap = min(OVERLAP_PX, me.w, other.w)
    x = clamp(me.x, other.x - me.w + overlap, other.x + other.w - overlap)
    return Rect(x, y, me.w, me.h)


def keep_inside(rect: Rect, area: ScreenArea) -> Rect:
    """整个窗口留在屏幕可用区域里。"""
    x = clamp(rect.x, area.x, area.x + area.width - rect.w)
    y = clamp(rect.y, area.y, area.y + area.height - rect.h)
    return Rect(x, y, rect.w, rect.h)


def push(other: Rect, axis: str, sign: int, px: int, area: ScreenArea, minimum: tuple[int, int] | None = None) -> tuple[Rect, int, int]:
    """把对方往 (axis, sign) 推 px 像素，不出屏幕。返回 (推完的位置, 实际推开几像素, 挤小了几像素)。

    minimum 为 None 时推到屏幕边上就停；给了最小的整体大小时，到了边上再往里挤就把窗口挤小（不小于它）。"""
    px = max(0, int(px))
    if axis == "x":
        start, size, low, high = other.x, other.w, area.x, area.x + area.width
    else:
        start, size, low, high = other.y, other.h, area.y, area.y + area.height
    if sign > 0:
        target = max(start, min(start + px, high - size))
        moved = target - start
    else:
        target = min(start, max(start - px, low))
        moved = start - target
    shrink = 0
    if minimum is not None and moved < px:
        smallest = minimum[0] if axis == "x" else minimum[1]
        shrink = max(0, min(px - moved, size - smallest))
        if sign > 0:
            target += shrink  # 右（下）边贴着屏幕边不动，左（上）边往里挤
    size -= shrink
    if axis == "x":
        return Rect(target, other.y, size, other.h), moved, shrink
    return Rect(other.x, target, other.w, size), moved, shrink


def gap_between(a: Rect, b: Rect) -> int:
    """两个窗口之间隔多远（挨着或者叠着为 0）。"""
    gap_x = max(b.x - (a.x + a.w), a.x - (b.x + b.w), 0)
    gap_y = max(b.y - (a.y + a.h), a.y - (b.y + b.h), 0)
    return int(math.hypot(gap_x, gap_y))


def side_name(axis: str, sign: int) -> str:
    """从对方看，她是从哪边来的（axis、sign 是她朝对方去的方向）。"""
    if axis == "x":
        return "左边" if sign > 0 else "右边"
    return "上边" if sign > 0 else "下边"


def where(mine: WindowState, theirs: WindowState) -> str:
    """给她看的：对方的窗口在她哪边、隔多远。"""
    if not theirs.visible or theirs.minimized:
        return "她的窗口收起来了（最小化或者关掉了）"
    me, other = Rect.of(mine), Rect.of(theirs)
    axis, sign = direction(me, other)
    side = ("右边" if sign > 0 else "左边") if axis == "x" else ("下边" if sign > 0 else "上边")
    gap = gap_between(me, other)
    return f"她的窗口在你的{side}，" + (f"隔着 {gap} 像素" if gap else "挨着你的窗口")


def way_name(axis: str, sign: int) -> str:
    """往哪个方向（推、挤）。"""
    if axis == "x":
        return "右" if sign > 0 else "左"
    return "下" if sign > 0 else "上"


# ---- 平滑地挪 ----


@dataclass
class Move:
    controller: WindowController
    start: Rect
    end: Rect
    #: 整体大小比内容区大多少（标题栏和边框）
    decoration: tuple[int, int] = (0, 0)


def decoration_of(state: WindowState) -> tuple[int, int]:
    return max(0, state.frame_width - state.width), max(0, state.frame_height - state.height)


def glide(
    ctx: ActionContext,
    moves: list[Move],
    milliseconds: int,
    done: Callable[[], None],
    interrupted: Callable[[], None],
    *,
    can_continue: Callable[[], bool] | None = None,
) -> Callable[[], None]:
    """几个窗口一起平滑地挪到各自的位置（先快后慢）。用户按住其中一个窗口拖时停下，调用 interrupted。

    返回一个函数，调用它就停在当时的位置（不再调用 done）。"""
    frames = max(1, milliseconds // FRAME_MS)
    timer = None
    stopped = False

    def place(progress: float) -> None:
        for move in moves:
            a, b = move.start, move.end
            x = round(a.x + (b.x - a.x) * progress)
            y = round(a.y + (b.y - a.y) * progress)
            w = round(a.w + (b.w - a.w) * progress)
            h = round(a.h + (b.h - a.h) * progress)
            state = move.controller.state()
            if (w, h) != (state.frame_width, state.frame_height):
                move.controller.resize(w - move.decoration[0], h - move.decoration[1])
            move.controller.move(x, y)

    def step(index: int) -> None:
        nonlocal timer
        timer = None
        if stopped:
            return
        if (can_continue is not None and not can_continue()) or any(move.controller.user_is_moving() for move in moves):
            interrupted()
            return
        progress = 1 - (1 - index / frames) ** 3
        place(progress)
        if index >= frames:
            done()
            return
        timer = ctx.start_timer(FRAME_MS, lambda: step(index + 1))

    def cancel() -> None:
        nonlocal stopped
        stopped = True
        ctx.cancel_timer(timer)

    if milliseconds <= 0:
        place(1.0)
        done()
        return lambda: None
    step(1)
    return cancel


# ---- 贴在一起 ----


class Stuck(QObject):
    """两个贴在一起的窗口：一个动了（她自己挪、抖、被拉），另一个跟着挪同样的距离。

    用户拖着其中一个、或者谁的窗口收起来了（最小化、关掉），就分开（调用 on_apart）。"""

    def __init__(
        self,
        first: tuple[str, WindowController],
        second: tuple[str, WindowController],
        on_apart: Callable[[str], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.ids = (first[0], second[0])
        self._controllers = (first[1], second[1])
        self._on_apart = on_apart
        self._held = 0
        self._last = self._read()
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def has(self, character_id: str) -> bool:
        return character_id in self.ids

    def hold(self) -> Callable[[], None]:
        """动作自己在挪这两个窗口：先不跟着动。返回放开的函数（放开时按当时的位置重新算）。"""
        self._held += 1
        released = False

        def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            self._held = max(0, self._held - 1)
            self._last = self._read()

        return release

    def stop(self) -> None:
        self._timer.stop()
        self.deleteLater()

    def _read(self) -> tuple[WindowState, WindowState]:
        return self._controllers[0].state(), self._controllers[1].state()

    def _tick(self) -> None:
        states = self._read()
        if any(not state.visible or state.minimized for state in states):
            self._on_apart("有一个窗口收起来了")
            return
        if any(controller.user_is_moving() for controller in self._controllers):
            self._on_apart("用户把你们的窗口拖开了")
            return
        if self._held:
            self._last = states
            return
        moved = [(now.x - before.x, now.y - before.y) for now, before in zip(states, self._last)]
        resized = [
            (now.frame_width, now.frame_height) != (before.frame_width, before.frame_height)
            for now, before in zip(states, self._last)
        ]
        leader = None
        if moved[0] != (0, 0) and moved[1] == (0, 0) and not resized[0]:
            leader = 0
        elif moved[1] != (0, 0) and moved[0] == (0, 0) and not resized[1]:
            leader = 1
        if leader is not None:
            follower = 1 - leader
            controller = self._controllers[follower]
            dx, dy = moved[leader]
            target = keep_inside(Rect.of(states[follower]).moved(dx, dy), usable_area(controller))
            controller.move(target.x, target.y)
            states = self._read()
        self._last = states


# ---- 动作 ----

BUMP_DESCRIPTION = (
    "用你的窗口撞一下和你住在一起的她的窗口：你冲过去撞上，她的窗口被推开（force：light 轻、medium 中、hard 重），你弹回来一点。"
    "她会知道，自己决定怎么回应。"
)
SQUEEZE_DESCRIPTION = (
    "贴着她的窗口慢慢往前挤，把她推开一段；她被挤到屏幕边上时，再挤就把她的窗口挤小一点（不会小过最小尺寸）。她会知道。"
)
STICK_DESCRIPTION = (
    "把你的窗口贴到她的窗口边上，贴在一起：之后一个动另一个跟着动、一个抖两个一起抖。你们谁都可以用 unstick_window 分开；"
    "用户拖开其中一个也会分开。她会知道。"
)
UNSTICK_DESCRIPTION = "和她分开（你们的窗口贴在一起时）。你的窗口往外挪一点。没贴着时什么都不做。"
DRAG_DESCRIPTION = (
    "拉她到你身边用 toward_me=true（不用算方向，靠到边上就停，不粘住）。"
    "也可只指定 dx、dy 把她拉向别处，向右、向下为正，单位像素。距离和频率有上限，她会知道。"
)


class BumpParams(ActionParams):
    #: 力道：light 轻、medium 中、hard 重
    force: Literal["light", "medium", "hard"] = "medium"


class DragParams(ActionParams):
    toward_me: bool = False
    #: 往右挪多少像素（负数往左）
    dx: int = Field(default=0, ge=-4000, le=4000)
    #: 往下挪多少像素（负数往上）
    dy: int = Field(default=0, ge=-4000, le=4000)


class TouchData(ActionData):
    #: 碰的是谁
    to: str
    #: 她的窗口被推开 / 拉开了几像素
    pushed: int = 0
    #: 她的窗口被挤小了几像素
    shrunk: int = 0
    #: 她那边怎么样了
    note: str


class StickData(ActionData):
    to: str
    #: 本来就贴着
    already: bool
    note: str


class UnstickData(ActionData):
    #: 刚才是不是贴着
    was_stuck: bool
    note: str


@dataclass
class _Scene:
    """一次碰之前查好的：房间、两个人、两个窗口现在的样子。"""

    room: Room
    me: str
    turn: object
    other_id: str
    other_name: str
    mine: WindowController
    theirs: WindowController
    my_state: WindowState
    their_state: WindowState

    def still_here(self) -> bool:
        """下一帧之前再看一眼，不能接着动刚离开的窗口或把互动算给后来的人。"""
        other = self.room.other(self.me)
        if not other or other[1].window() is not self.theirs or other[1].touch_block():
            return False
        state = self.theirs.state()
        return (state.visible and not state.minimized and not state.maximized
                and not self.mine.user_is_moving() and not self.theirs.user_is_moving())


def register_window_touch(registry: ActionRegistry, room_of: Callable[[], tuple[Room, str, object] | None]) -> None:
    """登记碰对方窗口的五个动作。room_of：她住的房间、她自己的 ID、她这一轮的编号；没有另一个角色时为 None。"""

    def scene(ctx: ActionContext, kind: str) -> _Scene:
        found = room_of()
        if found is None or found[0].other(found[1]) is None:
            raise ActionRejected(CODE_NO_HOUSEMATE, "现在没有别的角色和你住在一起")
        room, me, turn = found
        other_id, other = found[0].other(me)
        mine = ctx.body.window_controller
        my_state = mine.state()
        if not my_state.visible or my_state.minimized:
            raise ActionRejected(CODE_WINDOW_NOT_SHOWN, "你的窗口现在最小化着或者被关掉了")
        if my_state.maximized:
            raise ActionRejected(CODE_MAXIMIZED, "你的窗口最大化着，动不了")
        theirs = other.window()
        if theirs is None:
            raise ActionRejected(CODE_NO_HOUSEMATE, "她现在没有窗口")
        refused = room.begin_touch(me, kind)
        if refused is not None:
            code, message = refused
            raise ActionRejected(code, message)
        return _Scene(room, me, turn, other_id, other.name(), mine, theirs, my_state, theirs.state())

    def interrupted(completion: Completion, release: Callable[[], None]) -> Callable[[], None]:
        def stop() -> None:
            release()
            completion.fail(CODE_CANCELLED_BY_USER, "窗口状态变了，停下了", "cancelled")

        return stop

    def bump(params: BumpParams, ctx: ActionContext, completion: Completion) -> None:
        s = scene(ctx, BUMP_WINDOW)
        settings = s.room.settings
        px = round(settings.bump_px * FORCE_SHARE[params.force])
        me_r, them = Rect.of(s.my_state), Rect.of(s.their_state)
        axis, sign = direction(me_r, them)
        reach = keep_inside(contact(me_r, them, axis, sign), usable_area(s.mine))
        pushed, moved, _ = push(them, axis, sign, px, usable_area(s.theirs))
        back = contact(reach, pushed, axis, sign)
        back = keep_inside(back.moved(-sign * BOUNCE_PX if axis == "x" else 0, -sign * BOUNCE_PX if axis == "y" else 0),
                           usable_area(s.mine))
        release = s.room.hold_stuck()
        cancel = [lambda: None]

        def finished() -> None:
            release()
            force = FORCE_NAMES[params.force]
            detail = (f"{s.room.name_of(s.me)}用她的窗口从你的{side_name(axis, sign)}撞了你一下"
                      f"{'（' + force + '）' if force else ''}，你的窗口被推开了 {moved} 像素。")
            note = s.room.touched(s.me, detail, s.turn, contact_kind=BUMP_WINDOW)
            completion.succeed(TouchData(to=s.other_name, pushed=moved, note=note))

        def second() -> None:
            cancel[0] = glide(ctx, [
                Move(s.theirs, them, pushed, decoration_of(s.their_state)),
                Move(s.mine, reach, back, decoration_of(s.my_state)),
            ], PUSH_MS, finished, interrupted(completion, release), can_continue=s.still_here)

        cancel[0] = glide(ctx, [Move(s.mine, me_r, reach, decoration_of(s.my_state))], APPROACH_MS, second,
                          interrupted(completion, release), can_continue=s.still_here)
        completion.on_cancel(lambda: (cancel[0](), release()))

    def squeeze(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
        s = scene(ctx, SQUEEZE_WINDOW)
        settings = s.room.settings
        me_r, them = Rect.of(s.my_state), Rect.of(s.their_state)
        axis, sign = direction(me_r, them)
        reach = keep_inside(contact(me_r, them, axis, sign), usable_area(s.mine))
        decoration = decoration_of(s.their_state)
        smallest = s.theirs.minimum_size()
        minimum = (smallest[0] + decoration[0], smallest[1] + decoration[1])
        pushed, moved, shrunk = push(them, axis, sign, settings.squeeze_px, usable_area(s.theirs), minimum)
        follow = keep_inside(contact(reach, pushed, axis, sign), usable_area(s.mine))
        release = s.room.hold_stuck()
        cancel = [lambda: None]

        def finished() -> None:
            release()
            detail = f"{s.room.name_of(s.me)}贴着你的窗口往{way_name(axis, sign)}挤，把你推开了 {moved} 像素"
            if shrunk:
                detail += f"；你被挤到屏幕边上，窗口被挤小了 {shrunk} 像素"
            note = s.room.touched(s.me, detail + "。", s.turn, contact_kind=SQUEEZE_WINDOW)
            completion.succeed(TouchData(to=s.other_name, pushed=moved, shrunk=shrunk, note=note))

        def second() -> None:
            cancel[0] = glide(ctx, [
                Move(s.theirs, them, pushed, decoration),
                Move(s.mine, reach, follow, decoration_of(s.my_state)),
            ], SQUEEZE_MS, finished, interrupted(completion, release), can_continue=s.still_here)

        cancel[0] = glide(ctx, [Move(s.mine, me_r, reach, decoration_of(s.my_state))], APPROACH_MS, second,
                          interrupted(completion, release), can_continue=s.still_here)
        completion.on_cancel(lambda: (cancel[0](), release()))

    def stick(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
        found = room_of()
        if found is not None and found[0].is_stuck(found[1]):
            completion.succeed(StickData(to=found[0].other_name(found[1]), already=True, note="你们本来就贴在一起"))
            return
        s = scene(ctx, STICK_TO_WINDOW)
        me_r, them = Rect.of(s.my_state), Rect.of(s.their_state)
        axis, sign = direction(me_r, them)
        reach = keep_inside(contact(me_r, them, axis, sign), usable_area(s.mine))

        def finished() -> None:
            s.room.stick(s.me)
            detail = (f"{s.room.name_of(s.me)}把她的窗口贴到了你窗口的{side_name(axis, sign)}：现在你们贴在一起，"
                      "一个动另一个跟着动；你想分开可以用 unstick_window。")
            note = s.room.touched(s.me, detail, s.turn, contact_kind=STICK_TO_WINDOW)
            completion.succeed(StickData(to=s.other_name, already=False, note=note))

        completion.on_cancel(glide(ctx, [Move(s.mine, me_r, reach, decoration_of(s.my_state))], STICK_MS, finished,
                                   interrupted(completion, lambda: None), can_continue=s.still_here))

    def unstick(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
        found = room_of()
        if found is None or not found[0].is_stuck(found[1]):
            completion.succeed(UnstickData(was_stuck=False, note="你们没贴着"))
            return
        room, me, _turn = found
        other = room.other(me)
        mine = ctx.body.window_controller
        before = mine.state()
        note = room.unstick(me)
        if other is None or other[1].window() is None or not before.visible or before.minimized:
            completion.succeed(UnstickData(was_stuck=True, note=note))
            return
        me_r, them = Rect.of(before), Rect.of(other[1].window().state())
        axis, sign = direction(me_r, them)
        away = keep_inside(me_r.moved(-sign * APART_PX if axis == "x" else 0, -sign * APART_PX if axis == "y" else 0),
                           usable_area(mine))
        completion.on_cancel(glide(
            ctx, [Move(mine, me_r, away, decoration_of(before))], APART_MS,
            lambda: completion.succeed(UnstickData(was_stuck=True, note=note)),
            lambda: completion.succeed(UnstickData(was_stuck=True, note=note)),
        ))

    def drag(params: DragParams, ctx: ActionContext, completion: Completion) -> None:
        if params.toward_me and (params.dx or params.dy):
            raise ActionRejected("drag_direction", "拉到身边和指定方向选一种就好")
        s = scene(ctx, DRAG_OTHER_WINDOW)
        longest = s.room.settings.drag_px
        them = Rect.of(s.their_state)
        dx, dy = params.dx, params.dy
        if params.toward_me:
            mine = Rect.of(s.my_state)
            edge = contact(them, mine, *direction(them, mine))
            dx, dy = edge.x - them.x, edge.y - them.y
        distance = math.hypot(dx, dy)
        if distance > longest:
            dx, dy = int(dx * longest / distance), int(dy * longest / distance)
        target = keep_inside(them.moved(dx, dy), usable_area(s.theirs))
        moved = round(math.hypot(target.x - them.x, target.y - them.y))
        if not moved:
            completion.succeed(TouchData(to=s.other_name, note="她的窗口已经在这里了，没再拉动"))
            return

        def can_continue() -> bool:
            return s.still_here() and ctx.permissions.is_enabled(DRAG_OTHER_WINDOW)

        def finished() -> None:
            how = "把你的窗口往她身边拉了" if params.toward_me else "拉着你的窗口挪了"
            detail = f"{s.room.name_of(s.me)}{how} {moved} 像素。"
            note = s.room.touched(s.me, detail, s.turn, contact_kind=DRAG_OTHER_WINDOW)
            completion.succeed(TouchData(to=s.other_name, pushed=moved, note=note))

        completion.on_cancel(glide(ctx, [Move(s.theirs, them, target, decoration_of(s.their_state))], DRAG_MS, finished,
                                   lambda: completion.fail(CODE_CANCELLED_BY_USER, "窗口状态变了，已停止拉拽", "cancelled"),
                                   can_continue=can_continue))

    registry.register(ActionSpec(BUMP_WINDOW, BUMP_DESCRIPTION, BumpParams, TouchData, bump))
    registry.register(ActionSpec(SQUEEZE_WINDOW, SQUEEZE_DESCRIPTION, NoParams, TouchData, squeeze))
    registry.register(ActionSpec(STICK_TO_WINDOW, STICK_DESCRIPTION, NoParams, StickData, stick))
    registry.register(ActionSpec(UNSTICK_WINDOW, UNSTICK_DESCRIPTION, NoParams, UnstickData, unstick))
    registry.register(ActionSpec(DRAG_OTHER_WINDOW, DRAG_DESCRIPTION, DragParams, TouchData, drag))
