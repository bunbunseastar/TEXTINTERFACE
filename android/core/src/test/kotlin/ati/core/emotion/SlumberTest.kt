package ati.core.emotion

import ati.core.actions.ActionExecutor
import ati.core.actions.ActionResult
import ati.core.actions.DEFAULT_PERMISSIONS
import ati.core.actions.FakeWindow
import ati.core.actions.PermissionManager
import ati.core.actions.Status
import ati.core.actions.buildDefaultRegistry
import ati.core.agent.EVENT_WINDOW_CLICKED
import ati.core.agent.EVENT_WINDOW_MOVED
import ati.core.agent.EVENT_WINDOW_PRESSED
import ati.core.agent.EVENT_WINDOW_RESTORED
import ati.core.agent.EVENT_WINDOW_SHAKEN
import ati.core.body.TerminalBody
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

private fun say(text: String) = linkedMapOf("action" to "type_text", "params" to linkedMapOf("text" to text))

private fun act(name: String) = linkedMapOf<String, Any?>("action" to name)

/** 真的睡觉：去睡、睡着时的事、弄醒、醒来告诉她什么。模型的话都是测试写的。 */
class SlumberTest {
    private val worlds = mutableListOf<World>()

    private fun world(startHour: Int = 23) = World(startHour = startHour).also { worlds.add(it) }

    @AfterTest
    fun cleanUp() {
        for (world in worlds) world.rig.close()
    }

    // ---- 认不认得出「我要去睡了」 ----

    @Test
    fun `认得出她说自己要去睡了`() {
        for (text in listOf(
            "我去睡了", "[测试] 困了。我去睡了。", "那我先睡啦", "不行了，睡一会儿", "眯一下，十分钟", "我睡了", "困，睡了哦",
            "这就睡", "睡觉去", "晚安，我睡觉了", "去补个觉", "I'm going to sleep now.",
        )) assertTrue(saysGoingToSleep(listOf(text)), text)
    }

    @Test
    fun `别的提到睡的话不算`() {
        for (text in listOf(
            "", "晚安", "困了", "你快去睡", "你先睡吧", "去睡吧", "要去睡了吗？", "我还不睡", "我睡不着", "今天不想睡",
            "刚睡了二十分钟", "昨晚没睡好", "才睡了二十分钟", "等会儿再睡", "睡醒了", "明天再去睡个够",
            "Are you going to sleep?", "You should go to bed.",
        )) assertFalse(saysGoingToSleep(listOf(text)), text)
    }

    @Test
    fun `小句里提到别人的名字 就当是在说别人`() {
        assertTrue(saysGoingToSleep(listOf("阿青去睡了"))) // 程序不知道「阿青」是谁
        assertFalse(saysGoingToSleep(listOf("阿青去睡了"), listOf("阿青")))
        assertTrue(saysGoingToSleep(listOf("阿青晚安，我去睡了"), listOf("阿青", "")))
    }

    @Test
    fun `只在她说了却没带动作 醒着 能睡 开着这一项时才提醒`() {
        val world = world()
        val onlySaid = listOf(say("[测试] 我去睡了"))
        assertEquals(ONLY_SAID_NOTE, world.slumber.onlySaidNote(onlySaid))
        assertTrue("go_to_sleep" in ONLY_SAID_NOTE && "还没有执行" in ONLY_SAID_NOTE && "原样" in ONLY_SAID_NOTE)
        assertNull(world.slumber.onlySaidNote(onlySaid + act(GO_TO_SLEEP)))
        assertNull(world.slumber.onlySaidNote(listOf(say("[测试] 晚安"))))
        assertNull(world.slumber.onlySaidNote(emptyList()))
        assertNull(world.slumber.onlySaidNote(listOf(say("[测试] 阿青快去睡了"))), "说的是用户")
        assertEquals(ONLY_SAID_NOTE, world.slumber.onlySaidNote(listOf(linkedMapOf("action" to "shout", "params" to mapOf("text" to "睡觉去")))))

        world.settings = RestSettings(remindWhenOnlySaid = false)
        assertNull(world.slumber.onlySaidNote(onlySaid))
        world.settings = RestSettings()
        world.canSleep = false
        assertNull(world.slumber.onlySaidNote(onlySaid), "不能睡的时候不提醒")
        world.canSleep = true
        world.slumber.fallAsleep(30.0)
        assertNull(world.slumber.onlySaidNote(onlySaid), "已经睡着了")
    }

