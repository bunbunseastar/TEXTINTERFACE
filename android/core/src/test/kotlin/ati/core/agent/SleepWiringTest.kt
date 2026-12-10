package ati.core.agent

import ati.core.FakeMain
import ati.core.actions.DEFAULT_PERMISSIONS
import ati.core.actions.FakeWindow
import ati.core.actions.PermissionManager
import ati.core.actions.buildDefaultRegistry
import ati.core.actions.buildObservation
import ati.core.body.TerminalBody
import ati.core.emotion.ASLEEP_NOTICE
import ati.core.emotion.FEELING_NAMES
import ati.core.emotion.GO_TO_SLEEP
import ati.core.emotion.ONLY_SAID_NOTE
import ati.core.emotion.RestSettings
import ati.core.emotion.SLEEP_PERMISSIONS
import ati.core.emotion.Slumber
import ati.core.emotion.World
import ati.core.emotion.ZONE
import ati.core.emotion.registerSleepAction
import ati.core.llm.Role
import ati.core.log.Logs
import ati.core.memory.MEMORY_ACTION_NAMES
import ati.core.persona.CharacterProfile
import java.time.ZoneId
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** 2026-12-08 23:00:00（北京时间） */
private const val NIGHT = 1_796_742_000_000L

private const val ONLY_SAID = """{"actions": [{"action": "type_text", "params": {"text": "那我去睡了"}}]}"""
private const val SAID_AND_DID =
    """{"actions": [{"action": "type_text", "params": {"text": "那我去睡了"}}, {"action": "go_to_sleep", "params": {"minutes": 30}}]}"""

/** 睡觉接到角色核心上：睡着时的消息先收着；说了去睡却没带动作时把事实告诉她一次。模型的话都是测试写的。 */
class AgentSleepTest {
    private val worlds = mutableListOf<World>()

    @AfterTest
    fun cleanUp() {
        for (world in worlds) world.rig.close()
    }

    private fun wired(config: AgentConfig = AgentConfig(replyDelaySeconds = 0.0)): Pair<Rig, World> {
        val world = World(startHour = 23).also { worlds.add(it) }
        val rig = Rig(config = config, table = DEFAULT_PERMISSIONS + SLEEP_PERMISSIONS)
        registerSleepAction(rig.registry, world.slumber) { ZONE }
        rig.agent.sleepGate = { world.slumber.hold(it) }
        rig.agent.reminder = world.slumber::onlySaidNote
        world.slumber.addListener(object : Slumber.Listener {
            override fun woke(reason: String, details: List<String>, held: List<String>) {
                if (held.isEmpty()) return
                rig.agent.carry(Event(EVENT_WOKE_UP, details, NIGHT))
                rig.agent.handleHeldMessages(held)
            }
        })
        return rig to world
    }

    // ---- 说了去睡却没带动作 ----

    @Test
    fun `她只说了去睡 程序把事实告诉她一次 她补上动作就真的睡着了`() {
        val (rig, world) = wired()
        rig.script.say(ONLY_SAID, SAID_AND_DID)
        rig.body.userSays("晚安")
        rig.settle()

        assertEquals(2, rig.script.requests.size)
        val (first, second) = rig.script.requests
        assertEquals(first.messages, second.messages.take(first.messages.size), "重新问的时候，前面的内容一个字不变")
        val added = second.messages.drop(first.messages.size)
        assertEquals(listOf(Role.ASSISTANT, Role.USER), added.map { it.role })
        assertEquals(ONLY_SAID, added[0].content)
        assertEquals(ONLY_SAID_NOTE, added[1].content)

        assertEquals("那我去睡了", rig.her.trimEnd(), "头一次的输出没有执行，话只出来一遍")
        assertTrue(world.slumber.asleep)
        val turn = rig.turns.single()
        assertEquals(listOf("type_text", GO_TO_SLEEP), turn.results.map { it.action })
        assertTrue(turn.results.all { it.ok })
        assertEquals(2, turn.attempts)
        assertNull(turn.failure)
        assertTrue(rig.notices.isEmpty(), "这件事不打扰用户")
    }

