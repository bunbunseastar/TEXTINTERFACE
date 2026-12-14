package ati.core.emotion

import ati.core.Cancellable
import ati.core.MainThread
import ati.core.actions.ActionRegistry
import ati.core.actions.ActionSpec
import ati.core.actions.ParamDoc
import ati.core.actions.readParams
import ati.core.agent.EVENT_WINDOW_CLICKED
import ati.core.agent.EVENT_WINDOW_PRESSED
import ati.core.agent.EVENT_WINDOW_SHAKEN
import ati.core.agent.formatDuration
import ati.core.log.Logger
import ati.core.memory.MemoryStore
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.abs
import kotlin.math.roundToInt

/*
 * 真的睡觉（照电脑版的 emotion/slumber 重写）。
 *
 * 她自己用 go_to_sleep 动作说「我去睡了」，之后真的不理人：
 *
 * - 什么时候睡、睡多久，只由她自己说（动作里的 minutes；不填就按现在的困意睡到不困）。程序不替她决定去睡。
 * - 睡着以后：不自主醒来（调度器不叫她）；用户发来的话她听不见，程序先收着，醒来才给她看（不调用模型）；
 *   用户解锁了手机、窗口被挪了这些她也不知道。
 * - 用户摇手机、拖着窗口晃、连着点、按住窗口，算「弄她」。几分钟之内弄够了次数才醒：刚睡下、快睡够时 2 次，
 *   平时 3 次，困意还很重（睡得沉）时 4 次。
 * - 到了她打算睡到的时间自己醒；用户点「叫醒她」一定会醒（用户说了算）。
 * - 醒来时程序把事实告诉她（睡了多久、怎么醒的、睡着时收到了什么、现在困意多少）。还困就接着睡，是她自己的决定
 *   （再用一次 go_to_sleep）；程序不掷骰子替她决定，也没有任何固定的梦话、起床台词。
 * - 睡着时困意掉得快、精力回得快（见 Model.kt 的 drift）。
 * - 状态存在记忆库的 agent_state 里：睡着的时候程序被关掉（或者被系统清掉），再起来时没到时间就还睡着；
 *   收着的消息不会丢。
 *
 * 暂停、退出、收起窗口不受影响，用户随时可以做。只在界面主线程里用。
 *
 * 手机上的定时器不准（手机睡着时会停）：所以除了定时器，外面在屏幕亮起时也要叫一次 [checkDue]。
 */

const val GO_TO_SLEEP = "go_to_sleep"

/** 「自己去睡觉」默认允许。和 DEFAULT_PERMISSIONS 一样明写。 */
val SLEEP_PERMISSIONS: Map<String, Boolean> = linkedMapOf(GO_TO_SLEEP to true)

/** agent_state 里：{"since": 时间, "until": 时间, "held": [[时间, 文字], ...], "disturbed": [[时间, 哪种], ...]} */
const val SLUMBER_STATE = "slumber"

/** 怎么醒的 */
const val WAKE_NATURAL = "natural"
const val WAKE_DISTURBED = "disturbed"
const val WAKE_BY_USER = "user"

/** 睡得多沉 */
enum class Depth { LIGHT, NORMAL, DEEP }

/** 用户摇了手机（只在她睡着时才听，见 app 那一层） */
const val PHONE_SHAKEN = "phone_shaken"

/** 会把她弄醒的事，和写给她看的说法 */
val DISTURBING: Map<String, String> = linkedMapOf(
    PHONE_SHAKEN to "摇了手机",
    EVENT_WINDOW_SHAKEN to "拖着窗口来回晃",
    EVENT_WINDOW_CLICKED to "连着点了窗口",
    EVENT_WINDOW_PRESSED to "按住了窗口",
)

/** 刚睡下这么久之内算睡得浅；睡到打算的时间只剩这个比例时也算浅 */
const val LIGHT_AT_START_SECONDS = 5 * 60.0
const val LIGHT_NEAR_END = 0.15

