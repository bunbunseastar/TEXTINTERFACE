package ati.core.actions

import ati.core.Cancellable
import ati.core.MainThread
import ati.core.body.Body
import ati.core.body.BodyListener
import ati.core.log.Logger

/*
 * 动作执行器：按顺序执行动作队列，并为每条动作给出执行结果。（照电脑版的重写，行为一样。）
 *
 * 一条动作在真正执行之前依次经过：
 * 指令格式 → 注册表查找 → 权限检查 → 参数校验 → 频率限制。任何一步不通过，
 * 这条动作都不会执行，并得到一个说明原因的结果；同一批中其余的动作照常继续。
 *
 * 执行器从不阻塞：需要时间的动作（逐字输出、等待、窗口动画）由定时和通知驱动，
 * 期间界面保持响应，用户随时可以暂停或退出。
 *
 * 用户暂停时，正在执行和排队等待的动作全部立即取消；暂停期间提交的动作不会执行。
 * 程序退出时同样立即取消全部动作。
 *
 * 线程约定：只能在界面主线程中使用。
 */

/** 动作的执行函数用它说明「这条动作不能执行」。 */
open class ActionError(val status: Status, val code: String, override val message: String) : Exception(message)

/** 参数在当前条件下不可接受。 */
class ActionRejected(code: String, message: String) : ActionError(Status.INVALID, code, message)

/** 权限规则不允许。 */
class ActionDenied(code: String, message: String) : ActionError(Status.DENIED, code, message)

/**
 * 动作的执行函数能接触到的全部东西：身体接口、权限规则和几个等待工具。
 * 这里没有窗口对象，也没有执行器本身。
 */
class ActionContext internal constructor(
    val body: Body,
    val permissions: PermissionManager,
    private val main: MainThread,
    private val recoverable: () -> Boolean,
    private val log: Logger?,
) {
    private val waiters = HashMap<Int, Pair<() -> Unit, () -> Unit>>()

    private val outputListener = object : BodyListener {
        override fun outputFinished(outputId: Int) {
            waiters.remove(outputId)?.first?.invoke()
        }

        override fun outputCancelled(outputId: Int) {
            waiters.remove(outputId)?.second?.invoke()
        }
    }

    init {
        body.addListener(outputListener)
    }

    /** 窗口被收起后，用户是否有办法自己把它找回来。判断不了就按「找不回来」处理。 */
    fun windowRecoverable(): Boolean = try {
        recoverable()
    } catch (error: Exception) {
        log?.error("判断窗口能否找回时出错", error)
        false
    }

    /** 在某段文字输出完成或被取消时得到通知（只通知一次）。 */
    fun watchOutput(outputId: Int, onFinished: () -> Unit, onCancelled: () -> Unit) {
        waiters[outputId] = onFinished to onCancelled
    }

    fun forgetOutput(outputId: Int) {
        waiters.remove(outputId)
    }

    /** 过 [milliseconds] 毫秒后做一件事。不阻塞。要提前结束就调用返回值的 cancel。 */
    fun startTimer(milliseconds: Long, callback: () -> Unit): Cancellable {
        var live = true
        val scheduled = main.postDelayed(maxOf(0L, milliseconds)) {
            if (live) {
                live = false
                callback()
            }
        }
        return Cancellable {
            live = false
            scheduled.cancel()
        }
    }

    /** 只增不减的钟（秒）。 */
    fun nowSeconds(): Double = main.nowMs() / 1000.0

    internal fun detach() {
        waiters.clear()
        body.removeListener(outputListener)
    }
}

/**
 * 交给执行函数的「完成凭证」。
 *
 * 立即完成的动作在函数内直接调用 [succeed]；需要时间的动作先用 [onCancel] 登记
 * 「被取消时如何收尾」，等事情做完再调用 succeed。每个凭证只生效一次。
 */
class Completion internal constructor(private val executor: ActionExecutor) {
    var resolved: Boolean = false
        private set

    private var cancelCallback: (() -> Unit)? = null

    fun onCancel(callback: () -> Unit) {
        cancelCallback = callback
    }

    fun succeed(data: Map<String, Any?> = emptyMap()) {
        if (resolved) return
        resolved = true
        executor.complete(this, Status.OK, Codes.OK, "", data)
    }