    @Test
    fun `她原样再返回一次 就照原样做 一轮里不问第二遍`() {
        val (rig, world) = wired()
        rig.script.say(ONLY_SAID, ONLY_SAID)
        rig.body.userSays("晚安")
        rig.settle()
        assertEquals(2, rig.script.requests.size)
        assertEquals("那我去睡了", rig.her.trimEnd())
        assertFalse(world.slumber.asleep, "程序不替她睡")

        // 下一轮可以再告诉她一次
        rig.script.say(ONLY_SAID, SAID_AND_DID)
        rig.body.userSays("还没睡？")
        rig.settle()
        assertEquals(4, rig.script.requests.size)
        assertTrue(world.slumber.asleep)
    }

    @Test
    fun `重新输出的那次不合协议 就用原来那次`() {
        val (rig, world) = wired()
        rig.script.say(ONLY_SAID, "我不想按格式写")
        rig.body.userSays("晚安")
        rig.settle()
        assertEquals(2, rig.script.requests.size, "不为这个再去纠正")
        assertEquals("那我去睡了", rig.her.trimEnd())
        assertFalse(world.slumber.asleep)
        assertNull(rig.turns.single().failure)
        assertTrue(rig.notices.isEmpty())
    }

    @Test
    fun `重新输出的那次请求失败 也用原来那次 不重试`() {
        val (rig, _) = wired()
        rig.script.say(ONLY_SAID)
        rig.script.fail()
        rig.body.userSays("晚安")
        rig.settle()
        assertEquals(2, rig.script.requests.size)
        assertEquals("那我去睡了", rig.her.trimEnd())
        assertNull(rig.turns.single().failure)
        assertTrue(rig.notices.isEmpty())
    }

    @Test
    fun `调用次数用完了 就不再问 直接用原来那次`() {
        val (rig, _) = wired(AgentConfig(replyDelaySeconds = 0.0, maxModelCallsPerMinute = 1))
        rig.script.say(ONLY_SAID)
        rig.body.userSays("晚安")
        rig.settle()
        assertEquals(1, rig.script.requests.size)
        assertEquals("那我去睡了", rig.her.trimEnd())
        assertNull(rig.turns.single().failure)
        assertTrue(rig.notices.isEmpty(), "不拿「请稍等再发送」打扰用户")
    }

    @Test
    fun `带了动作 说的是别人 或者用户关了这个提醒 都不多问`() {
        val (rig, world) = wired()
        rig.script.say(type("阿青去睡吧"))
        rig.body.userSays("困了")
        rig.settle()
        assertEquals(1, rig.script.requests.size)

        world.settings = RestSettings(remindWhenOnlySaid = false)
        rig.script.say(ONLY_SAID)
        rig.body.userSays("晚安")
        rig.settle()
        assertEquals(2, rig.script.requests.size)
        assertFalse(world.slumber.asleep)

        world.settings = RestSettings()
        rig.script.say(SAID_AND_DID)
        rig.body.userSays("去吧")
        rig.settle()
        assertEquals(3, rig.script.requests.size)
        assertTrue(world.slumber.asleep)
    }

    @Test
    fun `检查出错 不影响她说话`() {
        val rig = Rig()
        rig.agent.reminder = { error("坏了") }
        rig.script.say(type("在的"))
        rig.body.userSays("在吗")
        rig.settle()
        assertEquals("在的", rig.her.trimEnd())
        assertEquals(1, rig.script.requests.size)
    }

    // ---- 睡着时的消息 ----

