package ati.core.agent

import ati.core.FakeMain
import ati.core.actions.ActionResult
import ati.core.actions.Codes
import ati.core.actions.FakeWindow
import ati.core.actions.Status
import ati.core.body.TerminalBody
import ati.core.log.Logs
import ati.core.log.Record
import ati.core.log.Sink
import java.time.ZoneId
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** 2026-12-08 20:15:30（北京时间） */
private const val START = 1_796_732_130_000L

private class SchedulerRig(
    settings: AutonomySettings = AutonomySettings(),
    val store: AutonomyStore = MemoryAutonomyStore(),
    startAt: Long = START,
    var present: Boolean = true,
    private val followUp: Set<String> = emptySet(),
) {
    val loop = FakeMain()
    val window = FakeWindow()
    val body = TerminalBody().also { it.windowController = window }
    val records = mutableListOf<Record>()
    val logs = Logs().apply { addSink(Sink { records.add(it) }) }
    private val base = startAt

    /** 墙上的钟跟着假主线程的钟走 */
    val wall: Long get() = base + loop.now
    val wakes = mutableListOf<List<Event>>()
    var changes = 0
    private var number = 0
    var mayReappear = false

    val scheduler = newScheduler(settings)

    fun newScheduler(settings: AutonomySettings = AutonomySettings()): Scheduler =
        Scheduler(
            body, settings, loop, logs.logger("ati.scheduler"), store,
            wallClockMs = { wall }, zone = { ZoneId.of("Asia/Shanghai") }, present = { present }, followUpActions = followUp,
            mayReappear = { mayReappear },
        ).also { made ->
            made.onWake = { wakes.add(it) }
            made.addListener(object : Scheduler.Listener {
                override fun statusChanged() {
                    changes++
                }
            })
        }

    fun turn(event: String = EVENT_SCHEDULED_WAKE, nextWake: Double? = null, failure: String? = null, decided: Boolean = true): Turn {
        val turn = Turn(++number, event, if (event == EVENT_USER_MESSAGE) listOf("在吗") else emptyList(), emptyList(), wall)
        if (failure == null && decided) turn.decision = ModelDecision(emptyList(), nextWake)
        turn.failure = failure
        turn.finished = true
        return turn
    }

    fun finish(event: String = EVENT_SCHEDULED_WAKE, nextWake: Double? = null, failure: String? = null) =
        scheduler.onTurnFinished(turn(event, nextWake, failure))

    fun minutes(count: Int) = loop.advance(count * 60_000L)

    fun seconds(count: Int) = loop.advance(count * 1000L)

    val lastTypes: List<String> get() = wakes.last().map { it.type }
}

class SchedulerTest {

    // ---- 安排下一次 ----

    @Test
    fun `她没说多久以后醒 就按默认间隔 到点叫醒她 并且告诉她为什么醒`() {
        val rig = SchedulerRig()
        rig.finish()
        val status = rig.scheduler.status()
        assertEquals(rig.wall + 300_000, status.nextWakeAtMs)
        assertNull(status.blocked)

        rig.seconds(299)
        assertTrue(rig.wakes.isEmpty())
        rig.seconds(1)
        val event = rig.wakes.single().single()
        assertEquals(EVENT_SCHEDULED_WAKE, event.type)
        assertEquals(rig.wall, event.atMs)
        assertEquals("上一次（20:15:30）你没有写 next_wake_seconds，按默认间隔 5 分钟。", event.details.single())
        assertNull(rig.scheduler.status().nextWakeAtMs, "叫醒之后要等这一轮结束才排下一次")
    }

    @Test
    fun `她自己说的间隔 限制在用户允许的范围里 并且如实告诉她`() {
        val rig = SchedulerRig()
        rig.finish(nextWake = 120.0)
        assertEquals(rig.wall + 120_000, rig.scheduler.status().nextWakeAtMs)
        assertEquals("上一次（20:15:30）你建议 2 分钟后醒来。", rig.scheduler.status().nextWakeReason)

        rig.finish(nextWake = 5.0)
        assertEquals(rig.wall + 60_000, rig.scheduler.status().nextWakeAtMs)
        assertEquals("上一次（20:15:30）你建议 5 秒后醒来，短于允许的最短间隔，按 1 分钟。", rig.scheduler.status().nextWakeReason)

        rig.finish(nextWake = 86_400.0)
        assertEquals(rig.wall + 3_600_000, rig.scheduler.status().nextWakeAtMs)
        assertEquals("上一次（20:15:30）你建议 24 小时后醒来，长于允许的最长间隔，按 1 小时。", rig.scheduler.status().nextWakeReason)
    }