    // ---- 去睡 ----

    @Test
    fun `她说睡多久就睡多久 超出范围的改到范围里`() {
        val world = world()
        assertEquals(Rest.AWAKE, world.slumber.restMode())
        assertEquals("醒着", world.slumber.describe())
        val (minutes, until, clamped) = world.slumber.fallAsleep(40.0)
        assertEquals(40, minutes)
        assertEquals(world.now + 2400, until, 0.001)
        assertFalse(clamped)
        assertTrue(world.slumber.asleep)
        assertEquals(Rest.ASLEEP, world.slumber.restMode())
        assertEquals("睡着了：23:00 睡的，打算睡到 23:40（还有 40 分钟）", world.slumber.describe())
        world.slumber.wake()

        val short = world.slumber.fallAsleep(2.0)
        assertEquals(10 to true, short.first to short.third)
        world.slumber.wake()
        assertEquals(600, world.slumber.fallAsleep(5000.0).first)
    }

    @Test
    fun `不说睡多久 就按困意睡到不困`() {
        val world = world()
        world.drowsy(70.0)
        assertEquals(135, world.slumber.fallAsleep().first)
    }

    @Test
    fun `不能睡觉时 困意不涨`() {
        val world = world().also { it.canSleep = false }
        assertEquals(Rest.NO_SLEEP, world.slumber.restMode())
        world.hours(5.0)
        assertEquals(50.0, world.emotion.current().dim("drowsy"), 0.01)
        world.emotion.settle() // 之前这一段按「不能睡」算好
        world.canSleep = true
        world.hours(5.0)
        assertEquals(70.0, world.emotion.current().dim("drowsy"), 0.01)
    }

    @Test
    fun `到了打算睡到的时间自己醒 困意掉了 精力回来了`() {
        val world = world()
        world.drowsy(80.0)
        world.slumber.fallAsleep(120.0)
        world.minutes(119.0)
        assertTrue(world.slumber.asleep)
        world.minutes(1.1)
        assertFalse(world.slumber.asleep)
        val (reason, details, held) = world.woke.single()
        assertEquals(WAKE_NATURAL, reason)
        assertTrue(held.isEmpty())
        assertEquals("你从 23:00 睡到现在（01:00），睡了 2 小时。", details[0])
        assertEquals("到了你打算睡到的时间，自己醒了。", details[1])
        assertTrue(details.last().startsWith("现在困意 10（50 是不困也不特别精神）、精力 "), details.last())
        val state = world.emotion.current()
        assertEquals(10.0, state.dim("drowsy"), 0.5)
        assertTrue(state.energy > 85, "睡着时精力回得快：${state.energy}")
        assertEquals(listOf("刚睡醒"), world.slumber.sections())
        assertTrue(world.causes.last().startsWith("睡了 2 小时，睡醒了"), world.causes.toString())
        world.minutes(16.0)
        assertTrue(world.slumber.sections().isEmpty())
    }

    @Test
    fun `手机上的定时器停了 屏幕亮起时对一下钟 到了就醒`() {
        val world = world()
        world.slumber.fallAsleep(30.0)
        world.slumber.checkDue()
        assertTrue(world.slumber.asleep, "没到时间不醒")
        world.slumber.close() // 定时器停了（好比手机自己睡着了）
        world.minutes(45.0)
        assertTrue(world.slumber.asleep)
        world.slumber.checkDue()
        assertFalse(world.slumber.asleep)
        assertEquals("你从 23:00 睡到现在（23:45），睡了 45 分钟。", world.woke.single().second[0])
        world.slumber.checkDue() // 已经醒了，再叫一次也没事
        assertEquals(1, world.woke.size)
    }

