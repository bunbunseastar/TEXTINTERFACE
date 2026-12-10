package ati.core.body

/**
 * 逐字输出引擎（照电脑版的 typing_engine 重写，行为一样）。
 *
 * 把要输出的文字排成队列，按设定的速度一点一点交出去。
 * 引擎自己不计时：外面每隔一小会儿调用一次 [advance]，告诉它过了多久。
 * 它只负责「什么时候吐出哪些字」，不关心这些字显示在哪里。
 *
 * 不是线程安全的：所有方法都要在同一个线程（界面主线程）里调用。
 */
class TypingEngine(defaultCps: Double = 12.0) {

    interface Listener {
        /** 有一小段文字该显示了。 */
        fun textReady(jobId: Int, text: String) {}

        /** 一段文字开始输出。 */
        fun jobStarted(jobId: Int) {}

        /** 一段文字完整输出完毕。 */
        fun jobFinished(jobId: Int) {}

        /** 一段文字在输出完之前被取消。 */
        fun jobCancelled(jobId: Int) {}

        /** 队列从有内容变为空。 */
        fun becameIdle() {}

        /** 需不需要外面继续定时调用 [advance] 变了。 */
        fun wantsTicksChanged(wants: Boolean) {}
    }

    private class Job(val id: Int, val clusters: List<String>, val cps: Double, val instant: Boolean) {
        var position = 0
        var started = false
        var cancelled = false
    }

    var listener: Listener? = null

    private val defaultCps = clampCps(defaultCps)
    private val jobs = ArrayDeque<Job>()
    private var nextId = 1
    private var credit = 0.0
    private var idle = true
    private var ticksWanted = false

    var isPaused: Boolean = false
        private set

    /** 队列中是否还有没输出完的文字。 */
    val isActive: Boolean get() = jobs.isNotEmpty()

    val pendingCount: Int get() = jobs.size

    /** 现在需不需要外面定时调用 [advance]。 */
    val wantsTicks: Boolean get() = jobs.isNotEmpty() && !isPaused

    /** 排入一段文字，返回编号。[instant] 为真时整段一次输出（仍按顺序排队）。 */
    fun enqueue(text: String, charsPerSecond: Double? = null, instant: Boolean = false): Int {
        val id = nextId++
        val normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        val cps = if (charsPerSecond == null) defaultCps else clampCps(charsPerSecond)
        jobs.addLast(Job(id, splitClusters(normalized), cps, instant))
        idle = false
        syncTicks()
        return id
    }

    /** 取消队列中的全部文字。已经显示的部分不受影响。返回被取消的编号。 */
    fun cancelAll(): List<Int> {
        val cancelled = jobs.toList()
        jobs.clear()
        credit = 0.0
        for (job in cancelled) job.cancelled = true
        for (job in cancelled) listener?.jobCancelled(job.id)
        if (jobs.isEmpty()) announceIdle() // 接收方可能在处理取消通知时又排入了新的文字
        syncTicks()
        return cancelled.map { it.id }
    }

    /** 取消指定的一段文字。已经显示的部分保留。返回是否找到并取消了它。 */
    fun cancel(jobId: Int): Boolean {
        val job = jobs.firstOrNull { it.id == jobId } ?: return false
        if (jobs.first() === job) credit = 0.0
        jobs.remove(job)
        job.cancelled = true
        listener?.jobCancelled(jobId)
        if (jobs.isEmpty()) announceIdle()
        syncTicks()
        return true
    }

    fun pause() {
        isPaused = true
        syncTicks()
    }

    fun resume() {
        isPaused = false
        syncTicks()
    }

    /** 按经过的时间（毫秒）推进输出。 */
    fun advance(elapsedMs: Double) {
        if (isPaused || jobs.isEmpty()) return
        var elapsed = elapsedMs.coerceIn(0.0, MAX_STEP_MS)

        while (jobs.isNotEmpty()) {
            val job = jobs.first()
            if (!job.started) {
                job.started = true
                credit = 1.0 // 每段文字的第一个字立即出现
                listener?.jobStarted(job.id)
                if (job.cancelled) continue
            }

            val count: Int
            if (job.instant) {
                count = job.clusters.size - job.position
            } else {
                credit += elapsed * job.cps / 1000.0
                elapsed = 0.0
                count = minOf(credit.toInt(), job.clusters.size - job.position)
                credit -= count
            }

            if (count > 0) {
                val chunk = job.clusters.subList(job.position, job.position + count).joinToString("")
                job.position += count
                listener?.textReady(job.id, chunk)
                if (job.cancelled) continue // 接收方在处理这段文字时取消了输出
                if (isPaused) break // 接收方在处理这段文字时按了暂停
            }

            if (job.position < job.clusters.size) break // 这段还没输出完，等下一次推进

            if (jobs.isNotEmpty() && jobs.first() === job) jobs.removeFirst()
            listener?.jobFinished(job.id)
        }

        if (jobs.isEmpty()) announceIdle()
        syncTicks()
    }

    private fun announceIdle() {
        if (!idle) {
            idle = true
            listener?.becameIdle()
        }
    }

    private fun syncTicks() {
        val wants = wantsTicks
        if (wants != ticksWanted) {
            ticksWanted = wants
            listener?.wantsTicksChanged(wants)
        }
    }

    companion object {
        const val MIN_CPS = 1.0
        const val MAX_CPS = 2000.0

        /** 单次推进最多按这么长的时间计算，避免界面卡顿后一次吐出大量文字。 */
        const val MAX_STEP_MS = 250.0

        fun clampCps(value: Double): Double =
            if (value.isNaN()) MIN_CPS else value.coerceIn(MIN_CPS, MAX_CPS)
    }
}
