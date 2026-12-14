package ati.core.llm

import ati.core.json.Json
import ati.core.log.Logger

/*
 * API Provider：连接在线模型服务（照电脑版的 llm/api_provider 和 llm/http_provider 重写）。
 *
 * 用的是「OpenAI 兼容」的 /chat/completions 接口。国内外大多数模型服务都提供这种接口
 * （DeepSeek、Gemini、Kimi、智谱、硅基流动、OpenRouter、OpenAI……），所以换一家只是换地址、模型名和密钥。
 *
 * 各家在细节上不完全一样，这里处理了已知的几种差异：
 * - 有的服务在 HTTP 200 的应答里报错（OpenRouter）：应答里只有 error，或者 choices[0] 带着 error。
 * - 带思考功能的模型会把思考过程放在 reasoning_content / reasoning 里：程序不读它们，也不会显示。
 * - 模型偶尔返回空白内容：当作一次可以重试的失败，而不是当作「沉默」。
 * - 有的服务已经把 max_tokens 改名为 max_completion_tokens：用 maxTokensField 选。
 *
 * 结构化输出：「优先使用模型支持的结构化输出或 Tool Calling；不支持时使用严格的 JSON 输出协议。」
 * 按配置的方式请求；服务端明确表示不接受（HTTP 400 / 422）时，自动换成更简单的方式再试，
 * 成功后本次运行期间都用这个方式：json_schema → json_object → none，tool → none。
 * 不管哪种方式，模型的输出都还要经过程序自己的解析和校验。
 *
 * 密钥只在内存里：由调用的人交进来，不写进日志，报错里出现时会被换成 ***。
 */

/** 在线后端的选项。 */
data class ApiOptions(
    /** 接口地址，写到 /chat/completions 的上一级为止，例如 https://api.example.com/v1 */
    val baseUrl: String,
    /** 密钥。空的表示这个服务不需要密钥。 */
    val apiKey: String = "",
    /** 一次请求最多等多久（秒）。带思考功能的模型比较慢，可以调大。 */
    val timeoutSeconds: Double = 120.0,
    val structuredOutput: StructuredMode = StructuredMode.JSON_OBJECT,
    val temperature: Double? = null,
    val maxTokens: Int? = null,
    /** 输出长度上限在请求里叫什么名字。较新的服务（OpenAI、Kimi）要求用 max_completion_tokens。 */
    val maxTokensField: String = "max_tokens",
    /** 原样附加到请求里的服务商专属参数 */
    val extraBody: Map<String, Any?> = emptyMap(),
    /** 除了本机地址以外，还允许哪些主机不走加密连接（只给调试用，正式的一律要 https）。 */
    val insecureHosts: Set<String> = emptySet(),
    val fastReplies: Boolean = false,
) {
    init {
        checkBaseUrl(baseUrl, insecureHosts)
        if (timeoutSeconds <= 0.0 || timeoutSeconds > 1800.0) throw LlmProviderError("等待时间要在 0 到 1800 秒之间")
        if (temperature != null && temperature !in 0.0..2.0) throw LlmProviderError("temperature 要在 0 到 2 之间")
        if (maxTokens != null && maxTokens !in 1..100_000) throw LlmProviderError("max_tokens 要在 1 到 100000 之间")
        if (maxTokensField != "max_tokens" && maxTokensField != "max_completion_tokens") {
            throw LlmProviderError("max_tokens_field 只能是 max_tokens 或 max_completion_tokens")
        }
        val reserved = extraBody.keys.filter { it in RESERVED_BODY_KEYS }.sorted()
        if (reserved.isNotEmpty()) throw LlmProviderError("extra_body 不能设置这些字段：${reserved.joinToString(", ")}")
    }

    /** 不带密钥的写法，免得被不小心打进日志。 */
    override fun toString(): String = "ApiOptions(baseUrl=$baseUrl, apiKey=${if (apiKey.isEmpty()) "无" else "***"})"

    companion object {
        /** extraBody 不能覆盖的字段（它们由程序决定） */
        val RESERVED_BODY_KEYS = setOf("model", "messages", "stream", "tools", "tool_choice", "response_format")
    }
}

