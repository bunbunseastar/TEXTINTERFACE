package ati.core.llm

import ati.core.log.Level
import ati.core.log.Logs
import ati.core.log.Record
import ati.core.log.Sink
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

private const val KEY = "sk-test-0123456789abcdef"
private val SCHEMA: Map<String, Any?> = mapOf("type" to "object", "required" to listOf("actions"))

class ApiProviderTest {
    @Test
    fun 快速回复只影响谷歌指定模型的用户对话() {
        val flash = ModelChoice("gemini", "gemini-3.8-flash")
        val request = ask("测试句不应进入网络计时日志").copy(userReply = true)
        val cases = listOf(
            flash to request,
            flash to request.copy(userReply = false),
            flash.copy(fastReplies = false) to request,
            flash.copy(model = "gemini-4-hydrogen") to request,
            ModelChoice("deepseek") to request,
            ModelChoice(CUSTOM_ID, flash.model, server.baseUrl) to request,
        )
        for ((index, pair) in cases.withIndex()) {
            val (choice, turn) = pair
            val selected = buildProvider(choice, KEY) as ApiProvider
            // 仅替换测试地址；保留真实服务选择、请求构造、HTTP 收发及解析。
            val provider = ApiProvider(selected.model, selected.options.copy(baseUrl = server.baseUrl), logs.logger("ati.llm"))
            server.say("""{"actions": []}""")
            provider.generate(turn)
            val json = server.seen[index].json
            if (index == 0) assertEquals("low", json["reasoning_effort"]) else assertFalse("reasoning_effort" in json)
            assertFalse("userReply" in json || "trace" in json)
            assertEquals(selected.model, json["model"])
            assertEquals(server.seen.first().json["messages"], json["messages"])
        }
        assertEquals(cases.size, server.seen.size)
        assertTrue("快速回复" in describeChoice(flash))
        assertFalse("快速回复" in describeChoice(flash.copy(fastReplies = false)))
        assertEquals(1, records.count { "快速回复" in it.message && "等响应头" in it.message })
        assertEquals(4, records.count { "常规回复" in it.message })
        assertFalse(records.any { KEY in it.message || "测试句" in it.message })
    }

    @Test
    fun 快速回复等模型不会被连接限时截断() {
        server.reply(body = """{"choices":[{"message":{"content":"收到"}}]}""", delayMs = 220)
        var timing = ""
        val response = postJson(server.baseUrl, emptyMap(), timeoutSeconds = 4.0, connectLimitMs = 100,
            onTiming = { timing = it })
        assertTrue("choices" in response)
        assertTrue(Regex("等响应头 ([0-9]+) 毫秒").find(timing)!!.groupValues[1].toLong() >= 150)
    }

    private val server = FakeServer()
    private val records = mutableListOf<Record>()
    private val logs = Logs().apply { addSink(Sink { records.add(it) }) }

    @AfterTest
    fun stop() = server.close()

    private fun provider(
        mode: StructuredMode = StructuredMode.JSON_OBJECT,
        model: String = "test-model",
        configure: (ApiOptions) -> ApiOptions = { it },
    ) = ApiProvider(
        model,
        configure(ApiOptions(baseUrl = server.baseUrl + "/", apiKey = KEY, timeoutSeconds = 5.0, structuredOutput = mode)),
        logs.logger("ati.llm"),
    )

    private fun ask(text: String = "在吗", structured: Boolean = true) = LlmRequest(
        listOf(LlmMessage(Role.SYSTEM, "你是小满"), LlmMessage(Role.USER, text)),
        responseSchema = if (structured) SCHEMA else null,
    )

    private fun fails(block: () -> Unit): LlmProviderError = assertFailsWith<LlmProviderError> { block() }

