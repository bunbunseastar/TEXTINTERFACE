package ati.app.body

import android.animation.Animator
import android.animation.AnimatorListenerAdapter
import android.animation.ValueAnimator
import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.drawable.BitmapDrawable
import android.graphics.PixelFormat
import android.graphics.Point
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.Editable
import android.text.InputFilter
import android.text.InputType
import android.text.Spanned
import android.text.TextWatcher
import android.text.style.AbsoluteSizeSpan
import android.text.style.BackgroundColorSpan
import android.text.style.ImageSpan
import android.text.style.ForegroundColorSpan
import android.util.TypedValue
import android.view.ContextThemeWrapper
import android.view.Display
import android.view.Gravity
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.view.WindowManager
import android.view.animation.DecelerateInterpolator
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.window.OnBackInvokedCallback
import android.window.OnBackInvokedDispatcher
import ati.app.Prefs
import ati.app.R
import ati.core.agent.Event
import ati.core.body.CLICK_GAP_MS
import ati.core.body.Drag
import ati.core.body.InlineState
import ati.core.body.InlineTag
import ati.core.body.PixelPicture
import ati.core.body.ScreenArea
import ati.core.body.TapCounter
import ati.core.body.TerminalBody
import ati.core.body.TextStyle
import ati.core.body.Transcript
import ati.core.body.Voice
import ati.core.body.WindowController
import ati.core.body.WindowPart
import ati.core.body.WindowState
import ati.core.body.describeDrag
import ati.core.body.describePress
import ati.core.log.Logger
import kotlin.math.abs
import kotlin.math.floor
import kotlin.math.roundToInt

/**
 * 她的窗口：浮在别的应用上面的一个小文字窗口。
 *
 * 这里只管「画」「手指」和「照着动」：
 * - 照 [TerminalBody.transcript] 把字画出来（她的字带着各自的字号和颜色），末尾一个会闪的光标；
 * - 手指按住标题栏拖动；
 * - 点文字区或输入行，弹出键盘打字，发出去的字交给 [TerminalBody.userSays]；
 * - 右上角的「—」是收起，收不收由外面（后台服务）决定；
 * - [controller]：动作系统让窗口移动、变大变小、变淡、收起时，照着做。
 *   这里不判断「许不许」，那是动作系统（ati.core.actions）的事。
 *
 * 平时这个窗口不抢键盘焦点（下面的应用照常用）；只有用户点了输入才拿焦点，
 * 键盘收起、点到窗口外面、按返回时马上还回去。
 *
 * 所有方法都在主线程里调用。
 */