    @Test
    fun `睡着时用户发的消息先收着 不调用模型 醒来一起交给她`() {
        val (rig, world) = wired(AgentConfig(replyDelaySeconds = 3.0))
        var heard = 0
        rig.agent.userInput = { heard++ }
        world.slumber.fallAsleep(60.0)
        rig.body.userSays("在吗")
        rig.body.userSays("醒醒")
        rig.loop.advance(60_000)
        rig.settle()
        assertTrue(rig.script.requests.isEmpty(), "她睡着了，听不见")
        assertEquals(AgentState.IDLE, rig.agent.state)
        assertEquals(listOf(ASLEEP_NOTICE), world.notices, "只告诉用户一次")
        assertEquals(2, world.slumber.heldCount)
        assertEquals(0, heard, "睡着时发来的，她还没收到")

        world.minutes(20.0)
        rig.script.say(type("刚睡着"))
        assertTrue(world.slumber.wake())
        rig.settle()

        val turn = rig.turns.single()
        assertEquals(EVENT_USER_MESSAGE, turn.event)
        assertEquals(listOf("在吗", "醒醒"), turn.texts)
        val text = rig.lastUserText()
        assertTrue("内容（用户连续发送了 2 条）" in text)
        assertTrue("在这之前还发生了：" in text)
        assertTrue("睡了 20 分钟" in text, text)
        assertTrue("用户点了「叫醒她」，把你叫醒了。" in text)
        assertTrue("睡着的时候用户发来了 2 条消息" in text)
        assertEquals(1, rig.script.requests.size, "两条合成一轮回")
        assertEquals(2, heard)
        assertEquals("刚睡着", rig.her.trimEnd())
        assertEquals(0, world.slumber.heldCount)

        // 醒了以后照常
        rig.script.say(SILENT)
        rig.body.userSays("早")
        rig.loop.advance(3_000)
        rig.settle()
        assertEquals(2, rig.script.requests.size)
        assertFalse("在这之前还发生了" in rig.lastUserText(), "睡醒的事只说一次")
    }

    @Test
    fun `没接睡觉的时候 一切照旧`() {
        val rig = Rig()
        rig.script.say(ONLY_SAID)
        rig.body.userSays("晚安")
        rig.settle()
        assertEquals(1, rig.script.requests.size)
        assertEquals("那我去睡了", rig.her.trimEnd())
    }
}

/** 提示里关于情绪、下次醒来的那几句：开放了才有。 */
class ContextFeelingTest {
    private val registry = buildDefaultRegistry()
    private val body = TerminalBody().also { it.windowController = FakeWindow() }
    private val conversation = Conversation(wallClockMs = { NIGHT })
    private val character = CharacterProfile(characterId = "mine", identity = "我是阿澄。")

    private fun permissions(vararg revoked: String) =
        PermissionManager(DEFAULT_PERMISSIONS, clockSeconds = { 0.0 }).also { made -> made.setGrantedCheck { it !in revoked } }

    private fun builder(permissions: PermissionManager, status: (() -> String)?) = ContextBuilder(
        systemPrompt = composeSystem(character.identity, "这里是规则。"),
        decisionPrompt = "现在轮到你决定。",
        character = character,
        registry = registry,
        permissions = permissions,
        zone = { ZoneId.of("Asia/Shanghai") },
        wallClockMs = { NIGHT },
        emotionStatus = status,
    )

    private fun request(builder: ContextBuilder, permissions: PermissionManager) =
        builder.build(conversation.begin(EVENT_USER_MESSAGE, listOf("在吗")), emptyList(), buildObservation(body, permissions))

    @Test
    fun `开放了感受情绪 提示里有现在的状态 决定里可以带 feeling`() {
        val permissions = permissions()
        val builder = builder(permissions) { "心情 +12（还不错），精力 70，无聊 5。" }
        assertTrue(builder.feelingsEnabled())
        val protocol = builder.protocolText()
        assertTrue("\"feeling\"" in protocol)
        for (name in FEELING_NAMES) assertTrue(name in protocol, name)

        val request = request(builder, permissions)
        val user = request.messages.last().content
        assertTrue("你现在的状态" in user)
        assertTrue("心情 +12（还不错），精力 70，无聊 5。" in user)
        assertFalse("心情 +12" in request.messages.first().content, "每次都不一样的东西不放进系统提示词")
        assertEquals(decisionSchema(registry.names().filter { permissions.isEnabled(it) }, feeling = true), request.responseSchema)
    }

