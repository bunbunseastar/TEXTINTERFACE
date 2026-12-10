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
import ati.core.persona.EXAMPLE_ID
import ati.core.persona.IDENTITY_FILE
import ati.core.persona.LORE_FILE
import ati.core.persona.OPTIONAL_FILES
import ati.core.persona.PERSONA_FILE
import ati.core.persona.PERSONA_FILES
import ati.core.persona.PersonaError
import ati.core.persona.Rejected
import ati.core.persona.loadExampleCharacter
import ati.core.persona.parseLore
import ati.core.persona.sortPersonaFiles
import java.io.IOException
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * 「人设」页：看现在用的是哪份人设，把自己写的人设文件导进来，或者直接在手机上写、改。
 *
 * 人设文件和电脑版的是同一种。导入用的是系统自带的「选文件」界面：
 * 用户亲手挑了哪几个文件，程序才读得到哪几个，不需要「读取存储」的权限。
 * 导进来的文件原样存在应用私有目录里；除了用户自己在编辑页（[PersonaEditActivity]）里改，程序不动它。内容不进日志。
 */
class PersonaActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var content: LinearLayout
    private var worker: ExecutorService? = null
    private var importing = false

    /** 上一次导入的结果：收下了哪些、没收哪些。 */
    private var reportAccepted: List<String> = emptyList()
    private var reportRejected: List<Rejected> = emptyList()
    private var reportShown = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, column) = settingsPage(getString(R.string.persona_title))
        content = column
        setContentView(page)
        rebuild()
        log.info("打开了人设页")
    }

    override fun onDestroy() {
        worker?.shutdownNow()
        super.onDestroy()
    }

    // ---- 界面 ----

    private fun rebuild() {
        content.removeAllViews()
        val prefs = app.prefs
        val store = app.personas
        val usingMine = prefs.persona == PersonaStore.MINE
        val persona = loadPersona(app)

        content.addView(textLine(getString(R.string.persona_intro), 13f, R.color.ati_dim))
        content.addView(spacer(18))

        // 现在用的
        val label = if (persona.isExample) getString(R.string.persona_example) else getString(R.string.persona_mine)
        val name = persona.name
        val current = if (name != null) getString(R.string.persona_current_named, label, name) else getString(R.string.persona_current, label)
        content.addView(textLine(current, 15f, R.color.ati_text))
        if (persona.problem != null) {
            content.addView(spacer(4))
            content.addView(textLine(getString(R.string.persona_fallback, persona.problem), 13f, R.color.ati_warn))
        }
        content.addView(spacer(22))

        // 我导入的
        content.addView(textLine(getString(R.string.persona_section_mine), 16f, R.color.ati_text))
        content.addView(spacer(8))
        val files = store.files()
        var mineUsable = false
        if (files.isEmpty()) {
            content.addView(textLine(getString(R.string.persona_mine_empty), 13f, R.color.ati_dim))
        } else {
            for ((file, size) in files) {
                content.addView(textLine(getString(R.string.persona_file_line, file, describeFile(file), sizeText(size)), 13f, R.color.ati_text))
            }
            content.addView(spacer(6))
            try {
                val mine = store.load()
                if (mine.identity.isNullOrBlank()) {
                    content.addView(textLine(getString(R.string.persona_no_identity), 13f, R.color.ati_warn))
                } else {
                    mineUsable = true
                    val naming = mine.naming(getString(R.string.persona_unnamed))
                    val lore = parseLore(mine.lore).size
                    content.addView(
                        textLine(getString(R.string.persona_summary, naming.name, naming.userName, naming.pronoun, lore), 13f, R.color.ati_dim)
                    )
                    val unused = mine.persona?.unused.orEmpty()
                    if (unused.isNotEmpty()) {
                        content.addView(spacer(4))
                        content.addView(textLine(getString(R.string.persona_unused, unused.joinToString("、")), 12f, R.color.ati_dim))
                    }
                }
            } catch (error: PersonaError) {
                content.addView(textLine(getString(R.string.persona_broken, error.message), 13f, R.color.ati_error))
            }
        }
        content.addView(spacer(12))
        if (importing) {
            content.addView(textLine(getString(R.string.persona_importing), 13f, R.color.ati_dim))
        } else {
            val buttons = arrayListOf(textButton(getString(R.string.persona_import)) { pick() })
            if (files.isNotEmpty()) buttons.add(textButton(getString(R.string.persona_clear)) { confirmClear() })
            content.addView(buttonRow(*buttons.toTypedArray()))
        }

        // 直接写：一个文件一个按钮，点进去打字、粘贴
        if (!importing) {
            content.addView(spacer(16))
            content.addView(textLine(getString(R.string.persona_write_note), 13f, R.color.ati_dim))
            content.addView(spacer(10))
            val have = files.map { it.first }.toSet()
            // identity.md 是必须有的，放在最前面
            val order = listOf(IDENTITY_FILE) + PERSONA_FILES.filter { it != IDENTITY_FILE }
            content.addView(
                buttonGrid(
                    2,
                    order.map { file ->
                        val label = getString(if (file in have) R.string.persona_write_edit else R.string.persona_write_new, describeFile(file))
                        textButton(label, 13f) { edit(file) }
                    },
                )
            )
        }

        // 上一次导入的结果
        if (reportShown) {
            content.addView(spacer(12))
            if (reportAccepted.isNotEmpty()) {
                content.addView(textLine(getString(R.string.persona_report_ok, reportAccepted.joinToString("、")), 13f, R.color.ati_ok))
            }
            for (item in reportRejected) {
                content.addView(textLine(getString(R.string.persona_report_rejected, item.name, item.reason), 13f, R.color.ati_warn))
            }
            if (reportAccepted.isEmpty() && reportRejected.isEmpty()) {
                content.addView(textLine(getString(R.string.persona_report_nothing), 13f, R.color.ati_dim))
            }
        }
        content.addView(spacer(22))

        // 用哪一份
        content.addView(textLine(getString(R.string.persona_section_choose), 16f, R.color.ati_text))
        content.addView(spacer(10))
        val example = loadExampleCharacter().naming().name
        val choose = ArrayList<android.view.View>()
        if (usingMine) {
            choose.add(textButton(getString(R.string.persona_use_example, example)) { use(EXAMPLE_ID) })
        } else if (mineUsable) {
            choose.add(textButton(getString(R.string.persona_use_mine)) { use(PersonaStore.MINE) })
        }
        if (choose.isEmpty()) {
            content.addView(textLine(getString(R.string.persona_choose_none), 13f, R.color.ati_dim))
        } else {
            content.addView(buttonRow(*choose.toTypedArray()))
            content.addView(spacer(8))
            content.addView(textLine(getString(R.string.persona_choose_note), 12f, R.color.ati_dim))
        }

        // 文件怎么写
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.persona_section_format), 16f, R.color.ati_text))
        content.addView(spacer(8))
        content.addView(textLine(getString(R.string.persona_format), 13f, R.color.ati_dim))
    }

    private fun describeFile(file: String): String = when (file) {
        IDENTITY_FILE -> getString(R.string.persona_file_identity)
        PERSONA_FILE -> getString(R.string.persona_file_persona)
        LORE_FILE -> getString(R.string.persona_file_lore)
        else -> OPTIONAL_FILES.firstOrNull { it.first == file }?.second ?: file
    }

    private fun sizeText(bytes: Long): String =
        if (bytes < 1024) getString(R.string.size_bytes, bytes) else getString(R.string.size_kb, bytes / 1024.0)

    // ---- 换人设 ----

    private fun use(which: String) {
        if (app.prefs.persona == which) return
        app.prefs.persona = which
        log.info("用户把人设换成了：${if (which == EXAMPLE_ID) "示例" else "导入的"}")
        app.brain?.personaChanged()
        rebuild()
    }

    private fun confirmClear() {
        AlertDialog.Builder(this)
            .setMessage(R.string.persona_clear_confirm)
            .setPositiveButton(R.string.persona_clear_yes) { _, _ ->
                app.personas.clear()
                reportShown = false
                if (app.prefs.persona == PersonaStore.MINE) {
                    app.prefs.persona = EXAMPLE_ID
                    app.brain?.personaChanged()
                }
                rebuild()
            }
            .setNegativeButton(R.string.persona_clear_no, null)
            .show()
    }

    // ---- 直接写 ----

    private fun edit(file: String) {
        startActivityForResult(Intent(this, PersonaEditActivity::class.java).putExtra(PersonaEditActivity.EXTRA_FILE, file), REQUEST_EDIT)
    }

    // ---- 导入 ----

    private fun pick() {
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT)
            .addCategory(Intent.CATEGORY_OPENABLE)
            .setType("*/*")
            .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        try {
            startActivityForResult(intent, REQUEST_PICK)
        } catch (error: ActivityNotFoundException) {
            log.warning("系统的选文件界面打不开", error)
            Toast.makeText(this, R.string.persona_picker_missing, Toast.LENGTH_LONG).show()
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQUEST_EDIT) {
            if (resultCode == RESULT_OK && data != null) afterEdit(data)
            return
        }
        if (requestCode != REQUEST_PICK || resultCode != RESULT_OK || data == null) return
        val uris = ArrayList<Uri>()
        val clip = data.clipData
        if (clip != null) {
            for (index in 0 until clip.itemCount) clip.getItemAt(index).uri?.let { uris.add(it) }
        } else {
            data.data?.let { uris.add(it) }
        }
        if (uris.isEmpty()) return
        import(uris.take(MAX_PICKED))
    }

    /** 读文件可能要等（文件可能在网盘上），放到后台线程里做。 */
    private fun import(uris: List<Uri>) {
        importing = true
        rebuild()
        val resolver = contentResolver
        val store = app.personas
        val pool = worker ?: Executors.newSingleThreadExecutor { task -> Thread(task, "ati-persona-import") }.also { worker = it }
        pool.execute {
            val (files, failed) = PersonaStore.readPicked(resolver, uris)
            val sorted = sortPersonaFiles(files)
            val rejected = ArrayList(failed)
            rejected.addAll(sorted.rejected)
            var accepted = sorted.accepted.keys.toList()
            try {
                store.save(sorted.accepted)
            } catch (error: IOException) {
                accepted = emptyList()
                rejected.add(Rejected(getString(R.string.persona_save_failed_name), error.message ?: ""))
            }
            handler.post {
                if (isDestroyed) return@post
                importing = false
                reportAccepted = accepted
                reportRejected = rejected
                reportShown = true
                log.info("导入人设：收下 ${accepted.size} 个（${accepted.joinToString("、")}），没收 ${rejected.size} 个")
                afterImport(accepted.isNotEmpty())
            }
        }
    }

    /** 从编辑页回来：存了或者删了一个文件。 */
    private fun afterEdit(data: Intent) {
        val file = data.getStringExtra(PersonaEditActivity.EXTRA_FILE) ?: return
        reportShown = false
        if (!data.getBooleanExtra(PersonaEditActivity.EXTRA_DELETED, false)) {
            afterImport(true)
            return
        }
        // 删掉的是必须有的那一份、或者全删光了：正在用的话，退回示例人设
        val usable = try {
            !app.personas.load().identity.isNullOrBlank()
        } catch (_: PersonaError) {
            false
        }
        if (app.prefs.persona == PersonaStore.MINE) {
            if (!usable) {
                app.prefs.persona = EXAMPLE_ID
                log.info("删掉 $file 以后，导入的人设不能用了，换回示例人设")
            }
            app.brain?.personaChanged()
        }
        rebuild()
    }

    private fun afterImport(changed: Boolean) {
        if (changed) {
            val usable = try {
                !app.personas.load().identity.isNullOrBlank()
            } catch (_: PersonaError) {
                false
            }
            if (app.prefs.persona == PersonaStore.MINE) {
                // 正在用的就是这一份：内容变了，让她换成新的
                app.brain?.personaChanged()
            } else if (usable) {
                // 导进来就是为了用：直接换过去（下面有按钮可以换回示例）
                app.prefs.persona = PersonaStore.MINE
                log.info("导入以后自动换成了用户导入的人设")
                app.brain?.personaChanged()
                Toast.makeText(this, R.string.persona_switched, Toast.LENGTH_LONG).show()
            }
        }
        rebuild()
    }

    private companion object {
        const val REQUEST_PICK = 1
        const val REQUEST_EDIT = 2

        /** 一次最多挑这么多个文件 */
        const val MAX_PICKED = 40
    }
}
