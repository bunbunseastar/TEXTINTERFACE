package ati.core.body

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** 把引擎发出的通知按顺序记下来。 */
private class Recorder : TypingEngine.Listener {
    val events = mutableListOf<String>()
    val text = StringBuilder()
    val ticks = mutableListOf<Boolean>()
    var onText: ((Int, String) -> Unit)? = null

    override fun textReady(jobId: Int, text: String) {
        events.add("text:$jobId:$text")
        this.text.append(text)
        onText?.invoke(jobId, text)
    }

    override fun jobStarted(jobId: Int) { events.add("start:$jobId") }
    override fun jobFinished(jobId: Int) { events.add("finish:$jobId") }
    override fun jobCancelled(jobId: Int) { events.add("cancel:$jobId") }
    override fun becameIdle() { events.add("idle") }
    override fun wantsTicksChanged(wants: Boolean) { ticks.add(wants) }
}

private fun engine(cps: Double = 10.0): Pair<TypingEngine, Recorder> {
    val recorder = Recorder()
    val engine = TypingEngine(cps)
    engine.listener = recorder
    return engine to recorder
}

class ClustersTest {

    @Test
    fun `一般一个字一个单位 中文英文换行都是`() {
        assertEquals(listOf("你", "好", "a", "\n", "b"), splitClusters("你好a\nb"))
        assertEquals(emptyList(), splitClusters(""))
    }

    @Test
    fun `基本平面以外的字不会被切成两半`() {
        assertEquals(listOf("😀", "𠮷", "a"), splitClusters("😀𠮷a"))
    }

    @Test
    fun `组合字符跟着前面的字`() {
        // e + 组合用的尖音符
        assertEquals(listOf("é", "x"), splitClusters("éx"))
        // 颜文字里的 U+0361：跟着它前面的空格
        assertEquals(listOf("(", " ͡", "°"), splitClusters("( ͡°"))
    }

    @Test
    fun `变体选择符 肤色 零宽连接符拼的 emoji 都不拆`() {
        assertEquals(listOf("❤️"), splitClusters("❤️"))
        assertEquals(listOf("👍🏽"), splitClusters("👍🏽"))
        assertEquals(listOf("👨‍👩‍👧", "!"), splitClusters("👨‍👩‍👧!"))
        assertEquals(listOf("1️⃣"), splitClusters("1️⃣"))
    }

    @Test
    fun `两个区域指示符是一面旗 第三个另起`() {
        assertEquals(listOf("🇨🇳", "🇯🇵"), splitClusters("🇨🇳🇯🇵"))
        assertEquals(listOf("🇨🇳", "🇯"), splitClusters("🇨🇳🇯"))
    }

    @Test
    fun `换行后面的组合符不往回并`() {
        assertEquals(listOf("\n", "́"), splitClusters("\ń"))
    }

    @Test
    fun `拆开再拼回去和原来一样`() {
        val text = "(｡•̀ᴗ-)✧ 你好 hello\n👨‍👩‍👧 🇨🇳 ❤️ é"
        assertEquals(text, splitClusters(text).joinToString(""))
    }
}

class TypingEngineTest {

    @Test
    fun `排进去不会马上输出 第一次推进先出第一个字`() {
        val (engine, recorder) = engine(cps = 10.0)
        val id = engine.enqueue("你好吗")
        assertEquals(1, id)
        assertTrue(recorder.events.isEmpty())
        assertTrue(engine.isActive)

        engine.advance(0.0)

        assertEquals(listOf("start:1", "text:1:你"), recorder.events)
    }

    @Test
    fun `按速度一个一个出 出完发完成和空闲`() {
        val (engine, recorder) = engine(cps = 10.0) // 每 100 毫秒一个字
        engine.enqueue("abc")
        engine.advance(0.0)
        engine.advance(50.0)
        assertEquals("a", recorder.text.toString())
        engine.advance(50.0)
        assertEquals("ab", recorder.text.toString())
        engine.advance(100.0)
        assertEquals("abc", recorder.text.toString())
        assertEquals(listOf("start:1", "text:1:a", "text:1:b", "text:1:c", "finish:1", "idle"), recorder.events)
        assertFalse(engine.isActive)
    }

