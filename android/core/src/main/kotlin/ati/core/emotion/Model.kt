package ati.core.emotion

import java.time.Instant
import java.time.ZoneId
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.pow
import kotlin.math.roundToInt

/*
 * 情绪的数和规则（照电脑版的 emotion/model 重写）。只有计算，不碰数据库，也不调用模型。
 *
 * 思路借自 dsh-emotion（https://github.com/Fyue7/dsh-emotion，MIT 许可）：
 * 心情 mood（−100–100）和精力 energy（0–100）两个数；一件事把心情往一个目标值「拉」；
 * 心情会自己回到平静，精力会往一个基准值回；按心情的大小分强度，再给一个中文标签。
 *
 * 九种情绪和组合借自 dsh-emotion-state（https://github.com/zxl176463834/dsh-emotion-state，MIT 许可）：
 * 好奇、开心、担心、难过、无聊、疲惫、吃醋、生气、惊讶，各自有基线和半衰期；「压力」只给「焦躁」用；
 * 两种情绪同时过了各自的门槛算一个组合——组合不把名字告诉她，只说哪两种同时偏高、这种时候常见的样子。
 *
 * 电脑版自己加的两种，这里也有：
 * 「孤单」：用户在用手机却很久不理她、或者很久没打开程序，就往上走；用户理她了就掉下去一大半。
 * 「困意」（50 是不困不精神）：醒着慢慢涨，睡着了掉得快。精力的基准值跟着它走。
 * 程序没开着的那段时间按睡着算。她不能睡觉（能力没开放）时困意不涨，停在 50 附近。
 *
 * 和电脑版不一样的只有一处：电脑版的「用户在电脑前」，这里是「手机屏幕亮着并且解了锁」。
 * 电脑版里和手机上还没有的功能有关的规则（点选项、学东西、要东西、置顶被取消）没有搬。
 *
 * 时间都是墙上的钟，单位秒。
 */

const val MOOD_MIN = -100.0
const val MOOD_MAX = 100.0
const val INITIAL_ENERGY = 70.0

/** 心情的半衰期（秒）：什么都没发生时，三个小时回到一半 */
const val MOOD_HALF_LIFE = 3 * 3600.0

/** 精力往基准值回的时间常数（秒） */
const val ENERGY_TIME_CONSTANT = 3600.0

/** 没人理的时候无聊每小时涨多少（夜里精力基准低于 [NIGHT_ENERGY] 时只涨 [NIGHT_BOREDOM_FACTOR] 倍） */
const val BOREDOM_PER_HOUR = 15.0
const val NIGHT_ENERGY = 30.0
const val NIGHT_BOREDOM_FACTOR = 0.3

/** 时间流逝一次最多按多长算 */
const val MAX_DRIFT_SECONDS = 2 * 24 * 3600.0

/** 按时间计算时每一小步的长度（精力的基准值会随时间变） */
const val DRIFT_STEP = 600.0

/** 一天里精力的基准值：(几点, 基准)，中间线性插值。夜里低，上午和下午高，午后小小地低一点。 */
val ENERGY_BASELINE: List<Pair<Double, Double>> = listOf(
    0.0 to 25.0, 3.0 to 15.0, 6.0 to 20.0, 8.0 to 62.0, 11.0 to 76.0, 13.0 to 62.0,
    15.0 to 72.0, 19.0 to 70.0, 22.0 to 48.0, 24.0 to 25.0,
)

// ---- 困意和睡觉 ----

/** 不困也不特别精神的困意 */
const val DROWSY_NEUTRAL = 50.0

/** 醒着每小时涨多少困意 */
const val DROWSY_PER_HOUR_AWAKE = 4.0

/** 睡着每小时掉多少困意（熬到 100 也只要三个小时睡回来） */
const val DROWSY_PER_HOUR_ASLEEP = 35.0

/** 她不能睡觉时，困意回到 [DROWSY_NEUTRAL] 的半衰期（秒） */
const val DROWSY_NEUTRAL_HALF_LIFE = 2 * 3600.0

/** 困意每离开 [DROWSY_NEUTRAL] 一点，精力的基准值变多少 */
const val DROWSY_ENERGY_WEIGHT = 0.45

