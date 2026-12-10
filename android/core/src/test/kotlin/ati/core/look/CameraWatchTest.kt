package ati.core.look

import ati.core.agent.EVENT_CAMERA_GLANCE
import ati.core.llm.LlmImage
import ati.core.llm.MockProvider
import ati.core.log.Logs
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** 摄像头给她看（B2）：固定间隔、三道上限、画面没变跳过。 */
class CameraWatchTest {
    private val flat = IntArray(THUMB_WIDTH * THUMB_HEIGHT) { 100 }
    private val bright = IntArray(THUMB_WIDTH * THUMB_HEIGHT) { 160 }

    @Test
    fun `自己填的间隔 0到60秒 可以带小数`() {
        assertEquals(200, WatchRules.parseInterval("20"))
        assertEquals(370, WatchRules.parseInterval(" 37 "))
        assertEquals(600, WatchRules.parseInterval("60"))
        assertEquals(1, WatchRules.parseInterval("0.1"))
        assertEquals(5, WatchRules.parseInterval(".5"))
        assertEquals(15, WatchRules.parseInterval("1.5"))
        assertEquals(25, WatchRules.parseInterval("2，5"))  // 中文逗号当小数点
        assertEquals(3, WatchRules.parseInterval("0.25"))  // 多的小数四舍五入到 0.1 秒
        assertEquals(600, WatchRules.parseInterval("60.04"))
        for (bad in listOf("", "  ", "0", "0.0", "0.04", "-1", "60.1", "61", "600", "abc", "1.2.3", "99999999999999")) {
            assertNull(WatchRules.parseInterval(bad), bad)
        }
        // 认出来的数一定能用来定规矩
        assertEquals(375, WatchRules(intervalTenths = WatchRules.parseInterval("37.5")!!).intervalTenths)
    }

    @Test
    fun `间隔写给人看`() {
        assertEquals("60", WatchRules.seconds(600))
        assertEquals("0.5", WatchRules.seconds(5))
        assertEquals("37.5", WatchRules.seconds(375))
        assertEquals("0.1", WatchRules.seconds(1))
    }

    @Test
    fun `不到一秒的间隔 也按0点1秒算到点`() {
        val watch = CameraWatch(WatchRules(intervalTenths = 5), startedAtMs = 0)
        assertEquals(500, watch.msUntilDue(0))
        assertIs<Glance.Look>(watch.decide(500, 0, flat))
        assertEquals(400, watch.msUntilDue(600))
        assertTrue("每 0.5 秒看一眼" in watch.facts(600).single())
    }

    @Test
    fun `一打开先等一个间隔 之后每个间隔到一次点`() {
        val watch = CameraWatch(WatchRules(intervalTenths = 300), startedAtMs = 0)
        assertEquals(30_000, watch.msUntilDue(0))
        assertEquals(0, watch.msUntilDue(30_000))
        assertIs<Glance.Look>(watch.decide(30_000, 0, flat))
        assertEquals(30_000, watch.msUntilDue(30_000))
        assertEquals(10_000, watch.msUntilDue(50_000))
    }

    @Test
    fun `画面和上一眼差不多 跳过 不算一眼 关掉这一条就不跳`() {
        val watch = CameraWatch(WatchRules(), 0)
        assertIs<Glance.Look>(watch.decide(60_000, 0, flat))
        val nearly = flat.copyOf().also { it[0] = 140 } // 只有一格变了
        val skip = watch.decide(120_000, 1, nearly)
        assertIs<Glance.Skip>(skip)
        assertEquals(SKIP_SIMILAR, skip.reason)
        assertIs<Glance.Look>(watch.decide(180_000, 1, bright))
        assertEquals(2, watch.looks)
        assertEquals(1, watch.skips)

        watch.rules = WatchRules(skipSimilar = false)
        assertIs<Glance.Look>(watch.decide(240_000, 2, bright))
    }

    @Test
    fun `跳过的那一眼不当成比较的样子`() {
        val watch = CameraWatch(WatchRules(), 0)
        watch.decide(60_000, 0, flat)
        // 她睡着时跳过了一张很不一样的；醒来后再来一张和最初差不多的，还是算差不多
        assertIs<Glance.Skip>(watch.decide(120_000, 1, bright, blocked = "她睡着了"))
        assertIs<Glance.Skip>(watch.decide(180_000, 1, flat))
    }

    @Test
    fun `睡着 暂停 上一眼还没看完 这一眼跳过`() {
        val watch = CameraWatch(WatchRules(), 0)
        val asleep = watch.decide(60_000, 0, flat, blocked = "她睡着了，这一眼没看。")
        assertIs<Glance.Skip>(asleep)
        assertEquals("她睡着了，这一眼没看。", asleep.reason)
        val busy = watch.decide(120_000, 0, flat, busy = true)
        assertIs<Glance.Skip>(busy)
        assertEquals(SKIP_BUSY, busy.reason)
        assertEquals(0, watch.looks)
    }

    @Test
    fun `看够了一天的 开得太久了 就停`() {
        val watch = CameraWatch(WatchRules(dailyLimit = 3, maxMinutes = 5), 0)
        val full = watch.decide(60_000, 3, flat)
        assertIs<Glance.Stop>(full)
        assertTrue("每天的上限（3 眼）" in full.reason)
        assertNull(watch.stopReason(299_000, 0))
        val long = watch.decide(300_000, 0, flat)
        assertIs<Glance.Stop>(long)
        assertTrue("5 分钟" in long.reason)
    }

    @Test
    fun `上限不合法的设不进去`() {
        assertFailsWith<IllegalArgumentException> { WatchRules(intervalTenths = 0) }
        assertFailsWith<IllegalArgumentException> { WatchRules(intervalTenths = 601) }
        assertFailsWith<IllegalArgumentException> { WatchRules(dailyLimit = 0) }
        assertFailsWith<IllegalArgumentException> { WatchRules(maxMinutes = 1000) }
    }

    @Test
    fun `小样 每格平均灰度 比较变没变`() {
        val width = 32
        val height = 24
        val pixels = IntArray(width * height) { i -> if (i % width < width / 2) 0xFF000000.toInt() else 0xFFFFFFFF.toInt() }
        val thumb = thumbnail(pixels, width, height)
        assertEquals(THUMB_WIDTH * THUMB_HEIGHT, thumb.size)
        assertEquals(0, thumb[0])
        assertEquals(255, thumb[THUMB_WIDTH - 1])
        assertEquals(0.0, thumbDifference(thumb, thumb))
        assertTrue(similar(thumb, thumb))
        assertTrue(!similar(flat, bright))
    }

    @Test
    fun `看一眼 结果是一个摄像头的事件 带着第几眼和只是资料`() {
        val watch = CameraWatch(WatchRules(), 0)
        watch.decide(60_000, 0, flat)
        val result = Looker(Logs().logger("t")).glance(LlmImage("image/jpeg", "AAAA"), watch.facts(60_000), MockProvider())
        assertTrue(result.ok)
        val event = result.event!!
        assertEquals(EVENT_CAMERA_GLANCE, event.type)
        assertTrue(event.details.first().startsWith("这是这次开着摄像头以来的第 1 眼"))
        assertTrue(LOOK_NOTICE in event.details)
    }

    @Test
    fun `没选看图模型 不看`() {
        val result = Looker(Logs().logger("t")).glance(LlmImage("image/jpeg", "AAAA"), emptyList(), null)
        assertEquals(LOOK_VISION_NOT_READY, result.code)
        assertTrue("摄像头" in result.message)
    }
}