    @Test
    fun `一次推进过了很久 最多按四分之一秒算`() {
        val (engine, recorder) = engine(cps = 100.0)
        engine.enqueue("x".repeat(200))
        engine.advance(10_000.0)
        // 第一个字 + 250 毫秒 × 100 字每秒
        assertEquals(26, recorder.text.length)
    }

    @Test
    fun `负的时间当成零`() {
        val (engine, recorder) = engine()
        engine.enqueue("ab")
        engine.advance(-500.0)
        assertEquals("a", recorder.text.toString())
    }

    @Test
    fun `几段按顺序来 每一段的第一个字都立即出`() {
        val (engine, recorder) = engine(cps = 10.0)
        engine.enqueue("ab")
        engine.enqueue("cd")
        engine.advance(0.0)
        engine.advance(100.0)
        // 第一段出完，第二段马上开始并出第一个字
        assertEquals(
            listOf("start:1", "text:1:a", "text:1:b", "finish:1", "start:2", "text:2:c"),
            recorder.events,
        )
        assertEquals(1, engine.pendingCount)
    }

    @Test
    fun `可以单独给一段指定速度 太快太慢都收到范围里`() {
        val (engine, recorder) = engine(cps = 1.0)
        engine.enqueue("abcdefghij", charsPerSecond = 1000.0)
        engine.advance(0.0)
        engine.advance(5.0)
        assertEquals(6, recorder.text.length)

        assertEquals(TypingEngine.MAX_CPS, TypingEngine.clampCps(1e9))
        assertEquals(TypingEngine.MIN_CPS, TypingEngine.clampCps(0.0))
        assertEquals(TypingEngine.MIN_CPS, TypingEngine.clampCps(-3.0))
        assertEquals(TypingEngine.MIN_CPS, TypingEngine.clampCps(Double.NaN))
    }

    @Test
    fun `整段一次输出的也排队`() {
        val (engine, recorder) = engine(cps = 10.0)
        engine.enqueue("ab")
        engine.enqueue("提示", instant = true)
        engine.advance(0.0)
        assertEquals("a", recorder.text.toString())
        engine.advance(100.0)
        assertEquals(
            listOf("start:1", "text:1:a", "text:1:b", "finish:1", "start:2", "text:2:提示", "finish:2", "idle"),
            recorder.events,
        )
    }

    @Test
    fun `空的一段也有开始和完成`() {
        val (engine, recorder) = engine()
        engine.enqueue("")
        engine.advance(0.0)
        assertEquals(listOf("start:1", "finish:1", "idle"), recorder.events)
    }

    @Test
    fun `回车换行统一成换行`() {
        val (engine, recorder) = engine(cps = 2000.0)
        engine.enqueue("a\r\nb\rc")
        engine.advance(250.0)
        assertEquals("a\nb\nc", recorder.text.toString())
    }

    @Test
    fun `拼起来的 emoji 一次出一整个`() {
        val (engine, recorder) = engine(cps = 10.0)
        engine.enqueue("👨‍👩‍👧好")
        engine.advance(0.0)
        assertEquals("👨‍👩‍👧", recorder.text.toString())
    }

    @Test
    fun `暂停时不出字 恢复后接着出`() {
        val (engine, recorder) = engine(cps = 10.0)
        engine.enqueue("abc")
        engine.advance(0.0)
        engine.pause()
        assertTrue(engine.isPaused)
        engine.advance(1000.0)
        assertEquals("a", recorder.text.toString())
        engine.resume()
        engine.advance(100.0)
        assertEquals("ab", recorder.text.toString())
    }

    @Test
    fun `暂停着也能排进新的`() {
        val (engine, recorder) = engine()
        engine.pause()
        engine.enqueue("a")
        engine.advance(100.0)
        assertTrue(recorder.events.isEmpty())
        assertEquals(1, engine.pendingCount)
    }

