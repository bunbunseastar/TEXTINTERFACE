package ati.core.log

import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.concurrent.CopyOnWriteArrayList

/*
 * 日志。
 *
 * 各个模块通过 logs.logger("ati.<模块>") 记日志；日志交给一个或几个「去处」（Sink）：
 * 写进轮转的文件、打到安卓的系统日志……
 *
 * 规矩（和电脑版一样）：
 * - 不得把 API Key 等机密写进日志。
 * - 记日志这件事本身出了错，不能把程序带崩。
 */

enum class Level { DEBUG, INFO, WARNING, ERROR, CRITICAL }

data class Record(
    val timeMillis: Long,
    val level: Level,
    val name: String,
    val message: String,
    val error: Throwable? = null,
)

/** 日志的一个去处。 */
fun interface Sink {
    fun write(record: Record)

    fun close() {}
}

class Logs(private val clock: () -> Long = System::currentTimeMillis) {

    /** 低于这个级别的不记。 */
    @Volatile
    var level: Level = Level.INFO

    private val sinks = CopyOnWriteArrayList<Sink>()

    fun addSink(sink: Sink) {
        sinks.add(sink)
    }

    fun logger(name: String): Logger = Logger(this, name)

    /** 关掉并移除所有去处。之后再记日志不会出错，只是没有地方去。 */
    fun close() {
        for (sink in sinks) {
            try {
                sink.close()
            } catch (_: Exception) {
                // 关日志失败不应该影响退出
            }
        }
        sinks.clear()
    }

    internal fun emit(level: Level, name: String, message: String, error: Throwable?) {
        if (level < this.level) return
        val record = Record(clock(), level, name, message, error)
        for (sink in sinks) {
            try {
                sink.write(record)
            } catch (_: Exception) {
                // 一个去处坏了，不影响别的去处，也不影响调用的人
            }
        }
    }
}

class Logger internal constructor(private val logs: Logs, val name: String) {
    fun debug(message: String, error: Throwable? = null) = logs.emit(Level.DEBUG, name, message, error)
    fun info(message: String, error: Throwable? = null) = logs.emit(Level.INFO, name, message, error)
    fun warning(message: String, error: Throwable? = null) = logs.emit(Level.WARNING, name, message, error)
    fun error(message: String, error: Throwable? = null) = logs.emit(Level.ERROR, name, message, error)
    fun critical(message: String, error: Throwable? = null) = logs.emit(Level.CRITICAL, name, message, error)
}

private val STAMP: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss")

/**
 * 一条日志写成文字的样子，和电脑版同一个格式：
 * `2026-12-08 12:00:00 INFO     ati.app | 内容`。
 * 带着异常的，异常的堆栈接在后面的行里。结尾不带换行。
 */
fun formatRecord(record: Record, zone: ZoneId = ZoneId.systemDefault()): String {
    val time = STAMP.format(Instant.ofEpochMilli(record.timeMillis).atZone(zone))
    val head = "$time ${record.level.name.padEnd(8)} ${record.name} | ${record.message}"
    val error = record.error ?: return head
    val trace = error.stackTraceToString().replace("\r\n", "\n").trimEnd()
    return head + "\n" + trace
}

/** 日志文件里的一条：原文（带着异常堆栈的会有好几行）、级别、是哪个模块记的。 */
class LogEntry(val text: String, val level: String, val name: String)

private val ENTRY_HEAD = Regex("""^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} (\w+)\s+(\S+) \| """)

/**
 * 把日志文件的文字按条分开，从旧到新。不是以时间开头的行（异常的堆栈）算在上一条里。
 * 开头如果是半条（没有头），单独算一条，级别和模块是空的。
 */
fun splitLogEntries(text: String): List<LogEntry> {
    val entries = ArrayList<LogEntry>()
    var lines = ArrayList<String>()
    var level = ""
    var name = ""
    fun flush() {
        if (lines.isNotEmpty()) entries.add(LogEntry(lines.joinToString("\n"), level, name))
        lines = ArrayList()
    }
    for (line in text.replace("\r\n", "\n").split('\n')) {
        val head = ENTRY_HEAD.find(line)
        if (head != null) {
            flush()
            level = head.groupValues[1]
            name = head.groupValues[2]
            lines.add(line)
        } else if (lines.isNotEmpty()) {
            lines.add(line)
        } else if (line.isNotBlank()) {
            level = ""
            name = ""
            lines.add(line)
        }
    }
    // 结尾的空行不算
    while (lines.isNotEmpty() && lines.last().isBlank()) lines.removeAt(lines.size - 1)
    flush()
    return entries
}