/** 困意到这个数算睡得沉；低于这个数算已经睡够（弄醒了不算没睡够） */
const val DEEP_DROWSY = 60.0
const val ENOUGH_DROWSY = 30.0

/** 醒来之后这么久之内，附上「刚睡醒」或「被吵醒」那一段倾向 */
const val WOKE_SECONDS = 15 * 60.0

/** 收着的消息最多留多少条（再多就只留最新的） */
const val MAX_HELD = 50

/** 程序说的话，不是她的台词 */
const val ASLEEP_NOTICE =
    "[她睡着了，听不见。这句话她醒来才会看到。想叫醒她：摇一摇手机，或者拖着窗口来回晃、连着点、按住窗口，多来几次；" +
        "也可以打开 ATI 的主界面，点「叫醒她」。]"

/** 用户在「她的情绪」页关掉了「摇手机能叫醒她」时，换成这一句 */
const val ASLEEP_NOTICE_NO_SHAKE =
    "[她睡着了，听不见。这句话她醒来才会看到。想叫醒她：拖着窗口来回晃、连着点、按住窗口，多来几次；" +
        "也可以打开 ATI 的主界面，点「叫醒她」。]"

const val GO_TO_SLEEP_DESCRIPTION =
    "去睡觉。minutes 是打算睡多少分钟；不填就按你现在的困意睡到不困。" +
        "要睡就得用这个动作：只在话里说去睡了而不用它，你其实还醒着，困意不会掉，精力也不会回来。" +
        "睡着以后：到时间自己醒；这期间你不会自主醒来，用户发来的话你听不见、醒来才看到；" +
        "用户拖着窗口来回晃、连着点、按住窗口（还有摇手机，用户可以把这一样关掉），几分钟里来好几次才会把你弄醒（睡得越沉越难醒）。" +
        "睡着时困意掉得很快、精力回得也快。被弄醒以后还困，可以再用一次接着睡。"

/**
 * 她在话里说自己要去睡了，这一次的决定里却没有 go_to_sleep：程序把这件事告诉她，让她重新输出一次。
 * 睡不睡还是她自己定，程序不替她去睡。
 */
const val ONLY_SAID_NOTE =
    "（程序说明）你刚才这次输出还没有执行。里面的话说到你自己要去睡了，动作里却没有 go_to_sleep：" +
        "这样话说完你还是醒着的，困意不会掉，精力也不会回来。\n" +
        "真的要睡：重新输出一次完整的 JSON，话可以照旧，在动作的最后加上 go_to_sleep" +
        "（minutes 写打算睡多少分钟，不写就按现在的困意）。\n" +
        "并不打算现在睡（只是随口一说，或者说的不是你自己）：把刚才的输出原样再返回一次。"

/** 把话切成小句：(小句, 后面跟着的标点) */
private val CLAUSE = Regex("([^。！？!?，,；;：:、…~～\\s]+)([。！？!?，,；;：:、…~～\\s]*)")

/** 小句里有这些，就不算她在说「我现在要去睡了」：说的是别人、在劝人、在否定、在说过去或以后的事 */
private val NOT_NOW = Regex(
    "你|您|他|她|它|谁|大家|咱|吗|吧$|快|早点|赶紧|好好睡|不睡|没睡|别睡|睡不|不想睡|不去睡|不能睡|不用睡|不敢睡|还不|" +
        "刚|昨|上次|之前|以前|已经|睡醒|睡着|睡过|睡得|睡了[一二两三四五六七八九十半几多好很0-9]|才睡|再睡|" +
        "如果|要是|等会|待会|晚点|明天|以后|的时候"
)

