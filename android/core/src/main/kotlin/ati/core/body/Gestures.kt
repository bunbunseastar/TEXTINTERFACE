package ati.core.body

import ati.core.agent.EVENT_WINDOW_CLICKED
import ati.core.agent.EVENT_WINDOW_MOVED
import ati.core.agent.EVENT_WINDOW_PRESSED
import ati.core.agent.EVENT_WINDOW_RESTORED
import ati.core.agent.EVENT_WINDOW_SHAKEN
import ati.core.agent.Event
import ati.core.agent.formatDuration
import kotlin.math.abs
import kotlin.math.roundToInt

/*
 * 用户亲手对她的窗口做了什么：从手指的轨迹里认出「挪了个地方」「来回晃」「连着点」「按住不放」
 * （照电脑版的 body/terminal/gestures 重写，长度单位换成 dp）。
 *
 * 这里只认动作、把事实写成一句话，不判断用户是什么意思——那是她自己的事。
 * 手机端的悬浮窗负责把手指的位置和时间报上来；这里不碰任何安卓的东西，所以能在电脑上测。
 */

/** 往回走了至少这么多 dp，才算掉了一次头（手抖不算） */
const val REVERSAL_DP = 24.0

/** 一次拖动里掉头至少这么多次，才算「来回晃」 */
const val SHAKE_MIN_REVERSALS = 2

/** 拖完之后离原来的位置至少这么多 dp，才算「挪了个地方」 */
const val MOVE_MIN_DP = 8.0

/** 两下点击之间最多隔这么久（毫秒），才算连着点 */
const val CLICK_GAP_MS = 700L

/** 连着点至少这么多下，才告诉她 */
const val CLICK_MIN = 3

/** 按住不动至少这么久（秒），才算「按住」 */
const val LONG_PRESS_SECONDS = 1.5

/** 按住的时候手指挪动超过这么多 dp，就不算按住了（是在拖） */
const val PRESS_SLOP_DP = 10.0

/** 一串位置里掉了几次头：先朝一个方向走出 [threshold]，再朝反方向走出 [threshold]，算一次。 */
fun countReversals(positions: List<Double>, threshold: Double = REVERSAL_DP): Int {
    if (positions.size < 3) return 0
    var extreme = positions[0]
    var direction = 0
    var reversals = 0
    for (value in positions.drop(1)) {
        val delta = value - extreme
        if (direction == 0) {
            if (abs(delta) >= threshold) {
                direction = if (delta > 0) 1 else -1
                extreme = value
            }
        } else if (delta * direction > 0) {
            extreme = value // 还在朝同一个方向走
        } else if (abs(delta) >= threshold) {
            reversals++
            direction = -direction
            extreme = value
        }
    }
    return reversals
}

/** 一次拖动：手指按下到松开之间窗口走过的位置（dp），以及用了多久。 */
class Drag(val xs: List<Double>, val ys: List<Double>, val seconds: Double)

/**
 * 用户拖完了窗口：是来回晃，还是只是挪了个地方。窗口几乎没动时返回 null（不值得告诉她）。
 * [atMs] 是墙上的钟。
 */
fun describeDrag(drag: Drag, atMs: Long): Event? {
    if (drag.xs.isEmpty() || drag.ys.isEmpty()) return null
    val reversals = countReversals(drag.xs) + countReversals(drag.ys)
    val fromX = drag.xs.first().roundToInt()
    val fromY = drag.ys.first().roundToInt()
    val toX = drag.xs.last().roundToInt()
    val toY = drag.ys.last().roundToInt()
    if (reversals >= SHAKE_MIN_REVERSALS) {
        // 晃得很快的时候四舍五入会成「0 秒」，读起来像没晃过
        val took = if (drag.seconds < 1.0) "前后不到 1 秒" else "前后 ${formatDuration(drag.seconds)}"
        val detail = "来回掉头了 $reversals 次，$took，最后停在 ($toX, $toY)。"
        return Event(EVENT_WINDOW_SHAKEN, listOf(detail), atMs)
    }
    if (abs(toX - fromX) < MOVE_MIN_DP && abs(toY - fromY) < MOVE_MIN_DP) return null
    return Event(EVENT_WINDOW_MOVED, listOf("从 ($fromX, $fromY) 拖到了 ($toX, $toY)。"), atMs)
}

/** 窗口上能被点到、按到的地方。 */
enum class WindowPart(val label: String) {
    TITLE("标题栏"),
    TEXT("显示文字的地方"),
}

/** 数连着点了几下。每点一下调用 [tap]；隔了 [CLICK_GAP_MS] 没有再点，调用 [finish] 拿结果。 */
class TapCounter {
    private var count = 0
    private var lastAt = 0L
    private var part = WindowPart.TITLE

    /** 又点了一下。[nowMs] 是只增不减的钟。返回这一串现在是第几下。 */
    fun tap(part: WindowPart, nowMs: Long): Int {
        if (count > 0 && nowMs - lastAt > CLICK_GAP_MS) count = 0
        count++
        lastAt = nowMs
        this.part = part
        return count
    }

    /** 这一串点完了：够 [CLICK_MIN] 下就写成一件事，不够就什么都不算。[atMs] 是墙上的钟。 */
    fun finish(atMs: Long): Event? {
        val taps = count
        count = 0
        if (taps < CLICK_MIN) return null
        return Event(EVENT_WINDOW_CLICKED, listOf("一共点了 $taps 下，最后一下点在${part.label}上。"), atMs)
    }
}

/** 用户按住窗口的某个地方 [seconds] 秒才松开。不够 [LONG_PRESS_SECONDS] 时返回 null。 */
fun describePress(part: WindowPart, seconds: Double, atMs: Long): Event? {
    if (seconds < LONG_PRESS_SECONDS) return null
    return Event(EVENT_WINDOW_PRESSED, listOf("按在${part.label}上，按了 ${formatDuration(seconds)}才松开。"), atMs)
}

/**
 * 用户把收起来的窗口重新打开了。[hiddenBySelf]：之前是她自己用动作藏起来的，不是用户收的。
 * [hiddenSeconds]：窗口不见了多久（不知道时为 null）。
 */
fun describeRestored(hiddenBySelf: Boolean, hiddenSeconds: Double?, atMs: Long): Event {
    val who = if (hiddenBySelf) "之前是你自己把窗口藏起来的" else "之前是用户把窗口收起来的"
    val howLong = if (hiddenSeconds == null) "" else "，窗口不见了 ${formatDuration(hiddenSeconds)}"
    return Event(EVENT_WINDOW_RESTORED, listOf("$who$howLong。"), atMs)
}