/** 睡着时精力往这个数回、回的时间常数（秒） */
const val ASLEEP_ENERGY = 95.0
const val ASLEEP_ENERGY_TIME_CONSTANT = 45 * 60.0

/** 这段时间里她是什么状态 */
enum class Rest {
    /** 醒着（困意慢慢涨） */
    AWAKE,

    /** 睡着（困意掉得快，精力回得快，不无聊） */
    ASLEEP,

    /** 程序没开着（困意按睡着算，别的照旧） */
    OFF,

    /** 她不能睡觉（困意回到不困不精神） */
    NO_SLEEP,
}

// ---- 被冷落和好久不见 ----

/** 用户在用手机却不理她：每小时孤单、难过各涨多少；孤单到 [NEGLECT_ANGRY_FROM] 以后，生气每小时涨多少 */
const val NEGLECT_LONELY_PER_HOUR = 12.0
const val NEGLECT_SAD_PER_HOUR = 4.0
const val NEGLECT_ANGRY_PER_HOUR = 3.0
const val NEGLECT_ANGRY_FROM = 55.0

/** 这样涨上去的难过、生气最多到多少（再往上要她自己说） */
const val NEGLECT_SAD_MAX = 55.0
const val NEGLECT_ANGRY_MAX = 40.0

/** 用户没在用手机、只是没人理：孤单每小时涨多少、最多涨到多少 */
const val ALONE_LONELY_PER_HOUR = 3.0
const val ALONE_LONELY_MAX = 45.0

/** 程序关了多久再打开，各加多少。取满足的最后一档 */
class AbsenceTier(val hours: Double, val lonely: Double, val sad: Double, val angry: Double, val worry: Double)

val ABSENCE_TIERS: List<AbsenceTier> = listOf(
    AbsenceTier(8.0, 10.0, 0.0, 0.0, 0.0),
    AbsenceTier(20.0, 25.0, 12.0, 0.0, 5.0),
    AbsenceTier(72.0, 45.0, 25.0, 10.0, 10.0),
    AbsenceTier(168.0, 60.0, 35.0, 18.0, 15.0),
)

/** 她自己说心情时可以选的词：心情的目标、精力的目标（没有为 null）、无聊的目标（没有为 null） */
class FeelingTarget(val mood: Double, val energy: Double? = null, val boredom: Double? = null)

val FEELINGS: Map<String, FeelingTarget> = linkedMapOf(
    "开心" to FeelingTarget(45.0),
    "轻快" to FeelingTarget(25.0),
    "兴奋" to FeelingTarget(40.0, 80.0, 0.0),
    "好奇" to FeelingTarget(15.0, null, 10.0),
    "害羞" to FeelingTarget(10.0),
    "平静" to FeelingTarget(0.0),
    "无聊" to FeelingTarget(-5.0, null, 75.0),
    "想念" to FeelingTarget(-10.0, null, 50.0),
    "孤单" to FeelingTarget(-20.0),
    "累" to FeelingTarget(-5.0, 20.0),
    "困" to FeelingTarget(-3.0, 25.0),
    "不安" to FeelingTarget(-20.0),
    "低落" to FeelingTarget(-30.0),
    "委屈" to FeelingTarget(-30.0),
    "烦" to FeelingTarget(-25.0),
    "生气" to FeelingTarget(-40.0),
    "担心" to FeelingTarget(-15.0),
    "难过" to FeelingTarget(-35.0),
    "吃醋" to FeelingTarget(-15.0),
    "惊讶" to FeelingTarget(0.0),
)
val FEELING_NAMES: List<String> = FEELINGS.keys.toList()

/** 她说的强度（1–3）各往她说的方向拉多大一步。不直接改成她说的值：规则照样起作用。 */
val FEELING_STEP: Map<Int, Double> = mapOf(1 to 0.25, 2 to 0.4, 3 to 0.55)

// ---- 各种情绪 ----

/** 存下来的几种（无聊、疲惫不在这里：无聊是 boredom，疲惫是 100 − 精力） */
val STORED: List<String> = listOf(
    "curious", "happy", "worry", "sad", "sour", "angry", "surprise", "stress", "lonely", "drowsy",
)

/** 雷达图上的十种 */
val RADAR: List<String> = listOf(
    "curious", "happy", "worry", "sad", "bored", "spent", "sour", "angry", "surprise", "lonely",
)