    @Test
    fun `收回了感受情绪 或者没有情绪服务 这些都没有`() {
        val revoked = permissions(FEEL_EMOTION)
        val granted = permissions()
        for ((builder, table) in listOf(builder(revoked) { "心情 +12" } to revoked, builder(granted, null) to granted)) {
            assertFalse(builder.feelingsEnabled())
            assertFalse("feeling" in builder.protocolText())
            val request = request(builder, table)
            assertFalse("你现在的状态" in request.messages.last().content)
            assertEquals(decisionSchema(registry.names().filter { table.isEnabled(it) }), request.responseSchema)
        }
    }

    @Test
    fun `情绪服务没东西可说 就不放空的一节`() {
        val permissions = permissions()
        val builder = builder(permissions) { "" }
        assertTrue("\"feeling\"" in builder.protocolText())
        assertFalse("你现在的状态" in request(builder, permissions).messages.last().content)
    }

    @Test
    fun `收回了安排下次醒来 协议里就不提 next_wake_seconds`() {
        assertTrue("next_wake_seconds" in builder(permissions(), null).protocolText())
        assertFalse("next_wake_seconds" in builder(permissions(SCHEDULE_WAKE), null).protocolText())
    }

    @Test
    fun `载体的实际情况里说了睡觉是怎么回事`() {
        val system = builder(permissions(), null).buildSystem()
        assertTrue("动作协议里有 go_to_sleep 时" in system)
        assertTrue("woke_up" in system)
    }
}

/** 调度器：她睡着时不唤醒；睡醒时把这件事告诉她；收回「安排下次醒来」以后按默认间隔。 */
class SchedulerSleepTest {
    private val loop = FakeMain()
    private val window = FakeWindow()
    private val body = TerminalBody().also { it.windowController = window }
    private val wall: Long get() = NIGHT + loop.now
    private var asleep = false
    private var canSchedule = true
    private var present = true
    private val wakes = mutableListOf<List<Event>>()
    private var number = 0

    private fun scheduler(settings: AutonomySettings = AutonomySettings()) = Scheduler(
        body, settings, loop, Logs().logger("ati.scheduler"), MemoryAutonomyStore(),
        wallClockMs = { wall }, zone = { ZoneId.of("Asia/Shanghai") }, present = { present },
        asleep = { asleep }, canSchedule = { canSchedule },
    ).also { made -> made.onWake = { wakes.add(it) } }

    private fun finish(scheduler: Scheduler, event: String = EVENT_SCHEDULED_WAKE, nextWake: Double? = null) {
        val turn = Turn(++number, event, emptyList(), emptyList(), wall)
        turn.decision = ModelDecision(emptyList(), nextWake)
        turn.finished = true
        scheduler.onTurnFinished(turn)
    }

    private fun minutes(count: Int) = loop.advance(count * 60_000L)

    private fun wokeUp() = Event(EVENT_WOKE_UP, listOf("你睡了 40 分钟。"), wall)

    @Test
    fun `她睡着的时候 到点也不唤醒 醒来马上告诉她`() {
        val scheduler = scheduler()
        finish(scheduler)
        asleep = true
        assertEquals(Scheduler.BLOCK_ASLEEP, scheduler.status().blocked)
        minutes(40)
        assertTrue(wakes.isEmpty())

        asleep = false
        assertTrue(scheduler.wakeFromSleep(wokeUp()))
        val events = wakes.single()
        assertEquals(EVENT_WOKE_UP, primaryType(events))
        assertEquals("你睡了 40 分钟。", events.first { it.type == EVENT_WOKE_UP }.details.single())
    }

    @Test
    fun `睡着的时候用户动窗口 她不知道 不留到醒来再说 记着的日子照样留着`() {
        val scheduler = scheduler()
        finish(scheduler)
        asleep = true
        scheduler.publish(Event(EVENT_WINDOW_SHAKEN, listOf("晃"), wall))
        scheduler.publish(Event(EVENT_WINDOW_MOVED, listOf("挪"), wall))
        scheduler.publish(Event(EVENT_USER_RETURNED, listOf("解锁"), wall))
        scheduler.publish(Event(EVENT_TASK_DUE, listOf("到日子了"), wall))
        minutes(10)
        assertTrue(wakes.isEmpty())

        asleep = false
        assertTrue(scheduler.wakeFromSleep(wokeUp()))
        assertEquals(listOf(EVENT_WOKE_UP, EVENT_TASK_DUE), wakes.single().map { it.type })
    }

