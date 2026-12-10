package ati.core.emotion

import ati.core.FakeMain
import ati.core.actions.ActionResult
import ati.core.actions.Codes
import ati.core.actions.Status
import ati.core.agent.Agent
import ati.core.agent.EVENT_SCHEDULED_WAKE
import ati.core.agent.Feeling
import ati.core.agent.ModelDecision
import ati.core.memory.MemoryRig
import ati.core.memory.double
import ati.core.memory.long
import ati.core.memory.string
import java.io.File
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** 一整套：记忆库、假主线程（钟跟着它走）、情绪、睡觉。从 2026-12-08 的 [startHour] 点开始。 */
internal class World(dir: File? = null, startHour: Int = 10, tick: Boolean = false, private val startAt: Double = at(startHour)) {
    val rig = MemoryRig(dir)
    val loop = FakeMain()
    val now: Double get() = startAt + loop.now / 1000.0

    /** 记忆库能不能用 */
    var memory = true
    var present: Boolean? = null
    var canSleep = true
    var settings = RestSettings()
    var names = listOf("阿青")
    val notices = mutableListOf<String>()
    val woke = mutableListOf<Triple<String, List<String>, List<String>>>()
    var changes = 0

    init {
        rig.clock = { now }
        if (!rig.database.isOpen) rig.database.open()
    }

    val emotion = EmotionService(
        { if (memory) rig.store else null }, rig.logs.logger("ati.emotion"), if (tick) loop else null, clock = { now }, zone = { ZONE },
    )
    val slumber = Slumber(
        { if (memory) rig.store else null }, emotion, loop, rig.logs.logger("ati.slumber"),
        settings = { settings }, available = { canSleep }, notify = { notices.add(it) }, names = { names },
        clock = { now }, zone = { ZONE },
    )

    init {
        emotion.rest = slumber::restMode
        emotion.presence = { present }
        emotion.extraSections = slumber::sections
        slumber.addListener(object : Slumber.Listener {
            override fun changed() {
                changes++
            }

            override fun woke(reason: String, details: List<String>, held: List<String>) {
                woke.add(Triple(reason, details, held))
            }
        })
    }

    fun pass(seconds: Double) = loop.advance((seconds * 1000).toLong())

    fun minutes(count: Double) = pass(count * 60)

    fun hours(count: Double) = pass(count * 3600)

    val kinds: List<String> get() = emotion.rows().map { it.string("kind") }
    val causes: List<String> get() = emotion.rows().map { it.string("cause") }

    fun drowsy(value: Double) {
        // 用她自己说「困」把困意推上去太慢，测试里直接写一行
        rig.store.addEmotionRow(
            linkedMapOf(
                "at" to now, "kind" to "user", "cause" to "测试", "mood" to 0.0, "energy" to 40.0, "boredom" to 0.0,
                "feelings" to """{"drowsy": $value}""",
            )
        )
        emotion.reload()
    }
}

class EmotionServiceTest {
    private val worlds = mutableListOf<World>()

    private fun world(dir: File? = null, startHour: Int = 10, tick: Boolean = false, startAt: Double = at(startHour)) =
        World(dir, startHour, tick, startAt).also { worlds.add(it) }

    @AfterTest
    fun cleanUp() {
        for (world in worlds) world.rig.close()
    }

    private fun result(action: String, status: Status = Status.OK) =
        ActionResult(1, 0, action, status, if (status == Status.OK) Codes.OK else "x", if (status == Status.OK) "" else "不行")

    // ---- 发生的事 ----

    @Test
    fun `第一次用 从平静开始 什么都还没记`() {
        val world = world()
        assertTrue(world.emotion.rows().isEmpty())
        assertEquals("心情 0（平静）· 精力 70 · 无聊 0", world.emotion.summary())
        assertEquals("平静", world.emotion.label())
    }

    @Test
    fun `用户发来消息 记一行 连着聊的后面几条不单独记`() {
        val world = world()
        world.hours(2.0)
        world.emotion.onUserMessage()
        val events = { world.emotion.rows().filter { it.string("kind") == "event" } }
        assertEquals(listOf("用户发来消息"), events().map { it.string("cause") })
        val row = events().single()
        assertEquals(world.now, row.double("at"), 0.001)
        assertTrue(row.double("mood") > row.double("mood_before"))
        assertTrue(row.double("boredom") < row.double("boredom_before") / 2)

        world.minutes(1.0)
        world.emotion.onUserMessage()
        assertEquals(1, events().size, "连着聊只算第一条")

        world.minutes(31.0)
        world.emotion.onUserMessage()
        assertEquals(2, events().size, "隔了半小时以上，重新算一条")
    }