private val SPECIAL_DIMS = setOf("stress", "drowsy")

val DIM_LABEL: Map<String, String> = mapOf(
    "curious" to "好奇", "happy" to "开心", "worry" to "担心", "sad" to "难过", "bored" to "无聊",
    "spent" to "疲惫", "sour" to "吃醋", "angry" to "生气", "surprise" to "惊讶", "stress" to "压力",
    "lonely" to "孤单", "drowsy" to "困意",
)

/** 基线（什么都不发生时回到这里） */
val DIM_BASE: Map<String, Double> = mapOf(
    "curious" to 0.0, "happy" to 25.0, "worry" to 10.0, "sad" to 5.0, "sour" to 0.0, "angry" to 0.0,
    "surprise" to 0.0, "stress" to 0.0, "lonely" to 0.0, "drowsy" to DROWSY_NEUTRAL,
)

/** 半衰期（分钟） */
val DIM_HALF_MINUTES: Map<String, Double> = mapOf(
    "curious" to 90.0, "happy" to 90.0, "worry" to 210.0, "sad" to 240.0, "sour" to 210.0, "angry" to 90.0,
    "surprise" to 15.0, "lonely" to 180.0,
)

/** 每种最多多少（吃醋满格只有 40） */
fun dimMax(name: String): Double = if (name == "sour") 40.0 else 100.0

/** 压力：难过、担心、生气每往上走 1，压力加多少；自己每小时掉多少 */
const val STRESS_INFLOW = 0.5
const val STRESS_DECAY_PER_HOUR = 2.0
private val STRESS_SOURCES = listOf("sad", "worry", "angry")

/** 她说的心情词让哪几种情绪往哪个值去。「平静」让所有情绪回到基线。 */
val FEELING_DIMS: Map<String, Map<String, Double>> = mapOf(
    "开心" to mapOf("happy" to 70.0, "sad" to 0.0, "angry" to 0.0),
    "轻快" to mapOf("happy" to 45.0),
    "兴奋" to mapOf("happy" to 70.0, "surprise" to 50.0, "curious" to 40.0, "sad" to 0.0),
    "好奇" to mapOf("curious" to 70.0),
    "害羞" to mapOf("happy" to 35.0, "surprise" to 20.0),
    "平静" to emptyMap(), // 特别处理：所有情绪回到基线
    "无聊" to mapOf("curious" to 0.0),
    "想念" to mapOf("worry" to 35.0, "sad" to 20.0, "happy" to 20.0, "lonely" to 45.0),
    "孤单" to mapOf("lonely" to 65.0, "sad" to 30.0, "happy" to 15.0),
    "累" to mapOf("drowsy" to 70.0),
    "困" to mapOf("drowsy" to 85.0),
    "不安" to mapOf("worry" to 60.0, "happy" to 15.0),
    "低落" to mapOf("sad" to 55.0, "happy" to 10.0),
    "委屈" to mapOf("sad" to 55.0, "angry" to 40.0, "happy" to 10.0),
    "烦" to mapOf("angry" to 35.0, "happy" to 15.0),
    "生气" to mapOf("angry" to 70.0, "happy" to 10.0),
    "担心" to mapOf("worry" to 65.0, "happy" to 20.0),
    "难过" to mapOf("sad" to 65.0, "happy" to 10.0),
    "吃醋" to mapOf("sour" to 35.0),
    "惊讶" to mapOf("surprise" to 70.0),
)

fun baseFeelings(): List<Double> = STORED.map { DIM_BASE.getValue(it) }

/** 两种情绪同时过了门槛。[name] 只在情绪页里给用户看；[look] 是这种时候常见的样子（给她参考，不是要求）。 */
class Combo(val id: String, val name: String, val a: String, val b: String, val minA: Double, val minB: Double, val look: String)

