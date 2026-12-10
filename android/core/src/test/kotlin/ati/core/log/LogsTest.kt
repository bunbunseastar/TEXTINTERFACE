package ati.core.log

import java.time.ZoneId
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertSame
import kotlin.test.assertTrue

private val UTC: ZoneId = ZoneId.of("UTC")

/** 把收到的日志记在内存里。 */
private class Collecting : Sink {
    val records = mutableListOf<Record>()
    var closed = 0

    override fun write(record: Record) {
        records.add(record)
    }

    override fun close() {
        closed++
    }
}

class LogsTest {

    @Test
    fun `一条日志的样子和电脑版一样`() {
        val record = Record(0L, Level.INFO, "ati.app", "启动")
        assertEquals("1970-01-01 00:00:00 INFO     ati.app | 启动", formatRecord(record, UTC))
    }

    @Test
    fun `级别占八格 长的不截`() {
        assertEquals(
            "1970-01-01 00:00:01 WARNING  ati.x | a",
            formatRecord(Record(1000L, Level.WARNING, "ati.x", "a"), UTC),
        )
        assertEquals(
            "1970-01-01 00:00:01 CRITICAL ati.x | a",
            formatRecord(Record(1000L, Level.CRITICAL, "ati.x", "a"), UTC),
        )
    }

    @Test
    fun `时间按给的时区写`() {
        val shanghai = formatRecord(Record(0L, Level.INFO, "ati", "x"), ZoneId.of("Asia/Shanghai"))
        assertTrue(shanghai.startsWith("1970-01-01 08:00:00 "), shanghai)
    }

    @Test
    fun `带着异常的 堆栈接在后面 结尾没有多余的空行`() {
        val text = formatRecord(Record(0L, Level.ERROR, "ati.x", "出错了", IllegalStateException("坏了")), UTC)
        val lines = text.split("\n")
        assertEquals("1970-01-01 00:00:00 ERROR    ati.x | 出错了", lines[0])
        assertEquals("java.lang.IllegalStateException: 坏了", lines[1])
        assertTrue(lines.size > 2, "应该有堆栈")
        assertTrue(lines.last().isNotBlank())
        assertTrue('\r' !in text)
    }

    @Test
    fun `记的日志交到去处 带着名字 级别 时间 内容`() {
        val sink = Collecting()
        val logs = Logs(clock = { 42L })
        logs.addSink(sink)
        val cause = RuntimeException("x")

        logs.logger("ati.body").warning("挪不动", cause)

        val record = sink.records.single()
        assertEquals(42L, record.timeMillis)
        assertEquals(Level.WARNING, record.level)
        assertEquals("ati.body", record.name)
        assertEquals("挪不动", record.message)
        assertSame(cause, record.error)
    }

    @Test
    fun `五个级别各有各的方法`() {
        val sink = Collecting()
        val logs = Logs().apply { level = Level.DEBUG; addSink(sink) }
        val logger = logs.logger("ati")
        logger.debug("1"); logger.info("2"); logger.warning("3"); logger.error("4"); logger.critical("5")
        assertEquals(Level.entries.toList(), sink.records.map { it.level })
        assertNull(sink.records.first().error)
    }

    @Test
    fun `默认不记 DEBUG 调低了才记`() {
        val sink = Collecting()
        val logs = Logs().apply { addSink(sink) }
        val logger = logs.logger("ati")

        logger.debug("细节")
        logger.info("正常")
        assertEquals(listOf("正常"), sink.records.map { it.message })

        logs.level = Level.DEBUG
        logger.debug("细节")
        assertEquals(listOf("正常", "细节"), sink.records.map { it.message })

        logs.level = Level.ERROR
        logger.warning("小事")
        logger.error("大事")
        assertEquals(listOf("正常", "细节", "大事"), sink.records.map { it.message })
    }

    @Test
    fun `可以有好几个去处`() {
        val first = Collecting()
        val second = Collecting()
        val logs = Logs().apply { addSink(first); addSink(second) }
        logs.logger("ati").info("x")
        assertEquals(1, first.records.size)
        assertEquals(1, second.records.size)
    }

    @Test
    fun `一个去处坏了 不影响别的去处 也不影响记日志的人`() {
        val good = Collecting()
        val logs = Logs()
        logs.addSink(Sink { throw IllegalStateException("磁盘坏了") })
        logs.addSink(good)

        logs.logger("ati").info("照样记")

        assertEquals(listOf("照样记"), good.records.map { it.message })
    }

    @Test
    fun `关掉以后去处都收到关闭 再记不出错也不再收`() {
        val sink = Collecting()
        val logs = Logs().apply { addSink(sink) }
        logs.close()
        logs.logger("ati").info("没人收")
        assertEquals(1, sink.closed)
        assertTrue(sink.records.isEmpty())
    }

    @Test
    fun `关的时候一个去处出错 别的照样关`() {
        val sink = Collecting()
        val logs = Logs()
        logs.addSink(object : Sink {
            override fun write(record: Record) = Unit
            override fun close() {
                throw IllegalStateException("关不上")
            }
        })
        logs.addSink(sink)
        logs.close()
        assertEquals(1, sink.closed)
    }
}

class SplitLogEntriesTest {

    @Test
    fun `一条一条分开 带堆栈的算一条 认得出级别和模块`() {
        val text = listOf(
            "2026-12-08 12:00:00 INFO     ati.app | 启动",
            "2026-12-08 12:00:01 ERROR    ati.agent | 出错了",
            "java.lang.IllegalStateException: 坏了",
            "\tat ati.Foo.bar(Foo.kt:1)",
            "2026-12-08 12:00:02 WARNING  ati.scheduler | 没有唤醒",
            "",
        ).joinToString("\n")
        val entries = splitLogEntries(text)
        assertEquals(3, entries.size)
        assertEquals(listOf("INFO", "ERROR", "WARNING"), entries.map { it.level })
        assertEquals(listOf("ati.app", "ati.agent", "ati.scheduler"), entries.map { it.name })
        assertEquals(3, entries[1].text.lines().size)
        assertEquals("2026-12-08 12:00:02 WARNING  ati.scheduler | 没有唤醒", entries[2].text)
    }

    @Test
    fun `开头是半条的也留着 空的就是没有`() {
        assertEquals(emptyList(), splitLogEntries("").map { it.text })
        assertEquals(emptyList(), splitLogEntries("\n\n").map { it.text })
        val entries = splitLogEntries("\tat ati.Foo.bar(Foo.kt:1)\r\n2026-12-08 12:00:00 INFO     ati.app | 启动\r\n")
        assertEquals(2, entries.size)
        assertEquals("", entries[0].level)
        assertEquals("INFO", entries[1].level)
    }
}
