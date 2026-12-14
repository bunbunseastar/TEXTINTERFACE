package ati.core.agent

import ati.core.Cancellable
import ati.core.MainThread
import ati.core.actions.ActionExecutor
import ati.core.actions.ActionResult
import ati.core.actions.Codes
import ati.core.actions.buildObservation
import ati.core.body.Body
import ati.core.llm.CancelToken
import ati.core.llm.ErrorKind
import ati.core.llm.LlmMessage
import ati.core.llm.LlmProvider
import ati.core.llm.LlmProviderError
import ati.core.llm.LlmRequest
import ati.core.llm.LlmResponse
import ati.core.llm.ModelRunner
import ati.core.llm.Role
import ati.core.log.Logger
import java.time.ZoneId

/*
 * Agent：角色核心（照电脑版的 core/agent 重写）。收到事件 → 组装上下文 → 调用模型 → 校验 → 交给动作系统执行。
 *
 * 事件有两类：用户发来的文字（随时都会处理，优先于一切）；调度器的唤醒（到了时间、用户动了窗口，见 Scheduler.kt）。
 * Agent 自己不决定角色说什么、做什么：说什么、做哪些动作、要不要保持沉默，全部来自模型的输出。
 * Agent 只负责：
 *
 * - 把模型的输出解析成动作，格式不对时让模型改正（次数有限）；
 * - 把合法的动作交给动作执行器，由执行器做权限检查、数值限制和实际执行；
 * - 处理失败：超时、连接失败、无效输出、取消。重试有上限，不会无限重试；
 * - 保证同一时间只有一个模型请求、一批动作在进行；
 * - 用户连着发了几条：先等一小会儿，合在一起看、一起回；
 * - 用户暂停时立刻取消正在进行的模型请求，暂停期间不调用模型；
 * - 用户的消息优先：她自己醒来、还在想的时候用户发来了消息，就放下那一次先回用户；
 *   她自己醒来、正在做动作，还没开始的那些动作不再做（正在打的那句话让它打完）；
 * - 自己醒来的那几轮，每次向模型发请求之前都问一遍调度器「现在还能不能自己活动」；
 * - 她睡着的时候（见 emotion/Slumber.kt），用户的消息先由外面收着，醒来再一起交给她；
 * - 说了却没做：她的决定执行之前给 [Agent.reminder] 看一眼，它有事实要告诉她，就让她重新输出一次（一轮最多一次）；
 * - 限制每分钟调用模型的次数。
 *
 * 模型的原始输出和用户说的话都不进日志：日志里只有第几轮、几条消息、多少字、哪些动作。
 * 窗口里可能出现的程序提示（以 [ 开头）是程序说的话，不是角色的台词。
 *
 * 所有方法都在界面主线程里调用。
 */

enum class AgentState { IDLE, THINKING, ACTING }

/** 角色核心的几个数。默认值和电脑版一样。 */
data class AgentConfig(
    /** 一次事件中，模型调用失败或输出无效时最多再试几次。硬性上限 5，不允许无限重试。 */
    val maxRetries: Int = 2,
    /** 网络类失败后等多久再试（秒）。每多试一次，等待时间翻倍。 */
    val retryBackoffSeconds: Double = 1.5,
    /** 每分钟最多调用模型多少次（包括重试） */
    val maxModelCallsPerMinute: Int = 20,
    /**
     * 收到用户消息后先等这么久（秒）再开始想：这期间又发来的消息、用户还在打字，都会让她接着等，
     * 最后把连着发的几条合在一起看、一起回。0 表示收到就马上回。
     */
    val replyDelaySeconds: Double = 3.0,
    /** 从第一条消息算起最多等这么久（秒）：用户一直在打字也不再等下去 */
    val maxReplyDelaySeconds: Double = 60.0,
) {
    companion object {
        // 手机不为下一句固定等三秒。已经在等模型时，长时间以后的新话排到下一轮，不再无限打断。
        fun phone() = AgentConfig(replyDelaySeconds = 0.4, maxReplyDelaySeconds = 1.2)
    }

    init {
        require(maxRetries in 0..5) { "maxRetries 要在 0 到 5 之间" }
        require(retryBackoffSeconds in 0.0..60.0) { "retryBackoffSeconds 要在 0 到 60 之间" }
        require(maxModelCallsPerMinute in 1..600) { "maxModelCallsPerMinute 要在 1 到 600 之间" }
        require(replyDelaySeconds in 0.0..60.0) { "replyDelaySeconds 要在 0 到 60 之间" }
        require(maxReplyDelaySeconds in 0.0..600.0) { "maxReplyDelaySeconds 要在 0 到 600 之间" }
    }
}

