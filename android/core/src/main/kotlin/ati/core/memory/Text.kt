package ati.core.memory

import ati.core.persona.STOP_UNITS
import ati.core.persona.grams
import java.text.Normalizer

/*
 * 文字相似度：用于记忆去重和检索时的相关性（照电脑版的 memory/text 重写）。
 *
 * 中文没有空格分词，所以用「相邻两个字」（二元组）来比较：两段话共有的二元组越多，越相似。
 * 英文和数字按单词处理。不需要分词库，也不需要向量模型。
 * 取二元组的 grams 和资料库用的是同一个（见 persona/Lore.kt）。
 */

/** 用来比较话题的字词：去掉聊天里到处都是的那些。 */
fun topicUnits(text: String): Set<String> = grams(text).filterTo(HashSet()) { it !in STOP_UNITS }

/** 去掉空白和标点，统一大小写和全角半角。 */
fun normalize(text: String): String {
    val folded = Normalizer.normalize(text, Normalizer.Form.NFKC).lowercase()
    val kept = StringBuilder(folded.length)
    var index = 0
    while (index < folded.length) {
        val code = folded.codePointAt(index)
        index += Character.charCount(code)
        if (Character.isLetterOrDigit(code)) kept.appendCodePoint(code)
    }
    return kept.toString()
}

/** 0 到 1：两段话有多像（Dice 系数）。 */
fun similarity(a: String, b: String): Double {
    if (normalize(a) == normalize(b)) return 1.0
    val first = grams(a)
    val second = grams(b)
    if (first.isEmpty() || second.isEmpty()) return 0.0
    return 2.0 * first.count { it in second } / (first.size + second.size)
}

/** 0 到 1：[text] 里有多大比例的内容和查询相关。 */
fun coverage(queryGrams: Set<String>, text: String): Double {
    val units = grams(text)
    if (units.isEmpty() || queryGrams.isEmpty()) return 0.0
    return units.count { it in queryGrams }.toDouble() / units.size
}

/** 把一段话里的空白（换行、连着的空格）都收成一个空格。 */
fun clean(text: String): String = text.split(WHITESPACE).filter { it.isNotEmpty() }.joinToString(" ")

private val WHITESPACE = Regex("\\s+")
