package ati.core.agent

import ati.core.actions.ActionResult
import ati.core.actions.Codes
import ati.core.actions.DEFAULT_PERMISSIONS
import ati.core.actions.FakeWindow
import ati.core.actions.PermissionManager
import ati.core.actions.Status
import ati.core.actions.buildDefaultRegistry
import ati.core.actions.buildObservation
import ati.core.body.TerminalBody
import ati.core.json.Json
import ati.core.llm.LlmRequest
import ati.core.llm.Role
import ati.core.persona.CharacterProfile
import ati.core.persona.LORE_TITLE
import java.time.ZoneId
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertTrue

/** 2026-12-08 20:15:30（北京时间） */
private const val START = 1_796_732_130_000L

class ConversationTest {

    @Test
    fun `一轮一轮记下来 作废的拿掉 没结束的不算历史`() {
        var wall = START
        val conversation = Conversation(wallClockMs = { wall })
        val first = conversation.begin(EVENT_USER_MESSAGE, listOf("在吗"))
        wall += 5_000
        val second = conversation.begin(EVENT_USER_MESSAGE, listOf("喂", "人呢"))
        assertEquals(listOf(1, 2), conversation.turns.map { it.number })
        assertEquals(START, first.atMs)
        assertEquals(listOf("喂", "人呢"), second.texts)
        assertEquals(emptyList(), conversation.finishedTurns())

        first.finished = true
        assertEquals(listOf(first), conversation.finishedTurns())
        conversation.discard(second)
        assertEquals(1, conversation.size)
        assertEquals(3, conversation.begin(EVENT_USER_MESSAGE).number, "作废的那一轮的编号不再用")
    }

    @Test
    fun `记得太多时丢掉最早的`() {
        val conversation = Conversation(maxTurns = 3)
        repeat(5) { conversation.begin(EVENT_USER_MESSAGE, listOf("第 $it 句")) }
        assertEquals(listOf(3, 4, 5), conversation.turns.map { it.number })
    }
}

class ContextTest {
    @Test
    fun 只有回复用户文字时要求快速响应() {
        val b = builder()
        assertTrue(build(b, permissions(), "刚才呢").userReply)
        val wake = conversation.begin(EVENT_SCHEDULED_WAKE)
        assertFalse(b.build(wake, emptyList(), emptyMap()).userReply)
    }

    private var wall = START
    private val registry = buildDefaultRegistry()
    private val body = TerminalBody().also { it.windowController = FakeWindow() }
    private val conversation = Conversation(wallClockMs = { wall })

    private val character = CharacterProfile(
        characterId = "mine",
        identity = "我是阿澄。",
        documents = linkedMapOf("biography.md" to "在海边长大。", "world.md" to "一座多雨的小城。"),
        lore = "## 喜欢的东西\n- 最喜欢吃火锅。\n- 养过一盆薄荷。\n\n## 住的地方\n- 住在海边的小城。\n",
    )

    private fun permissions(vararg off: String) =
        PermissionManager(DEFAULT_PERMISSIONS + off.associateWith { false }, clockSeconds = { 0.0 })

    private fun builder(
        permissions: PermissionManager = permissions(),
        config: ContextConfig = ContextConfig(),
        character: CharacterProfile = this.character,
    ) = ContextBuilder(
        systemPrompt = composeSystem(character.identity, "这里是规则。"),
        decisionPrompt = "现在轮到你决定。",
        character = character,
        registry = registry,
        permissions = permissions,
        config = config,
        zone = { ZoneId.of("Asia/Shanghai") },
        wallClockMs = { wall },
    )

    private fun build(builder: ContextBuilder, permissions: PermissionManager, vararg texts: String): LlmRequest {
        val history = conversation.finishedTurns()
        val turn = conversation.begin(EVENT_USER_MESSAGE, texts.toList())
        return builder.build(turn, history, buildObservation(body, permissions))
    }

