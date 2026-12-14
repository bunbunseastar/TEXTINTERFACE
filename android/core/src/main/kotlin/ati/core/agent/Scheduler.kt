package ati.core.agent

import ati.core.Cancellable
import ati.core.MainThread
import ati.core.body.Body
import ati.core.body.BodyListener
import ati.core.log.Logger
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/*
 * 调度器：没有用户消息时，决定什么时候让角色醒来（照电脑版的 core/scheduler 重写）。
 *
 * 调度器不决定角色醒来之后做什么——那完全由模型决定，包括什么都不做。它只负责：
 *
 * - 每一轮结束后安排下一次唤醒。间隔优先采用角色自己建议的 next_wake_seconds，
 *   并限制在用户设置的最短、最长间隔之内；角色没有建议时用默认间隔。
 *   自主唤醒连续失败（例如断网）时间隔逐次加倍，避免反复请求。
 * - 用户亲手动了窗口（晃、连着点、按住、重新打开）时，把这些情况交给角色。几下合并成一次，
 *   并且同样受最短间隔限制，不会因为用户一直动窗口而连续调用模型。
 * - 检查每日自主调用次数。次数存在盘上，重新启动不会清零，第二天自动重置。
 * - 遵守用户的控制：暂停、关闭自主活动、免打扰期间都不会自主唤醒；
 *   用户收起窗口后也不会自主唤醒，直到用户重新打开窗口。
 * - 手机上特有的一条：屏幕关着（或者锁着）的时候不唤醒——没有人看得见她，白花调用。
 *   到了时间而屏幕关着，就等用户下一次解锁手机，过几秒再叫醒她，并且如实告诉她晚了多久。
 * - 她自己去睡了、还没醒的时候不唤醒（见 emotion/Slumber.kt）；睡醒时由 [Scheduler.wakeFromSleep] 把这件事告诉她。
 *
 * 用户的消息不经过调度器，随时都会唤醒角色（暂停时除外）。
 *
 * 所有方法都在界面主线程里调用。
 */

/** 自主活动的设置。默认值和电脑版一样。 */
data class AutonomySettings(
    /** 是否开启自主活动。关闭时角色只回应用户的消息。 */
    val enabled: Boolean = true,
    /** 用户打开程序时是否让角色醒来一次（计入每日次数） */
    val wakeOnStart: Boolean = true,
    /** 两次自主唤醒之间最短隔多少秒。角色建议得更短时按这个算。 */
    val minWakeSeconds: Int = 60,
    /** 最长隔多少秒。角色建议得更长时按这个算。 */
    val maxWakeSeconds: Int = 3600,
    /** 角色没有建议时隔多少秒 */
    val defaultWakeSeconds: Int = 300,
    /** 每天最多自主调用模型多少次（回应用户消息的调用不算在内）。0 表示不限制。 */
    val dailyCallBudget: Int = 150,
    /** 用户动了窗口之后等几秒再告诉角色（这期间的几下合并成一次） */
    val windowEventDelaySeconds: Double = 3.0,
) {
    init {
        val range = MIN_WAKE_SECONDS_FLOOR..MAX_WAKE_SECONDS_CEILING
        require(minWakeSeconds in range && maxWakeSeconds in range && defaultWakeSeconds in range) {
            "唤醒间隔要在 $MIN_WAKE_SECONDS_FLOOR 到 $MAX_WAKE_SECONDS_CEILING 秒之间"
        }
        require(defaultWakeSeconds in minWakeSeconds..maxWakeSeconds) { "必须满足 最短 ≤ 默认 ≤ 最长" }
        require(dailyCallBudget in 0..DAILY_BUDGET_CEILING) { "每日次数上限要在 0 到 $DAILY_BUDGET_CEILING 之间" }
        require(windowEventDelaySeconds in 0.0..60.0) { "windowEventDelaySeconds 要在 0 到 60 之间" }
    }

    companion object {
        const val MIN_WAKE_SECONDS_FLOOR = 10
        const val MAX_WAKE_SECONDS_CEILING = 24 * 3600
        const val DAILY_BUDGET_CEILING = 5000
    }
}

/** 要存到盘上的那几样：今天自主调用了几次、免打扰到什么时候。手机端用应用自己的私有存储实现。 */
interface AutonomyStore {
    /** [date]（例如 2026-12-08）那一天已经自主调用了几次。 */
    fun callsOn(date: String): Int

