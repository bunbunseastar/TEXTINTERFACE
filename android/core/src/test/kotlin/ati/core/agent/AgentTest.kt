package ati.core.agent

import ati.core.FakeMain
import ati.core.actions.ActionExecutor
import ati.core.actions.Codes
import ati.core.actions.DEFAULT_PERMISSIONS
import ati.core.actions.FakeWindow
import ati.core.actions.PermissionManager
import ati.core.actions.Status
import ati.core.actions.buildDefaultRegistry
import ati.core.body.TerminalBody
import ati.core.body.Voice
import ati.core.llm.CancelToken
import ati.core.llm.ErrorKind
import ati.core.llm.LlmProvider
import ati.core.llm.LlmProviderError
import ati.core.llm.LlmRequest
import ati.core.llm.LlmResponse
import ati.core.llm.MockProvider
import ati.core.llm.ModelRunner
import ati.core.llm.Role
import ati.core.llm.TokenUsage
import ati.core.log.Logs
import ati.core.log.Record
import ati.core.log.Sink
import ati.core.persona.CharacterProfile
import ati.core.persona.loadExampleCharacter
import java.util.concurrent.Executor
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

internal val DIRECT = Executor { it.run() }

/** 先攒着，叫它跑才跑：用来停在「请求发出去了、还没回来」的那一刻。 */
internal class Manual : Executor {
    val tasks = ArrayDeque<Runnable>()
    override fun execute(command: Runnable) {
        tasks.addLast(command)
    }

    fun runAll() {
        while (tasks.isNotEmpty()) tasks.removeFirst().run()
    }
}

/** 照安排好的顺序回话或者报错，并记下真正收到的每个请求。 */
internal class Script(override val typeName: String = "script") : LlmProvider {
    override val model = "x"
    val requests = mutableListOf<LlmRequest>()
    private val steps = ArrayDeque<Any>()

    fun say(vararg outputs: String) = outputs.forEach { steps.addLast(it) }

    fun give(response: LlmResponse) = steps.addLast(response)

    fun fail(kind: ErrorKind = ErrorKind.CONNECTION, retryable: Boolean = true, message: String = "连不上服务器") =
        steps.addLast(LlmProviderError(message, kind, retryable))

    override fun generate(request: LlmRequest, cancel: CancelToken?): LlmResponse {
        cancel?.raiseIfCancelled()
        requests.add(request)
        return when (val step = steps.removeFirstOrNull() ?: error("测试没有安排这一次的回话")) {
            is LlmProviderError -> throw step
            is LlmResponse -> step
            else -> LlmResponse(step as String, typeName, model)
        }
    }
}

internal fun type(text: String) = """{"actions": [{"action": "type_text", "params": {"text": "$text"}}]}"""

internal const val SILENT = """{"actions": []}"""

internal fun builderFor(character: CharacterProfile, permissions: PermissionManager, registry: ati.core.actions.ActionRegistry): ContextBuilder {
    val naming = character.naming("她")
    return ContextBuilder(
        systemPrompt = composeSystem(character.identity, loadPrompt(PROMPT_SYSTEM, naming)),
        decisionPrompt = loadPrompt(PROMPT_DECISION, naming),
        character = character,
        registry = registry,
        permissions = permissions,
    )
}

internal class Rig(
    val provider: LlmProvider = Script(),
    config: AgentConfig = AgentConfig(replyDelaySeconds = 0.0),
    val worker: Executor = DIRECT,
    table: Map<String, Boolean> = DEFAULT_PERMISSIONS,
    cps: Double = 2000.0,
) {
    val script: Script get() = provider as Script
    val manual: Manual get() = worker as Manual
    val records = mutableListOf<Record>()
    val logs = Logs().apply { addSink(Sink { records.add(it) }) }
    val window = FakeWindow()
    val body = TerminalBody(defaultCps = cps).also { it.windowController = window }
    val loop = FakeMain()
    val registry = buildDefaultRegistry()
    val permissions = PermissionManager(table, clockSeconds = { loop.now / 1000.0 })
    val executor = ActionExecutor(registry, permissions, body, loop, logs.logger("ati.actions")) { true }
    val agent = Agent(
        body, provider, ModelRunner(worker, DIRECT), logs.logger("ati.agent"), executor,
        builderFor(loadExampleCharacter(), permissions, registry), loop, config,
    )
    val states = mutableListOf<AgentState>()
    val finished = mutableListOf<Turn>()
    var sent = 0

    init {
        body.addListener(object : TerminalBody.Listener {
            override fun userMessage(text: String) = agent.onUserMessage(text)
            override fun userTyping() = agent.onUserTyping()
            override fun pausedChanged(paused: Boolean) = agent.onPausedChanged()
        })
        agent.addListener(object : Agent.Listener {
            override fun stateChanged(state: AgentState) {
                states.add(state)
            }

            override fun requestSent(turn: Turn) {
                sent++
            }

            override fun turnFinished(turn: Turn) {
                finished.add(turn)
            }
        })
    }

    /** 把眼下能做的都做了（主线程上排着的事、正在打的字），钟不往前拨。 */
    fun flush() {
        var guard = 0
        do {
            loop.runDue()
            while (body.wantsTicks && guard++ < 100_000) body.tick(250.0)
            loop.runDue()
        } while (body.wantsTicks && guard++ < 100_000)
    }

    /** 一直跑到她闲下来：字打完，该等的等完，排着的消息都回完。钟会往前拨。 */
    fun settle() {
        var guard = 0
        while (true) {
            flush()
            if (body.isPaused) return
            if (!agent.isBusy && !executor.isBusy && agent.waitingCount == 0) return
            loop.advance(50)
            check(guard++ < 200_000) { "一直没闲下来" }
        }
    }

    val screen: String get() = body.transcript.plainText()
    val notices: List<String> get() = body.transcript.snapshot().filter { it.voice == Voice.NOTICE }.map { it.text.trim() }
    val her: String get() = body.transcript.snapshot().filter { it.voice == Voice.HER }.joinToString("") { it.text }
    val turns: List<Turn> get() = agent.conversation.turns
    fun lastUserText(index: Int = script.requests.lastIndex): String = script.requests[index].messages.last().content
}

