package ati.core.llm

import ati.core.json.Json
import java.util.concurrent.atomic.AtomicInteger

/**
 * Mock Provider：不联网、不需要 API Key、不需要下载模型的测试后端。
 *
 * 只用于开发和测试。默认把用户发来的文字原样回显，并加上 [MOCK_TAG] 标记，
 * 用来检验从输入到输出的整条线路是否正确。结果完全确定，
 * **不是角色台词，也不代表任何模型的自主决策**。
 */
class MockProvider(
    model: String = "mock-echo",
    responses: List<String>? = null,
    private val latencyMs: Int = 0,
) : LlmProvider {

    override val typeName: String = "mock"
    override val model: String = model.ifEmpty { "mock-echo" }

    private val responses: List<String>? = responses?.toList()
    private val calls = AtomicInteger(0)

    init {
        if (responses != null && responses.isEmpty()) {
            throw LlmProviderError("mock 的 responses 不能为空列表")
        }
        if (latencyMs !in 0..MAX_LATENCY_MS) {
            throw LlmProviderError("mock 的 latencyMs 必须是 0 到 $MAX_LATENCY_MS 之间的整数")
        }
    }

    override val requiresNetwork: Boolean get() = false

    val callCount: Int get() = calls.get()

    override fun describe(): String = "mock / $model（测试后端，不是真实模型）"

    override fun listModels(cancel: CancelToken?): List<String> = listOf(model)

    override fun generate(request: LlmRequest, cancel: CancelToken?): LlmResponse {
        val index = calls.getAndIncrement()
        val token = cancel ?: CancelToken()

        if (latencyMs > 0) {
            // 模拟真实模型的等待时间，用来测试界面在等待期间不会卡住
            token.wait(latencyMs.toLong())
        }
        token.raiseIfCancelled()

        val scripted = responses
        val looking = request.trace[TRACE_LOOK]
        val text = if (scripted != null) {
            scripted[index % scripted.size]
        } else if (looking != null) {
            // 「给她看」的那一次单独的看图或摘录（B1）：回一段带标记的假描述，让整条线路能在测试后端下走通
            val images = request.messages.sumOf { it.images.size }
            val chars = request.messages.lastOrNull()?.content?.length ?: 0
            Json.write(
                mapOf(
                    "description" to "$MOCK_TAG 测试后端没有真的看（$looking，${images} 张图，${chars} 个字符）",
                    "summary" to "$MOCK_TAG 测试后端没有真的读（$looking，${chars} 个字符）",
                    "points" to emptyList<String>(),
                    "text" to "",
                    "warning" to "",
                )
            )
        } else {
            // 自主唤醒没有用户原话，就回显事件类型，用来确认调度器确实唤醒了一次。
            val event = request.trace["event"]
            val source = if (event != null && event != "user_message") {
                "（没有用户消息，事件：$event）"
            } else {
                request.trace["user_text"] ?: request.messages.last().content
            }
            "$MOCK_TAG #${index + 1} 回显：$source"
        }

        val structured = request.responseSchema != null
        // 请求了结构化输出时，回显包成一条 type_text 动作：格式和真实模型应当返回的一样，
        // 测试后端走的就是和真实模型完全相同的路。以 { 开头的自定义测试数据当作「模型的原始输出」，原样返回。
        val output = if (structured && !text.trimStart().startsWith("{")) {
            Json.write(mapOf("actions" to listOf(mapOf("action" to "type_text", "params" to mapOf("text" to text)))))
        } else {
            text
        }

        return LlmResponse(
            text = output,
            provider = typeName,
            model = model,
            structuredMode = if (structured) StructuredMode.NONE else null,
            usage = TokenUsage(
                promptTokens = request.messages.sumOf { it.content.length },
                completionTokens = output.length,
            ),
        )
    }

    companion object {
        const val MOCK_TAG = "[测试]"
        const val MAX_LATENCY_MS = 60_000
    }
}
