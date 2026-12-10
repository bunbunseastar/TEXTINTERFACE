package ati.app

import android.app.Activity
import android.os.Bundle
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import android.graphics.Typeface
import ati.core.actions.ActionExecutor
import ati.core.actions.ActionFormatError
import ati.core.actions.ActionResult
import ati.core.actions.Limits
import ati.core.actions.Status as ActionStatus
import ati.core.json.Json

/**
 * 动作测试页。
 *
 * 这一页让用户（和开发的人）手动发动作指令，看悬浮窗是不是照着做、不该做的是不是被拦下来；
 * 也是用户开关「她可以用哪些动作」的地方。
 *
 * 这里发的指令和模型发的走同一条路（[ActionDesk]），没有后门。
 * 现成按钮里的话前面都带着「[测试]」：那是程序替她说的测试用语，不是她说的话。
 */
class ActionTestActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }

    private lateinit var headline: TextView
    private lateinit var content: LinearLayout
    private lateinit var jsonBox: EditText
    private lateinit var resultsBox: LinearLayout
    private lateinit var permissionsBox: LinearLayout

    /** 现在连着的那一个；她退出又回来以后会换成新的。 */
    private var desk: ActionDesk? = null

    /** 最近的结果，最新的在最前面。 */
    private val results = ArrayList<ActionResult>()
    private var busyAction: String? = null
    private var formatError: String? = null

    private val statusListener = Status.Listener { sync() }

    private val executorListener = object : ActionExecutor.Listener {
        override fun actionStarted(batchId: Int, index: Int, action: String) {
            busyAction = action
            showHeadline()
        }

        override fun actionFinished(result: ActionResult) {
            busyAction = null
            results.add(0, result)
            while (results.size > MAX_RESULTS) results.removeAt(results.size - 1)
            showResults()
            showHeadline()
        }

        override fun idle() {
            busyAction = null
            showHeadline()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // 顶上固定的一条：标题、返回、现在在做什么
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(14), dp(20), dp(12))
        }
        val titleRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        titleRow.addView(
            textLine(getString(R.string.test_title), 18f, R.color.ati_text),
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
        )
        titleRow.addView(smallButton(getString(R.string.test_back)) { finish() })
        top.addView(titleRow)
        top.addView(spacer(8))
        headline = textLine("", 13f, R.color.ati_dim)
        top.addView(headline)

        content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(4), dp(20), dp(260)) // 底下多留一截：她的窗口挡着的时候，能把内容滑到窗口上面来
        }
        val scroll = ScrollView(this).apply {
            isFillViewport = true
            isFocusable = false
            addView(content, MATCH_PARENT, WRAP_CONTENT)
        }

        val page = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(top, MATCH_PARENT, WRAP_CONTENT)
            addView(View(context).apply { setBackgroundColor(getColor(R.color.ati_line)) }, MATCH_PARENT, dp(1))
            addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        }
        // 界面会铺到状态栏和导航条底下，把内容让出来；键盘弹出时底下也让出来
        page.setOnApplyWindowInsetsListener { view, insets ->
            val edges = systemEdges(insets, withKeyboard = true)
            view.setPadding(edges.left, edges.top, edges.right, edges.bottom)
            insets
        }
        setContentView(page)

        jsonBox = EditText(this).apply {
            typeface = Typeface.MONOSPACE
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            setTextColor(getColor(R.color.ati_text))
            background = boxBackground()
            setPadding(dp(12), dp(10), dp(12), dp(10))
            gravity = Gravity.TOP or Gravity.START
            minLines = 4
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or
                InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            setHorizontallyScrolling(false)
            setText(EXAMPLE_JSON)
        }
        resultsBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        permissionsBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }

        log.info("打开了动作测试页")
    }

    override fun onStart() {
        super.onStart()
        app.status.addListener(statusListener)
        sync(force = true)
    }

    override fun onStop() {
        app.status.removeListener(statusListener)
        attach(null)
        super.onStop()
    }

    /** 跟上她现在的状态：在不在、暂停没有。她不在和在的时候，页面内容不一样。 */
    private fun sync(force: Boolean = false) {
        val current = app.actionDesk
        val changed = current !== desk
        attach(current)
        if (changed || force) rebuild()
        showHeadline()
    }

    private fun attach(next: ActionDesk?) {
        if (next === desk) return
        desk?.executor?.removeListener(executorListener)
        desk = next
        busyAction = next?.executor?.currentAction
        next?.executor?.addListener(executorListener)
    }

    // ---- 页面 ----

    private fun rebuild() {
        content.removeAllViews()
        val desk = desk
        if (desk == null) {
            content.addView(spacer(16))
            content.addView(textLine(getString(R.string.test_absent), 14f, R.color.ati_dim))
            return
        }

        content.addView(spacer(12))
        content.addView(textLine(getString(R.string.test_intro), 12f, R.color.ati_dim))

        // 现成的动作
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.test_section_presets), 16f, R.color.ati_text))
        content.addView(spacer(4))
        content.addView(textLine(getString(R.string.test_presets_note), 12f, R.color.ati_dim))
        for (group in presetGroups(desk)) {
            content.addView(spacer(14))
            content.addView(textLine(group.title, 13f, R.color.ati_dim))
            content.addView(spacer(8))
            content.addView(
                buttonGrid(
                    2,
                    group.presets.map { preset ->
                        gridButton(preset.label) {
                            val json = preset.json()
                            jsonBox.setText(json)
                            run(json)
                        }
                    },
                )
            )
        }

        // 自己写指令
        content.addView(spacer(26))
        content.addView(textLine(getString(R.string.test_section_json), 16f, R.color.ati_text))
        content.addView(spacer(4))
        content.addView(textLine(getString(R.string.test_json_note), 12f, R.color.ati_dim))
        content.addView(spacer(10))
        content.addView(jsonBox, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        content.addView(spacer(10))
        content.addView(
            buttonRow(
                textButton(getString(R.string.test_run)) { run(jsonBox.text.toString()) },
                textButton(getString(R.string.test_cancel_all)) { cancelAll() },
            )
        )

        // 结果
        content.addView(spacer(26))
        content.addView(textLine(getString(R.string.test_section_results), 16f, R.color.ati_text))
        content.addView(spacer(8))
        content.addView(resultsBox)
        showResults()

        // 权限开关
        content.addView(spacer(26))
        content.addView(textLine(getString(R.string.test_section_permissions), 16f, R.color.ati_text))
        content.addView(spacer(4))
        content.addView(textLine(getString(R.string.test_permissions_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        content.addView(permissionsBox)
        showPermissions()

        // 上限
        content.addView(spacer(26))
        content.addView(textLine(getString(R.string.test_section_limits), 16f, R.color.ati_text))
        content.addView(spacer(4))
        content.addView(textLine(getString(R.string.test_limits_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        content.addView(textLine(describeLimits(desk.permissions.limits), 13f, R.color.ati_text))
    }

    private fun showHeadline() {
        val desk = desk
        val error = formatError
        val last = results.firstOrNull()
        val busy = busyAction
        val (text, color) = when {
            desk == null -> getString(R.string.test_absent) to R.color.ati_dim
            app.status.paused -> getString(R.string.test_paused) to R.color.ati_warn
            busy != null -> {
                val waiting = desk.executor.pendingCount - 1
                val line = if (waiting > 0) getString(R.string.test_busy_more, busy, waiting)
                else getString(R.string.test_busy, busy)
                line to R.color.ati_text
            }
            error != null -> getString(R.string.test_format_error, error) to R.color.ati_warn
            last != null -> getString(R.string.test_last, last.action.ifEmpty { "?" }, statusWord(last.status)) to
                statusColor(last.status)
            else -> getString(R.string.test_idle_empty) to R.color.ati_dim
        }
        headline.text = text
        headline.setTextColor(getColor(color))
    }

    private fun showResults() {
        resultsBox.removeAllViews()
        val error = formatError
        if (error != null) {
            resultsBox.addView(textLine(getString(R.string.test_format_error, error), 13f, R.color.ati_warn))
            resultsBox.addView(spacer(10))
        }
        if (results.isEmpty()) {
            if (error == null) resultsBox.addView(textLine(getString(R.string.test_results_empty), 13f, R.color.ati_dim))
            return
        }
        for (result in results) {
            resultsBox.addView(
                textLine(
                    getString(
                        R.string.test_result_line,
                        result.batchId, result.index + 1, result.action.ifEmpty { "?" }, statusWord(result.status),
                    ),
                    13f, statusColor(result.status),
                )
            )
            val detail = StringBuilder()
            detail.append(getString(R.string.test_result_code, result.message, result.code, result.durationMs))
            val data = result.data
            if (!data.isNullOrEmpty()) detail.append('\n').append(Json.write(data))
            resultsBox.addView(textLine(detail, 12f, R.color.ati_dim))
            resultsBox.addView(spacer(10))
        }
        resultsBox.addView(
            buttonRow(
                smallButton(getString(R.string.test_clear_results)) {
                    results.clear()
                    formatError = null
                    showResults()
                    showHeadline()
                }
            )
        )
    }

    private fun showPermissions() {
        permissionsBox.removeAllViews()
        val desk = desk ?: return
        for (spec in desk.registry) {
            val allowed = desk.permissions.isEnabled(spec.name)
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(0, dp(7), 0, dp(7))
            }
            val words = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
            words.addView(textLine(spec.name, 14f, if (allowed) R.color.ati_text else R.color.ati_dim))
            words.addView(textLine(spec.description, 12f, R.color.ati_dim))
            row.addView(words, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            val toggle = smallButton(getString(if (allowed) R.string.test_allowed else R.string.test_not_allowed)) {
                desk.setAllowed(spec.name, !allowed)
                showPermissions()
            }
            toggle.setTextColor(getColor(if (allowed) R.color.ati_ok else R.color.ati_warn))
            val params = LinearLayout.LayoutParams(dp(84), WRAP_CONTENT)
            params.marginStart = dp(10)
            row.addView(toggle, params)
            permissionsBox.addView(row)
        }
    }

    // ---- 发指令 ----

    private fun run(json: String) {
        val desk = desk
        if (desk == null) {
            Toast.makeText(this, R.string.test_absent, Toast.LENGTH_SHORT).show()
            return
        }
        formatError = null
        try {
            desk.submitJson(json)
        } catch (error: ActionFormatError) {
            formatError = error.message
        }
        showResults()
        showHeadline()
    }

    private fun cancelAll() {
        val desk = desk ?: return
        val count = desk.cancelAll()
        val text = if (count > 0) getString(R.string.test_cancelled, count) else getString(R.string.test_nothing_to_cancel)
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
    }

    // ---- 说法 ----

    private fun statusWord(status: ActionStatus): String = getString(
        when (status) {
            ActionStatus.OK -> R.string.test_status_ok
            ActionStatus.INVALID -> R.string.test_status_invalid
            ActionStatus.DENIED -> R.string.test_status_denied
            ActionStatus.CANCELLED -> R.string.test_status_cancelled
            ActionStatus.ERROR -> R.string.test_status_error
        }
    )

    private fun statusColor(status: ActionStatus): Int = when (status) {
        ActionStatus.OK -> R.color.ati_ok
        ActionStatus.INVALID, ActionStatus.DENIED -> R.color.ati_warn
        ActionStatus.CANCELLED -> R.color.ati_dim
        ActionStatus.ERROR -> R.color.ati_error
    }

    private fun describeLimits(limits: Limits): String = listOf(
        "窗口最大：${limits.maxWindowWidth}×${limits.maxWindowHeight} dp（屏幕放不下这么大时，以屏幕为准）",
        "窗口最小：${ati.app.body.TerminalWindow.MIN_WIDTH_DP}×${ati.app.body.TerminalWindow.MIN_HEIGHT_DP} dp",
        "字号：${limits.minFontSize}–${limits.maxFontSize} sp；喊一句最大 ${limits.maxShoutFontSize} sp",
        "窗口最淡：${plain(limits.minOpacity)}（1 是完全不透明）",
        "一次最多等：${plain(limits.maxWaitSeconds)} 秒",
        "一段话最长：${limits.maxTextLength} 个字",
        "她自己指定打字速度时，最快每秒 ${plain(limits.maxTypingSpeed)} 个字",
        "每分钟最多做 ${limits.maxActionsPerMinute} 个动作；最多排队 ${limits.maxQueueLength} 个",
        "你收起窗口以后，她能不能自己再出来：" + if (limits.allowReappearAfterUserClose) "能" else "不能",
        "她收起的窗口被你连着打开 ${limits.hideTimesBeforeWait} 次以后，" +
            "${limits.hideWaitAfterUserMinutes} 分钟里她不能再收",
    ).joinToString("\n") { "· $it" }

    private fun plain(value: Double): String =
        if (value == Math.floor(value) && Math.abs(value) < 1e9) value.toLong().toString() else value.toString()

    // ---- 小零件 ----

    private fun smallButton(label: String, onClick: () -> Unit): TextView =
        textButton(label, sizeSp = 13f, onClick = onClick).apply { setPadding(dp(12), dp(7), dp(12), dp(7)) }

    private fun gridButton(label: String, onClick: () -> Unit): TextView =
        textButton(label, sizeSp = 13f, onClick = onClick).apply { setPadding(dp(8), dp(10), dp(8), dp(10)) }

    // ---- 现成的动作 ----

    private class Preset(val label: String, val json: () -> String)

    private class PresetGroup(val title: String, val presets: List<Preset>)

    private fun fixed(label: String, json: String) = Preset(label) { json }

    private fun presetGroups(desk: ActionDesk): List<PresetGroup> = listOf(
        PresetGroup(
            "打字",
            listOf(
                fixed("打一句话", """{"action": "type_text", "params": {"text": "[测试] 这是逐字打出来的一句话。"}}"""),
                fixed("整段一下子出现", """{"action": "append_text", "params": {"text": "[测试] 这一段是一下子出现的。"}}"""),
                fixed("打得很快", """{"action": "type_text", "params": {"text": "[测试] 这一句打得比平时快得多。", "speed": 20}}"""),
                fixed("清屏", """{"action": "clear_text"}"""),
            ),
        ),
        PresetGroup(
            "字号和颜色（只管之后打出来的字，所以后面跟着一句话）",
            listOf(
                fixed(
                    "大字",
                    """[{"action": "set_font_size", "params": {"size": 20}},
 {"action": "type_text", "params": {"text": "[测试] 这一句是 20 号字。"}}]""",
                ),
                fixed(
                    "小字",
                    """[{"action": "set_font_size", "params": {"size": 10}},
 {"action": "type_text", "params": {"text": "[测试] 这一句是 10 号字。"}}]""",
                ),
                fixed(
                    "琥珀色",
                    """[{"action": "set_text_color", "params": {"color": "#ffb454"}},
 {"action": "type_text", "params": {"text": "[测试] 这一句是琥珀色的。"}}]""",
                ),
                fixed(
                    "蓝色",
                    """[{"action": "set_text_color", "params": {"color": "#7fb8ff"}},
 {"action": "type_text", "params": {"text": "[测试] 这一句是蓝色的。"}}]""",
                ),
                fixed(
                    "字号颜色回到默认",
                    """[{"action": "set_font_size", "params": {"size": 13}},
 {"action": "set_text_color", "params": {"color": "#b8e6bd"}},
 {"action": "type_text", "params": {"text": "[测试] 字号和颜色回到默认了。"}}]""",
                ),
            ),
        ),
        PresetGroup(
            "选项和小图（点了以后，像你发了一条消息一样交给她）",
            listOf(
                fixed(
                    "给两个选项",
                    """[{"action": "type_text", "params": {"text": "[测试] 选一个："}},
 {"action": "offer_choices", "params": {"options": ["好", "不好"]}}]""",
                ),
                fixed(
                    "画一颗心（能点）",
                    """{"action": "draw_picture", "params": {"rows": [".11.11.", "1111111", "1111111", ".11111.", "..111..", "...1..."], "colors": ["#ff6b81"], "clickable": true, "label": "[测试] 一颗心"}}""",
                ),
                fixed(
                    "画一个小人（不能点）",
                    """{"action": "draw_picture", "params": {"rows": [".11.", ".11.", "2222", ".22.", ".3.3"], "colors": ["#ffd9b3", "#7fb8ff", "#5d6b63"]}}""",
                ),
                fixed("收回选项", """{"action": "withdraw_choices"}"""),
            ),
        ),
        PresetGroup(
            "移动",
            listOf(
                fixed("移到左上角", """{"action": "move_window", "params": {"x": 8, "y": 8}}"""),
                Preset("移到正中间") {
                    val controller = desk.body.windowController
                    val area = controller.workArea()
                    val window = controller.state()
                    val x = (area.width - window.width) / 2
                    val y = (area.height - window.height) / 2
                    """{"action": "move_window", "params": {"x": $x, "y": $y}}"""
                },
                fixed("移到右下角（故意写出界）", """{"action": "move_window", "params": {"x": 9999, "y": 9999}}"""),
            ),
        ),
        PresetGroup(
            "大小和浓淡",
            listOf(
                fixed("变大", """{"action": "resize_window", "params": {"width": 340, "height": 320}}"""),
                fixed("变小", """{"action": "resize_window", "params": {"width": 200, "height": 150}}"""),
                fixed("回到默认大小", """{"action": "resize_window", "params": {"width": 280, "height": 210}}"""),
                fixed(
                    "大到出界（故意），3 秒后变回来",
                    """[{"action": "resize_window", "params": {"width": 5000, "height": 5000}},
 {"action": "wait", "params": {"seconds": 3}},
 {"action": "resize_window", "params": {"width": 280, "height": 210}}]""",
                ),
                fixed("变淡", """{"action": "set_opacity", "params": {"opacity": 0.5}}"""),
                fixed("淡到看不见（故意）", """{"action": "set_opacity", "params": {"opacity": 0}}"""),
                fixed("不透明", """{"action": "set_opacity", "params": {"opacity": 1}}"""),
            ),
        ),
        PresetGroup(
            "抖一下、喊一句",
            listOf(
                fixed("抖一下", """{"action": "wiggle", "params": {"kind": "shake", "times": 2}}"""),
                fixed("跳一下", """{"action": "wiggle", "params": {"kind": "jump", "times": 2}}"""),
                fixed("喊一句", """{"action": "shout", "params": {"text": "[测试] 喂！", "size": 36}}"""),
            ),
        ),
        PresetGroup(
            "收起和出来",
            listOf(
                fixed(
                    "收起，5 秒后自己出来",
                    """[{"action": "hide_window"},
 {"action": "wait", "params": {"seconds": 5}},
 {"action": "show_window"}]""",
                ),
                fixed("只收起（要你自己点「打开窗口」）", """{"action": "hide_window"}"""),
                fixed("让她自己出来", """{"action": "show_window"}"""),
            ),
        ),
        PresetGroup(
            "连着做、看状态",
            listOf(
                fixed(
                    "一串动作连着做",
                    """[{"action": "type_text", "params": {"text": "[测试] 先说一句，"}},
 {"action": "move_window", "params": {"x": 8, "y": 8}},
 {"action": "wiggle", "params": {"kind": "jump", "times": 1}},
 {"action": "wait", "params": {"seconds": 1}},
 {"action": "type_text", "params": {"text": "[测试] 换了个地方再说一句。"}}]""",
                ),
                fixed(
                    "等 20 秒（用来试「全部取消」和暂停）",
                    """[{"action": "wait", "params": {"seconds": 20}},
 {"action": "type_text", "params": {"text": "[测试] 等完了。"}}]""",
                ),
                fixed("看窗口现在的状态", """{"action": "observe_body"}"""),
            ),
        ),
        PresetGroup(
            "故意发错的（应该被拦下来）",
            listOf(
                fixed("没有登记过的动作", """{"action": "open_camera"}"""),
                fixed("参数写错", """{"action": "set_font_size", "params": {"size": "很大"}}"""),
                fixed("多写了不认识的参数", """{"action": "clear_text", "params": {"all": true}}"""),
                fixed("不是 JSON", """把窗口挪到左边"""),
            ),
        ),
    )

    private companion object {
        const val MAX_RESULTS = 40

        const val EXAMPLE_JSON = """{"action": "type_text", "params": {"text": "[测试] 你好。"}}"""
    }
}