    @Test
    fun `睡醒时正暂停着 不单独唤醒 留到下一次一并告诉她`() {
        val scheduler = scheduler()
        finish(scheduler)
        body.setPaused(true)
        assertFalse(scheduler.wakeFromSleep(wokeUp()))
        minutes(10)
        assertTrue(wakes.isEmpty())

        body.setPaused(false)
        minutes(10)
        assertTrue(EVENT_WOKE_UP in wakes.single().map { it.type })
    }

    @Test
    fun `睡醒时手机屏幕关着 不调用模型 等用户解锁以后再告诉她`() {
        val scheduler = scheduler()
        finish(scheduler)
        asleep = true
        present = false
        scheduler.onPresenceChanged(false)
        minutes(40)
        asleep = false
        assertFalse(scheduler.wakeFromSleep(wokeUp()))
        assertTrue(scheduler.status().waitingForUser)
        minutes(30)
        assertTrue(wakes.isEmpty(), "屏幕关着，没有人看得见她")

        present = true
        scheduler.onPresenceChanged(true)
        loop.advance(2_000)
        assertTrue(wakes.isEmpty(), "刚拿起手机，稍等片刻")
        loop.advance(2_000)
        assertEquals(EVENT_WOKE_UP, primaryType(wakes.single()))
        assertFalse(EVENT_SCHEDULED_WAKE in wakes.single().map { it.type }, "不另外加一条「到时间了」")
    }

    @Test
    fun `自主活动关着 睡醒也不唤醒 这件事等用户说话时一并告诉她`() {
        val scheduler = scheduler(AutonomySettings(enabled = false))
        assertFalse(scheduler.wakeFromSleep(wokeUp()))
        minutes(60)
        assertTrue(wakes.isEmpty())
        assertEquals(listOf(EVENT_WOKE_UP), scheduler.takePending().map { it.type })
    }

    @Test
    fun `启动时就该醒了 这件事算作这次唤醒的原因`() {
        val scheduler = scheduler()
        finish(scheduler)
        scheduler.publish(wokeUp())
        assertEquals("你睡醒了。", scheduler.status().nextWakeReason)
        minutes(2)
        assertEquals(EVENT_WOKE_UP, primaryType(wakes.single()))
    }

    @Test
    fun `收回了安排下次醒来 她写了也按默认间隔 并且如实告诉她`() {
        val scheduler = scheduler()
        canSchedule = false
        finish(scheduler, nextWake = 1800.0)
        assertEquals(wall + 300_000, scheduler.status().nextWakeAtMs)
        val text = scheduler.describeForModel()
        assertFalse("next_wake_seconds" in text, text)
        assertTrue("程序大约每 5 分钟叫醒你一次" in text, text)

        minutes(5)
        val detail = wakes.single().single().details.single()
        assertTrue("「安排下次醒来的时间」这项能力现在没有开放，按默认间隔 5 分钟。" in detail, detail)

        canSchedule = true
        finish(scheduler, nextWake = 1800.0)
        assertEquals(wall + 1_800_000, scheduler.status().nextWakeAtMs)
        assertTrue("next_wake_seconds" in scheduler.describeForModel())
    }
}

class CapabilitiesTest {

    @Test
    fun `默认全部开放 不认识的名字也算开放`() {
        val manager = CapabilityManager()
        assertTrue(ALL_CAPABILITIES.all { manager.isGranted(it) })
        assertTrue(manager.isGranted("以后才有的动作"))
        assertEquals("L4", manager.level())
        assertEquals("L4 环境感知（全部开放）", manager.describe())
        assertEquals(ALL_CAPABILITIES.toSet(), CAPABILITY_NAMES.keys, "每一项都有给人看的名字")
        assertEquals(ALL_CAPABILITIES.size, ALL_CAPABILITIES.toSet().size, "一项能力只属于一级")
    }

