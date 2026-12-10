package ati.core.actions

import ati.core.agent.CAPABILITY_LEVELS
import ati.core.agent.capabilitiesUpTo
import ati.core.body.BodyListener
import ati.core.body.InlineState
import ati.core.body.PictureError
import ati.core.body.normalizeRows
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** 给选项、画小图、收回（L2）：照电脑版的 actions/interaction.py。 */
class InteractionTest {

    private fun rig(limits: Limits = Limits()): Rig =
        Rig(limits = limits, table = DEFAULT_PERMISSIONS + INTERACTION_PERMISSIONS).also { registerInteractionActions(it.registry) }

    /** 用户点了以后交出去的消息 */
    private fun heard(rig: Rig): MutableList<String> {
        val messages = mutableListOf<String>()
        rig.body.addListener(object : BodyListener {
            override fun userMessage(text: String) {
                messages.add(text)
            }
        })
        return messages
    }

    @Test
    fun `放选项 一项一行 点了一项交出去一条程序写的消息`() {
        val rig = rig()
        val messages = heard(rig)
        val result = rig.one("""{"action": "offer_choices", "params": {"options": ["好", " 不好 "]}}""")
        assertEquals(Status.OK, result.status)
        val id = result.data!!["choice_id"] as Int
        assertEquals(listOf("好", "不好"), result.data!!["options"])
        assertEquals(0, result.data!!["withdrew_previous"])
        assertEquals("[ 好 ]\n[ 不好 ]\n", rig.screen)
        assertEquals(InlineState.OPEN, rig.body.inlineState(id, 1))

        assertTrue(rig.body.choose(id, 1))
        assertEquals(listOf("（点了你给的选项「不好」）"), messages)
        assertEquals(InlineState.CHOSEN, rig.body.inlineState(id, 1))
        assertEquals(InlineState.CLOSED, rig.body.inlineState(id, 0))
        assertNull(rig.body.current)
        // 点过了就不能再点
        assertTrue(!rig.body.choose(id, 0))
        assertEquals(1, messages.size)
    }

    @Test
    fun `选项和前后的字各是各的段`() {
        val rig = rig()
        rig.run("""[{"action": "append_text", "params": {"text": "选一个"}},
            {"action": "offer_choices", "params": {"options": ["甲", "乙"]}}]""")
        val segments = rig.body.transcript.snapshot()
        assertEquals("选一个\n", segments.first().text)
        val tagged = segments.filter { it.tag != null }
        assertEquals(listOf("[ 甲 ]", "[ 乙 ]"), tagged.map { it.text })
        assertEquals(listOf(0, 1), tagged.map { it.tag!!.index })
    }

    @Test
    fun `暂停时点了不交出去 选项留着`() {
        val rig = rig()
        val messages = heard(rig)
        val id = rig.one("""{"action": "offer_choices", "params": {"options": ["好"]}}""").data!!["choice_id"] as Int
        rig.body.setPaused(true)
        assertTrue(!rig.body.choose(id, 0))
        assertTrue(messages.isEmpty())
        assertTrue("暂停期间点了也不会有回应" in rig.screen)
        assertEquals(InlineState.OPEN, rig.body.inlineState(id, 0))
        rig.body.setPaused(false)
        assertTrue(rig.body.choose(id, 0))
        assertEquals(listOf("（点了你给的选项「好」）"), messages)
    }

    @Test
    fun `选项太多 太长 重复的不收`() {
        val rig = rig()
        val many = rig.one("""{"action": "offer_choices", "params": {"options": ["1", "2", "3", "4", "5", "6", "7"]}}""")
        assertEquals(Codes.OUT_OF_RANGE, many.code)
        assertTrue("最多 6 项" in many.message)
        val long = rig.one("""{"action": "offer_choices", "params": {"options": ["${"字".repeat(21)}"]}}""")
        assertEquals(Codes.OUT_OF_RANGE, long.code)
        val twice = rig.one("""{"action": "offer_choices", "params": {"options": ["好", "好"]}}""")
        assertEquals(Codes.INVALID_PARAMS, twice.code)
        assertTrue("重复" in twice.message)
        val empty = rig.one("""{"action": "offer_choices", "params": {"options": []}}""")
        assertEquals(Codes.INVALID_PARAMS, empty.code)
        val newline = rig.one("""{"action": "offer_choices", "params": {"options": ["好\n不好"]}}""")
        assertEquals(Codes.INVALID_PARAMS, newline.code)
        assertEquals("", rig.screen)
    }

