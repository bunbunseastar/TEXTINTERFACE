package ati.core.agent

/*
 * 「最近几次自己醒来」的记录，给用户看的。
 *
 * 她不说话的时候，用户分不清是哪一种：是她被叫醒了、自己决定不说；还是根本没有叫醒她
 * （屏幕关着、免打扰、次数用完、程序被系统冻住或者关掉了）。这里把每一次都记一笔。
 *
 * 只记时间、为什么醒、结果是哪一种（用了哪几个动作、什么都没做、没有得到回应）。
 * 不记她说了什么，也不记用户说了什么。
 */

/** 一笔记录。 */
class WakeNote(
    /** 墙上的钟，毫秒 */
    val atMs: Long,
    val kind: String,
    /** 为什么（叫醒的原因，或者没有叫醒的原因） */
    val why: String,
    /** 叫醒以后怎么样了。还没有结果（或者这种记录本来就没有结果）时是空的。 */
    var outcome: String = "",
) {
    companion object {
        /** 叫醒了她 */
        const val WOKE = "woke"

        /** 到了时间，但没有叫醒 */
        const val BLOCKED = "blocked"

        /** 到了时间，但屏幕关着，等用户解锁 */
        const val SCREEN_OFF = "screen_off"

        /** 程序起来了 */
        const val STARTED = "started"

        /** 用户点了退出 */
        const val STOPPED = "stopped"

        /** 她回完了用户的消息，下一次自己醒来的时间重新排了 */
        const val TALKED = "talked"
    }
}

/** 记录存在哪。安卓那一边存成应用私有目录里的一个小文件。 */
interface WakeJournalStore {
    fun load(): String

    fun save(text: String)
}

