package ati.core.persona

import java.text.Normalizer
import kotlin.math.ln

/*
 * 资料库（lore.md）：按当前的话题想起其中相关的几条（照电脑版的 core/lore 和 memory/text 重写）。
 *
 * 资料库由用户维护，是正式设定的一部分，只读。它比其他设定文件长得多，
 * 所以不像其他角色资料那样每次全文放进请求，而是每次只挑和当前话题相关的几条，放在「你想起来的事」里。
 *
 * 格式：
 *
 *     ## 我和某某            ← 一块的标题
 *     - 一条                 ← 每条单独拿出来也看得懂
 *
 * 相关程度用文字重合度来算：中文没有空格分词，所以用「相邻两个字」（二元组）来比较，
 * 英文和数字按单词处理。不需要分词库，也不需要向量模型。
 * 标题是「我和某某」的那一块，话题里提到这个名字时，这一块的条目优先。
 */

/** 资料库这一段在上下文里的标题 */
const val LORE_TITLE = "你想起来的事（资料库，正式设定）"

/** 相关程度（共有字词的分数之和）低于「只出现在一条里的词」分数的这个倍数，就不算想起 */
private const val MIN_SCORE_RATIO = 0.6

/** 标题里的人被提到时加的分（同样按「只出现在一条里的词」的分数算） */
private const val PERSON_BONUS_RATIO = 0.35

private val PERSON_SECTION = Regex("^我和(.+)$")
private val WORD = Regex("[a-z0-9]+")

/** 聊天里到处都是、不说明话题的词，不参与比较 */
val STOP_UNITS: Set<String> = (
    "怎么 么样 什么 今天 明天 昨天 你在 在干 干嘛 我们 你们 她们 一下 这个 那个 这样 那样 是不 不是 没有 " +
        "可以 知道 觉得 现在 时候 一个 一点 有点 还是 就是 但是 因为 所以 如果 然后 已经 自己 真的 好像 感觉 " +
        "你的 我的 她的 了吗 的事 是什 么呢 吗你 你还 我还 还有 有没 没事 一直 东西 喜欢 起来 出来 一起"
    ).split(" ").filter { it.isNotEmpty() }.toSet()

/** 一段文字的比较单位：汉字等的相邻二元组，加上英文单词和数字。 */
fun grams(text: String): Set<String> {
    val normalized = Normalizer.normalize(text, Normalizer.Form.NFKC).lowercase()
    val units = HashSet<String>()
    for (match in WORD.findAll(normalized)) units.add(match.value)

    // 不是英文数字的字（汉字、假名……）连成一段一段，每段取相邻两个字
    val chunk = ArrayList<String>()
    fun flush() {
        if (chunk.size == 1) units.add(chunk[0])
        for (index in 0 until chunk.size - 1) units.add(chunk[index] + chunk[index + 1])
        chunk.clear()
    }
    var index = 0
    while (index < normalized.length) {
        val code = normalized.codePointAt(index)
        index += Character.charCount(code)
        if (code > 0x7F && Character.isLetterOrDigit(code)) chunk.add(String(Character.toChars(code))) else flush()
    }
    flush()
    return units
}

data class LoreEntry(val section: String, val text: String)

/** 把 lore.md 拆成一条一条。标题之前的说明文字不算条目。 */
fun parseLore(text: String?): List<LoreEntry> {
    if (text.isNullOrEmpty()) return emptyList()
    val entries = ArrayList<LoreEntry>()
    var section = ""
    var current: MutableList<String>? = null

    fun flush() {
        val parts = current ?: return
        val content = parts.joinToString(" ") { it.trim() }.trim()
        if (content.isNotEmpty() && section.isNotEmpty()) entries.add(LoreEntry(section, content))
    }

    for (line in text.replace("\r\n", "\n").split("\n")) {
        if (line.startsWith("## ")) {
            flush()
            current = null
            section = line.substring(3).trim()
        } else if (line.startsWith("- ") && section.isNotEmpty()) {
            flush()
            current = mutableListOf(line.substring(2))
        } else if (current != null && line.isNotBlank()) {
            // 一条写成了好几行
            current.add(line)
        } else {
            flush()
            current = null
        }
    }
    flush()
    return entries
}

class Lore(val entries: List<LoreEntry> = emptyList()) {
    private val entryGrams: List<Set<String>> = entries.map { grams(it.text) }

    /** 每个字词有多说明问题：越少见，分越高（「火锅」比「今天」「怎么」更说明话题） */
    private val weight: Map<String, Double>

    /** 只出现在一条里的词的分数 */
    private val rare: Double

    init {
        val frequency = HashMap<String, Int>()
        for (units in entryGrams) for (unit in units) frequency[unit] = (frequency[unit] ?: 0) + 1
        val total = entries.size + 1
        weight = frequency.mapValues { (_, count) -> ln(total.toDouble() / (count + 1)) + 0.1 }
        rare = ln(total / 2.0) + 0.1
    }

    val size: Int get() = entries.size

    /** 每条和话题的相关程度（只列出有关的），从高到低：(分数, 第几条)。 */
    fun relevance(topic: String): List<Pair<Double, Int>> {
        val topicUnits = grams(topic).filter { it in weight && it !in STOP_UNITS }.toSet()
        val lowered = topic.lowercase()
        val scored = ArrayList<Pair<Double, Int>>()
        for ((index, entry) in entries.withIndex()) {
            var score = 0.0
            for (unit in topicUnits) if (unit in entryGrams[index]) score += weight.getValue(unit)
            val person = PERSON_SECTION.find(entry.section)?.groupValues?.get(1)?.trim()?.lowercase()
            if (!person.isNullOrEmpty() && lowered.contains(person)) score += PERSON_BONUS_RATIO * rare
            if (score >= MIN_SCORE_RATIO * rare) scored.add(score to index)
        }
        return scored.sortedWith(compareByDescending<Pair<Double, Int>> { it.first }.thenBy { it.second })
    }

    /** 和 [topic] 最相关的几条，总长度不超过 [maxChars]。没有相关的就返回空列表。 */
    fun recall(topic: String, limit: Int = 6, maxChars: Int = 1200): List<LoreEntry> {
        if (topic.isBlank() || entries.isEmpty()) return emptyList()
        val chosen = ArrayList<Int>()
        var used = 0
        for ((_, index) in relevance(topic)) {
            if (chosen.size >= limit) break
            val size = entries[index].text.length
            if (used + size > maxChars) continue
            chosen.add(index)
            used += size
        }
        // 按资料库里原来的顺序给出，读起来更连贯
        return chosen.sorted().map { entries[it] }
    }
}

fun renderRecalled(entries: List<LoreEntry>): String = entries.joinToString("\n") { "- ${it.text}" }