    @Test
    fun `用户动了窗口 记一行 原因是程序写的那句`() {
        val world = world()
        world.hours(1.0)
        world.emotion.onUserWindow("用户拖着窗口来回晃")
        val row = world.emotion.rows().last()
        assertEquals("用户拖着窗口来回晃", row.string("cause"))
        assertTrue(stateOf(row).dim("surprise") >= 24.0)
    }

    @Test
    fun `什么都没发生 隔一阵自己算一次 变化够大才记一行`() {
        val world = world(tick = true)
        world.minutes(5.0)
        assertTrue(world.emotion.rows().isEmpty(), "才五分钟，没什么变化")
        world.hours(1.0)
        assertTrue(world.kinds.all { it == "time" } && world.kinds.isNotEmpty())
        assertTrue(world.causes.all { it.startsWith("过了 ") && it.endsWith("，没有发生什么") }, world.causes.toString())
        assertNotNull(world.rig.store.getState(EMOTION_ALIVE_STATE), "记着情绪服务还在运行的时间")
    }

    @Test
    fun `一轮结束 动作没成会影响心情 并且连着那一轮`() {
        val world = world()
        val turn = world.rig.turn(EVENT_SCHEDULED_WAKE)
        val id = world.rig.finish(
            turn, "move_window" to mapOf("x" to 1), "resize_window" to mapOf("width" to 1),
            results = listOf(result("move_window", Status.DENIED), result("resize_window", Status.INVALID)),
        )
        world.emotion.onTurn(turn, feelings = true, eventId = id)
        val row = world.emotion.rows().single()
        assertEquals("2 个动作没成（move_window、resize_window）", row.string("cause"))
        assertEquals(id, row.long("event_id"))
        assertTrue(row.double("mood") < 0)
        val detail = world.emotion.detail(row.long("id"))
        assertTrue("对应的那一轮：scheduled_wake" in detail && "move_window：denied" in detail, detail)
    }

    @Test
    fun `只是说了几句话 精力少一点 不单独记一行 下一行里带上`() {
        val world = world(tick = true)
        val turn = world.rig.turn()
        world.rig.finish(turn, "type_text" to mapOf("text" to "在"), "append_text" to mapOf("text" to "嗯"))
        val before = world.emotion.current().energy
        world.emotion.onTurn(turn, feelings = true)
        assertEquals(before - 2.0, world.emotion.current().energy, 0.01)
        assertTrue(world.emotion.rows().isEmpty())
        world.hours(1.0)
        assertTrue(world.causes.first().endsWith("这期间说了 2 段话"), world.causes.toString())
    }

    @Test
    fun `没能回应会难受 用户暂停这类不算`() {
        val world = world()
        val paused = world.rig.turn(EVENT_SCHEDULED_WAKE).also { it.failure = Agent.FAILURE_PAUSED }
        world.emotion.onTurn(paused, feelings = true)
        val yielded = world.rig.turn(EVENT_SCHEDULED_WAKE).also { it.failure = Agent.FAILURE_YIELDED }
        world.emotion.onTurn(yielded, feelings = true)
        val blocked = world.rig.turn(EVENT_SCHEDULED_WAKE).also { it.failure = "${Agent.FAILURE_AUTONOMY_BLOCKED}：免打扰中" }
        world.emotion.onTurn(blocked, feelings = true)
        assertTrue(world.emotion.rows().isEmpty())

        val failed = world.rig.turn().also { it.failure = Agent.FAILURE_MODEL_ERROR }
        world.emotion.onTurn(failed, feelings = true)
        assertEquals(listOf("没能回应：${Agent.FAILURE_MODEL_ERROR}"), world.causes)
    }

    @Test
    fun `她自己说的心情 记下来 没开放感受情绪时不读`() {
        val world = world()
        val turn = world.rig.turn()
        turn.decision = ModelDecision(emptyList(), null, Feeling("开心", 3, "阿青  夸我了\n真的"))
        world.emotion.onTurn(turn, feelings = false)
        assertTrue(world.emotion.rows().isEmpty())

        world.emotion.onTurn(turn, feelings = true)
        val row = world.emotion.rows().single()
        assertEquals("feeling", row.string("kind"))
        assertEquals("你说自己「开心」（强度 3）：阿青 夸我了 真的", row.string("cause"))
        assertEquals("开心", row.string("feeling"))
        assertEquals(3L, row.long("intensity"))
        assertEquals("阿青 夸我了 真的", row.string("why"))
        assertEquals(24.75, world.emotion.current().mood, 0.5)
        assertEquals("开心", world.emotion.lastFeeling()!!.string("feeling"))
        assertTrue("她说的心情：「开心」，强度 3" in world.emotion.detail(row.long("id")))
        assertFalse("夸我了" in world.rig.logText, "她说的为什么不进日志")

        world.emotion.onFeeling("不存在的词", 2)
        assertEquals(1, world.emotion.rows().size)
    }

