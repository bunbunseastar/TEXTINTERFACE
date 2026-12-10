package ati.core.body

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** 像真正的窗口那样，照着通知维护一份自己的字，用来核对两边对得上。 */
private class Mirror : Transcript.Listener {
    val text = StringBuilder()
    val events = mutableListOf<String>()

    override fun appended(voice: Voice, text: String, style: TextStyle?, tag: ati.core.body.InlineTag?) {
        this.text.append(text)
        events.add("+$voice:$text")
    }

    override fun trimmed(chars: Int) {
        text.delete(0, chars)
        events.add("-$chars")
    }

    override fun cleared() {
        text.setLength(0)
        events.add("clear")
    }
}

class TranscriptTest {

    @Test
    fun `一开始是空的`() {
        val transcript = Transcript()
        assertEquals(0, transcript.length)
        assertEquals("", transcript.plainText())
        assertEquals(emptyList(), transcript.snapshot())
        assertFalse(transcript.endsWithNewline)
    }

    @Test
    fun `同一个人接着说的并成一段 换了人另起一段`() {
        val transcript = Transcript()
        transcript.append(Voice.HER, "你")
        transcript.append(Voice.HER, "好")
        transcript.append(Voice.USER, "\n> 嗯\n")
        transcript.append(Voice.HER, "在")
        assertEquals(
            listOf(Segment(Voice.HER, "你好"), Segment(Voice.USER, "\n> 嗯\n"), Segment(Voice.HER, "在")),
            transcript.snapshot(),
        )
        assertEquals("你好\n> 嗯\n在", transcript.plainText())
        assertEquals(8, transcript.length)
    }

    @Test
    fun `加空的什么也不发生`() {
        val mirror = Mirror()
        val transcript = Transcript().apply { listener = mirror }
        transcript.append(Voice.HER, "")
        assertTrue(mirror.events.isEmpty())
        assertEquals(0, transcript.length)
    }

    @Test
    fun `回车换行统一成换行`() {
        val transcript = Transcript()
        transcript.append(Voice.HER, "a\r\nb\rc")
        assertEquals("a\nb\nc", transcript.plainText())
    }

    @Test
    fun `beginLine 不在行首才换行 换行记在上一段的人头上`() {
        val transcript = Transcript()
        transcript.beginLine()
        assertEquals(0, transcript.length, "空的时候不用换行")

        transcript.append(Voice.HER, "你好")
        transcript.beginLine()
        assertEquals(listOf(Segment(Voice.HER, "你好\n")), transcript.snapshot())

        transcript.beginLine()
        assertEquals("你好\n", transcript.plainText(), "已经在行首了，不再换")
        assertTrue(transcript.endsWithNewline)
    }

    @Test
    fun `清空`() {
        val mirror = Mirror()
        val transcript = Transcript().apply { listener = mirror }
        transcript.append(Voice.HER, "abc")
        transcript.clear()
        transcript.clear()
        assertEquals(0, transcript.length)
        assertEquals(listOf("+HER:abc", "clear"), mirror.events)
    }

    @Test
    fun `超过上限时从前面成行地删 留下大约四分之三`() {
        val mirror = Mirror()
        val transcript = Transcript(maxChars = 40).apply { listener = mirror }
        // 每行 10 个字（含换行）
        for (index in 0 until 4) transcript.append(Voice.HER, "line-000$index\n".takeLast(10))
        assertEquals(40, transcript.length)
        assertTrue(mirror.events.none { it.startsWith("-") }, "刚好到上限，不删")

        transcript.append(Voice.USER, "x")

        // 41 个字，留 30：要删 11，对齐到第二行末尾，删 20
        assertEquals("-20", mirror.events.last())
        assertEquals(21, transcript.length)
        assertEquals(transcript.plainText(), mirror.text.toString())
        assertEquals("line-0002\nline-0003\nx", transcript.plainText())
    }

    @Test
    fun `删的时候跨过好几段 段的归属不乱`() {
        val transcript = Transcript(maxChars = 20)
        transcript.append(Voice.NOTICE, "提示提示\n")   // 5
        transcript.append(Voice.USER, "> 你好\n")     // 5
        transcript.append(Voice.HER, "一二三四五六七八九十") // 10，共 20
        transcript.append(Voice.HER, "甲")            // 21 → 留 15，要删 6：对齐到第二行末，删 10

        assertEquals(listOf(Segment(Voice.HER, "一二三四五六七八九十甲")), transcript.snapshot())
        assertEquals(11, transcript.length)
    }

    @Test
    fun `一整行比上限还长 没有换行可对齐 就硬删 但不把一个字切两半`() {
        val mirror = Mirror()
        val transcript = Transcript(maxChars = 16).apply { listener = mirror }
        // 8 个表情，每个占两个位置，共 16
        transcript.append(Voice.HER, "😀".repeat(8))
        // 加一个字 → 17，留 12，要删 5：第 5 个位置是半个表情，多删一个
        transcript.append(Voice.HER, "a")
        assertEquals("-6", mirror.events.last())
        assertEquals("😀".repeat(5) + "a", transcript.plainText())
        assertEquals(mirror.text.toString(), transcript.plainText())
    }

    @Test
    fun `一直往里加 长度始终不超过上限 镜像始终对得上`() {
        val mirror = Mirror()
        val transcript = Transcript(maxChars = 200).apply { listener = mirror }
        val voices = Voice.entries
        for (index in 0 until 500) {
            val voice = voices[index % voices.size]
            transcript.append(voice, "第${index}句，随便说点什么" + if (index % 3 == 0) "\n" else "")
            assertTrue(transcript.length <= 200, "第 $index 次以后长度 ${transcript.length}")
            assertEquals(transcript.plainText(), mirror.text.toString())
            assertEquals(transcript.length, transcript.plainText().length)
        }
        assertEquals(transcript.plainText(), transcript.snapshot().joinToString("") { it.text })
    }

    @Test
    fun `上限不能小得离谱`() {
        assertFailsWith<IllegalArgumentException> { Transcript(maxChars = 3) }
    }
}
