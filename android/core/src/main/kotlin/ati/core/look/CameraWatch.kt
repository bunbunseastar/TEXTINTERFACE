package ati.core.look

import java.math.BigDecimal
import java.math.RoundingMode
import kotlin.math.abs

/*
 * 摄像头给她看（B2）：什么时候看一眼、什么时候跳过、什么时候停。
 *
 * 用户 2026-12-09 定的是「固定间隔一直看」：开着的时候每隔一段看一眼，交给看图模型，描述交给她，她自己决定说不说话。
 * 为了不变成无限循环调用模型，有三道上限，都能在摄像头那一页调：
 * - 间隔：默认 60 秒，0.1–60 秒，可以带一位小数（用户 2026-12-10 改的：原来是 20–600 秒的整数）；上一眼没看完不看下一眼；
 * - 每天最多看几眼：默认 200；
 * - 一次最长看多久：默认 60 分钟，到了就停。
 * 另外，画面和上一眼几乎一样时跳过（不花钱；可以关掉这一条）。她睡着、程序暂停、上一眼还没看完时也跳过。
 *
 * 这里只做判断，不碰摄像头、不存画面：画面只用来算一张 16×12 的灰度小样（[thumbnail]），比较完就丢。
 */

data class WatchRules(
    /** 多久看一眼，单位是 0.1 秒（600 就是 60 秒） */
    val intervalTenths: Int = DEFAULT_INTERVAL_TENTHS,
    val dailyLimit: Int = DEFAULT_DAILY_GLANCES,
    val maxMinutes: Int = DEFAULT_MAX_MINUTES,
    /** 画面和上一眼几乎一样时跳过 */
    val skipSimilar: Boolean = true,
) {
    init {
        require(intervalTenths in MIN_INTERVAL_TENTHS..MAX_INTERVAL_TENTHS) { "间隔不合法：${seconds(intervalTenths)} 秒" }
        require(dailyLimit in 1..MAX_DAILY_GLANCES) { "每天上限不合法：$dailyLimit" }
        require(maxMinutes in MIN_MAX_MINUTES..MAX_MAX_MINUTES) { "一次最长不合法：$maxMinutes 分钟" }
    }

    companion object {
        const val DEFAULT_INTERVAL_TENTHS = 600
        const val MIN_INTERVAL_TENTHS = 1
        const val MAX_INTERVAL_TENTHS = 600
        const val DEFAULT_DAILY_GLANCES = 200
        const val MAX_DAILY_GLANCES = 2000
        const val DEFAULT_MAX_MINUTES = 60
        const val MIN_MAX_MINUTES = 5
        const val MAX_MAX_MINUTES = 240

        /** 调间隔时的几档（单位 0.1 秒：0.1、0.5、1、2、3、5、10、15、20、30、45、60 秒） */
        val INTERVAL_STEPS: List<Int> = listOf(1, 5, 10, 20, 30, 50, 100, 150, 200, 300, 450, 600)

        /**
         * 用户自己填的间隔（秒，可以带小数；中文逗号、句号也认作小数点）→ 单位 0.1 秒。
         * 多于一位的小数四舍五入到 0.1 秒；四舍五入以后不在 [MIN_INTERVAL_TENTHS]–[MAX_INTERVAL_TENTHS] 里的、
         * 不是数的，都是 null。
         */
        fun parseInterval(text: String): Int? {
            val cleaned = text.trim().replace('，', '.').replace(',', '.').replace('。', '.')
            if (cleaned.isEmpty() || cleaned.length > 12) return null
            val number = cleaned.toBigDecimalOrNull() ?: return null
            val tenths = number.setScale(1, RoundingMode.HALF_UP).movePointRight(1)
            if (tenths < BigDecimal(MIN_INTERVAL_TENTHS) || tenths > BigDecimal(MAX_INTERVAL_TENTHS)) return null
            return tenths.toInt()
        }

        /** 0.1 秒为单位的数写成给人看的秒数：600 → "60"，5 → "0.5"，375 → "37.5"。 */
        fun seconds(tenths: Int): String = if (tenths % 10 == 0) "${tenths / 10}" else "${tenths / 10}.${tenths % 10}"
    }
}

/** 到点了这一次怎么办。 */
sealed class Glance {
    /** 看：把这一帧交给看图模型 */
    object Look : Glance()

    /** 这一次不看，下一次照常（[reason] 给用户看） */
    class Skip(val reason: String) : Glance()

    /** 停：关掉摄像头（[reason] 给用户看，也告诉她） */
    class Stop(val reason: String) : Glance()
}

const val SKIP_SIMILAR = "画面和上一眼差不多，这一眼跳过了（不花钱）。"
const val SKIP_BUSY = "上一眼还没看完，这一眼跳过了。"

/**
 * 一次「开着摄像头给她看」：从打开到关掉。时间都是只增不减的钟（毫秒）。
 * [usedToday] 由外面传进来（存在设置里、过了零点清零），这里只判断。
 */
