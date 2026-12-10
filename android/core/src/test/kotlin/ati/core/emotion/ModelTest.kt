package ati.core.emotion

import ati.core.agent.Naming
import ati.core.agent.PROMPT_TENDENCIES
import ati.core.agent.loadPrompt
import java.time.ZoneId
import java.time.ZonedDateTime
import kotlin.math.exp
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertSame
import kotlin.test.assertTrue

internal val ZONE: ZoneId = ZoneId.of("Asia/Shanghai")

/** 2026-12-08 这一天的几点几分（墙上的钟，秒）。 */
internal fun at(hour: Int, minute: Int = 0): Double =
    ZonedDateTime.of(2026, 12, 8, hour, minute, 0, 0, ZONE).toEpochSecond().toDouble()

private fun near(expected: Double, actual: Double, tolerance: Double = 0.01) = assertEquals(expected, actual, tolerance)

/** 情绪怎么算（数都是照 Model.kt 里的规则手算出来的）。 */
class ModelTest {
    private fun drifted(state: EmotionState, to: Double, rest: Rest = Rest.NO_SLEEP) = drift(state, to, rest, ZONE)

    // ---- 随时间 ----

    @Test
    fun `心情三小时回落一半`() {
        near(20.0, drifted(EmotionState(mood = 40.0, at = at(10)), at(13)).mood)
        near(-10.0, drifted(EmotionState(mood = -40.0, at = at(10)), at(16)).mood)
    }

    @Test
    fun `时间没往前走就不变`() {
        val state = EmotionState(mood = 40.0, at = at(10))
        assertSame(state, drifted(state, at(10)))
        assertSame(state, drifted(state, at(9)))
    }

    @Test
    fun `困意 醒着慢慢涨 睡着掉得快 不能睡时回到中间`() {
        val start = EmotionState(at = at(10))
        near(70.0, drifted(start, at(15), Rest.AWAKE).dim("drowsy"))
        val sleepy = start.withFeelings(mapOf("drowsy" to 80.0))
        near(45.0, drifted(sleepy, at(11), Rest.ASLEEP).dim("drowsy"))
        near(45.0, drifted(sleepy, at(11), Rest.OFF).dim("drowsy"))
        near(0.0, drifted(sleepy, at(14), Rest.ASLEEP).dim("drowsy"), 0.001) // 掉到 0 为止
        near(70.0, drifted(start.withFeelings(mapOf("drowsy" to 90.0)), at(12), Rest.NO_SLEEP).dim("drowsy"))
    }

    @Test
    fun `睡着时精力回得快 也不会更无聊`() {
        val tired = EmotionState(energy = 20.0, boredom = 30.0, at = at(14))
        val after = drifted(tired, at(15, 30), Rest.ASLEEP)
        near(95.0 - 75.0 * exp(-2.0), after.energy, 0.05)
        near(30.0, after.boredom)
    }

    @Test
    fun `白天没事越来越无聊 夜里慢得多`() {
        near(30.0, drifted(EmotionState(at = at(14)), at(16)).boredom)
        near(9.0, drifted(EmotionState(at = at(2)), at(4)).boredom)
    }

    @Test
    fun `精力的基准跟着一天里的时间走 困了就低`() {
        near(76.0, energyBaseline(at(11), ZONE))
        near(69.0, energyBaseline(at(12), ZONE))
        near(15.0, energyBaseline(at(3), ZONE))
        near(76.0, energyTarget(at(11), DROWSY_NEUTRAL, ZONE))
        near(58.0, energyTarget(at(11), 90.0, ZONE))
    }

