package ati.core.llm

import ati.core.body.BodyListener
import ati.core.body.TerminalBody
import ati.core.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

class MockStructuredTest {
    private val schema: Map<String, Any?> = mapOf("type" to "object")

    private fun ask(text: String, structured: Boolean) = LlmRequest(
        listOf(LlmMessage(Role.USER, "一大段上下文")),
        responseSchema = if (structured) schema else null,
        trace = mapOf("event" to "user_message", "user_text" to text),
    )

    @Test
    fun `要求按动作协议回的时候 测试后端把回显包成一条打字动作`() {
        val mock = MockProvider()
        val response = mock.generate(ask("在吗", structured = true))
        assertEquals(
            mapOf("actions" to listOf(mapOf("action" to "type_text", "params" to mapOf("text" to "[测试] #1 回显：在吗")))),
            Json.parse(response.text),
        )
        assertEquals(StructuredMode.NONE, response.structuredMode)
        assertEquals("[测试] #2 回显：在吗", mock.generate(ask("在吗", structured = false)).text)
        assertNull(mock.generate(ask("在吗", structured = false)).structuredMode)
    }

    @Test
    fun `脚本里已经写成 JSON 的原样给出`() {
        val mock = MockProvider(responses = listOf("""{"actions": []}""", "普通的话"))
        assertEquals("""{"actions": []}""", mock.generate(ask("x", structured = true)).text)
        val wrapped = Json.parse(mock.generate(ask("x", structured = true)).text) as Map<*, *>
        assertEquals(1, (wrapped["actions"] as List<*>).size)
    }

    @Test
    fun `测试后端的模型列表就是它自己`() {
        assertEquals(listOf("mock-echo"), MockProvider().listModels())
    }
}

class TypingNoticeTest {

    @Test
    fun `用户在打字 只通知在打 不带内容`() {
        val body = TerminalBody()
        var count = 0
        body.addListener(object : BodyListener {
            override fun userTyping() {
                count++
            }
        })
        body.userIsTyping()
        body.userIsTyping()
        assertEquals(2, count)
        assertEquals("", body.transcript.plainText(), "打字不往窗口里写任何东西")
    }
}