    // ---- 睡着时发生的事 ----

    @Test
    fun `用户关了摇手机 睡着时的说明里就不叫人摇手机`() {
        val world = world()
        world.slumber.shakeWakes = { false }
        world.slumber.fallAsleep(60.0)
        assertTrue(world.slumber.hold("在吗"))
        assertEquals(listOf(ASLEEP_NOTICE_NO_SHAKE), world.notices)
        assertFalse("摇" in ASLEEP_NOTICE_NO_SHAKE)
    }

    @Test
    fun `睡着时用户发来的话先收着 只说明一次 醒来一起给她`() {
        val world = world()
        assertFalse(world.slumber.hold("醒着的时候不收"))
        world.slumber.fallAsleep(60.0)
        world.minutes(10.0)
        assertTrue(world.slumber.hold("在吗"))
        assertTrue(world.slumber.hold("睡了？"))
        assertEquals(listOf(ASLEEP_NOTICE), world.notices)
        assertTrue("摇一摇手机" in ASLEEP_NOTICE)
        assertEquals(2, world.slumber.heldCount)
        assertTrue(world.slumber.describe().endsWith("；你发的 2 条消息她醒来才会看到"))
        assertFalse("在吗" in world.rig.logText, "用户的话不进日志")

        world.minutes(50.1)
        val (_, details, held) = world.woke.single()
        assertEquals(listOf("在吗", "睡了？"), held)
        assertTrue("睡着的时候用户发来了 2 条消息（第一条在 23:10），你那时没有听见，现在才看到，就是这次的用户消息。" in details)
        assertEquals(0, world.slumber.heldCount)
    }

    @Test
    fun `收着的消息最多留五十条`() {
        val world = world()
        world.slumber.fallAsleep(60.0)
        repeat(60) { world.slumber.hold("第 $it 条") }
        assertEquals(MAX_HELD, world.slumber.heldCount)
        world.slumber.wake()
        assertEquals("第 10 条", world.woke.single().third.first())
    }

    @Test
    fun `刚睡下弄两次就醒 算没睡够`() {
        val world = world()
        world.drowsy(80.0)
        world.slumber.fallAsleep(120.0)
        assertEquals(Depth.LIGHT, world.slumber.depth())
        world.minutes(1.0)
        assertTrue(world.slumber.disturb(PHONE_SHAKEN))
        assertTrue(world.slumber.asleep)
        assertTrue(world.slumber.disturb(EVENT_WINDOW_PRESSED))
        assertFalse(world.slumber.asleep)
        val (reason, details, _) = world.woke.single()
        assertEquals(WAKE_DISTURBED, reason)
        assertEquals("你是被弄醒的：用户摇了手机 1 次、按住了窗口 1 次。你原本打算睡到 01:00，还差 1 小时 59 分。", details[1])
        assertEquals(listOf("被吵醒"), world.slumber.sections())
        assertTrue(world.causes.last().endsWith("没睡够就被弄醒了"), world.causes.toString())
        assertFalse(world.slumber.disturb(PHONE_SHAKEN), "醒着的时候不算弄她")
    }

