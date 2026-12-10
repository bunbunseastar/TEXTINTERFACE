package ati.core.actions

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ParsePayloadTest {

    private fun bad(payload: Any?): String = assertFailsWith<ActionFormatError> { parseActionPayload(payload) }.message!!

    @Test
    fun `三种写法都认`() {
        val one = mapOf("action" to "clear_text")
        assertEquals(listOf(one), parseActionPayload("""{"action": "clear_text"}"""))
        assertEquals(listOf(one, one), parseActionPayload("""[{"action": "clear_text"}, {"action": "clear_text"}]"""))
        assertEquals(listOf(one), parseActionPayload("""{"actions": [{"action": "clear_text"}]}"""))
        assertEquals(emptyList(), parseActionPayload("[]"))
        assertEquals(emptyList(), parseActionPayload("""{"actions": []}"""))
    }

    @Test
    fun `已经解析好的对象也认`() {
        val one = mapOf("action" to "clear_text")
        assertEquals(listOf(one), parseActionPayload(one))
        assertEquals(listOf(one), parseActionPayload(listOf(one)))
        assertEquals(listOf(one), parseActionPayload(mapOf("actions" to listOf(one))))
    }

    @Test
    fun `最外层不对时说清楚`() {
        assertTrue("没有输入" in bad("   "))
        assertTrue("不是合法的 JSON" in bad("{oops"))
        assertTrue("最外层" in bad("42"))
        assertTrue("最外层" in bad("\"type_text\""))
        assertTrue("必须是数组" in bad("""{"actions": {"action": "clear_text"}}"""))
        assertTrue("不认识的键：next" in bad("""{"actions": [], "next": 1}"""))
        assertTrue("最外层" in bad(null))
    }

    @Test
    fun `太长 太多的不收`() {
        assertTrue("太长" in bad(" ".repeat(Hard.MAX_PAYLOAD_CHARS + 1)))
        val many = List(Hard.MAX_BATCH + 1) { mapOf("action" to "clear_text") }
        assertTrue("最多提交" in bad(many))
        assertEquals(Hard.MAX_BATCH, parseActionPayload(many.dropLast(1)).size)
    }

    @Test
    fun `列表里每一项写得对不对 这里不管 留给执行器逐条说`() {
        assertEquals(listOf(1L, "x", null), parseActionPayload("""[1, "x", null]"""))
    }
}

class RequestFormatTest {

    private fun bad(item: Any?): String = assertFailsWith<InvalidRequest> { toRequest(item) }.message!!

    @Test
    fun `只有 action 的也行 params 默认是空的`() {
        assertEquals(ActionRequest("observe_body"), toRequest(mapOf("action" to "observe_body")))
        assertEquals(
            ActionRequest("wait", mapOf("seconds" to 1L)),
            toRequest(mapOf("action" to "wait", "params" to mapOf("seconds" to 1L))),
        )
    }

    @Test
    fun `格式不对的各种情况`() {
        assertTrue("必须是对象" in bad("clear_text"))
        assertTrue("必须是对象" in bad(null))
        assertTrue("action：缺少" in bad(emptyMap<String, Any?>()))
        assertTrue("action：必须是文字" in bad(mapOf("action" to 1L)))
        assertTrue("action：不能为空" in bad(mapOf("action" to "")))
        assertTrue("action：太长" in bad(mapOf("action" to "a".repeat(65))))
        assertTrue("params：必须是对象" in bad(mapOf("action" to "wait", "params" to listOf(1L))))
        assertTrue("params：必须是对象" in bad(mapOf("action" to "wait", "params" to null)))
        assertTrue("code：不认识的键" in bad(mapOf("action" to "wait", "code" to "print(1)")))
    }

    @Test
    fun `几处不对一次说全`() {
        val message = bad(mapOf("action" to 1L, "params" to "x", "extra" to true))
        assertTrue("action" in message && "params" in message && "extra" in message, message)
    }
}

class ParamReaderTest {

    private fun <P> bad(raw: Map<String, Any?>, build: ParamReader.() -> P): String =
        assertFailsWith<InvalidParams> { readParams(raw, build) }.message!!

