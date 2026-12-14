package ati.core.emotion

import ati.core.Cancellable
import ati.core.MainThread
import ati.core.actions.Status
import ati.core.agent.Agent
import ati.core.agent.Turn
import ati.core.agent.formatDuration
import ati.core.json.Json
import ati.core.log.Logger
import ati.core.memory.MemoryStore
import ati.core.memory.Row
import ati.core.memory.double
import ati.core.memory.doubleOrNull
import ati.core.memory.long
import ati.core.memory.longOrNull
import ati.core.memory.string
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.roundToInt

/*
 * 情绪服务（照电脑版的 emotion/service 重写）：现在的心情、精力、无聊和各种情绪，按发生的事和时间变化，
 * 每一次变化记在记忆库的 emotion_log 里。
 *
 * 只在界面主线程里用。不调用模型。规则和数见 Model.kt。
 *
 * - 用户发消息、亲手动了窗口……由外面在事情发生时告诉这里（在她这一轮做决定之前）；
 * - 一轮结束时：动作被拒绝或出错、没能回应、说了几段话、她自己说的心情（feeling）；
 * - 时间：每次有事之前先按经过的时间算一遍；另外每隔一会儿算一次，变化够大才记一行；
 * - 被冷落：很久没人理她、她自己也没什么事（无聊偏高）时，孤单随时间往上走；用户这段时间在用手机
 *   （屏幕亮着、解了锁）涨得快，还会难过、有点生气；
 * - 好久不见：程序关了很久再打开，按关了多久加孤单、难过……
 * - 困意和睡觉：[rest] 说她这段时间是醒着、睡着还是不能睡觉（见 Slumber.kt）。
 *
 * 记忆库跟着人设走，也可能打不开：[store] 每次现取。打不开时情绪照样算，只是留不下来。
 * 日志里只有数和程序自己写的原因，不记她说的「为什么」。
 */

/** 只随时间变化时，和上一次记下的数差了这么多才记一行 */
const val TIME_LOG_THRESHOLD = 3.0

/** 每隔多久按时间算一次（毫秒） */
const val EMOTION_TICK_MS = 15 * 60 * 1000L

/** 给她看的「最近的变化」：最多几条、最远多久以前 */
const val RECENT_FOR_MODEL = 5
const val RECENT_SECONDS = 6 * 3600.0

/** 她说的「为什么」最多保存多少字 */
const val MAX_WHY = 100

/** 被冷落：这么久没人理她才开始算；无聊到这个数才算「她自己也没事做」；一次最多按多长算 */
const val NEGLECT_AFTER_SECONDS = 45 * 60.0
const val NEGLECT_BOREDOM = 40.0
const val NEGLECT_MAX_STEP = 20 * 60.0

/** 孤单到这个数，「你现在的状态」里说明多久没人理她了 */
const val LONELY_SHOWN = 40.0

/** 程序关了这么久再打开，算「好久不见」（附上那一段倾向）；打开之后这么久之内算数 */
val LONG_ABSENCE_SECONDS: Double = ABSENCE_TIERS[1].hours * 3600.0
const val RETURN_SECONDS = 30 * 60.0

/** agent_state 里：情绪服务最后一次还在运行的时间（算程序关了多久用） */
const val EMOTION_ALIVE_STATE = "emotion_alive"

val EMOTION_KINDS: Map<String, String> =
    linkedMapOf("event" to "发生的事", "time" to "随时间", "feeling" to "她自己说的", "user" to "用户调的")

private val TEXT_ACTIONS = setOf("type_text", "append_text")
private val FAILED = setOf(Status.DENIED, Status.INVALID, Status.ERROR)

/** 没能回应、但不怪她也不该影响心情的原因（用户暂停、让给用户的消息、自主活动受限） */
private val NEUTRAL_FAILURES = listOf(Agent.FAILURE_PAUSED, "用户发来了消息", Agent.FAILURE_AUTONOMY_BLOCKED)

private val HOUR_MINUTE: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm")
private val HOUR_MINUTE_SECOND: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm:ss")
private val FULL_TIME: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss")