class Agent(
    private val body: Body,
    provider: LlmProvider,
    private val runner: ModelRunner,
    private val log: Logger,
    private val executor: ActionExecutor,
    builder: ContextBuilder,
    private val main: MainThread,
    private val config: AgentConfig = AgentConfig(),
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    interface Listener {
        fun stateChanged(state: AgentState) {}

        /** 向模型发出了一次请求。 */
        fun requestSent(turn: Turn) {}

        /** 一轮结束了。 */
        fun turnFinished(turn: Turn) {}
    }

    private var provider: LlmProvider = provider
    private var builder: ContextBuilder = builder

    var conversation: Conversation = Conversation()
        private set

    var state: AgentState = AgentState.IDLE
        private set

    /** 自己醒来的一轮向模型发请求之前调用：返回不能调用的原因（可以时返回 null）。由调度器提供。 */
    var autonomyGate: (() -> String?)? = null

    /** 开始处理用户消息时调用：取走还没告诉角色的窗口事件。由调度器提供。 */
    var observations: (() -> List<Event>)? = null

    /** 收到用户消息时先问一下：返回 true 表示她睡着了、这条已经由外面收着，醒来再看。 */
    var sleepGate: ((String) -> Boolean)? = null

    /**
     * 她的决定执行之前给它看一眼（决定里的动作）；它返回一段事实（例如「你说要去睡了，动作里却没有 go_to_sleep」）
     * 就把这段事实告诉她、让她重新输出一次；返回 null 就照常执行。一轮最多一次。
     */
    var reminder: ((List<Any?>) -> String?)? = null

    /** 她收到了一条用户消息（睡着时收着的那些，醒来交给她时才算）。情绪服务用它知道「有人来找她了」。 */
    var userInput: (() -> Unit)? = null

    /** 仅查询本轮同步状态；网络收发始终由联通服务在后台进行。 */
    var waitingForDesktop: () -> Boolean = { false }

    /** 用户拿了一样东西给她看（没附话的那种；附了话的算一条用户消息）。没设时用 [userInput]。 */
    var userShowed: (() -> Unit)? = null

    /** 这一轮提醒过没有；提醒之前的那次决定（重新输出没成时用它） */
    private var reminded = false
    private var beforeReminder: Pair<ModelDecision, LlmResponse>? = null

    private val listeners = ArrayList<Listener>()
    private var closed = false

    /** 调度器交来、还没开始处理的唤醒事件 */
    private val pendingEvents = ArrayList<Event>()

    /** 没能单独告诉角色的窗口事件，下一轮一并告诉它 */
    private val carry = ArrayList<Event>()

    /** 正在回的这一轮用户消息里一并告诉她的那些事（这一轮作废重来时要放回去） */
    private var turnObserved: List<Event> = emptyList()

    /** 自己醒来的那几轮失败时已经提示过用户的错误种类（同一种不反复提示，成功一次后重新计） */
    private val autonomousErrorsShown = HashSet<String>()

    /** 已经收到、还没有开始处理的用户消息 */
    private val pending = ArrayList<String>()

    /** 这一批还没处理的用户消息里，第一条是什么时候收到的 */
    private var firstPendingAt: Long? = null

    /** 正在回的这几条用户消息里，第一条是什么时候收到的。重新想的时候用 */
    private var turnFirstAt: Long? = null

    private var turn: Turn? = null

    /** 正在进行的这一轮（没有时为 null）。记忆用它确定「这条记忆来自哪一次事件」。 */
    val currentTurn: Turn? get() = turn

    /** 本轮最初的请求，以及当前（可能带有改正说明的）请求 */
    private var baseRequest: LlmRequest? = null
    private var currentRequest: LlmRequest? = null

    /** 正在等的那一次请求：编号（0 表示没有在等）和取消它的把手 */
    private var awaiting = 0
    private var requestSerial = 0
    private var inFlight: CancelToken? = null

    /** 本轮已经调用了几次模型 */
    private var attempts = 0
    private var batchId: Int? = null

    /** 正在执行的动作：(批次, 序号, 名称) */
    private var runningAction: Triple<Int, Int, String>? = null
    private val callTimes = ArrayDeque<Long>()

    private var retryTimer: Cancellable? = null
    private var replyTimer: Cancellable? = null
    private var replyDueAt = 0L

    private val actions = object : ActionExecutor.Listener {
        override fun actionStarted(batchId: Int, index: Int, action: String) {
            runningAction = Triple(batchId, index, action)
            if (pending.isNotEmpty() && batchId == this@Agent.batchId && action == WAIT) {
                main.post { interruptWait() }
            }
        }

        override fun actionFinished(result: ActionResult) {
            val running = runningAction
            // 同一批里排队的动作被取消时也会来这里，所以要核对序号
            if (running != null && running.first == result.batchId && running.second == result.index) {
                runningAction = null
            }
        }

        override fun batchFinished(batchId: Int, results: List<ActionResult>) = onBatchFinished(batchId, results)
    }

    init {
        executor.addListener(actions)
    }

    // ---- 对外 ----

    fun addListener(listener: Listener) {
        listeners.add(listener)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    val isBusy: Boolean get() = state != AgentState.IDLE

    /** 已经收下、还没开始回的用户消息有几条。 */
    val waitingCount: Int get() = pending.size

    /** 收到了用户消息，正在等用户接着发完再回。 */
    val waitingForMore: Boolean get() = pending.isNotEmpty() && replyTimer != null

    /** 一轮中最多调用模型的次数：第一次加上允许的重试次数。 */
    val maxAttempts: Int get() = 1 + config.maxRetries

    val currentProvider: LlmProvider get() = provider

    /** 换一个模型后端。正在等的那一次请求不受影响，下一次请求开始用新的。对话不会丢。 */
    fun setProvider(next: LlmProvider) {
        provider = next
        log.info("模型后端换成了：${next.describe()}")
    }

    /**
     * 换了人设（或者提示词）。正在进行的那一轮作废，排着的消息丢掉，对话从头开始：
     * 之前的话是对另一个角色说的，不能算在新的角色头上。
     */
    fun setPersona(next: ContextBuilder) {
        retryTimer?.cancel()
        retryTimer = null
        stopReplyTimer()
        cancelRequest()
        val batch = batchId
        abandonTurn()
        if (batch != null) executor.cancelBatch(batch, Codes.CANCELLED_BY_USER)
        pending.clear()
        pendingEvents.clear()
        carry.clear()
        turnObserved = emptyList()
        autonomousErrorsShown.clear()
        firstPendingAt = null
        builder = next
        conversation = Conversation()
        setState(AgentState.IDLE)
    }

    fun onUserMessage(text: String) {
        if (closed) return
        if (sleepGate?.invoke(text) == true) return // 她睡着了：消息先收着，醒来再看
        acceptUserMessage(text)
    }

    /** 她睡着时收着的几条用户消息，醒来一起交给她：当作连着发来的几条，一轮里回。 */
    fun handleHeldMessages(texts: List<String>) {
        if (closed) return
        for (text in texts) acceptUserMessage(text)
    }

    /** 现在睡着没有。由睡觉的服务提供（用户给她看东西时，睡着了就先收着）。 */
    var asleep: (() -> Boolean)? = null

    /**
     * 用户给她看了一样东西（B1）：[event] 里是单独一次看图或摘录得出的描述。
     * 附了话：当作一条用户消息，这件事一并告诉她。没附话：也算用户来找她，马上处理（不受免打扰、自主次数的限制）。
     * 她睡着时先收着，醒来一并告诉她；暂停时也先收着。
     * 摄像头隔一阵看的一眼（B2，[EVENT_CAMERA_GLANCE]）也走这里（那边没有附的话）。
     */
    fun onUserShowed(event: Event, note: String) {
        if (closed) return
        if (note.isNotBlank()) {
            keep(listOf(event))
            onUserMessage(note)
            return
        }
        if (asleep?.invoke() == true || body.isPaused) {
            log.info("${if (body.isPaused) "暂停中" else "她睡着了"}：给她看的东西先收着，之后一并告诉她")
            keep(listOf(event))
            return
        }
        // 摄像头隔一阵看的一眼不算「用户又来找她了一次」：不然开着摄像头，情绪那边每分钟都以为有人来找她
        if (event.type == EVENT_USER_SHOWED) {
            try {
                (userShowed ?: userInput)?.invoke()
            } catch (error: Exception) {
                log.error("把「用户来找她了」告诉别处时出错", error)
            }
        }
        pendingEvents.add(event)
        if (state == AgentState.IDLE) beginTurn()
        else if (isAutonomous(turn) && state == AgentState.THINKING) yieldToUser()
    }

    /** 把一件事留到下一轮一并告诉她（例如她刚睡醒，马上要处理睡着时收着的用户消息）。 */
    fun carry(event: Event) {
        if (!closed) keep(listOf(event))
    }

    private fun acceptUserMessage(text: String) {
        if (pending.size >= MAX_WAITING) {
            log.warning("排着队的消息太多（${pending.size} 条），这一条没有收")
            body.showNotice(TOO_MANY_NOTICE)
            return
        }
        try {
            userInput?.invoke()
        } catch (error: Exception) {
            log.error("把「收到用户消息」告诉别处时出错", error)
        }
        // 暂停意味着停止一切活动：这一条先放着，继续以后再回
        if (!body.isPaused && state == AgentState.THINKING) {
            if (isAutonomous(turn)) yieldToUser() else if (canRethink()) rethinkWithNewMessage()
        }
        pending.add(text)
        if (firstPendingAt == null) firstPendingAt = main.nowMs()
        if (body.isPaused) {
            log.debug("暂停中收到用户消息（${text.length} 个字符），先放着")
            return
        }
        val wait = replyWaitMs()
        startReplyTimer(wait)
        log.debug("收到用户消息（${text.length} 个字符），当前状态 $state，$wait 毫秒后开始回")
        when (state) {
            AgentState.IDLE -> beginTurn()
            AgentState.ACTING -> {
                val batch = batchId
                if (isAutonomous(turn) && batch != null) {
                    // 用户消息优先：自主活动中还没开始的动作不再执行，正在输出的那一段让它说完
                    val cancelled = executor.cancelQueuedInBatch(batch, Codes.CANCELLED_BY_USER_MESSAGE)
                    if (cancelled > 0) log.info("收到用户消息：自主活动中还没开始的 $cancelled 个动作不再执行")
                }
                interruptWait()
            }
            AgentState.THINKING -> {}
        }
    }

    /** 调度器唤醒角色。暂停中、或者正在处理别的事件时不另外唤醒。 */
    fun wake(events: List<Event>) {
        if (closed || events.isEmpty()) return
        if (body.isPaused || state != AgentState.IDLE) {
            // 窗口事件留到下一轮一并告诉角色；定时唤醒不需要补上——这一轮结束后调度器会重新安排下一次
            log.info("${if (body.isPaused) "暂停中" else "正在处理别的事件"}，这次自主唤醒不单独处理")
            keep(events)
            return
        }
        pendingEvents.addAll(events)
        beginTurn()
    }

    private fun isAutonomous(turn: Turn?): Boolean = turn != null && turn.event !in USER_TURN_EVENTS

    /** 把周围发生的事留到下一轮一并告诉她（太多就丢掉最早的）。 */
    private fun keep(events: List<Event>) {
        carry.addAll(events.filter { it.type in OBSERVED_EVENTS })
        while (carry.size > MAX_CARRIED_EVENTS) carry.removeAt(0)
    }

    /** 自己醒来、还在等模型回应的时候收到了用户消息：放下这次唤醒，先处理用户消息。 */
    private fun yieldToUser() {
        retryTimer?.cancel()
        retryTimer = null
        cancelRequest()
        log.info("收到用户消息：放弃正在进行的自主唤醒")
        failTurn(FAILURE_YIELDED, null)
    }

    /** 用户还在输入框里打字：再等一会儿，等这几条都发完（从第一条算起不超过上限）。 */
    fun onUserTyping() {
        if (closed || !waitingForMore) return
        val wait = replyWaitMs()
        if (main.nowMs() + wait > replyDueAt) startReplyTimer(wait)
        if (replyTimer == null) beginTurn()
    }

    /** 暂停状态变了。暂停：放下正在等的模型回应；继续：接着回放着的消息。 */
    fun onPausedChanged() {
        if (closed) return
        if (!body.isPaused) {
            if (pending.isNotEmpty()) {
                stopReplyTimer()
                beginTurn()
            }
            return
        }
        retryTimer?.cancel()
        retryTimer = null
        stopReplyTimer()
        val current = turn
        if (state == AgentState.THINKING && current != null) {
            cancelRequest()
            if (isAutonomous(current)) {
                log.info("用户暂停：第 ${current.number} 轮（自己醒来的）放下了正在等的模型回应")
                failTurn(FAILURE_PAUSED, null)
            } else {
                log.info("用户暂停：第 ${current.number} 轮放下了正在等的模型回应，这几条消息等继续以后再回")
                putBack(current)
                setState(AgentState.IDLE)
            }
        }
        keep(pendingEvents)
        pendingEvents.clear()
    }

    /** 收摊：取消正在进行的调用，丢掉排着的消息。之后什么都不再做。 */
    fun close() {
        if (closed) return
        closed = true
        executor.removeListener(actions)
        retryTimer?.cancel()
        retryTimer = null
        stopReplyTimer()
        cancelRequest()
        pending.clear()
        pendingEvents.clear()
        carry.clear()
    }

    // ---- 等用户发完 ----

    /** 收到用户消息后还要再等多久（毫秒）才开始想。0 表示不用等。 */
    private fun replyWaitMs(): Long {
        val first = firstPendingAt ?: return 0
        if (config.replyDelaySeconds <= 0.0) return 0
        val left = config.maxReplyDelaySeconds - (main.nowMs() - first) / 1000.0
        return maxOf(0L, (minOf(config.replyDelaySeconds, left) * 1000).toLong())
    }

    private fun startReplyTimer(waitMs: Long) {
        stopReplyTimer()
        if (waitMs <= 0) return
        replyDueAt = main.nowMs() + waitMs
        replyTimer = main.postDelayed(waitMs) {
            replyTimer = null
            beginTurn()
        }
    }

    private fun stopReplyTimer() {
        replyTimer?.cancel()
        replyTimer = null
    }

    /**
     * 她在想怎么回用户、还没开口，用户又发来了一条：能不能放下这次，合在一起重新想。
     * 从第一条消息算起超过 maxReplyDelaySeconds 就不再重来（不能一直重来、一直调用模型）。
     */
    private fun canRethink(): Boolean {
        val first = turnFirstAt ?: return false
        if (turn == null || config.replyDelaySeconds <= 0.0) return false
        return (main.nowMs() - first) / 1000.0 < config.maxReplyDelaySeconds
    }

    private fun rethinkWithNewMessage() {
        val current = turn ?: return
        retryTimer?.cancel()
        retryTimer = null
        cancelRequest()
        log.info("第 ${current.number} 轮：她还没开口，用户又发来了消息：放下这次的请求，等用户发完合在一起重新想")
        putBack(current)
        setState(AgentState.IDLE)
    }

    /** 这一轮作废：用户的那几条放回最前面，当作还没开始回。 */
    private fun putBack(current: Turn) {
        conversation.discard(current)
        pending.addAll(0, current.texts)
        carry.addAll(0, turnObserved)
        firstPendingAt = turnFirstAt ?: main.nowMs()
        abandonTurn()
    }

    private fun abandonTurn() {
        turn = null
        reminded = false
        beforeReminder = null
        turnObserved = emptyList()
        baseRequest = null
        currentRequest = null
        batchId = null
        runningAction = null
    }

    // ---- 一轮的开始与结束 ----

    private fun setState(next: AgentState) {
        if (next == state) return
        state = next
        for (listener in listeners.toList()) listener.stateChanged(next)
    }

    private fun beginTurn() {
        if (closed || state != AgentState.IDLE) return
        if (pending.isEmpty() && pendingEvents.isEmpty()) return
        // 用户可能还要接着发：等完再一起回（自主唤醒也先等着，到时候一并处理）
        if (pending.isNotEmpty() && replyTimer != null) return
        if (body.isPaused) {
            // 暂停期间不调用模型，消息先放着
            keep(pendingEvents)
            pendingEvents.clear()
            return
        }

        // 先用合并短消息的时间同步。慢网络至多等到首条输入后 1 秒，不延长连发上限。
        if (pending.isNotEmpty() && waitingForDesktop()) {
            val elapsed = main.nowMs() - checkNotNull(firstPendingAt)
            val left = minOf(1000L, (config.maxReplyDelaySeconds * 1000).toLong()) - elapsed
            if (left > 0) {
                startReplyTimer(minOf(left, 40L))
                return
            }
        }
        val history = conversation.finishedTurns()
        val current: Turn
        if (pending.isNotEmpty()) {
            val texts = pending.toList()
            pending.clear()
            turnFirstAt = firstPendingAt
            firstPendingAt = null
            val observed = takeObserved()
            val dropped = pendingEvents.filter { it.type !in OBSERVED_EVENTS }.map { it.type }
            if (dropped.isNotEmpty()) log.info("先处理用户消息，排队中的自主唤醒不再单独处理：${dropped.joinToString("、")}")
            pendingEvents.clear()
            current = conversation.begin(EVENT_USER_MESSAGE, texts, observed.map { describeEvent(it, zone()) })
            turnObserved = observed
        } else {
            val events = (carry + pendingEvents).sortedBy { it.atMs }
            pendingEvents.clear()
            carry.clear()
            val byUser = events.any { it.type in SHOWN_EVENTS }
            val reason = if (byUser) null else autonomyGate?.invoke()
            if (reason != null) {
                log.info("不处理自主唤醒：$reason")
                keep(events)
                return
            }
            turnFirstAt = null
            current = conversation.begin(primaryType(events), emptyList(), events.map { describeEvent(it, zone()) })
        }
        turn = current
        attempts = 0
        batchId = null
        reminded = false
        beforeReminder = null
        setState(AgentState.THINKING)
        val started = main.nowMs()
        val request = try {
            builder.build(current, history, buildObservation(body, executor.permissions))
        } catch (error: Exception) {
            log.error("第 ${current.number} 轮：组装给模型的内容时出错", error)
            failTurn(FAILURE_MODEL_ERROR, noticeFor(current, "build", MODEL_ERROR_NOTICE))
            return
        }
        if (current.event == EVENT_USER_MESSAGE) {
            log.info("第 ${current.number} 轮：收消息到开始准备 ${started - (turnFirstAt ?: started)} 毫秒，准备对话 ${main.nowMs() - started} 毫秒")
        }
        baseRequest = request
        send(request)
    }

    /** 这一轮用户消息里要一并告诉她的事：之前没来得及说的、调度器攒着的、排着队的。按时间先后。 */
    private fun takeObserved(): List<Event> {
        val events = ArrayList<Event>(carry)
        carry.clear()
        observations?.invoke()?.let { events.addAll(it) }
        events.addAll(pendingEvents.filter { it.type in OBSERVED_EVENTS })
        return events.sortedBy { it.atMs }
    }

    private fun finishTurn() {
        val current = turn ?: return
        current.finished = true
        abandonTurn()
        awaiting = 0
        inFlight = null
        retryTimer?.cancel()
        retryTimer = null
        setState(AgentState.IDLE)
        for (listener in listeners.toList()) listener.turnFinished(current)
        // 等这一轮的收尾全部完成之后再开始下一轮
        if ((pending.isNotEmpty() || pendingEvents.isNotEmpty()) && !closed) main.post { beginTurn() }
    }

    private fun failTurn(reason: String, notice: String?) {
        val current = turn ?: return
        current.failure = reason
        log.warning("第 ${current.number} 轮没有得到有效的决定：$reason")
        if (notice != null) body.showNotice(notice)
        finishTurn()
    }

    // ---- 调用模型 ----

    private fun consumeCallBudget(): Boolean {
        val now = main.nowMs()
        while (callTimes.isNotEmpty() && now - callTimes.first() >= CALL_WINDOW_MS) callTimes.removeFirst()
        if (callTimes.size >= config.maxModelCallsPerMinute) return false
        callTimes.addLast(now)
        return true
    }

    private fun cancelRequest() {
        awaiting = 0
        inFlight?.cancel()
        inFlight = null
    }

    private fun send(request: LlmRequest) {
        val current = turn ?: return
        if (closed) return
        val autonomous = isAutonomous(current)
        if (autonomous) {
            // 她想到一半，用户暂停了、开了免打扰、次数用完了：不再往下调用
            val reason = autonomyGate?.invoke()
            if (reason != null) {
                if (useBeforeReminder(current, "不能再调用（$reason）")) return
                failTurn("$FAILURE_AUTONOMY_BLOCKED：$reason", null)
                return
            }
        }
        if (!consumeCallBudget()) {
            if (useBeforeReminder(current, "调用次数用完了")) return
            // 自己醒来时撞上频率限制，不用拿「请稍等再发送」去打扰用户
            failTurn(FAILURE_CALL_LIMIT, if (autonomous) null else CALL_LIMIT_NOTICE)
            return
        }
        attempts++
        current.attempts++
        currentRequest = request
        val serial = ++requestSerial
        awaiting = serial
        log.info(
            "第 ${current.number} 轮（${current.event}）：向模型后端 ${provider.describe()} 发出请求" +
                "（第 $attempts/$maxAttempts 次，${request.messages.size} 条消息，${request.messages.sumOf { it.content.length }} 个字符）"
        )
        for (listener in listeners.toList()) listener.requestSent(current)
        val submittedAt = main.nowMs()
        val token = runner.submit(
            provider,
            request,
            onResult = { response ->
                if (awaiting == serial) {
                    awaiting = 0
                    inFlight = null
                    log.info("第 ${current.number} 轮：等模型返回 ${main.nowMs() - submittedAt} 毫秒")
                    onResponse(response)
                }
            },
            onError = { error ->
                if (awaiting == serial) {
                    awaiting = 0
                    inFlight = null
                    onFailure(error)
                }
            },
        )
        if (awaiting == serial) inFlight = token
    }

    private fun resend() {
        val request = currentRequest ?: return
        if (state == AgentState.THINKING && awaiting == 0 && !body.isPaused) send(request)
    }

    private fun onResponse(response: LlmResponse) {
        val current = turn ?: return
        response.usage?.let { usage ->
            current.promptTokens += usage.promptTokens
            current.completionTokens += usage.completionTokens
            current.cachedTokens += usage.cachedTokens
        }

        var decision: ModelDecision? = null
        val problems = ArrayList<String>()
        try {
            val parsed = parseModelOutput(response.text, builder.maxActionsPerDecision)
            decision = parsed
            problems.addAll(validateActions(executor.registry, parsed.actions))
        } catch (error: ModelOutputError) {
            problems.add(error.message ?: "输出不符合协议")
        }
        if (problems.isNotEmpty() && response.truncated) problems.add(TRUNCATED_HINT)

        val accepted = decision
        if ((problems.isNotEmpty() || accepted == null) && useBeforeReminder(current, "输出无法执行")) return
        if (problems.isNotEmpty() || accepted == null) {
            // 问题说明里是「第几个动作、哪个参数不对」（会带上动作名），不带模型写的话
            log.warning("第 ${current.number} 轮：模型的输出无法执行（${response.text.length} 个字符）：${problems.joinToString("；")}")
            if (attempts < maxAttempts) {
                send(correctionRequest(response.text, problems))
            } else {
                failTurn(FAILURE_INVALID_OUTPUT, noticeFor(current, "invalid", INVALID_OUTPUT_NOTICE))
            }
            return
        }
        beforeReminder = null
        if (remind(current, accepted, response)) return // 把事实告诉她了，等她重新输出
        accept(current, accepted, response)
    }

    /** 说了却没做：有要告诉她的事实，就附在这次输出后面让她重新输出一次。返回 true 表示已经发出去了。 */
    private fun remind(current: Turn, decision: ModelDecision, response: LlmResponse): Boolean {
        val check = reminder ?: return false
        if (reminded) return false
        val note = try {
            check(decision.actions)
        } catch (error: Exception) {
            log.error("第 ${current.number} 轮：检查她是不是说了却没做时出错", error)
            null
        }
        if (note.isNullOrEmpty()) return false
        val base = baseRequest ?: return false
        reminded = true
        beforeReminder = decision to response
        log.info("第 ${current.number} 轮：她说了却没做，把这件事告诉她，让她重新输出一次")
        val messages = ArrayList(base.messages)
        messages.add(LlmMessage(Role.ASSISTANT, response.text.trim().take(MAX_ECHOED_OUTPUT_CHARS)))
        messages.add(LlmMessage(Role.USER, note))
        send(base.copy(messages = messages))
        return true
    }

    /** 让她重新输出的那次发不出去或没成：用原来那次。没有在等重新输出就返回 false。 */
    private fun useBeforeReminder(current: Turn, why: String): Boolean {
        val (decision, response) = beforeReminder ?: return false
        beforeReminder = null
        log.warning("第 ${current.number} 轮：让她重新输出的那次没成（$why），用原来那次")
        accept(current, decision, response)
        return true
    }

    private fun accept(current: Turn, decision: ModelDecision, response: LlmResponse) {
        current.decision = decision
        current.provider = "${response.provider}/${response.model}"
        autonomousErrorsShown.clear()
        val names = if (decision.actions.isEmpty()) "（保持沉默）" else "：" + decision.actions.joinToString("、") { actionName(it) }
        log.info(
            "第 ${current.number} 轮：模型决定执行 ${decision.actions.size} 个动作$names" +
                "（输入 ${current.promptTokens} / 输出 ${current.completionTokens} tokens，输入里缓存命中 ${current.cachedTokens}）"
        )
        if (decision.isSilent) {
            finishTurn()
            return
        }
        setState(AgentState.ACTING)
        batchId = executor.submit(decision.actions)
    }

    /** 在本轮最初的请求后面附上「上次输出哪里不对」，让模型改正。 */
    private fun correctionRequest(rawOutput: String, problems: List<String>): LlmRequest {
        val base = baseRequest ?: error("没有可以改正的请求")
        val correction = CORRECTION_TEXT.replace("{problems}", problems.joinToString("\n") { "- $it" })
        val messages = ArrayList(base.messages)
        val echoed = rawOutput.trim().take(MAX_ECHOED_OUTPUT_CHARS)
        if (echoed.isNotEmpty()) {
            messages.add(LlmMessage(Role.ASSISTANT, echoed))
            messages.add(LlmMessage(Role.USER, correction))
        } else {
            val last = messages.last()
            messages[messages.size - 1] = LlmMessage(last.role, "${last.content}\n\n$correction")
        }
        return base.copy(messages = messages)
    }

    private fun onFailure(error: LlmProviderError) {
        val current = turn ?: return
        if (useBeforeReminder(current, "请求失败（${error.kind}）")) return
        val willRetry = error.retryable && attempts < maxAttempts
        log.warning("第 ${current.number} 轮：模型请求失败（第 $attempts/$maxAttempts 次，${error.kind}）：${error.message}")
        if (willRetry) {
            var delay = config.retryBackoffSeconds
            repeat(attempts - 1) { delay *= 2 }
            retryTimer?.cancel()
            retryTimer = main.postDelayed((delay * 1000).toLong()) {
                retryTimer = null
                resend()
            }
            return
        }
        failTurn(FAILURE_MODEL_ERROR, noticeFor(current, error.kind.name, errorNotice(error)))
    }

    /** 自己醒来的那几轮失败时，同一种错误只提示一次，避免每隔几分钟在窗口里出现一条同样的提示。 */
    private fun noticeFor(current: Turn, kind: String, notice: String): String? {
        if (!isAutonomous(current)) return notice
        if (!autonomousErrorsShown.add(kind)) return null
        return notice + AUTONOMOUS_NOTICE_SUFFIX
    }

    // ---- 动作执行 ----

    /**
     * 用户发来新消息时，如果角色正在「等待」，就结束等待（等待不应该让用户的消息被搁置）。
     * 正在输出的文字不会被打断，只有 wait 和排在它后面的动作会被取消，并且会如实告诉模型这些动作没有执行。
     */
    private fun interruptWait() {
        val batch = batchId ?: return
        val running = runningAction ?: return
        if (state == AgentState.ACTING && pending.isNotEmpty() && running.first == batch && running.third == WAIT) {
            log.info("等待期间收到用户消息：结束等待，取消这一批中尚未执行的动作")
            executor.cancelBatch(batch, Codes.CANCELLED_BY_NEW_EVENT)
        }
    }

    private fun onBatchFinished(finishedBatch: Int, results: List<ActionResult>) {
        val current = turn ?: return
        if (finishedBatch != batchId) return
        current.results = results.toList()
        if (!closed) {
            for (result in results) {
                if (!result.ok && result.code !in SILENT_CODES) body.showNotice("$NOT_DONE_PREFIX${result.message}")
            }
        }
        val failed = results.count { !it.ok }
        log.info("第 ${current.number} 轮：${results.size} 个动作执行结束，其中 $failed 个没有成功")
        finishTurn()
    }

    companion object {
        /** 最多排多少条还没处理的消息。 */
        const val MAX_WAITING = 20

        /** 最多留多少件「还没来得及告诉她的事」 */
        const val MAX_CARRIED_EVENTS = 40

        /** 统计模型调用频率的时间窗口（毫秒） */
        const val CALL_WINDOW_MS = 60_000L

        /** 让模型改正时，最多把它上一次输出的多少个字符还给它看 */
        const val MAX_ECHOED_OUTPUT_CHARS = 4000

        /** 失败提示里最多带多少个字的具体原因 */
        const val MAX_NOTICE_DETAIL_CHARS = 200

        private const val WAIT = "wait"

        // ---- 程序提示（程序说的话，不是角色台词） ----
        const val NOT_DONE_PREFIX = "[未执行] "
        const val MODEL_ERROR_NOTICE = "[错误] 模型后端调用失败。"
        const val INVALID_OUTPUT_NOTICE = "[错误] 模型返回的内容不符合动作协议，这次没有执行任何动作。详细原因已写入日志。"
        const val CALL_LIMIT_NOTICE = "[未执行] 模型调用太频繁，请稍等一会儿再发送。"
        const val TOO_MANY_NOTICE = "[提示] 排着队的消息太多了，这一条没有收下。等前面的回完再发。"
        const val AUTONOMOUS_NOTICE_SUFFIX = "（她自己醒来时发生的。之后同样的错误只记入日志。）"

        /** 调用失败时给用户看的提示，按失败的种类分（和电脑版一样的话）。 */
        private val ERROR_NOTICES = mapOf(
            ErrorKind.CONNECTION to "[错误] 连接不上模型后端。",
            ErrorKind.TIMEOUT to "[错误] 模型后端没有在规定时间内回应。",
            ErrorKind.AUTH to "[错误] 模型后端拒绝了密钥，请检查密钥是否正确。",
            ErrorKind.RATE_LIMIT to "[错误] 模型后端提示请求太频繁或额度不足。",
            ErrorKind.BILLING to "[错误] 模型后端提示账户余额不足或欠费。",
            ErrorKind.REFUSED to "[错误] 模型拒绝回应这次请求，没有返回内容。",
            ErrorKind.CONFIG to "[错误] 模型后端的配置不正确。",
        )

        /**
         * 手机上不方便翻日志，所以把具体原因（后端给的那句错误说明，已经去掉密钥、限了长度）接在提示后面。
         * 它是程序和服务商说的话，不是模型写的内容。
         */
        fun errorNotice(error: LlmProviderError): String {
            val notice = ERROR_NOTICES[error.kind] ?: MODEL_ERROR_NOTICE
            val detail = (error.message ?: "").replace(Regex("\\s+"), " ").trim().take(MAX_NOTICE_DETAIL_CHARS)
            return if (detail.isEmpty()) notice else "$notice（$detail）"
        }

        // ---- 写进对话记录、之后会告诉模型的原因（不含技术细节） ----
        const val FAILURE_MODEL_ERROR = "模型后端调用失败"
        const val FAILURE_INVALID_OUTPUT = "模型的输出不符合动作协议"
        const val FAILURE_CALL_LIMIT = "模型调用过于频繁"
        const val FAILURE_PAUSED = "用户暂停了程序"
        const val FAILURE_YIELDED = "用户发来了消息，这次自主唤醒让给了用户的消息"
        const val FAILURE_AUTONOMY_BLOCKED = "自主活动受到限制"

        private const val CORRECTION_TEXT =
            "程序说明：你上一次的输出无法执行，没有任何动作被执行。原因：\n{problems}\n请重新返回一个符合动作协议的 JSON 对象。"
        private const val TRUNCATED_HINT = "输出因为达到长度上限被截断了，请缩短内容"

        /** 这些结果不需要用「未执行」提示打扰用户 */
        private val SILENT_CODES = setOf(
            Codes.CANCELLED_BY_SHUTDOWN,
            Codes.SHUTTING_DOWN,
            Codes.CANCELLED_BY_PAUSE,
            Codes.CANCELLED_BY_NEW_EVENT,
            Codes.CANCELLED_BY_USER_MESSAGE,
            Codes.CANCELLED_BY_USER,
            Codes.PAUSED,
        )

        private fun actionName(item: Any?): String = ((item as? Map<*, *>)?.get("action") as? String) ?: "?"
    }
}
