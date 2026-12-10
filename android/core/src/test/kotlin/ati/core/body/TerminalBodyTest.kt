package ati.core.body

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private val HER_STYLE = TextStyle(TerminalBody.DEFAULT_FONT_SIZE, TerminalBody.DEFAULT_TEXT_COLOR)

private class BodyEvents : TerminalBody.Listener {
    val events = mutableListOf<String>()

    override fun userMessage(text: String) { events.add("user:$text") }
    override fun pausedChanged(paused: Boolean) { events.add("paused:$paused") }
    override fun outputFinished(outputId: Int) { events.add("finished:$outputId") }
    override fun outputCancelled(outputId: Int) { events.add("cancelled:$outputId") }
    override fun wantsTicksChanged(wants: Boolean) { events.add("ticks:$wants") }
}

private fun body(cps: Double = 10.0): Pair<TerminalBody, BodyEvents> {
    val events = BodyEvents()
    val body = TerminalBody(defaultCps = cps)
    body.addListener(events)
    return body to events
}

/** 一直推进到打完。 */
private fun TerminalBody.finishTyping() {
    var guard = 0
    while (wantsTicks && guard++ < 10_000) tick(250.0)
}

class TerminalBodyTest {

    @Test
    fun `她的话是逐字出来的 出完有通知`() {
        val (body, events) = body(cps = 10.0)
        val id = body.typeText("你好")
        assertEquals("", body.transcript.plainText(), "还没推进，不该有字")
        assertTrue(body.isTyping)
        assertTrue(body.wantsTicks)

        body.tick(0.0)
        assertEquals("你", body.transcript.plainText())
        body.tick(100.0)
        assertEquals("你好", body.transcript.plainText())

        assertFalse(body.isTyping)
        assertEquals(listOf("ticks:true", "finished:$id", "ticks:false"), events.events)
        assertEquals(listOf(Segment(Voice.HER, "你好", HER_STYLE)), body.transcript.snapshot())
    }

    @Test
    fun `每一段话另起一行`() {
        val (body, _) = body(cps = 2000.0)
        body.typeText("第一句")
        body.typeText("第二句")
        body.finishTyping()
        assertEquals("第一句\n第二句", body.transcript.plainText())
    }

    @Test
    fun `可以给一段话单独指定速度`() {
        val (body, _) = body(cps = 1.0)
        body.typeText("abcdef", charsPerSecond = 1000.0)
        body.tick(0.0)
        body.tick(3.0)
        assertEquals("abcd", body.transcript.plainText())
    }

    @Test
    fun `用户说的话马上显示 带着记号 并通知出去`() {
        val (body, events) = body()
        assertTrue(body.userSays("  在吗\n"))
        assertEquals(listOf(Segment(Voice.USER, "> 在吗\n")), body.transcript.snapshot())
        assertEquals(listOf("user:在吗"), events.events)
    }

    @Test
    fun `空的或只有空白的不算`() {
        val (body, events) = body()
        assertFalse(body.userSays(""))
        assertFalse(body.userSays("  \n\t "))
        assertEquals(0, body.transcript.length)
        assertTrue(events.events.isEmpty())
    }

    @Test
    fun `用户的话里面的换行留着 回车换行统一`() {
        val (body, events) = body()
        body.userSays("第一行\r\n第二行")
        assertEquals("> 第一行\n第二行\n", body.transcript.plainText())
        assertEquals(listOf("user:第一行\n第二行"), events.events)
    }

    @Test
    fun `太长的截到上限 不把一个字切两半`() {
        val (body, events) = body()
        body.userSays("好".repeat(TerminalBody.MAX_USER_CHARS + 50))
        assertEquals("user:" + "好".repeat(TerminalBody.MAX_USER_CHARS), events.events.single())

        val (other, otherEvents) = body()
        // 上限处正好是一个表情的前一半
        other.userSays("a".repeat(TerminalBody.MAX_USER_CHARS - 1) + "😀")
        assertEquals("user:" + "a".repeat(TerminalBody.MAX_USER_CHARS - 1), otherEvents.events.single())
    }

