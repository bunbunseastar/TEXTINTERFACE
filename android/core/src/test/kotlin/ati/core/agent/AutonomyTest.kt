package ati.core.agent

import ati.core.actions.Codes
import ati.core.llm.ErrorKind
import ati.core.llm.MockProvider
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/*
 * 她自己醒来的那几轮：Agent 这一边的规矩（什么时候叫醒是调度器的事，见 SchedulerTest）。
 */

private fun wakeEvent(detail: String = "上一次你没有写 next_wake_seconds，按默认间隔 5 分钟。") =
    Event(EVENT_SCHEDULED_WAKE, listOf(detail))

private const val TWO_LINES =
    """{"actions": [{"action": "type_text", "params": {"text": "第一句"}}, {"action": "type_text", "params": {"text": "第二句"}}]}"""

class AutonomyTest {

    @Test
    fun `调度器叫醒她 没有用户消息也去问模型 告诉模型为什么醒`() {
        val rig = Rig()
        rig.script.say(type("醒了"))
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()

        assertEquals("醒了", rig.screen.trim())
        val turn = rig.turns.single()
        assertEquals(EVENT_SCHEDULED_WAKE, turn.event)
        assertTrue(turn.texts.isEmpty())
        val request = rig.script.requests.single()
        assertEquals(EVENT_SCHEDULED_WAKE, request.trace["event"])
        val last = rig.lastUserText()
        assertTrue("类型：scheduled_wake" in last)
        assertTrue("发生了什么：\n- " in last)
        assertTrue("到了自主唤醒的时间。没有用户消息，这次醒来是因为时间到了。 上一次你没有写 next_wake_seconds，按默认间隔 5 分钟。" in last)
        assertTrue("这次程序启动以来，用户还没有发过消息。" in last)
        assertTrue("如果是你自己醒来的" in last)
        assertFalse("\"\"\"" in last, "没有用户的话")
    }

    @Test
    fun `她醒来可以什么都不做 程序不替她说话`() {
        val rig = Rig()
        rig.script.say(SILENT)
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals("", rig.screen.trim())
        assertTrue(rig.notices.isEmpty())
        assertTrue(rig.turns.single().decision!!.isSilent)
    }

    @Test
    fun `几件事合成一次唤醒 按时间先后都告诉她`() {
        val rig = Rig()
        rig.script.say(SILENT)
        rig.agent.wake(
            listOf(
                Event(EVENT_SCHEDULED_WAKE, listOf("到点了。"), atMs = 3000),
                Event(EVENT_WINDOW_SHAKEN, listOf("来回掉头了 3 次。"), atMs = 2000),
                Event(EVENT_WINDOW_MOVED, listOf("从 (1, 2) 拖到了 (30, 40)。"), atMs = 1000),
            )
        )
        val turn = rig.turns.single()
        assertEquals(EVENT_WINDOW_SHAKEN, turn.event, "晃比到点更要紧")
        assertEquals(3, turn.details.size)
        assertTrue("拖到了 (30, 40)" in turn.details[0])
        assertTrue("来回掉头了 3 次" in turn.details[1])
        assertTrue("到点了" in turn.details[2])
    }

    @Test
    fun `测试后端在自己醒来时回显事件的种类`() {
        val rig = Rig(provider = MockProvider())
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals("[测试] #1 回显：（没有用户消息，事件：scheduled_wake）", rig.screen.trim())
    }

    // ---- 用户的消息优先 ----

    @Test
    fun `她自己醒来还在想 用户发来消息 放下那一次先回用户`() {
        val rig = Rig(worker = Manual())
        rig.script.say(type("回你"))
        rig.agent.wake(listOf(wakeEvent()))
        assertEquals(AgentState.THINKING, rig.agent.state)
        rig.body.userSays("在吗")
        rig.manual.runAll()
        rig.settle()
        rig.manual.runAll()
        rig.settle()

        assertEquals("> 在吗\n回你", rig.screen.trimEnd())
        assertTrue(rig.notices.isEmpty())
        val (woke, replied) = rig.turns
        assertEquals(Agent.FAILURE_YIELDED, woke.failure)
        assertNull(woke.decision)
        assertEquals(EVENT_USER_MESSAGE, replied.event)
        assertEquals(1, rig.script.requests.size, "放下的那一次没有真的到模型那里")
        assertTrue("上一次事件没有得到你的回应：用户发来了消息，这次自主唤醒让给了用户的消息。" in rig.lastUserText())
    }