class TerminalWindow(
    serviceContext: Context,
    private val body: TerminalBody,
    private val prefs: Prefs,
    private val log: Logger,
    /** 只增不减的钟（秒），和动作系统用的是同一个。 */
    private val nowSeconds: () -> Double,
    private val onHideRequested: () -> Unit,
    /** 她自己把窗口收起或者显示出来了，让外面更新状态和通知。 */
    private val onVisibilityChanged: () -> Unit,
    /** 用户亲手动了窗口（拖、晃、连着点、按住）：只报事实，要不要告诉她、什么时候告诉由调度器定。 */
    private val onGesture: (Event) -> Unit,
) : Transcript.Listener, TerminalBody.Listener {

    private val context: Context = windowContext(serviceContext)
    private val windowManager: WindowManager = context.getSystemService(WindowManager::class.java)
    private val inputMethods: InputMethodManager = context.getSystemService(InputMethodManager::class.java)
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var root: RootView
    private lateinit var titleText: TextView
    private lateinit var scroll: ScrollView
    private lateinit var display: TerminalTextView
    private lateinit var field: InputField
    private var built = false

    /** 屏幕上连着的一段字：同一个人、同一种字号和颜色。 */
    private class Run(
        val voice: Voice,
        val style: TextStyle?,
        val color: ForegroundColorSpan,
        val size: AbsoluteSizeSpan?,
    )

    private var lastRun: Run? = null

    /** 挂在选项、图那段字上的记号：手指点下去时照它找是哪一项。本身什么都不画。 */
    private class TagSpan(val tag: InlineTag)

    /** 画好的图（按编号），重画时不用每次重新画。只留最近的一些。 */
    private val pictures = object : LinkedHashMap<Int, Bitmap>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Int, Bitmap>): Boolean = size > PICTURE_CACHE
    }

    /** 手指最近一次按下去的位置（文字区里的坐标），点了以后用来找点的是哪一项。 */
    private var touchX = 0f
    private var touchY = 0f

    /**
     * 文字区是不是「跟着最底下」：字多了、窗口变了大小，都自动对齐到底。
     * 用户自己往上翻了就不跟；翻回底下、或者发了一句话，再接着跟。
     */
    private var pinned = true

    /** 窗口现在是不是显示着。 */
    var isShown: Boolean = false
        private set

    /** 窗口是她自己收起来的（不是用户收的）。用户重新打开、或者她自己再显示出来以后变回假。 */
    var hiddenByHer: Boolean = false
        private set

    /** 用户把她自己收起来的窗口重新打开的时间（秒）。 */
    private val reversals = ArrayList<Double>()

    /** 窗口是什么时候收起来的（[nowSeconds] 那个钟）。显示着、或者从来没收过时是 null。 */
    var hiddenSince: Double? = null
        private set

    /** 数用户连着点了几下 */
    private val taps = TapCounter()
    private val finishTaps = Runnable { taps.finish(System.currentTimeMillis())?.let(onGesture) }

    private var inputOpen = false
    private var inputHadFocus = false
    private var imeSeen = false

    /** 为了给键盘让位置，窗口被往上挪了多少像素。 */
    private var shiftedForIme = 0

    /**
     * 窗口「该在」的位置和「该有」的大小（像素）：用户拖到哪儿、她挪到哪儿就是哪儿，没动过就是默认的。
     * 屏幕转向、键盘弹出时窗口会临时挪开、缩小，事情过去以后回到这里。
     */
    private var homeX = 0
    private var homeY = 0
    private var homeWidth = 0
    private var homeHeight = 0

    private var opacity = 1.0

    private val params: WindowManager.LayoutParams

    /** 正在进行的「平滑地挪过去」。 */
    private class Glide(val animator: ValueAnimator, val target: Box, val onFinished: () -> Unit)

    private var glide: Glide? = null
    private val glideWatchdog = Runnable { endGlide(jumpToTarget = true) }

    private var savePending = false
    private val save = Runnable {
        savePending = false
        prefs.windowPosition = homeX to homeY
        prefs.windowSize = toDp(homeWidth) to toDp(homeHeight)
    }

    private var backCallback: Any? = null

    private val blink = object : Runnable {
        override fun run() {
            display.blockCursorOn = !display.blockCursorOn
            handler.postDelayed(this, CURSOR_BLINK_MS)
        }
    }

    init {
        val area = areaPx()
        val savedSize = prefs.windowSize
        homeWidth = toPx(savedSize?.first ?: DEFAULT_WIDTH_DP).coerceAtLeast(toPx(MIN_WIDTH_DP))
        homeHeight = toPx(savedSize?.second ?: DEFAULT_HEIGHT_DP).coerceAtLeast(toPx(MIN_HEIGHT_DP))
        val savedPosition = prefs.windowPosition
        // 第一次出现在屏幕右下方：离手指近，也不盖住主界面上面的按钮
        homeX = savedPosition?.first ?: (area.x - homeWidth - dp(12))
        homeY = savedPosition?.second ?: (area.y - homeHeight - dp(24))

        params = WindowManager.LayoutParams(
            homeWidth,
            homeHeight,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH or
                WindowManager.LayoutParams.FLAG_HARDWARE_ACCELERATED,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            @Suppress("DEPRECATION")
            softInputMode = WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE
            title = "ATI"
        }
        goHome()
    }

    // ---- 显示和收起 ----

    /** 把窗口显示出来。没有「显示在其他应用上层」的权限，或者系统不让加，就返回 false。 */
    fun show(): Boolean {
        if (isShown) return true
        if (!Settings.canDrawOverlays(context)) {
            log.warning("没有「显示在其他应用上层」的权限，窗口显示不了")
            return false
        }
        if (!built) build()
        goHome()
        try {
            windowManager.addView(root, params)
        } catch (error: RuntimeException) {
            log.error("系统没有让悬浮窗显示出来", error)
            return false
        }
        isShown = true
        hiddenByHer = false
        hiddenSince = null
        redrawAll()
        body.transcript.listener = this
        body.addListener(this)
        showPaused(body.isPaused)
        display.blockCursorOn = true
        handler.postDelayed(blink, CURSOR_BLINK_MS)
        scrollToBottom()
        return true
    }

    /** 用户自己点了「打开窗口」。 */
    fun showByUser(): Boolean {
        if (hiddenByHer && !isShown) {
            // 她收起来、用户又打开：记一笔。连着好几次以后，她要过一阵才能再收（规矩在动作系统里）
            reversals.add(nowSeconds())
            while (reversals.size > MAX_REVERSALS_KEPT) reversals.removeAt(0)
        }
        hiddenByHer = false
        return show()
    }

    /** 用户自己把窗口收起来了。 */
    fun hideByUser() {
        hide()
        hiddenByHer = false
    }

    /** 把窗口收起来（程序继续运行）。 */
    fun hide() {
        endGlide(jumpToTarget = true)
        if (savePending) {
            handler.removeCallbacks(save)
            save.run()
        }
        if (!isShown) return
        closeInput()
        handler.removeCallbacks(blink)
        body.transcript.listener = null
        body.removeListener(this)
        try {
            windowManager.removeViewImmediate(root)
        } catch (error: RuntimeException) {
            log.warning("收起悬浮窗时系统报了错", error)
        }
        isShown = false
        hiddenSince = nowSeconds()
        handler.removeCallbacks(finishTaps)
        taps.finish(0)
    }

    /** 用户在窗口上点了一下。连着点够了几下，停手以后报上去。 */
    private fun tapped(part: WindowPart) {
        taps.tap(part, SystemClock.uptimeMillis())
        handler.removeCallbacks(finishTaps)
        handler.postDelayed(finishTaps, CLICK_GAP_MS + 50)
    }

    // ---- 动作系统让窗口做的事（单位：dp） ----

    val controller: WindowController = object : WindowController {

        override fun showPassive() {
            // 用户亲手收起的窗口，用户没在主界面允许就不打开（动作系统那边已经先拦了一道，这里再守一道）
            if (isShown) return
            val byUser = prefs.hiddenByUser
            if (byUser && !prefs.allowReappear) return
            if (show()) {
                // 她出来了，窗口就是开着的：下次程序被系统拉起来时照开着的算
                if (byUser) prefs.hiddenByUser = false
                log.info(if (byUser) "她自己把用户收起的窗口打开了（用户允许过）" else "她自己把窗口显示出来了")
                onVisibilityChanged()
            }
        }

        override fun hide() {
            if (!isShown) return
            this@TerminalWindow.hide()
            hiddenByHer = true
            log.info("她自己把窗口收起来了")
            onVisibilityChanged()
        }

        override fun resize(width: Int, height: Int) {
            endGlide(jumpToTarget = true)
            if (!isShown) goHome()
            place(Box(params.x, params.y, toPx(width), toPx(height)))
        }

        override fun move(x: Int, y: Int) {
            endGlide(jumpToTarget = true)
            if (!isShown) goHome()
            place(Box(toPx(x), toPx(y), homeWidth, homeHeight))
        }

        override fun animateGeometry(x: Int, y: Int, width: Int, height: Int, onFinished: () -> Unit): () -> Unit {
            endGlide(jumpToTarget = true)
            if (!isShown) goHome()
            val from = Box(params.x, params.y, params.width, params.height)
            val target = Box(toPx(x), toPx(y), toPx(width), toPx(height))
            if (!isShown || target == from) {
                // 收着的时候没有人看：直接到位
                place(target)
                onFinished()
                return {}
            }
            val animator = ValueAnimator.ofFloat(0f, 1f).apply {
                duration = GLIDE_MS
                interpolator = DecelerateInterpolator()
            }
            val run = Glide(animator, target, onFinished)
            animator.addUpdateListener {
                if (glide === run) place(between(from, target, it.animatedFraction), save = false)
            }
            animator.addListener(object : AnimatorListenerAdapter() {
                override fun onAnimationEnd(animation: Animator) {
                    if (glide === run) endGlide(jumpToTarget = true)
                }
            })
            glide = run
            // 万一系统没有把动画跑完（比如屏幕关着），到时间也要到位，不能让这个动作一直挂着
            handler.postDelayed(glideWatchdog, GLIDE_MS * 4)
            animator.start()
            return {
                // 动作被取消（比如用户点了暂停）：停在现在的地方
                if (glide === run) {
                    dropGlide()
                    scheduleSave()
                }
            }
        }

        override fun setOpacity(opacity: Double) {
            this@TerminalWindow.opacity = opacity
            params.alpha = opacity.toFloat()
            applyParams()
        }

        override fun minimumSize(): Pair<Int, Int> {
            val area = workArea()
            return minOf(MIN_WIDTH_DP, area.width) to minOf(MIN_HEIGHT_DP, area.height)
        }

        override fun workArea(): ScreenArea {
            val area = areaPx()
            val density = context.resources.displayMetrics.density
            // 往小里取整：算出来的范围宁可小一点，也不让窗口伸出去
            return ScreenArea(0, 0, floor(area.x / density).toInt(), floor(area.y / density).toInt())
        }

        override fun state(): WindowState {
            if (!isShown) goHome() // 收着的时候屏幕可能转过向，先照现在的屏幕算一遍
            return WindowState(
                x = toDp(params.x),
                y = toDp(params.y),
                width = toDp(params.width),
                height = toDp(params.height),
                visible = isShown,
                opacity = opacity,
                hiddenByUser = prefs.hiddenByUser,
            )
        }

        override fun hideReversals(): List<Double> = reversals.toList()
    }

    init {
        body.windowController = controller
    }

    // ---- 屏幕上的字：照 Transcript 的通知增、删、清 ----

    override fun appended(voice: Voice, text: String, style: TextStyle?, tag: InlineTag?) {
        // 字多出一行时文字框会自己重新排版，排好以后 [stick] 把它对齐到底
        append(display.editableText, voice, text, style, tag)
    }

    /** 选项、图的样子变了（开着的收回了、用户点了）：整个重画一遍，照现在的样子上色。 */
    override fun interactionsChanged() = redrawAll()

    override fun trimmed(chars: Int) {
        val editable = display.editableText
        editable.delete(0, minOf(chars, editable.length))
    }

    override fun cleared() {
        display.editableText.clear()
        lastRun = null
    }

    private fun redrawAll() {
        val editable = display.editableText
        // 只清字（字上的颜色、字号跟着一起没了）。不能用 clearSpans()：
        // 它会把文字框自己挂在上面的「字变了要重新排版」的监听也一并清掉，
        // 之后字再变，文字框既不重新排、也不重新量高度——滚不到底，重新显示时还会崩溃。
        editable.clear()
        lastRun = null
        for (segment in body.transcript.snapshot()) append(editable, segment.voice, segment.text, segment.style, segment.tag)
    }

    private fun append(editable: Editable, voice: Voice, text: String, style: TextStyle?, tag: InlineTag? = null) {
        if (tag != null) {
            appendInline(editable, text, tag)
            return
        }
        val start = editable.length
        editable.append(text)
        val previous = lastRun
        val previousStart = if (previous != null) editable.getSpanStart(previous.color) else -1
        if (previous != null && previous.voice == voice && previous.style == style && previousStart >= 0) {
            // 同一个人、同一种字接着来：把原来那段拉长，不用每个字都新加一段
            editable.setSpan(previous.color, previousStart, editable.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            if (previous.size != null) {
                editable.setSpan(previous.size, previousStart, editable.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            }
        } else {
            val color = ForegroundColorSpan(colorOf(voice, style))
            val size = style?.let { AbsoluteSizeSpan(sp(it.fontSize)) }
            editable.setSpan(color, start, editable.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            if (size != null) editable.setSpan(size, start, editable.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            lastRun = Run(voice, style, color, size)
        }
    }

    /** 她放的一个选项、一张图：开着的亮、点了的那项加底色、收回了的变灰。 */
    private fun appendInline(editable: Editable, text: String, tag: InlineTag) {
        val start = editable.length
        editable.append(text)
        val end = editable.length
        val state = body.inlineState(tag.id, tag.index)
        editable.setSpan(TagSpan(tag), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        val picture = tag.picture
        if (picture != null) {
            val bitmap = pictures.getOrPut(tag.id) { drawPicture(picture) }
            val drawable = BitmapDrawable(context.resources, bitmap).apply {
                setBounds(0, 0, bitmap.width, bitmap.height)
                alpha = if (state == InlineState.CLOSED) 110 else 255
            }
            editable.setSpan(ImageSpan(drawable, ImageSpan.ALIGN_BOTTOM), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            if (state == InlineState.CHOSEN) {
                editable.setSpan(BackgroundColorSpan(context.getColor(R.color.term_choice_bg)), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            }
        } else {
            val color = context.getColor(
                when (state) {
                    InlineState.OPEN, InlineState.CHOSEN -> R.color.term_choice
                    else -> R.color.term_notice
                },
            )
            editable.setSpan(ForegroundColorSpan(color), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            if (state == InlineState.CHOSEN) {
                editable.setSpan(BackgroundColorSpan(context.getColor(R.color.term_choice_bg)), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            }
        }
        // 后面的字另起一段，不接在选项、图上
        lastRun = null
    }

    /** 把格子画成一张图：每格一样大，最长的一边不超过 [PICTURE_MAX_DP]，空格子透明。 */
    private fun drawPicture(picture: PixelPicture): Bitmap {
        val side = maxOf(picture.width, picture.height, 1)
        val cell = maxOf(1, minOf(dp(PICTURE_CELL_DP), dp(PICTURE_MAX_DP) / side))
        val bitmap = Bitmap.createBitmap(picture.width * cell, picture.height * cell, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        val paint = Paint()
        for (y in 0 until picture.height) {
            for (x in 0 until picture.width) {
                val color = picture.colorAt(x, y) ?: continue
                paint.color = try {
                    Color.parseColor(color)
                } catch (error: IllegalArgumentException) {
                    continue // 颜色在动作系统里已经校验过；真到了这里就空着这一格
                }
                canvas.drawRect((x * cell).toFloat(), (y * cell).toFloat(), ((x + 1) * cell).toFloat(), ((y + 1) * cell).toFloat(), paint)
            }
        }
        return bitmap
    }

    /**
     * 文字区被点了一下：点在一个还开着的选项、可以点的图上，就交给身体（算用户选了这一项），返回 true；
     * 别的地方返回 false（照常弹出键盘）。选项一项一行，点在那一行的空白处也算。
     */
    private fun pickAt(x: Float, y: Float): Boolean {
        val editable = display.editableText
        if (editable.isEmpty()) return false
        val offset = try {
            display.getOffsetForPosition(x, y)
        } catch (error: IndexOutOfBoundsException) {
            return false
        }
        if (offset < 0) return false
        val layout = display.layout ?: return false
        // 点在最后一行下面的空白里不算
        val line = layout.getLineForOffset(offset)
        if (y - display.totalPaddingTop > layout.getLineBottom(line)) return false
        val hit = editable.getSpans(offset, offset, TagSpan::class.java).firstOrNull() ?: return false
        if (body.inlineState(hit.tag.id, hit.tag.index) != InlineState.OPEN) return false
        log.info("用户点了窗口里的互动 #${hit.tag.id} 的第 ${hit.tag.index + 1} 项")
        body.choose(hit.tag.id, hit.tag.index)
        return true
    }

    private fun colorOf(voice: Voice, style: TextStyle?): Int {
        if (style != null) {
            try {
                return Color.parseColor(style.color)
            } catch (error: IllegalArgumentException) {
                // 颜色在动作系统里已经校验过；真到了这里就用默认的颜色
            }
        }
        return context.getColor(
            when (voice) {
                Voice.HER -> R.color.term_text
                Voice.USER -> R.color.term_user
                Voice.NOTICE -> R.color.term_notice
            }
        )
    }

    private fun isAtBottom(): Boolean =
        scroll.scrollY + scroll.height >= display.bottom - dp(24)

    /** 回到最底下，并且接着跟（窗口刚显示出来、用户刚发了一句话）。 */
    private fun scrollToBottom() {
        pinned = true
        if (built) stick()
    }

    /**
     * 界面每次重新排好都会走到这里：该跟着最底下的话，对齐到底。
     * 一定要等排好了再对齐——字刚加进去、窗口刚变了大小的那一刻，量出来的「底」还是旧的。
     */
    private fun stick() {
        if (pinned) scroll.scrollTo(0, maxOf(0, display.bottom - scroll.height))
    }

    // ---- 暂停 ----

    override fun pausedChanged(paused: Boolean) = showPaused(paused)

    /** 她睡着了没有：标在窗口顶上，让用户看得到她为什么不回话。 */
    private var asleepShown = false

    fun showAsleep(asleep: Boolean) {
        if (asleep == asleepShown) return
        asleepShown = asleep
        showPaused(body.isPaused)
    }

    private fun showPaused(paused: Boolean) {
        // 窗口还没搭起来（程序刚启动、她是睡着的）：先记着，搭好的时候会照着写
        if (!::titleText.isInitialized) return
        var title = context.getString(R.string.window_title)
        if (asleepShown) title = context.getString(R.string.window_title_asleep, title)
        titleText.text = if (paused) context.getString(R.string.window_title_paused, title) else title
    }

    // ---- 输入 ----

    private fun openInput() {
        if (inputOpen || !isShown) return
        inputOpen = true
        inputHadFocus = false
        imeSeen = false
        params.flags = params.flags and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE.inv()
        applyParams()
        field.requestFocus()
        registerBack()
        // 键盘要等窗口真的拿到焦点才弹得出来，见 onFocusChanged
        if (root.hasWindowFocus()) showKeyboard()
    }

    private fun showKeyboard() {
        field.post { inputMethods.showSoftInput(field, InputMethodManager.SHOW_IMPLICIT) }
    }

    /** 收起键盘，把键盘焦点还给下面的应用。 */
    private fun closeInput() {
        if (!inputOpen) return
        inputOpen = false
        unregisterBack()
        inputMethods.hideSoftInputFromWindow(field.windowToken, 0)
        field.clearFocus()
        params.flags = params.flags or WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
        if (glide == null) goHome()
        applyParams()
    }

    private fun send() {
        val text = field.text.toString()
        if (body.userSays(text)) {
            field.setText("")
            scrollToBottom()
        }
    }

    private fun onFocusChanged(hasFocus: Boolean) {
        if (!inputOpen) return
        if (hasFocus) {
            inputHadFocus = true
            showKeyboard()
        } else if (inputHadFocus) {
            // 焦点被别的东西拿走了（下拉了通知栏、切了应用）：不再占着
            closeInput()
        }
    }

    /** 键盘出现或收起了。[overlap] 是键盘盖住了窗口底下多少像素。 */
    private fun onKeyboard(visible: Boolean, overlap: Int) {
        if (!inputOpen) return
        if (visible) {
            imeSeen = true
            if (overlap > 0 && glide == null) {
                val before = params.y
                params.y = maxOf(0, params.y - overlap)
                shiftedForIme += before - params.y
                applyParams()
            }
        } else if (imeSeen) {
            closeInput() // 用户把键盘收起来了
        }
    }

    private fun registerBack() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        val callback = OnBackInvokedCallback { closeInput() }
        root.findOnBackInvokedDispatcher()
            ?.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, callback)
        backCallback = callback
    }

    private fun unregisterBack() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        val callback = backCallback as? OnBackInvokedCallback ?: return
        root.findOnBackInvokedDispatcher()?.unregisterOnBackInvokedCallback(callback)
        backCallback = null
    }

    // ---- 位置和大小 ----

    /** 屏幕上的一块：左上角和宽高（像素）。 */
    private data class Box(val x: Int, val y: Int, val width: Int, val height: Int)

    private fun between(from: Box, to: Box, fraction: Float): Box {
        fun mix(a: Int, b: Int) = (a + (b - a) * fraction).roundToInt()
        return Box(mix(from.x, to.x), mix(from.y, to.y), mix(from.width, to.width), mix(from.height, to.height))
    }

    /**
     * 可以放窗口的那一块屏幕有多大（像素）：整块屏幕去掉状态栏、导航条和挖孔。
     * 悬浮窗的坐标就是从这一块的左上角算起的。
     */
    private fun areaPx(): Point {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val metrics = windowManager.currentWindowMetrics
            val edges = metrics.windowInsets.getInsetsIgnoringVisibility(
                WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout()
            )
            return Point(
                maxOf(1, metrics.bounds.width() - edges.left - edges.right),
                maxOf(1, metrics.bounds.height() - edges.top - edges.bottom),
            )
        }
        // 安卓 8–10：系统给的「应用能用的大小」已经不含导航条，再减掉状态栏
        val size = Point()
        @Suppress("DEPRECATION")
        windowManager.defaultDisplay.getSize(size)
        return Point(maxOf(1, size.x), maxOf(1, size.y - legacyStatusBarHeight()))
    }

    @SuppressLint("DiscouragedApi", "InternalInsetResource")
    private fun legacyStatusBarHeight(): Int {
        // 老系统上没有正式的问法，只能按名字去拿系统自己的那个数
        val id = context.resources.getIdentifier("status_bar_height", "dimen", "android")
        return if (id != 0) context.resources.getDimensionPixelSize(id) else dp(24)
    }

    /** 回到「该在」的位置、「该有」的大小（放不下就贴着屏幕边、缩到屏幕那么大）。 */
    private fun goHome() {
        shiftedForIme = 0
        params.x = homeX
        params.y = homeY
        clampToScreen()
    }

    /** 不让窗口跑到屏幕外面去。 */
    private fun clampToScreen() {
        val area = areaPx()
        params.width = minOf(homeWidth, area.x)
        params.height = minOf(homeHeight, area.y)
        params.x = params.x.coerceIn(0, maxOf(0, area.x - params.width))
        params.y = params.y.coerceIn(0, maxOf(0, area.y - params.height))
    }

    /** 把窗口放到 [box]：从此这就是它「该在」的位置和大小。 */
    private fun place(box: Box, save: Boolean = true) {
        homeX = box.x
        homeY = box.y
        homeWidth = maxOf(1, box.width)
        homeHeight = maxOf(1, box.height)
        goHome()
        applyParams()
        if (save) scheduleSave()
    }

    private fun scheduleSave() {
        savePending = true
        handler.removeCallbacks(save)
        handler.postDelayed(save, SAVE_DELAY_MS)
    }

    /** 停掉正在进行的平滑移动，不通知任何人。窗口留在当时的位置。 */
    private fun dropGlide(): Glide? {
        val run = glide ?: return null
        glide = null
        handler.removeCallbacks(glideWatchdog)
        run.animator.cancel()
        return run
    }

    /**
     * 让正在进行的平滑移动马上结束，并告诉等着它的动作「做完了」。
     * [jumpToTarget]：直接到目的地；否则停在现在的地方（用户伸手拖走了）。
     */
    private fun endGlide(jumpToTarget: Boolean) {
        val run = dropGlide() ?: return
        if (jumpToTarget) place(run.target) else scheduleSave()
        run.onFinished()
    }

    private fun applyParams() {
        if (!isShown) return
        try {
            windowManager.updateViewLayout(root, params)
        } catch (error: RuntimeException) {
            log.warning("调整悬浮窗时系统报了错", error)
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun installDrag(handle: View) {
        val slop = ViewConfiguration.get(context).scaledTouchSlop
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        var dragging = false
        var downAt = 0L
        // 拖动过程中窗口走过的位置（dp）：松手以后看是「挪了个地方」还是「来回晃」
        val xs = ArrayList<Double>()
        val ys = ArrayList<Double>()
        handle.setOnTouchListener { _, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = event.rawX
                    downY = event.rawY
                    startX = params.x
                    startY = params.y
                    dragging = false
                    downAt = SystemClock.uptimeMillis()
                    xs.clear()
                    ys.clear()
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = event.rawX - downX
                    val dy = event.rawY - downY
                    if (!dragging && abs(dx) + abs(dy) > slop) {
                        dragging = true
                        // 她正挪到一半，用户伸手拖：听用户的
                        endGlide(jumpToTarget = false)
                        xs.add(toDp(params.x).toDouble())
                        ys.add(toDp(params.y).toDouble())
                    }
                    if (dragging) {
                        params.x = startX + dx.toInt()
                        params.y = startY + dy.toInt()
                        clampToScreen()
                        applyParams()
                        if (xs.size < MAX_DRAG_SAMPLES) {
                            xs.add(toDp(params.x).toDouble())
                            ys.add(toDp(params.y).toDouble())
                        }
                    }
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    if (dragging) {
                        shiftedForIme = 0 // 用户自己挪了位置，就以这个为准
                        homeX = params.x
                        homeY = params.y
                        handler.removeCallbacks(save)
                        save.run()
                        log.info("用户把窗口拖到了 (${params.x}, ${params.y})")
                        xs.add(toDp(params.x).toDouble())
                        ys.add(toDp(params.y).toDouble())
                        val seconds = (SystemClock.uptimeMillis() - downAt) / 1000.0
                        describeDrag(Drag(xs.toList(), ys.toList(), seconds), System.currentTimeMillis())?.let(onGesture)
                    } else if (event.actionMasked == MotionEvent.ACTION_UP) {
                        // 没有拖：按住了好一会儿，或者只是点了一下
                        val seconds = (SystemClock.uptimeMillis() - downAt) / 1000.0
                        val pressed = describePress(WindowPart.TITLE, seconds, System.currentTimeMillis())
                        if (pressed != null) onGesture(pressed) else tapped(WindowPart.TITLE)
                    }
                    dragging = false
                }
            }
            true
        }
    }

    // ---- 搭界面 ----

    @SuppressLint("ClickableViewAccessibility")
    private fun build() {
        val mono = Typeface.MONOSPACE

        root = RootView(context).apply {
            orientation = LinearLayout.VERTICAL
            background = GradientDrawable().apply {
                setColor(context.getColor(R.color.term_bg))
                setStroke(dp(1), context.getColor(R.color.term_border))
                cornerRadius = dp(8).toFloat()
            }
            clipToOutline = true
            onBack = {
                if (inputOpen) {
                    closeInput()
                    true
                } else {
                    false
                }
            }
            onOutsideTouch = { closeInput() }
            onScreenChanged = {
                // 屏幕转了向：先回到该在的位置；键盘还开着的话，系统会再报一次键盘挡了多少
                endGlide(jumpToTarget = true)
                goHome()
                applyParams()
            }
            onWindowFocus = { hasFocus -> this@TerminalWindow.onFocusChanged(hasFocus) }
            addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> stick() }
            setOnApplyWindowInsetsListener { _, insets ->
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    val ime = WindowInsets.Type.ime()
                    onKeyboard(insets.isVisible(ime), insets.getInsets(ime).bottom)
                }
                insets
            }
        }

        // 标题栏：按住拖动；右边是「收起」
        val titleBar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(context.getColor(R.color.term_title_bg))
        }
        titleText = TextView(context).apply {
            typeface = mono
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setTextColor(context.getColor(R.color.term_title_text))
            setPadding(dp(10), 0, 0, 0)
            gravity = Gravity.CENTER_VERTICAL
            maxLines = 1
        }
        val hideButton = TextView(context).apply {
            text = context.getString(R.string.window_hide_glyph)
            contentDescription = context.getString(R.string.window_hide)
            typeface = mono
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            setTextColor(context.getColor(R.color.term_title_text))
            gravity = Gravity.CENTER
            setOnClickListener { onHideRequested() }
            isFocusable = false // 只给手指点；不然接了实体键盘会留一块高亮
        }
        titleBar.addView(titleText, LinearLayout.LayoutParams(0, MATCH_PARENT, 1f))
        titleBar.addView(hideButton, LinearLayout.LayoutParams(dp(44), MATCH_PARENT))
        installDrag(titleText)
        root.addView(titleBar, LinearLayout.LayoutParams(MATCH_PARENT, dp(TITLE_DP)))

        // 文字区
        display = TerminalTextView(context).apply {
            typeface = mono
            setTextSize(TypedValue.COMPLEX_UNIT_SP, FONT_SP)
            setTextColor(context.getColor(R.color.term_text))
            cursorColor = context.getColor(R.color.term_text)
            setLineSpacing(dp(2).toFloat(), 1f)
            setPadding(dp(8), dp(6), dp(14), dp(6))
            setText("", TextView.BufferType.EDITABLE)
            setOnTouchListener { _, event ->
                if (event.actionMasked == MotionEvent.ACTION_DOWN) {
                    touchX = event.x
                    touchY = event.y
                }
                false // 只记位置，点按照常交给下面的点击处理
            }
            setOnClickListener {
                // 点在她给的选项、可以点的图上：算选了这一项，不弹键盘
                if (pickAt(touchX, touchY)) return@setOnClickListener
                tapped(WindowPart.TEXT)
                openInput()
            }
            isFocusable = false
            addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> stick() }
        }
        scroll = ScrollView(context).apply {
            isFillViewport = true
            isVerticalScrollBarEnabled = true
            overScrollMode = View.OVER_SCROLL_NEVER
            addView(this@TerminalWindow.display, MATCH_PARENT, WRAP_CONTENT)
            // 手指翻动以后，看停在哪儿：离底很近就接着跟，翻上去了就不跟
            setOnScrollChangeListener { _, _, _, _, _ -> pinned = isAtBottom() }
            addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> stick() }
        }
        root.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))

        // 输入行
        val inputRow = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(context.getColor(R.color.term_title_bg))
        }
        field = InputField(context).apply {
            typeface = mono
            setTextSize(TypedValue.COMPLEX_UNIT_SP, FONT_SP)
            setTextColor(context.getColor(R.color.term_title_text))
            setHintTextColor(context.getColor(R.color.term_notice))
            hint = context.getString(R.string.window_input_hint)
            background = null
            setPadding(dp(10), dp(6), dp(4), dp(6))
            inputType = InputType.TYPE_CLASS_TEXT
            imeOptions = EditorInfo.IME_ACTION_SEND or EditorInfo.IME_FLAG_NO_FULLSCREEN
            // 字多了自己折行，但回车仍然是「发送」
            setHorizontallyScrolling(false)
            maxLines = 3
            filters = arrayOf(InputFilter.LengthFilter(TerminalBody.MAX_USER_CHARS))
            setOnEditorActionListener { _, actionId, event ->
                val enter = event != null && event.keyCode == KeyEvent.KEYCODE_ENTER &&
                    event.action == KeyEvent.ACTION_DOWN
                if (actionId == EditorInfo.IME_ACTION_SEND || enter) {
                    send()
                    true
                } else {
                    false
                }
            }
            setOnTouchListener { _, event ->
                if (!inputOpen && event.actionMasked == MotionEvent.ACTION_UP) openInput()
                false
            }
            // 还在打字：告诉身体一声（只说「在打」，不带内容），她会等这几句都发完再回
            addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(text: CharSequence?, start: Int, count: Int, after: Int) {}

                override fun onTextChanged(text: CharSequence?, start: Int, before: Int, count: Int) {}

                override fun afterTextChanged(text: Editable?) {
                    if (!text.isNullOrEmpty()) body.userIsTyping()
                }
            })
            onBackWhileTyping = { closeInput() }
        }
        val sendButton = TextView(context).apply {
            text = context.getString(R.string.window_send_glyph)
            contentDescription = context.getString(R.string.window_send)
            typeface = mono
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
            setTextColor(context.getColor(R.color.term_title_text))
            gravity = Gravity.CENTER
            setOnClickListener {
                if (!inputOpen) openInput() else send()
            }
            isFocusable = false
        }
        inputRow.addView(field, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        inputRow.addView(sendButton, LinearLayout.LayoutParams(dp(44), MATCH_PARENT))
        root.addView(inputRow, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        built = true
    }

    // ---- 单位换算 ----

    private fun dp(value: Int): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), context.resources.displayMetrics).toInt()

    /** dp → 像素（四舍五入，这样换过去再换回来还是原来的数）。 */
    private fun toPx(dp: Int): Int = (dp * context.resources.displayMetrics.density).roundToInt()

    private fun toDp(px: Int): Int = (px / context.resources.displayMetrics.density).roundToInt()

    private fun sp(value: Int): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, value.toFloat(), context.resources.displayMetrics)
            .roundToInt().coerceAtLeast(1)

    companion object {
        const val DEFAULT_WIDTH_DP = 280
        const val DEFAULT_HEIGHT_DP = 210

        /** 再小就连标题栏和输入行都放不下了。 */
        const val MIN_WIDTH_DP = 160
        const val MIN_HEIGHT_DP = 120

        private const val TITLE_DP = 32
        private const val FONT_SP = 13f
        private const val CURSOR_BLINK_MS = 530L

        /** 她画的图：一格最大多少 dp、整张图最长的一边最多多少 dp、留几张画好的 */
        private const val PICTURE_CELL_DP = 10
        private const val PICTURE_MAX_DP = 180
        private const val PICTURE_CACHE = 24

        /** 她挪窗口、改大小时，平滑地过去要多久。 */
        private const val GLIDE_MS = 320L
        private const val SAVE_DELAY_MS = 400L
        private const val MAX_REVERSALS_KEPT = 20

        /** 一次拖动最多记多少个位置（拖得再久也够判断是不是在晃） */
        private const val MAX_DRAG_SAMPLES = 5000

        /** 悬浮窗要用「窗口用的」上下文来搭界面，并带上程序的深色主题。 */
        private fun windowContext(base: Context): Context {
            val visual = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                val display = base.getSystemService(DisplayManager::class.java).getDisplay(Display.DEFAULT_DISPLAY)
                base.createDisplayContext(display)
                    .createWindowContext(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY, null)
            } else {
                base
            }
            return ContextThemeWrapper(visual, R.style.AtiTheme)
        }
    }
}