class AgentTest {
    @Test
    fun 电脑刚聊完就拿起手机要等本次同步并接最后一问一答() {
        val memory = ati.core.memory.MemoryRig()
        try {
            val archive = ati.core.link.Archive(memory.store, "test")
            val rig = Rig(config = AgentConfig.phone())
            rig.agent.setPersona(ContextBuilder("系统", "决定", loadExampleCharacter(), rig.registry, rig.permissions,
                desktop = { turn, _ -> archive.handoff(turn.texts.joinToString()) }))
            rig.script.say(type("旧答复"), SILENT)
            rig.body.userSays("之前在手机聊过")
            rig.settle()
            val now = rig.finished.single().atMs + 1000L
            val refresh = ati.core.link.DesktopRefresh()
            val previous = refresh.ticket()
            rig.agent.userInput = refresh::request
            rig.agent.waitingForDesktop = { refresh.waiting }
            rig.body.userSays("继续刚才那个")
            // 旧轮询晚到，接着只取到前半页，都不能当作已经追平。
            assertTrue(refresh.received(previous, true))
            val ticket = refresh.ticket()
            val start = ati.core.link.Cursor("a".repeat(32), 0L)
            fun page(after: ati.core.link.Cursor, more: Boolean, vararg rows: List<Any>) {
                assertTrue(archive.accept(mapOf("after" to after.wire(), "end" to after.pos + rows.size,
                    "more" to more, "rows" to rows.toList())))
            }
            page(start, true,
                listOf("m", 1, now, "user", "先说苹果"), listOf("m", 2, now, "character", "前几轮先放下"),
                listOf("m", 3, now, "user", "再说梨"), listOf("m", 4, now, "character", "梨也先放下"))
            assertTrue(refresh.received(ticket, false))
            rig.loop.advance(600)
            assertEquals(1, rig.sent)
            page(archive.want, false,
                listOf("m", 5, now, "user", "最后选青梅"), listOf("m", 6, now, "user", "几颗"),
                listOf("m", 7, now, "character", "先拿三颗"),
                listOf("m", 8, now, "character", "等等" + "想".repeat(900) + "改成五颗"))
            assertFalse(refresh.received(ticket, true))
            rig.loop.advance(40)
            assertEquals(2, rig.sent)
            val input = rig.lastUserText()
            var pos = -1
            for (word in listOf("上一轮在电脑上", "先说苹果", "再说梨", "最后选青梅", "几颗", "先拿三颗", "改成五颗", "继续刚才那个")) {
                val next = input.indexOf(word)
                assertTrue(next > pos, word)
                pos = next
            }
            assertTrue("用户上一次发来消息（电脑）" in input && "你上一次在窗口里打字（电脑）" in input)
            assertFalse("青梅" in rig.script.requests.last().messages.first().content)
        } finally {
            memory.close()
        }
    }

    @Test
    fun 手机重开后按存档判断上一轮而不是总接电脑() {
        val rig = Rig()
        val pc = listOf(ati.core.link.Line(500, "user", "电脑话题"), ati.core.link.Line(600, "character", "电脑回应"))
        var phone: Long? = null
        val context = ContextBuilder("系统", "", loadExampleCharacter(), rig.registry, rig.permissions,
            desktop = { _, _ -> ati.core.link.DesktopHistory(pc, emptyList(), phone, phone) })
        fun prompt() = context.build(Turn(1, EVENT_USER_MESSAGE, listOf("接上"), emptyList(), 2000), emptyList(),
            emptyMap()).messages.last().content
        val first = prompt()
        assertTrue("上一轮在电脑上" in first)
        assertFalse("第一条消息" in first || "还没有在窗口里打过字" in first)
        phone = 1000L
        val later = prompt()
        assertFalse("上一轮在电脑上" in later || "用户上一次发来消息（电脑）" in later)
        assertTrue("不是最新一轮" in later)
    }