    @Test
    fun `请求发到 chat completions 带着模型名 消息和密钥`() {
        server.say("""{"actions": []}""")
        val response = provider().generate(ask())
        assertEquals("""{"actions": []}""", response.text)
        assertEquals("api", response.provider)
        assertEquals("test-model", response.model)
        assertEquals(StructuredMode.JSON_OBJECT, response.structuredMode)
        assertFalse(response.truncated)

        val seen = server.seen.single()
        assertEquals("POST", seen.method)
        assertEquals("/v1/chat/completions", seen.path)
        assertEquals("Bearer $KEY", seen.headers["authorization"])
        val body = seen.json
        assertEquals("test-model", body["model"])
        assertEquals(false, body["stream"])
        assertEquals(
            listOf(mapOf("role" to "system", "content" to "你是小满"), mapOf("role" to "user", "content" to "在吗")),
            body["messages"],
        )
        assertEquals(mapOf("type" to "json_object"), body["response_format"])
        assertFalse("temperature" in body)
        assertFalse("max_tokens" in body)
        assertFalse("trace" in body)
    }

    @Test
    fun `没要求结构的请求不带结构化输出的参数`() {
        server.say("你好")
        val response = provider(StructuredMode.JSON_SCHEMA).generate(ask(structured = false))
        assertEquals("你好", response.text)
        assertNull(response.structuredMode)
        assertFalse("response_format" in server.seen.single().json)
    }

    @Test
    fun `json_schema 方式把完整的结构交过去`() {
        server.say("{}")
        provider(StructuredMode.JSON_SCHEMA).generate(ask())
        assertEquals(
            mapOf("type" to "json_schema", "json_schema" to mapOf("name" to "decision", "schema" to SCHEMA)),
            server.seen.single().json["response_format"],
        )
    }

    @Test
    fun `工具方式 交的是工具 取回的是工具参数`() {
        server.say("", extra = mapOf("tool_calls" to listOf(mapOf("function" to mapOf("name" to "decision", "arguments" to """{"actions": []}""")))))
        val response = provider(StructuredMode.TOOL).generate(ask())
        assertEquals("""{"actions": []}""", response.text)
        val body = server.seen.single().json
        assertFalse("response_format" in body)
        val tool = (body["tools"] as List<*>).single() as Map<*, *>
        assertEquals("function", tool["type"])
        assertEquals("decision", (tool["function"] as Map<*, *>)["name"])
        assertEquals(SCHEMA, (tool["function"] as Map<*, *>)["parameters"])
        assertEquals(mapOf("type" to "function", "function" to mapOf("name" to "decision")), body["tool_choice"])
    }

    @Test
    fun `温度 长度上限和服务商专属参数照配置带上`() {
        server.say("{}")
        server.say("{}")
        val custom = provider {
            it.copy(temperature = 0.7, maxTokens = 800, maxTokensField = "max_completion_tokens", extraBody = mapOf("thinking" to mapOf("type" to "disabled")))
        }
        custom.generate(ask())
        val body = server.seen[0].json
        assertEquals(0.7, body["temperature"])
        assertEquals(800L, body["max_completion_tokens"])
        assertFalse("max_tokens" in body)
        assertEquals(mapOf("type" to "disabled"), body["thinking"])

        custom.generate(ask().copy(temperature = 0.0, maxTokens = 5))
        assertEquals(5L, server.seen[1].json["max_completion_tokens"])
        assertEquals(0L, (server.seen[1].json["temperature"] as Number).toLong())
    }

    @Test
    fun `服务端不接受结构化输出时逐级换成更简单的方式 成功以后记住`() {
        server.reply(400, """{"error": {"message": "response_format json_schema is not supported"}}""")
        server.reply(422, """{"error": {"message": "response_format is not supported"}}""")
        server.say("""{"actions": []}""")
        server.say("""{"actions": []}""")
        val api = provider(StructuredMode.JSON_SCHEMA)

        val response = api.generate(ask())
        assertEquals(StructuredMode.NONE, response.structuredMode)
        assertEquals(StructuredMode.NONE, api.structuredMode)
        assertEquals(3, server.seen.size)
        assertEquals("json_schema", (server.seen[0].json["response_format"] as Map<*, *>)["type"])
        assertEquals("json_object", (server.seen[1].json["response_format"] as Map<*, *>)["type"])
        assertFalse("response_format" in server.seen[2].json)
        assertTrue(records.any { it.level == Level.WARNING && "json_schema" in it.message && "none" in it.message })

        api.generate(ask())
        assertEquals(4, server.seen.size, "记住了：下一次直接用能用的方式")
        assertFalse("response_format" in server.seen[3].json)
    }