/** 小句里有这些，才算在说要去睡 */
private val GOING = Regex("去睡|睡觉去|睡去|[我先就]睡|睡[了啦咯喽][哦呀啊嗷]?$|睡觉[了啦]?$|睡一?[会下]|睡个|眯一?[会下]|眯个|补个?觉")
private val GOING_EN = Regex("\\b(?:going|go|off|heading) to (?:sleep|bed)\\b|\\btake a nap\\b", RegexOption.IGNORE_CASE)
private val SENTENCE_EN = Regex("[.!?。！？\\n]+")
private val NOT_NOW_EN = Regex("\\byou\\b|\\bnot\\b|n't\\b|\\bif\\b|\\bshould\\b", RegexOption.IGNORE_CASE)

/**
 * 她要说的这些话里，有没有一小句是在说「我现在要去睡了」。
 *
 * 只认得出最常见的说法，认不出就当没有（那就什么都不多做）。
 * [others]：别人的名字（用户的称呼）：小句里提到了，就当是在说别人。问句不算。
 */
fun saysGoingToSleep(texts: List<String>, others: List<String> = emptyList()): Boolean {
    val names = others.map { it.trim() }.filter { it.isNotEmpty() }
    for (text in texts) {
        for (match in CLAUSE.findAll(text)) {
            val clause = match.groupValues[1]
            val tail = match.groupValues[2]
            if ('？' in tail || '?' in tail || names.any { it in clause }) continue
            if (GOING.containsMatchIn(clause) && !NOT_NOW.containsMatchIn(clause)) return true
        }
        for (sentence in SENTENCE_EN.split(text)) {
            if (GOING_EN.containsMatchIn(sentence) && !NOT_NOW_EN.containsMatchIn(sentence)) return true
        }
    }
    return false
}

private val SPOKEN = setOf("type_text", "append_text", "shout")

/** 一次决定里她要说的话。 */
fun spokenTexts(actions: List<Any?>): List<String> = actions.mapNotNull { item ->
    val action = item as? Map<*, *> ?: return@mapNotNull null
    if (action["action"] !in SPOKEN) return@mapNotNull null
    (action["params"] as? Map<*, *>)?.get("text") as? String
}

/** 睡觉的几个数。默认值和电脑版一样。 */
data class RestSettings(
    /** 最少睡多少分钟、最多睡多少小时（她写的时间超出就改到范围里） */
    val minMinutes: Double = 10.0,
    val maxHours: Double = 10.0,
    /** 要弄她几次才醒：睡得浅、平时、睡得沉 */
    val disturbancesLight: Int = 2,
    val disturbances: Int = 3,
    val disturbancesDeep: Int = 4,
    /** 这么多秒之内的几次才算在一起 */
    val disturbWindowSeconds: Double = 180.0,
    /** 她在话里说去睡了、却没有用 go_to_sleep 时，把这件事告诉她、让她重新输出一次 */
    val remindWhenOnlySaid: Boolean = true,
) {
    init {
        require(minMinutes in 1.0..600.0) { "最少睡的时间要在 1 到 600 分钟之间" }
        require(maxHours in 0.5..24.0 && maxHours * 60 >= minMinutes) { "最多睡的时间要在 0.5 到 24 小时之间，并且不短于最少的" }
        require(disturbancesLight in 1..20 && disturbances in 1..20 && disturbancesDeep in 1..20) { "弄醒要的次数要在 1 到 20 之间" }
        require(disturbWindowSeconds in 10.0..3600.0) { "disturbWindowSeconds 要在 10 到 3600 之间" }
    }
}

class GoToSleepParams(val minutes: Double?)