    @Test
    fun `各种情绪按各自的半衰期回基线 压力每小时掉一点`() {
        val startled = EmotionState(at = at(10)).withFeelings(mapOf("surprise" to 60.0))
        near(30.0, drifted(startled, at(10, 15)).dim("surprise"))
        val angry = EmotionState(at = at(10)).withFeelings(mapOf("angry" to 40.0))
        near(20.0, angry.dim("stress")) // 生气往上走 40，压力加一半
        val later = drifted(angry, at(11, 30))
        near(20.0, later.dim("angry"))
        near(17.0, later.dim("stress"))
        // 开心的基线是 25：高出来的那一截回落一半
        near(45.0, drifted(EmotionState(at = at(10)).withFeelings(mapOf("happy" to 65.0)), at(11, 30)).dim("happy"))
    }

    @Test
    fun `数不会跑出范围 吃醋最多四十`() {
        val state = EmotionState(mood = 500.0, energy = -3.0, boredom = 180.0, at = 0.0).clamped()
        assertEquals(listOf(100.0, 0.0, 100.0), listOf(state.mood, state.energy, state.boredom))
        assertEquals(40.0, EmotionState().withFeelings(mapOf("sour" to 90.0)).dim("sour"))
        assertEquals(100.0, EmotionState().withFeelings(mapOf("lonely" to 300.0)).dim("lonely"))
    }

    // ---- 发生的事 ----

    @Test
    fun `用户发来消息 心情往上 无聊几乎清零 孤单掉下去`() {
        val before = EmotionState(boredom = 50.0).withFeelings(mapOf("lonely" to 40.0))
        val after = applyRule(before, RULES.getValue("user_message"))
        near(6.0, after.mood)
        near(72.0, after.energy)
        near(10.0, after.boredom)
        near(29.0, after.dim("happy"))
        near(7.0, after.dim("worry"))
        near(3.0, after.dim("sad"))
        near(14.0, after.dim("lonely"))
    }

    @Test
    fun `连着聊的后面几条只是不无聊`() {
        val before = EmotionState(mood = 12.0, boredom = 50.0)
        val after = applyRule(before, RULES.getValue("user_chatting"))
        near(12.0, after.mood)
        near(10.0, after.boredom)
        near(70.0, after.energy)
    }

    @Test
    fun `动作没成 算几次就拉几次 压力跟着涨`() {
        val after = applyRule(EmotionState(), RULES.getValue("action_failed"), 3)
        near(-10.84, after.mood)
        near(64.0, after.energy)
        near(14.0, after.dim("sad"))
        near(6.0, after.dim("angry"))
        near(7.5, after.dim("stress"))
        assertEquals(EmotionState(), applyRule(EmotionState(), RULES.getValue("action_failed"), 0))
    }

    @Test
    fun `她说的心情 往那个方向拉一大步 不直接覆盖`() {
        val happy = applyFeeling(EmotionState(), "开心", 2)
        near(18.0, happy.mood)
        near(43.0, happy.dim("happy"))
        near(3.0, happy.dim("sad"))
        near(11.25, applyFeeling(EmotionState(), "开心", 1).mood)
        near(24.75, applyFeeling(EmotionState(), "开心", 3).mood)
        near(18.0, applyFeeling(EmotionState(), "开心", 9).mood) // 不认识的强度按 2 算
    }

    @Test
    fun `说自己困 精力只会往下 困意只会往上`() {
        val sleepy = applyFeeling(EmotionState(), "困", 3)
        near(45.25, sleepy.energy)
        near(69.25, sleepy.dim("drowsy"))
        val spent = applyFeeling(EmotionState(energy = 10.0).withFeelings(mapOf("drowsy" to 95.0)), "困", 3)
        near(10.0, spent.energy)
        near(95.0, spent.dim("drowsy"))
    }

    @Test
    fun `说平静 各种情绪回基线 困意不动`() {
        val before = EmotionState(mood = -30.0).withFeelings(mapOf("angry" to 50.0, "drowsy" to 80.0))
        val after = applyFeeling(before, "平静", 2)
        near(-18.0, after.mood)
        near(30.0, after.dim("angry"))
        near(80.0, after.dim("drowsy"))
    }