private fun feelingsJson(state: EmotionState): String {
    val values = LinkedHashMap<String, Any?>()
    STORED.forEachIndexed { index, name -> values[name] = Math.round(state.feelings[index] * 1000) / 1000.0 }
    return Json.write(values)
}

/** 记录里的各种情绪；读不懂的按基线算。 */
private fun feelingsFrom(text: String?): List<Double> {
    val values = LinkedHashMap<String, Double>()
    STORED.forEachIndexed { index, name -> values[name] = baseFeelings()[index] }
    if (!text.isNullOrEmpty()) {
        val stored = try {
            Json.parse(text) as? Map<*, *>
        } catch (_: Exception) {
            null
        }
        stored?.forEach { (name, value) -> if (name in values && value is Number) values[name as String] = value.toDouble() }
    }
    return STORED.map { values.getValue(it) }
}

/** 一段时间的说法。两天以上写成「4 天」「4 天 5 小时」，不写成「101 小时」。 */
fun spanText(seconds: Double): String {
    val hours = seconds / 3600.0
    if (hours < 48) return formatDuration(seconds)
    val total = hours.roundToInt()
    val days = total / 24
    val rest = total % 24
    return if (rest > 0) "$days 天 $rest 小时" else "$days 天"
}

/** 一行记录里变化之后（[before] 为 true 时是之前）的状态。 */
fun stateOf(row: Row, before: Boolean = false): EmotionState =
    if (before) {
        EmotionState(
            row.doubleOrNull("mood_before") ?: 0.0, row.doubleOrNull("energy_before") ?: 0.0,
            row.doubleOrNull("boredom_before") ?: 0.0, row.double("at"), feelingsFrom(row["feelings_before"] as? String),
        )
    } else {
        EmotionState(row.double("mood"), row.double("energy"), row.double("boredom"), row.double("at"), feelingsFrom(row["feelings"] as? String))
    }

