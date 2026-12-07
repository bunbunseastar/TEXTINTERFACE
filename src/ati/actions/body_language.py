"""P16 的肢体表达：弹出来挡住屏幕（pop_out）、抖一下跳一下（wiggle）、突然用很大的字喊一句（shout）；
1.12.3 加了自己把窗口置顶 / 取消置顶（pin_window）。

和别的动作一样经过动作执行器：要在 config/permissions.toml 里允许、在「能力」页开放才能用，参数严格校验。
这些动作只照做，不替她决定什么时候做；做不做、什么时候做由她自己决定。

pop_out 的规矩（用户 2026-12-05 定：「挡屏幕默认每小时最多几次，免打扰、暂停时不做，用户可以在设置里关」）：
- 每小时最多 max_pop_outs_per_hour 次（permissions.toml，0 表示不让她这样做）；在「能力」页也可以单独收回；
- 免打扰时拒绝；暂停时执行器本来就不接受动作，已经弹出来的马上回去；
- 不抢键盘焦点：只把窗口放到前面，用户正在打字的地方不变；
- 过 seconds 秒自己回到原来的位置和大小；用户在这期间拖动、缩放、最小化、关闭窗口，就算用户接手了，窗口留在用户放的地方。
- 1.12.7（用户 2026-12-07：「她那一阵子完了之后会记得调回去，比如下一次对话，不是马上必须回去」）：
  seconds 不填就一直挡着，她自己用 pop_back 回去；每次做决定时告诉她「你现在弹出来挡着」。
  最长 max_pop_out_minutes 分钟还没回去，程序替她放回去。没开放 pop_back 时不填 seconds 按 10 秒。

pin_window 的规矩（用户 2026-12-06 定：托盘「窗口置顶」用户说了算，用户手动取消后她隔一段时间才能再置顶；
2026-12-07 改：「她可以跟用户倔一下，被关了也可以短时间再弹出来，连续被关三次之后才30分钟不能再主动置顶」）：
- 用户在右键菜单或托盘里亲手改了置顶，pin_retry_after_user_seconds 秒之后她就可以改回去（顺着用户改不受限）；
- 她改的被用户连着改回去 pin_times_before_wait 次（每次间隔不到 pin_wait_after_user_minutes 分钟），
  最后那次之后 pin_wait_after_user_minutes 分钟里她不能改回去。被改回去的时候她会生气、伤心一点（emotion 的 pin_undone）；
- 每小时最多改 max_pins_per_hour 次（0 表示不让她改）；每改一次系统窗口要重建一下，所以不让她来回切。
"""
from __future__ import annotations

import collections
import logging
import math
import time
from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator
from PySide6.QtCore import QObject, QTimer

from ati.actions.executor import ActionContext, ActionDenied, ActionRejected, Completion
from ati.actions.handlers import clamp, clamp_position, usable_area
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import (
    CODE_CANCELLED_BY_USER,
    NoParams,
    CODE_OUT_OF_RANGE,
    HARD_MAX_FONT_SIZE,
    ActionData,
    ActionParams,
)
from ati.body.base import Body

log = logging.getLogger("ati.actions.body_language")

POP_OUT = "pop_out"
POP_BACK = "pop_back"
WIGGLE = "wiggle"
SHOUT = "shout"
PIN_WINDOW = "pin_window"
BODY_LANGUAGE_ACTIONS = (POP_OUT, POP_BACK, WIGGLE, SHOUT, PIN_WINDOW)
#: 没开放 pop_back、又没填 seconds 时挡几秒
TIMED_DEFAULT_SECONDS = 10.0

CODE_DO_NOT_DISTURB = "do_not_disturb"
CODE_POP_OUT_LIMIT = "pop_out_limit"
CODE_WINDOW_NOT_SHOWN = "window_not_shown"
CODE_ALREADY_OUT = "already_out"
CODE_MAXIMIZED = "maximized"
CODE_PIN_LIMIT = "pin_limit"
CODE_USER_CHOSE_PIN = "user_chose_pin"

#: 「屏幕中间」时占可用区域的多少（宽、高）
CENTER_SHARE = 0.6
#: shout 一次最多几个字
MAX_SHOUT_LENGTH = 40
#: 抖、跳：每一下的距离（像素）、每一步间隔（毫秒）
SHAKE_PX = 14
JUMP_PX = 26
WIGGLE_STEP_MS = 45