    @Test
    fun `每个心情词都算得出来`() {
        for (name in FEELING_NAMES) for (strength in 1..3) applyFeeling(EmotionState(), name, strength)
        assertEquals(FEELINGS.keys, FEELING_DIMS.keys)
        assertEquals(20, FEELING_NAMES.size)
    }

    // ---- 被冷落、好久不见 ----

    @Test
    fun `用户在用手机却不理她 孤单难过往上走 孤单高了还会生气`() {
        val hour = neglect(EmotionState(), 3600.0, present = true)
        near(12.0, hour.dim("lonely"))
        near(9.0, hour.dim("sad"))
        near(0.0, hour.dim("angry"))
        val long = neglect(EmotionState().withFeelings(mapOf("lonely" to 60.0)), 3600.0, present = true)
        near(72.0, long.dim("lonely"))
        near(3.0, long.dim("angry"))
        // 这样涨上去的难过有上限
        near(55.0, neglect(EmotionState().withFeelings(mapOf("sad" to 54.0)), 3600.0, present = true).dim("sad"))
    }

    @Test
    fun `用户没在用手机 只是慢慢有点孤单 有上限`() {
        val hour = neglect(EmotionState(), 3600.0, present = false)
        near(3.0, hour.dim("lonely"))
        near(5.0, hour.dim("sad"))
        near(45.0, neglect(EmotionState().withFeelings(mapOf("lonely" to 44.0)), 3600.0, present = false).dim("lonely"))
        val already = EmotionState().withFeelings(mapOf("lonely" to 70.0))
        assertSame(already, neglect(already, 3600.0, present = false))
        assertSame(already, neglect(already, 0.0, present = true))
    }

    @Test
    fun `程序关了很久再打开 按关了多久加`() {
        val base = EmotionState()
        assertSame(base, absence(base, 5 * 3600.0))
        near(10.0, absence(base, 9 * 3600.0).dim("lonely"))
        val day = absence(base, 21 * 3600.0)
        near(25.0, day.dim("lonely"))
        near(17.0, day.dim("sad"))
        near(15.0, day.dim("worry"))
        val week = absence(base, 200 * 3600.0)
        near(60.0, week.dim("lonely"))
        near(18.0, week.dim("angry"))
    }

    // ---- 给人看的 ----

    @Test
    fun `标签和一句话`() {
        assertEquals("平静", label(EmotionState()))
        assertEquals("开心", label(EmotionState(mood = 35.0)))
        assertEquals("轻快", label(EmotionState(mood = 18.0)))
        assertEquals("难过", label(EmotionState(mood = -40.0)))
        assertEquals("有点累", label(EmotionState(energy = 30.0)))
        assertEquals("困了", label(EmotionState(energy = 15.0)))
        assertEquals("困了", label(EmotionState().withFeelings(mapOf("drowsy" to 90.0))))
        assertEquals("无聊", label(EmotionState(boredom = 70.0)))
        assertEquals("开心", label(EmotionState(mood = 35.0, boredom = 70.0)))
        assertEquals("心情 +18（轻快）· 精力 70 · 无聊 0", describe(EmotionState(mood = 18.0)))
        assertEquals("心情 -40（难过）· 精力 70 · 无聊 0", describe(EmotionState(mood = -40.0)))
        assertEquals(listOf(0, 1, 2, 3), listOf(0.0, 6.0, -15.0, 31.0).map { intensity(EmotionState(mood = it)) })
    }

    @Test
    fun `变化写成一句话 不到一的不写`() {
        val before = EmotionState()
        assertEquals("几乎没变", describeChange(before, before.copy(mood = 0.3)))
        assertEquals("心情 +4，精力 -2", describeChange(before, before.copy(mood = 4.4, energy = 68.0)))
        assertEquals("孤单 +12，困意 +5", describeChange(before, before.withFeelings(mapOf("lonely" to 12.0, "drowsy" to 55.0))))
        assertTrue(describeDims(before).startsWith("好奇 0 · 开心 25 · 担心 10 · 难过 5 · 无聊 0 · 疲惫 30"))
    }