    @Test
    fun `换了方式还是不行 说明问题不在这里 报最初的错 也不记住`() {
        server.reply(400, """{"error": {"message": "最初的错"}}""")
        server.reply(401, """{"error": {"message": "后来的错"}}""")
        val api = provider(StructuredMode.JSON_OBJECT)
        val error = fails { api.generate(ask()) }
        assertEquals(400, error.status)
        assertTrue("最初的错" in error.message!!)
        assertEquals(StructuredMode.JSON_OBJECT, api.structuredMode)
        assertEquals(2, server.seen.size)
    }

    @Test
    fun `已经是最简单的方式还被拒绝 就直接报错`() {
        server.reply(400, """{"error": {"message": "model not exist"}}""")
        val error = fails { provider(StructuredMode.NONE).generate(ask()) }
        assertEquals(400, error.status)
        assertEquals(1, server.seen.size)
    }

    @Test
    fun `别的失败不触发换方式`() {
        server.reply(401, """{"error": {"message": "bad key"}}""")
        val api = provider(StructuredMode.JSON_SCHEMA)
        assertEquals(ErrorKind.AUTH, fails { api.generate(ask()) }.kind)
        assertEquals(1, server.seen.size)
        assertEquals(StructuredMode.JSON_SCHEMA, api.structuredMode)
    }

    @Test
    fun `状态码是 200 里面却是报错`() {
        server.reply(200, """{"error": {"code": 429, "message": "Rate limit exceeded"}}""")
        server.reply(200, """{"error": {"message": "Provider returned error"}}""")
        server.reply(200, """{"choices": [{"error": {"code": 402, "message": "no credit"}, "message": {"content": ""}}]}""")
        server.reply(200, """{"choices": [{"finish_reason": "error", "message": {"content": "半截"}}]}""")
        server.reply(200, """{"id": "x"}""")
        val api = provider()

        val limited = fails { api.generate(ask()) }
        assertEquals(ErrorKind.RATE_LIMIT, limited.kind)
        assertTrue("Rate limit exceeded" in limited.message!!)

        val unknown = fails { api.generate(ask()) }
        assertEquals(ErrorKind.HTTP, unknown.kind)
        assertTrue(unknown.retryable)

        assertEquals(ErrorKind.BILLING, fails { api.generate(ask()) }.kind)
        assertTrue(fails { api.generate(ask()) }.retryable)

        val empty = fails { api.generate(ask()) }
        assertEquals(ErrorKind.INVALID_RESPONSE, empty.kind)
        assertTrue(empty.retryable)
    }

    @Test
    fun `空白的回话不当成沉默 是一次可以再试的失败`() {
        server.say("   ")
        server.reply(200, """{"choices": [{"finish_reason": "stop", "message": {"content": null}}]}""")
        val api = provider()
        repeat(2) {
            val error = fails { api.generate(ask()) }
            assertEquals(ErrorKind.INVALID_RESPONSE, error.kind)
            assertTrue(error.retryable)
        }
    }

    @Test
    fun `被审核拦下或者模型拒绝 算拒绝 不再试`() {
        server.say("", finishReason = "content_filter")
        server.say("", extra = mapOf("refusal" to "I can't help with that"))
        val api = provider()
        repeat(2) {
            val error = fails { api.generate(ask()) }
            assertEquals(ErrorKind.REFUSED, error.kind)
            assertFalse(error.retryable)
        }
    }

    @Test
    fun `写到一半被长度上限截断 标出来 一个字没写出来就算失败`() {
        server.say("""{"actions": [{"action": "type_text", "params": {"text": "说到一""", finishReason = "length")
        server.say("", finishReason = "length")
        val api = provider()
        assertTrue(api.generate(ask()).truncated)
        val error = fails { api.generate(ask()) }
        assertEquals(ErrorKind.INVALID_RESPONSE, error.kind)
        assertFalse(error.retryable)
        assertTrue("长度上限" in error.message!!)
    }

    @Test
    fun `思考过程不读 分段的内容拼起来`() {
        server.say("""{"actions": []}""", extra = mapOf("reasoning_content" to "我想想……这是不该出现的"))
        server.reply(
            200,
            """{"choices": [{"finish_reason": "stop", "message": {"content": [{"type": "text", "text": "前半"}, {"type": "image", "url": "x"}, {"type": "text", "text": "后半"}]}}]}""",
        )
        val api = provider()
        val first = api.generate(ask())
        assertFalse("不该出现" in first.text)
        assertEquals("前半后半", api.generate(ask()).text)
    }