    @Test
    fun `文字 统一换行 拒绝控制字符 数字数`() {
        assertEquals("一\n二\n三", readParams(mapOf("text" to "一\r\n二\r三")) { text("text", 10) })
        assertEquals("带\t制表", readParams(mapOf("text" to "带\t制表")) { text("text", 10) })
        assertTrue("缺少" in bad(emptyMap()) { text("text", 10) })
        assertTrue("必须是文字" in bad(mapOf("text" to 5L)) { text("text", 10) })
        assertTrue("必须是文字" in bad(mapOf("text" to null)) { text("text", 10) })
        assertTrue("不能为空" in bad(mapOf("text" to "")) { text("text", 10) })
        assertTrue("U+0007" in bad(mapOf("text" to "响\u0007铃")) { text("text", 10) })
        assertTrue("U+007F" in bad(mapOf("text" to "删\u007F")) { text("text", 10) })
        assertTrue("最多 3 个字符" in bad(mapOf("text" to "一二三四")) { text("text", 3) })
        // 一个表情算一个字
        assertEquals("😀😀😀", readParams(mapOf("text" to "😀😀😀")) { text("text", 3) })
    }

    @Test
    fun `一行字 去掉首尾空白 不能有换行`() {
        assertEquals("喂", readParams(mapOf("text" to "  喂  ")) { oneLine("text", 5) })
        assertTrue("不能是空的" in bad(mapOf("text" to "   ")) { oneLine("text", 5) })
        assertTrue("一行字" in bad(mapOf("text" to "一\n二")) { oneLine("text", 5) })
        assertTrue("太长" in bad(mapOf("text" to "一二三四五六")) { oneLine("text", 5) })
    }

    @Test
    fun `整数不做猜测式转换`() {
        assertEquals(360, readParams(mapOf("w" to 360L)) { int("w", 1, 1000) })
        assertEquals(360, readParams(mapOf("w" to 360)) { int("w", 1, 1000) })
        for (wrong in listOf<Any?>("360", 360.0, 360.5, true, listOf(360L), null)) {
            assertTrue("必须是整数" in bad(mapOf("w" to wrong)) { int("w", 1, 1000) }, "不该接受 $wrong")
        }
        assertTrue("缺少" in bad(emptyMap()) { int("w", 1, 1000) })
        assertTrue("不能小于 1" in bad(mapOf("w" to 0L)) { int("w", 1, 1000) })
        assertTrue("不能大于 1000" in bad(mapOf("w" to 1001L)) { int("w", 1, 1000) })
        assertTrue("不能大于" in bad(mapOf("w" to Long.MAX_VALUE)) { int("w", 1, 1000) })
    }

    @Test
    fun `可以不写的整数`() {
        assertNull(readParams(emptyMap()) { optionalInt("n", 1, 5) })
        assertNull(readParams(mapOf("n" to null)) { optionalInt("n", 1, 5) })
        assertEquals(3, readParams(mapOf("n" to 3L)) { optionalInt("n", 1, 5) })
        assertTrue("必须是整数" in bad(mapOf("n" to "3")) { optionalInt("n", 1, 5) })
    }

    @Test
    fun `数字 整数小数都行 文字和真假不行`() {
        assertEquals(2.0, readParams(mapOf("s" to 2L)) { number("s", 0.0, 10.0) })
        assertEquals(0.5, readParams(mapOf("s" to 0.5)) { number("s", 0.0, 10.0) })
        for (wrong in listOf<Any?>("2", true, null)) {
            assertTrue("必须是数字" in bad(mapOf("s" to wrong)) { number("s", 0.0, 10.0) })
        }
        assertTrue("有限" in bad(mapOf("s" to Double.NaN)) { number("s", 0.0, 10.0) })
        assertTrue("有限" in bad(mapOf("s" to Double.POSITIVE_INFINITY)) { number("s", 0.0, 10.0) })
        assertTrue("不能小于 0" in bad(mapOf("s" to -0.1)) { number("s", 0.0, 10.0) })
        assertTrue("不能大于 10" in bad(mapOf("s" to 10.5)) { number("s", 0.0, 10.0) })
        assertNull(readParams(emptyMap()) { optionalNumber("s", 0.0, 10.0) })
    }