/**
 * 检查接口地址。必须是 https；只有本机地址（和 [insecureHosts] 里明确列出的）可以是 http——
 * 密钥不能不加密地发到别处去。不合规矩时抛 [LlmProviderError]。
 */
fun checkBaseUrl(value: String, insecureHosts: Set<String> = emptySet()): String {
    val text = value.trim()
    if (text.isEmpty()) throw LlmProviderError("还没有填接口地址")
    val endpoint = Endpoint(text)
    if (!endpoint.isHttps) {
        val host = endpoint.host.lowercase()
        if (host !in LOOPBACK_HOSTS && host !in insecureHosts) {
            throw LlmProviderError("接口地址必须以 https:// 开头：不加密的连接会把密钥暴露在路上")
        }
    }
    return text
}

/** 获取模型列表最多等多久（秒） */
const val LIST_MODELS_TIMEOUT = 30.0

/** 请求被服务商的内容审核拦下时的 finish_reason */
private const val FILTERED = "content_filter"

private val UNSUPPORTED_STATUS = setOf(400, 422)

private val DOWNGRADE = mapOf(
    StructuredMode.JSON_SCHEMA to StructuredMode.JSON_OBJECT,
    StructuredMode.JSON_OBJECT to StructuredMode.NONE,
    StructuredMode.TOOL to StructuredMode.NONE,
)

