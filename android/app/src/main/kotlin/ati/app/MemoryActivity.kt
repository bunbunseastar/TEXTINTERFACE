package ati.app

import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.widget.LinearLayout
import android.widget.Toast
import ati.core.memory.CATEGORIES
import ati.core.memory.DatabaseError
import ati.core.memory.KINDS
import ati.core.memory.MemoryStore
import ati.core.memory.Row
import ati.core.memory.SqlError
import ati.core.memory.doubleOrNull
import ati.core.memory.long
import ati.core.memory.string
import java.io.File
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * 「记忆」页：看她记下了什么，删掉不想让她记着的，把记忆备份到文件、从文件恢复、清空。
 *
 * 记忆库在应用自己的私有目录里。备份到文件、从文件恢复用的是系统自带的「存文件」「选文件」界面：
 * 用户亲手指了哪个文件，程序才写得到、读得到哪个，不需要「读写存储」的权限。
 * 备份文件里有双方说过的全部的话（没有加密）；密钥不在里面。
 *
 * 记忆的内容不进日志：日志里只有编号和数目。
 */
class MemoryActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }
    private val hub: MemoryHub get() = app.memory
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var content: LinearLayout
    private var worker: ExecutorService? = null

    /** 正在拷文件（备份出去或者读进来） */
    private var busy = false

    /** 上一次操作的结果，显示在「备份和恢复」下面 */
    private var report = ""
    private var reportColor = R.color.ati_ok

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, column) = settingsPage(getString(R.string.memory_title))
        content = column
        setContentView(page)
        log.info("打开了记忆页")
    }

    override fun onResume() {
        super.onResume()
        rebuild()
    }

    override fun onDestroy() {
        worker?.shutdownNow()
        // 她不在的时候，这一页是唯一开着记忆库的：走的时候关好
        if (!app.status.running && !isChangingConfigurations) hub.close()
        super.onDestroy()
    }

    // ---- 界面 ----

    private fun rebuild() {
        content.removeAllViews()
        val slot = hub.wantedSlot()
        hub.ensureOpen(slot)
        val store = hub.store
        val label = getString(if (slot == MemoryHub.SLOT_EXAMPLE) R.string.persona_example else R.string.persona_mine)

        content.addView(textLine(getString(R.string.memory_intro), 13f, R.color.ati_dim))
        content.addView(spacer(14))
        content.addView(textLine(getString(R.string.memory_whose, label), 15f, R.color.ati_text))
        content.addView(spacer(4))

        if (store == null) {
            content.addView(textLine(getString(R.string.memory_unavailable, hub.problem), 13f, R.color.ati_error))
            content.addView(spacer(18))
            addBackupSection(null)
            return
        }

        val counts: Map<String, Long>
        val memories: List<Row>
        val tasks: List<Row>
        try {
            counts = store.counts()
            memories = store.memories(MAX_LISTED)
            tasks = store.openTasks(MAX_LISTED)
        } catch (error: SqlError) {
            log.error("读记忆库时出错", error)
            content.addView(textLine(getString(R.string.memory_unavailable, getString(R.string.memory_read_failed)), 13f, R.color.ati_error))
            return
        }
        content.addView(
            textLine(
                getString(R.string.memory_counts, counts["messages"] ?: 0L, counts["memories"] ?: 0L, counts["tasks"] ?: 0L, counts["sessions"] ?: 0L),
                13f, R.color.ati_dim,
            )
        )
        val extra = ArrayList<String>()
        if ((counts["disputed"] ?: 0) > 0) extra.add(getString(R.string.memory_counts_disputed, counts["disputed"] ?: 0L))
        if ((counts["blurred"] ?: 0) > 0) extra.add(getString(R.string.memory_counts_blurred, counts["blurred"] ?: 0L))
        if (extra.isNotEmpty()) content.addView(textLine(extra.joinToString("；"), 12f, R.color.ati_dim))
        if (hub.notice.isNotEmpty()) {
            content.addView(spacer(4))
            content.addView(textLine(hub.notice, 13f, R.color.ati_warn))
        }

        addConsolidationSection()

        // 长期记忆
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.memory_section_memories), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.memory_memories_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        if (memories.isEmpty()) {
            content.addView(textLine(getString(R.string.memory_memories_empty), 13f, R.color.ati_dim))
        } else {
            // 一个框，框里自己上下滑：记得再多，这一页也不会变长
            val (box, rows) = listBox(BOX_ROWS)
            for (row in memories) {
                val id = row.long("id")
                val kind = "${CATEGORIES[row.string("category")] ?: row.string("category")} · ${KINDS[row.string("kind")] ?: row.string("kind")}"
                val marks = ArrayList<String>()
                if (row.string("status") == "disputed") marks.add(getString(R.string.memory_mark_disputed))
                if (row["blurred_at"] != null) marks.add(getString(R.string.memory_mark_blurred))
                val head = getString(R.string.memory_item_head, id, kind, day(row.doubleOrNull("created_at"))) +
                    if (marks.isEmpty()) "" else " · " + marks.joinToString(" · ")
                val text = row.string("content")
                rows.addView(
                    listRow(head, text, getString(R.string.memory_delete), { confirmDeleteMemory(id) }) {
                        showWhole(head, text) { confirmDeleteMemory(id) }
                    }
                )
            }
            content.addView(box)
            content.addView(spacer(6))
            content.addView(textLine(boxHint(memories.size), 12f, R.color.ati_dim))
        }
        if (memories.size >= MAX_LISTED) {
            content.addView(textLine(getString(R.string.memory_list_more, MAX_LISTED), 12f, R.color.ati_dim))
        }

        // 没做完的事
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.memory_section_tasks), 16f, R.color.ati_text))
        content.addView(spacer(8))
        if (tasks.isEmpty()) {
            content.addView(textLine(getString(R.string.memory_tasks_empty), 13f, R.color.ati_dim))
        } else {
            val (box, rows) = listBox(BOX_ROWS)
            for (row in tasks) {
                val id = row.long("id")
                val due = row.doubleOrNull("due_at")
                val head = getString(R.string.memory_task_head, id, day(row.doubleOrNull("created_at"))) +
                    if (due == null) "" else " · " + getString(R.string.memory_task_due, day(due))
                val text = row.string("content")
                rows.addView(
                    listRow(head, text, getString(R.string.memory_delete), { confirmDeleteTask(id) }) {
                        showWhole(head, text) { confirmDeleteTask(id) }
                    }
                )
            }
            content.addView(box)
            content.addView(spacer(6))
            content.addView(textLine(boxHint(tasks.size), 12f, R.color.ati_dim))
        }

        content.addView(spacer(22))
        addBackupSection(store)
    }

    /** 空闲时自动整理记忆：说明、现状、开关、「现在整理一次」。 */
    private fun addConsolidationSection() {
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.memory_section_consolidate), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.memory_consolidate_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        val on = app.prefs.memoryConsolidate
        val brain = app.brain
        val status = brain?.consolidationStatus()
        val lines = ArrayList<String>()
        lines.add(if (on) getString(R.string.memory_consolidate_on, status?.first ?: 0) else getString(R.string.memory_consolidate_off))
        if (app.prefs.modelChoice().isMock) lines.add(getString(R.string.memory_consolidate_mock))
        else if (brain == null) lines.add(getString(R.string.memory_consolidate_absent))
        if (status?.third == true) lines.add(getString(R.string.memory_consolidate_running))
        else if (!status?.second.isNullOrEmpty()) lines.add(getString(R.string.memory_consolidate_last, status?.second))
        content.addView(textLine(lines.joinToString("\n"), 13f, R.color.ati_text))
        content.addView(spacer(8))
        val buttons = ArrayList<android.view.View>()
        buttons.add(
            textButton(getString(if (on) R.string.memory_consolidate_turn_off else R.string.memory_consolidate_turn_on), 13f) {
                app.prefs.memoryConsolidate = !on
                log.info("用户${if (on) "关掉" else "打开"}了空闲时自动整理记忆")
                app.brain?.consolidationChanged()
                rebuild()
            }
        )
        if (brain != null && !app.prefs.modelChoice().isMock) {
            buttons.add(
                textButton(getString(R.string.memory_consolidate_now), 13f) {
                    log.info("用户点了「现在整理一次」")
                    Toast.makeText(this, brain.consolidateNow(), Toast.LENGTH_LONG).show()
                    rebuild()
                }
            )
            buttons.add(textButton(getString(R.string.memory_refresh), 13f) { rebuild() })
        }
        content.addView(buttonRow(*buttons.toTypedArray()))
    }

    private fun addBackupSection(store: MemoryStore?) {
        content.addView(textLine(getString(R.string.memory_section_backup), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.memory_backup_note), 12f, R.color.ati_dim))
        content.addView(spacer(10))
        if (busy) {
            content.addView(textLine(getString(R.string.memory_busy), 13f, R.color.ati_dim))
        } else if (store != null) {
            content.addView(
                buttonRow(
                    textButton(getString(R.string.memory_export)) { pickExportTarget() },
                    textButton(getString(R.string.memory_import)) { pickImportSource() },
                )
            )
        }
        if (report.isNotEmpty()) {
            content.addView(spacer(8))
            content.addView(textLine(report, 13f, reportColor))
        }
        if (store == null) return

        // 程序自己留的备份
        val backups = hub.database?.listBackups().orEmpty()
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.memory_section_kept), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.memory_kept_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        if (backups.isEmpty()) {
            content.addView(textLine(getString(R.string.memory_kept_empty), 13f, R.color.ati_dim))
        } else {
            val (box, rows) = listBox(BOX_ROWS)
            for (file in backups.take(MAX_BACKUPS_LISTED)) {
                val head = getString(R.string.memory_kept_item, minute(file.lastModified()), describeBackup(file.name), sizeText(file.length()))
                rows.addView(
                    if (busy) listRow(head, null, null, null)
                    else listRow(head, null, getString(R.string.memory_kept_restore), { confirmRestore(file, temporary = false) })
                )
            }
            content.addView(box)
        }

        // 清空
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.memory_section_clear), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.memory_clear_note), 12f, R.color.ati_dim))
        content.addView(spacer(10))
        if (!busy) content.addView(buttonRow(textButton(getString(R.string.memory_clear)) { confirmClear() }))
    }

    /** 框下面的一行小字：一共几条，怎么看。 */
    private fun boxHint(count: Int): String =
        if (count > BOX_ROWS) getString(R.string.memory_box_hint_more, count) else getString(R.string.memory_box_hint)

    /** 一条的全文（框里最多露三行）。 */
    private fun showWhole(head: String, text: String, onDelete: () -> Unit) {
        AlertDialog.Builder(this)
            .setTitle(head)
            .setMessage(text)
            .setPositiveButton(R.string.memory_whole_close, null)
            .setNeutralButton(R.string.memory_delete) { _, _ -> onDelete() }
            .show()
    }

    private fun day(seconds: Double?): String =
        if (seconds == null || seconds == 0.0) "?" else SimpleDateFormat("yyyy-MM-dd", Locale.ROOT).format(Date((seconds * 1000).toLong()))

    private fun minute(millis: Long): String = SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.ROOT).format(Date(millis))

    private fun sizeText(bytes: Long): String =
        if (bytes < 1024) getString(R.string.size_bytes, bytes) else getString(R.string.size_kb, bytes / 1024.0)

    /** 备份文件名里的「为什么备的」，换成人话。 */
    private fun describeBackup(name: String): String = when {
        "-auto" in name -> getString(R.string.memory_kept_auto)
        "-before-restore" in name -> getString(R.string.memory_kept_before_restore)
        "-before-clear" in name -> getString(R.string.memory_kept_before_clear)
        "-before-v" in name -> getString(R.string.memory_kept_before_upgrade)
        else -> getString(R.string.memory_kept_other)
    }

    private fun say(text: String, color: Int = R.color.ati_ok) {
        report = text
        reportColor = color
    }

    // ---- 删除 ----

    private fun confirmDeleteMemory(id: Long) {
        AlertDialog.Builder(this)
            .setMessage(getString(R.string.memory_delete_confirm, id))
            .setPositiveButton(R.string.memory_delete_yes) { _, _ ->
                try {
                    if (hub.store?.deleteMemory(id) == true) log.info("用户删除了记忆 #$id")
                } catch (error: SqlError) {
                    log.error("删除记忆 #$id 时出错", error)
                    Toast.makeText(this, R.string.memory_read_failed, Toast.LENGTH_LONG).show()
                }
                rebuild()
            }
            .setNegativeButton(R.string.memory_no, null)
            .show()
    }

    private fun confirmDeleteTask(id: Long) {
        AlertDialog.Builder(this)
            .setMessage(getString(R.string.memory_task_delete_confirm, id))
            .setPositiveButton(R.string.memory_delete_yes) { _, _ ->
                try {
                    if (hub.store?.deleteTask(id) == true) log.info("用户删除了事项 #$id")
                } catch (error: SqlError) {
                    log.error("删除事项 #$id 时出错", error)
                    Toast.makeText(this, R.string.memory_read_failed, Toast.LENGTH_LONG).show()
                }
                rebuild()
            }
            .setNegativeButton(R.string.memory_no, null)
            .show()
    }

    // ---- 备份到文件 ----

    private fun pickExportTarget() {
        val name = "ATI-记忆-${SimpleDateFormat("yyyyMMdd-HHmm", Locale.ROOT).format(Date())}.sqlite3"
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
            .addCategory(Intent.CATEGORY_OPENABLE)
            .setType("application/octet-stream")
            .putExtra(Intent.EXTRA_TITLE, name)
        launch(intent, REQUEST_EXPORT)
    }

    private fun pickImportSource() {
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
        launch(intent, REQUEST_IMPORT)
    }

    private fun launch(intent: Intent, request: Int) {
        try {
            startActivityForResult(intent, request)
        } catch (error: ActivityNotFoundException) {
            log.warning("系统的选文件界面打不开", error)
            Toast.makeText(this, R.string.persona_picker_missing, Toast.LENGTH_LONG).show()
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val uri = data?.data
        if (resultCode != RESULT_OK || uri == null) return
        when (requestCode) {
            REQUEST_EXPORT -> export(uri)
            REQUEST_IMPORT -> import(uri)
        }
    }

    private fun pool(): ExecutorService =
        worker ?: Executors.newSingleThreadExecutor { task -> Thread(task, "ati-memory-files") }.also { worker = it }

    /** 先在自己的目录里拷出完整的一份（很快），再慢慢写到用户指的地方（可能在网盘上，放到后台线程）。 */
    private fun export(target: Uri) {
        val database = hub.database ?: return
        val staged = File(cacheDir, "memory-export.sqlite3")
        try {
            database.copyOut(staged)
        } catch (error: SqlError) {
            log.error("备份记忆到文件：拷不出来", error)
            say(getString(R.string.memory_export_failed), R.color.ati_error)
            rebuild()
            return
        }
        busy = true
        rebuild()
        val resolver = contentResolver
        pool().execute {
            val ok = try {
                resolver.openOutputStream(target, "wt")?.use { out -> staged.inputStream().use { it.copyTo(out) } } != null
            } catch (_: IOException) {
                false
            } catch (_: SecurityException) {
                false
            }
            val size = staged.length()
            staged.delete()
            handler.post {
                if (isDestroyed) return@post
                busy = false
                if (ok) {
                    log.info("用户把记忆备份到了文件（$size 字节）")
                    say(getString(R.string.memory_export_done, sizeText(size)))
                } else {
                    log.warning("备份记忆到文件：写不进用户选的地方")
                    say(getString(R.string.memory_export_failed), R.color.ati_error)
                }
                rebuild()
            }
        }
    }

    // ---- 从文件恢复 ----

    /** 先把用户挑的文件拷到自己的目录里（后台线程），检查过是不是记忆的备份，再问用户要不要换。 */
    private fun import(source: Uri) {
        busy = true
        rebuild()
        val resolver = contentResolver
        val staged = File(cacheDir, "memory-import.sqlite3")
        pool().execute {
            val problem: Int? = try {
                val copied = resolver.openInputStream(source)?.use { input ->
                    staged.outputStream().use { out ->
                        val chunk = ByteArray(64 * 1024)
                        var total = 0L
                        while (true) {
                            val count = input.read(chunk)
                            if (count < 0) break
                            total += count
                            if (total > MAX_IMPORT_BYTES) break
                            out.write(chunk, 0, count)
                        }
                        total
                    }
                }
                when {
                    copied == null -> R.string.memory_import_unreadable
                    copied > MAX_IMPORT_BYTES -> R.string.memory_import_too_big
                    else -> null
                }
            } catch (_: IOException) {
                R.string.memory_import_unreadable
            } catch (_: SecurityException) {
                R.string.memory_import_unreadable
            }
            handler.post {
                if (isDestroyed) {
                    staged.delete()
                    return@post
                }
                busy = false
                if (problem != null) {
                    staged.delete()
                    say(getString(problem), R.color.ati_error)
                    rebuild()
                } else {
                    rebuild()
                    confirmRestore(staged, temporary = true)
                }
            }
        }
    }

    /** [temporary]：这个文件是刚从用户挑的地方拷进来的临时文件，用完删掉。 */
    private fun confirmRestore(file: File, temporary: Boolean) {
        val database = hub.database ?: return
        try {
            database.checkBackup(file)
        } catch (error: DatabaseError) {
            // 说明里的文件名是临时文件的名字，对用户没有意义：只留原因
            val reason = (error.message ?: "").substringAfter(file.name).trim()
            log.warning("用户选的文件不能用来恢复记忆")
            if (temporary) cleanUp(file)
            say(getString(R.string.memory_import_rejected, reason), R.color.ati_error)
            rebuild()
            return
        }
        AlertDialog.Builder(this)
            .setMessage(R.string.memory_restore_confirm)
            .setPositiveButton(R.string.memory_restore_yes) { _, _ -> restore(file, temporary) }
            .setNegativeButton(R.string.memory_no) { _, _ -> if (temporary) cleanUp(file) }
            .setOnCancelListener { if (temporary) cleanUp(file) }
            .show()
    }

    private fun restore(file: File, temporary: Boolean) {
        val database = hub.database ?: return
        try {
            val safety = database.restore(file)
            hub.afterReplaced(restored = true)
            log.info("用户从备份恢复了记忆（恢复之前的留在 ${safety.name}）")
            say(getString(R.string.memory_restore_done))
            app.brain?.memoryReplaced(cleared = false)
        } catch (error: DatabaseError) {
            say(getString(R.string.memory_import_rejected, error.message ?: ""), R.color.ati_error)
        } catch (error: SqlError) {
            log.error("恢复记忆时出错", error)
            say(getString(R.string.memory_restore_failed), R.color.ati_error)
        }
        if (temporary) cleanUp(file)
        rebuild()
    }

    private fun cleanUp(file: File) {
        file.delete()
        for (extra in listOf("-journal", "-wal", "-shm")) File(file.path + extra).delete()
    }

    // ---- 清空 ----

    private fun confirmClear() {
        AlertDialog.Builder(this)
            .setMessage(R.string.memory_clear_confirm)
            .setPositiveButton(R.string.memory_clear_yes) { _, _ ->
                val database = hub.database ?: return@setPositiveButton
                try {
                    val kept = database.clear()
                    hub.afterReplaced(restored = false)
                    log.info("用户清空了记忆（清空之前的留在 ${kept.name}）")
                    say(getString(R.string.memory_clear_done))
                    app.brain?.memoryReplaced(cleared = true)
                } catch (error: SqlError) {
                    log.error("清空记忆时出错", error)
                    say(getString(R.string.memory_restore_failed), R.color.ati_error)
                }
                rebuild()
            }
            .setNegativeButton(R.string.memory_no, null)
            .show()
    }

    private companion object {
        const val REQUEST_EXPORT = 1
        const val REQUEST_IMPORT = 2

        /** 页面上最多列多少条（和电脑版一样） */
        const val MAX_LISTED = 500
        const val MAX_BACKUPS_LISTED = 12

        /** 每个框一次露出几条（再多的在框里滑） */
        const val BOX_ROWS = 4

        /** 拿来恢复的文件最大多大 */
        const val MAX_IMPORT_BYTES = 256L * 1024 * 1024
    }
}
