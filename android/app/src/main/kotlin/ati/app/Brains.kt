package ati.app

import ati.core.actions.ActionRegistry
import ati.core.actions.PermissionManager
import ati.core.agent.carrierFacts
import ati.core.agent.ContextBuilder
import ati.core.agent.PROMPT_DECISION
import ati.core.agent.PROMPT_SYSTEM
import ati.core.agent.composeSystem
import ati.core.agent.loadPrompt
import ati.core.llm.LlmProvider
import ati.core.llm.LlmProviderError
import ati.core.llm.MOCK_ID
import ati.core.llm.MockProvider
import ati.core.llm.ModelChoice
import ati.core.llm.servicePreset
import ati.core.llm.buildProvider
import ati.core.memory.topicOf
import ati.core.persona.CharacterProfile
import ati.core.persona.EXAMPLE_ID
import ati.core.persona.IDENTITY_FILE
import ati.core.persona.PersonaError
import ati.core.persona.loadExampleCharacter

/*
 * 按用户的设置，把「用哪个模型」「用哪份人设」变成真的东西。后台服务和设置页都从这里拿，保证说的是一回事。
 */

/**
 * 除了本机以外，还允许哪些地址不走加密连接。
 * 只有调试用的安装包里有一个：10.0.2.2——虚拟手机里看到的「开发用的那台电脑」，用来连电脑上的假服务做测试。
 * 真手机上这个地址哪儿也连不到。
 */
internal val INSECURE_HOSTS: Set<String> = if (BuildConfig.DEBUG) setOf("10.0.2.2") else emptySet()

/** 现在该用的模型后端。[problem]：想用真的却用不了的原因（此时 [provider] 是测试后端）。 */
internal class Backend(val provider: LlmProvider, val problem: String?) {
    val isMock: Boolean get() = provider is MockProvider
}

/** 按设置把模型后端造出来。造不出来（还没填密钥、地址不对……）就退回测试后端，并说明原因。 */
internal fun buildBackend(app: AtiApp): Backend {
    val choice = app.prefs.modelChoice()
    if (choice.isMock) return Backend(MockProvider(), null)
    return try {
        Backend(buildProvider(choice, app.keys.get(choice.service), app.logs.logger("ati.llm"), INSECURE_HOSTS), null)
    } catch (error: LlmProviderError) {
        Backend(MockProvider(), error.message ?: "模型后端的设置不对")
    }
}

/**
 * 「看图」用的模型后端（B1）。没选时是 null（她看不了图片、PDF、视频）；选了却造不出来时抛 [LlmProviderError]。
 * 和对话不同：模型名称必须自己填，不拿这一家对话的默认模型顶上（那个不一定能看图）。
 */
@Throws(LlmProviderError::class)
internal fun buildVision(app: AtiApp): LlmProvider? {
    val choice = app.prefs.visionChoice() ?: return null
    if (choice.isMock) return MockProvider(model = "mock-look")
    if (choice.model.isBlank()) throw LlmProviderError("看图还没有填模型名称")
    return buildProvider(choice, app.keys.get(choice.service), app.logs.logger("ati.llm"), INSECURE_HOSTS)
}

/** 看图现在的选择，写成给人看的样子。 */
internal fun describeVision(choice: ModelChoice?): String {
    if (choice == null) return "还没选（图片、PDF、视频她看不了）"
    if (choice.service == MOCK_ID) return "测试后端（不是真的看）"
    val label = servicePreset(choice.service)?.label ?: choice.service
    return if (choice.model.isBlank()) "$label · 还没填模型名称" else "$label · ${choice.model}"
}

/** 现在该用的人设。[problem]：想用导入的却用不了的原因（此时 [character] 是示例人设）。 */
internal class Persona(val character: CharacterProfile, val problem: String?) {
    val isExample: Boolean get() = character.characterId == EXAMPLE_ID

    /** 她叫什么（persona.toml 里没写就是空的）。 */
    val name: String? get() = character.persona?.name
}

internal fun loadPersona(app: AtiApp): Persona {
    if (app.prefs.persona != PersonaStore.MINE) return Persona(loadExampleCharacter(), null)
    val problem = try {
        val mine = app.personas.load()
        if (!mine.identity.isNullOrBlank()) return Persona(mine, null)
        "里面没有 $IDENTITY_FILE"
    } catch (error: PersonaError) {
        error.message ?: "读不了"
    }
    return Persona(loadExampleCharacter(), problem)
}

/** 把人设和内置提示词拼成给模型的上下文。 */
internal fun contextBuilderFor(
    character: CharacterProfile,
    registry: ActionRegistry,
    permissions: PermissionManager,
    /** 自主活动的现状（调度器给的），附在每次事件后面。 */
    autonomyStatus: (() -> String)? = null,
    /** 记忆库。现在打得开，就告诉她「你的经历会保存下来」，并在每次事件前面附上相关的记忆。 */
    memory: MemoryHub? = null,
    /** 程序现在会不会在空闲时自动整理记忆（用户能关；用测试后端时也不整理）。照实写给她。 */
    consolidates: () -> Boolean = { false },
    /** 「你现在的状态」（情绪服务给的）。开放了「感受自己的情绪」才会附上。 */
    emotionStatus: (() -> String)? = null,
    desktop: () -> ati.core.link.Archive? = { null },
): ContextBuilder {
    // persona.toml 里没写名字时，提示词里就叫「她」
    val naming = character.naming(fallbackName = "她")
    return ContextBuilder(
        systemPrompt = composeSystem(character.identity, loadPrompt(PROMPT_SYSTEM, naming)),
        decisionPrompt = loadPrompt(PROMPT_DECISION, naming),
        character = character,
        registry = registry,
        permissions = permissions,
        carrierFactsNow = {
            carrierFacts(memory?.service != null, consolidates(), mayReappear = permissions.limits.allowReappearAfterUserClose)
        },
        autonomyStatus = autonomyStatus,
        emotionStatus = emotionStatus,
        memory = if (memory == null) null else { current, history ->
            val topic = topicOf(current, history)
            memory.service?.contextSections(topic, history.size).orEmpty()
        },
        desktop = { current, history -> desktop()?.handoff(topicOf(current, history)) },
    )
}
