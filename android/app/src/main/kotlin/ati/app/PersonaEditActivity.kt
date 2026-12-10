package ati.app

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Toast
import android.window.OnBackInvokedDispatcher
import ati.core.persona.IDENTITY_FILE
import ati.core.persona.Incoming
import ati.core.persona.LORE_FILE
import ati.core.persona.OPTIONAL_FILES
import ati.core.persona.PERSONA_FILE
import ati.core.persona.PERSONA_FILES
import ati.core.persona.exampleFileText
import ati.core.persona.sortPersonaFiles
import java.io.IOException

/**
 * 直接在手机上写、改一份人设文件：打字，或者把别处复制来的整段文字粘贴进来。
 *
 * 一次只改一个文件（从「人设」页点进来时说好是哪一个）。保存时和导入走的是同一套检查
 * （是不是空的、有没有超长、persona.toml 写得对不对）；没通过就不存，原来的那份还在。
 * 人设的内容不进日志：日志里只有文件名和大小。
 */
class PersonaEditActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }

    private lateinit var fileName: String
    private lateinit var box: EditText
    private lateinit var problemBox: LinearLayout

    /** 打开这一页时盘上的内容（没有这个文件时是空的）。用来判断改没改过。 */
    private var original = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val wanted = intent.getStringExtra(EXTRA_FILE)
        if (wanted == null || wanted !in PERSONA_FILES) {
            finish()
            return
        }
        fileName = wanted
        val exists = app.personas.files().any { it.first == fileName }
        original = app.personas.read(fileName) ?: ""

        val (page, content) = settingsPage(getString(R.string.persona_edit_title, fileName)) { leave() }
        setContentView(page)

        content.addView(textLine(describe(fileName), 14f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.persona_edit_note), 12f, R.color.ati_dim))
        content.addView(spacer(12))

        box = EditText(this).apply {
            typeface = Typeface.MONOSPACE
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            setTextColor(getColor(R.color.ati_text))
            setHintTextColor(getColor(R.color.ati_dim))
            hint = getString(R.string.persona_edit_hint)
            background = boxBackground()
            setPadding(dp(12), dp(10), dp(12), dp(10))
            gravity = Gravity.TOP or Gravity.START
            minLines = 10
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
            setHorizontallyScrolling(false)
            // 人设不交给系统的「自动填充」去记
            importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
            setText(savedInstanceState?.getString(STATE_DRAFT) ?: original)
        }
        content.addView(box, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        problemBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(problemBox)
        // 框里的字一改，上一次「没有存」的说明就不作数了
        box.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(text: CharSequence?, start: Int, count: Int, after: Int) {}

            override fun onTextChanged(text: CharSequence?, start: Int, before: Int, count: Int) {}

            override fun afterTextChanged(text: Editable?) {
                if (problemBox.childCount > 0) problemBox.removeAllViews()
            }
        })
        content.addView(spacer(12))

        val buttons = arrayListOf<View>(textButton(getString(R.string.persona_edit_save)) { save() })
        if (exampleFileText(fileName) != null) {
            buttons.add(textButton(getString(R.string.persona_edit_example)) { fillExample() })
        }
        content.addView(buttonRow(*buttons.toTypedArray()))
        if (exampleFileText(fileName) != null) {
            content.addView(spacer(8))
            content.addView(textLine(getString(R.string.persona_edit_example_note), 12f, R.color.ati_dim))
        }
        if (exists) {
            content.addView(spacer(18))
            content.addView(buttonRow(textButton(getString(R.string.persona_edit_delete), 13f) { confirmDelete() }))
        }

        // 新系统上的返回手势不走 onBackPressed，要另外登记
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) { leave() }
        }

        log.info("打开了人设编辑页：$fileName")
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        // 被系统临时收走再回来时，没存的字还在（太长的就不带了，免得超出系统的上限）
        if (::box.isInitialized) {
            val draft = box.text.toString()
            if (draft.length <= MAX_DRAFT_CHARS) outState.putString(STATE_DRAFT, draft)
        }
    }

    private fun describe(file: String): String = when (file) {
        IDENTITY_FILE -> getString(R.string.persona_file_identity)
        PERSONA_FILE -> getString(R.string.persona_file_persona)
        LORE_FILE -> getString(R.string.persona_file_lore)
        else -> OPTIONAL_FILES.firstOrNull { it.first == file }?.second ?: file
    }

    private fun changed(): Boolean = box.text.toString() != original

    // ---- 保存 ----

    private fun save() {
        val text = box.text.toString().replace("\r\n", "\n").replace("\r", "\n")
        val bytes = text.toByteArray(Charsets.UTF_8)
        val sorted = sortPersonaFiles(listOf(Incoming(fileName, bytes)))
        if (sorted.accepted.isEmpty()) {
            showProblem(sorted.rejected.firstOrNull()?.reason ?: getString(R.string.persona_edit_failed))
            return
        }
        try {
            app.personas.save(sorted.accepted)
        } catch (error: IOException) {
            // 错误的说明里只有文件名，没有内容
            log.warning("人设文件没有存下来", error)
            showProblem(getString(R.string.persona_edit_failed))
            return
        }
        log.info("用户在手机上直接写了人设文件：$fileName（${bytes.size} 字节）")
        Toast.makeText(this, getString(R.string.persona_edit_saved, fileName), Toast.LENGTH_SHORT).show()
        setResult(RESULT_OK, Intent().putExtra(EXTRA_FILE, fileName))
        finish()
    }

    private fun showProblem(reason: String) {
        problemBox.removeAllViews()
        problemBox.addView(spacer(8))
        problemBox.addView(textLine(getString(R.string.persona_edit_problem, reason), 13f, R.color.ati_warn))
    }

    // ---- 示例的写法 ----

    private fun fillExample() {
        val example = exampleFileText(fileName) ?: return
        if (box.text.isBlank()) {
            box.setText(example)
            return
        }
        AlertDialog.Builder(this)
            .setMessage(R.string.persona_edit_example_confirm)
            .setPositiveButton(R.string.persona_edit_example_yes) { _, _ -> box.setText(example) }
            .setNegativeButton(R.string.persona_edit_keep, null)
            .show()
    }

    // ---- 删掉、离开 ----

    private fun confirmDelete() {
        AlertDialog.Builder(this)
            .setMessage(getString(R.string.persona_edit_delete_confirm, fileName))
            .setPositiveButton(R.string.persona_clear_yes) { _, _ ->
                app.personas.delete(fileName)
                setResult(RESULT_OK, Intent().putExtra(EXTRA_FILE, fileName).putExtra(EXTRA_DELETED, true))
                finish()
            }
            .setNegativeButton(R.string.persona_clear_no, null)
            .show()
    }

    /** 要离开这一页：改了还没存的话，先问一句。 */
    private fun leave() {
        if (!changed()) {
            finish()
            return
        }
        AlertDialog.Builder(this)
            .setMessage(R.string.persona_edit_leave_confirm)
            .setPositiveButton(R.string.persona_edit_leave_yes) { _, _ -> finish() }
            .setNegativeButton(R.string.persona_edit_keep, null)
            .show()
    }

    // 安卓 13 以前的返回键走这里；13 以后走上面登记的那个
    @SuppressLint("GestureBackNavigation")
    @Deprecated("系统的返回键")
    override fun onBackPressed() {
        if (::box.isInitialized) leave() else finish()
    }

    companion object {
        const val EXTRA_FILE = "file"
        const val EXTRA_DELETED = "deleted"

        private const val STATE_DRAFT = "draft"
        private const val MAX_DRAFT_CHARS = 100_000
    }
}
