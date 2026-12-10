package ati.core.llm

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

/** 带图片的消息：照 OpenAI 兼容接口的写法，文字一段、每张图一段。 */
class ImageContentTest {
    @Test
    fun `没图片时 content 还是文字 有图片时分段`() {
        assertEquals("你好", wireContent(LlmMessage(Role.USER, "你好")))
        val parts = wireContent(LlmMessage(Role.USER, "看", listOf(LlmImage("image/jpeg", "QUJD"))))
        assertEquals(
            listOf(
                mapOf("type" to "text", "text" to "看"),
                mapOf("type" to "image_url", "image_url" to mapOf("url" to "data:image/jpeg;base64,QUJD")),
            ),
            parts,
        )
    }

    @Test
    fun `只有用户消息能带图 图片类型要认得 图片内容不出现在说明里`() {
        assertFailsWith<IllegalArgumentException> { LlmMessage(Role.SYSTEM, "x", listOf(LlmImage("image/jpeg", "QQ=="))) }
        assertFailsWith<IllegalArgumentException> { LlmImage("image/svg+xml", "QQ==") }
        assertEquals("LlmImage(image/png, 8 个字符)", LlmImage("image/png", "c2VjcmV0").toString())
    }
}