    @Test
    fun `她自己醒来正在打字 用户发来消息 这句打完 后面的不做了 也不拿提示打扰用户`() {
        val rig = Rig(cps = 10.0)
        rig.script.say(TWO_LINES, type("来了"))
        rig.agent.wake(listOf(wakeEvent()))
        rig.loop.runDue()
        assertEquals(AgentState.ACTING, rig.agent.state)
        rig.body.userSays("等下")
        rig.settle()

        val (woke, replied) = rig.turns
        assertEquals(listOf(Codes.OK, Codes.CANCELLED_BY_USER_MESSAGE), woke.results.map { it.code })
        assertEquals("用户发来了消息，这一批里还没开始的动作没有执行", woke.results[1].message)
        assertTrue("第一句" in rig.her)
        assertFalse("第二句" in rig.her)
        assertTrue("来了" in rig.her)
        assertTrue(rig.notices.isEmpty())
        assertEquals(EVENT_USER_MESSAGE, replied.event)
        assertTrue("已取消" in rig.lastUserText(), "没做的那个如实告诉她")
    }

    @Test
    fun `她正忙着回用户的时候到点了 不另外叫醒 窗口的事留到下一轮说`() {
        val rig = Rig(worker = Manual())
        rig.script.say(SILENT, SILENT)
        rig.body.userSays("在吗")
        rig.agent.wake(listOf(wakeEvent(), Event(EVENT_WINDOW_SHAKEN, listOf("来回掉头了 2 次。"))))
        rig.manual.runAll()
        rig.settle()
        assertEquals(1, rig.turns.size, "到点的那一次不补")

        rig.body.userSays("喂")
        rig.manual.runAll()
        rig.settle()
        val second = rig.turns[1]
        assertEquals(EVENT_USER_MESSAGE, second.event)
        assertEquals(1, second.details.size)
        val last = rig.lastUserText()
        assertTrue("在这之前还发生了：\n- " in last)
        assertTrue("用户拖着窗口来回晃。 来回掉头了 2 次。" in last)
        assertFalse("到了自主唤醒的时间" in last)
    }

    @Test
    fun `回用户的时候 把调度器攒着的事一并告诉她`() {
        val rig = Rig()
        val waiting = mutableListOf(Event(EVENT_WINDOW_MOVED, listOf("从 (1, 2) 拖到了 (30, 40)。")))
        rig.agent.observations = { waiting.toList().also { waiting.clear() } }
        rig.script.say(SILENT, SILENT)
        rig.body.userSays("在吗")
        rig.settle()
        assertTrue("在这之前还发生了：" in rig.lastUserText())
        assertTrue("用户把窗口挪了个地方。 从 (1, 2) 拖到了 (30, 40)。" in rig.lastUserText())
        rig.body.userSays("喂")
        rig.settle()
        assertTrue(rig.turns[1].details.isEmpty(), "说过的不再说第二遍")
    }

    @Test
    fun `还没开口用户又发来一条 合在一起重新想 顺带的事也还在`() {
        val rig = Rig(config = AgentConfig(replyDelaySeconds = 1.0), worker = Manual())
        val waiting = mutableListOf(Event(EVENT_WINDOW_MOVED, listOf("挪了。")))
        rig.agent.observations = { waiting.toList().also { waiting.clear() } }
        rig.script.say(SILENT)
        rig.body.userSays("在吗")
        rig.loop.advance(1000)
        assertEquals(AgentState.THINKING, rig.agent.state)
        rig.body.userSays("喂")
        rig.loop.advance(1000)
        rig.manual.runAll()
        rig.settle()
        val turn = rig.turns.single()
        assertEquals(listOf("在吗", "喂"), turn.texts)
        assertEquals(1, turn.details.size)
    }

