package ati.core.body

import ati.core.agent.EVENT_WINDOW_CLICKED
import ati.core.agent.EVENT_WINDOW_MOVED
import ati.core.agent.EVENT_WINDOW_PRESSED
import ati.core.agent.EVENT_WINDOW_RESTORED
import ati.core.agent.EVENT_WINDOW_SHAKEN
import ati.core.agent.EVENT_APP_STARTED
import ati.core.agent.EVENT_SCHEDULED_WAKE
import ati.core.agent.EVENT_USER_RETURNED
import ati.core.agent.Event
import ati.core.agent.describeEvent
import ati.core.agent.primaryType
import java.time.ZoneId
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull

class GesturesTest {

    @Test
    fun `掉头要走够一段才算 手抖不算`() {
        assertEquals(0, countReversals(emptyList()))
        assertEquals(0, countReversals(listOf(0.0, 50.0, 100.0)), "一路往一边走")
        assertEquals(1, countReversals(listOf(0.0, 50.0, 0.0)))
        assertEquals(3, countReversals(listOf(0.0, 40.0, 0.0, 40.0, 0.0)))
        assertEquals(0, countReversals(listOf(0.0, 50.0, 40.0, 55.0, 45.0, 90.0)), "往回不到 24dp 的不算")
        assertEquals(0, countReversals(listOf(0.0, 10.0, 0.0, 10.0, 0.0)), "来回的幅度太小")
        assertEquals(1, countReversals(listOf(0.0, 10.0, 20.0, 30.0, 22.0, 14.0, 5.0)), "慢慢往回走，攒够了也算")
    }

    @Test
    fun `拖着来回晃 和只是挪了个地方 分得开`() {
        val shaken = describeDrag(Drag(listOf(100.0, 160.0, 100.0, 160.0, 110.0), listOf(500.0, 500.0, 502.0, 500.0, 501.0), 1.4), 7)
        assertNotNull(shaken)
        assertEquals(EVENT_WINDOW_SHAKEN, shaken.type)
        assertEquals("来回掉头了 3 次，前后 1 秒，最后停在 (110, 501)。", shaken.details.single())
        assertEquals(7, shaken.atMs)

        val quick = describeDrag(Drag(listOf(100.0, 160.0, 100.0, 160.0), listOf(500.0, 500.0, 500.0, 500.0), 0.4), 7)
        assertNotNull(quick)
        assertEquals("来回掉头了 2 次，前后不到 1 秒，最后停在 (160, 500)。", quick.details.single(), "晃得很快时不写成「0 秒」")

        val moved = describeDrag(Drag(listOf(100.0, 120.0, 180.0), listOf(500.0, 420.0, 300.0), 0.8), 7)
        assertNotNull(moved)
        assertEquals(EVENT_WINDOW_MOVED, moved.type)
        assertEquals("从 (100, 500) 拖到了 (180, 300)。", moved.details.single())
    }

    @Test
    fun `横着竖着的掉头加在一起算`() {
        val event = describeDrag(Drag(listOf(0.0, 40.0, 0.0, 0.0, 0.0), listOf(0.0, 0.0, 0.0, 40.0, 0.0), 1.0), 0)
        assertEquals(EVENT_WINDOW_SHAKEN, event?.type)
    }

    @Test
    fun `几乎没动的不告诉她`() {
        assertNull(describeDrag(Drag(listOf(100.0, 103.0), listOf(500.0, 496.0), 0.3), 0))
        assertNull(describeDrag(Drag(emptyList(), emptyList(), 0.0), 0))
        assertNotNull(describeDrag(Drag(listOf(100.0, 100.0), listOf(500.0, 510.0), 0.3), 0))
    }

    @Test
    fun `连着点三下以上才算 隔久了重新数`() {
        val taps = TapCounter()
        assertEquals(1, taps.tap(WindowPart.TITLE, 0))
        assertEquals(2, taps.tap(WindowPart.TITLE, 300))
        assertNull(taps.finish(9), "两下不算")

        taps.tap(WindowPart.TEXT, 2000)
        taps.tap(WindowPart.TEXT, 2600)
        taps.tap(WindowPart.TITLE, 3300)
        assertEquals(4, taps.tap(WindowPart.TEXT, 3900))
        val event = taps.finish(9)
        assertNotNull(event)
        assertEquals(EVENT_WINDOW_CLICKED, event.type)
        assertEquals("一共点了 4 下，最后一下点在显示文字的地方上。", event.details.single())
        assertEquals(9, event.atMs)
        assertNull(taps.finish(9), "报过就清零")

        taps.tap(WindowPart.TITLE, 10_000)
        taps.tap(WindowPart.TITLE, 10_300)
        assertEquals(1, taps.tap(WindowPart.TITLE, 11_100), "隔了 0.8 秒，重新数")
    }

    @Test
    fun `按住够久才算`() {
        assertNull(describePress(WindowPart.TITLE, 1.2, 0))
        val event = describePress(WindowPart.TITLE, 2.4, 5)
        assertEquals(EVENT_WINDOW_PRESSED, event?.type)
        assertEquals("按在标题栏上，按了 2 秒才松开。", event?.details?.single())
    }

    @Test
    fun `重新打开窗口 说清楚之前是谁收的`() {
        val byUser = describeRestored(hiddenBySelf = false, hiddenSeconds = 125.0, atMs = 1)
        assertEquals(EVENT_WINDOW_RESTORED, byUser.type)
        assertEquals("之前是用户把窗口收起来的，窗口不见了 2 分 5 秒。", byUser.details.single())
        assertEquals("之前是你自己把窗口藏起来的。", describeRestored(true, null, 1).details.single())
    }
}

class EventsTest {

    @Test
    fun `几件事合成一次时 算最要紧的那一种`() {
        fun types(vararg names: String) = primaryType(names.map { Event(it) })
        assertEquals(EVENT_APP_STARTED, types(EVENT_SCHEDULED_WAKE, EVENT_APP_STARTED, EVENT_WINDOW_SHAKEN))
        assertEquals(EVENT_WINDOW_RESTORED, types(EVENT_WINDOW_CLICKED, EVENT_WINDOW_RESTORED))
        assertEquals(EVENT_WINDOW_SHAKEN, types(EVENT_WINDOW_MOVED, EVENT_SCHEDULED_WAKE, EVENT_WINDOW_SHAKEN))
        assertEquals(EVENT_SCHEDULED_WAKE, types(EVENT_USER_RETURNED, EVENT_WINDOW_MOVED, EVENT_SCHEDULED_WAKE))
        assertEquals(EVENT_WINDOW_MOVED, types(EVENT_USER_RETURNED, EVENT_WINDOW_MOVED))
        assertEquals(EVENT_SCHEDULED_WAKE, primaryType(emptyList()))
    }

    @Test
    fun `一件事写成一行 时间 发生了什么 程序补充的事实`() {
        val zone = ZoneId.of("Asia/Shanghai")
        // 2026-12-08 20:15:30（北京时间）
        val at = 1_796_732_130_000L
        assertEquals("20:15:30 用户拖着窗口来回晃。", describeEvent(Event(EVENT_WINDOW_SHAKEN, atMs = at), zone))
        assertEquals(
            "20:15:30 用户把窗口挪了个地方。 从 (1, 2) 拖到了 (3, 4)。",
            describeEvent(Event(EVENT_WINDOW_MOVED, listOf("从 (1, 2) 拖到了 (3, 4)。"), at), zone),
        )
    }
}