    @Test
    fun 等电脑有上限且迟到不会再回一次() {
        val rig = Rig(config = AgentConfig.phone())
        val refresh = ati.core.link.DesktopRefresh()
        rig.agent.userInput = refresh::request
        rig.agent.waitingForDesktop = { refresh.waiting }
        rig.script.say(SILENT, SILENT)
        rig.body.userSays("慢网络")
        rig.loop.advance(999)
        assertEquals(0, rig.sent)
        rig.loop.advance(1)
        assertEquals(1, rig.sent)
        refresh.received(refresh.ticket(), true)
        rig.loop.advance(2000)
        assertEquals(1, rig.sent)
        refresh.failed()
        rig.body.userSays("离线也聊")
        rig.loop.advance(400)
        assertEquals(2, rig.sent)
    }

    @Test
    fun 手机单条发言四百毫秒开始请求() {
        val rig = Rig(config = AgentConfig.phone())
        rig.script.say(SILENT)
        rig.body.userSays("先说一句")
        rig.loop.advance(399)
        assertEquals(0, rig.sent)
        rig.loop.advance(1)
        assertEquals(1, rig.sent)
        rig.settle()
    }

    @Test
    fun 手机合并连发但不长时间重启已发出的请求() {
        val rig = Rig(config = AgentConfig.phone(), worker = Manual())
        rig.script.say(SILENT, SILENT)
        rig.body.userSays("第一句")
        rig.loop.advance(300)
        rig.body.userSays("第二句")
        rig.loop.advance(350)
        assertEquals(0, rig.sent)
        rig.loop.advance(50)
        assertEquals(1, rig.sent)
        rig.loop.advance(1000)
        rig.body.userSays("还有一句")
        assertEquals(AgentState.THINKING, rig.agent.state)
        assertEquals(1, rig.agent.waitingCount)
        rig.manual.runAll()
        rig.loop.advance(400)
        rig.manual.runAll()
        rig.settle()
        assertEquals(listOf(listOf("第一句", "第二句"), listOf("还有一句")), rig.turns.map { it.texts })
    }


    // ---- 最基本的一条线 ----

    @Test
    fun `用户说一句 模型决定打字 字是经过动作系统逐字出来的`() {
        val rig = Rig()
        rig.script.say(type("在的"))
        rig.body.userSays("在吗")
        assertEquals(AgentState.ACTING, rig.agent.state)
        assertEquals("", rig.her, "字要逐字出，不是一下子出现")
        rig.settle()

        assertEquals("> 在吗\n在的", rig.screen.trimEnd())
        assertEquals(AgentState.IDLE, rig.agent.state)
        assertTrue(rig.notices.isEmpty())
        val turn = rig.turns.single()
        assertTrue(turn.finished)
        assertEquals(1, turn.attempts)
        assertEquals("script/x", turn.provider)
        assertEquals(listOf("type_text"), turn.results.map { it.action })
        assertTrue(turn.results.all { it.ok })
        assertNull(turn.failure)
        assertEquals(listOf(AgentState.THINKING, AgentState.ACTING, AgentState.IDLE), rig.states)
        assertEquals(1, rig.sent)
        assertEquals(listOf(turn), rig.finished)
    }

    @Test
    fun `交给模型的是人设 规则 动作协议 和用户的话`() {
        val rig = Rig()
        rig.script.say(SILENT)
        rig.body.userSays("  你好呀  ")
        val request = rig.script.requests.single()
        assertEquals(listOf(Role.SYSTEM, Role.USER), request.messages.map { it.role })
        val system = request.messages[0].content
        assertTrue(system.startsWith(loadExampleCharacter().identity!!))
        assertTrue("动作协议" in system && "- type_text：" in system)
        assertTrue("阿青" in system, "称呼换成了人设里写的")
        assertTrue("\"\"\"\n你好呀\n\"\"\"" in request.messages[1].content)
        assertEquals("你好呀", request.trace["user_text"])
        assertEquals(decisionSchema(rig.registry.names()), request.responseSchema)
    }

    @Test
    fun `她可以选择不说话 程序不替她补一句`() {
        val rig = Rig()
        rig.script.say(SILENT)
        rig.body.userSays("在吗")
        rig.settle()
        assertEquals("> 在吗", rig.screen.trimEnd())
        assertTrue(rig.notices.isEmpty())
        val turn = rig.turns.single()
        assertTrue(turn.finished && turn.decision!!.isSilent)
        assertEquals(listOf(AgentState.THINKING, AgentState.IDLE), rig.states)
    }

    @Test
    fun `一次决定里的几个动作按顺序做 窗口真的动了`() {
        val rig = Rig()
        rig.script.say(
            """{"actions": [{"action": "type_text", "params": {"text": "我过去一点"}}, {"action": "move_window", "params": {"x": 10, "y": 20}}, {"action": "type_text", "params": {"text": "好了"}}]}""",
        )
        rig.body.userSays("挪一下")
        rig.settle()
        assertEquals(10 to 20, rig.window.x to rig.window.y)
        assertEquals("我过去一点\n好了", rig.her.trimEnd())
        assertEquals(listOf("type_text", "move_window", "type_text"), rig.turns.single().results.map { it.action })
    }