    // ---- 暂停 ----

    @Test
    fun `暂停的时候叫不醒 窗口的事留着 继续以后跟着下一轮说`() {
        val rig = Rig()
        rig.script.say(SILENT)
        rig.body.setPaused(true)
        rig.agent.wake(listOf(wakeEvent(), Event(EVENT_WINDOW_CLICKED, listOf("一共点了 3 下。"))))
        rig.settle()
        assertEquals(0, rig.sent)
        assertTrue(rig.turns.isEmpty())

        rig.body.setPaused(false)
        rig.settle()
        assertEquals(0, rig.sent, "继续以后不补那一次唤醒")
        rig.body.userSays("在吗")
        rig.settle()
        assertTrue("一共点了 3 下" in rig.lastUserText())
    }

    @Test
    fun `她自己醒来在想的时候暂停 那一次放下 继续以后不重来`() {
        val rig = Rig(worker = Manual())
        rig.agent.wake(listOf(wakeEvent()))
        rig.body.setPaused(true)
        assertEquals(AgentState.IDLE, rig.agent.state)
        val turn = rig.turns.single()
        assertEquals(Agent.FAILURE_PAUSED, turn.failure)
        assertTrue(turn.finished)
        assertTrue(rig.notices.isEmpty())

        rig.body.setPaused(false)
        rig.manual.runAll()
        rig.settle()
        assertEquals(1, rig.turns.size)
        assertEquals(1, rig.sent)
        assertEquals("", rig.screen.trim())
    }

    // ---- 调度器说不行 ----

    @Test
    fun `调度器说现在不能自己活动 就不调用模型 窗口的事留着`() {
        val rig = Rig()
        var reason: String? = "免打扰中"
        rig.agent.autonomyGate = { reason }
        rig.script.say(SILENT)
        rig.agent.wake(listOf(wakeEvent(), Event(EVENT_WINDOW_PRESSED, listOf("按了 2 秒才松开。"))))
        rig.settle()
        assertEquals(0, rig.sent)
        assertTrue(rig.turns.isEmpty())

        reason = null
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals(1, rig.sent)
        assertEquals(EVENT_WINDOW_PRESSED, rig.turns.single().event)
        assertTrue("按了 2 秒才松开" in rig.lastUserText())
    }

    @Test
    fun `想到一半不让了 重试之前就停下 不提示用户 用户的消息不受这个管`() {
        // 第一次请求发出去以后、还没回来的时候，次数用完了；回来的输出又不对，本来要让模型改
        val blocked = Rig(worker = Manual())
        var why: String? = null
        blocked.agent.autonomyGate = { why }
        blocked.script.say("不是 JSON", SILENT)
        blocked.agent.wake(listOf(wakeEvent()))
        why = "今天的自主调用次数已经用完"
        blocked.manual.runAll()
        blocked.settle()
        val turn = blocked.turns.single()
        assertEquals("自主活动受到限制：今天的自主调用次数已经用完", turn.failure)
        assertEquals(1, blocked.sent)
        assertTrue(blocked.notices.isEmpty())

        blocked.body.userSays("在吗")
        blocked.manual.runAll()
        blocked.settle()
        assertEquals(2, blocked.sent, "用户的消息照样回")
        assertNull(blocked.turns[1].failure)
    }

    // ---- 出错 ----