class PopOutParams(ActionParams):
    #: center：放大到屏幕中间；full：铺满屏幕可用区域
    mode: Literal["center", "full"] = "center"
    #: 挡多少秒，之后自己回去。不填：一直挡着，等她自己用 pop_back 回去
    seconds: float | None = Field(default=None, ge=1.0, le=600.0)


class PopOutData(ActionData):
    mode: str
    x: int
    y: int
    width: int
    height: int
    #: 几秒后自己回去；一直挡着（等她 pop_back）时为 None
    seconds: float | None
    requested_seconds: float | None
    clamped: bool
    #: 最长挡多少分钟（一直挡着时，到时间程序替她放回去）
    longest_minutes: float
    #: 这一小时里（含这一次）弹出来几次、每小时最多几次
    used_this_hour: int
    per_hour: int


class PopBackData(ActionData):
    #: 这次有没有真的回去（本来就没弹出来时为 false）
    went_back: bool
    #: 挡了多少秒
    out_seconds: float


class WiggleParams(ActionParams):
    #: shake：左右抖；jump：上下跳
    kind: Literal["shake", "jump"] = "shake"
    #: 几下
    times: int = Field(default=2, ge=1, le=5)


class WiggleData(ActionData):
    kind: str
    times: int


class ShoutParams(ActionParams):
    #: 喊的话（一行，最多 40 个字）
    text: Annotated[str, StringConstraints(min_length=1, max_length=MAX_SHOUT_LENGTH)]
    #: 字号（pt）。不填时用允许的最大值。
    size: int | None = Field(default=None, ge=1, le=HARD_MAX_FONT_SIZE)

    @field_validator("text")
    @classmethod
    def _one_line(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("不能是空的")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
            raise ValueError("只能是一行字，不能有换行或控制字符")
        return value


class ShoutData(ActionData):
    characters: int
    size: int
    requested_size: int | None
    clamped: bool
    #: 喊完之后字号回到了多少
    font_size_after: int


class PinWindowParams(ActionParams):
    #: true：置顶（一直在其他窗口上面）；false：取消置顶
    on: bool


class PinWindowData(ActionData):
    #: 现在置顶没有
    on: bool
    #: 这次有没有真的改（本来就是这样时为 false，不计次数）
    changed: bool
    #: 这一小时里（含这一次）改了几次、每小时最多几次
    used_this_hour: int
    per_hour: int


POP_OUT_DESCRIPTION = (
    "弹到其他窗口前面，挡住屏幕：mode 为 center 时放大到屏幕中间，为 full 时铺满屏幕。"
    "填 seconds 就 seconds 秒后自己回到原来的位置和大小；不填就一直挡着，等你自己用 pop_back 回去"
    "（记着回去，比如闹够了、下一次说话的时候；太久没回去程序会替你放回去）。"
    "不会抢走用户正在打字的地方。用户在这期间拖动、缩放、最小化窗口，就停下来，窗口留在用户放的地方。"
    "窗口最小化或被关掉时不能用。马上返回，挡着的时候可以接着打字、喊、画。"
)
POP_BACK_DESCRIPTION = "弹出来挡着屏幕的时候，回到弹出来之前的位置和大小。没弹出来时什么都不做。"
WIGGLE_DESCRIPTION = "让窗口原地抖几下（kind 为 shake，左右）或跳几下（kind 为 jump，上下），做完回到原处。窗口最大化时不能用。"
SHOUT_DESCRIPTION = (
    "突然用很大的字喊一句（一行，最多 40 个字）：这一句用 size 字号（不填就用允许的最大字号）立刻整句出现，"
    "喊完字号回到原来的。窗口小的时候大字会换行，想让人看清可以先把窗口放大或弹出来。"
)

PIN_WINDOW_DESCRIPTION = (
    "把自己的窗口置顶（on 为 true，一直留在其他窗口上面）或取消置顶（on 为 false）。不抢键盘焦点。"
    "用户在右键菜单或托盘里亲手改了置顶之后，要过一段时间你才能改回去；每小时能改的次数有限。"
)


def streak_of(reversals: list[float], now: float, window: float) -> int:
    """用户连着把她改的置顶改回去了几次：从最近一次往前数，相邻两次（和最近一次到现在）都不超过 window 秒。"""
    count, later = 0, now
    for at in reversed(reversals):
        if later - at > window:
            break
        count += 1
        later = at
    return count


class PinCounter:
    """数她这一小时改了几次置顶。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._history: collections.deque[float] = collections.deque()

    def used_this_hour(self) -> int:
        now = self.clock()
        while self._history and now - self._history[0] >= 3600:
            self._history.popleft()
        return len(self._history)

    def count(self) -> None:
        self._history.append(self.clock())


class PopOutStage(QObject):
    """记着弹出来之前窗口的样子，到时候放回去；数这一小时弹出来了几次。"""

    def __init__(
        self,
        body: Body,
        *,
        do_not_disturb: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.body = body
        self._dnd = do_not_disturb
        self._clock = clock
        self._history: collections.deque[float] = collections.deque()
        #: 弹出来之前的 (x, y, width, height)；没弹出来时为 None
        self._origin: tuple[int, int, int, int] | None = None
        #: 什么时候弹出来的、是不是一直挡着（等她 pop_back）
        self._since = 0.0
        self._stays = False
        self._cancel_animation: Callable[[], None] = lambda: None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.go_back)
        body.signals.paused_changed.connect(lambda paused: self.go_back() if paused else None)
        body.signals.window_event.connect(self._on_user_window_event)

    @property
    def is_out(self) -> bool:
        return self._origin is not None

    def do_not_disturb(self) -> bool:
        try:
            return bool(self._dnd())
        except Exception:  # noqa: BLE001 - 判断不了就当作免打扰，宁可不弹
            log.exception("判断免打扰时出错")
            return True

    def used_this_hour(self) -> int:
        now = self._clock()
        while self._history and self._history[0] <= now - 3600:
            self._history.popleft()
        return len(self._history)

    def started(
        self, origin: tuple[int, int, int, int], seconds: float, cancel: Callable[[], None], *, stays: bool = False
    ) -> None:
        """seconds 秒后放回去。stays：她说了一直挡着，seconds 是程序替她放回去的最长时间。"""
        self._since = self._clock()
        self._history.append(self._since)
        self._origin = origin
        self._stays = stays
        self._cancel_animation = cancel
        self._timer.start(int(seconds * 1000))

    def out_seconds(self) -> float:
        return max(0.0, self._clock() - self._since) if self._origin is not None else 0.0

    def describe_for_model(self) -> str:
        """弹出来挡着的时候，每次做决定都告诉她（她自己决定什么时候回去）。"""
        if self._origin is None:
            return ""
        x, y, width, height = self._origin
        since = time.strftime("%H:%M", time.localtime(self._since)) if self._since > 1e9 else ""
        how = "一直挡着，等你自己用 pop_back 回去" if self._stays else "到时间会自己回去"
        return (
            f"你现在弹出来挡着屏幕（{since} 起，已经 {int(self.out_seconds() // 60)} 分钟），{how}。"
            f"弹出来之前在 ({x}, {y})，{width}×{height}。"
        )

    def go_back(self) -> None:
        """回到弹出来之前的位置和大小（没弹出来时什么都不做）。"""
        origin, self._origin = self._origin, None
        self._timer.stop()
        self._cancel_animation()
        self._cancel_animation = lambda: None
        if origin is None:
            return
        controller = self.body.window_controller
        state = controller.state()
        if not state.visible or state.minimized:
            return
        log.info("弹出来挡屏幕结束，回到原来的位置")
        controller.animate_geometry(*origin, lambda: None)

    def go_back_now(self) -> None:
        """程序要退出：不做动画，直接放回弹出来之前的大小和位置。"""
        origin, self._origin = self._origin, None
        self._timer.stop()
        self._cancel_animation()
        self._cancel_animation = lambda: None
        if origin is None:
            return
        controller = self.body.window_controller
        controller.resize(origin[2], origin[3])
        controller.move(origin[0], origin[1])

    def let_go(self) -> None:
        """用户接手了窗口：不再自己回去，窗口留在用户放的地方。"""
        if self._origin is not None:
            log.info("弹出来的时候用户动了窗口：留在用户放的地方")
        self._origin = None
        self._timer.stop()
        self._cancel_animation()
        self._cancel_animation = lambda: None

    def _on_user_window_event(self, kind: str, _details: object) -> None:
        if self._origin is not None and kind != "window_clicked":
            self.let_go()


def register_body_language_actions(
    registry: ActionRegistry, stage: PopOutStage, pins: PinCounter | None = None
) -> None:
    pins = pins or PinCounter()

    def pop_out(params: PopOutParams, ctx: ActionContext, completion: Completion) -> None:
        limits = ctx.permissions.limits
        per_hour = limits.max_pop_outs_per_hour
        controller = ctx.body.window_controller
        before = controller.state()
        if not before.visible or before.minimized:
            raise ActionRejected(CODE_WINDOW_NOT_SHOWN, "窗口现在最小化着或者被关掉了，弹不出来")
        if stage.is_out:
            raise ActionRejected(CODE_ALREADY_OUT, "已经弹出来了，还没回去")
        if per_hour <= 0:
            raise ActionDenied(CODE_POP_OUT_LIMIT, "用户设成了不让你弹出来挡屏幕")
        if stage.do_not_disturb():
            raise ActionDenied(CODE_DO_NOT_DISTURB, "用户开着免打扰，现在不弹出来挡屏幕")
        used = stage.used_this_hour()
        if used >= per_hour:
            raise ActionDenied(CODE_POP_OUT_LIMIT, f"这一小时已经弹出来 {used} 次了，每小时最多 {per_hour} 次")

        decoration_w = max(0, before.frame_width - before.width)
        decoration_h = max(0, before.frame_height - before.height)
        minimum = controller.minimum_size()
        if params.mode == "full":
            # 铺满就是整块可用区域：不留平时离屏幕边的那几像素，也不受最大宽高的限制（反正过几秒就回去）。
            # 1.12.4：以前受 max_window_width（默认 1600）限制，宽屏上右边空出一条。
            area = controller.work_area()
            width = max(minimum[0], area.width - decoration_w)
            height = max(minimum[1], area.height - decoration_h)
        else:
            area = usable_area(controller)
            full_w = max(minimum[0], min(limits.max_window_width, area.width - decoration_w))
            full_h = max(minimum[1], min(limits.max_window_height, area.height - decoration_h))
            width = clamp(int(area.width * CENTER_SHARE), minimum[0], full_w)
            height = clamp(int(area.height * CENTER_SHARE), minimum[1], full_h)
        x = area.x + (area.width - width - decoration_w) // 2
        y = area.y + (area.height - height - decoration_h) // 2
        x, y = clamp_position(x, y, width + decoration_w, height + decoration_h, area)
        longest = limits.max_pop_out_minutes * 60.0
        stays = params.seconds is None and ctx.permissions.is_enabled(POP_BACK)
        if stays:
            seconds = None
        else:
            seconds = min(params.seconds or TIMED_DEFAULT_SECONDS, limits.max_pop_out_seconds)
        origin = (before.x, before.y, before.width, before.height)

        def finished() -> None:
            after = controller.state()
            completion.succeed(PopOutData(
                mode=params.mode, x=after.x, y=after.y, width=after.width, height=after.height,
                seconds=seconds, requested_seconds=params.seconds,
                clamped=params.seconds is not None and seconds != params.seconds,
                longest_minutes=limits.max_pop_out_minutes, used_this_hour=used + 1, per_hour=per_hour,
            ))

        controller.bring_to_front()
        cancel = controller.animate_geometry(x, y, width, height, finished)
        stage.started(origin, longest if seconds is None else seconds, cancel, stays=stays)

    def pop_back(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
        if not stage.is_out:
            completion.succeed(PopBackData(went_back=False, out_seconds=0.0))
            return
        out = round(stage.out_seconds(), 1)
        stage.go_back()
        completion.succeed(PopBackData(went_back=True, out_seconds=out))

    def wiggle(params: WiggleParams, ctx: ActionContext, completion: Completion) -> None:
        controller = ctx.body.window_controller
        before = controller.state()
        if not before.visible or before.minimized:
            raise ActionRejected(CODE_WINDOW_NOT_SHOWN, "窗口现在最小化着或者被关掉了，看不见")
        if before.maximized:
            raise ActionRejected(CODE_MAXIMIZED, "窗口最大化着，没法抖")
        area = usable_area(controller)
        # 贴着屏幕边时往里挪一点再抖，免得一半抖到屏幕外面
        margin = JUMP_PX if params.kind == "jump" else SHAKE_PX
        home_x, home_y = clamp_position(before.x, before.y, before.frame_width, before.frame_height, area)
        if params.kind == "jump":
            home_y = max(home_y, area.y + margin)
            steps = [(0, -margin), (0, 0)] * params.times
        else:
            home_x = clamp(home_x, area.x + margin, area.x + area.width - before.frame_width - margin)
            steps = [(margin, 0), (-margin, 0)] * params.times + [(0, 0)]
        timer = None

        def step(index: int) -> None:
            nonlocal timer
            if index >= len(steps):
                controller.move(before.x, before.y)
                completion.succeed(WiggleData(kind=params.kind, times=params.times))
                return
            dx, dy = steps[index]
            controller.move(home_x + dx, home_y + dy)
            timer = ctx.start_timer(WIGGLE_STEP_MS, lambda: step(index + 1))

        def cancel() -> None:
            ctx.cancel_timer(timer)
            controller.move(before.x, before.y)

        completion.on_cancel(cancel)
        step(0)

    def shout(params: ShoutParams, ctx: ActionContext, completion: Completion) -> None:
        limits = ctx.permissions.limits
        if len(params.text) > limits.max_text_length:
            raise ActionRejected(CODE_OUT_OF_RANGE, f"文字太长：{len(params.text)} 个字符，上限 {limits.max_text_length} 个")
        body = ctx.body
        previous = body.observe().font_size
        requested = params.size
        size = clamp(requested or limits.max_shout_font_size, limits.min_font_size, limits.max_shout_font_size)
        # 字号在文字真正显示时才用上：等这一句显示完（或被取消）再把字号放回去
        body.set_font_size(size)
        output_id = body.append_text(params.text)

        def finished() -> None:
            body.set_font_size(previous)
            completion.succeed(ShoutData(
                characters=len(params.text), size=size, requested_size=requested,
                clamped=requested is not None and requested != size, font_size_after=previous,
            ))

        def cancelled() -> None:
            body.set_font_size(previous)
            completion.fail(CODE_CANCELLED_BY_USER, "文字输出被取消", "cancelled")

        def cancel() -> None:
            ctx.forget_output(output_id)
            body.cancel_output(output_id)
            body.set_font_size(previous)

        completion.on_cancel(cancel)
        ctx.watch_output(output_id, on_finished=finished, on_cancelled=cancelled)

    def pin_window(params: PinWindowParams, ctx: ActionContext, completion: Completion) -> None:
        limits = ctx.permissions.limits
        per_hour = limits.max_pins_per_hour
        controller = ctx.body.window_controller
        if controller.state().always_on_top == params.on:
            completion.succeed(PinWindowData(
                on=params.on, changed=False, used_this_hour=pins.used_this_hour(), per_hour=per_hour,
            ))
            return
        if per_hour <= 0:
            raise ActionDenied(CODE_PIN_LIMIT, "用户设成了不让你自己改置顶")
        choice = controller.last_user_pin()
        if choice is not None and choice[0] != params.on:
            now = pins.clock()
            passed = now - choice[1]
            did = "设了" if choice[0] else "取消了"
            wait = limits.pin_wait_after_user_minutes * 60
            streak = streak_of(controller.pin_reversals(), now, wait)
            if streak >= limits.pin_times_before_wait and passed < wait:
                left = max(1, math.ceil((wait - passed) / 60))
                raise ActionDenied(
                    CODE_USER_CHOSE_PIN,
                    f"你改的置顶被用户连着改回去 {streak} 次了，用户说了算；再过 {left} 分钟你才能改",
                )
            retry = limits.pin_retry_after_user_seconds
            if passed < retry:
                left = max(1, math.ceil(retry - passed))
                raise ActionDenied(
                    CODE_USER_CHOSE_PIN, f"用户 {int(passed)} 秒前刚亲手{did}置顶；再过 {left} 秒你才能改",
                )
        used = pins.used_this_hour()
        if used >= per_hour:
            raise ActionDenied(CODE_PIN_LIMIT, f"这一小时已经改了 {used} 次置顶，每小时最多 {per_hour} 次")
        controller.set_always_on_top_by_her(params.on)
        pins.count()
        completion.succeed(PinWindowData(
            on=controller.state().always_on_top, changed=True, used_this_hour=used + 1, per_hour=per_hour,
        ))

    registry.register(ActionSpec(POP_OUT, POP_OUT_DESCRIPTION, PopOutParams, PopOutData, pop_out))
    registry.register(ActionSpec(POP_BACK, POP_BACK_DESCRIPTION, NoParams, PopBackData, pop_back))
    registry.register(ActionSpec(WIGGLE, WIGGLE_DESCRIPTION, WiggleParams, WiggleData, wiggle))
    registry.register(ActionSpec(SHOUT, SHOUT_DESCRIPTION, ShoutParams, ShoutData, shout))
    registry.register(ActionSpec(PIN_WINDOW, PIN_WINDOW_DESCRIPTION, PinWindowParams, PinWindowData, pin_window))