    @Test
    fun `用量照服务端说的记 两种写缓存命中的方式都认`() {
        server.say("{}", usage = mapOf("prompt_tokens" to 1200, "completion_tokens" to 30, "prompt_cache_hit_tokens" to 1000))
        server.say("{}", usage = mapOf("prompt_tokens" to 900, "completion_tokens" to 20, "prompt_tokens_details" to mapOf("cached_tokens" to 512)))
        server.say("{}")
        val api = provider()
        assertEquals(TokenUsage(1200, 30, 1000), api.generate(ask()).usage)
        assertEquals(TokenUsage(900, 20, 512), api.generate(ask()).usage)
        assertEquals(TokenUsage(), api.generate(ask()).usage)
    }

    @Test
    fun `取模型列表 用 GET 不花钱 去掉重复的`() {
        server.reply(200, """{"object": "list", "data": [{"id": "m-flash"}, {"id": "m-pro"}, {"id": "m-flash"}, {"id": ""}, {"x": 1}]}""")
        assertEquals(listOf("m-flash", "m-pro"), provider().listModels())
        val seen = server.seen.single()
        assertEquals("GET", seen.method)
        assertEquals("/v1/models", seen.path)
        assertEquals("Bearer $KEY", seen.headers["authorization"])
    }

    @Test
    fun `取模型列表失败时说清楚是哪种失败`() {
        server.reply(401, """{"error": {"message": "invalid key"}}""")
        server.reply(200, """{"models": []}""")
        val api = provider()
        assertEquals(ErrorKind.AUTH, fails { api.listModels() }.kind)
        assertEquals(ErrorKind.INVALID_RESPONSE, fails { api.listModels() }.kind)
    }

    @Test
    fun `取消了就不再试别的方式`() {
        server.reply(400, """{"error": {"message": "no"}}""", delayMs = 400)
        val api = provider(StructuredMode.JSON_SCHEMA)
        val cancel = CancelToken()
        Thread { Thread.sleep(100); cancel.cancel() }.start()
        assertEquals(ErrorKind.CANCELLED, fails { api.generate(ask(), cancel) }.kind)
        assertEquals(1, server.seen.size)
    }

    @Test
    fun `说明和报错里都没有密钥`() {
        server.reply(401, """{"error": {"message": "Incorrect API key: $KEY"}}""")
        val api = provider()
        val error = fails { api.generate(ask()) }
        assertFalse(KEY in error.message!!)
        assertFalse(KEY in api.describe())
        assertFalse(KEY in api.options.toString())
        assertTrue(records.none { KEY in it.message })
    }

    @Test
    fun `没有密钥的服务不带 Authorization`() {
        server.say("{}")
        ApiProvider("m", ApiOptions(baseUrl = server.baseUrl, timeoutSeconds = 5.0)).generate(ask())
        assertFalse("authorization" in server.seen.single().headers)
    }
}

class ApiOptionsTest {

    @Test
    fun `配置不合规矩时当场报错`() {
        fun bad(block: () -> Unit) = assertEquals(ErrorKind.CONFIG, assertFailsWith<LlmProviderError> { block() }.kind)
        bad { ApiOptions(baseUrl = "http://api.example.com/v1") }
        bad { ApiOptions(baseUrl = "") }
        bad { ApiOptions(baseUrl = "https://a.example/v1", timeoutSeconds = 0.0) }
        bad { ApiOptions(baseUrl = "https://a.example/v1", temperature = 3.0) }
        bad { ApiOptions(baseUrl = "https://a.example/v1", maxTokens = 0) }
        bad { ApiOptions(baseUrl = "https://a.example/v1", maxTokensField = "length") }
        bad { ApiOptions(baseUrl = "https://a.example/v1", extraBody = mapOf("messages" to emptyList<Any>())) }
        bad { ApiProvider("  ", ApiOptions(baseUrl = "https://a.example/v1")) }
        ApiOptions(baseUrl = "http://10.0.2.2:8765/v1", insecureHosts = setOf("10.0.2.2"))
    }
}