class WakeJournal(
    private val store: WakeJournalStore? = null,
    private val max: Int = 40,
    private val wallClockMs: () -> Long = System::currentTimeMillis,
) : Scheduler.Listener {

    private val notes = ArrayDeque<WakeNote>()

    /** 记录变了（给界面刷新用）。 */
    var onChanged: (() -> Unit)? = null

    init {
        try {
            for (line in store?.load().orEmpty().lines()) {
                val parts = line.split('\t')
                if (parts.size < 4) continue
                val at = parts[0].toLongOrNull() ?: continue
                notes.addLast(WakeNote(at, parts[1], parts[2], parts[3]))
            }
            while (notes.size > max) notes.removeFirst()
        } catch (_: Exception) {
            notes.clear() // 读不出来就当没有：这只是给人看的记录
        }
    }

    /** 最近的在前。 */
    fun recent(): List<WakeNote> = notes.reversed()

    /** 程序起来了。[bySystem]：不是用户打开的，是被系统关掉以后又拉起来的。 */
    fun started(bySystem: Boolean) {
        if (bySystem) {
            add(WakeNote.STARTED, "程序被系统关掉以后，又被系统拉了起来")
            return
        }
        // 最后一笔（聊天的那种不算）不是「你点了退出」：上一次不是好好退出的
        val last = notes.lastOrNull { it.kind != WakeNote.TALKED }
        val unclean = last != null && last.kind != WakeNote.STOPPED
        add(WakeNote.STARTED, if (unclean) "你打开了程序（上一次不是你点「退出」结束的：程序被系统关掉了，或者手机重启过、装了新版本）" else "你打开了程序")
    }

    /** 用户点了退出。 */
    fun stopped() = add(WakeNote.STOPPED, "你点了「退出」")

    override fun woke(events: List<Event>, lateMs: Long) {
        var why = events.map { describe(it.type) }.distinct().joinToString("、")
        if (lateMs >= LATE_WORTH_NOTING_MS) {
            why += "（比安排的时间晚了 ${formatDuration(lateMs / 1000.0)}）"
        }
        add(WakeNote.WOKE, why)
    }

    override fun wakeBlocked(reason: String) = add(WakeNote.BLOCKED, reason)

    override fun wakeWaitingForScreen() = add(WakeNote.SCREEN_OFF, "手机屏幕关着（或者锁着）")

    /**
     * 她回完了用户的消息：下一次自己醒来从这时重新算起。连着聊的时候只留最后一笔（不然一聊天就把别的记录挤没了）。
     */
    override fun rescheduledAfterUser(delayMs: Long, byHer: Boolean) {
        if (notes.lastOrNull()?.kind == WakeNote.TALKED) notes.removeLast()
        val how = if (byHer) "这是她回你的时候自己说的" else "她回你的时候没有说多久，按默认的间隔"
        notes.addLast(
            WakeNote(wallClockMs(), WakeNote.TALKED, "你发了消息，她回了", "下一次自己醒来从这时重新算：${formatDuration(delayMs / 1000.0)}后（$how）")
        )
        while (notes.size > max) notes.removeFirst()
        saved()
    }

    /** 一轮结束了。是她自己醒来的那一轮，就把结果补到最近那一笔「叫醒了她」上。 */
    fun turnFinished(turn: Turn) {
        if (turn.event in USER_TURN_EVENTS) return
        val note = notes.lastOrNull { it.kind == WakeNote.WOKE && it.outcome.isEmpty() } ?: return
        note.outcome = outcomeOf(turn)
        saved()
    }

    private fun add(kind: String, why: String) {
        notes.addLast(WakeNote(wallClockMs(), kind, clean(why)))
        while (notes.size > max) notes.removeFirst()
        saved()
    }

    private fun saved() {
        try {
            store?.save(notes.joinToString("\n") { "${it.atMs}\t${it.kind}\t${clean(it.why)}\t${clean(it.outcome)}" })
        } catch (_: Exception) {
            // 存不下来不影响别的
        }
        onChanged?.invoke()
    }

    private fun clean(text: String): String = text.replace('\t', ' ').replace('\n', ' ').replace('\r', ' ')

    companion object {
        /** 比安排的时间晚了至少这么久才提一句。 */
        const val LATE_WORTH_NOTING_MS = 60_000L

        const val OUTCOME_SILENT = "她看了一眼，决定什么都不做"

        fun describe(eventType: String): String = when (eventType) {
            EVENT_SCHEDULED_WAKE -> "到了安排的时间"
            EVENT_APP_STARTED -> "程序刚打开"
            EVENT_WAKE_REQUESTED -> "你点了「现在叫醒」"
            EVENT_WINDOW_MOVED -> "你挪了她的窗口"
            EVENT_WINDOW_SHAKEN -> "你晃了她的窗口"
            EVENT_WINDOW_CLICKED -> "你点了她的窗口"
            EVENT_WINDOW_PRESSED -> "你按住了她的窗口"
            EVENT_WINDOW_RESTORED -> "你把她的窗口放了出来"
            EVENT_USER_RETURNED -> "你解锁了手机"
            EVENT_TASK_DUE -> "到了她记着的某件事的日子"
            else -> eventType
        }

        /** 这一轮的结果，一句话。只有动作的名字和数目。 */
        fun outcomeOf(turn: Turn): String {
            val decision = turn.decision ?: return "没有结果：${turn.failure ?: "原因不明"}"
            val next = decision.nextWakeSeconds?.let { "；她说 ${formatDuration(it)}后再醒" } ?: ""
            if (decision.isSilent) return OUTCOME_SILENT + next
            val done = turn.results.filter { it.ok }.groupingBy { it.action }.eachCount()
            val failed = turn.results.count { !it.ok }
            val parts = ArrayList<String>()
            if (done.isNotEmpty()) {
                parts.add("她做了：" + done.entries.joinToString("、") { (name, count) -> if (count > 1) "$name ×$count" else name })
            }
            if (failed > 0) parts.add(if (done.isEmpty()) "她想做 $failed 个动作，都没有执行" else "另有 $failed 个动作没有执行")
            if (parts.isEmpty()) return OUTCOME_SILENT + next
            return parts.joinToString("；") + next
        }
    }
}