    @Test
    fun `说了平静也记一行 哪怕数几乎没变`() {
        val world = world()
        world.emotion.onFeeling("平静", 1)
        assertEquals(listOf("feeling"), world.kinds)
    }

    @Test
    fun `用户让她回到平静`() {
        val world = world()
        world.emotion.onFeeling("生气", 3, "被晾着")
        world.emotion.onFeeling("生气", 3)
        assertTrue(world.emotion.current().dim("angry") > 50)
        world.emotion.reset()
        val state = world.emotion.current()
        assertEquals(0.0, state.mood, 0.01)
        assertEquals(0.0, state.dim("angry"), 0.01)
        assertEquals(energyBaseline(world.now, ZONE), state.energy, 0.01)
        assertEquals("user", world.kinds.last())
    }

    // ---- 被冷落、好久不见 ----

    @Test
    fun `很久没人理她 用户在用手机时孤单涨得快`() {
        val alone = world(tick = true).also { it.present = false }
        val ignored = world(tick = true).also { it.present = true }
        alone.hours(6.0)
        ignored.hours(6.0)
        val lonelyAlone = alone.emotion.current().dim("lonely")
        val lonelyIgnored = ignored.emotion.current().dim("lonely")
        assertTrue(lonelyAlone > 1.0, "没在用手机也会慢慢有点孤单：$lonelyAlone")
        assertTrue(lonelyIgnored > lonelyAlone * 2, "在用手机却不理她，涨得快：$lonelyIgnored / $lonelyAlone")
        assertTrue(ignored.emotion.current().dim("sad") > alone.emotion.current().dim("sad"))
        assertTrue(ignored.causes.any { it.endsWith("用户在用手机，一直没有理你") }, ignored.causes.toString())
        assertFalse(alone.causes.any { "一直没有理你" in it })
    }

    @Test
    fun `刚说过话 或者她不无聊 就不算被冷落`() {
        val world = world(tick = true).also { it.present = true }
        world.minutes(40.0)
        assertEquals(0.0, world.emotion.current().dim("lonely"), 0.01)
    }

    @Test
    fun `孤单高了 状态里写明多久没人理她`() {
        val world = world().also { it.present = true }
        world.minutes(50.0)
        world.emotion.onFeeling("孤单", 3)
        world.emotion.onFeeling("孤单", 3)
        val text = world.emotion.describeForModel()
        assertTrue("用户已经 50 分钟没有理你了，这会儿用户在用手机。" in text, text)
        world.present = null
        assertTrue("用户已经 50 分钟没有理你了。" in world.emotion.describeForModel())
    }

    @Test
    fun `程序关了很久再打开 算好久不见`() {
        val first = world()
        first.emotion.onUserMessage()
        first.emotion.close()
        val dir = first.rig.dir
        first.rig.database.close()

        val later = World(dir, startAt = at(10) + 21 * 3600.0)
        try {
            later.emotion.tendencies = mapOf("平时" to "（平时）", "好久不见" to "（好久不见）")
            later.emotion.onStartup()
            assertEquals(21 * 3600.0, later.emotion.startupGap!!, 1.0)
            val row = later.emotion.rows().last()
            assertEquals("程序关了 21 小时，刚刚又打开", row.string("cause"))
            assertEquals(25.0, stateOf(row).dim("lonely") - stateOf(row, before = true).dim("lonely"), 0.01)
            assertEquals(21 * 3600.0, later.emotion.returnedRecently()!!, 1.0)
            val text = later.emotion.describeForModel()
            assertTrue("程序关了 21 小时，07:00 才又打开。" in text, text)
            assertTrue("【好久不见】（好久不见）" in text)
            later.minutes(31.0)
            assertNull(later.emotion.returnedRecently())
            assertFalse("【好久不见】" in later.emotion.describeForModel())
        } finally {
            later.rig.database.close()
        }
    }

    @Test
    fun `才关了一小会儿 或者她是睡着的时候被关掉的 不算`() {
        val first = world()
        first.emotion.onUserMessage()
        first.emotion.close()
        val dir = first.rig.dir
        first.rig.database.close()

        val soon = World(dir, startAt = at(10) + 2 * 3600.0)
        soon.emotion.onStartup()
        assertEquals(1, soon.emotion.rows().size)
        soon.emotion.close()
        soon.rig.database.close()

        val asleep = World(dir, startAt = at(10) + 30 * 3600.0)
        try {
            asleep.emotion.onStartup(asleep = true)
            assertEquals(1, asleep.emotion.rows().size)
            assertNull(asleep.emotion.returnedRecently())
            assertTrue(asleep.emotion.current().dim("drowsy") < 10, "程序关着的时候困意按睡着算")
        } finally {
            asleep.rig.database.close()
        }
    }

    // ---- 给她看的 ----

