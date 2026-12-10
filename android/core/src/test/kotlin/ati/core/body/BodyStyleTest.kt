package ati.core.body

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private fun TerminalBody.finish() {
    var guard = 0
    while (wantsTicks && guard++ < 10_000) tick(250.0)
}

class TranscriptStyleTest {

    private val small = TextStyle(13, "#b8e6bd")
    private val big = TextStyle(40, "#ff0000")

    @Test
    fun `同一个人 同一种样子 接在一段里 样子变了另起一段`() {
        val transcript = Transcript()
        transcript.append(Voice.HER, "小", small)
        transcript.append(Voice.HER, "字", small)
        transcript.append(Voice.HER, "大", big)
        transcript.append(Voice.HER, "回", small)
        assertEquals(
            listOf(Segment(Voice.HER, "小字", small), Segment(Voice.HER, "大", big), Segment(Voice.HER, "回", small)),
            transcript.snapshot(),
        )
    }

    @Test
    fun `听的人拿得到样子 没有样子的是空`() {
        val seen = mutableListOf<TextStyle?>()
        val transcript = Transcript()
        transcript.listener = object : Transcript.Listener {
            override fun appended(voice: Voice, text: String, style: TextStyle?, tag: ati.core.body.InlineTag?) {
                seen.add(style)
            }

            override fun trimmed(chars: Int) {}
            override fun cleared() {}
        }
        transcript.append(Voice.HER, "她", big)
        transcript.append(Voice.USER, "> 我\n")
        assertEquals(listOf(big, null), seen)
    }

    @Test
    fun `另起一行时补的换行 跟着前面那段的样子`() {
        val transcript = Transcript()
        transcript.append(Voice.HER, "喂", big)
        transcript.beginLine()
        assertEquals(listOf(Segment(Voice.HER, "喂\n", big)), transcript.snapshot())
    }

    @Test
    fun `删掉前面的字以后 剩下的样子不乱`() {
        val transcript = Transcript(maxChars = 16)
        transcript.append(Voice.HER, "一二三四五六七\n", small)
        transcript.append(Voice.HER, "甲乙丙丁戊己庚辛壬", big)
        val left = transcript.snapshot()
        assertEquals(listOf(Segment(Voice.HER, "甲乙丙丁戊己庚辛壬", big)), left)
    }
}

class TerminalBodyStyleTest {

    @Test
    fun `她的字带着当时的字号和颜色 用户的话和提示没有`() {
        val body = TerminalBody(defaultCps = 2000.0)
        body.typeText("好")
        body.finish()
        body.userSays("嗯")
        body.showNotice("提示")
        val segments = body.transcript.snapshot()
        assertEquals(TextStyle(13, "#b8e6bd"), segments[0].style)
        assertEquals(null, segments.first { it.voice == Voice.USER }.style)
        assertEquals(null, segments.first { it.voice == Voice.NOTICE }.style)
    }

    @Test
    fun `改了字号和颜色 只影响之后显示的字`() {
        val body = TerminalBody(defaultCps = 2000.0)
        body.typeText("前")
        body.finish()
        body.setFontSize(24)
        body.setTextColor("#ffaa00")
        body.typeText("后")
        body.finish()
        val her = body.transcript.snapshot()
        assertEquals(TextStyle(13, "#b8e6bd"), her.first().style)
        assertEquals(TextStyle(24, "#ffaa00"), her.last().style)
        assertEquals(24, body.fontSize)
        assertEquals("#ffaa00", body.textColor)
    }

    @Test
    fun `样子是在字真正显示的那一刻才用上的`() {
        val body = TerminalBody(defaultCps = 2000.0)
        body.typeText("字")
        body.setFontSize(30) // 排进去以后、显示出来之前改的
        body.finish()
        assertEquals(30, body.transcript.snapshot().single().style!!.fontSize)
    }

    @Test
    fun `整段追加 一下子出来 排在没打完的后面 出完有通知`() {
        val body = TerminalBody(defaultCps = 10.0)
        val finished = mutableListOf<Int>()
        body.addListener(object : BodyListener {
            override fun outputFinished(outputId: Int) {
                finished.add(outputId)
            }
        })
        val typed = body.typeText("一二三")
        val appended = body.appendText("整段追加的")
        assertTrue(finished.isEmpty(), "通知一定在方法返回之后")
        body.tick(0.0)
        assertEquals("一", body.transcript.plainText())
        body.finish()
        assertEquals("一二三\n整段追加的", body.transcript.plainText())
        assertEquals(listOf(typed, appended), finished)
    }

    @Test
    fun `观察 身体的真实状态`() {
        val body = TerminalBody(defaultCps = 10.0)
        var state = body.observe()
        assertEquals("terminal", state.bodyType)
        assertFalse(state.window.visible, "没接上窗口时是「不可见」")
        assertFalse(state.typing)
        assertEquals(13, state.fontSize)

        body.typeText("一二三")
        body.appendText("四")
        body.setPaused(true)
        state = body.observe()
        assertTrue(state.typing)
        assertEquals(2, state.pendingOutputs)
        assertTrue(state.paused)
    }

    @Test
    fun `只听身体通知的人 和还想知道要不要推进的人 都能听`() {
        val body = TerminalBody(defaultCps = 10.0)
        val plain = mutableListOf<String>()
        val ticks = mutableListOf<Boolean>()
        body.addListener(object : BodyListener {
            override fun userMessage(text: String) {
                plain.add(text)
            }
        })
        body.addListener(object : TerminalBody.Listener {
            override fun wantsTicksChanged(wants: Boolean) {
                ticks.add(wants)
            }
        })
        body.userSays("在吗")
        body.typeText("在")
        body.finish()
        assertEquals(listOf("在吗"), plain)
        assertEquals(listOf(true, false), ticks)
    }
}
