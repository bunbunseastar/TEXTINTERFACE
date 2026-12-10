package ati.core.agent

import ati.core.actions.ActionRegistry
import ati.core.actions.InvalidParams
import ati.core.actions.InvalidRequest
import ati.core.actions.toRequest
import ati.core.emotion.FEELING_NAMES
import ati.core.json.Json
import ati.core.json.JsonError

/*
 * 模型输出协议：模型的输出怎样变成可以执行的动作（照电脑版的 core/protocol 重写）。
 *
 * 模型每次必须返回一个 JSON 对象：
 *
 *     {"actions": [{"action": "动作名称", "params": {...}}, ...]}
 *
 * - actions 可以是空列表，代表保持沉默。
 * - 可以带 next_wake_seconds（希望多久之后再自主醒来）和 feeling（她自己说的心情）：
 *   next_wake_seconds 交给调度器用（见 Scheduler.kt）；
 *   feeling 是 {"mood": 心情词, "intensity": 1–3, "why": 一句话}，交给情绪服务用（见 emotion/EmotionService.kt）。
 * - 最外层不允许出现其他键。
 *
 * 这里只负责把文字解析成结构并检查格式。真正的权限检查、数值限制和执行都在动作系统里
 * （ati.core.actions），模型的输出在那里和任何其他来源的指令受到完全相同的约束。
 *
 * JSON 之外的内容（例如模型写在前后的说明、思考过程）一律丢弃，不会显示在她的窗口里。
 */

/** 一次决定里动作数量的硬性上限（配置里的上限不能超过它） */
const val HARD_MAX_ACTIONS_PER_DECISION = 100

/** 模型建议的下次唤醒时间的上限（秒） */
const val MAX_NEXT_WAKE_SECONDS = 7 * 24 * 3600.0

/** 超过这个长度的模型输出直接视为无效 */
const val MAX_OUTPUT_CHARS = 200_000

private val THINK_BLOCK = Regex("<think(?:ing)?>.*?</think(?:ing)?>", setOf(RegexOption.DOT_MATCHES_ALL, RegexOption.IGNORE_CASE))
private val CODE_FENCE = Regex("```(?:json|JSON)?\\s*\\n?(.*?)```", RegexOption.DOT_MATCHES_ALL)

/** 模型的输出不符合协议。说明文字会反馈给模型，让它改正。 */
class ModelOutputError(message: String) : Exception(message)

/** feeling 里「为什么」最长多少字（再长的截掉，不为这个让她重来） */
const val MAX_FEELING_WHY = 100

/** 她自己说的心情。程序把情绪往这个方向拉一大步，不直接覆盖。 */
data class Feeling(
    /** 心情词，只能是 ati.core.emotion.FEELING_NAMES 里的 */
    val mood: String,
    val intensity: Int = 2,
    val why: String = "",
)

/** 模型的一次决定。 */
data class ModelDecision(
    /** 动作指令。每一条的具体内容由动作系统校验。 */
    val actions: List<Any?>,
    val nextWakeSeconds: Double? = null,
    val feeling: Feeling? = null,
) {
    val isSilent: Boolean get() = actions.isEmpty()

    /** 写回 JSON：放进对话历史里给模型看「你当时是这么决定的」。 */
    fun toJson(): String {
        val data = LinkedHashMap<String, Any?>()
        data["actions"] = actions
        if (nextWakeSeconds != null) data["next_wake_seconds"] = nextWakeSeconds
        if (feeling != null) {
            data["feeling"] = linkedMapOf("mood" to feeling.mood, "intensity" to feeling.intensity, "why" to feeling.why)
        }
        return Json.write(data)
    }
}

/**
 * 从模型输出中取出 JSON 对象。
 *
 * 容忍三种常见的多余内容：思考标签、代码块围栏、JSON 前后的说明文字。这些内容全部丢弃。
 * 找不到 JSON 对象时抛 [ModelOutputError]。
 */
