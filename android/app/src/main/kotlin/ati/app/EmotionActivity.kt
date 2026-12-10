package ati.app

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Typeface
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.TypedValue
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.widget.LinearLayout
import android.widget.Toast
import ati.core.emotion.DIM_LABEL
import ati.core.emotion.Depth
import ati.core.emotion.EMOTION_KINDS
import ati.core.emotion.EmotionService
import ati.core.emotion.EmotionState
import ati.core.emotion.RADAR
import ati.core.emotion.Rest
import ati.core.emotion.Slumber
import ati.core.emotion.activeCombos
import ati.core.emotion.describe
import ati.core.emotion.describeChange
import ati.core.emotion.dimMax
import ati.core.emotion.stateOf
import ati.core.memory.Row
import ati.core.memory.double
import ati.core.memory.long
import ati.core.memory.string
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * 「她的情绪」页：她现在的心情、精力、困意和十种情绪（雷达图），睡着没有，最近为什么变了。
 *
 * 这一页只是看，外加三件用户自己的事：叫醒她、让她回到平静、开关「说了去睡却没带动作时告诉她一次」。
 * 数是后台服务里的情绪服务（core 的 EmotionService）按发生的事和时间算的；她不在的时候不算，这里也就没有数可看。
 */
class EmotionActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.ui") }

    /** 会跟着现状变的几块 */
    private lateinit var nowBox: LinearLayout
    private lateinit var recentBox: LinearLayout
    private lateinit var remindBox: LinearLayout
    private lateinit var shakeBox: LinearLayout
    private lateinit var resetBox: LinearLayout

    private var watchingEmotion: EmotionService? = null
    private var watchingSlumber: Slumber? = null
    private val emotionListener = EmotionService.Listener { refresh() }
    private val slumberListener = object : Slumber.Listener {
        override fun changed() = refresh()
    }
    private val statusListener = Status.Listener { attach() }

    /** 数会随着时间自己走：开着这一页时隔一会儿重看一遍 */
    private val handler = Handler(Looper.getMainLooper())
    private val tick = object : Runnable {
        override fun run() {
            showNow()
            handler.postDelayed(this, TICK_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, content) = settingsPage(getString(R.string.emotion_title))
        setContentView(page)

        content.addView(textLine(getString(R.string.emotion_intro), 14f, R.color.ati_dim))

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.emotion_section_now), 16f, R.color.ati_text))
        content.addView(spacer(6))
        nowBox = box()
        content.addView(nowBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.emotion_section_recent), 16f, R.color.ati_text))
        content.addView(spacer(6))
        recentBox = box()
        content.addView(recentBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.emotion_section_remind), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.emotion_remind_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        remindBox = box()
        content.addView(remindBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.emotion_section_shake), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.emotion_shake_note), 12f, R.color.ati_dim))
        content.addView(spacer(8))
        shakeBox = box()
        content.addView(shakeBox)

        content.addView(spacer(22))
        content.addView(textLine(getString(R.string.emotion_section_reset), 16f, R.color.ati_text))
        content.addView(spacer(6))
        content.addView(textLine(getString(R.string.emotion_reset_note), 12f, R.color.ati_dim))
        content.addView(spacer(10))
        resetBox = box()
        content.addView(resetBox)

        log.info("打开了情绪页")
    }

    override fun onResume() {
        super.onResume()
        app.status.addListener(statusListener)
        attach()
        handler.postDelayed(tick, TICK_MS)
    }

    override fun onPause() {
        handler.removeCallbacks(tick)
        app.status.removeListener(statusListener)
        detach()
        super.onPause()
    }

    private fun detach() {
        watchingEmotion?.removeListener(emotionListener)
        watchingSlumber?.removeListener(slumberListener)
        watchingEmotion = null
        watchingSlumber = null
    }

    /** 盯上现在的情绪服务（她刚出现、刚退出时会换）。 */
    private fun attach() {
        val emotion = app.emotion
        val slumber = app.slumber
        if (emotion !== watchingEmotion || slumber !== watchingSlumber) {
            detach()
            emotion?.addListener(emotionListener)
            slumber?.addListener(slumberListener)
            watchingEmotion = emotion
            watchingSlumber = slumber
        }
        refresh()
    }

    private fun refresh() {
        showNow()
        showRecent()
        showRemind()
        showShake()
        showReset()
    }

    // ---- 现在 ----

    private fun showNow() {
        nowBox.removeAllViews()
        val emotion = watchingEmotion
        val slumber = watchingSlumber
        if (emotion == null || slumber == null) {
            nowBox.addView(textLine(getString(R.string.emotion_absent), 14f, R.color.ati_dim))
            return
        }
        val state = emotion.current()
        nowBox.addView(textLine(describe(state), 15f, R.color.ati_text))
        val canSleep = slumber.restMode() != Rest.NO_SLEEP
        nowBox.addView(
            textLine(
                if (canSleep) getString(R.string.emotion_drowsy, state.dim("drowsy").roundToInt())
                else getString(R.string.emotion_drowsy_off),
                14f, R.color.ati_dim,
            )
        )
        val combos = activeCombos(state)
        if (combos.isNotEmpty()) {
            nowBox.addView(textLine(getString(R.string.emotion_combos, combos.joinToString("、") { it.name }), 14f, R.color.ati_dim))
        }
        if (app.memory.store == null) {
            nowBox.addView(spacer(6))
            nowBox.addView(textLine(getString(R.string.emotion_no_memory), 13f, R.color.ati_warn))
        }

        nowBox.addView(spacer(10))
        nowBox.addView(RadarView(this).apply { this.state = state }, MATCH_PARENT, dp(RADAR_DP))
        nowBox.addView(textLine(getString(R.string.emotion_radar_note), 12f, R.color.ati_dim))

        nowBox.addView(spacer(14))
        if (slumber.asleep) {
            nowBox.addView(textLine(slumber.describe() + "。", 14f, R.color.ati_warn))
            val needed = slumber.needed()
            val depth = when (slumber.depth()) {
                Depth.LIGHT -> R.string.emotion_asleep_light
                Depth.DEEP -> R.string.emotion_asleep_deep
                Depth.NORMAL -> R.string.emotion_asleep_normal
            }
            nowBox.addView(textLine(getString(depth, needed), 14f, R.color.ati_dim))
            nowBox.addView(spacer(6))
            nowBox.addView(textLine(getString(R.string.emotion_asleep_note), 12f, R.color.ati_dim))
            nowBox.addView(spacer(10))
            nowBox.addView(
                buttonRow(
                    textButton(getString(R.string.emotion_wake_her)) {
                        BodyService.send(this, BodyService.ACTION_WAKE_HER)
                    }
                )
            )
        } else {
            nowBox.addView(textLine(getString(R.string.emotion_awake), 14f, R.color.ati_dim))
        }
    }

    // ---- 最近的变化 ----

    private fun showRecent() {
        recentBox.removeAllViews()
        val emotion = watchingEmotion ?: return
        val since = System.currentTimeMillis() / 1000.0 - RECENT_DAYS * 24 * 3600.0
        val rows = emotion.rows(since, MAX_ROWS).asReversed()
        if (rows.isEmpty()) {
            recentBox.addView(textLine(getString(R.string.emotion_recent_empty), 13f, R.color.ati_dim))
            return
        }
        recentBox.addView(textLine(getString(R.string.emotion_recent_note), 12f, R.color.ati_dim))
        recentBox.addView(spacer(8))
        val (box, column) = listBox(BOX_ROWS)
        for (row in rows) {
            val id = row.long("id")
            val head = rowHead(row)
            val cause = causeForUser(row)
            val body = cause + "\n" + describeChange(stateOf(row, before = true), stateOf(row))
            column.addView(
                listRow(head, body, null, null) {
                    val detail = emotion.detail(id).lines().joinToString("\n") { line ->
                        if (line.startsWith(CAUSE_LINE)) CAUSE_LINE + cause else line
                    }
                    showDetail(head, detail)
                }
            )
        }
        recentBox.addView(box)
        if (rows.size > BOX_ROWS) {
            recentBox.addView(spacer(6))
            recentBox.addView(textLine(getString(R.string.emotion_recent_count, rows.size), 12f, R.color.ati_dim))
        }
    }

    /**
     * 原因那句话是写给她看的（「你说自己……」「一直没有理你」）；给用户看时把「你」换成「她」。
     * 她自己写的那半句（说心情时冒号后面的「为什么」）原样不动。
     */
    private fun causeForUser(row: Row): String {
        val cause = row.string("cause")
        val cut = if (row.string("kind") == "feeling") cause.indexOf('：') else -1
        return if (cut < 0) cause.replace('你', '她') else cause.substring(0, cut).replace('你', '她') + cause.substring(cut)
    }

    private fun rowHead(row: Row): String {
        val kind = row.string("kind")
        val at = SimpleDateFormat("MM-dd HH:mm", Locale.ROOT).format(Date((row.double("at") * 1000).toLong()))
        return getString(R.string.emotion_row_head, at, EMOTION_KINDS[kind] ?: kind)
    }

    private fun showDetail(head: String, text: String) {
        AlertDialog.Builder(this)
            .setTitle(head)
            .setMessage(text)
            .setPositiveButton(R.string.emotion_detail_close, null)
            .show()
    }

    // ---- 说了去睡，就真的去睡 ----

    private fun showRemind() {
        remindBox.removeAllViews()
        val on = app.prefs.remindWhenOnlySaid
        remindBox.addView(textLine(getString(if (on) R.string.emotion_remind_on else R.string.emotion_remind_off), 14f, R.color.ati_dim))
        remindBox.addView(spacer(10))
        remindBox.addView(
            buttonRow(
                textButton(getString(if (on) R.string.emotion_remind_turn_off else R.string.emotion_remind_turn_on)) {
                    app.prefs.remindWhenOnlySaid = !on
                    log.info("用户把「说了去睡却没带动作时告诉她」${if (on) "关掉" else "打开"}了")
                    showRemind()
                }
            )
        )
    }

    // ---- 摇手机叫醒她 ----

    private fun showShake() {
        shakeBox.removeAllViews()
        val on = app.prefs.shakeToWake
        shakeBox.addView(textLine(getString(if (on) R.string.emotion_remind_on else R.string.emotion_remind_off), 14f, R.color.ati_dim))
        shakeBox.addView(spacer(10))
        shakeBox.addView(
            buttonRow(
                textButton(getString(if (on) R.string.emotion_remind_turn_off else R.string.emotion_remind_turn_on)) {
                    app.prefs.shakeToWake = !on
                    log.info("用户把「摇手机能叫醒她」${if (on) "关掉" else "打开"}了")
                    // 她在的话马上生效：睡着时开始或者停止听摇晃
                    app.brain?.shakeChanged()
                    showShake()
                }
            )
        )
    }

    // ---- 回到平静 ----

    private fun showReset() {
        resetBox.removeAllViews()
        val emotion = watchingEmotion ?: return
        resetBox.addView(
            buttonRow(
                textButton(getString(R.string.emotion_reset)) {
                    AlertDialog.Builder(this)
                        .setMessage(R.string.emotion_reset_confirm)
                        .setPositiveButton(R.string.emotion_reset_yes) { _, _ ->
                            log.info("用户让她回到平静")
                            emotion.reset()
                            Toast.makeText(this, R.string.emotion_reset_done, Toast.LENGTH_SHORT).show()
                        }
                        .setNegativeButton(R.string.emotion_no, null)
                        .show()
                }
            )
        )
    }

    private fun box(): LinearLayout = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }

    private companion object {
        const val TICK_MS = 30_000L
        const val RADAR_DP = 280
        const val BOX_ROWS = 4
        const val RECENT_DAYS = 7
        const val MAX_ROWS = 300

        /** 详情里写原因的那一行（core 的 EmotionService.detail 写的） */
        const val CAUSE_LINE = "原因："
    }
}