    @Test
    fun `用户不说话 就一次模型也不调`() {
        val rig = Rig()
        rig.loop.advance(3_600_000)
        rig.settle()
        assertTrue(rig.script.requests.isEmpty())
        assertEquals(0, rig.sent)
    }

    @Test
    fun `测试后端也走同一条线 回显带着测试标记`() {
        val rig = Rig(provider = MockProvider())
        rig.body.userSays("在吗")
        rig.settle()
        assertEquals("> 在吗\n[测试] #1 回显：在吗", rig.screen.trimEnd())
        assertTrue(rig.notices.isEmpty())
    }

    @Test
    fun `日志里没有用户说的话 也没有模型写的话`() {
        val rig = Rig()
        rig.script.say("这是一段写坏了的输出甲乙丙", type("回答的话丁戊己"))
        rig.body.userSays("秘密的话子丑寅")
        rig.settle()
        val all = rig.records.joinToString("\n") { it.message }
        for (secret in listOf("秘密的话", "子丑寅", "回答的话", "丁戊己", "写坏了的输出", "甲乙丙")) assertFalse(secret in all, secret)
        assertTrue("第 1 轮" in all && "type_text" in all)
        assertTrue(rig.records.any { "13 个字符" in it.message }, "只记长度")
    }

    // ---- 输出不合规矩 ----

    @Test
    fun `输出不合协议 让模型改 改对了照做 用户看不到中间那次`() {
        val rig = Rig()
        rig.script.say("我在呢", type("在"))
        rig.body.userSays("在吗")
        rig.settle()

        assertEquals(2, rig.script.requests.size)
        val (first, second) = rig.script.requests
        assertEquals(first.messages, second.messages.take(first.messages.size))
        val extra = second.messages.drop(first.messages.size)
        assertEquals(listOf(Role.ASSISTANT, Role.USER), extra.map { it.role })
        assertEquals("我在呢", extra[0].content)
        assertTrue("没有任何动作被执行" in extra[1].content && "没有合法的 JSON" in extra[1].content)
        assertEquals(first.responseSchema, second.responseSchema)

        assertEquals("在", rig.her.trimEnd())
        assertFalse("我在呢" in rig.screen, "不合协议的输出不显示")
        assertTrue(rig.notices.isEmpty())
        assertEquals(2, rig.turns.single().attempts)
    }

    @Test
    fun `动作写错了 一个都不执行 先让模型改`() {
        val rig = Rig()
        rig.script.say(
            """{"actions": [{"action": "type_text", "params": {"text": "先说一句"}}, {"action": "fly_away"}]}""",
            type("好"),
        )
        rig.body.userSays("在吗")
        rig.settle()
        assertEquals("好", rig.her.trimEnd(), "前面那条合法的也没有执行")
        assertTrue("fly_away" in rig.lastUserText())
    }

    @Test
    fun `空白的输出 改正说明接在原来的话后面`() {
        val rig = Rig()
        rig.script.say("   ", SILENT)
        rig.body.userSays("在吗")
        val (first, second) = rig.script.requests
        assertEquals(first.messages.size, second.messages.size)
        assertTrue(second.messages.last().content.startsWith(first.messages.last().content))
        assertTrue("程序说明" in second.messages.last().content)
    }

    @Test
    fun `因为太长被截断的 告诉模型缩短`() {
        val rig = Rig()
        rig.script.give(LlmResponse("""{"actions": [{"action": "type_text", "params": {"text": "说到一""", "script", "x", truncated = true))
        rig.script.say(type("短的"))
        rig.body.userSays("在吗")
        assertTrue("截断" in rig.lastUserText())
    }

    @Test
    fun `改了几次还是不对 就停下来 显示一条程序提示 不编话`() {
        val rig = Rig()
        rig.script.say("一", "二", "三", SILENT)
        rig.body.userSays("在吗")
        rig.settle()

        assertEquals(3, rig.script.requests.size, "第一次加两次重试，不会没完没了")
        assertEquals(listOf(Agent.INVALID_OUTPUT_NOTICE), rig.notices)
        assertEquals("", rig.her)
        val turn = rig.turns.single()
        assertNull(turn.decision)
        assertEquals(Agent.FAILURE_INVALID_OUTPUT, turn.failure)
        assertTrue(turn.finished)

        rig.body.userSays("喂")
        assertTrue("上一次事件没有得到你的回应：模型的输出不符合动作协议。" in rig.lastUserText(), "下一次如实告诉她上次没回上来")
    }

    @Test
    fun `几次请求的用量加在一起`() {
        val rig = Rig()
        rig.script.give(LlmResponse("坏的", "script", "x", usage = TokenUsage(100, 10, 50)))
        rig.script.give(LlmResponse(SILENT, "script", "x", usage = TokenUsage(120, 12, 100)))
        rig.body.userSays("在吗")
        val turn = rig.turns.single()
        assertEquals(Triple(220, 22, 150), Triple(turn.promptTokens, turn.completionTokens, turn.cachedTokens))
    }

