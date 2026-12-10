package ati.core.memory

import ati.core.FakeMain
import ati.core.agent.DIRECT
import ati.core.agent.EVENT_SCHEDULED_WAKE
import ati.core.agent.Manual
import ati.core.agent.Naming
import ati.core.agent.PROMPT_MEMORY_EXTRACTION
import ati.core.agent.Script
import ati.core.agent.carrierFacts
import ati.core.agent.loadPrompt
import ati.core.llm.ErrorKind
import ati.core.llm.ModelRunner
import ati.core.llm.Role
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class ConsolidationTest {
    private val main = FakeMain()
    private val wallMs: Long get() = (START_SECONDS * 1000).toLong() + main.now
    private val rig = MemoryRig().also { it.clock = { wallMs / 1000.0 } }
    private val store get() = rig.store
    private val script = Script()
    private val worker = Manual()
    private val naming = Naming(name = "阿澄", userName = "阿青", pronoun = "她", selfName = "我")

    private var settings = ConsolidationSettings(extractAfterEvents = 2, idleDelaySeconds = 30.0, maxCallsPerDay = 3)
    private var quiet = true
    private var mock = false
    private var available = true
    private val finished = ArrayList<String>()

    private val consolidator = MemoryConsolidator(
        store = { if (available) store else null },
        settings = { settings },
        provider = { if (mock) null else script },
        prompt = { loadPrompt(PROMPT_MEMORY_EXTRACTION, naming) },
        naming = { naming },
        runner = ModelRunner(worker, DIRECT),
        main = main,
        log = rig.logs.logger("ati.memory"),
        quiet = { quiet },
        wallClockMs = { wallMs },
        zone = { SHANGHAI },
    ).also { it.onFinished = { summary -> finished.add(summary) } }

    @AfterTest
    fun cleanUp() {
        consolidator.close()
        rig.close()
    }

    private fun talk(): Pair<Long, Long> {
        store.startSession("script")
        val first = rig.exchange("我养了一只猫叫年糕", "年糕，好名字。")
        val second = rig.exchange("下周三我要去拔牙，有点怕", "到时候我陪你说说话。")
        return first to second
    }

    private fun answer(first: Long, second: Long) = """
        {"memories": [
          {"category": "semantic", "kind": "user_stated", "content": "阿青养了一只猫，叫年糕", "source_event_id": $first,
           "importance": 4, "confidence": 0.9, "conflicts_with": [], "replaces": [], "emotion": "", "emotion_intensity": 0, "gist": "阿青有只猫"},
          {"category": "episodic", "kind": "user_stated", "content": "阿青说 12 月 16 日要去拔牙，有点怕", "source_event_id": $second,
           "importance": 3, "confidence": 0.9, "emotion": "fear", "emotion_intensity": 0.5, "gist": "阿青要去拔牙"}
        ],
        "tasks": [{"content": "阿青 12 月 16 日去拔牙", "source_event_id": $second, "due": "2026-12-16"}],
        "finished_tasks": []}
    """.trimIndent()

    @Test
    fun `攒够了 空闲了 整理一次 记下模型挑出来的事`() {
        val (first, second) = talk()
        script.say(answer(first, second))

        consolidator.scheduleCheck()
        main.advance(29_000)
        assertFalse(consolidator.isRunning, "还没闲够 30 秒")
        main.advance(1_000)
        assertTrue(consolidator.isRunning)
        worker.runAll()

        assertFalse(consolidator.isRunning)
        assertEquals(listOf("新记下 2 条，重复 0 条，新事项 1 件，了结事项 0 件，没有采用 0 条"), finished)
        val memories = store.memories()
        assertEquals(setOf("阿青养了一只猫，叫年糕", "阿青说 12 月 16 日要去拔牙，有点怕"), memories.map { it.string("content") }.toSet())
        assertTrue(memories.all { it.string("origin") == "extraction" })
        val task = store.openTasks().single()
        assertEquals("阿青 12 月 16 日去拔牙", task.string("content"))
        assertEquals(store.dateStart(java.time.LocalDate.parse("2026-12-16")), task.double("due_at"))
        assertEquals(1, consolidator.callsToday())
        assertTrue(consolidator.pending().isEmpty(), "整理过的不再整理")
    }

    @Test
    fun `给模型的请求里有原始记录 称呼 今天的日子 已经记得的事`() {
        val (first, _) = talk()
        rig.turn(ati.core.agent.EVENT_USER_MESSAGE, "记一下")
        rig.service.remember(RememberRequest("阿青喜欢下雨天", "semantic", importance = 5))
        rig.current = null
        script.say("""{"memories": [], "tasks": [], "finished_tasks": []}""")

        assertEquals("已开始整理", consolidator.runNow())
        worker.runAll()

        val request = script.requests.single()
        val system = request.messages.first { it.role == Role.SYSTEM }.content
        val user = request.messages.first { it.role == Role.USER }.content
        assertTrue("你在帮阿澄整理记忆" in system, system)
        assertTrue("她自己写成「我」，用户写成「阿青」" in system)
        assertTrue("今天是 2026-12-08（星期二）" in system, system)
        assertFalse("{" + "user_name}" in system)
        assertFalse("{content_rule}" in system)
        assertTrue("[事件 #$first] 12-08 20:15 user_message" in user, user)
        assertTrue("  用户：我养了一只猫叫年糕" in user)
        assertTrue("  角色：年糕，好名字。" in user)
        assertTrue("阿青喜欢下雨天" in user, "已经记得的事要给它看，免得重复记")
        assertEquals("extraction", request.schemaName)
    }

    @Test
    fun `模型的输出只是提议 来源不对的 冒充用户说的 类别不认识的 都不采用`() {
        store.startSession("script")
        val spoken = rig.exchange("今天好累", "那就歇一会儿。")
        val wake = rig.finish(rig.turn(EVENT_SCHEDULED_WAKE), "move_window" to mapOf("x" to 10, "y" to 20))!!
        script.say(
            """
            {"memories": [
              {"category": "semantic", "kind": "observed", "content": "凭空编出来的一件事情", "source_event_id": 9999},
              {"category": "semantic", "kind": "user_stated", "content": "阿青说过要搬家去海边", "source_event_id": $wake},
              {"category": "secret-plan", "kind": "observed", "content": "类别是模型自己编的", "source_event_id": $spoken},
              "不是对象",
              {"category": "episodic", "kind": "observed", "content": "阿青说今天很累", "source_event_id": $spoken}
            ],
            "tasks": [{"content": "去年就该做完的事情", "source_event_id": $spoken, "due": "2020-01-01"}],
            "finished_tasks": [{"task_id": 77}]}
            """.trimIndent()
        )

        consolidator.runNow()
        worker.runAll()

        assertEquals(listOf("新记下 1 条，重复 0 条，新事项 1 件，了结事项 0 件，没有采用 4 条"), finished)
        assertEquals(listOf("阿青说今天很累"), store.memories().map { it.string("content") })
        assertEquals(null, store.openTasks().single()["due_at"], "过去的日子不采用，事还是记下")
        // 日志里只有编号和程序自己的话
        for (secret in listOf("凭空编出来", "搬家", "secret-plan", "今天很累", "去年就该")) {
            assertFalse(secret in rig.logText, "日志里不能有：$secret")
        }
    }

    @Test
    fun `看不懂的输出不移动进度 下次还整理这一批 调用失败也一样`() {
        talk()
        script.say("我觉得没有什么值得记的。")
        consolidator.runNow()
        worker.runAll()
        assertTrue(finished.single().startsWith("模型给的东西程序看不懂"), finished.single())
        assertEquals(2, consolidator.pending().size)

        script.fail(ErrorKind.CONNECTION)
        consolidator.runNow()
        worker.runAll()
        assertTrue(finished.last().startsWith("模型调用失败"), finished.last())
        assertEquals(2, consolidator.pending().size)
        assertEquals(2, consolidator.callsToday(), "失败的也算调用过")
    }

    @Test
    fun `不合适的时候不整理 没攒够 她在忙 用的是测试后端 关掉了 今天次数用完`() {
        store.startSession("script")
        rig.exchange("在吗", "在。")
        assertFalse(consolidator.check(), "只有一个事件，没攒够")

        rig.exchange("今天下雨了", "嗯，听见了。")
        quiet = false
        assertFalse(consolidator.check(), "她在忙")
        quiet = true

        mock = true
        assertFalse(consolidator.check())
        assertTrue("测试后端" in consolidator.lastResult)
        assertEquals(0, consolidator.callsToday(), "没有发出去的不算次数")
        mock = false

        settings = settings.copy(enabled = false)
        assertFalse(consolidator.check())
        settings = settings.copy(enabled = true, maxCallsPerDay = 0)
        assertFalse(consolidator.check(), "今天的次数用完了")

        available = false
        assertFalse(consolidator.check(), "记忆库用不了")
        assertEquals("记忆库现在用不了", consolidator.runNow())
        assertTrue(script.requests.isEmpty())
    }

    @Test
    fun `只有她自己醒来又什么都没做的事件 不值得整理`() {
        store.startSession("script")
        repeat(3) { rig.finish(rig.turn(EVENT_SCHEDULED_WAKE)) }
        assertFalse(consolidator.check())
        assertTrue(script.requests.isEmpty())
    }

    @Test
    fun `记忆库中途换过了 这一次的结果不用`() {
        val (first, second) = talk()
        script.say(answer(first, second))
        consolidator.runNow()
        consolidator.forget()
        worker.runAll()
        assertTrue(store.memories().isEmpty())
        assertTrue(finished.isEmpty())
        assertFalse(consolidator.isRunning)
    }

    @Test
    fun `会不会自动整理 如实写给她`() {
        val own = carrierFacts(memory = true, consolidates = false)
        val both = carrierFacts(memory = true, consolidates = true)
        assertTrue("长期记忆只有你自己用 remember 记下的那些" in own)
        assertFalse("程序在你空闲的时候也会单独整理一次" in own)
        assertTrue("程序在你空闲的时候也会单独整理一次" in both)
        assertFalse("程序不会替你挑" in both)
        assertTrue("外部记忆系统现在不能用" in carrierFacts(memory = false, consolidates = true))

        // 用户允许了她叫出收起的窗口：两句跟着换，别的不变
        val reappear = carrierFacts(memory = true, consolidates = true, mayReappear = true)
        assertTrue("亲手收起了你的窗口" in both && "你不能自己打开" in both)
        assertFalse("亲手收起了你的窗口" in reappear || "你不能自己打开" in reappear)
        assertTrue("你可以自己再打开（show_window）" in reappear && "开着免打扰，或者今天的自主调用次数用完了" in reappear)
        assertEquals(both.lines().size, reappear.lines().size)
    }
}