    @Test
    fun `她打到一半用户说话 用户的话另起一行 她接着在下一行打`() {
        val (body, _) = body(cps = 10.0)
        body.typeText("我在想")
        body.tick(0.0)
        body.tick(100.0)
        body.userSays("嗯")
        body.finishTyping()
        assertEquals("我在\n> 嗯\n想", body.transcript.plainText())
        assertEquals(
            listOf(Segment(Voice.HER, "我在\n", HER_STYLE), Segment(Voice.USER, "> 嗯\n"), Segment(Voice.HER, "想", HER_STYLE)),
            body.transcript.snapshot(),
        )
    }

    @Test
    fun `程序提示马上显示 自己占一行 不算她说的`() {
        val (body, _) = body(cps = 10.0)
        body.typeText("你好")
        body.tick(0.0)
        body.showNotice("现在用的是测试后端")
        assertEquals(
            listOf(Segment(Voice.HER, "你\n", HER_STYLE), Segment(Voice.NOTICE, "现在用的是测试后端\n")),
            body.transcript.snapshot(),
        )
        body.showNotice("\n")
        assertEquals(2, body.transcript.snapshot().size, "空的提示不显示")
    }

    @Test
    fun `暂停时她的话停住 提示和用户的话照样显示 恢复后接着打`() {
        val (body, events) = body(cps = 10.0)
        body.typeText("abc")
        body.tick(0.0)
        body.setPaused(true)
        assertTrue(body.isPaused)
        assertFalse(body.wantsTicks)
        body.tick(1000.0)
        assertEquals("a", body.transcript.plainText())

        body.userSays("喂")
        body.showNotice("已暂停")
        assertEquals("a\n> 喂\n已暂停\n", body.transcript.plainText())

        body.setPaused(false)
        body.finishTyping()
        assertEquals("a\n> 喂\n已暂停\nbc", body.transcript.plainText())
        assertEquals(2, events.events.count { it.startsWith("paused:") })
    }

    @Test
    fun `暂停状态没变就不通知`() {
        val (body, events) = body()
        body.setPaused(false)
        body.setPaused(true)
        body.setPaused(true)
        assertEquals(listOf("paused:true"), events.events)
    }

    @Test
    fun `取消没打完的 已经显示的留着`() {
        val (body, events) = body(cps = 10.0)
        val first = body.typeText("abc")
        val second = body.typeText("def")
        body.tick(0.0)

        assertEquals(listOf(second), body.cancelOutput(second))
        assertEquals(emptyList(), body.cancelOutput(second))
        assertEquals(listOf(first), body.cancelOutput())

        assertEquals("a", body.transcript.plainText())
        assertFalse(body.isTyping)
        assertTrue("cancelled:$first" in events.events && "cancelled:$second" in events.events)
    }

    @Test
    fun `清空显示 不影响还没打完的`() {
        val (body, _) = body(cps = 10.0)
        body.typeText("abc")
        body.tick(0.0)
        body.clearText()
        assertEquals("", body.transcript.plainText())
        body.finishTyping()
        assertEquals("bc", body.transcript.plainText())
    }

    @Test
    fun `可以有好几个听的人 也可以不听了`() {
        val (body, first) = body()
        val second = BodyEvents()
        body.addListener(second)
        body.userSays("一")
        body.removeListener(second)
        body.userSays("二")
        assertEquals(listOf("user:一", "user:二"), first.events)
        assertEquals(listOf("user:一"), second.events)
    }

    @Test
    fun `听的人在收到通知的时候不听了 不出错`() {
        val body = TerminalBody()
        val seen = mutableListOf<String>()
        body.addListener(object : TerminalBody.Listener {
            override fun userMessage(text: String) {
                seen.add(text)
                body.removeListener(this)
            }
        })
        body.userSays("一")
        body.userSays("二")
        assertEquals(listOf("一"), seen)
    }

    // ---- 隔了一阵再有话：中间空一行 ----

    @Test
    fun `隔了一分钟以上才又有话 中间空一行 没隔那么久就不空`() {
        var now = 1_000_000L
        val body = TerminalBody(defaultCps = 2000.0, wallClockMs = { now })
        body.userSays("一")
        now += 30_000
        body.typeText("二")
        body.finishTyping()
        assertEquals("> 一\n二", body.transcript.plainText(), "半分钟不算隔了一阵")

        now += 60_000
        body.userSays("三")
        assertEquals("> 一\n二\n\n> 三\n", body.transcript.plainText())

        now += 5_000
        body.typeText("四")
        body.finishTyping()
        now += 61_000
        body.typeText("五")
        body.finishTyping()
        assertEquals("> 一\n二\n\n> 三\n四\n\n五", body.transcript.plainText())
    }