    fun setCalls(date: String, calls: Int)

    /** 免打扰到什么时候（墙上的钟，毫秒）。null 是没有开；[DND_UNTIL_TURNED_OFF] 是直到用户手动关掉。 */
    var dndUntilMs: Long?
}

/** 只记在内存里的那一种（测试用）。 */
class MemoryAutonomyStore : AutonomyStore {
    private var date = ""
    private var calls = 0

    override fun callsOn(date: String): Int = if (date == this.date) calls else 0

    override fun setCalls(date: String, calls: Int) {
        this.date = date
        this.calls = calls
    }

    override var dndUntilMs: Long? = null
}

/** 免打扰「直到用户手动关掉」。 */
const val DND_UNTIL_TURNED_OFF = Long.MAX_VALUE

/** 调度器当前的状态，给界面和模型看。 */
data class AutonomyStatus(
    val enabled: Boolean,
    val paused: Boolean,
    /** 免打扰结束的时间（墙上的钟，毫秒）；[DND_UNTIL_TURNED_OFF] 表示直到用户关掉；null 表示没有开启 */
    val dndUntilMs: Long?,
    /** 下一次自主唤醒的时间（墙上的钟，毫秒）；null 表示目前不会自主唤醒 */
    val nextWakeAtMs: Long?,
    /** 下一次唤醒的原因说明 */
    val nextWakeReason: String,
    /** 到了时间而屏幕关着，正等着用户解锁手机 */
    val waitingForUser: Boolean,
    val callsToday: Int,
    /** 0 表示不限制 */
    val dailyBudget: Int,
    /** 现在不能自主唤醒的原因；null 表示可以 */
    val blocked: String?,
    val settings: AutonomySettings,
) {
    /** 今天还剩几次；没有设上限时为 null。 */
    val remainingToday: Int? get() = if (dailyBudget <= 0) null else maxOf(0, dailyBudget - callsToday)
}

/** 用了 recall 这类「结果要尽快告诉角色」的动作之后，隔几秒再醒来一次 */
const val FOLLOW_UP_SECONDS = 2.0

/** 再醒来一次的原因里固定的部分（用来认出「这一轮就是这样醒来的」） */
const val FOLLOW_UP_MARK = "，结果在上一次动作的执行结果里。"

/** 这一轮是不是专门为了接收动作结果而醒来的。 */
fun isActionFollowUp(turn: Turn): Boolean = turn.details.any { FOLLOW_UP_MARK in it }

