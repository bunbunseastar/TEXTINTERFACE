package ati.app

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import ati.core.llm.CancelToken
import ati.core.llm.LlmProviderError
import ati.core.look.LookResult
import ati.core.look.Looker
import ati.core.look.Shown
import ati.core.look.ShownKind
import java.time.LocalDate
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * 「给她看」（B1）：选一张图片、一段视频或一个文件给她看，可以附一句话；别的应用里点「分享」选 ATI 也到这里。
 *
 * 选好以后要用户再点「给她看」才交出去（别的应用分享过来的也一样）。
 * 读文件、看图、摘录都在后台线程；看完把描述交给她（[AtiApp.Brain.showed]），怎么反应由她决定。
 * 文件不留：读完就丢。日志只记种类、大小、次数。
 */
class ShowActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.show") }
    private val handler = Handler(Looper.getMainLooper())
    private val reader by lazy { ShowReader(this) }

    private lateinit var content: LinearLayout
    private lateinit var visionLine: TextView
    private lateinit var todayLine: TextView
    private lateinit var pickedLine: TextView
    private lateinit var resultLine: TextView
    private lateinit var limitLine: TextView
    private lateinit var noteBox: EditText

    private var picked: Picked? = null
    private var sharedText: String? = null
    private var looking: CancelToken? = null
    private var worker: ExecutorService? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, column) = settingsPage(getString(R.string.show_title))
        content = column
        setContentView(page)
        build()
        log.info("打开了「给她看」")
        take(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        take(intent)
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    override fun onDestroy() {
        looking?.cancel()
        worker?.shutdownNow()
        super.onDestroy()
    }

    private fun build() {
        content.addView(textLine(getString(R.string.show_intro), 13f, R.color.ati_dim))
        content.addView(spacer(16))
        visionLine = textLine("", 13f, R.color.ati_dim)
        content.addView(visionLine)
        content.addView(spacer(8))
        content.addView(buttonRow(textButton(getString(R.string.show_vision_open), 13f) {
            startActivity(Intent(this, VisionActivity::class.java))
        }))
        content.addView(spacer(8))
        todayLine = textLine("", 13f, R.color.ati_dim)
        content.addView(todayLine)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.show_section_pick), 16f, R.color.ati_text))
        content.addView(spacer(10))
        content.addView(
            buttonGrid(
                3,
                listOf(
                    textButton(getString(R.string.show_pick_image)) { choose("image/*") },
                    textButton(getString(R.string.show_pick_video)) { choose("video/*") },
                    textButton(getString(R.string.show_pick_file)) { choose("*/*") },
                ),
            )
        )
        content.addView(spacer(12))
        pickedLine = textLine(getString(R.string.show_nothing_picked), 14f, R.color.ati_text)
        content.addView(pickedLine)
        content.addView(spacer(12))
        content.addView(textLine(getString(R.string.show_note_label), 14f, R.color.ati_text))
        content.addView(spacer(6))
        noteBox = inputBox(getString(R.string.show_note_hint)).apply {
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE
            importantForAutofill = android.view.View.IMPORTANT_FOR_AUTOFILL_NO
        }
        content.addView(noteBox, MATCH_PARENT, WRAP_CONTENT)
        content.addView(spacer(12))
        content.addView(
            buttonRow(
                textButton(getString(R.string.show_send)) { send() },
                textButton(getString(R.string.show_cancel), 13f) { clear(getString(R.string.show_cancelled)) },
            )
        )
        content.addView(spacer(12))
        resultLine = textLine("", 14f, R.color.ati_dim)
        content.addView(resultLine)

        content.addView(spacer(26))
        content.addView(textLine(getString(R.string.show_section_limit), 16f, R.color.ati_text))
        content.addView(spacer(6))
        limitLine = textLine("", 13f, R.color.ati_dim)
        content.addView(limitLine)
        content.addView(spacer(8))
        content.addView(
            buttonRow(
                textButton(getString(R.string.show_limit_less), 13f) { changeLimit(-LIMIT_STEP) },
                textButton(getString(R.string.show_limit_more), 13f) { changeLimit(LIMIT_STEP) },
            )
        )
    }

    private fun refresh() {
        val choice = app.prefs.visionChoice()
        visionLine.text = getString(R.string.show_vision_line, describeVision(choice))
        visionLine.setTextColor(getColor(if (choice == null) R.color.ati_warn else R.color.ati_dim))
        val limit = app.prefs.showDailyLimit
        todayLine.text = getString(R.string.show_today, app.prefs.showsOn(today()), limit)
        limitLine.text = getString(R.string.show_limit_line, limit)
    }

    private fun today(): String = LocalDate.now().toString()

    // ---- 选 ----

    private fun choose(type: String) {
        if (looking != null) return
        val pick = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            this.type = type
        }
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(pick, REQUEST_PICK)
        } catch (_: android.content.ActivityNotFoundException) {
            say(getString(R.string.show_no_picker), R.color.ati_error)
        }
    }

    @Deprecated("系统的选择器还是用这个接口最简单")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQUEST_PICK || resultCode != RESULT_OK) return
        val uri = data?.data ?: return
        accept(uri, data.type)
    }

    /** 别的应用「分享」过来的：一个文件，或者一段文字。 */
    private fun take(intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND) return
        val uri: Uri? = if (Build.VERSION.SDK_INT >= 33) {
            intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
        } else {
            @Suppress("DEPRECATION")
            intent.getParcelableExtra(Intent.EXTRA_STREAM)
        }
        if (uri != null) {
            log.info("别的应用分享过来一个文件")
            accept(uri, intent.type)
            return
        }
        val text = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()?.trim().orEmpty()
        if (text.isEmpty()) return
        log.info("别的应用分享过来一段文字（${text.length} 个字符）")
        picked = null
        sharedText = text.take(MAX_SHARED_TEXT)
        pickedLine.text = getString(R.string.show_picked_text, text.length)
        say(getString(R.string.show_ready), R.color.ati_dim)
    }

    private fun accept(uri: Uri, mime: String?) {
        try {
            val chosen = reader.pick(uri, mime)
            picked = chosen
            sharedText = null
            pickedLine.text = getString(R.string.show_picked, chosen.describe())
            log.info("选了一个${chosen.kind.label}（${chosen.sizeBytes} 字节）")
            val needsVision = chosen.kind != ShownKind.TEXT && chosen.kind != ShownKind.DOCUMENT
            if (needsVision && app.prefs.visionChoice() == null) say(getString(R.string.show_need_vision), R.color.ati_warn)
            else say(getString(R.string.show_ready), R.color.ati_dim)
        } catch (error: ShowError) {
            picked = null
            log.info("选的文件收不了")
            pickedLine.text = getString(R.string.show_nothing_picked)
            say(error.message ?: getString(R.string.show_failed_unknown), R.color.ati_error)
        }
    }

    private fun clear(message: String) {
        looking?.cancel()
        looking = null
        picked = null
        sharedText = null
        pickedLine.text = getString(R.string.show_nothing_picked)
        say(message, R.color.ati_dim)
    }

    // ---- 给她看 ----

    private fun send() {
        if (looking != null) return
        val chosen = picked
        val text = sharedText
        if (chosen == null && text == null) {
            say(getString(R.string.show_pick_first), R.color.ati_warn)
            return
        }
        if (app.brain == null) {
            say(getString(R.string.show_not_running), R.color.ati_warn)
            return
        }
        val limit = app.prefs.showDailyLimit
        val used = app.prefs.showsOn(today())
        if (used >= limit) {
            say(getString(R.string.show_limit_reached, used, limit), R.color.ati_warn)
            return
        }
        val vision = try {
            buildVision(app)
        } catch (error: LlmProviderError) {
            say(getString(R.string.show_vision_broken, error.message), R.color.ati_error)
            return
        }
        val digest = buildBackend(app).provider
        val note = noteBox.text.toString().trim()
        val what = chosen?.describe() ?: getString(R.string.show_shared_name)
        val cancel = CancelToken()
        looking = cancel
        say(getString(R.string.show_looking), R.color.ati_dim)
        val pool = worker ?: Executors.newSingleThreadExecutor { task -> Thread(task, "ati-show") }.also { worker = it }
        val day = today()
        pool.execute {
            val outcome: Result<LookResult> = try {
                val shown = if (chosen != null) reader.read(chosen) else sharedShown(text.orEmpty())
                if (shown.needsVision && vision == null) {
                    Result.success(Looker(log).look(shown, note, null, digest, cancel))
                } else {
                    app.prefs.countShow(day)
                    Result.success(Looker(log).look(shown, note, vision, digest, cancel))
                }
            } catch (error: ShowError) {
                Result.failure(error)
            } catch (error: Exception) {
                log.error("给她看的时候出错", error)
                Result.failure(ShowError(getString(R.string.show_failed_unknown)))
            }
            handler.post { finished(cancel, outcome, note, what) }
        }
    }

    private fun sharedShown(text: String): Shown =
        Shown(ShownKind.TEXT, getString(R.string.show_shared_name), text.toByteArray().size.toLong(), text = text)

    private fun finished(cancel: CancelToken, outcome: Result<LookResult>, note: String, what: String) {
        if (looking !== cancel || isDestroyed) return
        looking = null
        refresh()
        val result = outcome.getOrElse { error ->
            say(error.message ?: getString(R.string.show_failed_unknown), R.color.ati_error)
            return
        }
        app.brain?.looked()
        val event = result.event
        if (!result.ok || event == null) {
            say(result.message, R.color.ati_error)
            return
        }
        val brain = app.brain
        if (brain == null) {
            say(getString(R.string.show_not_running), R.color.ati_warn)
            return
        }
        brain.showed(event, note, what)
        noteBox.setText("")
        clear(getString(R.string.show_done))
        resultLine.setTextColor(getColor(R.color.ati_ok))
    }

    private fun changeLimit(delta: Int) {
        val current = app.prefs.showDailyLimit
        // 按 10 次一档走：从 1 往上调是 10，不是 11
        app.prefs.showDailyLimit = if (delta > 0 && current < LIMIT_STEP) LIMIT_STEP else (current + delta) / LIMIT_STEP * LIMIT_STEP
        log.info("用户把「每天最多给她看几次」改成了 ${app.prefs.showDailyLimit}")
        refresh()
    }

    private fun say(text: String, color: Int) {
        resultLine.text = text
        resultLine.setTextColor(getColor(color))
    }

    private companion object {
        const val REQUEST_PICK = 41
        const val LIMIT_STEP = 10
        const val MAX_SHARED_TEXT = 200_000
    }
}
