package ati.core.body

/**
 * 文字窗口这种身体里，和「画在哪」无关的那一半：逐字输出、屏幕上有哪些字、字号和颜色、暂停、收用户的话。
 *
 * 安卓那一边的悬浮窗只做这几件事：照 [transcript] 把字画出来；
 * [wantsTicks] 为真时定时调用 [tick]；把用户输入的字交给 [userSays]；
 * 把「怎么动窗口」接到 [windowController] 上。
 */
class TerminalBody(
    defaultCps: Double = DEFAULT_CPS,
    maxChars: Int = DEFAULT_MAX_CHARS,
    fontSize: Int = DEFAULT_FONT_SIZE,
    textColor: String = DEFAULT_TEXT_COLOR,
    /** 和上一段字隔了这么久（秒）才又有新的话时，中间空一行。0 = 不空。和电脑版一样默认一分钟。 */
    private val blankLineAfterSeconds: Double = DEFAULT_BLANK_LINE_AFTER_SECONDS,
    private val wallClockMs: () -> Long = System::currentTimeMillis,
) : Body, InteractionSurface {

    /** 除了 [BodyListener] 的那几样，还想知道「要不要定时推进」的人用这个。 */
    interface Listener : BodyListener {
        /** 需不需要定时调用 [tick] 变了。 */
        fun wantsTicksChanged(wants: Boolean) {}

        /** 选项、图的样子变了（开着的收回了、用户点了）：画的一边照 [inlineState] 重画。 */
        fun interactionsChanged() {}
    }

    override val bodyType: String get() = BODY_TYPE

    /**
     * 窗口控制。窗口那一边（安卓）建好以后接上来；没接的时候是一个「没有窗口」的替身：
     * 什么都不做，状态是「不可见」。
     */
    override var windowController: WindowController = NoWindow

    val transcript = Transcript(maxChars)

    /** 她之后输出的文字的字号（sp）和颜色。 */
    var fontSize: Int = fontSize
        private set

    var textColor: String = textColor
        private set

    private val engine = TypingEngine(defaultCps)
    private val listeners = ArrayList<BodyListener>()

    /** 窗口里最后一次出现字（不算光是换行）是什么时候。还没有字时是 null。 */
    private var lastTextAtMs: Long? = null

    init {
        engine.listener = object : TypingEngine.Listener {
            override fun jobStarted(jobId: Int) = beginEntry()

            // 字号和颜色在文字真正显示的那一刻才用上
            override fun textReady(jobId: Int, text: String) =
                put(Voice.HER, text, TextStyle(this@TerminalBody.fontSize, this@TerminalBody.textColor))

            override fun jobFinished(jobId: Int) = each { it.outputFinished(jobId) }

            override fun jobCancelled(jobId: Int) = each { it.outputCancelled(jobId) }

            override fun wantsTicksChanged(wants: Boolean) = each { (it as? Listener)?.wantsTicksChanged(wants) }
        }
    }

    override fun addListener(listener: BodyListener) {
        listeners.add(listener)
    }

    override fun removeListener(listener: BodyListener) {
        listeners.remove(listener)
    }

    private inline fun each(action: (BodyListener) -> Unit) {
        for (listener in listeners.toList()) action(listener)
    }

    /**
     * 接下来的字从新的一行开始。和上一段字隔了一阵（[blankLineAfterSeconds]）的话，中间再空一行：
     * 隔了很久才出现的话不和之前的连在一起。
     */
    private fun beginEntry() {
        transcript.beginLine()
        val last = lastTextAtMs ?: return
        if (blankLineAfterSeconds > 0 && wallClockMs() - last >= blankLineAfterSeconds * 1000) transcript.blankLine()
    }

    private fun put(voice: Voice, text: String, style: TextStyle? = null, tag: InlineTag? = null) {
        transcript.append(voice, text, style, tag)
        if (text.any { it != '\n' }) lastTextAtMs = wallClockMs()
    }

    /** 在末尾空出一行（已经空着、或者什么都还没有时不做）。 */
    fun addBlankLine() = transcript.blankLine()

    /** 是否正在输出文字（或有排着队还没输出的）。 */
    val isTyping: Boolean get() = engine.isActive

    val pendingOutputs: Int get() = engine.pendingCount

    val wantsTicks: Boolean get() = engine.wantsTicks

    /** 过了 [elapsedMs] 毫秒。[wantsTicks] 为真时由外面定时调用。 */
    fun tick(elapsedMs: Double) = engine.advance(elapsedMs)

    /**
     * 用户输入了一段字。显示在窗口里，并通知出去。
     * 空的（只有空白）不算，返回 false。太长的截到 [MAX_USER_CHARS] 个字。
     */
    fun userSays(text: String): Boolean {
        var clean = text.replace("\r\n", "\n").replace("\r", "\n").trim()
        if (clean.isEmpty()) return false
        if (clean.length > MAX_USER_CHARS) {
            var end = MAX_USER_CHARS
            if (Character.isHighSurrogate(clean[end - 1])) end--
            clean = clean.substring(0, end)
        }
        beginEntry()
        put(Voice.USER, USER_PREFIX + clean + "\n")
        each { it.userMessage(clean) }
        return true
    }

    /**
     * 把以前说过的话直接摆进窗口（程序重新起来时，从记忆里拿上一次最后的几句）。
     * 不逐字打，也不当成新消息通知出去：这些话早就说过了，她不会因为它们再被叫醒。
     * 和平时一样：前后两句当时隔得久（[blankLineAfterSeconds]），中间空一行。
     */
    fun showPast(lines: List<PastLine>) {
        var previous: Double? = null
        for (line in lines) {
            val clean = line.text.replace("\r\n", "\n").replace("\r", "\n").trim('\n')
            if (clean.isEmpty()) continue
            transcript.beginLine()
            val at = line.atSeconds
            if (blankLineAfterSeconds > 0 && at != null && previous != null && at - previous >= blankLineAfterSeconds) {
                transcript.blankLine()
            }
            if (at != null) previous = at
            when (line.voice) {
                Voice.USER -> put(Voice.USER, USER_PREFIX + clean + "\n")
                Voice.HER -> {
                    // 照当时的字号和颜色摆；她现在的字号、颜色不动
                    val style = TextStyle(line.fontSize ?: fontSize, line.color ?: textColor)
                    if (line.cut) {
                        // 当时没说完就被打断了：照实标出来
                        put(Voice.HER, clean, style)
                        put(Voice.NOTICE, PAST_CUT_MARK + "\n")
                    } else {
                        put(Voice.HER, clean + "\n", style)
                    }
                }
                Voice.NOTICE -> put(Voice.NOTICE, clean + "\n")
            }
        }
    }

    /** 用户正在输入框里打字。只通知「在打」，内容不往外传。 */
    fun userIsTyping() = each { it.userTyping() }

    override fun typeText(text: String, charsPerSecond: Double?): Int = engine.enqueue(text, charsPerSecond)

    override fun appendText(text: String): Int = engine.enqueue(text, instant = true)

    override fun showNotice(text: String) {
        val clean = text.replace("\r\n", "\n").replace("\r", "\n").trim('\n')
        if (clean.isEmpty()) return
        beginEntry()
        put(Voice.NOTICE, clean + "\n")
    }

    override fun cancelOutput(outputId: Int?): List<Int> {
        if (outputId == null) return engine.cancelAll()
        return if (engine.cancel(outputId)) listOf(outputId) else emptyList()
    }

    override fun clearText() {
        transcript.clear()
        lastTextAtMs = null
        // 字没了，选项和图也跟着没了
        val hadOpen = current != null
        current = null
        chosen.clear()
        closed.clear()
        stillPictures.clear()
        if (hadOpen) interactionsChanged()
    }

    // ---- 选项和图（L2）：放在窗口里等用户点 ----

    override val interaction: InteractionSurface get() = this

    override var current: Interaction? = null
        private set

    private var nextInteractionId = 0

    /** 用户点了的：编号 → 第几项 */
    private val chosen = HashMap<Int, Int>()

    /** 收回了、被取代了的编号 */
    private val closed = HashSet<Int>()

    /** 不能点的图的编号 */
    private val stillPictures = HashSet<Int>()

    private fun interactionsChanged() = each { (it as? Listener)?.interactionsChanged() }

    /** 还开着的收回（不通知）。返回收回了几个。 */
    private fun closeCurrent(): Int {
        val open = current ?: return 0
        closed.add(open.id)
        current = null
        return 1
    }

    override fun offerChoices(options: List<String>): Pair<Int, Int> {
        val replaced = closeCurrent()
        val id = ++nextInteractionId
        beginEntry()
        // 一项一行：手机上手指点得准
        for ((index, option) in options.withIndex()) {
            put(Voice.HER, "[ $option ]", tag = InlineTag(id, index))
            put(Voice.HER, "\n")
        }
        current = Interaction(id, InteractionKind.CHOICES, options.toList())
        interactionsChanged()
        return id to replaced
    }

    override fun showPicture(picture: PixelPicture, clickable: Boolean): Triple<Int, Int, Boolean> {
        val replaced = if (clickable) closeCurrent() else 0
        val id = ++nextInteractionId
        beginEntry()
        put(Voice.HER, PICTURE_PLACEHOLDER, tag = InlineTag(id, 0, picture))
        put(Voice.HER, "\n")
        if (clickable) {
            current = Interaction(id, InteractionKind.PICTURE, listOf(picture.label), picture.label)
        } else {
            stillPictures.add(id)
        }
        interactionsChanged()
        return Triple(id, replaced, clickable)
    }

    override fun withdraw(): Int {
        val count = closeCurrent()
        if (count > 0) interactionsChanged()
        return count
    }

    override fun resolve(id: Int, index: Int): Interaction? {
        val open = current ?: return null
        if (open.id != id || index !in open.options.indices) return null
        chosen[id] = index
        current = null
        interactionsChanged()
        return open.copy(options = listOf(open.options[index]))
    }

    /** 窗口里第 [id] 个互动的第 [index] 项现在是什么样子。 */
    fun inlineState(id: Int, index: Int): InlineState = when {
        current?.id == id -> InlineState.OPEN
        chosen[id] == index -> InlineState.CHOSEN
        id in stillPictures -> InlineState.STILL
        else -> InlineState.CLOSED
    }

    /**
     * 用户点了窗口里的一个选项或一张图。点的是还开着的才算。
     * 暂停时不交给她、也不结束（选项留着，继续以后再点），窗口里提示一句。
     * 交出去了返回 true：和用户发来一条消息一样通知出去，消息是程序写的「点了哪一项」。
     */
    fun choose(id: Int, index: Int): Boolean {
        val open = current ?: return false
        if (open.id != id) return false
        if (isPaused) {
            showNotice(PAUSED_CHOICE_NOTICE)
            return false
        }
        val picked = resolve(id, index) ?: return false
        val message = choiceMessage(picked)
        each { it.userMessage(message) }
        return true
    }

    override fun setFontSize(size: Int) {
        fontSize = size
    }

    override fun setTextColor(color: String) {
        textColor = color
    }

    override fun setPaused(paused: Boolean) {
        if (paused == engine.isPaused) return
        if (paused) engine.pause() else engine.resume()
        each { it.pausedChanged(paused) }
    }

    override val isPaused: Boolean get() = engine.isPaused

    override fun observe(): BodyState = BodyState(
        bodyType = bodyType,
        window = windowController.state(),
        paused = isPaused,
        typing = isTyping,
        pendingOutputs = pendingOutputs,
        fontSize = fontSize,
        textColor = textColor,
    )

    /** 没有接上窗口时的替身。 */
    private object NoWindow : WindowController {
        override fun showPassive() {}
        override fun hide() {}
        override fun resize(width: Int, height: Int) {}
        override fun move(x: Int, y: Int) {}
        override fun setOpacity(opacity: Double) {}
        override fun minimumSize(): Pair<Int, Int> = 0 to 0
        override fun workArea(): ScreenArea = ScreenArea(0, 0, 0, 0)
        override fun state(): WindowState =
            WindowState(x = 0, y = 0, width = 0, height = 0, visible = false, opacity = 1.0, hiddenByUser = false)
    }

    companion object {
        const val BODY_TYPE = "terminal"

        /** 逐字输出的默认速度（每秒几个字），和电脑版一样。 */
        const val DEFAULT_CPS = 12.0

        /** 窗口里最多留多少个字。 */
        const val DEFAULT_MAX_CHARS = 20_000

        /** 她的字默认的字号（sp）和颜色。 */
        const val DEFAULT_FONT_SIZE = 13
        const val DEFAULT_TEXT_COLOR = "#b8e6bd"

        /** 用户一次最多发多少个字。 */
        const val MAX_USER_CHARS = 4_000

        /** 用户的话前面的记号。 */
        const val USER_PREFIX = "> "

        /** 隔多久算「隔了一阵」（秒）。 */
        const val DEFAULT_BLANK_LINE_AFTER_SECONDS = 60.0

        /** 窗口的字里，一张图占的那个位置（画的一边换成图） */
        const val PICTURE_PLACEHOLDER = "\uFFFC"
    }
}

/**
 * 以前说过的一句话：谁说的、说了什么、当时是什么时候（秒；不知道就是 null）。
 * [fontSize]、[color]：她当时用的字号和颜色（不知道、或者当时就是默认的，是 null）。[cut]：这一句当时没说完就被打断了。
 */
data class PastLine(
    val voice: Voice,
    val text: String,
    val atSeconds: Double? = null,
    val fontSize: Int? = null,
    val color: String? = null,
    val cut: Boolean = false,
)

/** 摆回以前的话时，标在没说完的那一句后面 */
const val PAST_CUT_MARK = " [没说完]"
