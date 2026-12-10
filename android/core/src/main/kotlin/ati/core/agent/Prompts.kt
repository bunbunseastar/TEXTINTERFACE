package ati.core.agent

/*
 * 提示词：哪些是程序内置的，哪些由用户自己写，怎么拼在一起（照电脑版的 core/prompts 重写）。
 *
 * 内置提示词随程序走（core 的资源 ati/prompts/）：不管是什么角色都通用的部分——
 * 像真人那样说话、这个窗口是什么、怎么行动、输出格式（system.md），每次事件旁边的决策提示词（decision.md）。
 * 它们从电脑版的 builtin_prompts 拿过来，只改了和「身体」有关的说法（桌面上的窗口 → 手机上的悬浮窗），
 * 以及手机版还没有的能力（记忆、情绪这些接上以前，不写它们）。
 *
 * 人设由用户写：identity.md 是核心人格，放在系统提示词的最前面；
 * persona.toml 写名字和称呼，内置提示词里的 {name}、{user_name}、{pronoun}、{self_name} 会换成那里写的。
 *
 * 这里只读，不写。
 */

/** 内置的规则：拼在核心人格后面 */
const val PROMPT_SYSTEM = "system.md"

/** 每次事件旁边的决策提示词 */
const val PROMPT_DECISION = "decision.md"

/** 空闲时整理记忆用的提示词（单独的一次模型调用，见 memory/Consolidation.kt） */
const val PROMPT_MEMORY_EXTRACTION = "memory_extraction.md"

/** 情绪倾向：什么状态下人常常想做什么（按段附在「你现在的状态」后面，见 emotion/Tendencies.kt） */
const val PROMPT_TENDENCIES = "tendencies.md"

val BUILTIN_PROMPTS: List<String> = listOf(PROMPT_SYSTEM, PROMPT_DECISION, PROMPT_MEMORY_EXTRACTION, PROMPT_TENDENCIES)

/** 提示词缺失、是空的或读不了。 */
class PromptError(message: String) : Exception(message)

/** 提示词里的称呼（来自人设的 persona.toml）。 */
data class Naming(
    /** 她叫什么（提示词里的简短叫法） */
    val name: String = "她",
    /** 她怎么称呼用户 */
    val userName: String = "用户",
    /** 提示词里说到她时用的代词 */
    val pronoun: String = "她",
    /** 她记下的记忆里，她自己写成什么 */
    val selfName: String = "我",
)

/** 把 {name}、{user_name}、{pronoun}、{self_name} 换成人设里写的。别的花括号原样保留。 */
fun fillPrompt(text: String, naming: Naming): String = text
    .replace("{name}", naming.name)
    .replace("{user_name}", naming.userName)
    .replace("{pronoun}", naming.pronoun)
    .replace("{self_name}", naming.selfName)

/** 内置提示词的原文（还没有换变量）。 */
fun builtinPrompt(name: String): String {
    if (name !in BUILTIN_PROMPTS) throw PromptError("没有这份内置提示词：$name")
    val text = readResource("ati/prompts/$name") ?: throw PromptError("程序自带的提示词读不了：$name")
    if (text.isBlank()) throw PromptError("程序自带的提示词是空的：$name")
    return text
}

/** 一份内置提示词的最终内容：变量都换好。 */
fun loadPrompt(name: String, naming: Naming): String = fillPrompt(builtinPrompt(name), naming)

/** 系统提示词：核心人格在最前面，后面是规则。 */
fun composeSystem(identity: String?, rules: String): String {
    if (identity.isNullOrBlank()) throw PromptError("人设里没有核心人格（identity.md）：她不知道自己是谁。")
    return identity.trim() + "\n\n" + rules.trim()
}

/** 读程序自带的一份文字资源。没有时返回 null。换行统一成 \n，去掉开头的 BOM。 */
internal fun readResource(path: String): String? {
    val stream = Naming::class.java.classLoader?.getResourceAsStream(path) ?: return null
    return stream.use { it.readBytes() }.toString(Charsets.UTF_8).removePrefix("﻿").replace("\r\n", "\n")
}