/**
 * 十种情绪的雷达图：每种一根轴，越靠外越强（各按自己的满格算）。只画数，不带任何判断。
 */
private class RadarView(context: Context) : View(context) {

    var state: EmotionState = EmotionState()
        set(value) {
            field = value
            invalidate()
        }

    /** 画圈用的线：每次画都用这一条，不另外造 */
    private val outline = Path()

    private val grid = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = context.dp(1).toFloat()
        color = context.getColor(R.color.ati_line)
    }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = context.getColor(R.color.ati_ok)
        alpha = 70
    }
    private val edge = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = context.dp(2).toFloat()
        color = context.getColor(R.color.ati_ok)
    }
    private val label = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        typeface = Typeface.MONOSPACE
        textSize = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, 12f, resources.displayMetrics)
        color = context.getColor(R.color.ati_dim)
        textAlign = Paint.Align.CENTER
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val count = RADAR.size
        val centerX = width / 2f
        val centerY = height / 2f
        // 四周留出写字的地方
        val radius = minOf(width / 2f - context.dp(64), height / 2f - context.dp(30))
        if (radius <= 0) return

        fun point(index: Int, share: Float): Pair<Float, Float> {
            val angle = -PI / 2 + 2 * PI * index / count
            return (centerX + radius * share * cos(angle)).toFloat() to (centerY + radius * share * sin(angle)).toFloat()
        }

        fun ring(share: (Int) -> Float): Path {
            outline.rewind()
            for (index in 0 until count) {
                val (x, y) = point(index, share(index))
                if (index == 0) outline.moveTo(x, y) else outline.lineTo(x, y)
            }
            outline.close()
            return outline
        }

        for (step in 1..RINGS) canvas.drawPath(ring { step / RINGS.toFloat() }, grid)
        for (index in 0 until count) {
            val (x, y) = point(index, 1f)
            canvas.drawLine(centerX, centerY, x, y, grid)
        }

        val values = RADAR.map { name -> (state.dim(name) / dimMax(name)).coerceIn(0.0, 1.0).toFloat() }
        val shape = ring { values[it] }
        canvas.drawPath(shape, fill)
        canvas.drawPath(shape, edge)

        val gap = context.dp(16)
        for ((index, name) in RADAR.withIndex()) {
            val angle = -PI / 2 + 2 * PI * index / count
            val x = (centerX + (radius + gap) * cos(angle)).toFloat()
            val y = (centerY + (radius + gap) * sin(angle)).toFloat()
            label.textAlign = when {
                cos(angle) > 0.3 -> Paint.Align.LEFT
                cos(angle) < -0.3 -> Paint.Align.RIGHT
                else -> Paint.Align.CENTER
            }
            val text = "${DIM_LABEL[name] ?: name} ${state.dim(name).roundToInt()}"
            // 字的基线往下挪一点，上下两头才不会顶到图
            canvas.drawText(text, x, y + label.textSize * (0.35f + 0.4f * sin(angle).toFloat()), label)
        }
    }

    private companion object {
        const val RINGS = 4
    }
}
