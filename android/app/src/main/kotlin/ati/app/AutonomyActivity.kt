package ati.app

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Toast
import ati.core.agent.AutonomySettings
import ati.core.agent.DND_UNTIL_TURNED_OFF
import ati.core.agent.Scheduler
import ati.core.agent.WakeNote
import ati.core.agent.formatDuration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * 「自主活动」页：没有人理她的时候，她自己醒不醒、多久醒一次、一天最多几次；免打扰；
 * 以及怎么让系统别把后台的她关掉。
 *
 * 这一页只是看现状、改设置：什么时候叫醒她由后台服务里的调度器（core 的 Scheduler）决定，
 * 醒来以后做什么由模型决定。她不在的时候，设置照样能改，存下来等下次打开时生效。
 */
class AutonomyActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }

    /** 会跟着现状变的几块：每次变了只重搭它们，不碰下面正在填的输入框。 */
    private lateinit var statusBox: LinearLayout
    private lateinit var journalBox: LinearLayout

    /** 「最近几次」是不是展开成全部了。 */
    private var journalAll = false
    private lateinit var switchBox: LinearLayout
    private lateinit var dndBox: LinearLayout
    private lateinit var batteryBox: LinearLayout
    private lateinit var problemBox: LinearLayout

    private lateinit var minBox: EditText
    private lateinit var usualBox: EditText
    private lateinit var maxBox: EditText
    private lateinit var budgetBox: EditText

    /** 现在盯着的那个调度器（她在的时候才有）。 */
    private var watching: Scheduler? = null
    private val schedulerListener = object : Scheduler.Listener {
        override fun statusChanged() = refresh()
    }
    private val statusListener = Status.Listener { attach() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, content) = settingsPage(getString(R.string.autonomy_title))
        setContentView(page)

        content.addView(textLine(getString(R.string.autonomy_intro), 14f, R.color.ati_dim))

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.autonomy_section_now), 16f, R.color.ati_text))
        content.addView(spacer(6))
        statusBox = box()
        content.addView(statusBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.autonomy_section_journal), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.autonomy_journal_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        journalBox = box()
        content.addView(journalBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.autonomy_section_switch), 16f, R.color.ati_text))
        content.addView(spacer(6))
        switchBox = box()
        content.addView(switchBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.autonomy_section_dnd), 16f, R.color.ati_text))
        content.addView(spacer(6))
        dndBox = box()
        content.addView(dndBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.autonomy_section_pace), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.autonomy_pace_note), 14f, R.color.ati_dim))
        val settings = app.prefs.autonomySettings()
        minBox = numberRow(content, R.string.autonomy_min, minutes(settings.minWakeSeconds))
        usualBox = numberRow(content, R.string.autonomy_usual, minutes(settings.defaultWakeSeconds))
        maxBox = numberRow(content, R.string.autonomy_max, minutes(settings.maxWakeSeconds))
        content.addView(spacer(14))
        content.addView(textLine(getString(R.string.autonomy_budget_note), 14f, R.color.ati_dim))
        budgetBox = numberRow(content, R.string.autonomy_budget, settings.dailyCallBudget)
        problemBox = box()
        content.addView(problemBox)
        content.addView(spacer(12))
        content.addView(buttonRow(textButton(getString(R.string.autonomy_save)) { savePace() }))

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.autonomy_section_battery), 16f, R.color.ati_text))
        content.addView(spacer(6))
        batteryBox = box()
        content.addView(batteryBox)

        log.info("打开了自主活动页")
    }

    override fun onResume() {
        super.onResume()
        app.status.addListener(statusListener)
        app.wakeJournal.onChanged = { showJournal() }
        attach()
    }

    override fun onPause() {
        app.status.removeListener(statusListener)
        app.wakeJournal.onChanged = null
        watching?.removeListener(schedulerListener)
        watching = null
        super.onPause()
    }

    /** 盯上现在的调度器（她刚出现、刚退出时会换）。 */
    private fun attach() {
        val current = app.scheduler
        if (current !== watching) {
            watching?.removeListener(schedulerListener)
            current?.addListener(schedulerListener)
            watching = current
        }
        refresh()
    }

    // ---- 跟着现状变的几块 ----

    private fun refresh() {
        showStatus()
        showJournal()
        showSwitches()
        showDnd()
        showBattery()
    }

    private fun showStatus() {
        statusBox.removeAllViews()
        val scheduler = watching
        if (scheduler == null) {
            statusBox.addView(textLine(getString(R.string.autonomy_absent), 14f, R.color.ati_dim))
            return
        }
        val status = scheduler.status()
        val nextAt = status.nextWakeAtMs
        val blocked = status.blocked
        val line = when {
            blocked != null -> getString(R.string.autonomy_now_blocked, blockedText(blocked))
            status.waitingForUser -> getString(R.string.autonomy_now_waiting)
            nextAt != null -> {
                val left = maxOf(0.0, (nextAt - System.currentTimeMillis()) / 1000.0)
                getString(R.string.autonomy_now_next, clock(nextAt), formatDuration(left))
            }
            else -> getString(R.string.autonomy_now_busy)
        }
        statusBox.addView(textLine(line, 14f, if (blocked != null) R.color.ati_warn else R.color.ati_dim))
        val used = if (status.dailyBudget > 0) {
            getString(R.string.autonomy_used, status.callsToday, status.dailyBudget)
        } else {
            getString(R.string.autonomy_used_unlimited, status.callsToday)
        }
        statusBox.addView(textLine(used, 14f, R.color.ati_dim))
        statusBox.addView(spacer(12))
        statusBox.addView(buttonRow(textButton(getString(R.string.autonomy_wake_now)) { wakeNow() }))
        statusBox.addView(spacer(8))
        statusBox.addView(textLine(getString(R.string.autonomy_wake_now_note), 12f, R.color.ati_dim))
    }

    /** 最近几次「该自己醒来了」各自怎么样了。最近的在最上面。 */
    private fun showJournal() {
        journalBox.removeAllViews()
        val notes = app.wakeJournal.recent()
        if (notes.isEmpty()) {
            journalBox.addView(textLine(getString(R.string.autonomy_journal_empty), 13f, R.color.ati_dim))
            return
        }
        val shown = if (journalAll) notes else notes.take(JOURNAL_SHORT)
        for ((index, note) in shown.withIndex()) {
            if (index > 0) journalBox.addView(spacer(8))
            val at = JOURNAL_CLOCK.format(Instant.ofEpochMilli(note.atMs).atZone(ZoneId.systemDefault()))
            val (head, color) = when (note.kind) {
                WakeNote.WOKE -> getString(R.string.autonomy_journal_woke, note.why) to R.color.ati_text
                WakeNote.BLOCKED -> getString(R.string.autonomy_journal_blocked, note.why) to R.color.ati_warn
                WakeNote.SCREEN_OFF -> getString(R.string.autonomy_journal_screen) to R.color.ati_warn
                else -> note.why to R.color.ati_dim
            }
            journalBox.addView(textLine("$at  $head", 13f, color))
            if (note.kind == WakeNote.WOKE) {
                val outcome = note.outcome.ifEmpty { getString(R.string.autonomy_journal_pending) }
                journalBox.addView(textLine("→ $outcome", 13f, R.color.ati_dim))
            } else if (note.kind == WakeNote.TALKED && note.outcome.isNotEmpty()) {
                journalBox.addView(textLine("→ ${note.outcome}", 13f, R.color.ati_dim))
            }
        }
        if (notes.size > JOURNAL_SHORT) {
            journalBox.addView(spacer(10))
            val label = if (journalAll) getString(R.string.autonomy_journal_less) else getString(R.string.autonomy_journal_more, notes.size)
            journalBox.addView(
                buttonRow(
                    textButton(label, 13f) {
                        journalAll = !journalAll
                        showJournal()
                    }
                )
            )
        }
    }

    private fun showSwitches() {
        switchBox.removeAllViews()
        val settings = app.prefs.autonomySettings()
        switchBox.addView(
            textLine(getString(if (settings.enabled) R.string.autonomy_on else R.string.autonomy_off), 14f, R.color.ati_dim)
        )
        switchBox.addView(spacer(10))
        switchBox.addView(
            buttonRow(
                textButton(getString(if (settings.enabled) R.string.autonomy_turn_off else R.string.autonomy_turn_on)) {
                    apply(settings.copy(enabled = !settings.enabled))
                    log.info("用户把自主活动${if (settings.enabled) "关掉" else "打开"}了")
                }
            )
        )
        switchBox.addView(spacer(16))
        switchBox.addView(
            textLine(
                getString(if (settings.wakeOnStart) R.string.autonomy_start_on else R.string.autonomy_start_off),
                14f, R.color.ati_dim,
            )
        )
        switchBox.addView(spacer(10))
        switchBox.addView(
            buttonRow(
                textButton(getString(if (settings.wakeOnStart) R.string.autonomy_start_turn_off else R.string.autonomy_start_turn_on)) {
                    apply(settings.copy(wakeOnStart = !settings.wakeOnStart))
                }
            )
        )
    }

    private fun showDnd() {
        dndBox.removeAllViews()
        val until = dndUntil()
        val line = when (until) {
            null -> getString(R.string.autonomy_dnd_off)
            DND_UNTIL_TURNED_OFF -> getString(R.string.autonomy_dnd_forever)
            else -> getString(R.string.autonomy_dnd_until, clock(until))
        }
        dndBox.addView(textLine(line, 14f, if (until == null) R.color.ati_dim else R.color.ati_warn))
        dndBox.addView(spacer(10))
        if (until == null) {
            dndBox.addView(
                buttonRow(
                    textButton(getString(R.string.autonomy_dnd_1h)) { setDnd(60.0) },
                    textButton(getString(R.string.autonomy_dnd_8h)) { setDnd(480.0) },
                )
            )
            dndBox.addView(spacer(8))
            dndBox.addView(buttonRow(textButton(getString(R.string.autonomy_dnd_manual)) { setDnd(null) }))
        } else {
            dndBox.addView(buttonRow(textButton(getString(R.string.autonomy_dnd_clear)) { clearDnd() }))
        }
        dndBox.addView(spacer(8))
        dndBox.addView(textLine(getString(R.string.autonomy_dnd_note), 12f, R.color.ati_dim))
    }

    private fun showBattery() {
        batteryBox.removeAllViews()
        batteryBox.addView(textLine(getString(R.string.autonomy_battery_note), 14f, R.color.ati_dim))
        batteryBox.addView(spacer(10))
        val exempt = getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)
        batteryBox.addView(
            textLine(
                getString(if (exempt) R.string.autonomy_battery_free else R.string.autonomy_battery_limited),
                14f, if (exempt) R.color.ati_dim else R.color.ati_warn,
            )
        )
        batteryBox.addView(spacer(12))
        batteryBox.addView(buttonRow(textButton(getString(R.string.autonomy_battery_open)) { openBatterySettings() }))
        batteryBox.addView(spacer(8))
        batteryBox.addView(buttonRow(textButton(getString(R.string.autonomy_app_open)) { openAppSettings() }))
        batteryBox.addView(spacer(12))
        batteryBox.addView(textLine(getString(R.string.autonomy_battery_steps), 13f, R.color.ati_dim))
    }

    // ---- 用户点的 ----

    /** 存下新的设置；她在的话马上生效。 */
    private fun apply(settings: AutonomySettings) {
        app.prefs.setAutonomySettings(settings)
        val scheduler = watching
        if (scheduler != null) scheduler.applySettings(settings) else refresh()
    }

    private fun savePace() {
        problemBox.removeAllViews()
        val min = minBox.text.toString().trim().toIntOrNull()
        val usual = usualBox.text.toString().trim().toIntOrNull()
        val max = maxBox.text.toString().trim().toIntOrNull()
        val budget = budgetBox.text.toString().trim().toIntOrNull()
        val problem = when {
            min == null || usual == null || max == null || budget == null -> getString(R.string.autonomy_problem_blank)
            min < 1 || max > MAX_MINUTES -> getString(R.string.autonomy_problem_range, MAX_MINUTES)
            min > usual || usual > max -> getString(R.string.autonomy_problem_order)
            budget < 0 || budget > AutonomySettings.DAILY_BUDGET_CEILING ->
                getString(R.string.autonomy_problem_budget, AutonomySettings.DAILY_BUDGET_CEILING)
            else -> null
        }
        if (problem != null || min == null || usual == null || max == null || budget == null) {
            problemBox.addView(spacer(8))
            problemBox.addView(textLine(problem ?: getString(R.string.autonomy_problem_blank), 13f, R.color.ati_warn))
            return
        }
        apply(
            app.prefs.autonomySettings().copy(
                minWakeSeconds = min * 60,
                defaultWakeSeconds = usual * 60,
                maxWakeSeconds = max * 60,
                dailyCallBudget = budget,
            )
        )
        log.info("用户改了自主活动的间隔和次数")
        Toast.makeText(this, R.string.autonomy_saved, Toast.LENGTH_SHORT).show()
    }

    private fun wakeNow() {
        val scheduler = watching ?: return
        if (!scheduler.wakeNow()) {
            val reason = scheduler.status().blocked ?: return
            Toast.makeText(this, getString(R.string.autonomy_wake_now_blocked, blockedText(reason)), Toast.LENGTH_LONG).show()
        }
    }

    /** 免打扰到什么时候；没开（或者已经过期）是 null。她不在的时候直接看存着的。 */
    private fun dndUntil(): Long? {
        watching?.let { return it.status().dndUntilMs }
        val stored = app.prefs.autonomyStore.dndUntilMs ?: return null
        return if (stored == DND_UNTIL_TURNED_OFF || stored > System.currentTimeMillis()) stored else null
    }

    private fun setDnd(minutes: Double?) {
        val scheduler = watching
        if (scheduler != null) {
            scheduler.setDoNotDisturb(minutes)
        } else {
            app.prefs.autonomyStore.dndUntilMs =
                if (minutes == null) DND_UNTIL_TURNED_OFF else System.currentTimeMillis() + (minutes * 60_000).toLong()
            refresh()
        }
        log.info("用户开了免打扰")
    }

    private fun clearDnd() {
        val scheduler = watching
        if (scheduler != null) {
            scheduler.clearDoNotDisturb()
        } else {
            app.prefs.autonomyStore.dndUntilMs = null
            refresh()
        }
        log.info("用户关了免打扰")
    }

    private fun openBatterySettings() {
        try {
            startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
        } catch (error: RuntimeException) {
            log.warning("打不开系统的电池优化设置页，改开这个应用的设置页", error)
            openAppSettings()
        }
    }

    private fun openAppSettings() {
        try {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
        } catch (error: RuntimeException) {
            log.warning("打不开这个应用的系统设置页", error)
            Toast.makeText(this, R.string.autonomy_open_failed, Toast.LENGTH_LONG).show()
        }
    }

    // ---- 小零件 ----

    private fun box(): LinearLayout = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }

    /** 一行：左边是说明，右边是填数字的框。 */
    private fun numberRow(parent: LinearLayout, label: Int, value: Int): EditText {
        val input = inputBox("").apply {
            inputType = InputType.TYPE_CLASS_NUMBER
            // 不跟着系统语言换数字的写法：存的时候要原样认回来
            setText(String.format(Locale.ROOT, "%d", value))
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(textLine(getString(label), 14f, R.color.ati_text), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            addView(input, LinearLayout.LayoutParams(dp(96), WRAP_CONTENT))
        }
        parent.addView(spacer(10))
        parent.addView(row, MATCH_PARENT, WRAP_CONTENT)
        return input
    }

    private fun minutes(seconds: Int): Int = maxOf(1, (seconds + 59) / 60)

    private fun clock(atMs: Long): String = CLOCK.format(Instant.ofEpochMilli(atMs).atZone(ZoneId.systemDefault()))

    /** 「现在为什么不会自己醒」：调度器给的原因是写给她和日志看的，这里换成对用户说的话。 */
    private fun blockedText(reason: String): String = when (reason) {
        Scheduler.BLOCK_PAUSED -> getString(R.string.autonomy_blocked_paused)
        Scheduler.BLOCK_DISABLED -> getString(R.string.autonomy_blocked_disabled)
        Scheduler.BLOCK_DND -> getString(R.string.autonomy_blocked_dnd)
        Scheduler.BLOCK_BUDGET -> getString(R.string.autonomy_blocked_budget)
        Scheduler.BLOCK_HIDDEN -> getString(R.string.autonomy_blocked_hidden)
        Scheduler.BLOCK_ASLEEP -> getString(R.string.autonomy_blocked_asleep)
        else -> reason
    }

    private companion object {
        /** 间隔最长填多少分钟（一天）。 */
        const val MAX_MINUTES = AutonomySettings.MAX_WAKE_SECONDS_CEILING / 60

        val CLOCK: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm")

        /** 「最近几次」里的时间：几月几日几点几分 */
        val JOURNAL_CLOCK: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd HH:mm")

        /** 「最近几次」平时只显示这么多笔 */
        const val JOURNAL_SHORT = 8
    }
}