    @Test
    fun `需不需要定时推进 跟着队列和暂停变`() {
        val (engine, recorder) = engine(cps = 10.0)
        assertFalse(engine.wantsTicks)
        engine.enqueue("ab")
        assertTrue(engine.wantsTicks)
        engine.pause()
        assertFalse(engine.wantsTicks)
        engine.resume()
        engine.advance(0.0)
        engine.advance(100.0)
        assertFalse(engine.wantsTicks)
        assertEquals(listOf(true, false, true, false), recorder.ticks)
    }

    @Test
    fun `全部取消 已经显示的留着 每一段都通知`() {
        val (engine, recorder) = engine(cps = 10.0)
        engine.enqueue("abc")
        engine.enqueue("def")
        engine.advance(0.0)

        assertEquals(listOf(1, 2), engine.cancelAll())

        assertEquals("a", recorder.text.toString())
        assertEquals(listOf("start:1", "text:1:a", "cancel:1", "cancel:2", "idle"), recorder.events)
        assertFalse(engine.isActive)
        engine.advance(1000.0)
        assertEquals("a", recorder.text.toString())
    }

    @Test
    fun `没有东西时全部取消 什么也不发生`() {
        val (engine, recorder) = engine()
        assertEquals(emptyList(), engine.cancelAll())
        assertTrue(recorder.events.isEmpty())
    }

    @Test
    fun `只取消一段 别的照常`() {
        val (engine, recorder) = engine(cps = 10.0)
        engine.enqueue("ab")
        val second = engine.enqueue("cd")
        engine.enqueue("ef")

        assertTrue(engine.cancel(second))
        assertFalse(engine.cancel(second))
        assertFalse(engine.cancel(99))

        engine.advance(0.0)
        repeat(5) { engine.advance(100.0) }
        assertEquals("abef", recorder.text.toString())
        assertTrue("cancel:2" in recorder.events)
        assertFalse("start:2" in recorder.events)
    }

    @Test
    fun `取消正在出的那一段 下一段从头按节奏来`() {
        val (engine, recorder) = engine(cps = 10.0)
        val first = engine.enqueue("abc")
        engine.enqueue("xyz")
        engine.advance(0.0)
        engine.advance(60.0) // 攒了 0.6 个字
        engine.cancel(first)
        engine.advance(0.0)
        assertEquals("ax", recorder.text.toString())
        engine.advance(60.0)
        assertEquals("ax", recorder.text.toString(), "上一段攒的不该算到下一段头上")
    }

    @Test
    fun `接收的一方在收到字的时候取消 不会再出`() {
        val (engine, recorder) = engine(cps = 2000.0)
        recorder.onText = { _, _ -> engine.cancelAll() }
        engine.enqueue("abc")
        engine.enqueue("def")
        engine.advance(250.0)
        assertEquals("abc", recorder.text.toString())
        assertFalse("finish:1" in recorder.events)
        assertFalse(engine.isActive)
    }

    @Test
    fun `接收的一方在收到字的时候按暂停 停在那里`() {
        val (engine, recorder) = engine(cps = 10.0)
        recorder.onText = { _, text -> if (text == "a") engine.pause() }
        engine.enqueue("a")
        engine.enqueue("b")
        engine.advance(0.0)
        assertEquals("a", recorder.text.toString())
        assertFalse("start:2" in recorder.events)
        recorder.onText = null
        engine.resume()
        engine.advance(0.0)
        assertEquals("ab", recorder.text.toString())
    }

    @Test
    fun `取消以后又排进新的 编号接着往后`() {
        val (engine, recorder) = engine(cps = 2000.0)
        engine.enqueue("a")
        engine.cancelAll()
        val id = engine.enqueue("b")
        assertEquals(2, id)
        engine.advance(0.0)
        assertEquals("b", recorder.text.toString())
        assertEquals(listOf("cancel:1", "idle", "start:2", "text:2:b", "finish:2", "idle"), recorder.events)
    }
}
