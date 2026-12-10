package ati.core.agent

import ati.core.actions.ActionResult

/*
 * 近期对话记录：本次运行期间发生过的事件、模型的决定和动作的执行结果（照电脑版的 core/conversation 重写）。
 *
 * 只保存在内存里。它不属于任何一个模型后端，所以换后端不会丢对话。
 * 程序退出后不保留——跨越重启的长期记忆是以后的事（A5）。
 */

/** 内存中最多保留多少轮（给模型看的轮数另由配置限制） */
const val MAX_STORED_TURNS = 500

/** 一轮：一次事件，以及模型对它的决定和决定的执行结果。 */
class Turn(
    val number: Int,
    /** 事件类型 */
    val event: String,
    /** 用户发来的文字（连着发的几条合并成一轮）。不是用户消息的事件，这里是空的 */
    val texts: List<String>,
    /**
     * 程序写的事实说明（每条一句，见 describeEvent）：自己醒来的一轮，这里是「为什么醒」；
     * 用户消息的一轮，这里是在这之前发生的、还没来得及告诉她的事（比如用户挪了窗口）。
     */
    val details: List<String>,
    /** 这一轮开始的时间（墙上的钟，毫秒） */
    val atMs: Long,
) {
    /** 模型的决定。没有得到有效决定时为 null。 */
    var decision: ModelDecision? = null

    /** 每条动作的执行结果，与 decision.actions 一一对应 */
    var results: List<ActionResult> = emptyList()

    /** 没有得到有效决定的原因（给模型和日志看的一句话） */
    var failure: String? = null

    /** 做出这次决定的后端 */
    var provider: String = ""

    /** 这一轮一共向模型发了几次请求（包括重试和改正） */
    var attempts: Int = 0

    /** 这一轮各次请求合计的 token 用量（后端没有提供时为 0） */
    var promptTokens: Int = 0
    var completionTokens: Int = 0
    var cachedTokens: Int = 0

    /** 这一轮是否已经结束（动作执行完，或者已经确定失败） */
    var finished: Boolean = false
}

class Conversation(maxTurns: Int = MAX_STORED_TURNS, private val wallClockMs: () -> Long = System::currentTimeMillis) {
    private val stored = ArrayList<Turn>()
    private val maxTurns = maxOf(1, maxTurns)
    private var nextNumber = 1

    /** 开始新的一轮并记录下来。 */
    fun begin(event: String, texts: List<String> = emptyList(), details: List<String> = emptyList()): Turn {
        val turn = Turn(nextNumber++, event, texts.toList(), details.toList(), wallClockMs())
        stored.add(turn)
        while (stored.size > maxTurns) stored.removeAt(0)
        return turn
    }

    /** 这一轮作废了（她还没开口，用户又发来了消息，要合在一起重新想）：从记录里拿掉，不当作发生过。 */
    fun discard(turn: Turn) {
        stored.remove(turn)
    }

    val turns: List<Turn> get() = stored.toList()

    fun finishedTurns(): List<Turn> = stored.filter { it.finished }

    val size: Int get() = stored.size
}
