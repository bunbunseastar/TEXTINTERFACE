package ati.core.agent

import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/*
 * 事件（照电脑版的 core/events 重写）。
 *
 * 角色的一切活动都从一个事件开始。事件只描述「发生了什么」，由程序根据实际情况写成，
 * 不包含任何角色台词，也不替角色决定该做什么。
 *
 * 用户消息不经过调度器，直接交给 Agent，并且优先于一切自主活动。
 * 其余的事件由调度器攒着、合并，再决定什么时候叫醒她（见 Scheduler.kt）。
 */

/** 用户发来了文字。 */
const val EVENT_USER_MESSAGE = "user_message"

/** 程序刚刚启动（用户打开的；被系统杀掉又拉起来不算）。 */
const val EVENT_APP_STARTED = "app_started"

/** 到了自主唤醒的时间。 */
const val EVENT_SCHEDULED_WAKE = "scheduled_wake"

/** 用户在设置页里点了「现在叫醒她一次」。 */
const val EVENT_WAKE_REQUESTED = "wake_requested"

/** 用户把窗口拖到了别处（只是挪了个地方：不单独叫醒，下一次事件时一并告诉她）。 */
const val EVENT_WINDOW_MOVED = "window_moved"

/** 用户拖着窗口来回晃。 */
const val EVENT_WINDOW_SHAKEN = "window_shaken"

/** 用户在窗口上连着点了好几下。 */
const val EVENT_WINDOW_CLICKED = "window_clicked"

/** 用户按住窗口好一会儿才松开。 */
const val EVENT_WINDOW_PRESSED = "window_pressed"

/** 用户把收起来的窗口重新打开了。 */
const val EVENT_WINDOW_RESTORED = "window_restored"

/** 手机屏幕关了（或者锁了）一阵之后，用户又解锁了它（只记下，下一次事件时一并告诉她）。 */
const val EVENT_USER_RETURNED = "user_returned"

/** 到了她记着的某件事的日子（见 memory/Reminders.kt）。 */
const val EVENT_TASK_DUE = "task_due"

/** 她刚才睡着了，现在醒了（见 emotion/Slumber.kt）。 */
const val EVENT_WOKE_UP = "woke_up"

/** 用户给她看了一样东西（B1「给她看」）：图片、文件、视频。details 里是单独一次看图或摘录得出的描述。 */
const val EVENT_USER_SHOWED = "user_showed"

/** 用户开着摄像头给她看（B2），隔一阵看到的一眼。details 里是单独一次看图得出的描述。 */
const val EVENT_CAMERA_GLANCE = "camera_glance"

/** 给她看的摄像头关了（用户关的、离开了那一页、到了上限）。只记下来，下一次一并告诉她，不单独叫醒她。 */
const val EVENT_CAMERA_CLOSED = "camera_closed"

/** 给模型看的事件说明。 */
val EVENT_DESCRIPTIONS: Map<String, String> = mapOf(
    EVENT_USER_MESSAGE to "用户在窗口里输入了文字并发送。",
    EVENT_APP_STARTED to "程序刚刚启动。",
    EVENT_SCHEDULED_WAKE to "到了自主唤醒的时间。没有用户消息，这次醒来是因为时间到了。",
    EVENT_WAKE_REQUESTED to "用户在设置页里点了「现在叫醒她一次」。没有用户消息，这次醒来是因为用户点了那个按钮。",
    EVENT_WINDOW_MOVED to "用户把窗口挪了个地方。",
    EVENT_WINDOW_SHAKEN to "用户拖着窗口来回晃。",
    EVENT_WINDOW_CLICKED to "用户在窗口上连着点了好几下。",
    EVENT_WINDOW_PRESSED to "用户按住了窗口好一会儿。",
    EVENT_WINDOW_RESTORED to "用户把窗口重新显示出来了。",
    EVENT_USER_RETURNED to "用户解锁了手机。",
    EVENT_TASK_DUE to "到了你记着的某件事的日子。说不说、什么时候说、说什么，由你决定。",
    EVENT_WOKE_UP to "你刚才睡着了，现在醒了。接着睡还是起来、说不说话，由你决定。",
    EVENT_USER_SHOWED to "用户拿了一样东西给你看。看了怎么想、说不说、说什么，由你决定。",
    EVENT_CAMERA_GLANCE to "用户开着手机的摄像头给你看，这是隔一阵看到的一眼。看了怎么想、说不说、说什么，由你决定；不用每一眼都说话。",
    EVENT_CAMERA_CLOSED to "给你看的摄像头关了。",
)