    /** 往历史里放一轮已经结束的。 */
    private fun past(text: String, decision: String?, results: List<ActionResult> = emptyList(), failure: String? = null): Turn {
        val turn = conversation.begin(EVENT_USER_MESSAGE, listOf(text))
        turn.decision = decision?.let { parseModelOutput(it) }
        turn.results = results
        turn.failure = failure
        turn.finished = true
        return turn
    }

    private fun ok(action: String, index: Int = 0) = ActionResult(1, index, action, Status.OK, Codes.OK)

    @Test
    fun `系统提示词 人格在最前 然后规则 角色资料 动作协议 载体的实际情况`() {
        val system = builder().buildSystem()
        val order = listOf("我是阿澄。", "这里是规则。", "角色资料（正式设定）", "角色经历（biography.md）", "在海边长大。", "世界观（world.md）", "动作协议", "- type_text：", "当前载体的实际情况", "到了自主唤醒的时间")
        var from = 0
        for (piece in order) {
            val at = system.indexOf(piece, from)
            assertTrue(at >= 0, "没找到或者顺序不对：$piece")
            from = at
        }
        assertFalse("火锅" in system, "资料库不全文放进系统提示词")
    }

    @Test
    fun `没有提供的角色资料不出现 也不编`() {
        val bare = character.copy(documents = emptyMap(), lore = null)
        val system = builder(character = bare).buildSystem()
        assertFalse("角色资料" in system)
        assertFalse("biography" in system)
    }

    @Test
    fun `动作协议里只有现在开放的动作 一个都没开就如实说`() {
        val some = permissions("move_window", "resize_window")
        val text = builder(some).protocolText()
        assertTrue("- type_text：" in text)
        assertFalse("move_window" in text)
        assertTrue("一次最多 20 个" in text)

        val none = PermissionManager(emptyMap(), clockSeconds = { 0.0 })
        assertTrue(NO_ACTIONS_TEXT in builder(none).protocolText())
        assertEquals(emptyList(), builder(none).enabledActions())
    }

    @Test
    fun `第一句话 一条系统消息加一条用户消息 事件 交流 身体状态 决策提示都在`() {
        val permissions = permissions()
        val request = build(builder(permissions), permissions, "在吗")
        assertEquals(listOf(Role.SYSTEM, Role.USER), request.messages.map { it.role })
        val user = request.messages[1].content
        assertTrue("类型：user_message" in user)
        assertTrue("时间：20:15:30" in user)
        assertTrue("内容：\n\"\"\"\n在吗\n\"\"\"" in user)
        assertTrue("这是用户发来的第一条消息" in user)
        assertTrue("你还没有在窗口里打过字" in user)
        assertTrue("身体状态" in user)
        assertTrue(user.trimEnd().endsWith("现在轮到你决定。"))
        assertFalse(LORE_TITLE in user, "没提到资料库里的事，就不想起")
        assertFalse(HISTORY_TRUNCATED_NOTE in user)

        assertEquals("user_message", request.trace["event"])
        assertEquals("在吗", request.trace["user_text"])
        assertEquals("decision", request.schemaName)
        assertEquals(decisionSchema(builder(permissions).enabledActions()), request.responseSchema)
    }

    @Test
    fun `身体状态是窗口真实的数 不让她看就不附上`() {
        val permissions = permissions()
        val user = build(builder(permissions), permissions, "在吗").messages[1].content
        val json = user.substringAfter("身体状态").substringAfter("\n").substringBefore("\n\n")
        @Suppress("UNCHECKED_CAST")
        val observed = Json.parse(json) as Map<String, Any?>
        val window = (observed["body"] as Map<*, *>)["window"] as Map<*, *>
        assertEquals(100L, window["x"])
        assertEquals(280L, window["width"])
        assertNotNull(observed["limits"])

        val blind = permissions("observe_body")
        assertFalse("身体状态" in build(builder(blind), blind, "在吗").messages[1].content)
    }

