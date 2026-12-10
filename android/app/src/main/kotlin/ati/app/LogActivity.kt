package ati.app

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.widget.LinearLayout
import android.widget.Toast
import ati.core.log.LogEntry
import ati.core.log.splitLogEntries
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 「日志」页：直接在手机上翻看日志，不用整份复制出去。
 *
 * 一页一页地看（最新的在最上面），可以只看和「自己醒来」有关的，或者只看警告和错误；
 * 「复制这一页」只复制眼前这一页，不会超过手机剪贴板的上限；「存成文件」把全部日志存到用户挑的地方。
 * 日志本身不记谁说了什么（只有字数），不记密钥和人设的内容。
 */
class LogActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var content: LinearLayout

    /** 读出来的日志，从旧到新。 */
    private var entries: List<LogEntry> = emptyList()
    private var filter = FILTER_ALL

    /** 现在看的是第几页；0 是最新的一页。 */
    private var page = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (view, column) = settingsPage(getString(R.string.log_title))
        content = column
        setContentView(view)
        log.info("打开了日志页")
        reload()
    }

    private fun reload() {
        entries = splitLogEntries(app.logFile.tail(VIEW_MAX_CHARS))
        page = 0
        rebuild()
    }

    private fun filtered(): List<LogEntry> = when (filter) {
        FILTER_WAKES -> entries.filter { it.name == "ati.scheduler" }
        FILTER_PROBLEMS -> entries.filter { it.level == "WARNING" || it.level == "ERROR" || it.level == "CRITICAL" }
        else -> entries
    }

    private fun rebuild() {
        content.removeAllViews()
        content.addView(textLine(getString(R.string.log_note), 12f, R.color.ati_dim))
        content.addView(spacer(12))
        content.addView(
            buttonRow(
                textButton(getString(R.string.log_refresh)) { reload() },
                textButton(getString(R.string.log_save)) { pickSaveTarget() },
            )
        )

        content.addView(spacer(14))
        content.addView(
            buttonGrid(
                3,
                listOf(
                    filterButton(FILTER_ALL, R.string.log_filter_all),
                    filterButton(FILTER_WAKES, R.string.log_filter_wakes),
                    filterButton(FILTER_PROBLEMS, R.string.log_filter_problems),
                ),
            )
        )

        val shown = filtered()
        content.addView(spacer(12))
        if (shown.isEmpty()) {
            content.addView(
                textLine(getString(if (entries.isEmpty()) R.string.log_empty else R.string.log_filter_empty), 13f, R.color.ati_dim)
            )
            return
        }
        val pages = (shown.size + PAGE_SIZE - 1) / PAGE_SIZE
        page = page.coerceIn(0, pages - 1)
        // 从新到旧数：这一页是第 first 到第 last 条
        val first = page * PAGE_SIZE
        val last = minOf(shown.size, first + PAGE_SIZE)
        val slice = shown.subList(shown.size - last, shown.size - first).reversed()
        val text = slice.joinToString("\n") { it.text }

        content.addView(textLine(getString(R.string.log_count, shown.size, first + 1, last), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        content.addView(pager(pages))
        content.addView(spacer(8))
        content.addView(buttonRow(textButton(getString(R.string.log_copy_page)) { copy(text) }))
        content.addView(spacer(12))
        // 一条一个小块：可以长按选其中一段；警告和错误用别的颜色
        for (entry in slice) {
            val color = when (entry.level) {
                "ERROR", "CRITICAL" -> R.color.ati_error
                "WARNING" -> R.color.ati_warn
                else -> R.color.ati_text
            }
            content.addView(textLine(entry.text, 11f, color).apply { setTextIsSelectable(true) })
        }
        if (pages > 1) {
            content.addView(spacer(12))
            content.addView(pager(pages))
        }
    }

    private fun filterButton(which: Int, label: Int): View =
        textButton((if (filter == which) "● " else "") + getString(label), 13f) {
            if (filter != which) {
                filter = which
                page = 0
                rebuild()
            }
        }

    private fun pager(pages: Int): View {
        val buttons = ArrayList<View>()
        if (page > 0) buttons.add(textButton(getString(R.string.log_newer), 13f) { page--; rebuild() })
        if (page < pages - 1) buttons.add(textButton(getString(R.string.log_older), 13f) { page++; rebuild() })
        return if (buttons.isEmpty()) spacer(0) else buttonRow(*buttons.toTypedArray())
    }

    private fun copy(text: String) {
        val clipboard = getSystemService(ClipboardManager::class.java)
        clipboard.setPrimaryClip(ClipData.newPlainText(getString(R.string.log_clip_label), text))
        Toast.makeText(this, getString(R.string.log_copied, text.length), Toast.LENGTH_SHORT).show()
        log.info("用户复制了一页日志（${text.length} 字）")
    }

    // ---- 存成文件 ----

    private fun pickSaveTarget() {
        val name = "ATI-日志-${SimpleDateFormat("yyyyMMdd-HHmm", Locale.ROOT).format(Date())}.txt"
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
            .addCategory(Intent.CATEGORY_OPENABLE)
            .setType("text/plain")
            .putExtra(Intent.EXTRA_TITLE, name)
        try {
            startActivityForResult(intent, REQUEST_SAVE)
        } catch (error: ActivityNotFoundException) {
            log.warning("系统的选文件界面打不开", error)
            Toast.makeText(this, R.string.persona_picker_missing, Toast.LENGTH_LONG).show()
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val uri = data?.data
        if (requestCode != REQUEST_SAVE || resultCode != RESULT_OK || uri == null) return
        save(uri)
    }

    /** 写文件可能要等（目标可能在网盘上），放到后台线程里做。 */
    private fun save(uri: Uri) {
        val resolver = contentResolver
        val sink = app.logFile
        Thread({
            val result = try {
                val bytes = sink.tail(Int.MAX_VALUE).toByteArray(Charsets.UTF_8)
                val stream = resolver.openOutputStream(uri, "wt") ?: throw IOException("打不开要写的文件")
                stream.use { it.write(bytes) }
                bytes.size
            } catch (_: IOException) {
                -1
            } catch (_: SecurityException) {
                -1
            }
            handler.post {
                if (isDestroyed) return@post
                if (result >= 0) {
                    log.info("用户把日志存成了文件（$result 字节）")
                    Toast.makeText(this, getString(R.string.log_saved, result / 1024.0), Toast.LENGTH_LONG).show()
                } else {
                    log.warning("日志没有存成文件")
                    Toast.makeText(this, R.string.log_save_failed, Toast.LENGTH_LONG).show()
                }
            }
        }, "ati-log-save").start()
    }

    private companion object {
        const val FILTER_ALL = 0
        const val FILTER_WAKES = 1
        const val FILTER_PROBLEMS = 2

        /** 一页多少条 */
        const val PAGE_SIZE = 120

        /** 这一页最多读最近这么多字的日志来翻（更早的可以「存成文件」再看） */
        const val VIEW_MAX_CHARS = 1_500_000

        const val REQUEST_SAVE = 1
    }
}
