package ati.core.log

import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.time.ZoneId

/**
 * 把日志写进一个会「轮转」的文件（UTF-8）。
 *
 * 文件快超过 [maxBytes] 时，把它改名成 `.1`，原来的 `.1` 变 `.2`……最多留 [backups] 个旧的，
 * 再旧的删掉。所以日志占的地方有上限：大约 maxBytes × (backups + 1)。
 *
 * 写不进去（磁盘满了、目录没了）时不抛错，只把 [failures] 加一。
 */
class RotatingFileSink(
    val file: File,
    private val maxBytes: Long = 1_000_000,
    private val backups: Int = 3,
    private val zone: ZoneId = ZoneId.systemDefault(),
) : Sink {

    private val lock = Any()

    /** 没写成功的次数。 */
    @Volatile
    var failures: Int = 0
        private set

    override fun write(record: Record) {
        val bytes = (formatRecord(record, zone) + "\n").toByteArray(Charsets.UTF_8)
        synchronized(lock) {
            try {
                file.parentFile?.mkdirs()
                val size = file.length()
                if (size > 0 && size + bytes.size > maxBytes) rotate()
                FileOutputStream(file, true).use { it.write(bytes) }
            } catch (_: IOException) {
                failures++
            } catch (_: SecurityException) {
                failures++
            }
        }
    }

    private fun backup(index: Int): File = File(file.path + "." + index)

    private fun rotate() {
        if (backups <= 0) {
            file.delete()
            return
        }
        backup(backups).delete()
        for (index in backups - 1 downTo 1) {
            val from = backup(index)
            if (from.exists()) from.renameTo(backup(index + 1))
        }
        file.renameTo(backup(1))
    }

    /**
     * 最近的日志，最多 [maxChars] 个字，从旧到新。
     * 超出的部分从前面截掉，并且从一整行的开头开始，不留半行。
     */
    fun tail(maxChars: Int): String {
        if (maxChars <= 0) return ""
        val all = synchronized(lock) {
            val parts = ArrayDeque<String>()
            var have = 0
            // 从新到旧读，够了就停
            val newestFirst = listOf(file) + (1..maxOf(backups, 0)).map(::backup)
            for (each in newestFirst) {
                if (have >= maxChars) break
                val text = try {
                    if (each.isFile) each.readText(Charsets.UTF_8) else ""
                } catch (_: IOException) {
                    ""
                }
                parts.addFirst(text)
                have += text.length
            }
            parts.joinToString("")
        }
        if (all.length <= maxChars) return all
        val start = all.length - maxChars
        if (all[start - 1] == '\n') return all.substring(start)
        val lineEnd = all.indexOf('\n', start)
        return if (lineEnd >= 0 && lineEnd + 1 < all.length) all.substring(lineEnd + 1) else all.substring(start)
    }
}