fun extractJsonObject(text: String): Map<String, Any?> {
    if (text.length > MAX_OUTPUT_CHARS) throw ModelOutputError("输出过长")
    val cleaned = THINK_BLOCK.replace(text, "").trim().trimStart('﻿')
    if (cleaned.isEmpty()) {
        throw ModelOutputError("输出是空的。请返回一个 JSON 对象；不想做任何事时返回 {\"actions\": []}")
    }

    val candidates = ArrayList<String>()
    candidates.add(cleaned)
    for (match in CODE_FENCE.findAll(cleaned)) candidates.add(match.groupValues[1].trim())
    for (candidate in candidates) {
        val data = try {
            Json.parse(candidate)
        } catch (_: JsonError) {
            continue
        }
        if (data is Map<*, *>) return asObject(data)
        throw ModelOutputError("输出必须是一个 JSON 对象（以 { 开头），不能是数组或其他类型")
    }

    // 前后夹着说明文字：从第一个 { 开始尝试解析
    var start = cleaned.indexOf('{')
    while (start != -1) {
        val data = try {
            Json.parseAt(cleaned, start)
        } catch (_: JsonError) {
            null
        }
        if (data is Map<*, *>) return asObject(data)
        start = cleaned.indexOf('{', start + 1)
    }
    throw ModelOutputError("输出里没有合法的 JSON 对象")
}

@Suppress("UNCHECKED_CAST")
private fun asObject(data: Map<*, *>): Map<String, Any?> = data as Map<String, Any?>

/** 把模型输出解析为一次决定。格式不对时抛 [ModelOutputError]。 */
fun parseModelOutput(text: String, maxActions: Int = HARD_MAX_ACTIONS_PER_DECISION): ModelDecision {
    val data = extractJsonObject(text)
    if (!data.containsKey("actions")) {
        throw ModelOutputError("JSON 对象里必须有 \"actions\" 列表；不想做任何事时写 \"actions\": []")
    }
    val problems = ArrayList<String>()
    for (key in data.keys) {
        if (key != "actions" && key != "next_wake_seconds" && key != "feeling") problems.add("$key：不认识的键")
    }
    val actions = data["actions"] as? List<*>
    if (actions == null) problems.add("actions：必须是列表")

    var nextWake: Double? = null
    when (val wake = data["next_wake_seconds"]) {
        null -> {}
        is Long -> nextWake = wake.toDouble()
        is Double -> nextWake = wake
        else -> problems.add("next_wake_seconds：必须是数字")
    }
    if (nextWake != null && (nextWake < 0.0 || nextWake > MAX_NEXT_WAKE_SECONDS)) {
        problems.add("next_wake_seconds：要在 0 到 ${MAX_NEXT_WAKE_SECONDS.toLong()} 之间")
    }
    val feeling = parseFeeling(data["feeling"], problems)

    if (problems.isNotEmpty()) throw ModelOutputError("输出的结构不对：${problems.joinToString("；")}")
    val limit = minOf(maxActions, HARD_MAX_ACTIONS_PER_DECISION)
    if (actions!!.size > limit) {
        throw ModelOutputError("一次最多返回 $limit 个动作，这次有 ${actions.size} 个")
    }
    return ModelDecision(actions.toList(), nextWake, feeling)
}

