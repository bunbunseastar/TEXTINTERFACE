package ati.core.log

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertSame
import kotlin.test.assertTrue

class CrashLoggerTest {

    private class Collecting : Sink {
        val records = mutableListOf<Record>()
        override fun write(record: Record) {
            records.add(record)
        }
    }

    @Test
    fun `没接住的异常记成 CRITICAL 带着线程名和异常`() {
        val sink = Collecting()
        val logs = Logs().apply { addSink(sink) }
        val error = IllegalStateException("坏了")

        CrashLogger(logs.logger("ati.crash"), previous = null)
            .uncaughtException(Thread(null, null, "打字线程"), error)

        val record = sink.records.single()
        assertEquals(Level.CRITICAL, record.level)
        assertEquals("ati.crash", record.name)
        assertTrue("打字线程" in record.message)
        assertSame(error, record.error)
    }

    @Test
    fun `记完以后照原样交给原来的处理办法 不拦着崩溃`() {
        val logs = Logs().apply { addSink(Collecting()) }
        val seen = mutableListOf<Throwable>()
        val previous = Thread.UncaughtExceptionHandler { _, e -> seen.add(e) }
        val error = RuntimeException("x")

        CrashLogger(logs.logger("ati.crash"), previous).uncaughtException(Thread.currentThread(), error)

        assertEquals(listOf<Throwable>(error), seen)
    }

    @Test
    fun `日志坏了也要把异常交出去`() {
        val logs = Logs()
        logs.addSink(Sink { throw IllegalStateException("写不了") })
        var handed = false
        val previous = Thread.UncaughtExceptionHandler { _, _ -> handed = true }

        CrashLogger(logs.logger("ati.crash"), previous).uncaughtException(Thread.currentThread(), RuntimeException())

        assertTrue(handed)
    }

    @Test
    fun `装上以后 别的线程里没接住的异常会被记下来 装两次不会记两遍`() {
        val sink = Collecting()
        val logs = Logs().apply { addSink(sink) }
        val before = Thread.getDefaultUncaughtExceptionHandler()
        // 先把原来的换成什么都不做的，免得测试输出里打出一大段堆栈
        Thread.setDefaultUncaughtExceptionHandler { _, _ -> }
        try {
            installCrashLogging(logs.logger("ati.crash"))
            installCrashLogging(logs.logger("ati.crash"))

            val thread = Thread({ throw IllegalArgumentException("线程里坏了") }, "后台线程")
            thread.start()
            thread.join()

            val record = sink.records.single()
            assertTrue("后台线程" in record.message)
            assertEquals("线程里坏了", record.error?.message)
        } finally {
            Thread.setDefaultUncaughtExceptionHandler(before)
        }
    }
}
