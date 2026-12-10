package ati.core.actions

import ati.core.Cancellable
import ati.core.body.ScreenArea
import ati.core.body.WindowController
import ati.core.body.WindowState
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.roundToLong

/*
 * 这一期的 14 个动作：每个动作的执行函数，以及把它们登记进注册表的入口。
 *
 * 执行函数只通过 Body / WindowController 接口做事，不接触窗口对象。
 * 数值限制在这里统一处理：
 *
 * - 窗口尺寸、位置、字号、透明度：超出允许范围时调整到最近的允许值，并在结果里
 *   如实写明实际生效的值（clamped = true），而不是整条动作作废；
 * - 文字长度、等待时间：超出用户设置的上限时拒绝执行；
 * - show_window / hide_window：遵守「用户收起的窗口不得擅自重新打开」和
 *   「不得让用户找不回窗口」两条规则。
 *
 * 和电脑版比：没有 minimize / restore（悬浮窗没有「最小化」，收起就是 hide_window）；
 * wiggle、shout 在电脑版是后来加的，这里一起做了；位置和大小的单位是 dp，字号是 sp。
 */

/** 抖、跳：每一下的距离（dp）、每一步间隔（毫秒） */
const val SHAKE_DP = 12
const val JUMP_DP = 20
const val WIGGLE_STEP_MS = 45L

// ---- 纯计算：把请求的数值限制在允许范围内 ----

/** 把 value 限制在 [lowest, highest] 内。范围本身矛盾时以下限为准。 */
fun clamp(value: Int, lowest: Int, highest: Int): Int =
    if (highest < lowest) lowest else value.coerceIn(lowest, highest)

/** 让整个窗口留在屏幕可用区域内。窗口比屏幕还大时对齐左上角。 */
fun clampPosition(x: Int, y: Int, width: Int, height: Int, area: ScreenArea): Pair<Int, Int> =
    clamp(x, area.x, area.x + area.width - width) to clamp(y, area.y, area.y + area.height - height)

/** 窗口当前允许的最小和最大尺寸。最大尺寸同时受用户设置的上限和屏幕可用区域限制。 */
fun sizeBounds(limits: Limits, controller: WindowController, area: ScreenArea): Pair<Pair<Int, Int>, Pair<Int, Int>> {
    val minimum = controller.minimumSize()
    val maximum = maxOf(minimum.first, minOf(limits.maxWindowWidth, area.width)) to
        maxOf(minimum.second, minOf(limits.maxWindowHeight, area.height))
    return minimum to maximum
}

/**
 * 用户连着把她改的改回去了几次（收起的窗口被重新打开）：
 * 从最近一次往前数，相邻两次（和最近一次到现在）都不超过 window 秒。
 */
fun streakOf(reversals: List<Double>, now: Double, window: Double): Int {
    var count = 0
    var later = now
    for (at in reversals.asReversed()) {
        if (later - at > window) break
        count++
        later = at
    }
    return count
}

private fun codePoints(text: String): Int = text.codePointCount(0, text.length)

// ---- 文字 ----

private fun checkTextLength(ctx: ActionContext, text: String) {
    val limit = ctx.permissions.limits.maxTextLength
    val length = codePoints(text)
    if (length > limit) throw ActionRejected(Codes.OUT_OF_RANGE, "文字太长：$length 个字符，上限 $limit 个")
}

/** 等一段文字输出完成后才算动作完成，这样后面的动作不会抢在文字之前执行。 */
private fun outputText(ctx: ActionContext, completion: Completion, outputId: Int, data: Map<String, Any?>) {
    completion.onCancel {
        ctx.forgetOutput(outputId)
        ctx.body.cancelOutput(outputId)
    }
    ctx.watchOutput(
        outputId,
        onFinished = { completion.succeed(data) },
        // 文字被别处取消（不是通过执行器）时，这条动作也按取消处理
        onCancelled = { completion.fail(Codes.CANCELLED_BY_USER, "文字输出被取消", Status.CANCELLED) },
    )
}

