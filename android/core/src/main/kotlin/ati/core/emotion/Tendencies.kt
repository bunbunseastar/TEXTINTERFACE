package ati.core.emotion

/*
 * 情绪倾向：什么状态下附上 tendencies.md 的哪一段（照电脑版的 emotion/tendencies 重写）。
 *
 * 「情绪影响她想做什么：不规定她必须做什么，只把倾向告诉她。」
 * 段里写什么由提示词决定（内置的 ati/prompts/tendencies.md）；这里只决定哪一段在什么时候附上。
 */

/** 一直附上的那一段 */
const val TENDENCY_ALWAYS = "平时"

/** 段名 → 什么时候附上。顺序就是附上的顺序。 */
val TENDENCY_CONDITIONS: Map<String, (EmotionState) -> Boolean> = linkedMapOf(
    TENDENCY_ALWAYS to { _ -> true },
    "无聊" to { state -> state.boredom >= 50 },
    "开心" to { state -> state.dim("happy") >= 50 || state.mood >= 25 },
    "很开心" to { state -> state.dim("happy") >= 75 || state.mood >= 50 },
    "好奇" to { state -> state.dim("curious") >= 50 },
    "难过" to { state -> state.dim("sad") >= 35 || state.mood <= -25 },
    "很难过" to { state -> state.dim("sad") >= 60 || state.mood <= -45 },
    "生气" to { state -> state.dim("angry") >= 35 },
    "很生气" to { state -> state.dim("angry") >= 60 },
    "被冷落" to { state -> state.dim("lonely") >= 40 },
    "担心" to { state -> state.dim("worry") >= 45 },
    "吃醋" to { state -> state.dim("sour") >= 25 },
    "困了" to { state -> state.energy <= 25 || state.dim("drowsy") >= 75 },
    // 下面几段不看数，由程序按发生的事附上：程序关了很久才打开、刚睡醒、没睡够被弄醒
    "好久不见" to { _ -> false },
    "刚睡醒" to { _ -> false },
    "被吵醒" to { _ -> false },
)

/** 「很难过」附上了，就不再附「难过」 */
private val STRONGER: Map<String, String> = mapOf("开心" to "很开心", "难过" to "很难过", "生气" to "很生气")

/** 她自己说的心情词 → 哪一段（她刚说过自己开心，就算数还没到门槛，也附上那一段） */
val WORD_SECTIONS: Map<String, String> = mapOf(
    "开心" to "开心", "轻快" to "开心", "兴奋" to "开心",
    "好奇" to "好奇",
    "无聊" to "无聊",
    "低落" to "难过", "委屈" to "难过", "难过" to "难过",
    "生气" to "生气", "烦" to "生气",
    "累" to "困了", "困" to "困了",
    "孤单" to "被冷落", "想念" to "被冷落",
    "担心" to "担心", "不安" to "担心",
    "吃醋" to "吃醋",
)

/** 她说过的心情多久之内算数（秒） */
const val SAID_SECONDS = 30 * 60.0

private val COMMENT = Regex("<!--.*?-->", RegexOption.DOT_MATCHES_ALL)

/** 「## 段名」下面的字，按段名分开。注释（<!-- -->）和第一段之前的字不要；只写了一个「无」的段不要。 */
fun parseTendencies(text: String): Map<String, String> {
    val sections = LinkedHashMap<String, String>()
    var current: String? = null
    val lines = ArrayList<String>()
    fun close() {
        val name = current ?: return
        val body = lines.joinToString("\n").trim()
        if (body.isNotEmpty() && body != "无") sections[name] = body
    }
    for (line in COMMENT.replace(text, "").lines()) {
        if (line.startsWith("## ")) {
            close()
            current = line.substring(3).trim()
            lines.clear()
        } else if (current != null) {
            lines.add(line)
        }
    }
    close()
    return sections
}

/**
 * 现在该附上的几段：(段名, 字)。认不出的段名不附。
 * [said]：她最近自己说的心情词（[SAID_SECONDS] 之内）；[extra]：程序按发生的事另外要附的段名。
 */
fun selectTendencies(
    state: EmotionState,
    sections: Map<String, String>,
    said: String? = null,
    extra: Collection<String> = emptyList(),
): List<Pair<String, String>> {
    val wanted = HashSet<String>(extra)
    WORD_SECTIONS[said ?: ""]?.let { wanted.add(it) }
    val names = TENDENCY_CONDITIONS.filter { (name, holds) -> name in sections && (holds(state) || name in wanted) }.keys.toList()
    return names.filter { STRONGER[it] !in names }.map { it to sections.getValue(it) }
}