/** 由用户亲手动窗口引起的事件 */
val WINDOW_EVENTS: Set<String> = setOf(
    EVENT_WINDOW_MOVED, EVENT_WINDOW_SHAKEN, EVENT_WINDOW_CLICKED, EVENT_WINDOW_PRESSED, EVENT_WINDOW_RESTORED,
)

/** 周围发生的、要告诉角色的事：等一会儿合并成一次唤醒；赶上用户消息时一并告诉她 */
val OBSERVED_EVENTS: Set<String> =
    WINDOW_EVENTS + EVENT_USER_RETURNED + EVENT_TASK_DUE + EVENT_WOKE_UP + EVENT_USER_SHOWED + EVENT_CAMERA_GLANCE + EVENT_CAMERA_CLOSED

/** 用户拿东西给她看的那几种（看文件、摄像头的一眼）：用户自己开的，马上交给她，不受免打扰、自主次数的限制 */
val SHOWN_EVENTS: Set<String> = setOf(EVENT_USER_SHOWED, EVENT_CAMERA_GLANCE)

/** 由用户亲自发起的那几种一轮：不算她自己醒来（不受免打扰、自主次数这些限制，也不会被用户消息打断） */
val USER_TURN_EVENTS: Set<String> = setOf(EVENT_USER_MESSAGE) + SHOWN_EVENTS

/** 其中只是记下来、等下一次事件一并告诉角色，不为它单独唤醒的 */
val QUIET_OBSERVED_EVENTS: Set<String> = setOf(EVENT_WINDOW_MOVED, EVENT_USER_RETURNED, EVENT_CAMERA_CLOSED)

/** 多个事件合并成一次唤醒时，用哪一个作为这次唤醒的类型（排在前面的优先） */
val WAKE_PRIORITY: List<String> = listOf(
    EVENT_USER_SHOWED,
    EVENT_CAMERA_GLANCE,
    EVENT_APP_STARTED,
    EVENT_WOKE_UP,
    EVENT_TASK_DUE,
    EVENT_WINDOW_RESTORED,
    EVENT_WINDOW_SHAKEN,
    EVENT_WINDOW_CLICKED,
    EVENT_WINDOW_PRESSED,
    EVENT_WAKE_REQUESTED,
    EVENT_SCHEDULED_WAKE,
    EVENT_WINDOW_MOVED,
    EVENT_USER_RETURNED,
)

/** 一次事件。 */
class Event(
    val type: String,
    /** 程序写的事实说明（每条一句）。不含用户的原话。 */
    val details: List<String> = emptyList(),
    /** 发生的时间（墙上的钟，毫秒） */
    val atMs: Long = System.currentTimeMillis(),
)

/** 几个事件合并成一次唤醒时，这次唤醒算作哪一种。 */
fun primaryType(events: List<Event>): String {
    val types = events.map { it.type }.toSet()
    return WAKE_PRIORITY.firstOrNull { it in types } ?: events.firstOrNull()?.type ?: EVENT_SCHEDULED_WAKE
}

private val EVENT_CLOCK: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm:ss")

/** 把一个事件写成给模型看的一行：时间、发生了什么、程序补充的事实。 */
fun describeEvent(event: Event, zone: ZoneId = ZoneId.systemDefault()): String {
    val clock = EVENT_CLOCK.format(Instant.ofEpochMilli(event.atMs).atZone(zone))
    val text = StringBuilder("$clock ${EVENT_DESCRIPTIONS[event.type] ?: event.type}")
    if (event.details.isNotEmpty()) text.append(' ').append(event.details.joinToString(" "))
    return text.toString()
}