private fun typeText(params: TypeTextParams, ctx: ActionContext, completion: Completion) {
    checkTextLength(ctx, params.text)
    var speed = params.speed
    var clamped = false
    val fastest = ctx.permissions.limits.maxTypingSpeed
    if (speed != null && speed > fastest) {
        speed = fastest
        clamped = true
    }
    val outputId = ctx.body.typeText(params.text, speed)
    outputText(
        ctx, completion, outputId,
        linkedMapOf("characters" to codePoints(params.text), "speed" to speed, "clamped" to clamped),
    )
}

private fun appendText(params: AppendTextParams, ctx: ActionContext, completion: Completion) {
    checkTextLength(ctx, params.text)
    val outputId = ctx.body.appendText(params.text)
    outputText(
        ctx, completion, outputId,
        linkedMapOf("characters" to codePoints(params.text), "speed" to null, "clamped" to false),
    )
}

private fun clearText(ctx: ActionContext, completion: Completion) {
    ctx.body.clearText()
    completion.succeed()
}

private fun setFontSize(params: SetFontSizeParams, ctx: ActionContext, completion: Completion) {
    val limits = ctx.permissions.limits
    val size = clamp(params.size, limits.minFontSize, limits.maxFontSize)
    ctx.body.setFontSize(size)
    completion.succeed(linkedMapOf("size" to size, "requested_size" to params.size, "clamped" to (size != params.size)))
}

private fun setTextColor(params: SetTextColorParams, ctx: ActionContext, completion: Completion) {
    val color = params.color.lowercase()
    ctx.body.setTextColor(color)
    completion.succeed(linkedMapOf("color" to color))
}

// ---- 窗口 ----

private fun resizeWindow(params: ResizeWindowParams, ctx: ActionContext, completion: Completion) {
    val controller = ctx.body.windowController
    val before = controller.state()
    val area = controller.workArea()
    val (minimum, maximum) = sizeBounds(ctx.permissions.limits, controller, area)
    val width = clamp(params.width, minimum.first, maximum.first)
    val height = clamp(params.height, minimum.second, maximum.second)
    // 窗口变大后可能有一部分伸出屏幕：目标位置一并算好，挪回可用区域内
    val (x, y) = clampPosition(before.x, before.y, width, height, area)

    // 平滑地变化；动画结束后才算完成，后面的动作看到的是变化之后的窗口
    completion.onCancel(
        controller.animateGeometry(x, y, width, height) {
            val after = controller.state()
            completion.succeed(
                linkedMapOf(
                    "width" to after.width,
                    "height" to after.height,
                    "requested_width" to params.width,
                    "requested_height" to params.height,
                    "clamped" to (after.width != params.width || after.height != params.height),
                )
            )
        }
    )
}

private fun moveWindow(params: MoveWindowParams, ctx: ActionContext, completion: Completion) {
    val controller = ctx.body.windowController
    val before = controller.state()
    val area = controller.workArea()
    val (x, y) = clampPosition(params.x, params.y, before.width, before.height, area)

    completion.onCancel(
        controller.animateGeometry(x, y, before.width, before.height) {
            val after = controller.state()
            completion.succeed(
                linkedMapOf(
                    "x" to after.x,
                    "y" to after.y,
                    "requested_x" to params.x,
                    "requested_y" to params.y,
                    "clamped" to (after.x != params.x || after.y != params.y),
                )
            )
        }
    )
}

private fun setOpacity(params: SetOpacityParams, ctx: ActionContext, completion: Completion) {
    val lowest = ctx.permissions.limits.minOpacity
    val wanted = (params.opacity.coerceIn(lowest, 1.0) * 100).roundToLong() / 100.0
    val controller = ctx.body.windowController
    controller.setOpacity(wanted)
    val opacity = controller.state().opacity
    completion.succeed(
        linkedMapOf(
            "opacity" to opacity,
            "requested_opacity" to params.opacity,
            "clamped" to (abs(opacity - params.opacity) >= 0.005),
        )
    )
}