    @Test
    fun `颜色和选项`() {
        assertEquals("#A0b1C2", readParams(mapOf("c" to "#A0b1C2")) { color("c") })
        for (wrong in listOf("red", "#fff", "#12345g", "A0B1C2", "#1234567", " #a0b1c2")) {
            assertTrue("#rrggbb" in bad(mapOf("c" to wrong)) { color("c") }, wrong)
        }
        assertTrue("必须是文字" in bad(mapOf("c" to 255L)) { color("c") })

        assertEquals("shake", readParams(emptyMap()) { choice("kind", listOf("shake", "jump"), "shake") })
        assertEquals("jump", readParams(mapOf("kind" to "jump")) { choice("kind", listOf("shake", "jump"), "shake") })
        assertTrue("shake、jump" in bad(mapOf("kind" to "spin")) { choice("kind", listOf("shake", "jump"), "shake") })
        assertTrue("shake、jump" in bad(mapOf("kind" to 1L)) { choice("kind", listOf("shake", "jump"), "shake") })
    }

    @Test
    fun `不认识的参数会被拒绝 不是悄悄忽略`() {
        val message = bad(mapOf("text" to "好", "run" to "rm -rf")) { text("text", 10) }
        assertEquals("run：不认识的参数", message)
        assertTrue("不认识的参数" in bad(mapOf("x" to 1L)) { NoParams })
    }

    @Test
    fun `几个参数都不对 一次说全`() {
        val message = bad(mapOf("width" to "宽", "other" to 1L)) { ResizeWindowParams(int("width", 1, 100), int("height", 1, 100)) }
        assertTrue("width：必须是整数" in message && "height：缺少" in message && "other：不认识" in message, message)
    }
}

class LimitsTest {

    @Test
    fun `默认的上限都在硬性边界之内`() {
        val limits = Limits()
        assertTrue(limits.minFontSize <= limits.maxFontSize)
        assertTrue(limits.minOpacity >= 0.1)
        assertFalse(limits.allowReappearAfterUserClose, "默认不允许她把用户收起的窗口再打开")
    }

    @Test
    fun `设置出了硬性边界就直接报错 不悄悄改`() {
        assertFailsWith<IllegalArgumentException> { Limits(minOpacity = 0.0) }
        assertFailsWith<IllegalArgumentException> { Limits(minOpacity = 0.05) }
        assertFailsWith<IllegalArgumentException> { Limits(minOpacity = 1.5) }
        assertFailsWith<IllegalArgumentException> { Limits(minFontSize = 30, maxFontSize = 20) }
        assertFailsWith<IllegalArgumentException> { Limits(maxFontSize = 500) }
        assertFailsWith<IllegalArgumentException> { Limits(maxWaitSeconds = 0.0) }
        assertFailsWith<IllegalArgumentException> { Limits(maxWaitSeconds = 7200.0) }
        assertFailsWith<IllegalArgumentException> { Limits(maxTextLength = 0) }
        assertFailsWith<IllegalArgumentException> { Limits(maxTextLength = 50_000) }
        assertFailsWith<IllegalArgumentException> { Limits(maxActionsPerMinute = 0) }
        assertFailsWith<IllegalArgumentException> { Limits(maxQueueLength = 0) }
        assertFailsWith<IllegalArgumentException> { Limits(maxShoutFontSize = 10) }
        assertFailsWith<IllegalArgumentException> { Limits(hideTimesBeforeWait = 0) }
        assertFailsWith<IllegalArgumentException> { Limits(maxTypingSpeed = 0.5) }
    }
}

class PermissionManagerTest {

    private var now = 0.0
    private fun manager(table: Map<String, Boolean>, limits: Limits = Limits()) =
        PermissionManager(table, limits, clockSeconds = { now })

    @Test
    fun `没有明确允许的一律禁止`() {
        val manager = manager(mapOf("type_text" to true, "move_window" to false))
        assertTrue(manager.isEnabled("type_text"))
        assertFalse(manager.isEnabled("move_window"))
        assertFalse(manager.isEnabled("hide_window"), "没写的就是不允许")
        assertFalse(manager.isEnabled(""))
        assertEquals(listOf("type_text"), manager.enabledActions())
    }

