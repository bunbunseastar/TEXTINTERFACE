package ati.core.agent

import java.time.ZoneOffset
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** 「运行状态」的数：只数轮数、请求和 token，不记说了什么。 */
class RunStatsTest {
    private var now = 1_765_000_000_000L
    private val stats = RunStats(clockMs = { now }, zone = { ZoneOffset.UTC })

    private fun turn(event: String, decided: Boolean, prompt: Int = 0, completion: Int = 0, cached: Int = 0): Turn =
        Turn(1, event, listOf("不该出现在运行状态里的话"), emptyList(), now).apply {
            if (decided) decision = ModelDecision(emptyList())
            promptTokens = prompt
            completionTokens = completion
            cachedTokens = cached
        }

    @Test
    fun `刚开始 什么都是零`() {
        val lines = stats.describe()
        assertEquals("已经运行 不到 1 分钟（12-06 05:46 开始）", lines[0])
        assertEquals("她想了 0 轮（你发话引起的 0 轮，她自己醒来的 0 轮）", lines[1])
        assertEquals("向模型发了 0 次请求（包括重试和改正）", lines[2])
        assertTrue(lines[3].startsWith("token：还没有"))
    }

    @Test
    fun `数轮数 请求和 token 分得清谁引起的 没成的也算上`() {
        val first = turn(EVENT_USER_MESSAGE, decided = true, prompt = 1200, completion = 80, cached = 600)
        stats.requestSent(first)
        stats.turnFinished(first)
        val second = turn(EVENT_SCHEDULED_WAKE, decided = false)
        stats.requestSent(second)
        stats.requestSent(second)
        stats.turnFinished(second)
        now += (2 * 60 + 5) * 60_000L

        assertEquals(2, stats.turns)
        assertEquals(1, stats.failedTurns)
        assertEquals(3, stats.requests)
        val lines = stats.describe()
        assertEquals("已经运行 2 小时 5 分（12-06 05:46 开始）", lines[0])
        assertEquals("她想了 2 轮（你发话引起的 1 轮，她自己醒来的 1 轮），其中 1 轮没得到有效的决定", lines[1])
        assertEquals("向模型发了 3 次请求（包括重试和改正）", lines[2])
        assertEquals("token：输入 1,200，输入里缓存命中 600（50%），输出 80", lines[3])
        assertTrue(lines.none { "不该出现" in it })
    }

    @Test
    fun `测试后端报的用量不算 token`() {
        val mock = turn(EVENT_USER_MESSAGE, decided = true, prompt = 9000, completion = 90).apply { provider = "mock/mock-echo" }
        stats.turnFinished(mock)
        assertEquals(1, stats.turns)
        assertEquals(0L, stats.promptTokens)
        assertTrue(stats.describe()[3].startsWith("token：还没有"))
    }

    @Test
    fun `开了好几天`() {
        assertEquals("1 天 2 小时", RunStats.uptime((26 * 60 + 30) * 60_000L))
        assertEquals("3 分", RunStats.uptime(3 * 60_000L + 59_000L))
    }
}