class Slumber(
    /** 现在用的记忆库；打不开时为 null（那样睡着的事只在这一次运行里记得） */
    private val store: () -> MemoryStore?,
    private val emotion: EmotionService,
    private val main: MainThread,
    private val log: Logger,
    var settings: () -> RestSettings = { RestSettings() },
    /** 她现在能不能睡觉（go_to_sleep 开放了没有）。不能睡时困意不涨。 */
    private val available: () -> Boolean = { true },
    /** 在她的窗口里显示一行程序的说明（她睡着时用户发来消息，说明一次） */
    private val notify: ((String) -> Unit)? = null,
    /** 别人的名字（用户的称呼），见 [onlySaidNote] */
    private val names: () -> List<String> = { emptyList() },
    private val clock: () -> Double = { System.currentTimeMillis() / 1000.0 },
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    interface Listener {
        /** 睡着了或者醒了，或者收着的消息变了（界面刷新用）。 */
        fun changed() {}

        /** 醒了：怎么醒的、写给她看的事实、睡着时收着的用户消息。 */
        fun woke(reason: String, details: List<String>, held: List<String>) {}
    }

    private val listeners = ArrayList<Listener>()

    var since: Double? = null
        private set
    var until: Double? = null
        private set
    private val held = ArrayList<Pair<Double, String>>()
    private val disturbed = ArrayList<Pair<Double, String>>()
    private var noticed = false

    /** 摇手机能不能叫醒她（用户在「她的情绪」页可以关掉）：只影响告诉用户的那句说明，听不听摇晃在 app 那一层 */
    var shakeWakes: () -> Boolean = { true }

    /** 上一次醒来：什么时候、是不是没睡够 */
    private var lastWake: Pair<Double, Boolean>? = null
    private var timer: Cancellable? = null

    fun addListener(listener: Listener) {
        listeners.add(listener)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    private fun changed() {
        for (listener in listeners.toList()) listener.changed()
    }

    // ---- 现在 ----

    val asleep: Boolean get() = since != null

    val heldCount: Int get() = held.size

    /** 给情绪服务：她现在是睡着、醒着，还是不能睡觉。 */
    fun restMode(): Rest {
        if (asleep) return Rest.ASLEEP
        return try {
            if (available()) Rest.AWAKE else Rest.NO_SLEEP
        } catch (error: Exception) {
            log.error("判断她能不能睡觉时出错", error)
            Rest.NO_SLEEP
        }
    }

    private fun clockText(at: Double): String = CLOCK.format(Instant.ofEpochMilli((at * 1000).toLong()).atZone(zone()))

    /** 给用户看的一句话（情绪页、通知）。 */
    fun describe(): String {
        val from = since ?: return "醒着"
        val to = until ?: return "醒着"
        val left = to - clock()
        val text = StringBuilder("睡着了：${clockText(from)} 睡的，打算睡到 ${clockText(to)}")
        if (left > 0) text.append("（还有 ${formatDuration(left)}）")
        if (held.isNotEmpty()) text.append("；你发的 ${held.size} 条消息她醒来才会看到")
        return text.toString()
    }

    /** 另外要附的倾向段名：刚睡醒，或者没睡够被弄醒。 */
    fun sections(): List<String> {
        val (at, early) = lastWake ?: return emptyList()
        if (asleep || clock() - at > WOKE_SECONDS) return emptyList()
        return listOf(if (early) "被吵醒" else "刚睡醒")
    }

    /** 现在睡得多沉：浅（刚睡下、快到点、已经睡够）、沉（还很困）、一般。醒着算一般。 */
    fun depth(now: Double = clock()): Depth {
        val from = since ?: return Depth.NORMAL
        val to = until ?: return Depth.NORMAL
        val total = maxOf(1.0, to - from)
        val drowsy = emotion.current(now).dim("drowsy")
        if (now - from < LIGHT_AT_START_SECONDS || to - now <= LIGHT_NEAR_END * total || drowsy < ENOUGH_DROWSY) return Depth.LIGHT
        return if (drowsy >= DEEP_DROWSY) Depth.DEEP else Depth.NORMAL
    }

    /** 现在要弄她几次才醒。 */
    fun needed(now: Double = clock()): Int {
        val current = settings()
        return when (depth(now)) {
            Depth.LIGHT -> current.disturbancesLight
            Depth.DEEP -> current.disturbancesDeep
            Depth.NORMAL -> current.disturbances
        }
    }

    /**
     * 这一次的决定里，她在话里说自己要去睡了、却没有用 go_to_sleep：返回要告诉她的那段事实；不是这样就返回 null。
     * 只在她醒着、能睡觉、设置里开着这一项时查。这里什么都不替她做。
     */
    fun onlySaidNote(actions: List<Any?>): String? {
        try {
            if (asleep || !settings().remindWhenOnlySaid || restMode() != Rest.AWAKE) return null
            if (actions.any { (it as? Map<*, *>)?.get("action") == GO_TO_SLEEP }) return null
            if (saysGoingToSleep(spokenTexts(actions), names())) return ONLY_SAID_NOTE
        } catch (error: Exception) {
            // 查不了就当没有，不能影响她说话
            log.error("查她是不是只说了去睡时出错", error)
        }
        return null
    }

    // ---- 睡 ----

    /** 她说去睡了。返回 (真的睡多少分钟, 打算睡到什么时候, 她写的时间有没有被改)。 */
    var transition: ((Double, Boolean) -> Unit)? = null

    fun follow(from: Double, to: Double) {
        if (to <= clock()) {
            if (!asleep) return
            if (held.isNotEmpty()) {
                wake("linked")
                return
            }
            timer?.cancel()
            timer = null
            since = null
            until = null
        } else {
            since = from
            until = to
            startTimer()
        }
        disturbed.clear()
        noticed = false
        save()
        changed()
    }

    fun fallAsleep(minutes: Double? = null): Triple<Int, Double, Boolean> {
        val current = settings()
        emotion.settle() // 睡之前的这段时间按醒着算好
        val now = clock()
        val wanted = minutes ?: sleepMinutesNeeded(emotion.current(now))
        val real = wanted.coerceIn(current.minMinutes, current.maxHours * 60.0).roundToInt()
        val clamped = minutes != null && abs(real - minutes) >= 1.0
        since = now
        until = now + real * 60.0
        transition?.invoke(now, true)
        held.clear()
        disturbed.clear()
        noticed = false
        save()
        startTimer()
        log.info("她去睡了：打算睡 $real 分钟，到 ${clockText(now + real * 60.0)}")
        changed()
        return Triple(real, now + real * 60.0, clamped)
    }

    private fun startTimer() {
        timer?.cancel()
        timer = null
        val to = until ?: return
        val wait = (maxOf(0.0, to - clock()) * 1000).toLong().coerceAtMost(MAX_TIMER_MS)
        timer = main.postDelayed(wait) {
            timer = null
            checkDue()
        }
    }

    /** 到了打算睡到的时间没有：到了就自己醒，没到就接着等。屏幕亮起时外面也叫一次（手机睡着时定时器不走）。 */
    fun checkDue() {
        val to = until ?: return
        if (!asleep) return
        if (clock() < to - 0.05) {
            startTimer()
            return
        }
        wake(WAKE_NATURAL)
    }

    // ---- 睡着时发生的事 ----

    /** 用户发来了消息。她睡着就收着，返回 true；醒着返回 false。 */
    fun hold(text: String): Boolean {
        if (!asleep) return false
        if (text.isNotEmpty()) {
            held.add(clock() to text)
            while (held.size > MAX_HELD) held.removeAt(0)
            save()
            log.info("她睡着了：用户的消息先收着（现在 ${held.size} 条）")
            changed()
        }
        if (!noticed && notify != null) {
            noticed = true
            notify.invoke(if (shakeWakes()) ASLEEP_NOTICE else ASLEEP_NOTICE_NO_SHAKE)
        }
        return true
    }

    /**
     * 用户动了窗口（[kind] 是事件类型）或者摇了手机（[PHONE_SHAKEN]）。
     * 她睡着就算弄了她一次（够了次数就醒），返回 true；醒着返回 false。
     */
    fun disturb(kind: String): Boolean {
        if (!asleep) return false
        val what = DISTURBING[kind] ?: return true // 挪了一下、重新打开：她睡着，不知道
        val now = clock()
        disturbed.add(now to kind)
        while (disturbed.size > MAX_DISTURBED) disturbed.removeAt(0)
        val window = settings().disturbWindowSeconds
        val recent = disturbed.count { now - it.first <= window }
        val need = needed(now)
        log.info("她睡着了：用户$what（几分钟里第 $recent 次，要 $need 次才醒）")
        if (recent >= need) wake(WAKE_DISTURBED) else save()
        return true
    }

    // ---- 醒 ----

    /** 醒来。本来就醒着时什么都不做，返回 false。 */
    fun wake(reason: String = WAKE_BY_USER): Boolean {
        val from = since ?: return false
        val to = until ?: return false
        timer?.cancel()
        timer = null
        emotion.settle() // 睡着的这段时间算好（困意掉、精力回）
        val now = clock()
        val slept = maxOf(0.0, now - from)
        val drowsy = emotion.current(now).dim("drowsy")
        val early = reason != WAKE_NATURAL && to - now > 60 && drowsy >= ENOUGH_DROWSY
        val kept = held.toList()
        val details = wakeDetails(reason, now, from, to, kept)
        since = null
        until = null
        held.clear()
        disturbed.clear()
        lastWake = now to early
        if (reason != "linked") transition?.invoke(if (reason == WAKE_NATURAL) to else now, reason != WAKE_NATURAL)
        save()
        emotion.onWoke(early, slept)
        val after = emotion.current(now)
        details.add(
            "现在困意 ${after.dim("drowsy").roundToInt()}（${DROWSY_NEUTRAL.roundToInt()} 是不困也不特别精神）、精力 ${after.energy.roundToInt()}。"
        )
        log.info("她醒了（$reason）：睡了 ${formatDuration(slept)}，收着的消息 ${kept.size} 条")
        changed()
        val texts = kept.map { it.second }
        for (listener in listeners.toList()) listener.woke(reason, details.toList(), texts)
        return true
    }

    private fun wakeDetails(reason: String, now: Double, from: Double, to: Double, kept: List<Pair<Double, String>>): ArrayList<String> {
        val lines = arrayListOf("你从 ${clockText(from)} 睡到现在（${clockText(now)}），睡了 ${formatDuration(now - from)}。")
        val counts = LinkedHashMap<String, Int>()
        for ((_, kind) in disturbed) counts[kind] = (counts[kind] ?: 0) + 1
        val how = counts.entries.joinToString("、") { "${DISTURBING[it.key]} ${it.value} 次" }
        val left = to - now
        val plan = if (left > 60) "你原本打算睡到 ${clockText(to)}，还差 ${formatDuration(left)}。" else ""
        when (reason) {
            WAKE_DISTURBED -> lines.add("你是被弄醒的：用户$how。$plan")
            WAKE_BY_USER -> lines.add("用户点了「叫醒她」，把你叫醒了。$plan")
            "linked" -> lines.add("你已在电脑上醒来，这是手机上等你看的留言。")
            else -> lines.add("到了你打算睡到的时间，自己醒了。")
        }
        if (how.isNotEmpty() && reason != WAKE_DISTURBED) lines.add("睡着的时候用户$how，那时没有把你弄醒。")
        if (kept.isNotEmpty()) {
            lines.add(
                "睡着的时候用户发来了 ${kept.size} 条消息（第一条在 ${clockText(kept[0].first)}），" +
                    "你那时没有听见，现在才看到，就是这次的用户消息。"
            )
        }
        return lines
    }

    // ---- 保存 ----

    private fun save() {
        val current = store() ?: return
        val value: Map<String, Any?>? = if (!asleep) null else linkedMapOf(
            "since" to since,
            "until" to until,
            "held" to held.map { listOf(it.first, it.second) },
            "disturbed" to disturbed.map { listOf(it.first, it.second) },
        )
        try {
            current.setState(SLUMBER_STATE, value)
        } catch (error: Exception) {
            log.error("记不下她睡着没有（这一次运行里照样算）", error)
        }
    }

    /**
     * 程序启动（或者记忆库换了）：记忆库里记着她是睡着的，就接着睡；已经过了打算睡到的时间，就算自己醒了。
     * 记忆库里没有记着，就是醒着。
     */
    fun resume() {
        timer?.cancel()
        timer = null
        since = null
        until = null
        held.clear()
        disturbed.clear()
        noticed = false
        lastWake = null
        val saved = try {
            store()?.getState(SLUMBER_STATE) as? Map<*, *>
        } catch (error: Exception) {
            log.error("读不出她上一次睡着没有", error)
            null
        }
        if (saved == null) {
            changed()
            return
        }
        val from = (saved["since"] as? Number)?.toDouble()
        val to = (saved["until"] as? Number)?.toDouble()
        if (from == null || to == null) {
            log.warning("她上一次睡觉的记录读不懂，当作醒着")
            save()
            changed()
            return
        }
        since = from
        until = to
        for (item in saved["held"] as? List<*> ?: emptyList<Any?>()) {
            val pair = item as? List<*> ?: continue
            val at = (pair.getOrNull(0) as? Number)?.toDouble() ?: continue
            held.add(at to (pair.getOrNull(1) as? String ?: continue))
        }
        for (item in saved["disturbed"] as? List<*> ?: emptyList<Any?>()) {
            val pair = item as? List<*> ?: continue
            val at = (pair.getOrNull(0) as? Number)?.toDouble() ?: continue
            val kind = pair.getOrNull(1) as? String ?: continue
            if (kind in DISTURBING) disturbed.add(at to kind)
        }
        if (to > clock()) {
            log.info("她还睡着（上一次程序停下时睡着的），打算睡到 ${clockText(to)}")
            startTimer()
            changed()
        } else {
            wake(WAKE_NATURAL)
        }
    }

    /** 程序要停了：定时器停掉。睡着的事已经记在记忆库里，下次起来接着。 */
    fun close() {
        timer?.cancel()
        timer = null
    }

    private companion object {
        val CLOCK: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm")
        const val MAX_TIMER_MS = 2_000_000_000L
        const val MAX_DISTURBED = 200
    }
}

/** 记忆库里记着她现在还睡着（程序启动、还没建 Slumber 时用）。 */
fun savedAsleep(store: MemoryStore?, now: Double): Boolean = try {
    (((store?.getState(SLUMBER_STATE) as? Map<*, *>)?.get("until") as? Number)?.toDouble() ?: 0.0) > now
} catch (_: Exception) {
    false
}

internal fun parseGoToSleep(raw: Map<String, Any?>): GoToSleepParams = readParams(raw) {
    GoToSleepParams(optionalNumber("minutes", 0.1, 1440.0))
}

/** 把 go_to_sleep 登记进注册表。 */
fun registerSleepAction(registry: ActionRegistry, slumber: Slumber, zone: () -> ZoneId = ZoneId::systemDefault) {
    val clock = DateTimeFormatter.ofPattern("HH:mm")
    fun text(at: Double): String = clock.format(Instant.ofEpochMilli((at * 1000).toLong()).atZone(zone()))
    registry.register(ActionSpec(
        GO_TO_SLEEP,
        GO_TO_SLEEP_DESCRIPTION,
        listOf(ParamDoc("minutes", "数字", false, "打算睡多少分钟（最多 1440）；不填就按现在的困意")),
        ::parseGoToSleep,
    ) { params, _, completion ->
        val from = slumber.since
        val to = slumber.until
        if (from != null && to != null) {
            // 本来就睡着（这次什么都没变）
            completion.succeed(linkedMapOf(
                "minutes" to ((to - from) / 60).roundToInt(), "until" to text(to), "clamped" to false, "already_asleep" to true,
            ))
        } else {
            val (minutes, until, clamped) = slumber.fallAsleep(params.minutes)
            completion.succeed(linkedMapOf("minutes" to minutes, "until" to text(until), "clamped" to clamped))
        }
    })
}
