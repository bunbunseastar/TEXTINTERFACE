package ati.core

/**
 * 测试用的假主线程：钟是手动拨的。
 *
 * [post] 的事要等 [runDue] 才做；[postDelayed] 的事要等钟拨过去（[advance]）才做。
 * 同一时刻的事按排进来的先后做。
 */
class FakeMain : MainThread {
    private class Task(val at: Long, val order: Int, val run: () -> Unit) {
        var cancelled = false
    }

    private val tasks = ArrayList<Task>()
    private var order = 0

    var now = 0L
        private set

    /** 还排着、没做也没取消的事有几件。 */
    val pending: Int get() = tasks.count { !it.cancelled }

    override fun post(task: () -> Unit) {
        tasks.add(Task(now, order++, task))
    }

    override fun postDelayed(delayMs: Long, task: () -> Unit): Cancellable {
        val entry = Task(now + maxOf(0L, delayMs), order++, task)
        tasks.add(entry)
        return Cancellable { entry.cancelled = true }
    }

    override fun nowMs(): Long = now

    /** 把现在已经到点的事都做了（做的过程中新排进来、也到点的，一起做）。 */
    fun runDue() = runUntil(now)

    /** 把钟往前拨 [ms] 毫秒，沿途到点的事按时间顺序做。 */
    fun advance(ms: Long) {
        val target = now + ms
        runUntil(target)
        now = target
    }

    private fun runUntil(target: Long) {
        var guard = 0
        while (true) {
            tasks.removeAll { it.cancelled }
            val next = tasks.filter { it.at <= target }.minWithOrNull(compareBy<Task> { it.at }.thenBy { it.order })
                ?: return
            tasks.remove(next)
            if (next.at > now) now = next.at
            next.run()
            check(guard++ < 100_000) { "假主线程上的事没完没了" }
        }
    }
}
