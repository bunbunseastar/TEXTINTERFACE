package ati.core.memory

import ati.core.Cancellable
import ati.core.MainThread
import ati.core.agent.EVENT_TASK_DUE
import ati.core.agent.Event
import ati.core.log.Logger
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/*
 * 记得要做的事：事项定了日子，到了那天，程序叫醒她一次（照电脑版的 memory/reminders 重写）。
 *
 * - 程序启动时看一次，之后每天过了 0 点再看一次；另外每小时补看一次，用户解锁手机时也看一次
 *   （手机睡着的时候定时器不准）。
 * - 到了日子（或者日子已经过了、那天程序没开着）、还没叫醒过的事项，发一个 task_due 事件，
 *   事件说明里写明是哪件事、定在哪天。说不说、说什么，还是她自己决定——这里只告诉她「到日子了」，不替她说话。
 * - 每件事只叫醒一次。
 * - 自主活动关着、暂停、免打扰时，这个事件先留着，下一次醒来（或者用户发消息时）一并告诉她。
 *
 * 只在主线程里用。
 */

/** 每隔多久补看一次 */
const val REMINDER_CHECK_EVERY_MS = 60L * 60 * 1000

/** 过了 0 点多少毫秒再看 */
const val REMINDER_AFTER_MIDNIGHT_MS = 5_000L

private val DUE_DATE: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd")

/** 事件说明里的一句。 */
fun describeDue(task: Row, store: MemoryStore, now: Double, zone: ZoneId): String {
    val due = task.double("due_at")
    val day = DUE_DATE.format(Instant.ofEpochMilli((due * 1000).toLong()).atZone(zone))
    return if (store.dayStart(due) >= store.dayStart(now)) {
        "今天（$day）是你记着的那件事的日子：#${task.long("id")} ${task.string("content")}"
    } else {
        "你记着的事 #${task.long("id")}「${task.string("content")}」定在 $day，那天已经过去了（那天程序可能没有运行）"
    }
}

class TaskReminders(
    /** 现在用的记忆库；不可用时为 null */
    private val store: () -> MemoryStore?,
    private val publish: (Event) -> Unit,
    private val main: MainThread,
    private val log: Logger,
    private val wallClockMs: () -> Long = System::currentTimeMillis,
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    private var closed = false
    private var timer: Cancellable? = null

    /** 看一次有没有到了日子的事。返回这次提醒了几件。 */
    fun check(): Int {
        if (closed) return 0
        var count = 0
        try {
            val current = store()
            if (current != null) {
                val tasks = current.dueTasks()
                if (tasks.isNotEmpty()) {
                    val nowMs = wallClockMs()
                    val details = tasks.map { describeDue(it, current, nowMs / 1000.0, zone()) }
                    current.markReminded(tasks.map { it.long("id") })
                    log.info("到了日子的事项：${tasks.joinToString("、") { "#${it.long("id")}" }}")
                    publish(Event(EVENT_TASK_DUE, details, nowMs))
                    count = tasks.size
                }
            }
        } catch (error: Exception) {
            // 查不了也不能让程序停下
            log.error("检查到了日子的事项时出错", error)
        }
        scheduleNext()
        return count
    }

    private fun scheduleNext() {
        val now = Instant.ofEpochMilli(wallClockMs()).atZone(zone())
        val tomorrow = now.toLocalDate().plusDays(1).atStartOfDay(zone())
        val wait = Duration.between(now, tomorrow).toMillis() + REMINDER_AFTER_MIDNIGHT_MS
        timer?.cancel()
        timer = main.postDelayed(wait.coerceIn(1000L, REMINDER_CHECK_EVERY_MS)) {
            timer = null
            check()
        }
    }

    fun close() {
        closed = true
        timer?.cancel()
        timer = null
    }
}