/** feeling 这一项。没写（或者写的是 null）返回 null；写得不对，把问题记进 [problems]。 */
private fun parseFeeling(raw: Any?, problems: MutableList<String>): Feeling? {
    if (raw == null) return null
    if (raw !is Map<*, *>) {
        problems.add("feeling：必须是对象")
        return null
    }
    val before = problems.size
    for (key in raw.keys) {
        if (key != "mood" && key != "intensity" && key != "why") problems.add("feeling.$key：不认识的键")
    }
    val mood = raw["mood"]
    if (mood !is String || mood !in FEELING_NAMES) {
        problems.add("feeling.mood：只能是这些里的一个：${FEELING_NAMES.joinToString("、")}")
    }
    var intensity = 2
    when (val value = raw["intensity"]) {
        null -> {}
        is Long -> if (value in 1..3) intensity = value.toInt() else problems.add("feeling.intensity：要在 1 到 3 之间")
        else -> problems.add("feeling.intensity：必须是 1 到 3 的整数")
    }
    var why = ""
    when (val value = raw["why"]) {
        null -> {}
        is String -> why = value.trim().take(MAX_FEELING_WHY)
        else -> problems.add("feeling.why：必须是文字")
    }
    return if (problems.size > before) null else Feeling(mood as String, intensity, why)
}

/**
 * 执行前先检查每条动作的格式、名称和参数。返回发现的问题（空列表表示都没问题）。
 *
 * 这只是提前发现模型写错的地方，好让它在任何动作执行之前改正。
 * 权限、数值范围和频率仍然由动作执行器在执行时检查。
 */
fun validateActions(registry: ActionRegistry, actions: List<Any?>): List<String> {
    val problems = ArrayList<String>()
    for ((index, item) in actions.withIndex()) {
        val position = index + 1
        val request = try {
            toRequest(item)
        } catch (error: InvalidRequest) {
            problems.add("第 $position 个动作的格式不对：${error.message}")
            continue
        }
        val spec = registry.get(request.action)
        if (spec == null) {
            problems.add("第 $position 个动作：没有名为 ${request.action} 的动作")
            continue
        }
        try {
            spec.prepare(request.params)
        } catch (error: InvalidParams) {
            problems.add("第 $position 个动作（${request.action}）的参数不合法：${error.message}")
        }
    }
    return problems
}

/**
 * 模型输出的 JSON Schema，交给支持结构化输出的后端使用。
 * 只约束外层结构和动作名称；每个动作的参数由程序在收到之后校验。
 */
fun decisionSchema(actionNames: List<String>, feeling: Boolean = false): Map<String, Any?> {
    val action = LinkedHashMap<String, Any?>()
    action["type"] = "string"
    if (actionNames.isNotEmpty()) action["enum"] = actionNames.toList()
    val properties = linkedMapOf<String, Any?>(
        "actions" to linkedMapOf(
            "type" to "array",
            "items" to linkedMapOf(
                "type" to "object",
                "properties" to linkedMapOf("action" to action, "params" to linkedMapOf("type" to "object")),
                "required" to listOf("action"),
            ),
        ),
        "next_wake_seconds" to linkedMapOf("type" to listOf("number", "null")),
    )
    // 开放了「感受自己的情绪」时，多一个可选的 feeling
    if (feeling) {
        properties["feeling"] = linkedMapOf(
            "anyOf" to listOf(
                linkedMapOf(
                    "type" to "object",
                    "properties" to linkedMapOf(
                        "mood" to linkedMapOf("type" to "string", "enum" to FEELING_NAMES),
                        "intensity" to linkedMapOf("type" to "integer"),
                        "why" to linkedMapOf("type" to "string"),
                    ),
                    "required" to listOf("mood"),
                ),
                linkedMapOf("type" to "null"),
            ),
        )
    }
    return linkedMapOf("type" to "object", "properties" to properties, "required" to listOf("actions"))
}

/** 把当前允许使用的动作整理成一段给模型看的说明（每个动作一行）。 */
fun describeActions(registry: ActionRegistry, enabled: List<String>): String {
    val allowed = enabled.toSet()
    val lines = ArrayList<String>()
    for (spec in registry) {
        if (spec.name !in allowed) continue
        val params = spec.params.joinToString("；") { param ->
            "${param.name}（${param.type}，${if (param.required) "必填" else "可不填"}，${param.description}）"
        }
        lines.add("- ${spec.name}：${spec.description} 参数：${params.ifEmpty { "无" }}")
    }
    return lines.joinToString("\n")
}