    @Test
    fun `睡得沉要四次 一般三次 隔太久的不算在一起`() {
        val world = world()
        world.drowsy(100.0)
        world.slumber.fallAsleep(170.0)
        world.minutes(20.0)
        assertEquals(Depth.DEEP, world.slumber.depth())
        assertEquals(4, world.slumber.needed())
        repeat(3) { world.slumber.disturb(EVENT_WINDOW_SHAKEN) }
        assertTrue(world.slumber.asleep)
        world.minutes(4.0) // 前三次已经过了三分钟，不算了
        repeat(3) { world.slumber.disturb(EVENT_WINDOW_CLICKED) }
        assertTrue(world.slumber.asleep)
        world.slumber.disturb(EVENT_WINDOW_CLICKED)
        assertFalse(world.slumber.asleep)
        assertTrue("拖着窗口来回晃 3 次、连着点了窗口 4 次" in world.woke.single().second[1], world.woke.single().second[1])

        val normal = world()
        normal.drowsy(75.0)
        normal.slumber.fallAsleep(120.0)
        normal.minutes(45.0) // 困意掉到 49 上下：不沉也不浅
        assertEquals(Depth.NORMAL, normal.slumber.depth())
        assertEquals(3, normal.slumber.needed())
    }

    @Test
    fun `快到点了或者已经睡够了 睡得浅 弄醒也不算没睡够`() {
        val world = world()
        world.drowsy(60.0)
        world.slumber.fallAsleep(180.0)
        world.minutes(100.0) // 困意已经掉到 2 上下
        assertEquals(Depth.LIGHT, world.slumber.depth())
        repeat(2) { world.slumber.disturb(PHONE_SHAKEN) }
        assertFalse(world.slumber.asleep)
        assertEquals(listOf("刚睡醒"), world.slumber.sections())
        assertTrue(world.causes.last().endsWith("睡醒了"))
    }

    @Test
    fun `挪了一下 重新打开 她睡着不知道 不算弄她`() {
        val world = world()
        world.slumber.fallAsleep(60.0)
        repeat(5) {
            assertTrue(world.slumber.disturb(EVENT_WINDOW_MOVED))
            assertTrue(world.slumber.disturb(EVENT_WINDOW_RESTORED))
        }
        assertTrue(world.slumber.asleep)
    }

    @Test
    fun `用户点叫醒她 一定醒 之前弄过的也告诉她`() {
        val world = world()
        world.drowsy(100.0)
        world.slumber.fallAsleep(170.0)
        world.minutes(30.0)
        world.slumber.disturb(PHONE_SHAKEN)
        assertTrue(world.slumber.wake(WAKE_BY_USER))
        val details = world.woke.single().second
        assertEquals("用户点了「叫醒她」，把你叫醒了。你原本打算睡到 01:50，还差 2 小时 20 分。", details[1])
        assertEquals("睡着的时候用户摇了手机 1 次，那时没有把你弄醒。", details[2])
        assertFalse(world.slumber.wake(WAKE_BY_USER), "本来就醒着")
        assertEquals(1, world.woke.size)
    }

    // ---- 关了再开 ----

    @Test
    fun `睡着的时候程序停了 再起来没到时间就还睡着 收着的话不丢`() {
        val world = world()
        world.slumber.fallAsleep(120.0)
        world.slumber.hold("在吗")
        world.slumber.disturb(PHONE_SHAKEN)
        assertTrue(savedAsleep(world.rig.store, world.now))
        world.slumber.close()

        val again = Slumber({ world.rig.store }, world.emotion, world.loop, world.rig.logs.logger("ati.slumber"), clock = { world.now }, zone = { ZONE })
        val woke = mutableListOf<List<String>>()
        again.addListener(object : Slumber.Listener {
            override fun woke(reason: String, details: List<String>, held: List<String>) {
                woke.add(held)
            }
        })
        world.minutes(30.0)
        again.resume()
        assertTrue(again.asleep)
        assertEquals(1, again.heldCount)
        assertTrue(woke.isEmpty())
        world.minutes(90.1)
        assertFalse(again.asleep)
        assertEquals(listOf(listOf("在吗")), woke)
        assertFalse(savedAsleep(world.rig.store, world.now))
    }