val COMBOS: List<Combo> = listOf(
    Combo("jealous", "嫉妒", "sour", "sad", 40.0, 40.0, "心里有点酸，又不太想说破"),
    Combo("heartache", "心疼", "worry", "sad", 28.0, 28.0, "说话容易变软，想照顾对方"),
    Combo("aggrieved", "委屈", "sad", "angry", 28.0, 28.0, "话少、收着，不太想解释"),
    Combo("irk", "烦躁", "spent", "angry", 50.0, 10.0, "没什么耐心，话变短，不想铺垫"),
    Combo("numb", "麻木", "spent", "bored", 50.0, 50.0, "不想动脑，只想回最短的"),
    Combo("pep", "来劲", "happy", "curious", 50.0, 50.0, "话会多起来，想接着往下做"),
    Combo("sulk", "赌气", "angry", "sour", 30.0, 20.0, "话里容易带点刺"),
    Combo("fidget", "焦躁", "stress", "worry", 50.0, 40.0, "坐不住，想把事情早点定下来"),
    Combo("left_out", "被冷落", "lonely", "sad", 40.0, 30.0, "想被注意到，又不太想先开口"),
    Combo("pout", "闹别扭", "lonely", "angry", 40.0, 25.0, "想让对方来哄，可能故意不理人"),
    Combo("clingy", "想找人", "lonely", "bored", 40.0, 50.0, "想弄出点动静，让对方看过来"),
)

/** 一件事怎样改变情绪。 */
class Rule(
    val moodTarget: Double = 0.0,
    val moodPull: Double = 0.0,
    val energy: Double = 0.0,
    /** 无聊留下的比例 */
    val boredomKeep: Double = 1.0,
    /** 各种情绪加多少 */
    val feelings: List<Pair<String, Double>> = emptyList(),
    /** 孤单留下的比例（有人理她了就掉下去） */
    val lonelyKeep: Double = 1.0,
)

/** 生活里的事。数值和电脑版一样。 */
val RULES: Map<String, Rule> = mapOf(
    // 用户发来消息：心情往上，无聊几乎清零，精神一点。一段时间里连着聊只算第一条，后面的用 user_chatting
    "user_message" to Rule(6.0, 0.08, 2.0, 0.2, listOf("happy" to 4.0, "worry" to -3.0, "sad" to -2.0), 0.35),
    // 连着聊时的后面几条：只是不无聊，心情怎么变由她自己说
    "user_chatting" to Rule(0.0, 0.0, 0.0, 0.2, emptyList(), 0.35),
    // 用户晃窗口、连点窗口、按住窗口、把窗口重新打开：被注意到了，有点意外
    "user_window" to Rule(3.0, 0.05, 0.0, 0.6, listOf("surprise" to 25.0, "happy" to 2.0), 0.6),
    // 一个动作被拒绝、无效或者出错（一轮里最多算三次）
    "action_failed" to Rule(-4.0, 0.1, -2.0, 1.0, listOf("sad" to 3.0, "angry" to 2.0)),
    // 这一轮没能回应（模型出错、输出一直不对）
    "turn_failed" to Rule(-6.0, 0.1, -3.0, 1.0, listOf("sad" to 5.0, "worry" to 5.0)),
    // 没睡够就被弄醒了：吓一跳，有点起床气
    "woken_early" to Rule(-4.0, 0.08, 0.0, 1.0, listOf("surprise" to 20.0, "angry" to 8.0)),
    // 睡够了自己醒的：心情好一点，不无聊
    "slept_well" to Rule(6.0, 0.08, 0.0, 0.3, listOf("happy" to 6.0)),
)

/** 上一条消息之后这么久之内又发来消息，算「连着聊」 */
const val CHAT_STRETCH_SECONDS = 30 * 60.0

/** 每在窗口里说一段话，精力少一点（一轮最多算四段） */
const val SPEAK_ENERGY = -1.0
const val MAX_SPEAK_COUNTED = 4
const val MAX_FAILURES_COUNTED = 3

fun clamp(value: Double, low: Double, high: Double): Double = maxOf(low, minOf(high, value))

/** dsh-emotion 的拉法。 */
fun pull(value: Double, target: Double, strength: Double): Double = value + target - value * strength

/** 这个时刻精力的基准值（只看一天里的时间）。 */
fun energyBaseline(at: Double, zone: ZoneId = ZoneId.systemDefault()): Double {
    val moment = Instant.ofEpochMilli((at * 1000).toLong()).atZone(zone)
    val hour = moment.hour + moment.minute / 60.0 + moment.second / 3600.0
    for (index in 0 until ENERGY_BASELINE.size - 1) {
        val (h1, v1) = ENERGY_BASELINE[index]
        val (h2, v2) = ENERGY_BASELINE[index + 1]
        if (hour in h1..h2) return v1 + (v2 - v1) * (hour - h1) / (h2 - h1)
    }
    return ENERGY_BASELINE.last().second
}