    @Test
    fun `连着发的几条合在一个事件里`() {
        val permissions = permissions()
        val user = build(builder(permissions), permissions, "在吗", "人呢").messages[1].content
        assertTrue("内容（用户连续发送了 2 条）：" in user)
        assertTrue("第 1 条：\n\"\"\"\n在吗\n\"\"\"" in user)
        assertTrue("第 2 条：\n\"\"\"\n人呢\n\"\"\"" in user)
    }

    @Test
    fun `说到资料库里的事 就把相关的几条附上`() {
        val permissions = permissions()
        val request = build(builder(permissions), permissions, "晚上想吃火锅")
        val user = request.messages[1].content
        assertTrue(LORE_TITLE in user)
        assertTrue("- 最喜欢吃火锅。" in user)
        assertFalse("薄荷" in user)
        assertTrue(user.indexOf(LORE_TITLE) < user.indexOf("类型：user_message"))
        assertEquals(3, builder(permissions).loreSize)
    }

    @Test
    fun `历史 用户的话 她当时的决定 动作的实际结果 按顺序排`() {
        past(
            "在吗",
            """{"actions": [{"action": "type_text", "params": {"text": "在"}}, {"action": "move_window", "params": {"x": 0, "y": 0}}]}""",
            listOf(ok("type_text"), ActionResult(1, 1, "move_window", Status.DENIED, Codes.PERMISSION_DENIED, "用户没有允许这个动作")),
        )
        wall += 90_000
        val permissions = permissions()
        val request = build(builder(permissions), permissions, "你刚才想干嘛")

        assertEquals(listOf(Role.SYSTEM, Role.USER, Role.ASSISTANT, Role.USER), request.messages.map { it.role })
        assertTrue("在吗" in request.messages[1].content)
        assertFalse("身体状态" in request.messages[1].content, "过去的事件不带当时的身体状态")
        assertEquals(parseModelOutput(request.messages[2].content).actions.size, 2)

        val last = request.messages[3].content
        assertTrue("你上一次动作的执行结果" in last)
        assertTrue("1. type_text：成功" in last)
        assertTrue("2. move_window：被拒绝（用户没有允许这个动作）" in last)
        assertTrue(last.indexOf("执行结果") < last.indexOf("你刚才想干嘛"))
        assertTrue("用户上一次发来消息：20:15（1 分 30 秒前）。" in last)
        assertTrue("你上一次在窗口里打字：20:15（1 分 30 秒前）。" in last)
    }

    @Test
    fun `沉默的那一轮也照实放进历史`() {
        past("在吗", """{"actions": []}""")
        val permissions = permissions()
        val request = build(builder(permissions), permissions, "喂")
        assertEquals(listOf(Role.SYSTEM, Role.USER, Role.ASSISTANT, Role.USER), request.messages.map { it.role })
        assertEquals("""{"actions":[]}""", request.messages[2].content.replace(" ", ""))
        assertFalse("执行结果" in request.messages[3].content)
        assertTrue("你还没有在窗口里打过字" in request.messages[3].content)
    }

    @Test
    fun `没回上来的那一轮 如实告诉她没有回应 不替她编一句`() {
        past("在吗", null, failure = Agent.FAILURE_MODEL_ERROR)
        val permissions = permissions()
        val request = build(builder(permissions), permissions, "喂")
        assertEquals(listOf(Role.SYSTEM, Role.USER), request.messages.map { it.role }, "没有决定，就没有她的那一条")
        val user = request.messages[1].content
        assertTrue("上一次事件没有得到你的回应：模型后端调用失败。" in user)
        assertTrue(user.indexOf("在吗") < user.indexOf("没有得到你的回应"))
        assertTrue(user.indexOf("没有得到你的回应") < user.indexOf("喂"))
    }