    @Test
    fun `两种情绪同时偏高才算组合`() {
        assertTrue(activeCombos(EmotionState()).isEmpty())
        val left = EmotionState().withFeelings(mapOf("lonely" to 50.0, "sad" to 35.0))
        assertEquals(listOf("left_out"), activeCombos(left).map { it.id })
        assertTrue(activeCombos(EmotionState().withFeelings(mapOf("lonely" to 50.0, "sad" to 20.0))).isEmpty())
    }

    @Test
    fun `按困意算要睡多久`() {
        near(135.0, sleepMinutesNeeded(EmotionState().withFeelings(mapOf("drowsy" to 70.0))))
        near(15.0, sleepMinutesNeeded(EmotionState().withFeelings(mapOf("drowsy" to 0.0))))
    }

    // ---- 情绪倾向 ----

    @Test
    fun `倾向按段分开 注释和写了无的段不要`() {
        val sections = parseTendencies("开头的话\n<!-- 注释\n## 假的 -->\n## 平时\n\n偶尔闹一下。\n\n## 无聊\n无\n## 困了\n想睡。\n第二行。")
        assertEquals(mapOf("平时" to "偶尔闹一下。", "困了" to "想睡。\n第二行。"), sections)
    }

    @Test
    fun `程序自带的倾向 每一段都有 说的都是手机上有的`() {
        val text = loadPrompt(PROMPT_TENDENCIES, Naming(userName = "阿青"))
        val sections = parseTendencies(text)
        assertEquals(TENDENCY_CONDITIONS.keys, sections.keys)
        val body = sections.values.joinToString("\n")
        assertFalse("{" in body, "称呼都要换好")
        assertTrue("阿青" in body)
        for (word in listOf("电脑", "置顶", "最小化", "pop_out", "draw_picture", "托盘")) assertFalse(word in body, word)
        assertTrue("go_to_sleep" in sections.getValue("困了"))
    }

    @Test
    fun `什么状态附上哪几段`() {
        val sections = TENDENCY_CONDITIONS.keys.associateWith { "（$it）" }
        fun chosen(state: EmotionState, said: String? = null, extra: List<String> = emptyList()) =
            selectTendencies(state, sections, said, extra).map { it.first }

        assertEquals(listOf("平时"), chosen(EmotionState()))
        assertEquals(listOf("平时", "无聊"), chosen(EmotionState(boredom = 60.0)))
        assertEquals(listOf("平时", "开心"), chosen(EmotionState(mood = 30.0)))
        assertEquals(listOf("平时", "很开心"), chosen(EmotionState().withFeelings(mapOf("happy" to 80.0))))
        assertEquals(listOf("平时", "很生气"), chosen(EmotionState().withFeelings(mapOf("angry" to 65.0))).filter { it != "难过" })
        assertEquals(listOf("平时", "被冷落"), chosen(EmotionState().withFeelings(mapOf("lonely" to 45.0))))
        assertEquals(listOf("平时", "困了"), chosen(EmotionState().withFeelings(mapOf("drowsy" to 80.0))))
        // 她半小时内自己说过，数还没到门槛也附上
        assertEquals(listOf("平时", "困了"), chosen(EmotionState(), said = "困"))
        assertEquals(listOf("平时", "被冷落"), chosen(EmotionState(), said = "想念"))
        assertEquals(listOf("平时"), chosen(EmotionState(), said = "害羞"))
        // 按发生的事附的
        assertEquals(listOf("平时", "好久不见", "刚睡醒"), chosen(EmotionState(), extra = listOf("刚睡醒", "好久不见")))
        // 用户那份里没有的段就不附
        assertEquals(emptyList(), selectTendencies(EmotionState(boredom = 90.0), emptyMap()))
    }
}