    @Test
    fun `自己醒来时出错 同一种只提示一次 成功过一次再出错才再提示`() {
        val rig = Rig(config = AgentConfig(maxRetries = 0, replyDelaySeconds = 0.0))
        rig.script.fail(ErrorKind.AUTH, retryable = false, message = "密钥无效")
        rig.script.fail(ErrorKind.AUTH, retryable = false, message = "密钥无效")
        rig.script.fail(ErrorKind.CONNECTION, retryable = false)
        rig.script.say(SILENT)
        rig.script.fail(ErrorKind.AUTH, retryable = false, message = "密钥无效")

        // 窗口里挨着的几条提示是连在一起的一段：按行数
        fun lines() = rig.notices.flatMap { it.lines() }.filter { it.isNotBlank() }
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals(1, lines().size)
        assertTrue(lines()[0].startsWith("[错误] 模型后端拒绝了密钥"))
        assertTrue(lines()[0].endsWith("（她自己醒来时发生的。之后同样的错误只记入日志。）"))

        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals(1, lines().size, "同样的错不再提示")

        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals(2, lines().size, "另一种错要提示")

        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals(3, lines().size, "中间成功过，再出错重新提示")
        assertEquals(5, rig.turns.size)
    }

    @Test
    fun `用户发消息时出的错 每次都提示`() {
        val rig = Rig(config = AgentConfig(maxRetries = 0, replyDelaySeconds = 0.0))
        repeat(2) { rig.script.fail(ErrorKind.AUTH, retryable = false, message = "密钥无效") }
        rig.body.userSays("在吗")
        rig.settle()
        rig.body.userSays("喂")
        rig.settle()
        assertEquals(2, rig.notices.size)
        assertFalse(rig.notices.any { "她自己醒来时" in it })
    }

    @Test
    fun `自己醒来撞上每分钟的次数上限 不拿「请稍等再发送」打扰用户`() {
        val rig = Rig(config = AgentConfig(maxModelCallsPerMinute = 1, replyDelaySeconds = 0.0))
        rig.script.say(SILENT)
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        rig.agent.wake(listOf(wakeEvent()))
        rig.settle()
        assertEquals(1, rig.sent)
        assertEquals(Agent.FAILURE_CALL_LIMIT, rig.turns[1].failure)
        assertTrue(rig.notices.isEmpty())
    }

    // ---- 和调度器接在一起 ----

    @Test
    fun `接上调度器 没人理她 她到点自己醒 说了多久以后再醒就按那个来`() {
        val rig = Rig()
        val scheduler = Scheduler(rig.body, AutonomySettings(), rig.loop, rig.logs.logger("ati.scheduler"))
        scheduler.onWake = rig.agent::wake
        rig.agent.autonomyGate = { scheduler.blockedReason() }
        rig.agent.observations = scheduler::takePending
        rig.agent.addListener(object : Agent.Listener {
            override fun requestSent(turn: Turn) = scheduler.recordCall(turn)
            override fun turnFinished(turn: Turn) = scheduler.onTurnFinished(turn)
        })
        rig.script.say(
            """{"actions": [{"action": "type_text", "params": {"text": "早"}}], "next_wake_seconds": 120}""",
            SILENT,
            type("嗯"),
            SILENT,
        )

        scheduler.appStarted()
        rig.settle()
        assertEquals(EVENT_APP_STARTED, rig.turns[0].event)
        assertEquals("早", rig.screen.trim())

        rig.loop.advance(119_000)
        assertEquals(1, rig.turns.size)
        rig.loop.advance(2_000)
        rig.settle()
        assertEquals(EVENT_SCHEDULED_WAKE, rig.turns[1].event)
        assertTrue("你建议 2 分钟后醒来" in rig.turns[1].details.single())

        // 用户说话不占自主的次数，并且重新计时
        rig.loop.advance(200_000)
        rig.body.userSays("在吗")
        rig.settle()
        assertEquals(2, scheduler.status().callsToday)
        rig.loop.advance(299_000)
        assertEquals(3, rig.turns.size)
        rig.loop.advance(2_000)
        rig.settle()
        assertEquals(4, rig.turns.size)
        assertEquals(3, scheduler.status().callsToday)

        // 历史里：连着的沉默合成一句，不是一条条重复
        assertTrue(isQuiet(rig.turns[1]) && isQuiet(rig.turns[3]))
        assertFalse(isQuiet(rig.turns[2]))
    }
}