    @Test
    fun `用户可以开关 改的是自己那一份 不动传进来的表`() {
        val table = mapOf("type_text" to true)
        val manager = manager(table)
        manager.setEnabled("type_text", false)
        manager.setEnabled("wait", true)
        assertFalse(manager.isEnabled("type_text"))
        assertTrue(manager.isEnabled("wait"))
        assertEquals(mapOf("type_text" to true), table)
        assertEquals(mapOf("type_text" to false, "wait" to true), manager.table())
    }

    @Test
    fun `能力没开放时 允许了也不能用`() {
        val manager = manager(mapOf("type_text" to true, "wiggle" to true))
        manager.setGrantedCheck { it != "wiggle" }
        assertTrue(manager.isConfigured("wiggle"))
        assertFalse(manager.isGranted("wiggle"))
        assertFalse(manager.isEnabled("wiggle"))
        assertTrue(manager.isEnabled("type_text"))
        manager.setGrantedCheck(null)
        assertTrue(manager.isEnabled("wiggle"))
    }

    @Test
    fun `权限表里写了程序里没有的动作 能查出来`() {
        val manager = manager(mapOf("type_text" to true, "format_disk" to true, "aaa" to false))
        assertEquals(listOf("aaa", "format_disk"), manager.unknownActions(listOf("type_text", "wait")))
    }

    @Test
    fun `一分钟里的次数有上限 过了一分钟又可以`() {
        val manager = manager(emptyMap(), Limits(maxActionsPerMinute = 3))
        repeat(3) { assertTrue(manager.tryConsumeRate()) }
        assertFalse(manager.tryConsumeRate())
        assertEquals(3, manager.recentActionCount(), "被拒绝的那次不登记")
        now = 59.9
        assertFalse(manager.tryConsumeRate())
        now = 60.0
        assertTrue(manager.tryConsumeRate())
        assertEquals(1, manager.recentActionCount())
    }

    @Test
    fun `默认的权限表和注册表对得上 一个不多一个不少`() {
        val registry = buildDefaultRegistry()
        assertEquals(registry.names().toSet(), DEFAULT_PERMISSIONS.keys)
        assertEquals(14, registry.size)
        val manager = manager(DEFAULT_PERMISSIONS)
        assertEquals(emptyList(), manager.unknownActions(registry.names()))
    }
}

class RegistryTest {

    private fun spec(name: String) = ActionSpec(name, "说明", emptyList(), { raw -> readParams(raw) { NoParams } }) { _, _, done -> done.succeed() }

    @Test
    fun `名字只能是小写字母 数字和下划线 不能重复`() {
        val registry = ActionRegistry()
        registry.register(spec("do_it2"))
        assertTrue("do_it2" in registry)
        for (wrong in listOf("", "DoIt", "2go", "a-b", "a b", "rm;ls", "a".repeat(65), "动作")) {
            assertFailsWith<IllegalArgumentException>("不该接受「$wrong」") { registry.register(spec(wrong)) }
        }
        assertFailsWith<IllegalArgumentException> { registry.register(spec("do_it2")) }
        assertEquals(listOf("do_it2"), registry.names())
        assertNull(registry.get("nope"))
    }

    @Test
    fun `每个动作都有说明 参数说明和真的参数对得上`() {
        for (spec in buildDefaultRegistry()) {
            assertTrue(spec.description.isNotBlank(), spec.name)
            val described = spec.describe()
            assertEquals(spec.name, described["name"])
            // 把说明里写的必填参数都不给：应该报缺少；一个都不要的动作应该直接通过
            val required = spec.params.filter { it.required }.map { it.name }
            if (required.isEmpty()) {
                spec.prepare(emptyMap())
            } else {
                val message = assertFailsWith<InvalidParams> { spec.prepare(emptyMap()) }.message!!
                for (name in required) assertTrue("$name：缺少" in message, "${spec.name}: $message")
            }
            // 说明里没有的参数一律不认
            val unknown = assertFailsWith<InvalidParams> { spec.prepare(mapOf("zzz_not_a_param" to 1L)) }.message!!
            assertTrue("zzz_not_a_param：不认识的参数" in unknown, spec.name)
        }
    }
}