    @Test
    fun `历史太多时只带最近的 并且说明更早的没带`() {
        repeat(6) { past("第 ${it + 1} 句", """{"actions": []}""") }
        val permissions = permissions()
        val request = build(builder(permissions, ContextConfig(maxHistoryTurns = 2)), permissions, "现在")
        val all = request.messages.joinToString("\n") { it.content }
        assertFalse("第 4 句" in all)
        assertTrue("第 5 句" in all && "第 6 句" in all)
        assertTrue(request.messages[1].content.startsWith(HISTORY_TRUNCATED_NOTE))
        assertEquals(1 + 2 * 2 + 1, request.messages.size)
    }

    @Test
    fun `历史太长时从最早的开始省 最近一轮总是带着`() {
        repeat(4) { past("这一句很长".repeat(100) + "第 ${it + 1} 句", """{"actions": []}""") }
        val permissions = permissions()
        val request = build(builder(permissions, ContextConfig(maxHistoryChars = 1000)), permissions, "现在")
        val all = request.messages.joinToString("\n") { it.content }
        assertTrue("第 4 句" in all)
        assertFalse("第 3 句" in all)
        assertTrue(HISTORY_TRUNCATED_NOTE in all)
    }

    // ---- 她自己醒来的那几轮 ----

    /** 往历史里放一轮自己醒来的。 */
    private fun woke(decision: String? = """{"actions": []}""", event: String = EVENT_SCHEDULED_WAKE, failure: String? = null): Turn {
        val turn = conversation.begin(event, emptyList(), listOf("20:15:30 到了自主唤醒的时间。"))
        turn.decision = decision?.let { parseModelOutput(it) }
        turn.failure = failure
        turn.finished = true
        return turn
    }

    @Test
    fun `自己醒来的那一轮 写明发生了什么 没有用户的话`() {
        val permissions = permissions()
        val history = conversation.finishedTurns()
        val turn = conversation.begin(
            EVENT_WINDOW_SHAKEN, emptyList(),
            listOf("20:15:27 用户拖着窗口来回晃。 来回掉头了 3 次。", "20:15:30 到了自主唤醒的时间。"),
        )
        val request = builder(permissions).build(turn, history, buildObservation(body, permissions))
        val user = request.messages[1].content
        assertTrue(
            "类型：window_shaken\n时间：20:15:30\n发生了什么：\n- 20:15:27 用户拖着窗口来回晃。 来回掉头了 3 次。\n- 20:15:30 到了自主唤醒的时间。" in user
        )
        assertFalse("内容：" in user)
        assertTrue("这次程序启动以来，用户还没有发过消息。" in user)
        assertEquals("window_shaken", request.trace["event"])
        assertEquals("", request.trace["user_text"])
    }

    @Test
    fun `没有细节的事件 用事件本身的说明`() {
        val turn = conversation.begin(EVENT_APP_STARTED)
        assertTrue("发生了什么：\n- 程序刚刚启动。" in builder().renderEvent(turn))
    }

    @Test
    fun `用户消息那一轮 顺带告诉她之前发生的事`() {
        val permissions = permissions()
        val history = conversation.finishedTurns()
        val turn = conversation.begin(EVENT_USER_MESSAGE, listOf("在吗"), listOf("20:15:27 用户把窗口挪了个地方。 从 (1, 2) 拖到了 (3, 4)。"))
        val user = builder(permissions).build(turn, history, buildObservation(body, permissions)).messages[1].content
        assertTrue("\"\"\"\n在吗\n\"\"\"\n在这之前还发生了：\n- 20:15:27 用户把窗口挪了个地方。 从 (1, 2) 拖到了 (3, 4)。" in user)
        assertTrue("这是用户发来的第一条消息" in user)
    }