    @Test
    fun `每个动作都归在某一级里 睡觉 情绪 安排醒来也在`() {
        val registered = buildDefaultRegistry().names().toSet() + MEMORY_ACTION_NAMES + GO_TO_SLEEP + ati.core.actions.INTERACTION_ACTION_NAMES
        assertEquals(emptySet(), registered - ALL_CAPABILITIES.toSet(), "有动作没归进任何一级")
        assertEquals(setOf(SCHEDULE_WAKE, FEEL_EMOTION), ALL_CAPABILITIES.toSet() - registered, "不是动作的能力只有这两项")
    }

    @Test
    fun `按等级开放 这一级以下的都开 以上的都收回`() {
        val saved = mutableListOf<Set<String>>()
        var changes = 0
        val manager = CapabilityManager(save = { saved.add(it) })
        manager.addListener { changes++ }

        manager.setLevel("L0")
        assertEquals("L0", manager.level())
        assertEquals("L0 文字通信", manager.describe())
        assertTrue(manager.isGranted("type_text") && manager.isGranted("append_text"))
        assertFalse(manager.isGranted("wait") || manager.isGranted(GO_TO_SLEEP) || manager.isGranted("move_window"))
        assertEquals(ALL_CAPABILITIES.toSet() - setOf("type_text", "append_text"), saved.single())
        assertEquals(1, changes)

        manager.setLevel("L0")
        assertEquals(1, saved.size, "没变就不存")

        manager.setLevel("L1")
        assertTrue(manager.isGranted(GO_TO_SLEEP) && manager.isGranted(FEEL_EMOTION) && manager.isGranted(SCHEDULE_WAKE))
        assertFalse(manager.isGranted("shout"))
        assertEquals(capabilitiesUpTo("L1"), ALL_CAPABILITIES.filter { manager.isGranted(it) })
        assertFailsWith<IllegalArgumentException> { manager.setLevel("L9") }
    }

    @Test
    fun `可以单独开放 收回 对不上任何一级时如实说`() {
        val saved = mutableListOf<Set<String>>()
        val manager = CapabilityManager(save = { saved.add(it) })
        manager.setGranted(GO_TO_SLEEP, false)
        assertFalse(manager.isGranted(GO_TO_SLEEP))
        assertNull(manager.level())
        assertEquals("自己调过：开放 ${ALL_CAPABILITIES.size - 1} 项，收回 1 项", manager.describe())
        assertEquals(setOf(GO_TO_SLEEP), saved.single())

        manager.setGranted(GO_TO_SLEEP, false)
        manager.setGranted("没有这项", false)
        assertEquals(1, saved.size)
        assertTrue(manager.isGranted("没有这项"))

        manager.setGranted(GO_TO_SLEEP, true)
        assertEquals("L4", manager.level())
        assertEquals(emptySet(), saved.last())
    }

    @Test
    fun `存下来的是收回了哪些 重新打开还在 不认识的丢掉`() {
        val manager = CapabilityManager(revoked = setOf("observe_body", "早就没有的能力"))
        assertEquals(setOf("observe_body"), manager.revoked())
        assertEquals("L3", manager.level())
        assertEquals("L3 窗口身体", manager.describe())
    }

    @Test
    fun `接到权限表上 收回的动作就用不了`() {
        val manager = CapabilityManager()
        val permissions = PermissionManager(DEFAULT_PERMISSIONS + SLEEP_PERMISSIONS, clockSeconds = { 0.0 })
        permissions.setGrantedCheck { manager.isGranted(it) }
        assertTrue(permissions.isEnabled("move_window") && permissions.isEnabled(GO_TO_SLEEP))
        manager.setLevel("L2")
        assertFalse(permissions.isEnabled("move_window"))
        assertTrue(permissions.isEnabled("shout") && permissions.isEnabled(GO_TO_SLEEP))
        assertTrue(permissions.isConfigured("move_window"), "动作测试页上的开关没有动")
    }
}
