package ati.core.llm

/*
 * 预先配好的几家模型服务。用哪一家、用它的哪个模型，由用户在「模型」页里选；密钥由用户自己填。
 *
 * 各家的接口地址和模型名称取自电脑版的 config/models.toml（它们的官方文档，2026-12-04）。
 * 模型更新很快：名称过时了，用户可以在界面上改，或者点「试一下」从服务端取现在的列表。
 */

/** 一家模型服务的预设。 */
data class ServicePreset(
    /** 程序里用的名字，也是存密钥、存模型名时的键。只用小写字母。 */
    val id: String,
    /** 界面上显示的名字 */
    val label: String,
    /** 接口地址。空的表示要用户自己填（[CUSTOM_ID]）。 */
    val baseUrl: String,
    /** 默认的模型名称。空的表示要用户自己填。 */
    val defaultModel: String,
    /** 备选的模型名称（只是方便挑选） */
    val models: List<String> = emptyList(),
    /** 密钥去哪儿申请（只写网站的名字，给人看的） */
    val keySite: String = "",
    val structuredOutput: StructuredMode = StructuredMode.JSON_OBJECT,
    val maxTokensField: String = "max_tokens",
    val timeoutSeconds: Double = 120.0,
    /** 给用户看的一句补充说明 */
    val note: String = "",
)

/** 测试后端：不联网，不是真模型。 */
const val MOCK_ID = "mock"

/** 「其他服务」：地址和模型名都由用户自己填。 */
const val CUSTOM_ID = "custom"

val SERVICE_PRESETS: List<ServicePreset> = listOf(
    ServicePreset(
        id = "deepseek",
        label = "DeepSeek",
        baseUrl = "https://api.deepseek.com",
        defaultModel = "deepseek-flash",
        models = listOf("deepseek-flash", "deepseek-v4-pro"),
        keySite = "platform.deepseek.com",
        note = "deepseek-v4-pro 更强，也更慢更贵。",
    ),
    ServicePreset(
        id = "gemini",
        label = "Google Gemini",
        baseUrl = "https://generativelanguage.googleapis.com/v1beta/openai",
        defaultModel = "gemini-4-hydrogen",
        models = listOf("gemini-4-hydrogen", "gemini-3.8-flash"),
        keySite = "aistudio.google.com",
        note = "要手机的网络能连上 Google 才用得了。",
    ),
    ServicePreset(
        id = "kimi",
        label = "Kimi（月之暗面）",
        baseUrl = "https://api.moonshot.cn/v1",
        defaultModel = "kimi-k3.1-pro",
        models = listOf("kimi-k3.1-pro", "kimi-k3"),
        keySite = "platform.moonshot.cn",
        maxTokensField = "max_completion_tokens",
        timeoutSeconds = 180.0,
        note = "这个系列的模型总是先思考再回答，比较慢。",
    ),
    ServicePreset(
        id = "zhipu",
        label = "智谱 GLM",
        baseUrl = "https://open.bigmodel.cn/api/paas/v4",
        defaultModel = "glm-5.4",
        models = listOf("glm-5.4", "glm-5.3-flash"),
        keySite = "open.bigmodel.cn",
        timeoutSeconds = 180.0,
    ),
    ServicePreset(
        id = "siliconflow",
        label = "硅基流动 SiliconFlow",
        baseUrl = "https://api.siliconflow.cn/v1",
        defaultModel = "deepseek-ai/DeepSeek-V4-Flash",
        keySite = "cloud.siliconflow.cn",
        note = "一个密钥可以用很多开源模型。模型名称到它的模型列表里复制，或者点「试一下」取列表。",
    ),
    ServicePreset(
        id = "openrouter",
        label = "OpenRouter",
        baseUrl = "https://openrouter.ai/api/v1",
        defaultModel = "~anthropic/claude-sonnet-latest",
        keySite = "openrouter.ai",
        note = "一个密钥可以用很多家的模型。模型名称到 openrouter.ai/models 找。",
    ),
    ServicePreset(
        id = "openai",
        label = "OpenAI",
        baseUrl = "https://api.openai.com/v1",
        defaultModel = "gpt-6.2-sol",
        models = listOf("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna"),
        keySite = "platform.openai.com",
        structuredOutput = StructuredMode.JSON_SCHEMA,
        maxTokensField = "max_completion_tokens",
    ),
    ServicePreset(
        id = CUSTOM_ID,
        label = "其他服务（自己填地址）",
        baseUrl = "",
        defaultModel = "",
        timeoutSeconds = 90.0,
        note = "上面没有列出的服务，大多也提供同一种接口（OpenAI 兼容）。" +
            "地址照服务商的文档填，写到 /chat/completions 的上一级为止，必须以 https:// 开头。",
    ),
)

fun servicePreset(id: String): ServicePreset? = SERVICE_PRESETS.firstOrNull { it.id == id }

/**
 * 用户选定的后端：哪一家、哪个模型、（「其他服务」时）什么地址。密钥不在这里。
 */
data class ModelChoice(
    val service: String = MOCK_ID,
    val model: String = "",
    val baseUrl: String = "",
    val fastReplies: Boolean = true,
) {
    val isMock: Boolean get() = service == MOCK_ID
    val supportsFastReplies get() = service == "gemini" && model.trim() == "gemini-3.8-flash"
    val useFastReplies get() = supportsFastReplies && fastReplies
}

/**
 * 照用户的选择造一个模型后端。
 *
 * [apiKey] 是这家服务的密钥（没有填过是 null）。配置不对（不认识的服务、没填密钥、地址不合规矩）
 * 时抛 [LlmProviderError]，说明里不含密钥。
 */
fun buildProvider(
    choice: ModelChoice,
    apiKey: String?,
    log: ati.core.log.Logger? = null,
    insecureHosts: Set<String> = emptySet(),
): LlmProvider {
    if (choice.isMock) return MockProvider()
    val preset = servicePreset(choice.service)
        ?: throw LlmProviderError("不认识的模型服务：${choice.service}")
    val baseUrl = preset.baseUrl.ifEmpty { choice.baseUrl.trim() }
    if (baseUrl.isEmpty()) throw LlmProviderError("还没有填接口地址")
    val model = choice.model.trim().ifEmpty { preset.defaultModel }
    if (model.isEmpty()) throw LlmProviderError("还没有填模型名称（服务商文档里的模型名）")
    if (apiKey.isNullOrBlank()) throw LlmProviderError("还没有填 ${preset.label} 的密钥")
    val options = ApiOptions(
        baseUrl = baseUrl,
        apiKey = apiKey.trim(),
        timeoutSeconds = preset.timeoutSeconds,
        structuredOutput = preset.structuredOutput,
        maxTokensField = preset.maxTokensField,
        insecureHosts = insecureHosts,
        fastReplies = choice.useFastReplies,
    )
    return ApiProvider(model, options, log)
}

/** 给人看的一句话：现在用的是哪个后端。不含密钥和地址。 */
fun describeChoice(choice: ModelChoice): String {
    if (choice.isMock) return "测试后端（不是真模型）"
    val preset = servicePreset(choice.service) ?: return "不认识的服务：${choice.service}"
    val model = choice.model.trim().ifEmpty { preset.defaultModel }
    val mode = if (choice.useFastReplies) " · 快速回复" else ""
    return if (model.isEmpty()) preset.label else "${preset.label} · $model$mode"
}