    @Test
    fun `连着几次醒来都没做事 在历史里合成一句话`() {
        past("在吗", """{"actions": [{"action": "type_text", "params": {"text": "在"}}]}""", listOf(ok("type_text")))
        wall += 300_000
        woke()
        wall += 300_000
        woke(event = EVENT_WINDOW_MOVED)
        wall += 300_000
        woke()
        wall += 60_000
        val permissions = permissions()
        val request = build(builder(permissions), permissions, "喂")
        assertEquals(listOf(Role.SYSTEM, Role.USER, Role.ASSISTANT, Role.USER), request.messages.map { it.role })
        val last = request.messages[3].content
        assertTrue("==================== 这段时间 ====================" in last)
        assertTrue("20:20–20:30 之间你自主醒来了 3 次（scheduled_wake 2 次、window_moved 1 次），每次都没有做任何事。" in last)
        assertFalse("发生了什么" in last, "不一条条重复")
        assertTrue(last.indexOf("执行结果") < last.indexOf("这段时间"))
        assertTrue(last.indexOf("这段时间") < last.indexOf("喂"))
    }

    @Test
    fun `只安静了一次 也写成一句 醒来做了事或者没回上来的照常写`() {
        woke()
        wall += 300_000
        woke("""{"actions": [{"action": "type_text", "params": {"text": "想到一件事"}}], "next_wake_seconds": 600}""")
        wall += 300_000
        woke(decision = null, failure = Agent.FAILURE_MODEL_ERROR)
        val permissions = permissions()
        val request = build(builder(permissions), permissions, "喂")
        assertEquals(listOf(Role.SYSTEM, Role.USER, Role.ASSISTANT, Role.USER), request.messages.map { it.role })
        assertTrue("20:15 你自主醒来了一次（scheduled_wake），没有做任何事。" in request.messages[1].content)
        assertTrue("发生了什么" in request.messages[1].content)
        assertTrue("\"next_wake_seconds\":600" in request.messages[2].content.replace(" ", ""))
        assertTrue("上一次事件没有得到你的回应：模型后端调用失败。" in request.messages[3].content)
    }

    @Test
    fun `她安静了很久 之前聊的也不会被挤出去`() {
        past("我明天要考试", """{"actions": []}""")
        repeat(60) {
            wall += 300_000
            woke()
        }
        val permissions = permissions()
        val request = build(builder(permissions, ContextConfig(maxHistoryTurns = 5)), permissions, "喂")
        val all = request.messages.joinToString("\n") { it.content }
        assertTrue("我明天要考试" in all)
        assertTrue("之间你自主醒来了 60 次" in all)
        assertFalse(HISTORY_TRUNCATED_NOTE in all)
    }

    @Test
    fun `自主活动的现状由调度器给 附在每次事件后面 没接上就不出现`() {
        val permissions = permissions()
        val plain = build(builder(permissions), permissions, "在吗").messages[1].content
        assertFalse("==================== 自主活动 ====================" in plain)

        val wired = ContextBuilder(
            systemPrompt = "规则", decisionPrompt = "现在轮到你决定。", character = character, registry = registry,
            permissions = permissions, autonomyStatus = { "今天的自主调用次数：已用 3 次。" },
        )
        val user = build(wired, permissions, "在吗").messages[1].content
        assertTrue("==================== 自主活动 ====================\n今天的自主调用次数：已用 3 次。" in user)
        assertTrue(user.indexOf("身体状态") < user.indexOf("自主活动"))
        assertTrue(user.indexOf("自主活动") < user.indexOf("现在轮到你决定。"))
    }

    @Test
    fun `协议里写了可以说多久以后再醒 载体的情况里写了什么时候不会自己醒`() {
        val system = builder().buildSystem()
        assertTrue("可以附带 \"next_wake_seconds\"（数字，单位秒）" in system)
        assertFalse("还不会自己醒来" in system)
        for (fact in listOf("到了自主唤醒的时间", "开着免打扰", "亲手收起了你的窗口", "今天的自主调用次数用完了", "屏幕关着或者锁着的时候", "外部记忆系统现在不能用")) {
            assertTrue(fact in system, fact)
        }
    }

