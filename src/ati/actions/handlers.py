"""Phase 2 的 14 个动作：每个动作的执行函数，以及把它们登记进注册表的入口。

执行函数只通过 Body / WindowController 接口做事，不接触窗口对象。
数值限制在这里统一处理：

- 窗口尺寸、位置、字号、透明度：超出允许范围时调整到最近的允许值，并在结果里
  如实写明实际生效的值（clamped = true），而不是整条动作作废；
- 文字长度、等待时间：超出用户设置的上限时拒绝执行；
- show_window / hide_window：遵守「用户关掉的窗口不得擅自重新打开」和
  「不得让用户找不回窗口」两条规则。
"""
from __future__ import annotations

import math
import time

from ati.actions.executor import ActionContext, ActionDenied, ActionRejected, Completion
from ati.actions.permissions import PermissionManager
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import (
    CODE_CANCELLED_BY_USER,
    CODE_NO_WAY_BACK,
    CODE_OUT_OF_RANGE,
    CODE_USER_CLOSED_WINDOW,
    CODE_USER_REOPENED,
    AppendTextParams,
    BodyLimits,
    FontSizeData,
    MoveData,
    MoveWindowParams,
    NoData,
    NoParams,
    ObserveBodyData,
    OpacityData,
    ResizeData,
    ResizeWindowParams,
    SetFontSizeParams,
    SetOpacityParams,
    SetTextColorParams,
    TextColorData,
    TextOutputData,
    TypeTextParams,
    WaitData,
    WaitParams,
    WindowVisibilityData,
)
from ati.body.base import Body, ScreenArea, WindowController, WindowState

#: 窗口与屏幕可用区域边缘之间保留的距离（像素）。
#: 系统窗口的边框有一两个像素不计入窗口大小，屏幕缩放比例不是整数时还会有取整误差；
#: 留出这点距离，窗口贴边时才不会有一条边落到屏幕外面。
EDGE_MARGIN = 3

#: 等待系统完成窗口状态变化的最长时间和检查间隔（毫秒）
SETTLE_TIMEOUT_MS = 1000
SETTLE_INTERVAL_MS = 20

# ---- 纯计算：把请求的数值限制在允许范围内 ----


def clamp(value: int, lowest: int, highest: int) -> int:
    """把 value 限制在 [lowest, highest] 内。范围本身矛盾时以下限为准。"""
    if highest < lowest:
        return lowest
    return max(lowest, min(value, highest))


def clamp_size(
    width: int,
    height: int,
    *,
    minimum: tuple[int, int],
    maximum: tuple[int, int],
) -> tuple[int, int]:
    return clamp(width, minimum[0], maximum[0]), clamp(height, minimum[1], maximum[1])


def clamp_position(x: int, y: int, frame_width: int, frame_height: int, area: ScreenArea) -> tuple[int, int]:
    """让整个窗口（含标题栏）留在屏幕可用区域内。窗口比屏幕还大时对齐左上角。"""
    return (
        clamp(x, area.x, area.x + area.width - frame_width),
        clamp(y, area.y, area.y + area.height - frame_height),
    )


def inset(area: ScreenArea, margin: int) -> ScreenArea:
    """把区域的四条边各向内收 margin 个像素。区域太小时不收。"""
    if area.width <= margin * 2 or area.height <= margin * 2:
        return area
    return ScreenArea(
        x=area.x + margin,
        y=area.y + margin,
        width=area.width - margin * 2,
        height=area.height - margin * 2,
    )


def usable_area(controller: WindowController, x: int | None = None, y: int | None = None) -> ScreenArea:
    """角色可以放置窗口的区域：屏幕可用区域再向内收一点。"""
    return inset(controller.work_area(x, y), EDGE_MARGIN)


def size_bounds(ctx: ActionContext, state: WindowState, area: ScreenArea) -> tuple[tuple[int, int], tuple[int, int]]:
    """内容区域当前允许的最小和最大尺寸。

    最大尺寸同时受用户设置的上限和屏幕可用区域限制（要给标题栏和边框留出位置）。
    """
    limits = ctx.permissions.limits
    minimum = ctx.body.window_controller.minimum_size()
    decoration_width = max(0, state.frame_width - state.width)
    decoration_height = max(0, state.frame_height - state.height)
    maximum = (
        max(minimum[0], min(limits.max_window_width, area.width - decoration_width)),
        max(minimum[1], min(limits.max_window_height, area.height - decoration_height)),
    )
    return minimum, maximum