    // ---- 调用失败 ----

    @Test
    fun `连不上的时候等一会儿再试 试成了用户什么提示都看不到`() {
        val rig = Rig()
        rig.script.fail()
        rig.script.say(type("在"))
        rig.body.userSays("在吗")
        assertEquals(1, rig.script.requests.size)
        assertEquals(AgentState.THINKING, rig.agent.state)
        rig.loop.advance(1499)
        assertEquals(1, rig.script.requests.size)
        rig.loop.advance(1)
        assertEquals(2, rig.script.requests.size)
        assertEquals(rig.script.requests[0].messages, rig.script.requests[1].messages, "原样再发一次")
        rig.settle()
        assertEquals("在", rig.her.trimEnd())
        assertTrue(rig.notices.isEmpty())
        assertEquals(2, rig.turns.single().attempts)
    }

    @Test
    fun `一直连不上 试到上限就停 每次等的时间翻倍 提示里写明原因`() {
        val rig = Rig()
        repeat(3) { rig.script.fail(message = "无法连接 https://api.example.com:443：找不到这个地址") }
        rig.body.userSays("在吗")
        rig.loop.advance(1500)
        assertEquals(2, rig.script.requests.size)
        rig.loop.advance(2999)
        assertEquals(2, rig.script.requests.size)
        rig.loop.advance(1)
        assertEquals(3, rig.script.requests.size)
        rig.loop.advance(600_000)
        assertEquals(3, rig.script.requests.size, "不会无限重试")

        val notice = rig.notices.single()
        assertTrue(notice.startsWith("[错误] 连接不上模型后端。（"))
        assertTrue("找不到这个地址" in notice)
        assertEquals("", rig.her)
        assertEquals(Agent.FAILURE_MODEL_ERROR, rig.turns.single().failure)
        assertEquals(AgentState.IDLE, rig.agent.state)
    }

    @Test
    fun `密钥不对这种 再试也没用 就不试`() {
        val rig = Rig()
        rig.script.fail(ErrorKind.AUTH, retryable = false, message = "服务端拒绝了密钥（HTTP 401）")
        rig.body.userSays("在吗")
        rig.loop.advance(60_000)
        assertEquals(1, rig.script.requests.size)
        assertTrue(rig.notices.single().startsWith("[错误] 模型后端拒绝了密钥，请检查密钥是否正确。"))
    }

    @Test
    fun `各种失败各有各的提示 具体原因限了长度`() {
        fun notice(kind: ErrorKind, message: String = "x") = Agent.errorNotice(LlmProviderError(message, kind))
        assertTrue(notice(ErrorKind.TIMEOUT).startsWith("[错误] 模型后端没有在规定时间内回应。"))
        assertTrue(notice(ErrorKind.RATE_LIMIT).startsWith("[错误] 模型后端提示请求太频繁或额度不足。"))
        assertTrue(notice(ErrorKind.BILLING).startsWith("[错误] 模型后端提示账户余额不足或欠费。"))
        assertTrue(notice(ErrorKind.REFUSED).startsWith("[错误] 模型拒绝回应这次请求，没有返回内容。"))
        assertTrue(notice(ErrorKind.CONFIG).startsWith("[错误] 模型后端的配置不正确。"))
        assertTrue(notice(ErrorKind.HTTP).startsWith(Agent.MODEL_ERROR_NOTICE))
        assertEquals("[错误] 模型后端调用失败。（第一行 第二行）", notice(ErrorKind.HTTP, "第一行\n\n   第二行"))
        assertTrue(notice(ErrorKind.HTTP, "长".repeat(5000)).length < Agent.MAX_NOTICE_DETAIL_CHARS + 40)
        assertEquals(Agent.MODEL_ERROR_NOTICE, notice(ErrorKind.INVALID_RESPONSE, "  "))
    }

    @Test
    fun `每分钟调用模型的次数有上限 超了就不调 过一分钟恢复`() {
        val rig = Rig(config = AgentConfig(replyDelaySeconds = 0.0, maxModelCallsPerMinute = 2))
        rig.script.say(SILENT, SILENT, SILENT)
        rig.body.userSays("一")
        rig.body.userSays("二")
        rig.settle()
        rig.body.userSays("三")
        rig.settle()
        assertEquals(2, rig.script.requests.size)
        assertEquals(listOf(Agent.CALL_LIMIT_NOTICE), rig.notices)
        assertEquals(Agent.FAILURE_CALL_LIMIT, rig.turns.last().failure)

        rig.loop.advance(60_000)
        rig.body.userSays("四")
        rig.settle()
        assertEquals(3, rig.script.requests.size)
    }

    @Test
    fun `重试也算在调用次数里`() {
        val rig = Rig(config = AgentConfig(replyDelaySeconds = 0.0, maxModelCallsPerMinute = 2, retryBackoffSeconds = 0.1))
        repeat(3) { rig.script.fail() }
        rig.body.userSays("在吗")
        rig.settle()
        assertEquals(2, rig.script.requests.size)
        assertEquals(listOf(Agent.CALL_LIMIT_NOTICE), rig.notices)
    }