    @Test
    fun `记忆接上的时候 载体的情况里照实写 只有记忆那几条不一样`() {
        assertTrue("外部记忆系统现在不能用" in CARRIER_FACTS)
        assertFalse("remember" in CARRIER_FACTS)
        assertFalse("外部记忆系统" in CARRIER_FACTS_WITH_MEMORY)
        for (fact in listOf("你的经历会保存下来", "长期记忆只有你自己用 remember 记下的那些", "想查以前的事用 recall", "几秒后就会再醒来一次", "task_due", "只算这一次运行")) {
            assertTrue(fact in CARRIER_FACTS_WITH_MEMORY, fact)
        }
        assertFalse("日记" in CARRIER_FACTS_WITH_MEMORY, "手机上还没有的东西不能写")
        val different = CARRIER_FACTS.lines().toSet() - CARRIER_FACTS_WITH_MEMORY.lines().toSet()
        assertEquals(1, different.size)
    }

    @Test
    fun `记忆给的几段 附在这次事件前面 排在近期对话后面 是数据不是系统提示`() {
        past("早上好", """{"actions":[{"action":"type_text","params":{"text":"早。"}}]}""", listOf(ok("type_text")))
        val asked = ArrayList<Pair<Turn, Int>>()
        val permissions = permissions()
        val builder = ContextBuilder(
            systemPrompt = composeSystem(character.identity, "这里是规则。"),
            decisionPrompt = "现在轮到你决定。",
            character = character,
            registry = registry,
            permissions = permissions,
            carrierFacts = CARRIER_FACTS_WITH_MEMORY,
            zone = { ZoneId.of("Asia/Shanghai") },
            wallClockMs = { wall },
            memory = { current, history ->
                asked.add(current to history.size)
                listOf("相关的长期记忆" to "- #1 阿青最喜欢吃火锅", "还没做完的事" to "- #2 周末一起吃火锅")
            },
        )
        val request = build(builder, permissions, "今晚吃火锅吗")
        assertEquals(listOf("今晚吃火锅吗") to 1, asked.single().let { it.first.texts to it.second })
        val system = request.messages.first().content
        assertFalse("阿青最喜欢吃火锅" in system)
        assertTrue("你的经历会保存下来" in system)
        val user = request.messages.last().content
        val order = listOf("相关的长期记忆", "- #1 阿青最喜欢吃火锅", "还没做完的事", "- #2 周末一起吃火锅", LORE_TITLE, "类型：user_message", "今晚吃火锅吗", "现在轮到你决定。")
        var from = 0
        for (piece in order) {
            val at = user.indexOf(piece, from)
            assertTrue(at >= 0, "$piece 不在该在的位置")
            from = at
        }
    }

    @Test
    fun `多久写成给人看的样子`() {
        assertEquals("0 秒", formatDuration(-3.0))
        assertEquals("59 秒", formatDuration(59.4))
        assertEquals("1 分钟", formatDuration(60.0))
        assertEquals("1 分 30 秒", formatDuration(90.0))
        assertEquals("2 小时", formatDuration(7200.0))
        assertEquals("2 小时 5 分", formatDuration(7500.0))
    }

    @Test
    fun `动作结果的写法`() {
        val text = renderResults(
            listOf(
                ok("type_text"),
                ActionResult(1, 1, "observe_body", Status.OK, Codes.OK, data = mapOf("a" to 1L)),
                ActionResult(1, 2, "wait", Status.CANCELLED, Codes.CANCELLED_BY_NEW_EVENT, "等待期间来了新的事件"),
                ActionResult(1, 3, "", Status.INVALID, Codes.INVALID_FORMAT, "格式不对"),
            ),
        )
        assertEquals(
            listOf(
                "1. type_text：成功",
                "2. observe_body：成功 返回：{\"a\":1}",
                "3. wait：已取消（等待期间来了新的事件）",
                "4. （无名称）：无效，没有执行（格式不对）",
            ),
            text.split("\n").map { it.replace("{\"a\": 1}", "{\"a\":1}") },
        )
    }
}