    @Test
    fun `用户消息那一轮结束 也重新计时`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.minutes(4)
        rig.finish(EVENT_USER_MESSAGE, nextWake = 600.0)
        rig.minutes(9)
        assertTrue(rig.wakes.isEmpty())
        rig.minutes(1)
        assertEquals(1, rig.wakes.size)
    }

    @Test
    fun `自己醒来连着没回上来 间隔一次次加倍 到最长为止 成功一次就恢复`() {
        val rig = SchedulerRig()
        rig.finish(failure = Agent.FAILURE_MODEL_ERROR)
        assertEquals(rig.wall + 600_000, rig.scheduler.status().nextWakeAtMs)
        assertTrue("已经连续 1 次" in rig.scheduler.status().nextWakeReason)
        rig.finish(failure = Agent.FAILURE_INVALID_OUTPUT)
        assertEquals(rig.wall + 1_200_000, rig.scheduler.status().nextWakeAtMs)
        repeat(5) { rig.finish(failure = Agent.FAILURE_MODEL_ERROR) }
        assertEquals(rig.wall + 3_600_000, rig.scheduler.status().nextWakeAtMs, "不会超过最长间隔")
        rig.finish()
        assertEquals(rig.wall + 300_000, rig.scheduler.status().nextWakeAtMs)
    }

    @Test
    fun `让给用户 暂停 被限制 这几种不算她没回上来`() {
        val rig = SchedulerRig()
        for (reason in listOf(Agent.FAILURE_YIELDED, Agent.FAILURE_PAUSED, "${Agent.FAILURE_AUTONOMY_BLOCKED}：免打扰中")) {
            rig.finish(failure = reason)
            assertEquals(rig.wall + 300_000, rig.scheduler.status().nextWakeAtMs, reason)
        }
    }

    @Test
    fun `用户消息那一轮没回上来 按默认间隔 不加倍`() {
        val rig = SchedulerRig()
        rig.finish(EVENT_USER_MESSAGE, failure = Agent.FAILURE_MODEL_ERROR)
        assertEquals(rig.wall + 300_000, rig.scheduler.status().nextWakeAtMs)
        assertEquals("上一次（20:15:30）的事件没有得到你的回应，按默认间隔 5 分钟。", rig.scheduler.status().nextWakeReason)
    }

    // ---- 打开程序 ----

    @Test
    fun `用户打开程序 叫醒她一次 设置里可以关`() {
        val rig = SchedulerRig()
        rig.scheduler.appStarted()
        assertTrue(rig.wakes.isEmpty(), "等启动的事都做完再叫")
        rig.loop.runDue()
        assertEquals(listOf(EVENT_APP_STARTED), rig.lastTypes)

        val quiet = SchedulerRig(AutonomySettings(wakeOnStart = false))
        quiet.scheduler.appStarted()
        quiet.loop.runDue()
        assertTrue(quiet.wakes.isEmpty())
        assertEquals(quiet.wall + 300_000, quiet.scheduler.status().nextWakeAtMs)
        assertEquals("程序启动后的第一次唤醒。", quiet.scheduler.status().nextWakeReason)
    }

    @Test
    fun `被系统杀掉又拉起来 不为这个叫醒她 照默认间隔接着排`() {
        val rig = SchedulerRig()
        rig.scheduler.restartedBySystem()
        rig.loop.runDue()
        assertTrue(rig.wakes.isEmpty())
        rig.minutes(5)
        assertEquals("程序被系统重新启动之后的第一次唤醒。", rig.wakes.single().single().details.single())
    }

    // ---- 用户动了窗口 ----

    @Test
    fun `用户晃了窗口 等几秒叫醒她 这期间的几下合成一次`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, listOf("晃"), rig.wall))
        rig.seconds(1)
        rig.scheduler.publish(Event(EVENT_WINDOW_CLICKED, listOf("点"), rig.wall))
        rig.seconds(1)
        assertTrue(rig.wakes.isEmpty())
        rig.seconds(1)
        assertEquals(listOf(EVENT_WINDOW_SHAKEN, EVENT_WINDOW_CLICKED), rig.lastTypes, "不另外加一条「到时间了」")
        assertTrue(rig.scheduler.takePending().isEmpty())
    }

    @Test
    fun `用户一直动窗口 也不会连着调用模型 两次之间至少隔最短间隔`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, atMs = rig.wall))
        rig.seconds(3)
        assertEquals(1, rig.wakes.size)
        rig.finish(EVENT_WINDOW_SHAKEN)

        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, atMs = rig.wall))
        rig.seconds(30)
        rig.scheduler.publish(Event(EVENT_WINDOW_CLICKED, atMs = rig.wall))
        rig.seconds(29)
        assertEquals(1, rig.wakes.size, "离上一次还不到一分钟")
        rig.seconds(1)
        assertEquals(2, rig.wakes.size)
        assertEquals(listOf(EVENT_WINDOW_SHAKEN, EVENT_WINDOW_CLICKED), rig.lastTypes)
    }

    @Test
    fun `只是挪了个地方 不单独叫醒 下一次醒来时一并告诉她`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.publish(Event(EVENT_WINDOW_MOVED, listOf("挪"), rig.wall))
        rig.minutes(4)
        assertTrue(rig.wakes.isEmpty())
        rig.minutes(1)
        assertEquals(listOf(EVENT_WINDOW_MOVED, EVENT_SCHEDULED_WAKE), rig.lastTypes)
    }

    @Test
    fun `赶上用户发消息 攒着的事交给那一轮 不再为它单独叫醒`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, atMs = rig.wall))
        assertEquals(listOf(EVENT_WINDOW_SHAKEN), rig.scheduler.takePending().map { it.type })
        rig.seconds(10)
        assertTrue(rig.wakes.isEmpty())
        assertNull(rig.scheduler.status().nextWakeAtMs)
        rig.finish(EVENT_USER_MESSAGE)
        assertNotNull(rig.scheduler.status().nextWakeAtMs)
    }

    @Test
    fun `一轮结束时还有没告诉她的事 很快再叫她`() {
        val rig = SchedulerRig()
        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, atMs = rig.wall))
        rig.seconds(3)
        assertEquals(1, rig.wakes.size)
        rig.seconds(10)
        rig.scheduler.publish(Event(EVENT_WINDOW_PRESSED, atMs = rig.wall)) // 她还在处理上一次
        rig.seconds(5)
        rig.finish(EVENT_WINDOW_SHAKEN, nextWake = 1800.0)
        rig.seconds(44)
        assertEquals(1, rig.wakes.size, "离上一次叫醒还不到一分钟")
        rig.seconds(1)
        assertEquals(2, rig.wakes.size, "离上一次叫醒满一分钟就叫，不等半小时")
        assertEquals(listOf(EVENT_WINDOW_PRESSED), rig.lastTypes)
    }

    // ---- 回想之后、到了日子 ----

    private fun SchedulerRig.finishWith(vararg actions: Pair<String, Boolean>, event: String = EVENT_USER_MESSAGE, details: List<String> = emptyList()) {
        val turn = Turn(1000 + wakes.size, event, if (event == EVENT_USER_MESSAGE) listOf("还记得吗") else emptyList(), details, wall)
        turn.decision = ModelDecision(actions.map { mapOf("action" to it.first) }, 1800.0)
        turn.results = actions.mapIndexed { index, (name, ok) ->
            ActionResult(1, index, name, if (ok) Status.OK else Status.INVALID, if (ok) Codes.OK else Codes.INVALID_PARAMS)
        }
        turn.finished = true
        scheduler.onTurnFinished(turn)
    }

    @Test
    fun `她用了 recall 几秒后再叫醒她一次看结果 那一次不再接着叫`() {
        val rig = SchedulerRig(followUp = setOf("recall"))
        rig.finishWith("recall" to true, "type_text" to true)
        assertEquals(rig.wall + 2_000, rig.scheduler.status().nextWakeAtMs, "不等她说的半小时")
        rig.seconds(2)
        val event = rig.wakes.single().single()
        assertEquals(EVENT_SCHEDULED_WAKE, event.type)
        assertEquals("你上一次用了 recall，结果在上一次动作的执行结果里。", event.details.single())

        // 这一次醒来她又用了 recall：不再接着叫，照她说的间隔
        rig.finishWith("recall" to true, event = EVENT_SCHEDULED_WAKE, details = listOf(describeEvent(event, ZoneId.of("Asia/Shanghai"))))
        assertEquals(rig.wall + 1_800_000, rig.scheduler.status().nextWakeAtMs)
    }

    @Test
    fun `recall 没成功 或者没有登记这种动作 或者自主活动关着 都不为它另外叫醒`() {
        val failed = SchedulerRig(followUp = setOf("recall"))
        failed.finishWith("recall" to false)
        assertEquals(failed.wall + 1_800_000, failed.scheduler.status().nextWakeAtMs)

        val plain = SchedulerRig()
        plain.finishWith("recall" to true)
        assertEquals(plain.wall + 1_800_000, plain.scheduler.status().nextWakeAtMs)

        val off = SchedulerRig(AutonomySettings(enabled = false), followUp = setOf("recall"))
        off.finishWith("recall" to true)
        assertNull(off.scheduler.status().nextWakeAtMs, "关着自主活动：结果等用户下一次发消息时再告诉她")
    }

    @Test
    fun `到了她记着的日子 过几秒叫醒她 这次醒来算作 task_due`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.publish(Event(EVENT_TASK_DUE, listOf("今天（12-09）是你记着的那件事的日子：#1 看牙"), rig.wall))
        assertEquals("到了你记着的某件事的日子。", rig.scheduler.status().nextWakeReason)
        rig.seconds(3)
        assertEquals(listOf(EVENT_TASK_DUE), rig.lastTypes)
        assertEquals(EVENT_TASK_DUE, primaryType(rig.wakes.last() + Event(EVENT_WINDOW_SHAKEN, atMs = rig.wall)))

        // 关着自主活动：留着，等用户发消息时一并告诉她
        val off = SchedulerRig(AutonomySettings(enabled = false))
        off.scheduler.publish(Event(EVENT_TASK_DUE, listOf("到日子了"), off.wall))
        off.minutes(10)
        assertTrue(off.wakes.isEmpty())
        assertEquals(listOf(EVENT_TASK_DUE), off.scheduler.takePending().map { it.type })
    }

    @Test
    fun `不认识的事不收 攒得太多丢掉最早的`() {
        val rig = SchedulerRig(AutonomySettings(enabled = false))
        rig.scheduler.publish(Event(EVENT_USER_MESSAGE, atMs = rig.wall))
        rig.scheduler.publish(Event(EVENT_SCHEDULED_WAKE, atMs = rig.wall))
        assertTrue(rig.scheduler.takePending().isEmpty())
        repeat(Scheduler.MAX_PENDING_EVENTS + 5) { rig.scheduler.publish(Event(EVENT_WINDOW_MOVED, listOf("$it"), rig.wall)) }
        val kept = rig.scheduler.takePending()
        assertEquals(Scheduler.MAX_PENDING_EVENTS, kept.size)
        assertEquals("5", kept.first().details.single())
    }

    // ---- 用户的控制 ----

    @Test
    fun `暂停的时候不叫醒 继续以后接着原来剩下的时间`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.minutes(2)
        rig.body.setPaused(true)
        assertEquals(Scheduler.BLOCK_PAUSED, rig.scheduler.status().blocked)
        rig.minutes(30)
        assertTrue(rig.wakes.isEmpty())
        rig.body.setPaused(false)
        rig.seconds(179)
        assertTrue(rig.wakes.isEmpty())
        rig.seconds(1)
        assertEquals(1, rig.wakes.size)
    }

    @Test
    fun `暂停的时候动窗口 不叫醒 继续以后才说`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.body.setPaused(true)
        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, atMs = rig.wall))
        rig.minutes(10)
        assertTrue(rig.wakes.isEmpty())
        rig.body.setPaused(false)
        rig.minutes(5)
        assertEquals(listOf(EVENT_WINDOW_SHAKEN, EVENT_SCHEDULED_WAKE), rig.lastTypes)
    }

    @Test
    fun `关掉自主活动 就不再叫醒 重新打开从默认间隔开始`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.setEnabled(false)
        assertEquals(Scheduler.BLOCK_DISABLED, rig.scheduler.status().blocked)
        assertNull(rig.scheduler.status().nextWakeAtMs)
        rig.minutes(120)
        rig.finish(EVENT_USER_MESSAGE, nextWake = 60.0)
        rig.minutes(120)
        assertTrue(rig.wakes.isEmpty())
        assertTrue("用户把它关闭了" in rig.scheduler.describeForModel())

        rig.scheduler.setEnabled(true)
        rig.minutes(5)
        assertEquals("用户刚刚开启了自主活动。", rig.wakes.single().single().details.single())
    }

    @Test
    fun `免打扰期间不叫醒 到时间自己结束 从默认间隔接着来`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.setDoNotDisturb(60.0)
        assertEquals(Scheduler.BLOCK_DND, rig.scheduler.status().blocked)
        assertEquals(rig.wall + 3_600_000, rig.scheduler.status().dndUntilMs)
        assertTrue("免打扰：开启中，持续到 21:15:30。" in rig.scheduler.describeForModel())
        rig.minutes(59)
        assertTrue(rig.wakes.isEmpty())
        assertTrue(rig.scheduler.doNotDisturb)
        rig.minutes(1)
        assertFalse(rig.scheduler.doNotDisturb)
        assertNull(rig.store.dndUntilMs)
        rig.minutes(5)
        assertEquals("免打扰刚刚结束。", rig.wakes.single().single().details.single())
    }

    @Test
    fun `免打扰可以一直开到用户关掉 关掉以后接着来`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.setDoNotDisturb(null)
        rig.minutes(24 * 60)
        assertTrue(rig.wakes.isEmpty())
        assertEquals(DND_UNTIL_TURNED_OFF, rig.scheduler.status().dndUntilMs)
        assertTrue("持续到 用户手动关闭为止" in rig.scheduler.describeForModel())
        rig.scheduler.clearDoNotDisturb()
        assertNull(rig.scheduler.status().blocked)
        rig.minutes(5)
        assertEquals(1, rig.wakes.size)
    }

    @Test
    fun `免打扰记在盘上 程序重新起来以后还算数`() {
        val rig = SchedulerRig()
        rig.scheduler.setDoNotDisturb(60.0)
        rig.scheduler.stop()
        rig.minutes(10)
        val again = rig.newScheduler()
        assertTrue(again.doNotDisturb)
        again.appStarted()
        rig.loop.runDue()
        assertTrue(rig.wakes.isEmpty(), "免打扰中打开程序也不叫醒她")
        rig.minutes(50)
        assertFalse(again.doNotDisturb)

        rig.scheduler.setDoNotDisturb(1.0) // 已经停了的那个：只是往盘上写
        rig.minutes(5)
        assertFalse(rig.newScheduler().doNotDisturb, "过期的不算")
    }

    @Test
    fun `用户收起了窗口 到点也不叫醒 重新打开时告诉她`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.window.hiddenByUser = true
        assertEquals(Scheduler.BLOCK_HIDDEN, rig.scheduler.status().blocked)
        rig.minutes(60)
        assertTrue(rig.wakes.isEmpty())

        rig.window.hiddenByUser = false
        rig.scheduler.publish(Event(EVENT_WINDOW_RESTORED, atMs = rig.wall))
        rig.seconds(3)
        assertEquals(listOf(EVENT_WINDOW_RESTORED), rig.lastTypes)
    }

    @Test
    fun `用户允许了她叫出收起的窗口 收起期间照样按时醒 关掉又不醒了`() {
        val rig = SchedulerRig()
        rig.mayReappear = true
        rig.finish()
        rig.window.hiddenByUser = true
        assertNull(rig.scheduler.status().blocked)
        rig.minutes(10)
        assertEquals(1, rig.wakes.size, "到点就醒")

        rig.mayReappear = false
        rig.finish()
        assertEquals(Scheduler.BLOCK_HIDDEN, rig.scheduler.status().blocked)
        rig.minutes(60)
        assertEquals(1, rig.wakes.size, "关掉以后又照旧：收起了就不自己醒")

        // 收着、到点被挡下以后才允许：按平时的间隔排上一次
        rig.mayReappear = true
        rig.scheduler.reappearChanged()
        assertNull(rig.scheduler.status().blocked)
        rig.minutes(AutonomySettings().defaultWakeSeconds / 60 + 1)
        assertEquals(2, rig.wakes.size)
    }

    @Test
    fun `现在叫醒她一次 照样受暂停和免打扰管 攒着的事一并带上`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.publish(Event(EVENT_WINDOW_MOVED, atMs = rig.wall))
        assertTrue(rig.scheduler.wakeNow())
        assertEquals(listOf(EVENT_WINDOW_MOVED, EVENT_WAKE_REQUESTED), rig.lastTypes)
        assertEquals(EVENT_WAKE_REQUESTED, primaryType(rig.wakes.last()), "不写成「时间到了」")
        assertTrue("现在叫醒她一次" in describeEvent(rig.wakes.last().last()))
        assertFalse("时间到了" in describeEvent(rig.wakes.last().last()))

        rig.scheduler.setDoNotDisturb(null)
        assertFalse(rig.scheduler.wakeNow())
        rig.scheduler.clearDoNotDisturb()
        rig.body.setPaused(true)
        assertFalse(rig.scheduler.wakeNow())
        assertEquals(1, rig.wakes.size)
    }

    // ---- 每天的次数 ----

    @Test
    fun `自主调用按次数记 回用户的不算 记在盘上`() {
        val rig = SchedulerRig()
        rig.scheduler.recordCall(rig.turn(EVENT_USER_MESSAGE))
        assertEquals(0, rig.scheduler.status().callsToday)
        rig.scheduler.recordCall(rig.turn(EVENT_SCHEDULED_WAKE))
        rig.scheduler.recordCall(rig.turn(EVENT_WINDOW_SHAKEN))
        assertEquals(2, rig.scheduler.status().callsToday)
        assertEquals(148, rig.scheduler.status().remainingToday)
        assertEquals(2, rig.store.callsOn("2026-12-08"))
        assertEquals(2, rig.newScheduler().status().callsToday, "重新启动不清零")
        assertTrue("已用 2 次，上限 150 次，还剩 148 次" in rig.scheduler.describeForModel())
    }

    @Test
    fun `今天的次数用完就不再自己醒 过了零点恢复`() {
        // 23:50 开始
        val rig = SchedulerRig(AutonomySettings(dailyCallBudget = 2), startAt = START + (3 * 3600 + 34 * 60 + 30) * 1000L)
        rig.finish()
        repeat(2) { rig.scheduler.recordCall(rig.turn()) }
        assertEquals(Scheduler.BLOCK_BUDGET, rig.scheduler.blockedReason())
        assertEquals(0, rig.scheduler.status().remainingToday)
        rig.minutes(5)
        assertTrue(rig.wakes.isEmpty())
        // 到点发现用完了：改成零点过 5 秒再醒
        assertEquals(START + (3 * 3600 + 44 * 60 + 30 + 5) * 1000L, rig.scheduler.status().nextWakeAtMs)
        rig.minutes(5)
        rig.seconds(4)
        assertTrue(rig.wakes.isEmpty())
        rig.seconds(1)
        assertEquals("新的一天开始了，自主调用次数已经重置。", rig.wakes.single().single().details.single())
        assertEquals(0, rig.scheduler.status().callsToday)
        assertNull(rig.scheduler.blockedReason())
    }

    @Test
    fun `次数上限写 0 就是不限`() {
        val rig = SchedulerRig(AutonomySettings(dailyCallBudget = 0))
        repeat(500) { rig.scheduler.recordCall(rig.turn()) }
        assertNull(rig.scheduler.blockedReason())
        assertNull(rig.scheduler.status().remainingToday)
        assertTrue("用户没有设置每日上限" in rig.scheduler.describeForModel())
    }

    // ---- 屏幕关着 ----

    @Test
    fun `屏幕关着的时候不叫醒 等用户解锁以后再叫 并且告诉她晚了多久`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.minutes(1)
        rig.present = false
        rig.scheduler.onPresenceChanged(false)
        rig.minutes(34)
        assertTrue(rig.wakes.isEmpty(), "没有人看得见她，不白花调用")
        assertTrue(rig.scheduler.status().waitingForUser)
        assertNull(rig.scheduler.status().blocked)

        rig.present = true
        rig.scheduler.onPresenceChanged(true)
        assertTrue(rig.wakes.isEmpty(), "刚拿起手机，稍等片刻")
        rig.seconds(3)
        val events = rig.wakes.single()
        assertEquals(listOf(EVENT_USER_RETURNED, EVENT_SCHEDULED_WAKE), events.map { it.type })
        assertEquals("在这之前，手机屏幕关着（或者锁着）有 34 分钟。", events[0].details.single())
        assertEquals(
            "到时间的时候手机屏幕关着（或者锁着），等到用户解锁了手机才叫醒你，晚了 30 分 3 秒。",
            events[1].details.last(),
        )
        assertFalse(rig.scheduler.status().waitingForUser)
    }

    @Test
    fun `屏幕只关了一小会儿 还没到点 就照原来的时间`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.present = false
        rig.scheduler.onPresenceChanged(false)
        rig.seconds(30)
        rig.present = true
        rig.scheduler.onPresenceChanged(true)
        rig.seconds(269)
        assertTrue(rig.wakes.isEmpty())
        rig.seconds(1)
        assertEquals(listOf(EVENT_SCHEDULED_WAKE), rig.lastTypes, "只关了半分钟，不值得记一笔")
        assertEquals(1, rig.wakes.single().single().details.size)
    }

    @Test
    fun `程序起来的时候屏幕就关着 也是等解锁`() {
        val rig = SchedulerRig(present = false)
        rig.scheduler.appStarted()
        rig.loop.runDue()
        assertTrue(rig.wakes.isEmpty())
        rig.minutes(10)
        assertTrue(rig.wakes.isEmpty())
        rig.present = true
        rig.scheduler.onPresenceChanged(true)
        rig.seconds(3)
        assertEquals(listOf(EVENT_USER_RETURNED, EVENT_SCHEDULED_WAKE), rig.lastTypes)
    }

    @Test
    fun `屏幕关着的时候免打扰到期了 解锁以后照常算`() {
        val rig = SchedulerRig()
        rig.scheduler.setDoNotDisturb(10.0)
        rig.present = false
        rig.scheduler.onPresenceChanged(false)
        rig.minutes(20)
        rig.present = true
        rig.scheduler.onPresenceChanged(true)
        assertFalse(rig.scheduler.doNotDisturb)
        assertNotNull(rig.scheduler.status().nextWakeAtMs)
    }

    // ---- 设置 ----

    @Test
    fun `把最长间隔改短 已经排好的那一次也跟着提前`() {
        val rig = SchedulerRig()
        rig.finish(nextWake = 3600.0)
        rig.scheduler.applySettings(AutonomySettings(maxWakeSeconds = 600))
        assertEquals(rig.wall + 600_000, rig.scheduler.status().nextWakeAtMs)
        assertEquals("用户刚刚改了自主活动的设置，原来排的那一次提前了。", rig.scheduler.status().nextWakeReason)
        assertEquals(600, rig.scheduler.settings.maxWakeSeconds)
        assertTrue(rig.changes > 0)
    }

    @Test
    fun `设置有范围 默认值和电脑版一样`() {
        val defaults = AutonomySettings()
        assertTrue(defaults.enabled && defaults.wakeOnStart)
        assertEquals(listOf(60, 300, 3600, 150), listOf(defaults.minWakeSeconds, defaults.defaultWakeSeconds, defaults.maxWakeSeconds, defaults.dailyCallBudget))
        assertFailsWith<IllegalArgumentException> { AutonomySettings(minWakeSeconds = 5) }
        assertFailsWith<IllegalArgumentException> { AutonomySettings(maxWakeSeconds = 90_000) }
        assertFailsWith<IllegalArgumentException> { AutonomySettings(minWakeSeconds = 600) }
        assertFailsWith<IllegalArgumentException> { AutonomySettings(defaultWakeSeconds = 7200) }
        assertFailsWith<IllegalArgumentException> { AutonomySettings(dailyCallBudget = -1) }
        assertFailsWith<IllegalArgumentException> { AutonomySettings(dailyCallBudget = 5001) }
    }

    @Test
    fun `给模型看的现状只说事实`() {
        val rig = SchedulerRig()
        val text = rig.scheduler.describeForModel()
        assertEquals(
            "自主唤醒的间隔：最短 60 秒，最长 3600 秒；不写 next_wake_seconds 时按 300 秒。\n" +
                "今天的自主调用次数：已用 0 次，上限 150 次，还剩 150 次。用完之后，到明天之前你只会在用户发来消息时醒来。",
            text,
        )
    }

    @Test
    fun `退出以后不再叫醒 日志里只有事件的种类`() {
        val rig = SchedulerRig()
        rig.finish()
        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, listOf("细节不进日志"), rig.wall))
        rig.seconds(3)
        assertTrue(rig.records.any { "自主唤醒：window_shaken" in it.message })
        assertFalse(rig.records.any { "细节不进日志" in it.message })
        rig.finish()
        rig.scheduler.stop()
        rig.minutes(60)
        assertEquals(1, rig.wakes.size)
        assertEquals(Scheduler.BLOCK_CLOSED, rig.scheduler.blockedReason())
        rig.scheduler.publish(Event(EVENT_WINDOW_SHAKEN, atMs = rig.wall))
        assertTrue(rig.scheduler.takePending().isEmpty())
    }
}