    // ---- 等用户发完 ----

    @Test
    fun `收到消息先等一小会儿 连着发的几条合在一起回`() {
        val rig = Rig(config = AgentConfig())
        rig.script.say(type("都看到了"))
        rig.body.userSays("一")
        assertTrue(rig.agent.waitingForMore)
        assertEquals(AgentState.IDLE, rig.agent.state)
        rig.loop.advance(2000)
        rig.body.userSays("二")
        rig.loop.advance(2999)
        assertTrue(rig.script.requests.isEmpty(), "第二条来了，重新等满三秒")
        rig.loop.advance(1)
        assertEquals(1, rig.script.requests.size)
        assertEquals(listOf("一", "二"), rig.turns.single().texts)
        assertTrue("用户连续发送了 2 条" in rig.lastUserText())
        rig.settle()
        assertEquals("都看到了", rig.her.trimEnd())
    }

    @Test
    fun `用户还在打字就接着等 但从第一条算起有个头`() {
        val rig = Rig(config = AgentConfig(maxReplyDelaySeconds = 6.0))
        rig.script.say(SILENT)
        rig.body.userIsTyping()
        assertFalse(rig.agent.waitingForMore, "还没发过消息的时候，打字不算什么")

        rig.body.userSays("一")
        rig.loop.advance(2500)
        rig.body.userIsTyping()
        rig.loop.advance(2999)
        assertTrue(rig.script.requests.isEmpty(), "打字让她多等了一会儿")
        rig.body.userIsTyping()
        rig.loop.advance(500)
        assertTrue(rig.script.requests.isEmpty())
        rig.body.userIsTyping()
        rig.loop.advance(1)
        assertEquals(1, rig.script.requests.size, "第一条消息之后 6 秒，不再等")
        assertEquals(6000, rig.loop.now)
    }

    @Test
    fun `她还在想 用户又发来一条 放下这次的 合在一起重新想`() {
        val rig = Rig(config = AgentConfig(), worker = Manual())
        rig.script.say(type("两条都看到了"))
        rig.body.userSays("一")
        rig.loop.advance(3000)
        assertEquals(AgentState.THINKING, rig.agent.state)
        assertEquals(1, rig.manual.tasks.size)

        rig.body.userSays("二")
        assertEquals(AgentState.IDLE, rig.agent.state)
        assertEquals(2, rig.agent.waitingCount)
        rig.loop.advance(3000)
        assertEquals(2, rig.manual.tasks.size)
        rig.manual.runAll()
        rig.settle()

        assertEquals(1, rig.script.requests.size, "被放下的那次请求已经取消，没有真的发出去")
        assertTrue("用户连续发送了 2 条" in rig.lastUserText())
        assertEquals(listOf("一", "二"), rig.turns.single().texts)
        assertEquals("两条都看到了", rig.her.trimEnd())
        assertEquals(1, rig.finished.size)
    }

    @Test
    fun `不会一直重新想 从第一条算起过了头就把这次想完`() {
        val rig = Rig(config = AgentConfig(maxReplyDelaySeconds = 4.0), worker = Manual())
        rig.script.say(SILENT, SILENT)
        rig.body.userSays("一")
        rig.loop.advance(3000)
        rig.loop.advance(1500)
        rig.body.userSays("二")
        assertEquals(AgentState.THINKING, rig.agent.state, "已经过了 4 秒，不再放下重来")
        assertEquals(1, rig.agent.waitingCount)
        rig.manual.runAll()
        rig.loop.advance(3000)
        rig.manual.runAll()
        rig.settle()
        assertEquals(listOf(listOf("一"), listOf("二")), rig.turns.map { it.texts })
    }

    @Test
    fun `一次只有一个请求 这期间来的消息排着 下一轮一起回`() {
        val rig = Rig(worker = Manual())
        rig.script.say(SILENT, SILENT)
        rig.body.userSays("一")
        rig.body.userSays("二")
        rig.body.userSays("三")
        assertEquals(1, rig.manual.tasks.size, "只该发出一次请求")
        assertEquals(2, rig.agent.waitingCount)
        rig.manual.runAll()
        rig.loop.runDue()
        assertEquals(1, rig.manual.tasks.size)
        rig.manual.runAll()
        rig.settle()
        assertEquals(listOf(listOf("一"), listOf("二", "三")), rig.turns.map { it.texts })
        assertEquals(2, rig.script.requests.size)
    }

    @Test
    fun `排着队的消息太多就不收了 并且告诉用户`() {
        val rig = Rig()
        rig.body.setPaused(true)
        repeat(Agent.MAX_WAITING) { rig.body.userSays("第 $it 句") }
        assertTrue(rig.notices.isEmpty())
        rig.body.userSays("多出来的一句")
        assertEquals(listOf(Agent.TOO_MANY_NOTICE), rig.notices)
        assertEquals(Agent.MAX_WAITING, rig.agent.waitingCount)
    }