class EmotionService(
    /** 现在用的记忆库；打不开时为 null */
    private val store: () -> MemoryStore?,
    private val log: Logger,
    /** 给了的话，每隔一会儿自己按时间算一次；不给就只在有事时算（测试用） */
    private val main: MainThread? = null,
    /** 墙上的钟（秒） */
    private val clock: () -> Double = { System.currentTimeMillis() / 1000.0 },
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    fun interface Listener {
        /** 情绪变了（新记了一行，或者重新读过）。 */
        fun changed()
    }

    /** 她现在是醒着、睡着还是不能睡觉 */
    var rest: () -> Rest = { Rest.NO_SLEEP }

    /** 用户现在是不是在用手机（屏幕亮着、解了锁）；不知道时为 null */
    var presence: () -> Boolean? = { null }

    /** 另外要附上的倾向段名（例如刚睡醒、被吵醒，见 Slumber.kt） */
    var extraSections: () -> List<String> = { emptyList() }

    /** 情绪倾向（tendencies.md 按段分开，见 Tendencies.kt）；空的就不附 */
    var tendencies: Map<String, String> = emptyMap()

    /** 这次启动时程序关了多久（秒）；onStartup 之后才有 */
    var startupGap: Double? = null
        private set

    private val listeners = ArrayList<Listener>()

    /** 好久不见：(什么时候打开的, 关了多久) */
    private var returned: Pair<Double, Double>? = null

    /** 这次运行从什么时候开始、用户上一次理她（消息、动窗口）是什么时候 */
    private var startedAt = clock()
    private var lastAttentionAt: Double? = null

    /** 还没记进哪一行的「用户在用手机却没理她」的时间（秒） */
    private var unloggedNeglect = 0.0

    /** 最近记下的那一行的状态；已经按时间算过、但变化太小没有记下的状态 */
    private var logged = EmotionState(at = clock())
    private var state = logged

    /** 说了几段话、精力已经扣了、还没记进哪一行（下一行的原因里带上） */
    private var unloggedSpeech = 0

    /** 用户上一次发来消息的时间（包括上一次运行的，算「连着聊」用） */
    private var lastUserAt: Double? = null

    private var timer: Cancellable? = null
    private var closed = false

    init {
        load()
        arm()
    }

    fun addListener(listener: Listener) {
        listeners.add(listener)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    private fun changed() {
        for (listener in listeners.toList()) listener.changed()
    }

    private fun <T> read(what: String, fallback: T, block: (MemoryStore) -> T): T {
        val current = store() ?: return fallback
        return try {
            block(current)
        } catch (error: Exception) {
            log.warning("$what 时读记忆库出错", error)
            fallback
        }
    }

    private fun load() {
        val row = read("读上一次的情绪", null) { it.lastEmotionRow() }
        logged = if (row == null) EmotionState(at = clock()) else stateOf(row)
        state = logged
        unloggedSpeech = 0
        unloggedNeglect = 0.0
        lastUserAt = read("读用户上一次发消息的时间", null) { it.lastMessageAt("user") }
        lastAttentionAt = lastUserAt
    }

    /** 记忆库换了（换了人设、从备份恢复、清空了）：重新读。 */
    fun reload() {
        load()
        returned = null
        changed()
    }

    private fun arm() {
        val thread = main ?: return
        timer?.cancel()
        timer = thread.postDelayed(EMOTION_TICK_MS) {
            timer = null
            if (!closed) {
                settle()
                arm()
            }
        }
    }

    fun close() {
        if (closed) return
        closed = true
        timer?.cancel()
        timer = null
        alive()
    }

    private fun alive() {
        val current = store() ?: return
        try {
            current.setState(EMOTION_ALIVE_STATE, clock())
        } catch (error: Exception) {
            log.debug("记不下情绪服务还在运行的时间", error)
        }
    }

    /**
     * 程序刚启动：把程序关着的那段时间算进去（困意按睡着算）；关了很久就加上孤单、难过……
     * [asleep]：她是睡着的时候被关掉的、现在还没到醒的时间。那样她不知道过了多久，不加「好久不见」。
     */
    fun onStartup(asleep: Boolean = false) {
        val now = clock()
        val before = state
        var aliveAt = (read("读情绪服务上一次运行到什么时候", null) { it.getState(EMOTION_ALIVE_STATE) } as? Number)?.toDouble()
        if (aliveAt == null || aliveAt <= before.at) aliveAt = before.at
        aliveAt = minOf(aliveAt, now)
        val gap = now - aliveAt
        startupGap = gap
        startedAt = now
        val after = drift(drift(before, aliveAt, Rest.NO_SLEEP, zone()), now, Rest.OFF, zone())
        state = after
        alive()
        if (asleep || gap < ABSENCE_TIERS[0].hours * 3600.0) return
        val missed = absence(after, gap)
        if (gap >= LONG_ABSENCE_SECONDS) returned = now to gap
        commit("event", "程序关了 ${spanText(gap)}，刚刚又打开", after, missed, force = true)
    }

    /** 刚刚是「好久不见」（程序关了很久才打开）：返回关了多久；不是就返回 null。 */
    fun returnedRecently(now: Double = clock()): Double? {
        val (at, gap) = returned ?: return null
        return if (now - at <= RETURN_SECONDS) gap else null
    }

    // ---- 现在 ----

    /** 按经过的时间算好的现在的状态（不记录）。 */
    fun current(now: Double = clock()): EmotionState = drift(state, now, rest(), zone())

    /** 这次运行里，用户多久没理她了（消息、动窗口都算理）。这次启动以来没理过，就从启动算起。 */
    fun follow(values: List<Double>) {
        val target = EmotionState(values[0], values[1], values[2], clock(), values.drop(3)).clamped()
        state = target
        if (target.distance(logged) >= 1 || target.at - logged.at >= 300) {
            record("event", "接续电脑上的心情", logged, target)
        } else changed()
    }

    fun quietFor(now: Double = clock()): Double = maxOf(0.0, now - maxOf(startedAt, lastAttentionAt ?: 0.0))

    /** 按经过的时间算一遍；和上一次记下的差得够多就记一行。 */
    fun settle() {
        val now = clock()
        val before = state
        val mode = rest()
        var after = drift(before, now, mode, zone())
        if (mode != Rest.ASLEEP && now > before.at) after = neglected(after, minOf(now - before.at, NEGLECT_MAX_STEP), now)
        state = after
        if (after.distance(logged) >= TIME_LOG_THRESHOLD) {
            val span = formatDuration(now - logged.at)
            val cause = when {
                mode == Rest.ASLEEP -> "睡了 $span"
                unloggedSpeech > 0 -> "过了 $span；这期间说了 $unloggedSpeech 段话"
                unloggedNeglect >= 60 -> "过了 $span；用户在用手机，一直没有理你"
                else -> "过了 $span，没有发生什么"
            }
            record("time", cause, logged, after)
        }
        if (main != null) alive()
    }

    /** 很久没人理她、她自己也没什么事：孤单往上走（用户在用手机时更快，还会难过）。 */
    private fun neglected(state: EmotionState, seconds: Double, now: Double): EmotionState {
        if (quietFor(now) < NEGLECT_AFTER_SECONDS || state.boredom < NEGLECT_BOREDOM) return state
        val present = isPresent()
        if (present) unloggedNeglect += seconds
        return neglect(state, seconds, present)
    }

    private fun isPresent(): Boolean = try {
        presence() == true
    } catch (error: Exception) {
        log.debug("读不到用户是不是在用手机", error)
        false
    }

    // ---- 发生的事 ----

    /** 用户拿了一样东西给她看（B1）：和用户发来消息一样算「有人来找她了」，只是记下的说法不同。 */
    fun onUserShowed() = onUserMessage("用户拿东西给你看")

    fun onUserMessage(label: String = "用户发来消息") {
        val now = clock()
        val last = lastUserAt
        lastUserAt = now
        lastAttentionAt = now
        if (last != null && now - last >= 0 && now - last < CHAT_STRETCH_SECONDS) {
            // 一直在聊：只算第一条。后面的只让她不无聊，不单独记一行；心情怎么变由她自己说
            state = applyRule(settled(), RULES.getValue("user_chatting"))
            return
        }
        event("user_message", label)
    }

    /** 用户亲手动了窗口（晃、连着点、按住、重新打开）。[description]：程序写的一句事实。 */
    fun onUserWindow(description: String) {
        lastAttentionAt = clock()
        event("user_window", description)
    }

    /** 她睡醒了。[early]：没睡够就被弄醒了（有点起床气）；不然算睡了个好觉。 */
    fun onWoke(early: Boolean, sleptSeconds: Double) {
        val span = formatDuration(sleptSeconds)
        if (early) event("woken_early", "睡了 $span，没睡够就被弄醒了") else event("slept_well", "睡了 $span，睡醒了")
    }

    /** 一轮结束：动作没成、没能回应、说了几段话；[feelings] 为 true 时读她自己说的心情。 */
    fun onTurn(turn: Turn, feelings: Boolean, eventId: Long? = null) {
        val rules = ArrayList<Pair<String, Int>>()
        val causes = ArrayList<String>()
        val failed = turn.results.filter { it.status in FAILED }
        if (failed.isNotEmpty()) {
            rules.add("action_failed" to minOf(failed.size, MAX_FAILURES_COUNTED))
            causes.add("${failed.size} 个动作没成（${failed.take(3).joinToString("、") { it.action.ifEmpty { "?" } }}）")
        }
        val failure = turn.failure
        if (turn.decision == null && !failure.isNullOrEmpty() && NEUTRAL_FAILURES.none { failure.startsWith(it) }) {
            rules.add("turn_failed" to 1)
            causes.add("没能回应：$failure")
        }
        val spoken = turn.results.count { it.ok && it.action in TEXT_ACTIONS }
        if (rules.isNotEmpty() || spoken > 0) {
            val before = settled()
            var after = before
            for ((key, times) in rules) after = applyRule(after, RULES.getValue(key), times)
            if (spoken > 0) {
                after = after.copy(energy = after.energy + SPEAK_ENERGY * minOf(spoken, MAX_SPEAK_COUNTED)).clamped()
            }
            if (rules.isNotEmpty()) {
                if (spoken > 0) causes.add("说了 $spoken 段话")
                commit("event", causes.joinToString("；"), before, after, eventId = eventId)
            } else {
                // 只是说了几句话：精力少一点，算进去，但不单独记一行（不然「最近的变化」里全是这个）；
                // 下一次随时间记的那一行会写上「这期间说了几段话」
                state = after
                unloggedSpeech += spoken
            }
        }
        val feeling = turn.decision?.feeling
        if (feelings && feeling != null) onFeeling(feeling.mood, feeling.intensity, feeling.why, eventId)
    }

    /** 她自己说的心情。[mood] 不认识就不理。 */
    fun onFeeling(mood: String, strength: Int, why: String = "", eventId: Long? = null) {
        if (mood !in FEELINGS) return
        val reason = why.split(Regex("\\s+")).filter { it.isNotEmpty() }.joinToString(" ").take(MAX_WHY)
        val before = settled()
        val after = applyFeeling(before, mood, strength)
        val cause = "你说自己「$mood」（强度 $strength）" + if (reason.isNotEmpty()) "：$reason" else ""
        // 她说了就记，哪怕数几乎没变：页面上要看得到她说过什么
        commit("feeling", cause, before, after, force = true, feeling = mood, strength = strength, why = reason, eventId = eventId)
    }

    /** 用户在情绪页里让她回到平静：心情 0、无聊 0，精力回到这个时间的基准，各种情绪回到基线。 */
    var userReset: (() -> Unit)? = null
    fun reset() {
        val before = settled()
        val after = EmotionState(0.0, energyBaseline(before.at, zone()), 0.0, before.at)
        commit("user", "用户在设置里让你回到平静", before, after, force = true)
        userReset?.invoke()
    }

    private fun event(key: String, cause: String) {
        val before = settled()
        commit("event", cause, before, applyRule(before, RULES.getValue(key)))
    }

    private fun settled(): EmotionState {
        settle()
        return state
    }

    private fun commit(
        kind: String, cause: String, before: EmotionState, after: EmotionState, force: Boolean = false,
        feeling: String? = null, strength: Int? = null, why: String = "", eventId: Long? = null,
    ) {
        state = after
        if (force || after.distance(before) >= 0.5) record(kind, cause, before, after, feeling, strength, why, eventId)
    }

    private fun record(
        kind: String, cause: String, before: EmotionState, after: EmotionState,
        feeling: String? = null, strength: Int? = null, why: String = "", eventId: Long? = null,
    ) {
        val current = store()
        if (current != null) {
            try {
                val event = eventId?.takeIf { current.eventExists(it) }
                current.addEmotionRow(
                    linkedMapOf(
                        "at" to after.at, "kind" to kind, "cause" to cause.take(300),
                        "mood_before" to before.mood, "energy_before" to before.energy, "boredom_before" to before.boredom,
                        "mood" to after.mood, "energy" to after.energy, "boredom" to after.boredom,
                        "feeling" to feeling, "intensity" to strength?.toLong(), "why" to why, "event_id" to event,
                        "feelings_before" to feelingsJson(before), "feelings" to feelingsJson(after),
                    )
                )
            } catch (error: Exception) {
                log.error("记录情绪变化失败（这一次运行里照样算）", error)
            }
        }
        logged = after
        unloggedSpeech = 0
        unloggedNeglect = 0.0
        // 日志里只写是哪一种变化和变成了多少，不写原因的原文（里面可能有她说的话）
        log.info("情绪（${EMOTION_KINDS[kind] ?: kind}）→ ${describe(after)}（${describeChange(before, after)}）")
        changed()
    }

    // ---- 查询 ----

    /** [since]（墙上的钟，秒）以来的每一次变化，按时间顺序；太多时只要最近的 [limit] 条。 */
    fun rows(since: Double = 0.0, limit: Int = 2000): List<Row> = read("读情绪记录", emptyList()) { it.emotionRows(since, limit = limit) }

    /** 某一天的每一次变化。 */
    fun rowsOn(day: LocalDate): List<Row> {
        val start = day.atStartOfDay(zone()).toEpochSecond().toDouble()
        val end = day.plusDays(1).atStartOfDay(zone()).toEpochSecond().toDouble()
        return read("读情绪记录", emptyList()) { it.emotionRows(start, end) }
    }

    fun lastFeeling(): Row? = read("读她上一次说的心情", null) { it.lastEmotionRow("feeling") }

    private fun clockText(at: Double, pattern: DateTimeFormatter = HOUR_MINUTE): String =
        pattern.format(Instant.ofEpochMilli((at * 1000).toLong()).atZone(zone()))

    /** 一次变化的详情（情绪页点开看）：完整的原因、前后的数、她说的话，和当时发生的事。 */
    fun detail(rowId: Long): String {
        val row = read("读一条情绪记录", null) { it.emotionRow(rowId) } ?: return "这一条已经不在了。"
        val before = stateOf(row, before = true)
        val after = stateOf(row)
        val had = row["mood_before"] != null
        val kind = row.string("kind")
        val lines = arrayListOf(
            "时间：${clockText(row.double("at"), FULL_TIME)}",
            "怎么变的：${EMOTION_KINDS[kind] ?: kind}",
            "原因：${row.string("cause")}",
            "",
        )
        if (had) {
            lines.add("之前：${describe(before)}")
            lines.add("      ${describeDims(before)} · 压力 ${before.dim("stress").roundToInt()}")
        }
        lines.add("之后：${describe(after)}")
        lines.add("      ${describeDims(after)} · 压力 ${after.dim("stress").roundToInt()}")
        if (had) lines.add("变化：${describeChange(before, after)}")
        val combos = activeCombos(after)
        if (combos.isNotEmpty()) {
            lines.add("那时的组合：" + combos.joinToString("、") {
                "${it.name}（${DIM_LABEL[it.a]} ${after.dim(it.a).roundToInt()} + ${DIM_LABEL[it.b]} ${after.dim(it.b).roundToInt()}）"
            })
        }
        val feeling = row["feeling"] as? String
        if (!feeling.isNullOrEmpty()) {
            lines.add("")
            lines.add("她说的心情：「$feeling」，强度 ${row.longOrNull("intensity") ?: 2}")
            if (row.string("why").isNotEmpty()) lines.add("她说的为什么：${row.string("why")}")
        }
        lines.add("")
        val eventId = row.longOrNull("event_id")
        if (eventId != null) {
            lines.addAll(eventLines(eventId))
        } else {
            val at = row.double("at")
            val nearby = read("读前后的话", emptyList()) { it.messagesBetween(at - 120, at + 120) }
            if (nearby.isNotEmpty()) {
                lines.add("前后两分钟里窗口里的话（这一条没有直接对应的一轮，按时间找的）：")
                nearby.forEach { lines.add("  ${messageLine(it)}") }
            } else {
                lines.add("前后两分钟里窗口里没有话。")
            }
        }
        return lines.joinToString("\n")
    }

    private fun messageLine(message: Row): String =
        "${clockText(message.double("at"), HOUR_MINUTE_SECOND)} ${if (message.string("role") == "user") "用户" else "她"}：${message.string("text")}"

    private fun eventLines(eventId: Long): List<String> {
        val (event, messages, actions) = read("读对应的那一轮", null) { it.eventDetail(eventId) }
            ?: return listOf("对应的那一轮已经不在记忆里了。")
        val lines = arrayListOf("对应的那一轮：${event.string("type")}")
        val details = try {
            Json.parse(event.string("details").ifEmpty { "[]" }) as? List<*>
        } catch (_: Exception) {
            null
        }
        details?.forEach { if (it is String && it.isNotEmpty()) lines.add("  $it") }
        if (messages.isNotEmpty()) {
            lines.add("这一轮窗口里的话：")
            messages.forEach { lines.add("  ${messageLine(it)}") }
        }
        if (actions.isNotEmpty()) {
            lines.add("这一轮的动作：")
            actions.forEach {
                val message = it.string("message")
                lines.add("  ${it.string("action")}：${it.string("status")}" + if (message.isNotEmpty()) "（$message）" else "")
            }
        }
        return lines
    }

    // ---- 给她看的 ----

    /** 「你现在的状态」：现在的数、标签、最近为什么变了。只陈述，不告诉她该怎么说话。 */
    fun describeForModel(): String {
        val now = clock()
        val state = current(now)
        val lines = arrayListOf("现在：${describe(state)}", "各种情绪（0 到 100，吃醋最多 40）：${describeDims(state)}")
        if (intensity(state) >= 3) lines.add("心情的起伏比较大。")
        if (state.energy <= 35) lines.add("精力偏低。")
        if (state.boredom >= 60) lines.add("已经很久没有什么事了。")
        val canSleep = rest() != Rest.NO_SLEEP
        if (canSleep) {
            val drowsy = state.dim("drowsy").roundToInt()
            lines.add(
                "困意 $drowsy（${DROWSY_NEUTRAL.roundToInt()} 是不困也不特别精神；醒着慢慢涨，睡觉才会掉）" +
                    if (drowsy >= 75) "。很困了。" else "。"
            )
        }
        val gap = returnedRecently(now)
        if (gap != null) lines.add("程序关了 ${spanText(gap)}，${clockText(returned!!.first)} 才又打开。")
        if (state.dim("lonely") >= LONELY_SHOWN) {
            val quiet = quietFor(now)
            if (quiet >= NEGLECT_AFTER_SECONDS) {
                lines.add("用户已经 ${formatDuration(quiet)}没有理你了" + if (isPresent()) "，这会儿用户在用手机。" else "。")
            }
        }
        // 组合不说名字（名字一念出来就成了台词），只说哪两种同时偏高、这种时候常见的样子
        for (combo in activeCombos(state).take(2)) {
            lines.add(
                "${DIM_LABEL[combo.a]}（${state.dim(combo.a).roundToInt()}）和${DIM_LABEL[combo.b]}（${state.dim(combo.b).roundToInt()}）" +
                    "同时偏高。这种时候常见的样子：${combo.look}。"
            )
        }
        val recent = rows(since = now - RECENT_SECONDS).filter { it.string("kind") != "time" }.takeLast(RECENT_FOR_MODEL)
        if (recent.isNotEmpty()) {
            lines.add("最近的变化：")
            for (row in recent) {
                lines.add("- ${clockText(row.double("at"))} ${row.string("cause")}：${describeChange(stateOf(row, before = true), stateOf(row))}")
            }
        }
        lines.add(
            "这些数是程序按发生的事和时间算的，是你此刻大概的状态；程序读不懂话里的意思，话让你心情怎么变了，要你自己用 feeling 说。" +
                "表不表现出来、怎么表现，由你自己决定。"
        )
        val last = lastFeeling()
        val said = if (last != null && now - last.double("at") <= SAID_SECONDS) last["feeling"] as? String else null
        val extra = ArrayList(extraSections())
        if (gap != null) extra.add("好久不见")
        val chosen = selectTendencies(state, tendencies, said, extra)
        if (chosen.isNotEmpty()) {
            lines.add("")
            lines.add("人在这些状态下常有的倾向（只是倾向，做不做、做什么，由你自己决定）：")
            for ((name, body) in chosen) lines.add("【$name】$body")
            if (!canSleep && chosen.any { it.first == "困了" || it.first == "被吵醒" }) {
                // 这两段里提到去睡；她现在睡不了，就说清楚，免得她嘴上说去睡、其实什么都没发生
                lines.add("（你现在不能真的去睡：「自己去睡觉」这项能力没有开放，go_to_sleep 用不了。）")
            }
        }
        return lines.joinToString("\n")
    }

    /** 给用户看的一句话。 */
    fun summary(): String = describe(current())

    fun label(): String = label(current())
}