# ---- 文字 ----


def _check_text_length(ctx: ActionContext, text: str) -> None:
    limit = ctx.permissions.limits.max_text_length
    if len(text) > limit:
        raise ActionRejected(CODE_OUT_OF_RANGE, f"文字太长：{len(text)} 个字符，上限 {limit} 个")


def _output_text(
    ctx: ActionContext, completion: Completion, output_id: int, characters: int, **extra: object
) -> None:
    """等一段文字输出完成后才算动作完成，这样后面的动作不会抢在文字之前执行。"""
    body = ctx.body

    def cancel() -> None:
        ctx.forget_output(output_id)
        body.cancel_output(output_id)

    completion.on_cancel(cancel)
    ctx.watch_output(
        output_id,
        on_finished=lambda: completion.succeed(TextOutputData(characters=characters, **extra)),
        # 文字被别处取消（不是通过执行器）时，这条动作也按取消处理
        on_cancelled=lambda: completion.fail(CODE_CANCELLED_BY_USER, "文字输出被取消", "cancelled"),
    )


def type_text(params: TypeTextParams, ctx: ActionContext, completion: Completion) -> None:
    _check_text_length(ctx, params.text)
    speed = params.speed
    clamped = False
    if speed is not None and speed > ctx.permissions.limits.max_typing_speed:
        speed, clamped = ctx.permissions.limits.max_typing_speed, True
    output_id = ctx.body.type_text(params.text, speed)
    _output_text(ctx, completion, output_id, len(params.text), speed=speed, clamped=clamped)


def append_text(params: AppendTextParams, ctx: ActionContext, completion: Completion) -> None:
    _check_text_length(ctx, params.text)
    output_id = ctx.body.append_text(params.text)
    _output_text(ctx, completion, output_id, len(params.text))


