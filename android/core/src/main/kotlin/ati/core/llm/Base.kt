package ati.core.llm

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/*
 * 统一的模型后端接口（照电脑版的 llm/base 重写）。
 *
 * 所有后端都实现 LlmProvider。Agent 只依赖本接口，切换后端不需要改别的。
 *
 * generate 是同步调用，真实后端会有网络等待：不得在界面主线程里直接调用，
 * 要经过 ModelRunner 放到工作线程里。
 */

/** 失败的种类。决定要不要重试，以及给用户看什么提示。 */
enum class ErrorKind {
    /** 配置不对（缺少密钥、地址写错、选项不认识） */
    CONFIG,

    /** 密钥无效或没有权限 */
    AUTH,

    /** 连不上（断网、地址错误） */
    CONNECTION,

    /** 等待超时 */
    TIMEOUT,

    /** 服务端限流 */
    RATE_LIMIT,

    /** 账户余额不足或欠费 */
    BILLING,

    /** 服务端返回了其他错误 */
    HTTP,

    /** 服务端返回的内容看不懂 */
    INVALID_RESPONSE,

    /** 模型（或服务商的安全审核）拒绝回应这次请求 */
    REFUSED,

    /** 调用方取消了请求 */
    CANCELLED,
}

/** 模型后端创建或调用失败。[message] 里不得有密钥。 */
class LlmProviderError(
    message: String,
    val kind: ErrorKind = ErrorKind.CONFIG,
    /** 原样再试一次是否可能成功 */
    val retryable: Boolean = false,
    /** HTTP 状态码（如果有） */
    val status: Int? = null,
) : Exception(message)

/** 取消一次正在进行的模型请求。可以在任意线程调用 [cancel]。 */
class CancelToken {
    private val latch = CountDownLatch(1)
    private val lock = Any()
    private var callbacks: MutableList<() -> Unit>? = ArrayList()

    val cancelled: Boolean get() = latch.count == 0L

    fun cancel() {
        val pending: List<() -> Unit> = synchronized(lock) {
            val list = callbacks ?: return
            callbacks = null
            latch.countDown()
            list
        }
        for (callback in pending) {
            try {
                callback()
            } catch (_: Exception) {
                // 取消时的清理失败不应影响调用方
            }
        }
    }

    /** 登记取消时要做的事（例如关闭网络连接）。已经取消时立即执行。 */
    fun onCancel(callback: () -> Unit) {
        synchronized(lock) {
            val list = callbacks
            if (list != null) {
                list.add(callback)
                return
            }
        }
        callback()
    }

    /** 等一段时间，期间被取消就提前返回。返回是否已取消。 */
    fun wait(millis: Long): Boolean {
        try {
            latch.await(maxOf(0L, millis), TimeUnit.MILLISECONDS)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
        }
        return cancelled
    }

    fun raiseIfCancelled() {
        if (cancelled) throw LlmProviderError("请求已取消", kind = ErrorKind.CANCELLED)
    }
}

enum class Role(val wire: String) { SYSTEM("system"), USER("user"), ASSISTANT("assistant") }

/** 结构化输出的方式：让模型按规定的结构回话，各家支持的不一样。 */
enum class StructuredMode(val wire: String) {
    /** 把完整的结构交给服务端，由它保证 */
    JSON_SCHEMA("json_schema"),

    /** 只要求「回一个 JSON 对象」 */
    JSON_OBJECT("json_object"),

    /** 用工具调用的方式交结构 */
    TOOL("tool"),

    /** 接口上不作任何约束，只靠提示词里的输出协议 */
    NONE("none");

    companion object {
        fun of(wire: String): StructuredMode? = entries.firstOrNull { it.wire == wire }
    }
}

/** 消息里附带的一张图片（B1「看图」）。只有用户消息可以带图片。 */
class LlmImage(
    /** image/jpeg、image/png 等 */
    val mediaType: String,
    /** base64 编码的图片内容（不进日志） */
    val base64: String,
) {
    init {
        require(mediaType in IMAGE_TYPES) { "图片类型只能是 ${IMAGE_TYPES.joinToString("、")}" }
        require(base64.isNotEmpty()) { "图片是空的" }
    }

    override fun toString(): String = "LlmImage($mediaType, ${base64.length} 个字符)"

    companion object {
        val IMAGE_TYPES = setOf("image/jpeg", "image/png", "image/webp", "image/gif")
    }
}

data class LlmMessage(
    val role: Role,
    val content: String,
    /** 附带的图片（只有用户消息可以带）。不支持看图的服务会拒绝这种消息。 */
    val images: List<LlmImage> = emptyList(),
) {
    init {
        require(images.isEmpty() || role == Role.USER) { "只有用户消息可以带图片" }
    }
}

data class LlmRequest(
    val messages: List<LlmMessage>,
    /** 不填时使用后端配置中的值 */
    val temperature: Double? = null,
    val maxTokens: Int? = null,
    /** 要求模型返回符合这个 JSON Schema 的 JSON 对象。为空表示普通文字。 */
    val responseSchema: Map<String, Any?>? = null,
    /** 结构的名称（Tool Calling 和 json_schema 方式需要一个名字） */
    val schemaName: String = "decision",
    /** 只用于日志和测试后端的附加信息，不会发送给真实模型 */
    val trace: Map<String, String> = emptyMap(),
    /** 用户正在等这条回复。自主唤醒、看图和记忆整理不走快速回复。 */
    val userReply: Boolean = false,
) {
    init {
        require(messages.isNotEmpty()) { "messages 不能是空的" }
        require(temperature == null || temperature in 0.0..2.0) { "temperature 要在 0 到 2 之间" }
        require(maxTokens == null || maxTokens >= 1) { "maxTokens 至少是 1" }
    }
}

data class TokenUsage(
    val promptTokens: Int = 0,
    val completionTokens: Int = 0,
    /** 输入里命中服务商缓存的部分（已经算在 promptTokens 里） */
    val cachedTokens: Int = 0,
) {
    val totalTokens: Int get() = promptTokens + completionTokens
}

data class LlmResponse(
    val text: String,
    val provider: String,
    val model: String,
    val usage: TokenUsage? = null,
    /** 输出是否因为达到长度上限而被截断 */
    val truncated: Boolean = false,
    /** 这次实际使用的结构化输出方式（没有请求结构化输出时为空） */
    val structuredMode: StructuredMode? = null,
)

/** 模型后端的统一接口。 */
interface LlmProvider {
    /** 后端类型名 */
    val typeName: String

    val model: String

    /**
     * 发送一次请求并返回完整结果。失败时抛出 [LlmProviderError]。
     * [cancel] 被触发后应当尽快放弃并抛出 kind 为 CANCELLED 的错误。
     */
    fun generate(request: LlmRequest, cancel: CancelToken? = null): LlmResponse

    /**
     * 向服务端询问现在可以使用哪些模型，返回模型名称。失败时抛出 [LlmProviderError]。
     * 这一步不花模型的钱。返回的名称里可能有不适合对话的（例如向量模型、绘图模型）。
     */
    fun listModels(cancel: CancelToken? = null): List<String> =
        throw LlmProviderError("$typeName 后端不能获取模型列表", kind = ErrorKind.CONFIG)

    /** 该后端是否需要网络或外部服务。 */
    val requiresNetwork: Boolean get() = true

    /** 给日志和界面看的一句话说明。不得包含密钥。 */
    fun describe(): String = "$typeName / $model"
}

/** 请求的 trace 里这一项有值，表示这是「给她看」的那一次单独的看图（值是 "看图"）或摘录（值是 "摘录"）。 */
const val TRACE_LOOK = "look"
