package ati.core.llm

import java.net.ServerSocket
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private const val KEY = "sk-test-0123456789abcdef"

class HttpTest {
    private val server = FakeServer()

    @AfterTest
    fun stop() = server.close()

    private fun fails(block: () -> Unit): LlmProviderError = assertFailsWith<LlmProviderError> { block() }

    @Test
    fun `发出去的是 JSON 收回来的也是 带着给的请求头`() {
        server.reply(200, """{"ok": true, "名字": "小满"}""")
        val data = postJson(
            "${server.origin}/v1/x",
            mapOf("问" to "在吗", "n" to 3),
            headers = mapOf("Authorization" to "Bearer $KEY"),
            timeoutSeconds = 5.0,
        )
        assertEquals(mapOf<String, Any?>("ok" to true, "名字" to "小满"), data)
        val seen = server.seen.single()
        assertEquals("POST", seen.method)
        assertEquals("/v1/x", seen.path)
        assertEquals("Bearer $KEY", seen.headers["authorization"])
        assertTrue(seen.headers.getValue("content-type").startsWith("application/json"))
        assertEquals(mapOf<String, Any?>("问" to "在吗", "n" to 3L), seen.json)
    }

    @Test
    fun `读取用的是 GET 不带内容`() {
        server.reply(200, """{"data": []}""")
        assertEquals(mapOf<String, Any?>("data" to emptyList<Any?>()), getJson("${server.origin}/v1/models", timeoutSeconds = 5.0))
        assertEquals("GET", server.seen.single().method)
        assertEquals("", server.seen.single().body)
    }

    @Test
    fun `密钥被拒绝 余额不足 太频繁 找不到 各是各的种类`() {
        server.reply(401, """{"error": {"message": "Incorrect API key provided"}}""")
        server.reply(403, """{"error": "forbidden"}""")
        server.reply(402, """{"error": {"message": "Insufficient Balance"}}""")
        server.reply(429, """{"error": {"message": "slow down"}}""")
        server.reply(404, """{"message": "model not found"}""")
        val url = "${server.origin}/v1/x"

        val auth = fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }
        assertEquals(ErrorKind.AUTH, auth.kind)
        assertEquals(401, auth.status)
        assertFalse(auth.retryable)
        assertTrue("Incorrect API key provided" in auth.message!!)

