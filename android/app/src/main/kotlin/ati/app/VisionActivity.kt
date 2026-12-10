package ati.app

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Base64
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Toast
import ati.core.llm.CUSTOM_ID
import ati.core.llm.CancelToken
import ati.core.llm.LlmImage
import ati.core.llm.LlmProvider
import ati.core.llm.LlmProviderError
import ati.core.llm.MOCK_ID
import ati.core.llm.MockProvider
import ati.core.llm.ModelChoice
import ati.core.llm.SERVICE_PRESETS
import ati.core.llm.ServicePreset
import ati.core.llm.buildProvider
import ati.core.llm.servicePreset
import ati.core.look.Looker
import ati.core.look.Shown
import ati.core.look.ShownKind
import java.io.ByteArrayOutputStream
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * 「看图」模型（B1）：给她看图片、PDF、视频时，先交给哪个模型看。和对话的模型分开选，可以是另一家。
 *
 * 密钥按服务各存一份（[KeyVault]）：和对话选了同一家，就共用同一个密钥。
 * 模型名称必须自己填：各家能看图的模型名不一样，程序不替你猜。
 * 「试看一张小图」会真的调用一次（花一点钱），用来确认这个模型真的能看图。
 */
class VisionActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var content: LinearLayout
    private lateinit var selected: String

    private var modelBox: EditText? = null
    private var urlBox: EditText? = null
    private var keyBox: EditText? = null
    private var resultBox: LinearLayout? = null

    private var worker: ExecutorService? = null
    private var testing: CancelToken? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, column) = settingsPage(getString(R.string.vision_title))
        content = column
        setContentView(page)
        selected = savedInstanceState?.getString(STATE_SELECTED) ?: app.prefs.visionService.ifEmpty { firstGuess() }
        if (selected != NONE && selected != MOCK_ID && servicePreset(selected) == null) selected = NONE
        rebuild()
        log.info("打开了看图模型页")
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(STATE_SELECTED, selected)
    }

    override fun onDestroy() {
        testing?.cancel()
        worker?.shutdownNow()
        super.onDestroy()
    }

    /**
     * 还没选过看图时先停在哪一家：对话用的那一家已经填过密钥，就先停在它上面（密钥不用再填，只要填看图的模型名称）。
     * 只是页面上先选中，不点「保存并使用」不算数。
     */
    private fun firstGuess(): String {
        val chat = app.prefs.modelService
        return if (chat != MOCK_ID && servicePreset(chat) != null && hasKey(chat)) chat else NONE
    }

    /** 这一家存着读得出来的密钥（对话那边填过的也算：密钥按服务存，两边共用）。 */
    private fun hasKey(service: String): Boolean = app.keys.has(service) && app.keys.get(service) != null

    private fun rebuild() {
        testing?.cancel()
        testing = null
        content.removeAllViews()
        modelBox = null
        urlBox = null
        keyBox = null
        resultBox = null

        content.addView(textLine(getString(R.string.vision_intro), 13f, R.color.ati_dim))
        content.addView(spacer(18))
        content.addView(textLine(getString(R.string.vision_current, describeVision(app.prefs.visionChoice())), 15f, R.color.ati_text))
        content.addView(spacer(22))

        content.addView(textLine(getString(R.string.model_section_service), 16f, R.color.ati_text))
        content.addView(spacer(10))
        val choices = ArrayList<View>()
        choices.add(serviceButton(NONE, getString(R.string.vision_none)))
        choices.add(serviceButton(MOCK_ID, getString(R.string.model_mock_label)))
        for (preset in SERVICE_PRESETS) {
            val label = if (hasKey(preset.id)) getString(R.string.vision_has_key, preset.label) else preset.label
            choices.add(serviceButton(preset.id, label))
        }
        content.addView(buttonGrid(2, choices))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.vision_has_key_note), 12f, R.color.ati_dim))
        content.addView(spacer(22))

        val preset = servicePreset(selected)
        when {
            selected == NONE -> plainSection(R.string.vision_none, R.string.vision_none_note)
            preset == null -> plainSection(R.string.model_mock_label, R.string.vision_mock_note)
            else -> serviceSection(preset)
        }
    }

    private fun serviceButton(id: String, label: String): View {
        val mark = if (id == selected) "● " else ""
        return textButton(mark + label, 14f) {
            if (id != selected) {
                selected = id
                rebuild()
            }
        }.apply { if (id == selected) setTextColor(getColor(R.color.ati_ok)) }
    }

    /** 「不用」和「测试后端」：没有要填的，点一下就用。 */
    private fun plainSection(title: Int, note: Int) {
        content.addView(textLine(getString(title), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(note), 13f, R.color.ati_dim))
        val current = app.prefs.visionService.ifEmpty { NONE }
        if (current != selected) {
            content.addView(spacer(12))
            content.addView(buttonRow(textButton(getString(R.string.vision_use_this)) {
                app.prefs.visionService = if (selected == NONE) "" else selected
                log.info("用户把看图设成了：${describeVision(app.prefs.visionChoice())}")
                rebuild()
            }))
        }
    }

    private fun serviceSection(preset: ServicePreset) {
        val prefs = app.prefs
        content.addView(textLine(preset.label, 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.vision_service_note), 13f, R.color.ati_dim))

        if (preset.id == CUSTOM_ID) {
            content.addView(spacer(14))
            content.addView(textLine(getString(R.string.model_url_label), 14f, R.color.ati_text))
            content.addView(spacer(4))
            content.addView(textLine(getString(R.string.model_url_note), 12f, R.color.ati_dim))
            content.addView(spacer(6))
            val box = inputBox(getString(R.string.model_url_hint))
            // 对话也用「其他服务」：地址先照对话那边的填上，一般是同一个
            box.setText(prefs.visionCustomUrl.ifEmpty { if (prefs.modelService == CUSTOM_ID) prefs.customBaseUrl else "" })
            urlBox = box
            content.addView(box, MATCH_PARENT, WRAP_CONTENT)
        }

        content.addView(spacer(14))
        content.addView(textLine(getString(R.string.vision_model_label), 14f, R.color.ati_text))
        content.addView(spacer(4))
        content.addView(textLine(getString(R.string.vision_model_note), 12f, R.color.ati_dim))
        content.addView(spacer(6))
        val model = inputBox(getString(R.string.vision_model_hint))
        model.setText(prefs.visionModelName(preset.id))
        modelBox = model
        content.addView(model, MATCH_PARENT, WRAP_CONTENT)

        content.addView(spacer(16))
        content.addView(textLine(getString(R.string.model_key_label), 14f, R.color.ati_text))
        content.addView(spacer(4))
        val stored = app.keys.has(preset.id)
        val readable = stored && app.keys.get(preset.id) != null
        val state = when {
            readable -> getString(R.string.vision_key_shared)
            stored -> getString(R.string.model_key_broken)
            preset.keySite.isNotEmpty() -> getString(R.string.model_key_missing_site, preset.keySite)
            else -> getString(R.string.model_key_missing)
        }
        content.addView(textLine(state, 12f, if (readable) R.color.ati_ok else if (stored) R.color.ati_warn else R.color.ati_dim))
        content.addView(spacer(6))
        val key = inputBox(getString(if (readable) R.string.model_key_hint_replace else R.string.model_key_hint), secret = true)
        keyBox = key
        if (readable) {
            // 已经有密钥：不摆空框让人以为还要再填；真想换再点开
            key.visibility = View.GONE
            val change = textButton(getString(R.string.vision_key_change), 13f) {}
            change.setOnClickListener {
                key.visibility = View.VISIBLE
                change.visibility = View.GONE
                key.requestFocus()
            }
            content.addView(buttonRow(change))
        }
        content.addView(key, MATCH_PARENT, WRAP_CONTENT)

        content.addView(spacer(14))
        content.addView(
            buttonRow(
                textButton(getString(R.string.model_save)) { save(preset) },
                textButton(getString(R.string.vision_list)) { list(preset) },
            )
        )
        content.addView(spacer(10))
        content.addView(buttonRow(textButton(getString(R.string.vision_try), 13f) { tryLook(preset) }))
        content.addView(spacer(14))
        val results = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        resultBox = results
        content.addView(results, MATCH_PARENT, WRAP_CONTENT)
    }

    private fun showResult(text: String, color: Int, models: List<String> = emptyList()) {
        val box = resultBox ?: return
        box.removeAllViews()
        box.addView(textLine(text, 13f, color))
        if (models.isNotEmpty()) {
            box.addView(spacer(8))
            box.addView(buttonGrid(1, models.map { name -> textButton(name, 13f) { modelBox?.setText(name) } }))
        }
    }

    @Throws(LlmProviderError::class)
    private fun providerFromPage(preset: ServicePreset, needModel: Boolean): LlmProvider {
        val typed = keyBox?.text?.toString()?.trim().orEmpty()
        val model = modelBox?.text?.toString()?.trim().orEmpty()
        if (needModel && model.isEmpty()) throw LlmProviderError("还没有填看图的模型名称")
        val choice = ModelChoice(preset.id, model, urlBox?.text?.toString()?.trim().orEmpty())
        return buildProvider(choice, typed.ifEmpty { app.keys.get(preset.id) }, insecureHosts = INSECURE_HOSTS)
    }

    private fun save(preset: ServicePreset) {
        try {
            providerFromPage(preset, needModel = true)
        } catch (error: LlmProviderError) {
            showResult(getString(R.string.model_not_saved, error.message), R.color.ati_error)
            return
        }
        val typed = keyBox?.text?.toString()?.trim().orEmpty()
        if (typed.isNotEmpty() && !app.keys.put(preset.id, typed)) {
            showResult(getString(R.string.model_key_not_stored), R.color.ati_error)
            return
        }
        val prefs = app.prefs
        prefs.setVisionModelName(preset.id, modelBox?.text?.toString().orEmpty())
        if (preset.id == CUSTOM_ID) prefs.visionCustomUrl = urlBox?.text?.toString().orEmpty()
        prefs.visionService = preset.id
        // 和对话是同一家、换了密钥：对话那边也要换上新的
        if (typed.isNotEmpty() && prefs.modelService == preset.id) app.brain?.modelChanged()
        log.info("用户把看图设成了：${describeVision(prefs.visionChoice())}")
        Toast.makeText(this, getString(R.string.vision_saved, describeVision(prefs.visionChoice())), Toast.LENGTH_SHORT).show()
        rebuild()
    }

    /** 向服务端要一份模型列表（不花钱），挑一个能看图的填进去。 */
    private fun list(preset: ServicePreset) {
        val provider = try {
            providerFromPage(preset, needModel = false)
        } catch (error: LlmProviderError) {
            showResult(getString(R.string.model_test_failed, error.message), R.color.ati_error)
            return
        }
        run(getString(R.string.model_testing)) { cancel ->
            val names = provider.listModels(cancel)
            log.info("看图页取模型列表：${names.size} 个")
            Triple(getString(R.string.vision_list_ok, names.size), R.color.ati_ok, names.take(MAX_LISTED_MODELS))
        }
    }

    /** 真的调用一次：给它看一张画好的小图（白底上一个红色的圆），看它说得对不对。 */
    private fun tryLook(preset: ServicePreset) {
        val provider = try {
            providerFromPage(preset, needModel = true)
        } catch (error: LlmProviderError) {
            showResult(getString(R.string.model_test_failed, error.message), R.color.ati_error)
            return
        }
        run(getString(R.string.vision_trying)) { cancel ->
            val shown = Shown(ShownKind.IMAGE, "测试图", 0, images = listOf(testImage()))
            val result = Looker(app.logs.logger("ati.show")).look(shown, "", provider, MockProvider(), cancel)
            app.brain?.looked()
            if (!result.ok) throw LlmProviderError(result.message)
            val said = result.event?.details?.firstOrNull { it.startsWith("描述：") }?.removePrefix("描述：").orEmpty()
            log.info("试看一张小图：看图的模型回了话（${said.length} 个字符）")
            Triple(getString(R.string.vision_try_ok, said), R.color.ati_ok, emptyList())
        }
    }

    private fun testImage(): LlmImage {
        val bitmap = Bitmap.createBitmap(256, 192, Bitmap.Config.ARGB_8888)
        Canvas(bitmap).apply {
            drawColor(Color.WHITE)
            drawCircle(128f, 96f, 60f, Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.RED })
        }
        val out = ByteArrayOutputStream()
        bitmap.compress(Bitmap.CompressFormat.JPEG, 90, out)
        return LlmImage("image/jpeg", Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP))
    }

    /** 在后台线程里做一件要联网的事，做完把结果显示出来。 */
    private fun run(waiting: String, job: (CancelToken) -> Triple<String, Int, List<String>>) {
        testing?.cancel()
        val cancel = CancelToken()
        testing = cancel
        showResult(waiting, R.color.ati_dim)
        val pool = worker ?: Executors.newSingleThreadExecutor { task -> Thread(task, "ati-vision-test") }.also { worker = it }
        pool.execute {
            val outcome = try {
                Result.success(job(cancel))
            } catch (error: LlmProviderError) {
                Result.failure(error)
            } catch (error: Exception) {
                Result.failure(LlmProviderError(error.message ?: error.javaClass.simpleName))
            }
            handler.post {
                if (cancel.cancelled || testing !== cancel) return@post
                testing = null
                outcome.fold(
                    onSuccess = { (text, color, models) -> showResult(text, color, models) },
                    onFailure = { error ->
                        log.warning("看图页：没成（${error.message}）")
                        showResult(getString(R.string.model_test_failed, error.message), R.color.ati_error)
                    },
                )
            }
        }
    }

    private companion object {
        const val STATE_SELECTED = "selected"
        const val NONE = "none"
        const val MAX_LISTED_MODELS = 60
    }
}