    @Test
    fun `再起来时已经过了打算睡到的时间 算自己醒了`() {
        val world = world()
        world.slumber.fallAsleep(30.0)
        world.slumber.close()
        world.hours(3.0) // 原来的定时器已经停了
        assertTrue(world.woke.isEmpty())
        assertFalse(savedAsleep(world.rig.store, world.now))
        world.slumber.resume()
        assertFalse(world.slumber.asleep)
        assertEquals(WAKE_NATURAL, world.woke.single().first)
        assertNull(world.rig.store.getState(SLUMBER_STATE))
    }

    @Test
    fun `记录读不懂 或者没有记录 就是醒着`() {
        val world = world()
        world.slumber.resume()
        assertFalse(world.slumber.asleep)
        world.rig.store.setState(SLUMBER_STATE, mapOf("since" to "昨天"))
        world.slumber.resume()
        assertFalse(world.slumber.asleep)
        assertNull(world.rig.store.getState(SLUMBER_STATE))
        assertFalse(savedAsleep(null, world.now))
    }

    @Test
    fun `记忆库打不开 也能睡能醒 只是这一次运行里记得`() {
        val world = world().also { it.memory = false }
        world.slumber.fallAsleep(20.0)
        assertTrue(world.slumber.hold("在吗"))
        world.minutes(20.1)
        assertEquals(listOf("在吗"), world.woke.single().third)
    }

    // ---- go_to_sleep 这个动作 ----

    @Test
    fun `go_to_sleep 经过动作系统 返回真的睡多久`() {
        val world = world()
        val registry = buildDefaultRegistry()
        registerSleepAction(registry, world.slumber) { ZONE }
        val permissions = PermissionManager(DEFAULT_PERMISSIONS + SLEEP_PERMISSIONS, clockSeconds = { world.loop.now / 1000.0 })
        val body = TerminalBody().also { it.windowController = FakeWindow() }
        val executor = ActionExecutor(registry, permissions, body, world.loop, world.rig.logs.logger("ati.actions")) { true }
        val done = mutableListOf<ActionResult>()
        executor.addListener(object : ActionExecutor.Listener {
            override fun batchFinished(batchId: Int, results: List<ActionResult>) {
                done.addAll(results)
            }
        })
        fun run(vararg actions: Map<String, Any?>): List<ActionResult> {
            done.clear()
            executor.submit(actions.toList())
            repeat(5) { world.loop.runDue() }
            return done.toList()
        }

        val first = run(linkedMapOf("action" to GO_TO_SLEEP, "params" to linkedMapOf("minutes" to 45L))).single()
        assertEquals(Status.OK, first.status)
        assertEquals(mapOf("minutes" to 45, "until" to "23:45", "clamped" to false), first.data)
        assertTrue(world.slumber.asleep)

        val again = run(act(GO_TO_SLEEP)).single()
        assertEquals(mapOf("minutes" to 45, "until" to "23:45", "clamped" to false, "already_asleep" to true), again.data)

        world.slumber.wake()
        val clamped = run(linkedMapOf("action" to GO_TO_SLEEP, "params" to linkedMapOf("minutes" to 3L))).single()
        assertEquals(mapOf("minutes" to 10, "until" to "23:10", "clamped" to true), clamped.data)
        world.slumber.wake()

        val bad = run(linkedMapOf("action" to GO_TO_SLEEP, "params" to linkedMapOf("minutes" to 99999L))).single()
        assertEquals(Status.INVALID, bad.status)
        assertFalse(world.slumber.asleep)

        permissions.setEnabled(GO_TO_SLEEP, false)
        assertEquals(Status.DENIED, run(act(GO_TO_SLEEP)).single().status)
        assertFalse(world.slumber.asleep)
        assertTrue(registry.get(GO_TO_SLEEP)!!.description.startsWith("去睡觉。"))
        assertTrue(world.rig.records.any { "她去睡了：打算睡 45 分钟" in it.message })
        assertEquals(listOf(PHONE_SHAKEN, EVENT_WINDOW_SHAKEN, EVENT_WINDOW_CLICKED, EVENT_WINDOW_PRESSED), DISTURBING.keys.toList())
    }
}
