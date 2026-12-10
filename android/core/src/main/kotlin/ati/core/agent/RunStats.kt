package ati.core.agent

import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/**
 * 这一次运行的数（给主界面的「运行状态」看）：开了多久、她想了几轮、向模型发了几次请求、用了多少 token。
 *
 * 只记数，不记说了什么。程序退出就清零（和电脑版一样，只算「本次运行」）。
 * 挂在 [Agent] 上当监听用；都在主线程里。
 */
class RunStats(
    private val clockMs: () -> Long = System::currentTimeMillis,
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) : Agent.Listener {
    val startedMs: Long = clockMs()

    /** 结束了的轮数；其中你发话引起的、她自己醒来的、没得到有效决定的 */
    var turns = 0
        private set
    var userTurns = 0
        private set
    var autonomousTurns = 0
        private set
    var failedTurns = 0
        private set

    /** 向模型发的请求（包括重试和改正） */
    var requests = 0
        private set

    var promptTokens = 0L
        private set
    var completionTokens = 0L
        private set
    var cachedTokens = 0L
        private set

    /** 「给她看」时单独的看图或摘录调用了几次（不算在上面的请求里） */
    var looks = 0
        private set

    fun looked() {
        looks++
    }

    override fun requestSent(turn: Turn) {
        requests++
    }

    override fun turnFinished(turn: Turn) {
        turns++
        if (turn.event in USER_TURN_EVENTS) userTurns++ else autonomousTurns++
        if (turn.decision == null) failedTurns++
        // 测试后端报的「用量」只是字数，不是真的 token：不算进去
        if (turn.provider.startsWith("mock/")) return
        promptTokens += turn.promptTokens
        completionTokens += turn.completionTokens
        cachedTokens += turn.cachedTokens
    }

    /** 给人看的几行。 */
    fun describe(nowMs: Long = clockMs()): List<String> {
        val started = DateTimeFormatter.ofPattern("MM-dd HH:mm").format(Instant.ofEpochMilli(startedMs).atZone(zone()))
        val lines = ArrayList<String>()
        lines.add("已经运行 ${uptime(nowMs - startedMs)}（$started 开始）")
        val failed = if (failedTurns > 0) "，其中 $failedTurns 轮没得到有效的决定" else ""
        lines.add("她想了 $turns 轮（你发话引起的 $userTurns 轮，她自己醒来的 $autonomousTurns 轮）$failed")
        lines.add("向模型发了 $requests 次请求（包括重试和改正）")
        if (promptTokens + completionTokens > 0) {
            val cached = if (cachedTokens > 0 && promptTokens > 0) "，输入里缓存命中 ${"%,d".format(cachedTokens)}（${cachedTokens * 100 / promptTokens}%）" else ""
            lines.add("token：输入 ${"%,d".format(promptTokens)}$cached，输出 ${"%,d".format(completionTokens)}")
        } else {
            lines.add("token：还没有（测试后端不算；有的服务也不告诉用了多少）")
        }
        if (looks > 0) lines.add("给她看东西时另外调用了 $looks 次看图或摘录（token 不算在上面）")
        return lines
    }

    companion object {
        /** 「2 小时 5 分」「3 分」「不到 1 分钟」「1 天 2 小时」 */
        fun uptime(ms: Long): String {
            val minutes = maxOf(0L, ms) / 60_000
            if (minutes < 1) return "不到 1 分钟"
            val days = minutes / (24 * 60)
            val hours = minutes / 60 % 24
            val rest = minutes % 60
            return when {
                days > 0 -> "$days 天 $hours 小时"
                hours > 0 -> "$hours 小时 $rest 分"
                else -> "$rest 分"
            }
        }
    }
}
