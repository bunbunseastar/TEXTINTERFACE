package ati.app

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import ati.core.llm.describeChoice

/**
 * 点桌面图标打开的这一页。
 *
 * 做这几件事：带用户把「显示在其他应用上层」和通知两样权限给上；
 * 打开/收起她的窗口、暂停/继续、退出（和通知栏里那几个按钮是一回事）；
 * 看现在用的是哪个模型、哪份人设，自主活动开没开，她现在心情怎么样、睡着没有，
 * 并通往那几个设置页和「记忆」「她的情绪」「能力」页；
 * 显示版本号、复制日志。
 *
 * 这一页自己不拥有她：她在后台服务（[BodyService]）里。这里只是发指令、看状态。
 */
class MainActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }

    private lateinit var column: LinearLayout
    private val statusListener = Status.Listener { rebuild() }

    /** 打开这一页时，权限够了就让她出现；每次打开只自动做一次。 */
    private var autoStartPending = false

    /** 用户被带去系统设置里开悬浮窗权限了，回来以后接着往下走。 */
    private var wentForOverlayPermission = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        autoStartPending = savedInstanceState == null

        column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = dp(24)
            // 底下多留一截：她的窗口挡着的时候，能把最下面的按钮滑到窗口上面来
            setPadding(pad, pad, pad, dp(260))
        }
        val scroll = ScrollView(this).apply {
            isFillViewport = true
            // 整页不当成一个「可选中」的东西，不然接了实体键盘会整页发灰；按钮照常能选
            isFocusable = false
            addView(column, MATCH_PARENT, WRAP_CONTENT)
        }
        // 安卓 15 起界面会铺到状态栏和导航条底下，这里把内容让出来。
        scroll.setOnApplyWindowInsetsListener { view, insets ->
            val edges = systemEdges(insets)
            view.setPadding(edges.left, edges.top, edges.right, edges.bottom)
            insets
        }
        setContentView(scroll)

        app.status.onExit = { finishAndRemoveTask() }
        log.info("打开了主界面")
    }

    override fun onResume() {
        super.onResume()
        app.status.addListener(statusListener)

        val canOverlay = Settings.canDrawOverlays(this)
        if (wentForOverlayPermission) {
            wentForOverlayPermission = false
            log.info("从系统设置回来；悬浮窗权限：${if (canOverlay) "已允许" else "没有允许"}")
            if (canOverlay) autoStartPending = true
        }
        if (autoStartPending && canOverlay && !app.status.running) {
            BodyService.send(this, BodyService.ACTION_START)
        }
        autoStartPending = false
        rebuild()
    }

    override fun onPause() {
        app.status.removeListener(statusListener)
        super.onPause()
    }

    override fun onDestroy() {
        app.status.onExit = null
        super.onDestroy()
    }

    // ---- 界面：每次状态变了就整页重搭一遍（东西很少，不值得做增量） ----

    private fun rebuild() {
        column.removeAllViews()
        val status = app.status
        val canOverlay = Settings.canDrawOverlays(this)

        column.addView(line(getString(R.string.title), 20f, R.color.ati_text))
        column.addView(line(getString(R.string.subtitle), 14f, R.color.ati_dim))
        column.addView(space(24))

        // 她的窗口
        column.addView(line(getString(R.string.section_window), 16f, R.color.ati_text))
        column.addView(space(6))
        when {
            !canOverlay -> {
                column.addView(line(getString(R.string.overlay_needed), 14f, R.color.ati_dim))
                column.addView(space(12))
                column.addView(buttons(button(R.string.overlay_grant) { askOverlayPermission() }))
            }
            !status.running -> {
                column.addView(line(getString(R.string.state_not_running), 14f, R.color.ati_dim))
                column.addView(space(12))
                column.addView(buttons(button(R.string.action_start) { send(BodyService.ACTION_START) }))
            }
            else -> {
                val state = when {
                    status.paused && status.windowShown -> R.string.status_paused
                    status.paused -> R.string.status_paused_hidden
                    status.windowShown -> R.string.status_window_open
                    status.hiddenByHer -> R.string.status_window_hidden_by_her
                    else -> R.string.status_window_hidden
                }
                column.addView(line(getString(state), 14f, R.color.ati_dim))
                if (status.asleep) {
                    // 她自己去睡了：说清楚睡到什么时候，给一个一下就能叫醒的按钮
                    val asleep = app.slumber?.describe()?.let { "$it。" } ?: getString(R.string.status_asleep)
                    column.addView(line(asleep, 14f, R.color.ati_warn))
                    column.addView(space(10))
                    column.addView(buttons(button(R.string.emotion_wake_her) { send(BodyService.ACTION_WAKE_HER) }))
                }
                column.addView(space(12))
                column.addView(
                    buttons(
                        if (status.windowShown) button(R.string.action_hide) { send(BodyService.ACTION_HIDE) }
                        else button(R.string.action_show) { send(BodyService.ACTION_SHOW) },
                        if (status.paused) button(R.string.action_resume) { send(BodyService.ACTION_RESUME) }
                        else button(R.string.action_pause) { send(BodyService.ACTION_PAUSE) },
                        button(R.string.action_exit) { send(BodyService.ACTION_EXIT) },
                    )
                )
            }
        }
        column.addView(space(10))
        column.addView(line(getString(R.string.window_note), 12f, R.color.ati_dim))

        // 她能不能把你收起的窗口自己叫出来（默认不能）
        column.addView(space(16))
        val reappear = app.prefs.allowReappear
        column.addView(line(getString(R.string.reappear_title), 14f, R.color.ati_text))
        column.addView(space(4))
        column.addView(line(getString(R.string.reappear_note), 12f, R.color.ati_dim))
        column.addView(space(6))
        column.addView(
            line(getString(if (reappear) R.string.reappear_on else R.string.reappear_off), 14f, if (reappear) R.color.ati_warn else R.color.ati_dim)
        )
        column.addView(space(10))
        column.addView(
            buttons(button(if (reappear) R.string.reappear_turn_off else R.string.reappear_turn_on) { toggleReappear(!reappear) })
        )

        // 给她看
        column.addView(space(24))
        column.addView(line(getString(R.string.section_show), 16f, R.color.ati_text))
        column.addView(space(6))
        column.addView(line(getString(R.string.show_main_note), 13f, R.color.ati_dim))
        column.addView(space(12))
        column.addView(buttons(
            button(R.string.show_open) { startActivity(Intent(this, ShowActivity::class.java)) },
            button(R.string.camera_open) { startActivity(Intent(this, CameraActivity::class.java)) },
        ))

        // 模型
        column.addView(space(24))
        column.addView(line(getString(R.string.section_model), 16f, R.color.ati_text))
        column.addView(space(6))
        val choice = app.prefs.modelChoice()
        column.addView(line(getString(R.string.model_current, describeChoice(choice)), 14f, R.color.ati_dim))
        if (!choice.isMock && app.keys.get(choice.service) == null) {
            column.addView(line(getString(R.string.model_current_no_key), 13f, R.color.ati_warn))
        }
        column.addView(space(12))
        column.addView(line(getString(R.string.vision_current, describeVision(app.prefs.visionChoice())), 13f, R.color.ati_dim))
        column.addView(space(12))
        column.addView(
            buttons(
                button(R.string.model_open) { startActivity(Intent(this, ModelActivity::class.java)) },
                button(R.string.vision_open) { startActivity(Intent(this, VisionActivity::class.java)) },
            )
        )

        // 人设
        column.addView(space(24))
        column.addView(line(getString(R.string.section_persona), 16f, R.color.ati_text))
        column.addView(space(6))
        val persona = loadPersona(app)
        val personaLabel = getString(if (persona.isExample) R.string.persona_example else R.string.persona_mine)
        val personaName = persona.name
        column.addView(
            line(
                if (personaName != null) getString(R.string.persona_current_named, personaLabel, personaName)
                else getString(R.string.persona_current, personaLabel),
                14f, R.color.ati_dim,
            )
        )
        if (persona.problem != null) {
            column.addView(line(getString(R.string.persona_fallback, persona.problem), 13f, R.color.ati_warn))
        }
        column.addView(space(12))
        column.addView(buttons(button(R.string.persona_open) { startActivity(Intent(this, PersonaActivity::class.java)) }))

        // 记忆
        column.addView(space(24))
        column.addView(line(getString(R.string.section_memory), 16f, R.color.ati_text))
        column.addView(space(6))
        column.addView(line(getString(R.string.memory_summary), 14f, R.color.ati_dim))
        column.addView(space(12))
        column.addView(buttons(button(R.string.memory_open) { startActivity(Intent(this, MemoryActivity::class.java)) }))

        column.addView(space(10))
        column.addView(buttons(textButton("连接电脑") { startActivity(Intent(this, DesktopActivity::class.java)) }))

        // 她的情绪
        column.addView(space(24))
        column.addView(line(getString(R.string.section_emotion), 16f, R.color.ati_text))
        column.addView(space(6))
        val emotion = app.emotion
        column.addView(
            line(emotion?.summary() ?: getString(R.string.emotion_summary_absent), 14f, R.color.ati_dim)
        )
        column.addView(space(12))
        column.addView(buttons(button(R.string.emotion_open) { startActivity(Intent(this, EmotionActivity::class.java)) }))

        // 能力
        column.addView(space(24))
        column.addView(line(getString(R.string.section_capability), 16f, R.color.ati_text))
        column.addView(space(6))
        column.addView(line(getString(R.string.capability_summary, app.capabilities.describe()), 14f, R.color.ati_dim))
        column.addView(space(12))
        column.addView(buttons(button(R.string.capability_open) { startActivity(Intent(this, CapabilityActivity::class.java)) }))

        // 自主活动
        column.addView(space(24))
        column.addView(line(getString(R.string.section_autonomy), 16f, R.color.ati_text))
        column.addView(space(6))
        val autonomy = app.prefs.autonomySettings()
        column.addView(
            line(getString(if (autonomy.enabled) R.string.autonomy_summary_on else R.string.autonomy_summary_off), 14f, R.color.ati_dim)
        )
        val dndUntil = app.scheduler?.status()?.dndUntilMs ?: app.prefs.autonomyStore.dndUntilMs
        if (dndUntil != null && dndUntil > System.currentTimeMillis()) {
            column.addView(line(getString(R.string.autonomy_summary_dnd), 13f, R.color.ati_warn))
        }
        column.addView(space(12))
        column.addView(buttons(button(R.string.autonomy_open) { startActivity(Intent(this, AutonomyActivity::class.java)) }))

        // 动作测试
        if (canOverlay) {
            column.addView(space(24))
            column.addView(line(getString(R.string.section_actions), 16f, R.color.ati_text))
            column.addView(space(6))
            column.addView(line(getString(R.string.actions_note), 14f, R.color.ati_dim))
            column.addView(space(12))
            column.addView(
                buttons(button(R.string.actions_open) { startActivity(Intent(this, ActionTestActivity::class.java)) })
            )
        }

        // 通知
        if (!canNotify()) {
            column.addView(space(24))
            column.addView(line(getString(R.string.section_notification), 16f, R.color.ati_text))
            column.addView(space(6))
            column.addView(line(getString(R.string.notification_needed), 14f, R.color.ati_dim))
            column.addView(space(12))
            column.addView(buttons(button(R.string.notification_grant) { askNotificationPermission() }))
        }

        // 运行状态（只有数，没有说了什么）
        column.addView(space(24))
        column.addView(line(getString(R.string.section_run), 16f, R.color.ati_text))
        column.addView(space(6))
        val stats = app.brain?.runStats()
        if (stats == null) {
            column.addView(line(getString(R.string.run_absent), 14f, R.color.ati_dim))
        } else {
            for (item in stats) column.addView(line(item, 14f, R.color.ati_dim))
            app.brain?.consolidationStatus()?.let { (calls, _, _) ->
                column.addView(line(getString(R.string.run_consolidation, calls), 14f, R.color.ati_dim))
            }
            column.addView(space(12))
            column.addView(buttons(button(R.string.run_refresh) { rebuild() }))
        }

        // 关于：使用说明、已知问题、数据放在哪
        column.addView(space(24))
        column.addView(line(getString(R.string.section_about), 16f, R.color.ati_text))
        column.addView(space(6))
        column.addView(line(getString(R.string.about_summary), 14f, R.color.ati_dim))
        column.addView(space(12))
        column.addView(buttons(button(R.string.about_open) { startActivity(Intent(this, AboutActivity::class.java)) }))

        // 版本和日志
        column.addView(space(28))
        column.addView(
            line(getString(R.string.version_line, BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE), 14f, R.color.ati_text)
        )
        column.addView(
            line(getString(R.string.system_line, Build.VERSION.RELEASE, Build.MANUFACTURER, Build.MODEL), 12f, R.color.ati_dim)
        )
        column.addView(space(12))
        column.addView(
            buttons(
                button(R.string.log_open) { startActivity(Intent(this, LogActivity::class.java)) },
                button(R.string.copy_log) { copyLog() },
            )
        )
        column.addView(space(10))
        column.addView(line(getString(R.string.log_note), 12f, R.color.ati_dim))
    }

    private fun send(action: String) {
        BodyService.send(this, action)
    }

    /** 「她可以把你收起的窗口自己叫出来」：打开前先问一遍，关掉不用问。 */
    private fun toggleReappear(on: Boolean) {
        fun apply() {
            app.prefs.allowReappear = on
            log.info("用户把「她可以把收起的窗口自己叫出来」${if (on) "打开" else "关掉"}了")
            app.brain?.reappearChanged()
            rebuild()
        }
        if (!on) {
            apply()
            return
        }
        AlertDialog.Builder(this)
            .setMessage(R.string.reappear_confirm)
            .setPositiveButton(R.string.reappear_confirm_yes) { _, _ -> apply() }
            .setNegativeButton(R.string.reappear_confirm_no, null)
            .show()
    }

    // ---- 权限 ----

    private fun askOverlayPermission() {
        wentForOverlayPermission = true
        log.info("带用户去系统设置里开悬浮窗权限")
        val intent = Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName"))
        try {
            startActivity(intent)
        } catch (error: RuntimeException) {
            // 有的系统不认带包名的写法，退一步打开总的列表
            log.warning("打不开这个应用的悬浮窗设置页，改开总的列表", error)
            try {
                startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION))
            } catch (again: RuntimeException) {
                wentForOverlayPermission = false
                log.error("系统的悬浮窗设置页打不开", again)
                Toast.makeText(this, R.string.overlay_open_failed, Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun canNotify(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
    }

    private fun askNotificationPermission() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        log.info("向用户要通知权限")
        requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQUEST_NOTIFICATIONS)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQUEST_NOTIFICATIONS || Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        val granted = grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED
        log.info("通知权限：${if (granted) "已允许" else "没有允许"}")
        if (granted) {
            // 让已经在跑的服务把那条通知重新挂出来
            if (app.status.running) send(BodyService.ACTION_START)
        } else if (!shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS)) {
            // 系统不再弹询问了：带用户去这个应用的通知设置页
            try {
                startActivity(
                    Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
                )
            } catch (error: RuntimeException) {
                log.warning("打不开通知设置页", error)
            }
        }
        rebuild()
    }

    // ---- 日志 ----

    private fun copyLog() {
        val text = app.logFile.tail(LOG_COPY_MAX_CHARS)
        if (text.isEmpty()) {
            Toast.makeText(this, R.string.log_empty, Toast.LENGTH_SHORT).show()
            return
        }
        val clipboard = getSystemService(ClipboardManager::class.java)
        clipboard.setPrimaryClip(ClipData.newPlainText(getString(R.string.log_clip_label), text))
        Toast.makeText(this, getString(R.string.log_copied, text.length), Toast.LENGTH_SHORT).show()
        log.info("用户复制了日志（${text.length} 字）")
    }

    // ---- 小零件（真正的做法在 Ui.kt 里，两个页面共用） ----

    private fun line(text: String, sizeSp: Float, color: Int): TextView = textLine(text, sizeSp, color)

    private fun button(label: Int, onClick: () -> Unit): TextView = textButton(getString(label), onClick = onClick)

    private fun buttons(vararg items: View): View = buttonRow(*items)

    private fun space(heightDp: Int): View = spacer(heightDp)

    private companion object {
        /** 一次最多复制这么多字，免得剪贴板装不下。 */
        const val LOG_COPY_MAX_CHARS = 60_000
        const val REQUEST_NOTIFICATIONS = 1
    }
}