    // ---- 暂停 ----

    @Test
    fun `她在想的时候暂停 请求马上放下 继续以后再回这几条`() {
        val rig = Rig(worker = Manual())
        rig.script.say(type("在"))
        rig.body.userSays("在吗")
        assertEquals(1, rig.manual.tasks.size)

        rig.body.setPaused(true)
        assertEquals(AgentState.IDLE, rig.agent.state)
        assertEquals(1, rig.agent.waitingCount)
        rig.manual.runAll()
        rig.loop.advance(600_000)
        assertTrue(rig.script.requests.isEmpty(), "暂停期间一次模型也不调")
        assertEquals("", rig.her)

        rig.body.setPaused(false)
        rig.manual.runAll()
        rig.settle()
        assertEquals(1, rig.script.requests.size)
        assertTrue("在吗" in rig.lastUserText())
        assertEquals("在", rig.her.trimEnd())
        assertEquals(1, rig.turns.size, "放下的那一轮不算发生过")
    }

    @Test
    fun `暂停的时候发的消息先放着 继续以后马上回 不用再等`() {
        val rig = Rig(config = AgentConfig())
        rig.script.say(SILENT)
        rig.body.setPaused(true)
        rig.body.userSays("在吗")
        rig.body.userIsTyping()
        rig.loop.advance(600_000)
        assertTrue(rig.script.requests.isEmpty())
        assertFalse(rig.agent.waitingForMore)
        rig.body.setPaused(false)
        assertEquals(1, rig.script.requests.size)
    }

    @Test
    fun `正等着重试的时候暂停 也不再试`() {
        val rig = Rig()
        rig.script.fail()
        rig.script.say(SILENT)
        rig.body.userSays("在吗")
        rig.body.setPaused(true)
        rig.loop.advance(600_000)
        assertEquals(1, rig.script.requests.size)
        rig.body.setPaused(false)
        rig.settle()
        assertEquals(2, rig.script.requests.size)
        assertEquals(1, rig.turns.size)
        assertTrue(rig.notices.isEmpty())
    }

    @Test
    fun `她正在打字的时候暂停 没打完的取消 这一轮照实记下`() {
        val rig = Rig(cps = 2.0)
        rig.script.say(type("一二三四五六七八九十"), SILENT)
        rig.body.userSays("说点什么")
        rig.loop.runDue()
        rig.body.tick(1000.0)
        assertEquals(AgentState.ACTING, rig.agent.state)
        rig.body.setPaused(true)
        rig.loop.runDue()

        assertEquals(AgentState.IDLE, rig.agent.state)
        val result = rig.turns.single().results.single()
        assertEquals(Status.CANCELLED, result.status)
        assertEquals(Codes.CANCELLED_BY_PAUSE, result.code)
        assertTrue(rig.notices.none { it.startsWith(Agent.NOT_DONE_PREFIX) }, "是用户自己暂停的，不用再提示")
        assertTrue(rig.her.length < 10)

        rig.body.setPaused(false)
        rig.body.userSays("继续")
        assertTrue("1. type_text：已取消" in rig.lastUserText(), "下一次如实告诉她那句没打完")
    }

    // ---- 动作的结果 ----

    @Test
    fun `她在等的时候用户说话了 结束等待 后面没做的如实告诉她`() {
        val rig = Rig()
        rig.script.say(
            """{"actions": [{"action": "wait", "params": {"seconds": 30}}, {"action": "type_text", "params": {"text": "久等了"}}]}""",
            type("来了"),
        )
        rig.body.userSays("等我一下")
        rig.loop.runDue()
        assertEquals(AgentState.ACTING, rig.agent.state)
        rig.loop.advance(5000)
        rig.body.userSays("我回来了")
        rig.settle()

        assertTrue(rig.loop.now < 30_000, "没有干等满 30 秒")
        assertEquals(listOf(Codes.CANCELLED_BY_NEW_EVENT, Codes.CANCELLED_BY_NEW_EVENT), rig.turns[0].results.map { it.code })
        assertFalse("久等了" in rig.screen)
        assertEquals("来了", rig.her.trimEnd())
        assertTrue(rig.notices.isEmpty())
        val second = rig.lastUserText()
        assertTrue("1. wait：已取消" in second && "2. type_text：已取消" in second)
    }

    @Test
    fun `话还没打完用户就又说了 字照样打完 轮到等待时不等`() {
        val rig = Rig()
        rig.script.say(
            """{"actions": [{"action": "type_text", "params": {"text": "嗯"}}, {"action": "wait", "params": {"seconds": 30}}, {"action": "type_text", "params": {"text": "后面的"}}]}""",
            SILENT,
        )
        rig.body.userSays("一")
        rig.body.userSays("二")
        rig.settle()
        assertTrue(rig.loop.now < 30_000)
        assertEquals("嗯", rig.her.trimEnd())
        assertEquals(listOf(Codes.OK, Codes.CANCELLED_BY_NEW_EVENT, Codes.CANCELLED_BY_NEW_EVENT), rig.turns[0].results.map { it.code })
        assertEquals(2, rig.turns.size)
    }

