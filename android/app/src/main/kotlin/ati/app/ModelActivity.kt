package ati.app

import android.app.Activity
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.text.Editable
import android.text.TextWatcher
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Toast
import ati.core.llm.CUSTOM_ID
import ati.core.llm.CancelToken
import ati.core.llm.LlmProvider
import ati.core.llm.LlmProviderError
import ati.core.llm.MOCK_ID
import ati.core.llm.ModelChoice
import ati.core.llm.SERVICE_PRESETS
import ati.core.llm.ServicePreset
import ati.core.llm.buildProvider
import ati.core.llm.describeChoice
import ati.core.llm.servicePreset
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * 「模型」页：选用哪一家模型服务、用它的哪个模型，填密钥。
 *
 * 密钥只交给 [KeyVault]（加密后存在这台手机里），不显示、不进日志。
 * 「试一下」只向服务端要一份模型列表，不花模型的钱。
 * 存好以后，如果她正在，马上换成新的（[AtiApp.Brain]），不用重开。
 */
class ModelActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var content: LinearLayout

    /** 页面上正在看的那一家（还没点「保存并使用」之前，不一定是正在用的那一家）。 */
    private lateinit var selected: String

    private var modelBox: EditText? = null
    private var quickBox: CheckBox? = null
    private var urlBox: EditText? = null
    private var keyBox: EditText? = null
    private var resultBox: LinearLayout? = null

    private var worker: ExecutorService? = null
    private var testing: CancelToken? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, column) = settingsPage(getString(R.string.model_title))
        content = column
        setContentView(page)
        selected = savedInstanceState?.getString(STATE_SELECTED) ?: app.prefs.modelService
        if (selected != MOCK_ID && servicePreset(selected) == null) selected = MOCK_ID
        rebuild()
        log.info("打开了模型页")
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

    // ---- 界面 ----

    private fun rebuild() {
        testing?.cancel()
        testing = null
        content.removeAllViews()
        modelBox = null
        quickBox = null
        urlBox = null
        keyBox = null
        resultBox = null
        val prefs = app.prefs

        content.addView(textLine(getString(R.string.model_intro), 13f, R.color.ati_dim))
        content.addView(spacer(18))

        // 现在用的
        content.addView(textLine(getString(R.string.model_current, describeChoice(prefs.modelChoice())), 15f, R.color.ati_text))
        val current = prefs.modelService
        if (current != MOCK_ID && app.keys.get(current) == null) {
            content.addView(spacer(4))
            content.addView(textLine(getString(R.string.model_current_no_key), 13f, R.color.ati_warn))
        }
        content.addView(spacer(22))

        // 选一家
        content.addView(textLine(getString(R.string.model_section_service), 16f, R.color.ati_text))
        content.addView(spacer(10))
        val choices = ArrayList<View>()
        choices.add(serviceButton(MOCK_ID, getString(R.string.model_mock_label)))
        for (preset in SERVICE_PRESETS) choices.add(serviceButton(preset.id, preset.label))
        content.addView(buttonGrid(2, choices))
        content.addView(spacer(22))

        val preset = servicePreset(selected)
        if (preset == null) buildMockSection() else buildServiceSection(preset)
    }

    private fun serviceButton(id: String, label: String): View {
        val mark = if (id == selected) "● " else ""
        return textButton(mark + label, 14f) {
            if (id != selected) {
                selected = id
                rebuild()
            }
        }.apply {
            if (id == selected) setTextColor(getColor(R.color.ati_ok))
        }
    }

    private fun buildMockSection() {
        content.addView(textLine(getString(R.string.model_mock_label), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.model_mock_note), 13f, R.color.ati_dim))
        if (app.prefs.modelService != MOCK_ID) {
            content.addView(spacer(12))
            content.addView(buttonRow(textButton(getString(R.string.model_use_mock)) { useMock() }))
        }
    }

    private fun buildServiceSection(preset: ServicePreset) {
        val prefs = app.prefs
        content.addView(textLine(preset.label, 16f, R.color.ati_text))
        if (preset.note.isNotEmpty()) {
            content.addView(spacer(6))
            content.addView(textLine(preset.note, 13f, R.color.ati_dim))
        }

        if (preset.id == CUSTOM_ID) {
            content.addView(spacer(14))
            content.addView(textLine(getString(R.string.model_url_label), 14f, R.color.ati_text))
            content.addView(spacer(4))
            content.addView(textLine(getString(R.string.model_url_note), 12f, R.color.ati_dim))
            content.addView(spacer(6))
            val box = inputBox(getString(R.string.model_url_hint))
            box.setText(prefs.customBaseUrl)
            urlBox = box
            content.addView(box, MATCH_PARENT, WRAP_CONTENT)
        }

        // 模型名称
        content.addView(spacer(14))
        content.addView(textLine(getString(R.string.model_name_label), 14f, R.color.ati_text))
        content.addView(spacer(4))
        content.addView(textLine(getString(R.string.model_name_note), 12f, R.color.ati_dim))
        content.addView(spacer(6))
        val model = inputBox(preset.defaultModel.ifEmpty { getString(R.string.model_name_hint) })
        model.setText(prefs.modelName(preset.id).ifEmpty { preset.defaultModel })
        modelBox = model
        content.addView(model, MATCH_PARENT, WRAP_CONTENT)
        if (preset.models.isNotEmpty()) {
            content.addView(spacer(8))
            content.addView(modelButtons(preset.models))
        }

        if (preset.id == "gemini") {
            val panel = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
            val check = CheckBox(this).apply {
                setText(R.string.model_fast_replies)
                setTextColor(getColor(R.color.ati_text))
                isChecked = prefs.fastReplies
            }
            quickBox = check
            panel.addView(spacer(10))
            panel.addView(check)
            panel.addView(textLine(getString(R.string.model_fast_note), 13f, R.color.ati_dim))
            content.addView(panel)
            fun showMode() {
                val choice = ModelChoice(preset.id, model.text.toString())
                panel.visibility = if (choice.supportsFastReplies) View.VISIBLE else View.GONE
            }
            showMode()
            model.addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
                override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = showMode()
                override fun afterTextChanged(s: Editable?) {}
            })
        }

        // 密钥
        content.addView(spacer(16))
        content.addView(textLine(getString(R.string.model_key_label), 14f, R.color.ati_text))
        content.addView(spacer(4))
        val stored = app.keys.has(preset.id)
        val readable = stored && app.keys.get(preset.id) != null
        val state = when {
            readable -> getString(R.string.model_key_saved)
            stored -> getString(R.string.model_key_broken)
            preset.keySite.isNotEmpty() -> getString(R.string.model_key_missing_site, preset.keySite)
            else -> getString(R.string.model_key_missing)
        }
        content.addView(textLine(state, 12f, if (stored && !readable) R.color.ati_warn else R.color.ati_dim))
        content.addView(spacer(6))
        val key = inputBox(getString(if (readable) R.string.model_key_hint_replace else R.string.model_key_hint), secret = true)
        keyBox = key
        content.addView(key, MATCH_PARENT, WRAP_CONTENT)

        content.addView(spacer(14))
        content.addView(
            buttonRow(
                textButton(getString(R.string.model_save)) { save(preset) },
                textButton(getString(R.string.model_test)) { test(preset) },
            )
        )
        if (stored) {
            content.addView(spacer(10))
            content.addView(buttonRow(textButton(getString(R.string.model_clear_key), 13f) { clearKey(preset) }))
        }

        content.addView(spacer(14))
        val results = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        resultBox = results
        content.addView(results, MATCH_PARENT, WRAP_CONTENT)
    }

    /** 一排可以点的模型名称：点一下填进「模型名称」里。 */
    private fun modelButtons(names: List<String>): View =
        buttonGrid(1, names.map { name -> textButton(name, 13f) { modelBox?.setText(name) } })

    private fun showResult(text: String, color: Int, models: List<String> = emptyList()) {
        val box = resultBox ?: return
        box.removeAllViews()
        box.addView(textLine(text, 13f, color))
        if (models.isNotEmpty()) {
            box.addView(spacer(8))
            box.addView(modelButtons(models))
        }
    }

    // ---- 动作 ----

    /** 照页面上现在填的造一个后端。密钥框里填了新的就用新的，没填用存着的。 */
    @Throws(LlmProviderError::class)
    private fun providerFromPage(preset: ServicePreset): LlmProvider {
        val typed = keyBox?.text?.toString()?.trim().orEmpty()
        val choice = ModelChoice(
            service = preset.id,
            model = modelBox?.text?.toString()?.trim().orEmpty(),
            baseUrl = urlBox?.text?.toString()?.trim().orEmpty(),
            fastReplies = quickBox?.isChecked ?: app.prefs.fastReplies,
        )
        return buildProvider(choice, typed.ifEmpty { app.keys.get(preset.id) }, insecureHosts = INSECURE_HOSTS)
    }

    private fun save(preset: ServicePreset) {
        try {
            providerFromPage(preset)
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
        val model = modelBox?.text?.toString()?.trim().orEmpty()
        // 和默认的一样就不另外记：以后默认的模型名更新了，会跟着走
        prefs.setModelName(preset.id, if (model == preset.defaultModel) "" else model)
        if (preset.id == CUSTOM_ID) prefs.customBaseUrl = urlBox?.text?.toString().orEmpty()
        if (ModelChoice(preset.id, model).supportsFastReplies) {
            quickBox?.let { prefs.fastReplies = it.isChecked }
        }
        prefs.modelService = preset.id
        log.info("用户把模型设成了：${describeChoice(prefs.modelChoice())}")
        app.brain?.modelChanged()
        Toast.makeText(this, getString(R.string.model_saved, describeChoice(prefs.modelChoice())), Toast.LENGTH_SHORT).show()
        rebuild()
    }

    private fun useMock() {
        app.prefs.modelService = MOCK_ID
        log.info("用户换回了测试后端")
        app.brain?.modelChanged()
        rebuild()
    }

    private fun clearKey(preset: ServicePreset) {
        app.keys.clear(preset.id)
        // 正在用的就是这一家：没有密钥就用不了了，让后台服务知道
        if (app.prefs.modelService == preset.id) app.brain?.modelChanged()
        Toast.makeText(this, R.string.model_key_cleared, Toast.LENGTH_SHORT).show()
        rebuild()
    }

    /** 向服务端要一份模型列表，看地址和密钥对不对。在后台线程里做，不卡界面。 */
    private fun test(preset: ServicePreset) {
        val provider = try {
            providerFromPage(preset)
        } catch (error: LlmProviderError) {
            showResult(getString(R.string.model_test_failed, error.message), R.color.ati_error)
            return
        }
        testing?.cancel()
        val cancel = CancelToken()
        testing = cancel
        showResult(getString(R.string.model_testing), R.color.ati_dim)
        log.info("用户点了「试一下」：${preset.id}")
        val pool = worker ?: Executors.newSingleThreadExecutor { task -> Thread(task, "ati-model-test") }.also { worker = it }
        pool.execute {
            val outcome = try {
                Result.success(provider.listModels(cancel))
            } catch (error: LlmProviderError) {
                Result.failure(error)
            } catch (error: Exception) {
                Result.failure(LlmProviderError(error.message ?: error.javaClass.simpleName))
            }
            handler.post {
                if (cancel.cancelled || testing !== cancel) return@post
                testing = null
                outcome.fold(
                    onSuccess = { names ->
                        log.info("「试一下」连上了，服务端列出了 ${names.size} 个模型")
                        showResult(
                            getString(R.string.model_test_ok, names.size),
                            R.color.ati_ok,
                            names.take(MAX_LISTED_MODELS),
                        )
                    },
                    onFailure = { error ->
                        log.warning("「试一下」没连上：${error.message}")
                        showResult(getString(R.string.model_test_failed, error.message), R.color.ati_error)
                    },
                )
            }
        }
    }

    private companion object {
        const val STATE_SELECTED = "selected"

        /** 服务端列出来的模型最多显示这么多个（有的服务有好几百个）。 */
        const val MAX_LISTED_MODELS = 60
    }
}