class CameraWatch(var rules: WatchRules, private val startedAtMs: Long) {

    /** 上一次「到点」的时间（不管看没看）。还没有时是 null：一打开先等一个间隔，让用户先对好镜头。 */
    private var lastTickMs: Long? = null

    /** 上一眼（真的交出去的那一眼）的小样 */
    private var lastLooked: IntArray? = null

    /** 这一次一共看了几眼、跳过了几次 */
    var looks: Int = 0
        private set
    var skips: Int = 0
        private set

    /** 到下一次看还有多少毫秒（0 表示到点了）。 */
    fun msUntilDue(nowMs: Long): Long {
        val from = lastTickMs ?: startedAtMs
        return maxOf(0L, from + rules.intervalTenths * 100L - nowMs)
    }

    /** 这一次开了多久（毫秒）。 */
    fun elapsedMs(nowMs: Long): Long = nowMs - startedAtMs

    /** 不管到没到点，现在该不该停（开得太久、今天看够了）。 */
    fun stopReason(nowMs: Long, usedToday: Int): String? = when {
        usedToday >= rules.dailyLimit -> "今天已经看了 $usedToday 眼，到了每天的上限（${rules.dailyLimit} 眼），摄像头关了。"
        elapsedMs(nowMs) >= rules.maxMinutes * 60_000L -> "这一次已经开了 ${rules.maxMinutes} 分钟，到了一次最长的时间，摄像头关了。"
        else -> null
    }

    /**
     * 到点了：看不看这一帧。[thumb] 是这一帧的小样（[thumbnail]）；[blocked] 是外面说的「现在不能看」的原因
     * （她睡着了、暂停了；没有就是 null）；[busy] 表示上一眼还在看。
     */
    fun decide(nowMs: Long, usedToday: Int, thumb: IntArray, blocked: String? = null, busy: Boolean = false): Glance {
        stopReason(nowMs, usedToday)?.let { return Glance.Stop(it) }
        lastTickMs = nowMs
        val skip = when {
            busy -> SKIP_BUSY
            blocked != null -> blocked
            rules.skipSimilar && lastLooked?.let { similar(it, thumb) } == true -> SKIP_SIMILAR
            else -> null
        }
        if (skip != null) {
            skips++
            return Glance.Skip(skip)
        }
        lastLooked = thumb
        looks++
        return Glance.Look
    }

    /** 交给她的事实：第几眼、开了多久。不含画面内容。 */
    fun facts(nowMs: Long): List<String> {
        val minutes = elapsedMs(nowMs) / 60_000
        return listOf(
            "这是这次开着摄像头以来的第 $looks 眼（每 ${WatchRules.seconds(rules.intervalTenths)} 秒看一眼，画面没怎么变的那几眼不给你看）；" +
                "摄像头开了 ${if (minutes < 1) "不到 1" else minutes.toString()} 分钟。",
        )
    }
}

/** 小样的宽、高 */
const val THUMB_WIDTH = 16
const val THUMB_HEIGHT = 12

/** 两张小样每一格平均差多少（0–255）算「差不多」 */
const val SIMILAR_THRESHOLD = 6.0

/**
 * 从一帧画面算小样：把 [pixels]（[width]×[height]，ARGB）分成 16×12 格，每格取平均灰度（0–255）。
 * 只用来比较「变没变」，算完画面就丢。
 */
fun thumbnail(pixels: IntArray, width: Int, height: Int): IntArray {
    require(width > 0 && height > 0 && pixels.size >= width * height) { "画面大小不对" }
    val sums = LongArray(THUMB_WIDTH * THUMB_HEIGHT)
    val counts = IntArray(THUMB_WIDTH * THUMB_HEIGHT)
    for (y in 0 until height) {
        val cy = y * THUMB_HEIGHT / height
        for (x in 0 until width) {
            val p = pixels[y * width + x]
            val gray = (((p shr 16) and 0xFF) * 299 + ((p shr 8) and 0xFF) * 587 + (p and 0xFF) * 114) / 1000
            val cell = cy * THUMB_WIDTH + x * THUMB_WIDTH / width
            sums[cell] += gray.toLong()
            counts[cell]++
        }
    }
    return IntArray(sums.size) { if (counts[it] == 0) 0 else (sums[it] / counts[it]).toInt() }
}

/** 两张小样每一格平均差多少。 */
fun thumbDifference(a: IntArray, b: IntArray): Double {
    require(a.size == b.size) { "小样大小不一样" }
    if (a.isEmpty()) return 0.0
    var total = 0L
    for (i in a.indices) total += abs(a[i] - b[i])
    return total.toDouble() / a.size
}

fun similar(a: IntArray, b: IntArray): Boolean = a.size == b.size && thumbDifference(a, b) < SIMILAR_THRESHOLD