/** 醒着时精力往哪个数回：一天里这个时刻的基准，再按困意加减。 */
fun energyTarget(at: Double, drowsy: Double = DROWSY_NEUTRAL, zone: ZoneId = ZoneId.systemDefault()): Double =
    clamp(energyBaseline(at, zone) + DROWSY_ENERGY_WEIGHT * (DROWSY_NEUTRAL - drowsy), 5.0, 100.0)

data class EmotionState(
    val mood: Double = 0.0,
    val energy: Double = INITIAL_ENERGY,
    val boredom: Double = 0.0,
    /** 这组数对应的时刻（墙上的钟，秒） */
    val at: Double = 0.0,
    /** 存下来的各种情绪，顺序同 [STORED] */
    val feelings: List<Double> = baseFeelings(),
) {
    fun clamped(): EmotionState = copy(
        mood = clamp(mood, MOOD_MIN, MOOD_MAX),
        energy = clamp(energy, 0.0, 100.0),
        boredom = clamp(boredom, 0.0, 100.0),
        feelings = STORED.mapIndexed { index, name -> clamp(feelings[index], 0.0, dimMax(name)) },
    )

    /** 各种情绪（和压力、困意）里的一种。 */
    fun dim(name: String): Double = when (name) {
        "bored" -> boredom
        "spent" -> 100.0 - energy
        else -> feelings[STORED.indexOf(name)]
    }

    /** 改几种存下来的情绪；难过、担心、生气往上走时，压力跟着加。 */
    fun withFeelings(values: Map<String, Double>): EmotionState {
        val current = LinkedHashMap<String, Double>()
        STORED.forEachIndexed { index, name -> current[name] = feelings[index] }
        val rise = STRESS_SOURCES.sumOf { name -> values[name]?.let { maxOf(0.0, it - current.getValue(name)) } ?: 0.0 }
        for ((name, value) in values) if (name in current) current[name] = value
        if (rise > 0.0 && "stress" !in values) current["stress"] = current.getValue("stress") + rise * STRESS_INFLOW
        return copy(feelings = STORED.map { current.getValue(it) }).clamped()
    }

    /** 两组数差了多少（各项差值里最大的那个）。 */
    fun distance(other: EmotionState): Double {
        var most = maxOf(abs(mood - other.mood), abs(energy - other.energy), abs(boredom - other.boredom))
        for (index in feelings.indices) most = maxOf(most, abs(feelings[index] - other.feelings[index]))
        return most
    }
}

/** 按现在的困意，大概要睡多久才不困（分钟）。 */
fun sleepMinutesNeeded(state: EmotionState): Double = state.dim("drowsy") / DROWSY_PER_HOUR_ASLEEP * 60.0 + 15.0

/** 什么都没发生，时间从 state.at 走到 [now]：心情回到平静，精力往基准值回，没人理就越来越无聊。 */
fun drift(state: EmotionState, now: Double, rest: Rest = Rest.NO_SLEEP, zone: ZoneId = ZoneId.systemDefault()): EmotionState {
    if (now <= state.at) return state
    val start = maxOf(state.at, now - MAX_DRIFT_SECONDS)
    val elapsed = now - state.at
    val mood = state.mood * 0.5.pow(elapsed / MOOD_HALF_LIFE)
    var energy = state.energy
    var boredom = state.boredom
    var drowsy = state.dim("drowsy")
    var at = start
    while (at < now) {
        val step = minOf(DRIFT_STEP, now - at)
        val hours = step / 3600.0
        drowsy = when (rest) {
            Rest.AWAKE -> drowsy + DROWSY_PER_HOUR_AWAKE * hours
            Rest.ASLEEP, Rest.OFF -> drowsy - DROWSY_PER_HOUR_ASLEEP * hours
            Rest.NO_SLEEP -> DROWSY_NEUTRAL + (drowsy - DROWSY_NEUTRAL) * 0.5.pow(step / DROWSY_NEUTRAL_HALF_LIFE)
        }
        drowsy = clamp(drowsy, 0.0, 100.0)
        val middle = at + step / 2
        if (rest == Rest.ASLEEP) {
            energy += (ASLEEP_ENERGY - energy) * (1 - exp(-step / ASLEEP_ENERGY_TIME_CONSTANT))
        } else {
            val target = energyTarget(middle, drowsy, zone)
            energy += (target - energy) * (1 - exp(-step / ENERGY_TIME_CONSTANT))
            val rate = BOREDOM_PER_HOUR * (if (energyBaseline(middle, zone) < NIGHT_ENERGY) NIGHT_BOREDOM_FACTOR else 1.0)
            boredom += rate * hours
        }
        at += step
    }
    val feelings = STORED.mapIndexed { index, name ->
        val value = state.feelings[index]
        when (name) {
            "stress" -> value - STRESS_DECAY_PER_HOUR * minOf(elapsed, MAX_DRIFT_SECONDS) / 3600.0
            "drowsy" -> drowsy
            else -> {
                val base = DIM_BASE.getValue(name)
                base + (value - base) * 0.5.pow(elapsed / (DIM_HALF_MINUTES.getValue(name) * 60))
            }
        }
    }
    return EmotionState(mood, energy, boredom, now, feelings).clamped()
}

