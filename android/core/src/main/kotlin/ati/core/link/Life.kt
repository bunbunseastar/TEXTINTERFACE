package ati.core.link

import ati.core.agent.Scheduler
import ati.core.emotion.EmotionService
import ati.core.emotion.Slumber
import ati.core.memory.MemoryStore

private const val STATE = "link_life_v2"

/** 时间戳仲裁只针对一项状态，不用整个旧快照盖掉刚发生的叫醒或输入。 */
class Life(private val store: MemoryStore, private val emotion: EmotionService, private val sleep: Slumber,
           private val scheduler: Scheduler, private val clock: () -> Long = System::currentTimeMillis,
           private val elapsed: () -> Long = { System.nanoTime() / 1000000 }) {
    private val saved = store.getState(STATE) as? Map<*, *>
    private var focus = maxOf((saved?.get("focus") as? Number)?.toLong() ?: 0L,
        ((store.lastMessageAt() ?: 0.0) * 1000).toLong())
    private var rest = (saved?.get("rest") as? Number)?.toLong() ?: 0L
    private var following = false
    private var remoteFocus = 0L
    private var quiet = false
    private var startup = elapsed() + 12000
    private var lease = 0L

    init {
        scheduler.linkGate = ::block
        emotion.userReset = ::take
        sleep.transition = { whenAt, active ->
            rest = maxOf(rest + 1, (whenAt * 1000).toLong())
            if (active) take() else save()
        }
    }

    fun close() {
        scheduler.linkGate = { null }
        emotion.userReset = null
        sleep.transition = null
    }

    private fun save() {
        runCatching { store.setState(STATE, mapOf("focus" to focus, "rest" to rest)) }
    }

    fun take() {
        focus = maxOf(clock(), remoteFocus + 1, focus + 1)
        following = false
        startup = 0
        save()
    }

    fun block(): String? = when {
        elapsed() < startup -> "正在接续电脑状态"
        elapsed() >= lease -> null
        quiet -> "电脑已关闭自主活动或开启免打扰"
        following -> "正在电脑上自主活动"
        else -> null
    }

    private fun since() = ((sleep.since ?: 0.0) * 1000).toLong()

    fun snapshot(): Map<String, Any> {
        val state = emotion.current()
        val schedule = scheduler.status()
        return mapOf("focus" to focus, "rest" to maxOf(rest, since()), "since" to since(),
            "until" to ((sleep.until ?: 0.0) * 1000).toLong(),
            "mood" to listOf(state.mood, state.energy, state.boredom) + state.feelings,
            "due" to (schedule.nextWakeAtMs ?: 0L),
            "quiet" to (!schedule.enabled || schedule.dndUntilMs != null))
    }

    fun receive(other: Any?) {
        require(other is Map<*, *> && other.size == 7)
        val remoteFocus = number(other["focus"])
        val stamp = number(other["rest"])
        val from = number(other["since"])
        val to = number(other["until"])
        val due = number(other["due"])
        val mood = (other["mood"] as List<*>).map { (it as Number).toDouble() }
        require(mood.size == 13 && mood.all { it in -100.0..100.0 })
        require(maxOf(remoteFocus, stamp, from) <= clock() + 300000 &&
            to - from in 0L..86400000L && (from == 0L) == (to == 0L))
        quiet = other["quiet"] as Boolean
        startup = 0
        lease = elapsed() + 16000
        following = remoteFocus >= focus
        this.remoteFocus = remoteFocus
        if (stamp > maxOf(rest, since())) {
            rest = stamp
            sleep.follow(from / 1000.0, to / 1000.0)
            save()
        }
        if (following) {
            emotion.follow(mood)
            if (due <= clock() + 86400000) scheduler.followWake(due)
        }
    }
}