def clear_text(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
    ctx.body.clear_text()
    completion.succeed(NoData())


def set_font_size(params: SetFontSizeParams, ctx: ActionContext, completion: Completion) -> None:
    limits = ctx.permissions.limits
    size = clamp(params.size, limits.min_font_size, limits.max_font_size)
    ctx.body.set_font_size(size)
    completion.succeed(FontSizeData(size=size, requested_size=params.size, clamped=size != params.size))


def set_text_color(params: SetTextColorParams, ctx: ActionContext, completion: Completion) -> None:
    color = params.color.lower()
    ctx.body.set_text_color(color)
    completion.succeed(TextColorData(color=color))


# ---- 窗口 ----


def resize_window(params: ResizeWindowParams, ctx: ActionContext, completion: Completion) -> None:
    controller = ctx.body.window_controller
    before = controller.state()
    area = usable_area(controller)
    minimum, maximum = size_bounds(ctx, before, area)
    width, height = clamp_size(params.width, params.height, minimum=minimum, maximum=maximum)

    # 窗口变大后可能有一部分伸出屏幕：目标位置一并算好，挪回可用区域内
    frame_width = width + (before.frame_width - before.width)
    frame_height = height + (before.frame_height - before.height)
    x, y = clamp_position(before.x, before.y, frame_width, frame_height, area)

    def finished() -> None:
        after = controller.state()
        completion.succeed(
            ResizeData(
                width=after.width,
                height=after.height,
                requested_width=params.width,
                requested_height=params.height,
                clamped=(after.width, after.height) != (params.width, params.height),
            )
        )

    # 平滑地变化；动画结束后才算完成，后面的动作看到的是变化之后的窗口
    completion.on_cancel(controller.animate_geometry(x, y, width, height, finished))


def move_window(params: MoveWindowParams, ctx: ActionContext, completion: Completion) -> None:
    controller = ctx.body.window_controller
    before = controller.state()
    # 目标点落在哪块屏幕上，就限制在哪块屏幕内；不在任何屏幕上时留在当前屏幕
    area = usable_area(controller, params.x, params.y)
    x, y = clamp_position(params.x, params.y, before.frame_width, before.frame_height, area)

    def finished() -> None:
        after = controller.state()
        completion.succeed(
            MoveData(
                x=after.x,
                y=after.y,
                requested_x=params.x,
                requested_y=params.y,
                clamped=(after.x, after.y) != (params.x, params.y),
            )
        )

    completion.on_cancel(controller.animate_geometry(x, y, before.width, before.height, finished))


def set_opacity(params: SetOpacityParams, ctx: ActionContext, completion: Completion) -> None:
    lowest = ctx.permissions.limits.min_opacity
    opacity = round(max(lowest, min(params.opacity, 1.0)), 2)
    controller = ctx.body.window_controller
    controller.set_opacity(opacity)
    opacity = controller.state().opacity
    completion.succeed(
        OpacityData(
            opacity=opacity,
            requested_opacity=params.opacity,
            clamped=abs(opacity - params.opacity) >= 0.005,
        )
    )


def _visibility(state: WindowState, changed: bool) -> WindowVisibilityData:
    return WindowVisibilityData(visible=state.visible, minimized=state.minimized, changed=changed)


def minimize(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
    controller = ctx.body.window_controller
    before = controller.state()
    # 窗口不可见时（例如被用户关到了托盘）最小化会让它重新出现在任务栏上，所以不做任何事
    changed = before.visible and not before.minimized
    if changed:
        controller.minimize()
    completion.succeed(_visibility(controller.state(), changed))


def restore(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
    controller = ctx.body.window_controller
    before = controller.state()
    if not (before.visible and before.minimized):
        completion.succeed(_visibility(before, False))
        return
    controller.restore_passive()

    # 恢复由系统完成，稍等到状态确实变了再算完成，这样后面的动作看到的是恢复后的窗口
    waited = 0
    timer = None

    def check() -> None:
        nonlocal waited, timer
        state = controller.state()
        if not state.minimized or waited >= SETTLE_TIMEOUT_MS:
            completion.succeed(_visibility(state, not state.minimized))
            return
        waited += SETTLE_INTERVAL_MS
        timer = ctx.start_timer(SETTLE_INTERVAL_MS, check)

    def cancel() -> None:
        ctx.cancel_timer(timer)

    completion.on_cancel(cancel)
    check()


def streak_of(reversals: list[float], now: float, window: float) -> int:
    """用户连着把她改的改回去了几次（置顶被改回去、藏起来的窗口被重新打开）：
    从最近一次往前数，相邻两次（和最近一次到现在）都不超过 window 秒。"""
    count, later = 0, now
    for at in reversed(reversals):
        if later - at > window:
            break
        count += 1
        later = at
    return count


def show_window(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
    controller = ctx.body.window_controller
    before = controller.state()
    if before.visible:
        completion.succeed(_visibility(before, False))
        return
    if before.hidden_by_user and not ctx.permissions.limits.allow_reappear_after_user_close:
        raise ActionDenied(
            CODE_USER_CLOSED_WINDOW,
            "窗口是用户亲手关掉的。只有用户自己可以重新打开它。",
        )
    controller.show_passive()
    completion.succeed(_visibility(controller.state(), True))


def hide_window(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
    controller = ctx.body.window_controller
    before = controller.state()
    if not before.visible:
        completion.succeed(_visibility(before, False))
        return
    if not ctx.window_recoverable():
        raise ActionDenied(
            CODE_NO_WAY_BACK,
            "没有可用的托盘图标：隐藏之后用户将无法找回窗口，所以不能隐藏。",
        )
    # 她藏起来、用户又打开，连着好几次：用户想看见她，用户说了算，过一阵才能再藏（1.15.0）
    limits = ctx.permissions.limits
    wait = limits.hide_wait_after_user_minutes * 60
    reversals = controller.hide_reversals()
    if wait > 0 and reversals:
        now = time.time()
        streak = streak_of(reversals, now, wait)
        if streak >= limits.hide_times_before_wait:
            left = max(1, math.ceil((wait - (now - reversals[-1])) / 60))
            raise ActionDenied(
                CODE_USER_REOPENED,
                f"你藏起来的窗口被用户连着重新打开 {streak} 次了，用户想看见你；再过 {left} 分钟你才能再藏",
            )
    controller.hide()
    completion.succeed(_visibility(controller.state(), True))


# ---- 等待与观察 ----


def wait(params: WaitParams, ctx: ActionContext, completion: Completion) -> None:
    limit = ctx.permissions.limits.max_wait_seconds
    if params.seconds > limit:
        raise ActionRejected(CODE_OUT_OF_RANGE, f"等待时间太长：{params.seconds:g} 秒，上限 {limit:g} 秒")
    timer = ctx.start_timer(
        int(round(params.seconds * 1000)),
        lambda: completion.succeed(WaitData(seconds=params.seconds)),
    )

    def cancel() -> None:
        ctx.cancel_timer(timer)

    completion.on_cancel(cancel)


class _ObservationSource:
    """build_observation 需要的两样东西，形状与 ActionContext 一致。"""

    def __init__(self, body: Body, permissions: PermissionManager) -> None:
        self.body = body
        self.permissions = permissions


def build_observation(body: Body, permissions: PermissionManager) -> ObserveBodyData:
    """窗口当前的状态和实际允许的范围。

    observe_body 动作返回的就是它；每次事件附带给模型的「身体状态」也是它，
    所以模型主动观察和被动得知的内容完全一致。
    """
    controller = body.window_controller
    state = body.observe()
    area = usable_area(controller)
    minimum, maximum = size_bounds(_ObservationSource(body, permissions), state.window, area)
    limits = permissions.limits
    return ObserveBodyData(
        body=state,
        screen=area,
        limits=BodyLimits(
            min_width=minimum[0],
            min_height=minimum[1],
            max_width=maximum[0],
            max_height=maximum[1],
            min_font_size=limits.min_font_size,
            max_font_size=limits.max_font_size,
            min_opacity=limits.min_opacity,
            max_wait_seconds=limits.max_wait_seconds,
            max_text_length=limits.max_text_length,
            max_typing_speed=limits.max_typing_speed,
        ),
    )


def observe_body(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
    completion.succeed(build_observation(ctx.body, ctx.permissions))


# ---- 注册 ----

#: Phase 2 的全部动作：（名称，说明，参数定义，返回数据定义，执行函数）
PHASE2_ACTIONS = (
    ("type_text", "逐字输出一段文字。speed 为每秒字符数，不填则使用默认速度。", TypeTextParams, TextOutputData, type_text),
    ("append_text", "立即追加一段文字（不逐字输出）。", AppendTextParams, TextOutputData, append_text),
    ("clear_text", "清空显示区域的全部文字。", NoParams, NoData, clear_text),
    ("resize_window", "调整窗口内容区域的大小（像素）。", ResizeWindowParams, ResizeData, resize_window),
    ("move_window", "把窗口左上角移动到屏幕上的指定位置（像素）。", MoveWindowParams, MoveData, move_window),
    ("set_font_size", "改变之后输出的文字的字号（pt）。已经显示的文字不变。", SetFontSizeParams, FontSizeData, set_font_size),
    ("set_text_color", "改变之后输出的文字的颜色（#rrggbb）。已经显示的文字不变。", SetTextColorParams, TextColorData, set_text_color),
    ("set_opacity", "改变窗口的不透明度（0 到 1，过低时会被提高到允许的最低值）。", SetOpacityParams, OpacityData, set_opacity),
    ("minimize", "最小化窗口。", NoParams, WindowVisibilityData, minimize),
    ("restore", "把最小化的窗口恢复出来。", NoParams, WindowVisibilityData, restore),
    ("show_window", "显示被隐藏的窗口。用户亲手关掉的窗口不能由角色重新打开。", NoParams, WindowVisibilityData, show_window),
    ("hide_window", "隐藏窗口（程序继续运行）。", NoParams, WindowVisibilityData, hide_window),
    ("wait", "等待指定的秒数，期间不做任何事。", WaitParams, WaitData, wait),
    ("observe_body", "读取窗口当前的状态和可用范围。", NoParams, ObserveBodyData, observe_body),
)

ACTION_NAMES: tuple[str, ...] = tuple(entry[0] for entry in PHASE2_ACTIONS)


def build_default_registry() -> ActionRegistry:
    """创建登记了 Phase 2 全部 14 个动作的注册表。"""
    registry = ActionRegistry()
    for name, description, params_model, result_model, handler in PHASE2_ACTIONS:
        registry.register(ActionSpec(name, description, params_model, result_model, handler))
    return registry
