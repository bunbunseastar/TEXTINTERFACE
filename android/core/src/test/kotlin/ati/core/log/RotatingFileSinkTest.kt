package ati.core.log

import java.io.File
import java.nio.file.Files
import java.time.ZoneId
import kotlin.test.AfterTest
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class RotatingFileSinkTest {

    private val utc: ZoneId = ZoneId.of("UTC")
    private lateinit var dir: File

    @BeforeTest
    fun setUp() {
        dir = Files.createTempDirectory("ati-log-test").toFile()
    }

    @AfterTest
    fun tearDown() {
        dir.deleteRecursively()
    }

    private fun record(message: String) = Record(0L, Level.INFO, "ati.t", message)

    /** 一条 [record] 写进文件占的字节数（含换行）。 */
    private fun sizeOf(message: String): Int =
        (formatRecord(record(message), utc) + "\n").toByteArray(Charsets.UTF_8).size

    private fun sink(maxBytes: Long = 1_000_000, backups: Int = 3, name: String = "ati.log") =
        RotatingFileSink(File(dir, name), maxBytes, backups, utc)

    @Test
    fun `写进文件 一条一行 中文是 UTF-8`() {
        val sink = sink()
        sink.write(record("她醒了"))
        sink.write(record("second"))
        val text = File(dir, "ati.log").readText(Charsets.UTF_8)
        assertEquals(
            "1970-01-01 00:00:00 INFO     ati.t | 她醒了\n1970-01-01 00:00:00 INFO     ati.t | second\n",
            text,
        )
        assertEquals(0, sink.failures)
    }

    @Test
    fun `文件夹不存在就自己建`() {
        val file = File(dir, "a/b/ati.log")
        RotatingFileSink(file, zone = utc).write(record("x"))
        assertTrue(file.isFile)
    }

    @Test
    fun `接着已有的文件往后写 不清掉以前的`() {
        File(dir, "ati.log").writeText("以前的\n", Charsets.UTF_8)
        sink().write(record("新的"))
        val lines = File(dir, "ati.log").readLines(Charsets.UTF_8)
        assertEquals("以前的", lines[0])
        assertTrue(lines[1].endsWith("| 新的"))
    }

    @Test
    fun `快超过上限时换一个新文件 旧的改名成点一`() {
        val one = sizeOf("aaaa")
        val sink = sink(maxBytes = one * 2L)
        sink.write(record("aaaa"))
        sink.write(record("bbbb"))
        assertFalse(File(dir, "ati.log.1").exists(), "刚好装满，还不该换")

        sink.write(record("cccc"))

        assertTrue(File(dir, "ati.log.1").readText().contains("| aaaa"))
        assertTrue(File(dir, "ati.log.1").readText().contains("| bbbb"))
        assertEquals("1970-01-01 00:00:00 INFO     ati.t | cccc\n", File(dir, "ati.log").readText())
    }

    @Test
    fun `旧文件最多留指定的个数 再旧的删掉`() {
        val one = sizeOf("m00")
        val sink = sink(maxBytes = one.toLong(), backups = 2)
        for (index in 0 until 6) sink.write(record("m%02d".format(index)))

        assertTrue(File(dir, "ati.log").readText().contains("| m05"))
        assertTrue(File(dir, "ati.log.1").readText().contains("| m04"))
        assertTrue(File(dir, "ati.log.2").readText().contains("| m03"))
        assertFalse(File(dir, "ati.log.3").exists())
        assertEquals(3, dir.listFiles()!!.size)
    }

    @Test
    fun `不留旧文件时 满了就清空重来`() {
        val one = sizeOf("m00")
        val sink = sink(maxBytes = one.toLong(), backups = 0)
        sink.write(record("m00"))
        sink.write(record("m01"))
        assertEquals("1970-01-01 00:00:00 INFO     ati.t | m01\n", File(dir, "ati.log").readText())
        assertEquals(1, dir.listFiles()!!.size)
    }

    @Test
    fun `一条比上限还长的也写得进去`() {
        val sink = sink(maxBytes = 10)
        sink.write(record("这一条本身就超过上限了"))
        assertTrue(File(dir, "ati.log").readText().contains("这一条本身就超过上限了"))
        assertEquals(0, sink.failures)
    }

    @Test
    fun `占的地方有上限`() {
        val sink = sink(maxBytes = 2_000, backups = 2)
        repeat(500) { sink.write(record("第 $it 条，凑一点长度凑一点长度")) }
        val total = dir.listFiles()!!.sumOf { it.length() }
        assertTrue(total <= 2_000L * 3, "一共 $total 字节")
    }

    @Test
    fun `写不进去不抛错 只记一次失败`() {
        // 日志要放的「文件夹」其实是一个文件，就建不出来、写不进去了
        File(dir, "blocker").writeText("x")
        val sink = sink(name = "blocker/ati.log")
        sink.write(record("x"))
        sink.write(record("y"))
        assertEquals(2, sink.failures)
    }

    @Test
    fun `tail 没有日志时是空的`() {
        assertEquals("", sink().tail(1000))
    }

    @Test
    fun `tail 给的字数够 就是全部`() {
        val sink = sink()
        sink.write(record("一"))
        sink.write(record("二"))
        assertEquals(File(dir, "ati.log").readText(), sink.tail(10_000))
    }

    @Test
    fun `tail 字数不够时只要最新的 并且从整行开始`() {
        val sink = sink()
        for (index in 0 until 10) sink.write(record("第${index}条"))
        val oneLine = formatRecord(record("第0条"), utc).length + 1

        val text = sink.tail(oneLine * 2 + 5)

        val lines = text.trimEnd('\n').split("\n")
        assertEquals(listOf("第8条", "第9条"), lines.map { it.substringAfter("| ") })
        assertTrue(text.startsWith("1970-01-01"), "不该从半行开始：$text")
    }

    @Test
    fun `tail 刚好卡在行首时一行也不多丢`() {
        val sink = sink()
        for (index in 0 until 5) sink.write(record("第${index}条"))
        val oneLine = formatRecord(record("第0条"), utc).length + 1
        val lines = sink.tail(oneLine * 3).trimEnd('\n').split("\n")
        assertEquals(listOf("第2条", "第3条", "第4条"), lines.map { it.substringAfter("| ") })
    }

    @Test
    fun `tail 会接上旧文件 顺序从旧到新`() {
        val one = sizeOf("m00")
        val sink = sink(maxBytes = one * 2L, backups = 3)
        for (index in 0 until 7) sink.write(record("m%02d".format(index)))

        val messages = sink.tail(100_000).trimEnd('\n').split("\n").map { it.substringAfter("| ") }

        assertEquals(listOf("m00", "m01", "m02", "m03", "m04", "m05", "m06"), messages)
    }

    @Test
    fun `tail 要零个字或负数 就是空的`() {
        val sink = sink()
        sink.write(record("x"))
        assertEquals("", sink.tail(0))
        assertEquals("", sink.tail(-5))
    }

    @Test
    fun `几个线程一起写 一条也不丢 也不串行`() {
        val sink = sink()
        val threads = (0 until 8).map { thread ->
            Thread { repeat(50) { sink.write(record("t$thread-$it")) } }
        }
        threads.forEach(Thread::start)
        threads.forEach(Thread::join)

        val lines = File(dir, "ati.log").readLines()
        assertEquals(400, lines.size)
        assertTrue(lines.all { it.startsWith("1970-01-01 00:00:00 INFO     ati.t | t") })
        assertEquals(400, lines.toSet().size)
    }

    @Test
    fun `接到 Logs 上能用`() {
        val sink = sink()
        val logs = Logs(clock = { 0L }).apply { addSink(sink) }
        logs.logger("ati.app").info("启动")
        assertTrue(sink.tail(1000).endsWith("ati.app | 启动\n"))
    }
}
