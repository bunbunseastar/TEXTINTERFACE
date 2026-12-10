package ati.core.actions

/**
 * 动作的数值上限。这些是用户的规矩：角色改不了，外来的文字和记忆也改不了。
 *
 * 每一项都有硬性边界（下面 init 里检查），设置出了边界就直接报错，不悄悄改成别的值。
 * 默认值是照手机的屏幕定的（一部手机大约 360–430 dp 宽）。
 */
data class Limits(
    /**
     * 窗口的最大尺寸（dp）。实际还会受屏幕可用区域限制，窗口不会超出屏幕。
     * 默认不让窗口盖满整个手机屏幕：盖满了，用户就点不到窗口后面的东西了。
     */
    val maxWindowWidth: Int = 360,
    val maxWindowHeight: Int = 480,
    /** 角色文字字号的范围（sp） */
    val minFontSize: Int = 8,
    val maxFontSize: Int = 48,
    /** 窗口最低不透明度。硬性下限 0.1，防止窗口完全看不见。 */
    val minOpacity: Double = 0.3,
    /** 单次 wait 的最长秒数 */
    val maxWaitSeconds: Double = 600.0,
    /** 单段文字的最大字符数 */
    val maxTextLength: Int = 10_000,
    /** 角色自己指定打字速度时，最快每秒几个字。超过时按这个速度。 */
    val maxTypingSpeed: Double = 20.0,
    /** 每分钟最多执行的动作数 */
    val maxActionsPerMinute: Int = 120,
    /** 最多允许排队等待执行的动作数 */
    val maxQueueLength: Int = 100,
    /** 用户亲手收起窗口之后，是否允许角色自己把窗口重新显示出来 */
    val allowReappearAfterUserClose: Boolean = false,
    /** 她突然用很大的字喊一句（shout）时，字最大多少 sp */
    val maxShoutFontSize: Int = 64,
    /**
     * 她自己收起的窗口被用户连着重新打开这么多次之后，
     * [hideWaitAfterUserMinutes] 分钟里不能再收（0 分钟 = 不用等）。
     */
    val hideTimesBeforeWait: Int = 3,
    val hideWaitAfterUserMinutes: Int = 30,
    /** offer_choices：一组最多几项、每项最多几个字（和电脑版的默认一样） */
    val maxChoiceOptions: Int = 6,
    val maxChoiceLength: Int = 20,
    /** draw_picture：图最多多少格见方 */
    val maxPictureSize: Int = 64,
) {
    init {
        bound("maxWindowWidth", maxWindowWidth in 100..Hard.MAX_WINDOW_SIZE)
        bound("maxWindowHeight", maxWindowHeight in 60..Hard.MAX_WINDOW_SIZE)
        bound("minFontSize", minFontSize in 6..96)
        bound("maxFontSize", maxFontSize in 6..96)
        bound("minFontSize 不能大于 maxFontSize", minFontSize <= maxFontSize)
        bound("minOpacity", minOpacity in 0.1..1.0)
        bound("maxWaitSeconds", maxWaitSeconds > 0.0 && maxWaitSeconds <= Hard.MAX_WAIT_SECONDS)
        bound("maxTextLength", maxTextLength in 1..Hard.MAX_TEXT_LENGTH)
        bound("maxTypingSpeed", maxTypingSpeed in Hard.MIN_SPEED..Hard.MAX_SPEED)
        bound("maxActionsPerMinute", maxActionsPerMinute in 1..6000)
        bound("maxQueueLength", maxQueueLength in 1..Hard.MAX_BATCH)
        bound("maxShoutFontSize", maxShoutFontSize in 24..400)
        bound("hideTimesBeforeWait", hideTimesBeforeWait in 1..10)
        bound("hideWaitAfterUserMinutes", hideWaitAfterUserMinutes in 0..1440)
        bound("maxChoiceOptions", maxChoiceOptions in 1..Hard.MAX_CHOICES)
        bound("maxChoiceLength", maxChoiceLength in 1..Hard.MAX_CHOICE_LENGTH)
        bound("maxPictureSize", maxPictureSize in 1..Hard.MAX_PICTURE_SIZE)
    }

    private fun bound(what: String, ok: Boolean) {
        require(ok) { "上限设置不合法：$what" }
    }
}

/**
 * 权限管理：哪些动作允许执行、数值上限是多少、执行得是否太频繁。
 *
 * 没有明确允许的动作一律禁止。角色无法通过任何动作修改这里的规则；
 * 外部输入和记忆内容也只是数据，不会改变权限。
 *
 * [setEnabled]、[setAllowReappear] 只给用户的界面用。
 *
 * [granted]：能力管理（以后的「能力等级」）。一个动作要在这里允许、并且作为能力开放给了角色，才算可以使用。
 * 没有接上时一律算开放。
 *
 * [clockSeconds]：只增不减的钟（秒），用来数「最近一分钟」。
 */
class PermissionManager(
    actions: Map<String, Boolean>,
    limits: Limits = Limits(),
    private val clockSeconds: () -> Double,
    private var granted: ((String) -> Boolean)? = null,
) {
    var limits: Limits = limits
        private set

    private val enabled = LinkedHashMap(actions)
    private val recent = ArrayDeque<Double>()

    // ---- 动作开关 ----

    fun setGrantedCheck(check: ((String) -> Boolean)?) {
        granted = check
    }

    /** 权限表（以及用户界面上的开关）是否允许这个动作。 */
    fun isConfigured(action: String): Boolean = enabled[action] == true

    /** 这项能力是否开放给了角色。 */
    fun isGranted(capability: String): Boolean = granted?.invoke(capability) ?: true

    /** 这个动作现在能不能用。没有明确允许的一律为否。 */
    fun isEnabled(action: String): Boolean = isConfigured(action) && isGranted(action)

    /** 用户在界面上开关一个动作。 */
    fun setEnabled(action: String, on: Boolean) {
        enabled[action] = on
    }

    /** 用户在设置里打开或关掉「她可以把你收起的窗口自己叫出来」。 */
    fun setAllowReappear(on: Boolean) {
        limits = limits.copy(allowReappearAfterUserClose = on)
    }

    fun enabledActions(): List<String> = enabled.keys.filter { isEnabled(it) }

    /** 现在的权限表（动作名 → 允许没有）。 */
    fun table(): Map<String, Boolean> = LinkedHashMap(enabled)

    /** 权限表里出现、但程序中并不存在的动作名称。 */
    fun unknownActions(registered: Iterable<String>): List<String> {
        val known = registered.toSet()
        return enabled.keys.filter { it !in known }.sorted()
    }

    // ---- 频率限制 ----

    /** 登记一次动作执行。最近一分钟内的次数已达上限时返回 false，且不登记。 */
    fun tryConsumeRate(): Boolean {
        val now = clockSeconds()
        dropExpired(now)
        if (recent.size >= limits.maxActionsPerMinute) return false
        recent.addLast(now)
        return true
    }

    fun recentActionCount(): Int {
        dropExpired(clockSeconds())
        return recent.size
    }

    private fun dropExpired(now: Double) {
        while (recent.isNotEmpty() && now - recent.first() >= RATE_WINDOW_SECONDS) recent.removeFirst()
    }

    companion object {
        /** 统计动作频率的时间窗口（秒） */
        const val RATE_WINDOW_SECONDS = 60.0
    }
}
