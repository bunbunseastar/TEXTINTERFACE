package ati.core.memory

import kotlin.math.exp
import kotlin.math.pow

/*
 * 记忆强度：像人一样遗忘和巩固（照电脑版的 memory/dynamics 和 memory/retrieval 重写，数值不变）。
 *
 *     强度 R = exp(-Δt / S)
 *
 * - Δt：距离上一次「巩固」过了多少天。巩固 = 被想起来（附在事件前面、用 recall 查到）、被再次提起（又记了一遍同样的事）。
 * - S：稳定度（天）。新记忆的 S 由重要程度和情绪强度决定：重要程度每高一级翻一倍，情绪越强越大。
 * - 每次巩固：S ← S × (1 + k × (1 − R))。刚想起过又想起，几乎不变；快忘了的时候再想起，涨得最多。
 *   被再次提起的 k 比只是想起来的大。
 * - R 低于 [DEFAULT_BLUR_BELOW] 时变「模糊」：想起来只有大意（gist），原文还在库里。
 *   模糊之后光是想起来不会变回清楚（细节已经忘了）；要再次被提起才重新清楚。
 *
 * 这里只有计算，没有数据库。
 */

const val DAY_SECONDS = 86400.0

/** 重要程度 3、没有情绪的新记忆的稳定度（天） */
const val BASE_STABILITY_DAYS = 7.0

/** 情绪强度 1 时稳定度乘以 (1 + 这个数) */
const val EMOTION_BOOST = 1.0

/** 被想起来时的 k */
const val RECALL_GAIN = 1.0

/** 被再次提起时的 k */
const val MENTION_GAIN = 2.0

const val MIN_STABILITY_DAYS = 0.5
const val MAX_STABILITY_DAYS = 3650.0
const val DEFAULT_BLUR_BELOW = 0.3

/** 情绪：程序里的写法 → 中文 */
val MEMORY_EMOTIONS: Map<String, String> = linkedMapOf(
    "joy" to "高兴",
    "warmth" to "温暖",
    "calm" to "平静",
    "surprise" to "惊讶",
    "sadness" to "难过",
    "anger" to "生气",
    "fear" to "害怕",
    "disgust" to "反感",
)

/** 模型常写的近义说法（英文或中文）→ 程序的写法 */
private val EMOTION_SYNONYMS: Map<String, String> = buildMap {
    for (word in listOf("happy", "happiness", "excited", "excitement", "开心", "快乐", "兴奋", "喜悦")) put(word, "joy")
    for (word in listOf("love", "affection", "gratitude", "touched", "感动", "温馨", "感激")) put(word, "warmth")
    for (word in listOf("peaceful", "relaxed", "relief", "放松", "安心")) put(word, "calm")
    for (word in listOf("surprised", "惊喜", "意外")) put(word, "surprise")
    for (word in listOf("sad", "sorrow", "grief", "伤心", "失落", "委屈")) put(word, "sadness")
    for (word in listOf("angry", "annoyed", "frustration", "愤怒", "恼火", "烦躁")) put(word, "anger")
    for (word in listOf(
        "afraid", "scared", "nervous", "anxious", "anxiety", "worry", "worried", "tension",
        "紧张", "焦虑", "担心", "怕", "恐惧",
    )) put(word, "fear")
    for (word in listOf("disgusted", "厌恶", "讨厌")) put(word, "disgust")
}

/** 模型写的情绪：认识的（英文或中文）换成程序的写法，不认识的当作没有。 */
fun normalizeEmotion(value: Any?): String {
    val text = (value as? String ?: return "").trim().lowercase()
    if (text in MEMORY_EMOTIONS) return text
    for ((key, name) in MEMORY_EMOTIONS) if (text == name) return key
    return EMOTION_SYNONYMS[text] ?: ""
}

fun clampIntensity(value: Double?): Double {
    if (value == null || value.isNaN()) return 0.0
    return value.coerceIn(0.0, 1.0)
}

/** 新记忆的稳定度（天）：重要程度 1–5 → 1.75、3.5、7、14、28 天；情绪越强越久。 */
fun initialStability(importance: Int, emotionIntensity: Double = 0.0): Double {
    val level = importance.coerceIn(1, 5)
    val days = BASE_STABILITY_DAYS * 2.0.pow(level - 3) * (1.0 + EMOTION_BOOST * clampIntensity(emotionIntensity))
    return days.coerceIn(MIN_STABILITY_DAYS, MAX_STABILITY_DAYS)
}

/** 一条记忆现在的稳定度（天）。 */
fun stabilityOf(row: Row): Double {
    val stored = row.doubleOrNull("stability") ?: 0.0
    if (stored > 0) return stored
    return initialStability(row.longOrNull("importance")?.toInt() ?: 3, row.doubleOrNull("emotion_intensity") ?: 0.0)
}

/** 强度从什么时候开始往下掉：上一次巩固的时间（秒）。 */
fun reinforcedTime(row: Row): Double {
    for (key in listOf("reinforced_at", "last_accessed_at", "created_at")) {
        val value = row.doubleOrNull(key)
        if (value != null && value != 0.0) return value
    }
    return 0.0
}

/** 这条记忆现在的强度（0 到 1）。[now] 是秒。 */
fun retention(row: Row, now: Double): Double {
    val days = maxOf(0.0, now - reinforcedTime(row)) / DAY_SECONDS
    return exp(-days / stabilityOf(row))
}

/** 巩固一次之后的稳定度。 */
fun reinforcedStability(stability: Double, strength: Double, gain: Double): Double =
    (stability * (1.0 + gain * (1.0 - strength.coerceIn(0.0, 1.0)))).coerceIn(MIN_STABILITY_DAYS, MAX_STABILITY_DAYS)

// ---- 想起来的时候怎么打分 ----

/**
 * 分数 = 字面 × 字面的权重 + 重要 × … + 可信 × … + 新近 × … + 强度 × … + 情绪 × …
 *
 * 手机上还没有向量（按意思想起来），只按字面找：数值和电脑版「没有配向量模型」时用的一样。
 */
data class RecallWeights(
    val literal: Double = 0.55,
    val importance: Double = 0.2,
    val confidence: Double = 0.15,
    val recency: Double = 0.1,
    /** 记忆强度 */
    val strength: Double = 0.1,
    /** 情绪强度 */
    val emotion: Double = 0.05,
)