private fun visibility(state: WindowState, changed: Boolean): Map<String, Any?> =
    linkedMapOf("visible" to state.visible, "changed" to changed)

private fun showWindow(ctx: ActionContext, completion: Completion) {
    val controller = ctx.body.windowController
    val before = controller.state()
    if (before.visible) {
        completion.succeed(visibility(before, false))
        return
    }
    if (before.hiddenByUser && !ctx.permissions.limits.allowReappearAfterUserClose) {
        throw ActionDenied(Codes.USER_CLOSED_WINDOW, "窗口是用户亲手收起的。只有用户自己可以重新打开它。")
    }
    controller.showPassive()
    val after = controller.state()
    completion.succeed(visibility(after, after.visible))
}

private fun hideWindow(ctx: ActionContext, completion: Completion) {
    val controller = ctx.body.windowController
    val before = controller.state()
    if (!before.visible) {
        completion.succeed(visibility(before, false))
        return
    }
    if (!ctx.windowRecoverable()) {
        throw ActionDenied(Codes.NO_WAY_BACK, "收起之后用户将无法找回窗口，所以不能收起。")
    }
    // 她收起来、用户又打开，连着好几次：用户想看见她，用户说了算，过一阵才能再收
    val limits = ctx.permissions.limits
    val wait = limits.hideWaitAfterUserMinutes * 60.0
    val reversals = controller.hideReversals()
    if (wait > 0 && reversals.isNotEmpty()) {
        val now = ctx.nowSeconds()
        val streak = streakOf(reversals, now, wait)
        if (streak >= limits.hideTimesBeforeWait) {
            val left = maxOf(1, ceil((wait - (now - reversals.last())) / 60.0).toInt())
            throw ActionDenied(
                Codes.USER_REOPENED,
                "你收起的窗口被用户连着重新打开 $streak 次了，用户想看见你；再过 $left 分钟你才能再收",
            )
        }
    }
    controller.hide()
    val after = controller.state()
    completion.succeed(visibility(after, !after.visible))
}

// ---- 肢体表达 ----

private fun wiggle(params: WiggleParams, ctx: ActionContext, completion: Completion) {
    val controller = ctx.body.windowController
    val before = controller.state()
    if (!before.visible) throw ActionRejected(Codes.WINDOW_NOT_SHOWN, "窗口现在收着，看不见")
    val area = controller.workArea()
    val jump = params.kind == "jump"
    // 贴着屏幕边时往里挪一点再抖，免得一半抖到屏幕外面
    val margin = if (jump) JUMP_DP else SHAKE_DP
    var (homeX, homeY) = clampPosition(before.x, before.y, before.width, before.height, area)
    val steps: List<Pair<Int, Int>>
    if (jump) {
        homeY = maxOf(homeY, area.y + margin)
        steps = List(params.times * 2) { if (it % 2 == 0) 0 to -margin else 0 to 0 }
    } else {
        homeX = clamp(homeX, area.x + margin, area.x + area.width - before.width - margin)
        steps = List(params.times * 2) { if (it % 2 == 0) margin to 0 else -margin to 0 } + listOf(0 to 0)
    }
    var timer: Cancellable? = null

    fun step(index: Int) {
        if (index >= steps.size) {
            controller.move(before.x, before.y)
            completion.succeed(linkedMapOf("kind" to params.kind, "times" to params.times))
            return
        }
        val (dx, dy) = steps[index]
        controller.move(homeX + dx, homeY + dy)
        timer = ctx.startTimer(WIGGLE_STEP_MS) { step(index + 1) }
    }

    completion.onCancel {
        timer?.cancel()
        controller.move(before.x, before.y)
    }
    step(0)
}