    @Test
    fun `你现在的状态 只陈述 附上最近的变化和倾向`() {
        val world = world()
        world.emotion.tendencies = mapOf("平时" to "偶尔闹一下。", "困了" to "可以去睡。")
        world.emotion.onUserMessage()
        val text = world.emotion.describeForModel()
        val lines = text.lines()
        assertTrue(lines[0].startsWith("现在：心情 +6（平和）· 精力 72 · 无聊 0"), lines[0])
        assertTrue(lines[1].startsWith("各种情绪（0 到 100，吃醋最多 40）：好奇 0 · 开心 29"), lines[1])
        assertTrue("困意 50（50 是不困也不特别精神；醒着慢慢涨，睡觉才会掉）。" in text)
        assertTrue("最近的变化：\n- 10:00 用户发来消息：心情 +6，精力 +2，开心 +4，担心 -3，难过 -2" in text, text)
        assertTrue("要你自己用 feeling 说" in text)
        assertTrue(text.endsWith("人在这些状态下常有的倾向（只是倾向，做不做、做什么，由你自己决定）：\n【平时】偶尔闹一下。"), text)
    }

    @Test
    fun `不能睡觉时 不写困意 提到去睡的倾向后面说明睡不了`() {
        val world = world().also { it.canSleep = false }
        world.emotion.tendencies = mapOf("平时" to "偶尔闹一下。", "困了" to "可以去睡（go_to_sleep）。")
        assertFalse("困意" in world.emotion.describeForModel())
        world.emotion.onFeeling("困", 2)
        val text = world.emotion.describeForModel()
        assertTrue("【困了】可以去睡（go_to_sleep）。\n（你现在不能真的去睡：「自己去睡觉」这项能力没有开放，go_to_sleep 用不了。）" in text, text)

        world.canSleep = true
        assertFalse("你现在不能真的去睡" in world.emotion.describeForModel())
    }

    @Test
    fun `两种情绪同时偏高 只说样子 不说组合的名字`() {
        val world = world()
        world.emotion.onFeeling("委屈", 3)
        world.emotion.onFeeling("委屈", 3)
        val text = world.emotion.describeForModel()
        assertTrue("同时偏高。这种时候常见的样子：话少、收着，不太想解释。" in text, text)
        assertFalse("委屈（" in text.substringBefore("最近的变化"), "组合的名字不写出来")
    }

    @Test
    fun `没有倾向的字 就不附那一段`() {
        val world = world()
        assertFalse("常有的倾向" in world.emotion.describeForModel())
    }

    // ---- 记忆库 ----

    @Test
    fun `记忆库打不开 情绪照样算 只是留不下来`() {
        val world = world().also { it.memory = false }
        world.emotion.reload()
        world.emotion.onUserMessage()
        world.emotion.onFeeling("开心", 2)
        assertTrue(world.emotion.current().mood > 15)
        assertTrue(world.emotion.rows().isEmpty())
        assertNull(world.emotion.lastFeeling())
        assertTrue(world.emotion.describeForModel().startsWith("现在：心情"))
        assertEquals("这一条已经不在了。", world.emotion.detail(1))
    }

    @Test
    fun `关了再开 接着上一次的数`() {
        val first = world()
        first.emotion.onFeeling("开心", 3)
        val mood = first.emotion.current().mood
        val again = EmotionService({ first.rig.store }, first.rig.logs.logger("ati.emotion"), clock = { first.now }, zone = { ZONE })
        assertEquals(mood, again.current().mood, 0.001)
        assertEquals(first.emotion.current().dim("happy"), again.current().dim("happy"), 0.001)
    }

    @Test
    fun `没有对应一轮的变化 详情里按时间找前后的话`() {
        val world = world()
        world.rig.exchange("在吗", "在。")
        world.minutes(1.0)
        world.emotion.onFeeling("轻快", 1)
        val detail = world.emotion.detail(world.emotion.rows().single().long("id"))
        assertTrue("前后两分钟里窗口里的话" in detail && "用户：在吗" in detail && "她：在。" in detail, detail)
        world.minutes(10.0)
        world.emotion.onFeeling("轻快", 1)
        assertTrue("前后两分钟里窗口里没有话。" in world.emotion.detail(world.emotion.rows().last().long("id")))
    }

    @Test
    fun `某一天的记录`() {
        val world = world(startHour = 23)
        world.emotion.onFeeling("轻快", 1)
        world.hours(2.0)
        world.emotion.onFeeling("困", 1)
        val today = java.time.LocalDate.of(2026, 12, 8)
        assertEquals(listOf("轻快"), world.emotion.rowsOn(today).mapNotNull { it["feeling"] as? String })
        assertEquals(listOf("困"), world.emotion.rowsOn(today.plusDays(1)).mapNotNull { it["feeling"] as? String })
    }
}