class Scheduler(
    private val body: Body,
    settings: AutonomySettings,
    private val main: MainThread,
    private val log: Logger,
    private val store: AutonomyStore = MemoryAutonomyStore(),
    private val wallClockMs: () -> Long = System::currentTimeMillis,
    private val zone: () -> ZoneId = ZoneId::systemDefault,
    /** 用户现在看不看得到她：手机屏幕亮着并且解了锁。 */
    private val present: () -> Boolean = { true },
    /** 执行成功之后要很快再醒来一次、把结果告诉角色的动作（例如 recall）。 */
    private val followUpActions: Set<String> = emptySet(),
    /** 她是不是自己去睡了、还没醒。睡着时不自主唤醒。 */
    private val asleep: () -> Boolean = { false },
    /** 「安排下次醒来的时间」这项能力开放了没有。没开放时她写的 next_wake_seconds 不算数。 */
    private val canSchedule: () -> Boolean = { true },
    /**
     * 用户在设置里允许了「她可以把你收起的窗口自己叫出来」。允许了，用户收起窗口就不挡着她自己醒来
     * （不然她醒不来，这个允许就没有用处）；没允许时照旧：收起了就不自己醒。
     */
    private val mayReappear: () -> Boolean = { false },
) {
    interface Listener {
        /** 状态变了（给界面刷新用）。 */
        fun statusChanged() {}

        /** 叫醒了她。[lateMs]：比安排的时间晚了多久（没有安排的时间、或者是因为屏幕关着才晚的，都是 0）。 */
        fun woke(events: List<Event>, lateMs: Long) {}

        /** 到了时间，但没有叫醒她。 */
        fun wakeBlocked(reason: String) {}

        /** 到了时间，但屏幕关着：等用户解锁以后再叫。 */
        fun wakeWaitingForScreen() {}

        /**
         * 她回完用户的消息，下一次自己醒来的时间从这时重新算起。
         * [delayMs]：多久以后；[byHer]：这个间隔是她自己说的（否则是她没说，按默认间隔）。
         */
        fun rescheduledAfterUser(delayMs: Long, byHer: Boolean) {}
    }

    /** 该唤醒角色了。 */
    var onWake: ((List<Event>) -> Unit)? = null

    var settings: AutonomySettings = settings
        private set

    private val listeners = ArrayList<Listener>()
    var linkGate: () -> String? = { null }
    private var closed = false

    private var timer: Cancellable? = null
    private var dndTimer: Cancellable? = null

    /** 下一次唤醒的时间（只增不减的钟，毫秒） */
    private var nextWakeAt: Long? = null
    private var nextReason = ""

    /** 下一次唤醒是不是因为有窗口事件在等（而不是到了安排的时间） */
    private var wakeForEvents = false

    /** 暂停时剩下的等待时间（毫秒） */
    private var pausedRemaining: Long? = null

    /** 等着交给角色的窗口事件、环境事件 */
    private val pending = ArrayList<Event>()
    private var lastWakeAt: Long? = null
    private var failures = 0
    private var usageDate = today()
    private var callsToday = store.callsOn(usageDate)
    private var dndUntil: Long? = store.dndUntilMs

    /** 屏幕是什么时候关（锁）上的（只增不减的钟）；亮着并且解了锁时为 null */
    private var awaySince: Long? = if (present()) null else main.nowMs()

    /** 到了唤醒的时间而屏幕关着：原定是什么时候醒（只增不减的钟） */
    private var overdueSince: Long? = null

    private val bodyListener = object : BodyListener {
        override fun pausedChanged(paused: Boolean) = onPausedChanged(paused)
    }

    init {
        body.addListener(bodyListener)
        if (dndActive()) armDndTimer()
    }

    // ---- 状态 ----

    fun addListener(listener: Listener) {
        listeners.add(listener)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    /** 外面的事变了（她睡着了、醒了）：让盯着现状的界面重新看一遍。 */
    fun statusMayHaveChanged() = changed()

    private fun changed() {
        for (listener in listeners.toList()) listener.statusChanged()
    }

    private fun today(): String = Instant.ofEpochMilli(wallClockMs()).atZone(zone()).toLocalDate().toString()

    private fun clock(atMs: Long): String = CLOCK.format(Instant.ofEpochMilli(atMs).atZone(zone()))

    private fun refreshDay() {
        val today = today()
        if (today != usageDate) {
            usageDate = today
            callsToday = store.callsOn(today)
        }
    }

    private fun dndActive(): Boolean {
        val until = dndUntil ?: return false
        if (until != DND_UNTIL_TURNED_OFF && wallClockMs() >= until) {
            dndUntil = null
            store.dndUntilMs = null
            return false
        }
        return true
    }

    /** 现在不能自主调用模型的原因；可以时返回 null。 */
    fun blockedReason(ignoreHidden: Boolean = false): String? {
        refreshDay()
        if (closed) return BLOCK_CLOSED
        if (body.isPaused) return BLOCK_PAUSED
        if (asleep()) return BLOCK_ASLEEP
        if (!settings.enabled) return BLOCK_DISABLED
        if (dndActive()) return BLOCK_DND
        val budget = settings.dailyCallBudget
        if (budget > 0 && callsToday >= budget) return BLOCK_BUDGET
        if (!ignoreHidden && !mayReappear() && body.windowController.state().hiddenByUser) return BLOCK_HIDDEN
        return linkGate()
    }

    fun followWake(at: Long) {
        val wait = at - wallClockMs()
        if (!closed && !body.isPaused && settings.enabled && wait > 0 &&
            (timer == null || kotlin.math.abs((nextWakeAt ?: 0L) - main.nowMs() - wait) > 1000)) {
            schedule(wait, "接续电脑上安排的唤醒。")
        }
    }

    fun status(): AutonomyStatus {
        val blocked = blockedReason()
        val due = nextWakeAt
        val scheduled = due != null && (timer != null || overdueSince != null)
        return AutonomyStatus(
            enabled = settings.enabled,
            paused = body.isPaused,
            dndUntilMs = if (dndActive()) dndUntil else null,
            nextWakeAtMs = if (scheduled && due != null) wallClockMs() + (due - main.nowMs()) else null,
            nextWakeReason = nextReason,
            waitingForUser = overdueSince != null,
            callsToday = callsToday,
            dailyBudget = settings.dailyCallBudget,
            blocked = blocked,
            settings = settings,
        )
    }

    /** 给模型看的自主活动现状（每次事件都附带）。只陈述事实。 */
    fun describeForModel(): String {
        val status = status()
        val lines = ArrayList<String>()
        val schedules = canSchedule()
        if (!settings.enabled) {
            lines.add(
                "自主活动：用户把它关闭了。你只会在用户发来消息时醒来" +
                    if (schedules) "，next_wake_seconds 现在不起作用。" else "。"
            )
        } else {
            if (schedules) {
                lines.add(
                    "自主唤醒的间隔：最短 ${settings.minWakeSeconds} 秒，最长 ${settings.maxWakeSeconds} 秒；" +
                        "不写 next_wake_seconds 时按 ${settings.defaultWakeSeconds} 秒。"
                )
            } else {
                lines.add("自主唤醒：程序大约每 ${formatDuration(settings.defaultWakeSeconds.toDouble())}叫醒你一次。")
            }
            val remaining = status.remainingToday
            if (remaining == null) {
                lines.add("今天已经自主醒来过的模型调用次数：${status.callsToday}（用户没有设置每日上限）。")
            } else {
                lines.add(
                    "今天的自主调用次数：已用 ${status.callsToday} 次，上限 ${status.dailyBudget} 次，还剩 $remaining 次。" +
                        "用完之后，到明天之前你只会在用户发来消息时醒来。"
                )
            }
        }
        val until = status.dndUntilMs
        if (until != null) {
            val text = if (until == DND_UNTIL_TURNED_OFF) "用户手动关闭为止" else clock(until)
            lines.add("免打扰：开启中，持续到 $text。这期间你不会自主醒来，但用户发来消息时仍然会醒来。")
        }
        return lines.joinToString("\n")
    }

    // ---- 用户的控制 ----

    fun setEnabled(enabled: Boolean) {
        if (enabled != settings.enabled) applySettings(settings.copy(enabled = enabled))
    }

    /** 使用新的设置（存盘是调用的人的事）。 */
    fun applySettings(next: AutonomySettings) {
        val wasEnabled = settings.enabled
        settings = next
        log.info(
            "自主活动设置：${if (next.enabled) "开启" else "关闭"}，间隔 ${next.minWakeSeconds}–${next.maxWakeSeconds} 秒" +
                "（默认 ${next.defaultWakeSeconds} 秒），每日上限 ${if (next.dailyCallBudget > 0) next.dailyCallBudget else "不限"}"
        )
        val due = nextWakeAt
        if (!next.enabled) {
            stopTimer()
        } else if (!wasEnabled) {
            schedule(next.defaultWakeSeconds * 1000L, "用户刚刚开启了自主活动。")
        } else if (timer != null && due != null) {
            // 间隔范围变了：已经安排好的唤醒也要落在新范围里
            val remaining = maxOf(0L, due - main.nowMs())
            val limited = minOf(remaining, next.maxWakeSeconds * 1000L)
            // 原来那句「为什么是这个时间」已经不对了（比如本来排到明天零点），照实换一句
            if (limited != remaining) schedule(limited, "用户刚刚改了自主活动的设置，原来排的那一次提前了。")
        }
        changed()
    }

    /** 开启免打扰。[minutes] 为 null 表示直到用户手动关闭。 */
    fun setDoNotDisturb(minutes: Double?) {
        dndTimer?.cancel()
        dndTimer = null
        if (minutes == null) {
            dndUntil = DND_UNTIL_TURNED_OFF
            log.info("免打扰：开启，直到用户手动关闭")
        } else {
            val until = wallClockMs() + (minutes * 60_000).toLong()
            dndUntil = until
            log.info("免打扰：开启 ${formatDuration(minutes * 60)}，到 ${clock(until)}")
        }
        store.dndUntilMs = dndUntil
        armDndTimer()
        changed()
    }

    fun clearDoNotDisturb() {
        if (dndUntil == null) return
        dndUntil = null
        store.dndUntilMs = null
        dndTimer?.cancel()
        dndTimer = null
        afterDndEnded()
    }

    private fun afterDndEnded() {
        log.info("免打扰：结束")
        if (settings.enabled && timer == null && overdueSince == null && !closed) {
            schedule(settings.defaultWakeSeconds * 1000L, "免打扰刚刚结束。")
        }
        changed()
    }

    private fun armDndTimer() {
        dndTimer?.cancel()
        dndTimer = null
        val until = dndUntil ?: return
        if (until == DND_UNTIL_TURNED_OFF) return
        dndTimer = main.postDelayed(maxOf(0L, until - wallClockMs())) {
            dndTimer = null
            if (closed || dndUntil == null) return@postDelayed
            // 手机睡着的时候钟走得不准：没到就接着等
            if (dndActive()) armDndTimer() else afterDndEnded()
        }
    }

    val doNotDisturb: Boolean get() = dndActive()

    /**
     * 用户改了「她可以把你收起的窗口自己叫出来」。窗口收着、刚允许、又没有排着的唤醒（收起时到点被挡下了）：
     * 按平时的间隔排一次。不允许了不用做什么：到点时会被挡下。
     */
    fun reappearChanged() {
        if (closed) return
        val hidden = body.windowController.state().hiddenByUser
        if (hidden && settings.enabled && timer == null && overdueSince == null && blockedReason() == null) {
            schedule(settings.defaultWakeSeconds * 1000L, "用户刚刚允许了你把用户收起的窗口自己叫出来。")
        }
        changed()
    }

    /** 立刻唤醒一次（设置页的「现在叫醒她一次」）。仍然受暂停、开关、免打扰和每日次数限制。 */
    fun wakeNow(): Boolean {
        val reason = blockedReason()
        if (reason != null) {
            log.info("没有立即唤醒：$reason")
            return false
        }
        fire(pending + Event(EVENT_WAKE_REQUESTED, atMs = wallClockMs()))
        return true
    }

    /**
     * 她睡醒了：把这件事告诉她。能自主唤醒就马上唤醒一次（连同睡着时攒下的事），返回 true；
     * 现在不能（暂停、自主活动关了、免打扰、次数用完、窗口被用户收起来了）就留着，下一次事件时一并告诉她。
     * 手机屏幕关着（或者锁着）也不叫：留着，等用户解锁手机以后再告诉她。
     */
    fun wakeFromSleep(event: Event): Boolean {
        if (closed) return false
        val reason = blockedReason()
        if (reason != null) {
            log.info("她睡醒了，但现在不单独唤醒：$reason")
            addPending(event)
            if (settings.enabled && timer == null && overdueSince == null && !body.isPaused) {
                schedule(settings.defaultWakeSeconds * 1000L, "你睡醒之后的第一次唤醒。")
            }
            return false
        }
        if (!present()) {
            log.info("她睡醒了，但手机屏幕关着（或者锁着）：等用户解锁以后再告诉她")
            addPending(event)
            timer?.cancel()
            timer = null
            val now = main.nowMs()
            nextWakeAt = now
            nextReason = "你睡醒了。"
            wakeForEvents = true
            overdueSince = now
            pausedRemaining = null
            for (listener in listeners.toList()) listener.wakeWaitingForScreen()
            changed()
            return false
        }
        fire(listOf(event) + pending)
        return true
    }

    /** 程序退出：不再唤醒角色。 */
    fun stop() {
        closed = true
        stopTimer()
        dndTimer?.cancel()
        dndTimer = null
        body.removeListener(bodyListener)
    }

    // ---- 用量 ----

    /** 角色核心每向模型发出一次自主请求（包括重试）就调用一次。 */
    fun recordCall(turn: Turn) {
        if (turn.event in USER_TURN_EVENTS) return
        refreshDay()
        callsToday += 1
        store.setCalls(usageDate, callsToday)
        changed()
    }

    // ---- 安排唤醒 ----

    /** 每一轮结束后安排下一次唤醒（用户消息那一轮也会重新计时）。 */
    fun onTurnFinished(turn: Turn) {
        if (closed) return
        val autonomous = turn.event !in USER_TURN_EVENTS
        if (autonomous) {
            val failure = turn.failure ?: ""
            val failed = turn.decision == null && NOT_A_FAILURE.none { failure.startsWith(it) }
            failures = if (failed) failures + 1 else 0
        }

        var suggestion = turn.decision?.nextWakeSeconds
        val ignoredSuggestion = suggestion != null && !canSchedule()
        if (ignoredSuggestion) suggestion = null
        val at = clock(turn.atMs)
        val default = settings.defaultWakeSeconds.toDouble()
        var seconds: Double
        var reason: String
        if (failures > 0 && autonomous) {
            var grown = default
            repeat(failures) { grown *= 2 }
            seconds = minOf(settings.maxWakeSeconds.toDouble(), grown)
            reason = "上一次自主唤醒（$at）没有得到你的回应，已经连续 $failures 次。程序把间隔延长到了 ${formatDuration(seconds)}。"
        } else if (ignoredSuggestion) {
            seconds = default
            reason = "上一次（$at）你写了 next_wake_seconds，但「安排下次醒来的时间」这项能力现在没有开放，按默认间隔 ${formatDuration(seconds)}。"
        } else if (suggestion == null) {
            seconds = default
            reason = "上一次（$at）你没有写 next_wake_seconds，按默认间隔 ${formatDuration(seconds)}。"
        } else {
            seconds = suggestion.coerceIn(settings.minWakeSeconds.toDouble(), settings.maxWakeSeconds.toDouble())
            reason = when {
                seconds > suggestion ->
                    "上一次（$at）你建议 ${formatDuration(suggestion)}后醒来，短于允许的最短间隔，按 ${formatDuration(seconds)}。"
                seconds < suggestion ->
                    "上一次（$at）你建议 ${formatDuration(suggestion)}后醒来，长于允许的最长间隔，按 ${formatDuration(seconds)}。"
                else -> "上一次（$at）你建议 ${formatDuration(seconds)}后醒来。"
            }
        }
        if (turn.decision == null && !autonomous) {
            seconds = default
            reason = "上一次（$at）的事件没有得到你的回应，按默认间隔 ${formatDuration(seconds)}。"
        }

        val followUp = followUpFor(turn)
        if (followUp != null) {
            seconds = FOLLOW_UP_SECONDS
            reason = followUp
        }

        if (!settings.enabled) {
            stopTimer()
            changed()
            return
        }
        schedule((seconds * 1000).toLong(), reason)
        if (!autonomous && followUp == null) {
            val byHer = turn.decision != null && suggestion != null
            for (listener in listeners.toList()) listener.rescheduledAfterUser((seconds * 1000).toLong(), byHer)
        }
        if (pending.any { it.type !in QUIET_OBSERVED_EVENTS }) pullInForEvents()
    }

    /**
     * 这一轮用了要尽快知道结果的动作：返回再醒来一次的原因。
     * 这一轮本身就是这样醒来的，就不再接着醒（避免一直回想下去）。
     */
    private fun followUpFor(turn: Turn): String? {
        if (followUpActions.isEmpty() || isActionFollowUp(turn)) return null
        val names = turn.results.filter { it.ok && it.action in followUpActions }.map { it.action }.toSortedSet()
        if (names.isEmpty()) return null
        return "你上一次用了 ${names.joinToString("、")}$FOLLOW_UP_MARK"
    }

    private fun schedule(delayMs: Long, reason: String) {
        val wait = maxOf(0L, delayMs)
        nextWakeAt = main.nowMs() + wait
        nextReason = reason
        wakeForEvents = false
        overdueSince = null
        pausedRemaining = null
        timer?.cancel()
        timer = null
        if (body.isPaused) {
            pausedRemaining = wait
        } else {
            startTimer(wait)
        }
        log.info("下一次自主唤醒：${formatDuration(wait / 1000.0)} 后（${clock(wallClockMs() + wait)}）")
        changed()
    }

    private fun startTimer(delayMs: Long) {
        timer?.cancel()
        timer = main.postDelayed(maxOf(0L, delayMs)) {
            timer = null
            onTimer()
        }
    }

    private fun stopTimer() {
        timer?.cancel()
        timer = null
        nextWakeAt = null
        wakeForEvents = false
        overdueSince = null
    }

    /** 有窗口事件在等：最早在「事件发生后稍等片刻」且「离上次自主唤醒满最短间隔」时唤醒。 */
    private fun pullInForEvents() {
        val now = main.nowMs()
        var earliest = now + (settings.windowEventDelaySeconds * 1000).toLong()
        lastWakeAt?.let { earliest = maxOf(earliest, it + settings.minWakeSeconds * 1000L) }
        val due = nextWakeAt
        if (timer != null && due != null && due <= earliest) return
        nextWakeAt = earliest
        nextReason = when {
            pending.any { it.type == EVENT_WOKE_UP } -> "你睡醒了。"
            pending.any { it.type == EVENT_TASK_DUE } -> "到了你记着的某件事的日子。"
            else -> "用户动了你的窗口。"
        }
        wakeForEvents = true
        overdueSince = null
        startTimer(earliest - now)
        changed()
    }

    private fun onTimer() {
        if (closed) return
        val now = main.nowMs()
        val due = nextWakeAt
        if (due != null && now < due - 50) {
            startTimer(due - now) // 还没到时间
            return
        }
        val reason = blockedReason()
        if (reason != null) {
            onBlocked(reason)
            return
        }
        if (!present()) {
            // 屏幕关着：没有人看得见她。留着这一次，等用户解锁手机再说
            if (overdueSince == null) {
                overdueSince = due ?: now
                log.info("到了唤醒时间，但手机屏幕关着（或者锁着）：等用户解锁以后再唤醒")
                for (listener in listeners.toList()) listener.wakeWaitingForScreen()
                changed()
            }
            return
        }
        val events = ArrayList(pending)
        if (!wakeForEvents || events.isEmpty()) {
            val details = ArrayList<String>()
            if (nextReason.isNotEmpty()) details.add(nextReason)
            overdueSince?.let { since ->
                val late = (now - since) / 1000.0
                if (late >= LATE_WORTH_TELLING_SECONDS) {
                    details.add("到时间的时候手机屏幕关着（或者锁着），等到用户解锁了手机才叫醒你，晚了 ${formatDuration(late)}。")
                }
            }
            events.add(Event(EVENT_SCHEDULED_WAKE, details, wallClockMs()))
        }
        // 屏幕没关、却比安排的时间晚了很多：多半是这段时间程序被系统冻住了
        val late = if (due != null && overdueSince == null) maxOf(0L, now - due) else 0L
        fire(events, late)
    }

    private fun fire(events: List<Event>, lateMs: Long = 0L) {
        val delivered = events.toList()
        pending.clear()
        stopTimer()
        nextReason = ""
        lastWakeAt = main.nowMs()
        val lateNote = if (lateMs >= 60_000L) "（比安排的时间晚了 ${formatDuration(lateMs / 1000.0)}）" else ""
        log.info("自主唤醒：${delivered.joinToString("、") { it.type }}$lateNote")
        for (listener in listeners.toList()) listener.woke(delivered, lateMs)
        onWake?.invoke(delivered)
        changed()
    }

    private fun onBlocked(reason: String) {
        if (reason == linkGate()) {
            schedule(15000, "等待电脑的自主活动，断开后接续。")
            return
        }
        log.info("到了唤醒时间，但没有唤醒：$reason")
        for (listener in listeners.toList()) listener.wakeBlocked(reason)
        stopTimer()
        if (reason == BLOCK_BUDGET) {
            val now = Instant.ofEpochMilli(wallClockMs()).atZone(zone())
            val tomorrow = now.toLocalDate().plusDays(1).atStartOfDay(zone())
            val wait = Duration.between(now, tomorrow).toMillis() + AFTER_MIDNIGHT_MS
            schedule(wait, "新的一天开始了，自主调用次数已经重置。")
        }
        changed()
    }

    // ---- 事件 ----

    /** 用户打开了程序。 */
    fun appStarted() {
        if (closed) return
        if (settings.wakeOnStart && blockedReason() == null && present()) {
            val event = Event(EVENT_APP_STARTED, emptyList(), wallClockMs())
            // 等启动的事都做完再叫她
            main.post { if (!closed && blockedReason() == null) fire(listOf(event) + pending) }
        } else if (settings.enabled) {
            schedule(settings.defaultWakeSeconds * 1000L, "程序启动后的第一次唤醒。")
        }
    }

    /** 后台服务被系统杀掉又拉了起来：不是用户打开的，不为这个叫醒她，照默认间隔接着排。 */
    fun restartedBySystem() {
        if (closed) return
        if (settings.enabled) schedule(settings.defaultWakeSeconds * 1000L, "程序被系统重新启动之后的第一次唤醒。")
    }

    /** 周围发生了一件要告诉她的事（用户动了窗口、到了她记着的日子）。 */
    fun publish(event: Event) {
        if (closed || event.type !in OBSERVED_EVENTS) return
        // 她睡着了，不知道这些；不留到醒来再说
        if (asleep() && (event.type in WINDOW_EVENTS || event.type == EVENT_USER_RETURNED)) return
        addPending(event)
        if (event.type !in QUIET_OBSERVED_EVENTS && blockedReason(ignoreHidden = true) == null) pullInForEvents()
    }

    private fun addPending(event: Event) {
        pending.add(event)
        while (pending.size > MAX_PENDING_EVENTS) pending.removeAt(0)
    }

    /** 把还没交给角色的窗口事件、环境事件拿走（用户消息那一轮会一并告诉角色）。 */
    fun takePending(): List<Event> {
        val events = pending.toList()
        pending.clear()
        // 这次唤醒本来就是为了这些事件；用户消息那一轮结束后会重新安排
        if (wakeForEvents) stopTimer()
        return events
    }

    /** 手机屏幕亮了并且解了锁（true），或者关了、锁了（false）。 */
    fun onPresenceChanged(nowPresent: Boolean) {
        if (closed) return
        val now = main.nowMs()
        if (!nowPresent) {
            if (awaySince == null) awaySince = now
            return
        }
        val since = awaySince
        awaySince = null
        if (since != null && now - since >= RETURN_WORTH_TELLING_MS && !asleep()) {
            pending.removeAll { it.type == EVENT_USER_RETURNED }
            val away = formatDuration((now - since) / 1000.0)
            addPending(Event(EVENT_USER_RETURNED, listOf("在这之前，手机屏幕关着（或者锁着）有 $away。"), wallClockMs()))
        }
        // 屏幕关着的时候，定时器和钟都可能走得不准：回来以后重新对一遍
        if (dndUntil != null && !dndActive()) {
            dndTimer?.cancel()
            dndTimer = null
            afterDndEnded()
        }
        val due = nextWakeAt
        if (due != null && !body.isPaused) {
            if (due <= now) {
                if (overdueSince == null) overdueSince = due
                // 刚拿起手机：稍等片刻再叫她
                startTimer((settings.windowEventDelaySeconds * 1000).toLong())
            } else {
                startTimer(due - now)
            }
        }
        changed()
    }

    private fun onPausedChanged(paused: Boolean) {
        if (closed) return
        if (paused) {
            val due = nextWakeAt
            if (due != null && (timer != null || overdueSince != null)) pausedRemaining = maxOf(0L, due - main.nowMs())
            timer?.cancel()
            timer = null
            log.info("暂停：自主唤醒停止")
        } else {
            val remaining = pausedRemaining
            pausedRemaining = null
            if (settings.enabled) {
                if (remaining == null) {
                    schedule(settings.defaultWakeSeconds * 1000L, "用户刚刚取消了暂停。")
                } else {
                    schedule(remaining, nextReason)
                }
            }
        }
        changed()
    }

    companion object {
        /** 不唤醒的原因（给用户和日志看） */
        const val BLOCK_CLOSED = "程序正在退出"
        const val BLOCK_PAUSED = "已暂停"
        const val BLOCK_ASLEEP = "她睡着了"
        const val BLOCK_DISABLED = "自主活动已关闭"
        const val BLOCK_DND = "免打扰中"
        const val BLOCK_BUDGET = "今天的自主调用次数已经用完"
        const val BLOCK_HIDDEN = "窗口被用户收起来了"

        /** 每日次数用完之后，第二天零点过多少毫秒再恢复 */
        private const val AFTER_MIDNIGHT_MS = 5_000L

        /** 最多攒多少条还没告诉她的事（再多就丢掉最早的） */
        const val MAX_PENDING_EVENTS = 40

        /** 屏幕关了至少这么久，用户回来时才记一笔「解锁了手机」 */
        const val RETURN_WORTH_TELLING_MS = 60_000L

        /** 因为屏幕关着而晚了至少这么久，才在唤醒的说明里提一句 */
        const val LATE_WORTH_TELLING_SECONDS = 30.0

        /** 这些「没有回应」不是自主唤醒出了问题，不应该让间隔加倍 */
        private val NOT_A_FAILURE = listOf(
            Agent.FAILURE_PAUSED, Agent.FAILURE_YIELDED, Agent.FAILURE_AUTONOMY_BLOCKED,
        )

        private val CLOCK: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm:ss")
    }
}