/**
 * 这么久没人理她。[present]：用户这段时间在用手机（屏幕亮着、解了锁，却没理她）。
 * 在用手机却不理她：孤单、难过往上走，孤单高了还会有点生气；没在用：只是慢慢有点孤单。
 */
fun neglect(state: EmotionState, seconds: Double, present: Boolean): EmotionState {
    val hours = maxOf(0.0, seconds) / 3600.0
    if (hours == 0.0) return state
    val lonely = state.dim("lonely")
    val values = LinkedHashMap<String, Double>()
    if (present) {
        values["lonely"] = lonely + NEGLECT_LONELY_PER_HOUR * hours
        val sad = state.dim("sad")
        if (sad < NEGLECT_SAD_MAX) values["sad"] = minOf(NEGLECT_SAD_MAX, sad + NEGLECT_SAD_PER_HOUR * hours)
        val angry = state.dim("angry")
        if (lonely >= NEGLECT_ANGRY_FROM && angry < NEGLECT_ANGRY_MAX) {
            values["angry"] = minOf(NEGLECT_ANGRY_MAX, angry + NEGLECT_ANGRY_PER_HOUR * hours)
        }
    } else if (lonely < ALONE_LONELY_MAX) {
        values["lonely"] = minOf(ALONE_LONELY_MAX, lonely + ALONE_LONELY_PER_HOUR * hours)
    }
    return if (values.isEmpty()) state else state.withFeelings(values)
}

/** 程序关了这么久，又打开了：按 [ABSENCE_TIERS] 加孤单、难过、生气、担心。不到第一档就不变。 */
fun absence(state: EmotionState, seconds: Double): EmotionState {
    val hours = maxOf(0.0, seconds) / 3600.0
    val tier = ABSENCE_TIERS.lastOrNull { hours >= it.hours } ?: return state
    val deltas = listOf("lonely" to tier.lonely, "sad" to tier.sad, "angry" to tier.angry, "worry" to tier.worry)
    return state.withFeelings(deltas.filter { it.second != 0.0 }.associate { (name, delta) -> name to state.dim(name) + delta })
}

fun applyRule(state: EmotionState, rule: Rule, times: Int = 1): EmotionState {
    var mood = state.mood
    var energy = state.energy
    var boredom = state.boredom
    repeat(maxOf(0, times)) {
        if (rule.moodPull != 0.0) mood = pull(mood, rule.moodTarget, rule.moodPull)
        energy += rule.energy
        boredom *= rule.boredomKeep
    }
    var result = state.copy(mood = mood, energy = energy, boredom = boredom).clamped()
    if (times > 0 && (rule.feelings.isNotEmpty() || rule.lonelyKeep != 1.0)) {
        val values = LinkedHashMap<String, Double>()
        for ((name, delta) in rule.feelings) values[name] = result.dim(name) + delta * times
        if (rule.lonelyKeep != 1.0) values["lonely"] = result.dim("lonely") * rule.lonelyKeep.pow(times)
        result = result.withFeelings(values)
    }
    return result
}

/** 说这些词时，精力只会往下、困意只会往上 */
val TIRED_WORDS: Set<String> = setOf("累", "困")