    @Test
    fun `新放的可以点的东西收回还开着的 不能点的图不收`() {
        val rig = rig()
        val first = rig.one("""{"action": "offer_choices", "params": {"options": ["好"]}}""").data!!["choice_id"] as Int
        val still = rig.one("""{"action": "draw_picture", "params": {"rows": ["1"], "colors": ["#ff0000"]}}""")
        assertEquals(0, still.data!!["withdrew_previous"])
        assertEquals(false, still.data!!["clickable"])
        assertEquals(InlineState.STILL, rig.body.inlineState(still.data!!["picture_id"] as Int, 0))
        assertEquals(InlineState.OPEN, rig.body.inlineState(first, 0))

        val second = rig.one("""{"action": "draw_picture", "params": {"rows": ["11", "1"], "colors": ["#FF0000"], "clickable": true, "label": "小房子"}}""")
        assertEquals(Status.OK, second.status)
        assertEquals(1, second.data!!["withdrew_previous"])
        assertEquals(2, second.data!!["width"])
        assertEquals(InlineState.CLOSED, rig.body.inlineState(first, 0))
        val pictureId = second.data!!["picture_id"] as Int
        val picture = rig.body.transcript.snapshot().last { it.tag?.id == pictureId }.tag!!.picture!!
        assertEquals(listOf("11", "1."), picture.rows)
        assertEquals("#ff0000", picture.colorAt(0, 1))
        assertNull(picture.colorAt(1, 1))

        val messages = heard(rig)
        assertTrue(rig.body.choose(pictureId, 0))
        assertEquals(listOf("（点了你画的图「小房子」）"), messages)
    }

    @Test
    fun `收回 收回了几个如实说`() {
        val rig = rig()
        assertEquals(0, rig.one("""{"action": "withdraw_choices"}""").data!!["withdrawn"])
        val id = rig.one("""{"action": "offer_choices", "params": {"options": ["好"]}}""").data!!["choice_id"] as Int
        assertEquals(1, rig.one("""{"action": "withdraw_choices"}""").data!!["withdrawn"])
        assertEquals(InlineState.CLOSED, rig.body.inlineState(id, 0))
        assertTrue(!rig.body.choose(id, 0))
    }

    @Test
    fun `清空窗口 开着的选项也没了`() {
        val rig = rig()
        val id = rig.one("""{"action": "offer_choices", "params": {"options": ["好"]}}""").data!!["choice_id"] as Int
        rig.one("""{"action": "clear_text"}""")
        assertNull(rig.body.current)
        assertTrue(!rig.body.choose(id, 0))
    }

    @Test
    fun `格子写错了 图太大了 说清楚`() {
        val rig = rig(Limits(maxPictureSize = 4))
        val badCell = rig.one("""{"action": "draw_picture", "params": {"rows": ["12"], "colors": ["#ff0000"]}}""")
        assertEquals(Codes.INVALID_PARAMS, badCell.code)
        assertTrue("不认识的格子「2」" in badCell.message)
        val blank = rig.one("""{"action": "draw_picture", "params": {"rows": ["..", ""], "colors": ["#ff0000"]}}""")
        assertTrue("至少要涂一格" in blank.message)
        val big = rig.one("""{"action": "draw_picture", "params": {"rows": ["11111"], "colors": ["#ff0000"]}}""")
        assertEquals(Codes.OUT_OF_RANGE, big.code)
        assertTrue("5×1" in big.message)
        val badColor = rig.one("""{"action": "draw_picture", "params": {"rows": ["1"], "colors": ["red"]}}""")
        assertEquals(Codes.INVALID_PARAMS, badColor.code)
        val badFlag = rig.one("""{"action": "draw_picture", "params": {"rows": ["1"], "colors": ["#ff0000"], "clickable": "yes"}}""")
        assertEquals(Codes.INVALID_PARAMS, badFlag.code)
        assertEquals("", rig.screen)
        assertFailsWith<PictureError> { normalizeRows(emptyList(), 1) }
    }

    @Test
    fun `用户关掉的不让用`() {
        val rig = Rig(table = DEFAULT_PERMISSIONS + INTERACTION_PERMISSIONS + (OFFER_CHOICES to false))
            .also { registerInteractionActions(it.registry) }
        assertEquals(Codes.PERMISSION_DENIED, rig.one("""{"action": "offer_choices", "params": {"options": ["好"]}}""").code)
    }

    @Test
    fun `能力等级 在 L2 L1 没有`() {
        val l2 = CAPABILITY_LEVELS.first { it.key == "L2" }.capabilities
        assertTrue(INTERACTION_ACTION_NAMES.all { it in l2 })
        assertTrue(INTERACTION_ACTION_NAMES.none { it in capabilitiesUpTo("L1") })
    }
}