    fun fail(code: String, message: String, status: Status = Status.ERROR) {
        if (resolved) return
        resolved = true
        executor.complete(this, status, code, message, null)
    }

    /** 由执行器调用：让执行函数收尾。之后这个凭证不再生效。 */
    internal fun cancel(log: Logger?, name: String) {
        if (resolved) return
        resolved = true
        val callback = cancelCallback
        cancelCallback = null
        try {
            callback?.invoke()
        } catch (error: Exception) { // 收尾出错不能妨碍取消
            log?.error("取消动作 $name 时收尾出错", error)
        }
    }
}

class ActionExecutor(
    val registry: ActionRegistry,
    val permissions: PermissionManager,
    private val body: Body,
    private val main: MainThread,
    private val log: Logger? = null,
    windowRecoverable: () -> Boolean = { false },
) {
    interface Listener {
        /** 一条动作通过了全部检查，开始执行。 */
        fun actionStarted(batchId: Int, index: Int, action: String) {}

        /** 一条动作有了结果。 */
        fun actionFinished(result: ActionResult) {}

        /** 一批动作全部有了结果（按批内顺序）。 */
        fun batchFinished(batchId: Int, results: List<ActionResult>) {}

        /** 队列里的动作全部处理完了。 */
        fun idle() {}
    }

    private class Entry(
        val batchId: Int,
        val index: Int,
        val item: Any?,
        /** 提交时就已经确定的结果（例如队列已满） */
        val preset: Triple<Status, String, String>?,
    )

    private class Batch(val size: Int) {
        val results = ArrayList<ActionResult>()
    }

    private class Running(val entry: Entry, val name: String, val completion: Completion, val startedAt: Long)

    private val context = ActionContext(body, permissions, main, windowRecoverable, log)
    private val listeners = ArrayList<Listener>()
    private val queue = ArrayDeque<Entry>()
    private val batches = HashMap<Int, Batch>()
    private val emptyBatches = ArrayDeque<Int>()
    private var current: Running? = null
    private var nextBatchId = 1
    private var pumpScheduled = false
    private var pumping = false
    private var wasBusy = false

    var isClosed: Boolean = false
        private set

    private val pauseListener = object : BodyListener {
        override fun pausedChanged(paused: Boolean) {
            if (!paused) return
            val cancelled = cancelAll(Codes.CANCELLED_BY_PAUSE)
            if (cancelled > 0) log?.info("用户暂停：取消了 $cancelled 条尚未完成的动作")
        }
    }

    init {
        body.addListener(pauseListener)
    }

    fun addListener(listener: Listener) {
        listeners.add(listener)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    private inline fun each(action: (Listener) -> Unit) {
        for (listener in listeners.toList()) action(listener)
    }

    // ---- 状态 ----

    val isBusy: Boolean get() = current != null || queue.isNotEmpty()

    /** 正在执行和排队等待执行的动作数。提交时就被拒绝的动作不占位置。 */
    val pendingCount: Int get() = queue.count { it.preset == null } + (if (current != null) 1 else 0)

    val currentAction: String? get() = current?.name

    // ---- 提交与取消 ----

    /**
     * 提交一批动作，按顺序执行。立即返回批次编号，结果通过 [Listener] 给出。
     * 每一项可以是 [ActionRequest]，也可以是还没有校验的对象（例如模型输出解析后的内容）。
     */
    fun submit(items: List<Any?>): Int {
        val batchId = nextBatchId++
        batches[batchId] = Batch(items.size)

        val limit = permissions.limits.maxQueueLength
        val preset: Triple<Status, String, String>? = when {
            isClosed -> Triple(Status.DENIED, Codes.SHUTTING_DOWN, "程序正在退出，不再执行动作")
            body.isPaused -> Triple(Status.DENIED, Codes.PAUSED, "已暂停：暂停期间不执行动作")
            pendingCount + items.size > limit ->
                Triple(Status.DENIED, Codes.QUEUE_FULL, "排队的动作太多（上限 $limit 条），这一批没有执行")
            else -> null
        }

        // 空的一批（例如角色选择什么都不做）也要有「这一批结束了」的通知
        if (items.isEmpty()) emptyBatches.addLast(batchId)
        items.forEachIndexed { index, item -> queue.addLast(Entry(batchId, index, item, preset)) }
        wasBusy = true
        schedulePump()
        return batchId
    }

    /** 立即取消正在执行和排队等待的全部动作。返回被取消的动作数。 */
    fun cancelAll(code: String = Codes.CANCELLED_BY_USER): Int = cancel(code) { true }

    /** 立即取消某一批中尚未完成的动作。返回被取消的动作数。 */
    fun cancelBatch(batchId: Int, code: String = Codes.CANCELLED_BY_USER): Int =
        cancel(code) { it.batchId == batchId }

    /**
     * 取消某一批中排着队、还没开始的动作；正在执行的那一个让它做完（比如一句话打到一半）。
     * 返回被取消的动作数。
     */
    fun cancelQueuedInBatch(batchId: Int, code: String = Codes.CANCELLED_BY_USER): Int =
        cancel(code, includeRunning = false) { it.batchId == batchId }

    /** 程序退出时调用：取消全部动作，之后不再执行任何动作。可以重复调用。 */
    fun shutdown() {
        if (isClosed) return
        isClosed = true
        val cancelled = cancelAll(Codes.CANCELLED_BY_SHUTDOWN)
        if (cancelled > 0) log?.info("退出时取消了 $cancelled 条尚未完成的动作")
        context.detach()
        body.removeListener(pauseListener)
    }

    private fun cancel(code: String, includeRunning: Boolean = true, selector: (Entry) -> Boolean): Int {
        val message = CANCEL_MESSAGES[code] ?: "动作已被取消"
        val cancelled = ArrayList<Triple<Entry, String, Long?>>()

        val running = current
        if (includeRunning && running != null && selector(running.entry)) {
            current = null
            running.completion.cancel(log, running.name)
            cancelled.add(Triple(running.entry, running.name, running.startedAt))
        }

        val refused = ArrayList<Entry>()
        val kept = ArrayList<Entry>()
        for (entry in queue) {
            when {
                !selector(entry) -> kept.add(entry)
                entry.preset != null -> refused.add(entry) // 提交时就被拒绝的动作：照原样给出结果
                else -> cancelled.add(Triple(entry, itemName(entry.item), null))
            }
        }
        queue.clear()
        queue.addAll(kept)

        for ((entry, name, startedAt) in cancelled) {
            emitResult(entry, name, Status.CANCELLED, code, message, null, startedAt)
        }
        for (entry in refused) {
            val (status, refusedCode, refusedMessage) = entry.preset!!
            emitResult(entry, itemName(entry.item), status, refusedCode, refusedMessage, null, null)
        }
        if (cancelled.isNotEmpty() || refused.isNotEmpty()) schedulePump()
        return cancelled.size
    }

    // ---- 执行 ----

    private fun schedulePump() {
        if (pumpScheduled) return
        pumpScheduled = true
        main.post(::pump)
    }

    private fun pump() {
        pumpScheduled = false
        if (pumping) return
        pumping = true
        try {
            while (emptyBatches.isNotEmpty()) {
                val batchId = emptyBatches.removeFirst()
                batches.remove(batchId)
                each { it.batchFinished(batchId, emptyList()) }
            }
            var handled = 0
            while (current == null && queue.isNotEmpty()) {
                if (handled >= MAX_SYNC_ACTIONS_PER_PUMP) {
                    schedulePump()
                    return
                }
                start(queue.removeFirst())
                handled++
            }
        } finally {
            pumping = false
        }
        if (!isBusy && wasBusy) {
            wasBusy = false
            each { it.idle() }
        }
    }

    private fun start(entry: Entry) {
        var name = itemName(entry.item)

        entry.preset?.let { (status, code, message) ->
            emitResult(entry, name, status, code, message, null, null)
            return
        }

        // 1. 指令格式
        val request = try {
            toRequest(entry.item)
        } catch (error: InvalidRequest) {
            emitResult(entry, name, Status.INVALID, Codes.INVALID_FORMAT, "动作指令格式不对：${error.message}", null, null)
            return
        }
        name = request.action

        // 2. 注册表：只有注册过的动作才存在
        val spec = registry.get(name)
        if (spec == null) {
            emitResult(entry, name, Status.INVALID, Codes.UNKNOWN_ACTION, "没有名为 $name 的动作", null, null)
            return
        }

        // 3. 权限
        if (!permissions.isConfigured(name)) {
            emitResult(entry, name, Status.DENIED, Codes.PERMISSION_DENIED, "动作 $name 没有被允许", null, null)
            return
        }
        if (!permissions.isGranted(name)) {
            emitResult(entry, name, Status.DENIED, Codes.NOT_GRANTED, "$name 这项能力现在没有开放给你", null, null)
            return
        }

        // 4. 参数
        val run = try {
            spec.prepare(request.params)
        } catch (error: InvalidParams) {
            emitResult(entry, name, Status.INVALID, Codes.INVALID_PARAMS, "参数不合法：${error.message}", null, null)
            return
        }

        // 5. 频率
        if (!permissions.tryConsumeRate()) {
            val limit = permissions.limits.maxActionsPerMinute
            emitResult(entry, name, Status.DENIED, Codes.RATE_LIMITED, "动作太频繁（每分钟最多 $limit 条）", null, null)
            return
        }

        val completion = Completion(this)
        current = Running(entry, name, completion, main.nowMs())
        each { it.actionStarted(entry.batchId, entry.index, name) }
        if (completion.resolved) return // 接收方在收到「开始」通知时取消了它
        try {
            run(context, completion)
        } catch (error: ActionError) {
            completion.fail(error.code, error.message, error.status)
        } catch (error: Exception) { // 任何执行错误都只影响这一条动作
            log?.error("执行动作 $name 时出错", error)
            completion.cancel(log, name) // 让已经登记的收尾逻辑有机会运行
            if (current?.completion === completion) {
                completeRunning(Status.ERROR, Codes.HANDLER_ERROR, "执行动作时程序出错，详细原因已写入日志", null)
            }
        }
    }

    /** 由 [Completion] 调用。 */
    internal fun complete(completion: Completion, status: Status, code: String, message: String, data: Map<String, Any?>?) {
        val running = current
        if (running == null || running.completion !== completion) return // 这条动作已经被取消，迟到的结果不再生效
        completeRunning(status, code, message, data)
    }

    private fun completeRunning(status: Status, code: String, message: String, data: Map<String, Any?>?) {
        val running = current ?: return
        current = null
        emitResult(running.entry, running.name, status, code, message, data, running.startedAt)
        schedulePump()
    }

    private fun emitResult(
        entry: Entry,
        name: String,
        status: Status,
        code: String,
        message: String,
        data: Map<String, Any?>?,
        startedAt: Long?,
    ) {
        val duration = if (startedAt == null) 0L else maxOf(0L, main.nowMs() - startedAt)
        val result = ActionResult(entry.batchId, entry.index, name, status, code, message, data, duration)
        if (status == Status.OK) {
            log?.debug("动作 #${entry.batchId}.${entry.index} $name 完成")
        } else {
            val shown = name.ifEmpty { "（无名称）" }
            log?.info("动作 #${entry.batchId}.${entry.index} $shown 未执行或未完成：${status.wire} / $code $message")
        }

        val batch = batches[entry.batchId]
        batch?.results?.add(result)
        each { it.actionFinished(result) }
        if (batch != null && batch.results.size >= batch.size) {
            batches.remove(entry.batchId)
            val ordered = batch.results.sortedBy { it.index }
            each { it.batchFinished(entry.batchId, ordered) }
        }
    }

    companion object {
        /** 连续执行多少条「立即完成」的动作后让出一次主线程，保证界面不卡顿 */
        const val MAX_SYNC_ACTIONS_PER_PUMP = 20

        private val CANCEL_MESSAGES = mapOf(
            Codes.CANCELLED_BY_PAUSE to "用户暂停，动作已取消",
            Codes.CANCELLED_BY_SHUTDOWN to "程序退出，动作已取消",
            Codes.CANCELLED_BY_USER to "动作已被取消",
            Codes.CANCELLED_BY_NEW_EVENT to "等待期间收到了新的事件，等待和它之后的动作没有执行",
            Codes.CANCELLED_BY_USER_MESSAGE to "用户发来了消息，这一批里还没开始的动作没有执行",
        )
    }
}