        assertEquals(ErrorKind.AUTH, fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }.kind)

        val billing = fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }
        assertEquals(ErrorKind.BILLING, billing.kind)
        assertFalse(billing.retryable)

        val limited = fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }
        assertEquals(ErrorKind.RATE_LIMIT, limited.kind)
        assertTrue(limited.retryable)

        val missing = fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }
        assertEquals(ErrorKind.HTTP, missing.kind)
        assertFalse(missing.retryable)
        assertTrue("model not found" in missing.message!!)
    }

    @Test
    fun `服务端自己出错可以再试 请求写错了不用再试`() {
        server.reply(500, "oops")
        server.reply(503, "")
        server.reply(400, """{"error": {"message": "bad request"}}""")
        val url = "${server.origin}/x"
        val broken = fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }
        assertEquals(ErrorKind.HTTP, broken.kind)
        assertTrue(broken.retryable)
        assertEquals(500, broken.status)
        assertTrue(fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }.retryable)
        val bad = fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }
        assertFalse(bad.retryable)
        assertEquals(400, bad.status)
    }

    @Test
    fun `报错里出现的密钥会被换掉`() {
        server.reply(401, """{"error": {"message": "Invalid key: $KEY"}}""")
        val error = fails { postJson("${server.origin}/x", emptyMap(), timeoutSeconds = 5.0, secrets = listOf(KEY)) }
        assertFalse(KEY in error.message!!)
        assertTrue("***" in error.message!!)
    }

    @Test
    fun `服务端的长篇报错只引用一小段`() {
        server.reply(500, "错".repeat(5000))
        val error = fails { postJson("${server.origin}/x", emptyMap(), timeoutSeconds = 5.0) }
        assertTrue(error.message!!.length < ERROR_EXCERPT_CHARS + 100)
    }

    @Test
    fun `回来的不是 JSON 或者不是对象 算看不懂 可以再试`() {
        server.reply(200, "<html>网关错误</html>")
        server.reply(200, "[1, 2]")
        val url = "${server.origin}/x"
        val html = fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }
        assertEquals(ErrorKind.INVALID_RESPONSE, html.kind)
        assertTrue(html.retryable)
        assertEquals(ErrorKind.INVALID_RESPONSE, fails { postJson(url, emptyMap(), timeoutSeconds = 5.0) }.kind)
    }

    @Test
    fun `不跟着跳转走`() {
        server.reply(302, "", headers = mapOf("Location" to "${server.origin}/elsewhere"))
        val error = fails { postJson("${server.origin}/x", emptyMap(), timeoutSeconds = 5.0) }
        assertEquals(302, error.status)
        assertEquals(1, server.seen.size, "没有去跳转的地址")
    }

    @Test
    fun `迟迟不回应算超时 可以再试`() {
        server.reply(200, "{}", delayMs = 3000)
        val started = System.nanoTime()
        val error = fails { postJson("${server.origin}/x", emptyMap(), timeoutSeconds = 0.3) }
        assertEquals(ErrorKind.TIMEOUT, error.kind)
        assertTrue(error.retryable)
        assertTrue((System.nanoTime() - started) / 1_000_000 < 2500)
    }

    @Test
    fun `总时限到了就掐断`() {
        server.reply(200, "{}", delayMs = 3000)
        val started = System.nanoTime()
        val error = fails { postJson("${server.origin}/x", emptyMap(), timeoutSeconds = 10.0, deadlineSeconds = 0.3) }
        assertEquals(ErrorKind.TIMEOUT, error.kind)
        assertTrue("0.3 秒" in error.message!!)
        assertTrue((System.nanoTime() - started) / 1_000_000 < 2500)
    }

    @Test
    fun `取消以后马上结束`() {
        server.reply(200, "{}", delayMs = 3000)
        val cancel = CancelToken()
        Thread { Thread.sleep(150); cancel.cancel() }.start()
        val started = System.nanoTime()
        val error = fails { postJson("${server.origin}/x", emptyMap(), timeoutSeconds = 10.0, cancel = cancel) }
        assertEquals(ErrorKind.CANCELLED, error.kind)
        assertTrue((System.nanoTime() - started) / 1_000_000 < 2500)
    }

    @Test
    fun `已经取消的请求根本不发`() {
        val cancel = CancelToken().apply { cancel() }
        assertEquals(ErrorKind.CANCELLED, fails { postJson("${server.origin}/x", emptyMap(), cancel = cancel) }.kind)
        assertTrue(server.seen.isEmpty())
    }

    @Test
    fun `连不上算连接失败 可以再试`() {
        val port = ServerSocket(0).use { it.localPort }
        val error = fails { postJson("http://127.0.0.1:$port/x", emptyMap(), timeoutSeconds = 3.0) }
        assertEquals(ErrorKind.CONNECTION, error.kind)
        assertTrue(error.retryable)
    }

    @Test
    fun `回来的内容大得离谱就不读了`() {
        server.replyBytes(200, ByteArray(MAX_RESPONSE_BYTES + 10) { ' '.code.toByte() })
        val error = fails { postJson("${server.origin}/x", emptyMap(), timeoutSeconds = 20.0) }
        assertEquals(ErrorKind.INVALID_RESPONSE, error.kind)
        assertFalse(error.retryable)
    }

    @Test
    fun `地址不像样时说配置不对`() {
        for (url in listOf("", "不是地址", "ftp://example.com/x", "https://", "http://exa mple.com")) {
            val error = fails { postJson(url, emptyMap()) }
            assertEquals(ErrorKind.CONFIG, error.kind, url)
        }
    }
}

class HttpHelpersTest {

    @Test
    fun `太短的密钥不替换 免得把正常的字都换掉`() {
        assertEquals("abc ***", redact("abc sk-12345", listOf("sk-12345", "ab", "")))
    }

    @Test
    fun `报错里优先取 error 的说明`() {
        assertEquals("余额不足", errorExcerpt("""{"error": {"message": "余额不足", "code": "x"}}"""))
        assertEquals("invalid_api_key", errorExcerpt("""{"error": {"code": "invalid_api_key"}}"""))
        assertEquals("直接一句话", errorExcerpt("""{"error": "直接一句话"}"""))
        assertEquals("顶层的说明", errorExcerpt("""{"message": "顶层的说明"}"""))
        assertEquals("纯文字 报错", errorExcerpt("纯文字\n\n  报错"))
        assertEquals("", errorExcerpt(""))
    }

    @Test
    fun `接口地址必须加密 只有本机和明确列出的可以不加密`() {
        assertEquals("https://api.example.com/v1", checkBaseUrl("  https://api.example.com/v1 "))
        checkBaseUrl("http://localhost:8000/v1")
        checkBaseUrl("http://127.0.0.1:8000/v1")
        checkBaseUrl("http://10.0.2.2:8000/v1", insecureHosts = setOf("10.0.2.2"))
        for (url in listOf("http://api.example.com/v1", "http://10.0.2.2:8000/v1", "http://192.168.1.5/v1")) {
            val error = assertFailsWith<LlmProviderError>(url) { checkBaseUrl(url) }
            assertEquals(ErrorKind.CONFIG, error.kind)
            assertTrue("https" in error.message!!)
        }
        assertFailsWith<LlmProviderError> { checkBaseUrl("") }
        assertFailsWith<LlmProviderError> { checkBaseUrl("api.example.com") }
    }
}