class ApiProvider(
    override val model: String,
    val options: ApiOptions,
    private val log: Logger? = null,
) : LlmProvider {

    override val typeName: String = "api"

    private val baseUrl = options.baseUrl.trim().trimEnd('/')
    private val url = "$baseUrl/chat/completions"
    private val secrets: List<String> = listOf(options.apiKey)

    /** 当前使用的结构化输出方式（可能已经从配置的方式降级）。 */
    @Volatile
    var structuredMode: StructuredMode = options.structuredOutput
        private set

    init {
        if (model.isBlank()) throw LlmProviderError("还没有填模型名称（服务商文档里的模型名）")
    }

    override fun describe(): String = "api / $model @ $baseUrl"

    private fun headers(): Map<String, String> =
        if (options.apiKey.isNotEmpty()) mapOf("Authorization" to "Bearer ${options.apiKey}") else emptyMap()

    /** OpenAI 兼容接口的模型列表：GET <base_url>/models。 */
    override fun listModels(cancel: CancelToken?): List<String> {
        val data = getJson(
            "$baseUrl/models",
            headers = headers(),
            timeoutSeconds = minOf(options.timeoutSeconds, LIST_MODELS_TIMEOUT),
            cancel = cancel,
            secrets = secrets,
            deadlineSeconds = LIST_MODELS_TIMEOUT,
        )
        embeddedError(data, secrets)?.let { throw it }
        return modelNames(data["data"], "id")
    }

    override fun generate(request: LlmRequest, cancel: CancelToken?): LlmResponse {
        if (request.responseSchema == null) return call(request, StructuredMode.NONE, cancel)

        var mode = structuredMode
        val original: LlmProviderError
        try {
            return call(request, mode, cancel)
        } catch (first: LlmProviderError) {
            if (first.status !in UNSUPPORTED_STATUS || mode !in DOWNGRADE) throw first
            original = first
        }

        // 服务端可能不支持这种结构化输出方式：逐级换成更简单的方式。
        // 只有换了之后真的成功才记住；否则说明问题不在这里，报告最初的错误。
        while (true) {
            mode = DOWNGRADE[mode] ?: throw original
            val response = try {
                call(request, mode, cancel)
            } catch (error: LlmProviderError) {
                if (error.kind == ErrorKind.CANCELLED) throw error
                if (error.status in UNSUPPORTED_STATUS) continue
                throw original
            }
            log?.warning(
                "模型后端 ${describe()} 不接受结构化输出方式 ${structuredMode.wire}，已改用 ${mode.wire}（${original.message}）"
            )
            structuredMode = mode
            return response
        }
    }

    private fun call(request: LlmRequest, mode: StructuredMode, cancel: CancelToken?): LlmResponse {
        val body = LinkedHashMap<String, Any?>(options.extraBody)
        body["model"] = model
        body["messages"] = request.messages.map { mapOf("role" to it.role.wire, "content" to wireContent(it)) }
        body["stream"] = false
        val fast = request.userReply && options.fastReplies
        // Google 兼容接口：3.8 Flash 最低是 low，不支持 minimal。保留明确指定的参数。
        if (fast) body.putIfAbsent("reasoning_effort", "low")
        (request.temperature ?: options.temperature)?.let { body["temperature"] = it }
        (request.maxTokens ?: options.maxTokens)?.let { body[options.maxTokensField] = it }

        var useTool = false
        val schema = request.responseSchema
        if (schema != null) {
            when (mode) {
                StructuredMode.JSON_SCHEMA -> body["response_format"] = mapOf(
                    "type" to "json_schema",
                    "json_schema" to mapOf("name" to request.schemaName, "schema" to schema),
                )
                StructuredMode.JSON_OBJECT -> body["response_format"] = mapOf("type" to "json_object")
                StructuredMode.TOOL -> {
                    useTool = true
                    body["tools"] = listOf(
                        mapOf(
                            "type" to "function",
                            "function" to mapOf(
                                "name" to request.schemaName,
                                "description" to "提交这一次的决定。",
                                "parameters" to schema,
                            ),
                        )
                    )
                    body["tool_choice"] = mapOf("type" to "function", "function" to mapOf("name" to request.schemaName))
                }
                StructuredMode.NONE -> {}
            }
        }

        val data = postJson(
            url,
            body,
            headers = headers(),
            timeoutSeconds = options.timeoutSeconds,
            cancel = cancel,
            secrets = secrets,
            deadlineSeconds = options.timeoutSeconds,
            connectLimitMs = if (fast) 10_000 else null,
            onTiming = if (request.userReply && log != null) { timing ->
                val modeName = if (fast) "快速回复" else "常规回复"
                log.info("$modeName · $timing")
            } else null,
        )

        val choice = (data["choices"] as? List<*>)?.firstOrNull() as? Map<*, *>
        // 有些服务（例如 OpenRouter）会在 HTTP 200 的应答里报错：只有 error，没有 choices
            ?: throw embeddedError(data, secrets)
                ?: LlmProviderError("服务端返回的内容里没有模型输出", ErrorKind.INVALID_RESPONSE, retryable = true)
        val finishReason = choice["finish_reason"] as? String
        embeddedError(choice, secrets)?.let { throw it }
        if (finishReason == "error") {
            throw LlmProviderError("模型在生成过程中出错（服务端没有说明原因）", ErrorKind.HTTP, retryable = true)
        }
        val message = choice["message"] as? Map<*, *>
            ?: throw LlmProviderError("服务端返回的内容里没有模型输出", ErrorKind.INVALID_RESPONSE, retryable = true)

        val text = (if (useTool) toolArguments(message) else null) ?: contentText(message["content"])
        if (text.isNullOrBlank()) {
            val refusal = message["refusal"] as? String
            if (finishReason == FILTERED || !refusal.isNullOrBlank()) {
                throw LlmProviderError("模型或服务商的内容审核拒绝了这次请求，没有返回内容", ErrorKind.REFUSED)
            }
            if (finishReason == "length") {
                throw LlmProviderError(
                    "模型还没有写出内容就达到了输出长度上限。带思考功能的模型会先用掉一部分长度",
                    ErrorKind.INVALID_RESPONSE,
                )
            }
            // 偶尔会出现的空白应答：再试一次通常就好了。不能把它当成「保持沉默」。
            throw LlmProviderError("模型没有返回任何内容", ErrorKind.INVALID_RESPONSE, retryable = true)
        }

        val usage = data["usage"] as? Map<*, *> ?: emptyMap<Any?, Any?>()
        return LlmResponse(
            text = text,
            provider = typeName,
            model = model,
            usage = TokenUsage(
                promptTokens = count(usage["prompt_tokens"]),
                completionTokens = count(usage["completion_tokens"]),
                cachedTokens = cachedTokens(usage),
            ),
            truncated = finishReason == "length",
            structuredMode = if (schema != null) mode else null,
        )
    }
}