private fun shout(params: ShoutParams, ctx: ActionContext, completion: Completion) {
    val limits = ctx.permissions.limits
    checkTextLength(ctx, params.text)
    val body = ctx.body
    val previous = body.observe().fontSize
    val requested = params.size
    val size = clamp(requested ?: limits.maxShoutFontSize, limits.minFontSize, limits.maxShoutFontSize)
    // 字号在文字真正显示时才用上：等这一句显示完（或被取消）再把字号放回去
    body.setFontSize(size)
    val outputId = body.appendText(params.text)

    completion.onCancel {
        ctx.forgetOutput(outputId)
        body.cancelOutput(outputId)
        body.setFontSize(previous)
    }
    ctx.watchOutput(
        outputId,
        onFinished = {
            body.setFontSize(previous)
            completion.succeed(
                linkedMapOf(
                    "characters" to codePoints(params.text),
                    "size" to size,
                    "requested_size" to requested,
                    "clamped" to (requested != null && requested != size),
                    "font_size_after" to previous,
                )
            )
        },
        onCancelled = {
            body.setFontSize(previous)
            completion.fail(Codes.CANCELLED_BY_USER, "文字输出被取消", Status.CANCELLED)
        },
    )
}

// ---- 等待与观察 ----

private fun waitFor(params: WaitParams, ctx: ActionContext, completion: Completion) {
    val limit = ctx.permissions.limits.maxWaitSeconds
    if (params.seconds > limit) {
        throw ActionRejected(Codes.OUT_OF_RANGE, "等待时间太长：${plain(params.seconds)} 秒，上限 ${plain(limit)} 秒")
    }
    val timer = ctx.startTimer((params.seconds * 1000).roundToLong()) {
        completion.succeed(linkedMapOf("seconds" to params.seconds))
    }
    completion.onCancel { timer.cancel() }
}

/**
 * 窗口当前的状态和实际允许的范围。
 *
 * observe_body 动作返回的就是它；以后每次事件附带给模型的「身体状态」也是它，
 * 所以模型主动观察和被动得知的内容完全一致。
 */
fun buildObservation(body: ati.core.body.Body, permissions: PermissionManager): Map<String, Any?> {
    val controller = body.windowController
    val state = body.observe()
    val area = controller.workArea()
    val limits = permissions.limits
    val (minimum, maximum) = sizeBounds(limits, controller, area)
    return linkedMapOf(
        "body" to linkedMapOf(
            "body_type" to state.bodyType,
            "window" to linkedMapOf(
                "x" to state.window.x,
                "y" to state.window.y,
                "width" to state.window.width,
                "height" to state.window.height,
                "visible" to state.window.visible,
                "opacity" to state.window.opacity,
                "hidden_by_user" to state.window.hiddenByUser,
            ),
            "paused" to state.paused,
            "typing" to state.typing,
            "pending_outputs" to state.pendingOutputs,
            "font_size" to state.fontSize,
            "text_color" to state.textColor,
        ),
        "screen" to linkedMapOf("x" to area.x, "y" to area.y, "width" to area.width, "height" to area.height),
        "limits" to linkedMapOf(
            "min_width" to minimum.first,
            "min_height" to minimum.second,
            "max_width" to maximum.first,
            "max_height" to maximum.second,
            "min_font_size" to limits.minFontSize,
            "max_font_size" to limits.maxFontSize,
            "max_shout_font_size" to limits.maxShoutFontSize,
            "min_opacity" to limits.minOpacity,
            "max_wait_seconds" to limits.maxWaitSeconds,
            "max_text_length" to limits.maxTextLength,
            "max_typing_speed" to limits.maxTypingSpeed,
            "max_choice_options" to limits.maxChoiceOptions,
            "max_choice_length" to limits.maxChoiceLength,
            "max_picture_size" to limits.maxPictureSize,
        ),
        "units" to "位置和大小是 dp，字号是 sp",
    )
}

