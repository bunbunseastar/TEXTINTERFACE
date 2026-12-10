package ati.app

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.LinearLayout
import ati.core.agent.CAPABILITY_LEVELS
import ati.core.agent.CAPABILITY_NAMES
import ati.core.agent.CapabilityManager
import ati.core.agent.FEEL_EMOTION
import ati.core.agent.SCHEDULE_WAKE
import ati.core.emotion.GO_TO_SLEEP
import ati.core.memory.MEMORY_ACTION_NAMES

/**
 * 「能力」页：现在开放给她哪些能力。
 *
 * 等级只是几组预设（L0 只能打字……L4 全部），不是好感度，也不是技能树；每一项都可以单独开放、收回。
 * 这里改的是用户自己的设置（存的是「收回了哪些」），她不能通过任何动作改它。她不在的时候也能改，下次打开时生效。
 */
class CapabilityActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }
    private lateinit var content: LinearLayout
    private val listener = CapabilityManager.Listener { rebuild() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, column) = settingsPage(getString(R.string.capability_title))
        content = column
        setContentView(page)
        log.info("打开了能力页")
    }

    override fun onResume() {
        super.onResume()
        app.capabilities.addListener(listener)
        rebuild()
    }

    override fun onPause() {
        app.capabilities.removeListener(listener)
        super.onPause()
    }

    private fun rebuild() {
        val capabilities = app.capabilities
        content.removeAllViews()
        content.addView(textLine(getString(R.string.capability_intro), 14f, R.color.ati_dim))
        content.addView(spacer(14))
        content.addView(textLine(getString(R.string.capability_now, capabilities.describe()), 15f, R.color.ati_text))

        // 按等级
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.capability_section_levels), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.capability_levels_note), 12f, R.color.ati_dim))
        val current = capabilities.level()
        for (level in CAPABILITY_LEVELS) {
            content.addView(spacer(10))
            val label = getString(R.string.capability_level_button, level.key, level.name) +
                if (level.key == current) getString(R.string.capability_level_current) else ""
            content.addView(
                buttonRow(
                    textButton(label) {
                        capabilities.setLevel(level.key)
                        log.info("用户把能力设成了 ${level.key}")
                    }
                )
            )
            content.addView(spacer(4))
            content.addView(textLine(level.description, 12f, R.color.ati_dim))
        }

        // 逐项
        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.capability_section_each), 16f, R.color.ati_text))
        val memoryOff = app.status.running && app.memory.service == null
        for (level in CAPABILITY_LEVELS) {
            content.addView(spacer(14))
            content.addView(textLine("${level.key} ${level.name}", 14f, R.color.ati_dim))
            for (name in level.capabilities) {
                content.addView(spacer(8))
                content.addView(row(capabilities, name, memoryOff), MATCH_PARENT, WRAP_CONTENT)
            }
        }
    }

    /** 一项能力：左边是名字和现在怎么样，右边是「收回」或者「开放」。 */
    private fun row(capabilities: CapabilityManager, name: String, memoryOff: Boolean): LinearLayout {
        val granted = capabilities.isGranted(name)
        val texts = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val state = getString(if (granted) R.string.capability_granted else R.string.capability_revoked)
        texts.addView(
            textLine("${CAPABILITY_NAMES[name] ?: name}  ·  $state", 14f, if (granted) R.color.ati_text else R.color.ati_warn)
        )
        val notes = ArrayList<String>()
        // 另一道门关着：照实说，免得以为这里开了就能用
        if (granted && app.prefs.actionAllowed(name) == false) notes.add(getString(R.string.capability_off_in_test))
        if (granted && memoryOff && name in MEMORY_ACTION_NAMES) notes.add(getString(R.string.capability_no_memory))
        when (name) {
            SCHEDULE_WAKE -> notes.add(getString(R.string.capability_note_schedule))
            FEEL_EMOTION -> notes.add(getString(R.string.capability_note_feel))
            GO_TO_SLEEP -> notes.add(getString(R.string.capability_note_sleep))
        }
        for (note in notes) texts.addView(textLine(note, 12f, R.color.ati_dim))

        val button = textButton(getString(if (granted) R.string.capability_revoke else R.string.capability_grant), 13f) {
            capabilities.setGranted(name, !granted)
            // 日志里只记是哪一项（能力的名字是程序定的，不是谁说的话）
            log.info("用户${if (granted) "收回" else "开放"}了能力 $name")
        }.apply { setPadding(dp(14), dp(8), dp(14), dp(8)) }

        return LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(texts, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            addView(button, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = dp(10) })
        }
    }
}