/** 从服务端返回的列表里取出模型名称（去掉重复的，保持原来的顺序）。格式不对时报错。 */
fun modelNames(items: Any?, field: String): List<String> {
    if (items !is List<*>) throw LlmProviderError("服务端返回的内容里没有模型列表", ErrorKind.INVALID_RESPONSE)
    val names = LinkedHashSet<String>()
    for (item in items) {
        val name = ((item as? Map<*, *>)?.get(field) as? String)?.trim()
        if (!name.isNullOrEmpty()) names.add(name)
    }
    return names.toList()
}

/**
 * 输入里命中缓存的 token 数：DeepSeek 写在 prompt_cache_hit_tokens，OpenAI 一类写在
 * prompt_tokens_details.cached_tokens。都没有时为 0。
 */
internal fun cachedTokens(usage: Map<*, *>): Int {
    val hit = count(usage["prompt_cache_hit_tokens"])
    if (hit > 0) return hit
    return count((usage["prompt_tokens_details"] as? Map<*, *>)?.get("cached_tokens"))
}

/** 应答内容里带着的报错（HTTP 状态码却是 200）。没有报错时返回 null。 */
private fun embeddedError(container: Map<*, *>, secrets: Collection<String>): LlmProviderError? {
    val error = container["error"] ?: return null
    if (error == false || error == "" || (error is Map<*, *> && error.isEmpty())) return null
    val body = try {
        Json.write(mapOf("error" to error))
    } catch (_: Exception) {
        error.toString()
    }
    val code = (error as? Map<*, *>)?.get("code")
    if (code is Long && code in 400L..599L) return statusError(code.toInt(), body, secrets)
    val detail = redact(errorExcerpt(body), secrets)
    return LlmProviderError("服务端报告了错误：$detail", ErrorKind.HTTP, retryable = true)
}

/** 取出第一个工具调用的参数（JSON 文本）。模型没有调用工具时返回 null。 */
private fun toolArguments(message: Map<*, *>): String? {
    val call = (message["tool_calls"] as? List<*>)?.firstOrNull() as? Map<*, *> ?: return null
    return when (val arguments = (call["function"] as? Map<*, *>)?.get("arguments")) {
        is String -> arguments
        is Map<*, *> -> Json.write(arguments)
        else -> null
    }
}

private fun contentText(content: Any?): String? = when (content) {
    is String -> content
    // 有些服务把内容拆成多段返回
    is List<*> -> content
        .mapNotNull { part ->
            val item = part as? Map<*, *> ?: return@mapNotNull null
            if (item["type"] == "text" || item["type"] == "output_text") item["text"] as? String else null
        }
        .takeIf { it.isNotEmpty() }
        ?.joinToString("")
    else -> null
}

private fun count(value: Any?): Int = when (value) {
    is Long -> if (value in 0..Int.MAX_VALUE) value.toInt() else 0
    is Int -> maxOf(0, value)
    else -> 0
}

/** 一条消息的 content：没有图片时是文字；带图片时是「文字 + 图片」的分段（OpenAI 兼容接口通用的写法）。 */
internal fun wireContent(message: LlmMessage): Any {
    if (message.images.isEmpty()) return message.content
    val parts = ArrayList<Map<String, Any?>>()
    if (message.content.isNotEmpty()) parts.add(mapOf("type" to "text", "text" to message.content))
    for (image in message.images) {
        parts.add(mapOf("type" to "image_url", "image_url" to mapOf("url" to "data:${image.mediaType};base64,${image.base64}")))
    }
    return parts
}