// ---- 注册 ----

private fun noParams(raw: Map<String, Any?>): NoParams = readParams(raw) { NoParams }

private const val TEXT_TYPE = "文字"
private const val INT_TYPE = "整数"
private const val NUMBER_TYPE = "数字"

/** 创建登记了这一期全部 14 个动作的注册表。 */
fun buildDefaultRegistry(): ActionRegistry {
    val registry = ActionRegistry()

    registry.register(ActionSpec(
        "type_text", "逐字输出一段文字。speed 为每秒字符数，不填则使用默认速度。",
        listOf(
            ParamDoc("text", TEXT_TYPE, true, "要逐字输出的文字"),
            ParamDoc("speed", NUMBER_TYPE, false, "每秒几个字（${plain(Hard.MIN_SPEED)}–${plain(Hard.MAX_SPEED)}），不填用默认速度"),
        ),
        { raw -> readParams(raw) { TypeTextParams(text("text", Hard.MAX_TEXT_LENGTH), optionalNumber("speed", Hard.MIN_SPEED, Hard.MAX_SPEED)) } },
        ::typeText,
    ))
    registry.register(ActionSpec(
        "append_text", "立即追加一段文字（不逐字输出）。",
        listOf(ParamDoc("text", TEXT_TYPE, true, "要整段追加的文字")),
        { raw -> readParams(raw) { AppendTextParams(text("text", Hard.MAX_TEXT_LENGTH)) } },
        ::appendText,
    ))
    registry.register(ActionSpec(
        "clear_text", "清空显示区域的全部文字。", emptyList(), ::noParams,
    ) { _, ctx, completion -> clearText(ctx, completion) })
    registry.register(ActionSpec(
        "resize_window", "调整窗口的大小（dp）。",
        listOf(
            ParamDoc("width", INT_TYPE, true, "宽（dp）"),
            ParamDoc("height", INT_TYPE, true, "高（dp）"),
        ),
        { raw -> readParams(raw) { ResizeWindowParams(int("width", 1, Hard.MAX_WINDOW_SIZE), int("height", 1, Hard.MAX_WINDOW_SIZE)) } },
        ::resizeWindow,
    ))
    registry.register(ActionSpec(
        "move_window", "把窗口左上角移动到屏幕上的指定位置（dp，屏幕可用区域的左上角是 0, 0）。",
        listOf(
            ParamDoc("x", INT_TYPE, true, "离左边多远（dp）"),
            ParamDoc("y", INT_TYPE, true, "离上边多远（dp）"),
        ),
        { raw -> readParams(raw) { MoveWindowParams(int("x", -Hard.MAX_COORDINATE, Hard.MAX_COORDINATE), int("y", -Hard.MAX_COORDINATE, Hard.MAX_COORDINATE)) } },
        ::moveWindow,
    ))
    registry.register(ActionSpec(
        "set_font_size", "改变之后输出的文字的字号（sp）。已经显示的文字不变。",
        listOf(ParamDoc("size", INT_TYPE, true, "字号（sp）")),
        { raw -> readParams(raw) { SetFontSizeParams(int("size", 1, Hard.MAX_FONT_SIZE)) } },
        ::setFontSize,
    ))
    registry.register(ActionSpec(
        "set_text_color", "改变之后输出的文字的颜色（#rrggbb）。已经显示的文字不变。",
        listOf(ParamDoc("color", "颜色", true, "写成 \"#rrggbb\"")),
        { raw -> readParams(raw) { SetTextColorParams(color("color")) } },
        ::setTextColor,
    ))
    registry.register(ActionSpec(
        "set_opacity", "改变窗口的不透明度（0 到 1，过低时会被提高到允许的最低值）。",
        listOf(ParamDoc("opacity", NUMBER_TYPE, true, "0 到 1，1 是完全不透明")),
        { raw -> readParams(raw) { SetOpacityParams(number("opacity", 0.0, 1.0)) } },
        ::setOpacity,
    ))
    registry.register(ActionSpec(
        "show_window", "显示被收起的窗口。用户亲手收起的窗口，要用户在设置里允许了才能由角色重新打开（没允许时会被拒绝）。", emptyList(), ::noParams,
    ) { _, ctx, completion -> showWindow(ctx, completion) })
    registry.register(ActionSpec(
        "hide_window", "收起窗口（程序继续运行）。", emptyList(), ::noParams,
    ) { _, ctx, completion -> hideWindow(ctx, completion) })
    registry.register(ActionSpec(
        "wiggle", "让窗口原地抖几下（kind 为 shake，左右）或跳几下（kind 为 jump，上下），做完回到原处。",
        listOf(
            ParamDoc("kind", "选项", false, "shake（左右抖）或 jump（上下跳），不填是 shake"),
            ParamDoc("times", INT_TYPE, false, "几下（1–${Hard.MAX_WIGGLE_TIMES}），不填是 2"),
        ),
        { raw -> readParams(raw) { WiggleParams(choice("kind", listOf("shake", "jump"), "shake"), optionalInt("times", 1, Hard.MAX_WIGGLE_TIMES) ?: 2) } },
        ::wiggle,
    ))
    registry.register(ActionSpec(
        "shout",
        "突然用很大的字喊一句（一行，最多 ${Hard.MAX_SHOUT_LENGTH} 个字）：这一句用 size 字号（不填就用允许的最大字号）" +
            "立刻整句出现，喊完字号回到原来的。窗口小的时候大字会换行。",
        listOf(
            ParamDoc("text", TEXT_TYPE, true, "喊的话（一行，最多 ${Hard.MAX_SHOUT_LENGTH} 个字）"),
            ParamDoc("size", INT_TYPE, false, "字号（sp），不填用允许的最大字号"),
        ),
        { raw -> readParams(raw) { ShoutParams(oneLine("text", Hard.MAX_SHOUT_LENGTH), optionalInt("size", 1, Hard.MAX_FONT_SIZE)) } },
        ::shout,
    ))
    registry.register(ActionSpec(
        "wait", "等待指定的秒数，期间不做任何事。",
        listOf(ParamDoc("seconds", NUMBER_TYPE, true, "等几秒")),
        { raw -> readParams(raw) { WaitParams(number("seconds", 0.0, Hard.MAX_WAIT_SECONDS)) } },
        ::waitFor,
    ))
    registry.register(ActionSpec(
        "observe_body", "读取窗口当前的状态和可用范围。", emptyList(), ::noParams,
    ) { _, ctx, completion -> completion.succeed(buildObservation(ctx.body, ctx.permissions)) })

    return registry
}

/**
 * 默认的权限表：这一期的动作，用户没有另外关掉时都允许。
 *
 * 一条一条明写在这里，不从注册表自动生成：以后加了新动作，要有人在这里写上它才会被允许。
 * 用户可以在动作测试页上逐个关掉。
 */
val DEFAULT_PERMISSIONS: Map<String, Boolean> = linkedMapOf(
    "type_text" to true, // 逐字输出文字
    "append_text" to true, // 立即追加文字
    "clear_text" to true, // 清空显示区域
    "resize_window" to true, // 调整窗口大小
    "move_window" to true, // 移动窗口
    "set_font_size" to true, // 改变之后输出的文字的字号
    "set_text_color" to true, // 改变之后输出的文字的颜色
    "set_opacity" to true, // 改变窗口透明度
    "show_window" to true, // 显示窗口（用户亲手收起的，用户没允许时她打不开）
    "hide_window" to true, // 收起窗口
    "wiggle" to true, // 窗口抖一下、跳一下
    "shout" to true, // 突然用很大的字喊一句
    "wait" to true, // 等待一段时间
    "observe_body" to true, // 读取窗口当前状态
)