    @Test
    fun `程序的提示也一样 已经空着的时候不再多空`() {
        var now = 0L
        val body = TerminalBody(defaultCps = 2000.0, wallClockMs = { now })
        body.showNotice("甲")
        body.addBlankLine()
        body.addBlankLine()
        now += 600_000
        body.showNotice("乙")
        assertEquals("甲\n\n乙\n", body.transcript.plainText())
    }

    @Test
    fun `她慢慢打一长段话的时候 中间不会冒出空行`() {
        var now = 0L
        val body = TerminalBody(defaultCps = 1.0, wallClockMs = { now })
        body.typeText("一二三")
        repeat(3) {
            body.tick(1000.0)
            now += 90_000
        }
        body.finishTyping()
        assertEquals("一二三", body.transcript.plainText())
        now += 90_000
        body.typeText("四")
        body.finishTyping()
        assertEquals("一二三\n\n四", body.transcript.plainText())
    }

    @Test
    fun `窗口清空以后 第一句前面不空行`() {
        var now = 0L
        val body = TerminalBody(wallClockMs = { now })
        body.userSays("一")
        body.clearText()
        now += 600_000
        body.userSays("二")
        assertEquals("> 二\n", body.transcript.plainText())
    }

    @Test
    fun `设成 0 就一直不空行`() {
        var now = 0L
        val body = TerminalBody(blankLineAfterSeconds = 0.0, wallClockMs = { now })
        body.userSays("一")
        now += 600_000
        body.userSays("二")
        assertEquals("> 一\n> 二\n", body.transcript.plainText())
    }

    @Test
    fun `摆回以前的话时 当时隔得久的两句中间也空一行`() {
        var now = 5_000_000L
        val body = TerminalBody(wallClockMs = { now })
        val seen = mutableListOf<String>()
        body.addListener(object : TerminalBody.Listener {
            override fun userMessage(text: String) { seen.add(text) }
        })
        body.showPast(
            listOf(
                PastLine(Voice.USER, "早", 100.0),
                PastLine(Voice.HER, "早。", 103.0),
                PastLine(Voice.USER, "我回来了", 4000.0),
                PastLine(Voice.HER, "", 4001.0),
                PastLine(Voice.HER, "嗯。", 4002.0),
            ),
        )
        assertEquals("> 早\n早。\n\n> 我回来了\n嗯。\n", body.transcript.plainText())
        assertEquals(emptyList(), seen, "摆回去的话不当成新消息")

        // 刚摆完马上说话：不空；隔了一阵再说：空
        now += 2_000
        body.userSays("在吗")
        assertEquals("> 早\n早。\n\n> 我回来了\n嗯。\n> 在吗\n", body.transcript.plainText())
    }

    @Test
    fun `摆回以前的话 她的每一句是当时的字号和颜色 没说完的标出来 她现在的样子不变`() {
        val body = TerminalBody()
        body.showPast(
            listOf(
                PastLine(Voice.USER, "早", 100.0),
                PastLine(Voice.HER, "早。", 101.0),
                PastLine(Voice.HER, "大字", 102.0, fontSize = 40, color = "#ff8800"),
                PastLine(Voice.HER, "说到一半", 103.0, fontSize = 20, cut = true),
            ),
        )
        assertEquals("> 早\n早。\n大字\n说到一半 [没说完]\n", body.transcript.plainText())
        val default = TextStyle(TerminalBody.DEFAULT_FONT_SIZE, TerminalBody.DEFAULT_TEXT_COLOR)
        val hers = body.transcript.snapshot().filter { it.voice == Voice.HER }
        assertEquals(listOf(default, TextStyle(40, "#ff8800"), TextStyle(20, TerminalBody.DEFAULT_TEXT_COLOR)), hers.map { it.style })
        assertEquals(Voice.NOTICE, body.transcript.snapshot().last().voice, "「没说完」是程序标的，不是她的话")

        // 摆完以后，她现在的字号、颜色还是默认的
        assertEquals(TerminalBody.DEFAULT_FONT_SIZE, body.observe().fontSize)
        assertEquals(TerminalBody.DEFAULT_TEXT_COLOR, body.observe().textColor)
    }
}