    @Test
    fun `没人打扰的等待照常等完`() {
        val rig = Rig()
        rig.script.say("""{"actions": [{"action": "wait", "params": {"seconds": 5}}, {"action": "type_text", "params": {"text": "好了"}}]}""")
        rig.body.userSays("等五秒")
        rig.settle()
        assertTrue(rig.loop.now >= 5000)
        assertEquals("好了", rig.her.trimEnd())
    }

    @Test
    fun `用户没允许的动作不执行 显示程序提示 下一次如实告诉她`() {
        val rig = Rig(table = DEFAULT_PERMISSIONS + ("move_window" to false))
        rig.script.say("""{"actions": [{"action": "move_window", "params": {"x": 10, "y": 20}}]}""", SILENT)
        val before = rig.window.x to rig.window.y
        rig.body.userSays("挪一下")
        rig.settle()
        assertEquals(before, rig.window.x to rig.window.y)
        val notice = rig.notices.single()
        assertTrue(notice.startsWith(Agent.NOT_DONE_PREFIX))
        assertEquals(Status.DENIED, rig.turns.single().results.single().status)

        rig.body.userSays("怎么不动")
        assertTrue("1. move_window：被拒绝" in rig.lastUserText())
        assertFalse("move_window" in rig.script.requests.last().messages[0].content, "没开放的动作不出现在动作协议里")
    }

    // ---- 换后端、换人设、收摊 ----

    @Test
    fun `换了模型后端 对话不丢 下一次请求用新的`() {
        val rig = Rig()
        rig.script.say(type("在"))
        rig.body.userSays("在吗")
        rig.settle()

        val other = Script("other")
        other.say(SILENT)
        rig.agent.setProvider(other)
        assertEquals(other, rig.agent.currentProvider)
        rig.body.userSays("还在吗")
        rig.settle()
        assertEquals(1, rig.script.requests.size)
        val request = other.requests.single()
        assertEquals(listOf(Role.SYSTEM, Role.USER, Role.ASSISTANT, Role.USER), request.messages.map { it.role })
        assertEquals("other/x", rig.turns.last().provider)
    }

    @Test
    fun `换了人设 对话从头开始 用的是新的人格`() {
        val rig = Rig()
        rig.script.say(type("在"), SILENT)
        rig.body.userSays("在吗")
        rig.settle()

        val other = CharacterProfile("mine", identity = "我是阿澄，住在海边。")
        rig.agent.setPersona(builderFor(other, rig.permissions, rig.registry))
        assertEquals(0, rig.agent.conversation.size)
        rig.body.userSays("你是谁")
        val request = rig.script.requests.last()
        assertEquals(listOf(Role.SYSTEM, Role.USER), request.messages.map { it.role }, "和前一个角色说过的话不带过来")
        assertTrue(request.messages[0].content.startsWith("我是阿澄，住在海边。"))
        assertFalse("小满" in request.messages[0].content)
    }

    @Test
    fun `正在想的时候换人设 那一次请求作废`() {
        val rig = Rig(worker = Manual())
        rig.script.say(SILENT)
        rig.body.userSays("在吗")
        rig.agent.setPersona(builderFor(CharacterProfile("mine", identity = "我是阿澄。"), rig.permissions, rig.registry))
        assertEquals(AgentState.IDLE, rig.agent.state)
        rig.manual.runAll()
        rig.settle()
        assertTrue(rig.script.requests.isEmpty())
        assertEquals(0, rig.agent.waitingCount)
    }

    @Test
    fun `收摊以后什么都不再做`() {
        val rig = Rig(worker = Manual())
        rig.script.say(type("在"))
        rig.body.userSays("在吗")
        rig.agent.close()
        rig.agent.close()
        rig.manual.runAll()
        rig.body.userSays("还在吗")
        rig.body.userIsTyping()
        rig.body.setPaused(true)
        rig.body.setPaused(false)
        rig.loop.advance(600_000)
        rig.manual.runAll()
        assertTrue(rig.script.requests.isEmpty())
        assertEquals("", rig.her)
    }
}

class AgentConfigTest {

    @Test
    fun `默认值和电脑版一样 重试不许没有上限`() {
        val config = AgentConfig()
        assertEquals(2, config.maxRetries)
        assertEquals(1.5, config.retryBackoffSeconds)
        assertEquals(20, config.maxModelCallsPerMinute)
        assertEquals(3.0, config.replyDelaySeconds)
        assertEquals(60.0, config.maxReplyDelaySeconds)
        for (bad in listOf<() -> AgentConfig>(
            { AgentConfig(maxRetries = 6) },
            { AgentConfig(maxRetries = -1) },
            { AgentConfig(maxModelCallsPerMinute = 0) },
            { AgentConfig(replyDelaySeconds = -1.0) },
            { AgentConfig(retryBackoffSeconds = 61.0) },
        )) {
            assertTrue(runCatching { bad() }.exceptionOrNull() is IllegalArgumentException)
        }
    }
}