/** 她说自己现在是什么心情：往那个方向拉一大步，不直接覆盖。[feeling] 必须是 [FEELING_NAMES] 里的。 */
fun applyFeeling(state: EmotionState, feeling: String, intensity: Int): EmotionState {
    val target = FEELINGS.getValue(feeling)
    val step = FEELING_STEP[intensity] ?: FEELING_STEP.getValue(2)
    val mood = state.mood + (target.mood - state.mood) * step
    var energy = if (target.energy == null) state.energy else state.energy + (target.energy - state.energy) * step
    val boredom = if (target.boredom == null) state.boredom else state.boredom + (target.boredom - state.boredom) * step
    if (feeling in TIRED_WORDS) energy = minOf(energy, state.energy) // 说自己累、困，不会反而更有精神
    var result = state.copy(mood = mood, energy = energy, boredom = boredom).clamped()
    // 「平静」不动困意：困不困不是心情，说平静不会让人睡够
    val targets = if (feeling == "平静") {
        STORED.filter { it !in SPECIAL_DIMS }.associateWith { DIM_BASE.getValue(it) }
    } else {
        FEELING_DIMS[feeling] ?: emptyMap()
    }
    if (targets.isNotEmpty()) {
        val values = LinkedHashMap<String, Double>()
        for ((name, goal) in targets) values[name] = result.dim(name) + (goal - result.dim(name)) * step
        if (feeling in TIRED_WORDS) values["drowsy"]?.let { values["drowsy"] = maxOf(it, result.dim("drowsy")) }
        result = result.withFeelings(values)
    }
    return result
}

/** 心情的强度（0–3）。 */
fun intensity(state: EmotionState): Int {
    val size = abs(state.mood)
    return if (size >= 30) 3 else if (size >= 12) 2 else if (size >= 5) 1 else 0
}

/** 一个中文标签。 */
fun label(state: EmotionState): String {
    if (state.energy <= 20 || state.dim("drowsy") >= 85) return "困了"
    if (state.boredom >= 60 && state.mood < 20) return "无聊"
    val mood = state.mood
    return when {
        mood >= 30 -> "开心"
        mood >= 12 -> "轻快"
        mood >= 5 -> "平和"
        mood > -5 -> if (state.energy <= 35) "有点累" else "平静"
        mood > -12 -> "有点低"
        mood > -30 -> "有点沉"
        else -> "难过"
    }
}

fun signed(value: Double): String {
    val number = value.roundToInt()
    return if (number > 0) "+$number" else "$number"
}

/** 「心情 +18（轻快）· 精力 62 · 无聊 10」 */
fun describe(state: EmotionState): String =
    "心情 ${signed(state.mood)}（${label(state)}）· 精力 ${state.energy.roundToInt()} · 无聊 ${state.boredom.roundToInt()}"

/** 「心情 +4，精力 −2」；变化不到 1 的不写。 */
fun describeChange(before: EmotionState, after: EmotionState): String {
    val parts = ArrayList<String>()
    for ((name, a, b) in listOf(
        Triple("心情", before.mood, after.mood),
        Triple("精力", before.energy, after.energy),
        Triple("无聊", before.boredom, after.boredom),
    )) {
        val delta = b.roundToInt() - a.roundToInt()
        if (delta != 0) parts.add("$name ${signed(delta.toDouble())}")
    }
    for (name in STORED) {
        if (name == "stress") continue
        val delta = after.dim(name).roundToInt() - before.dim(name).roundToInt()
        if (delta != 0) parts.add("${DIM_LABEL[name]} ${signed(delta.toDouble())}")
    }
    return parts.joinToString("，").ifEmpty { "几乎没变" }
}

/** 「好奇 12 · 开心 30 · …」（雷达图上的几种） */
fun describeDims(state: EmotionState): String =
    RADAR.joinToString(" · ") { "${DIM_LABEL[it]} ${state.dim(it).roundToInt()}" }

/** 现在同时过了门槛的组合，两种都超出门槛越多的越靠前。 */
fun activeCombos(state: EmotionState): List<Combo> =
    COMBOS.filter { state.dim(it.a) >= it.minA && state.dim(it.b) >= it.minB }
        .sortedByDescending { minOf(state.dim(it.a) - it.minA, state.dim(it.b) - it.minB) }
