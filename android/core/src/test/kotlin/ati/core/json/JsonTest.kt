package ati.core.json

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

class JsonTest {

    private fun bad(text: String): JsonError = assertFailsWith<JsonError>("应该读不出来：$text") { Json.parse(text) }

    @Test
    fun `读得出各种值`() {
        assertEquals("你好", Json.parse("\"你好\""))
        assertEquals(true, Json.parse("true"))
        assertEquals(false, Json.parse(" false "))
        assertNull(Json.parse("null"))
        assertEquals(emptyMap<String, Any?>(), Json.parse("{}"))
        assertEquals(emptyList<Any?>(), Json.parse("[ ]"))
        assertEquals(
            mapOf("action" to "move_window", "params" to mapOf("x" to 10L, "y" to -20L)),
            Json.parse("""{"action": "move_window", "params": {"x": 10, "y": -20}}"""),
        )
        assertEquals(listOf(1L, "二", null, listOf(true)), Json.parse("""[1, "二", null, [true]]"""))
    }

    @Test
    fun `整数和小数分得清`() {
        assertEquals(360L, Json.parse("360"))
        assertEquals(0L, Json.parse("-0"))
        assertEquals(360.0, Json.parse("360.0"))
        assertEquals(0.5, Json.parse("0.5"))
        assertEquals(1200.0, Json.parse("1.2e3"))
        assertEquals(0.01, Json.parse("1E-2"))
        assertEquals(Long.MAX_VALUE, Json.parse("9223372036854775807"))
        assertTrue(Json.parse("92233720368547758070") is Double, "放不进 64 位的整数当成小数")
    }

    @Test
    fun `对象保持原来的顺序`() {
        val value = Json.parse("""{"c": 1, "a": 2, "b": 3}""") as Map<*, *>
        assertEquals(listOf("c", "a", "b"), value.keys.toList())
    }

    @Test
    fun `文字里的转义`() {
        assertEquals("一\n二\t三\"四\\五/六", Json.parse(""""一\n二\t三\"四\\五\/六""""))
        assertEquals("中", Json.parse("\"\\u4e2d\""))
        assertEquals("😀", Json.parse("\"\\ud83d\\ude00\""))
        assertEquals("😀", Json.parse("\"😀\""))
    }

    @Test
    fun `不合规矩的一律读不出来`() {
        bad("")
        bad("   ")
        bad("{")
        bad("[1, 2")
        bad("[1, 2,]")
        bad("""{"a": 1,}""")
        bad("""{a: 1}""")
        bad("""{'a': 1}""")
        bad("""{"a" 1}""")
        bad("\"没有结尾")
        bad("\"一行\n两行\"")
        bad("\"\\x41\"")
        bad("\"\\u12\"")
        bad("01")
        bad("1.")
        bad(".5")
        bad("+1")
        bad("1e")
        bad("-")
        bad("NaN")
        bad("Infinity")
        bad("1e999")
        bad("tru")
        bad("nulll")
        bad("1 2")
        bad("{} []")
        bad("// 注释\n1")
    }

    @Test
    fun `同一个键出现两次算错`() {
        val error = bad("""{"x": 1, "x": 2}""")
        assertTrue("两次" in error.message!!)
    }

    @Test
    fun `嵌得太深算错 不会把程序搞崩`() {
        val ok = "[".repeat(Json.MAX_DEPTH) + "]".repeat(Json.MAX_DEPTH)
        Json.parse(ok)
        bad("[".repeat(Json.MAX_DEPTH + 1) + "]".repeat(Json.MAX_DEPTH + 1))
        bad("[".repeat(100_000))
        bad("{\"a\":".repeat(10_000))
    }

    @Test
    fun `错误说得出在第几个字符`() {
        val error = bad("""{"a": ?}""")
        assertTrue("第 7 个字符" in error.message!!, error.message)
    }

    @Test
    fun `写出去再读回来是一样的`() {
        val value = linkedMapOf(
            "文字" to "一\n二\"三\\四\u0001",
            "整数" to 42L,
            "小数" to 0.3,
            "真假" to listOf(true, false, null),
            "里面" to linkedMapOf("空的" to emptyList<Any?>()),
        )
        assertEquals(value, Json.parse(Json.write(value)))
    }

    @Test
    fun `写出去的样子`() {
        assertEquals("""{"a":1,"b":[true,null,"x"]}""", Json.write(linkedMapOf("a" to 1, "b" to listOf(true, null, "x"))))
        assertEquals("\"\\u0001\\n\"", Json.write("\u0001\n"))
        assertEquals("1.0", Json.write(1.0))
        assertEquals("0.3", Json.write(0.3))
        assertEquals("\"中文不转义\"", Json.write("中文不转义"))
    }

    @Test
    fun `写不成 JSON 的值会说`() {
        assertFailsWith<JsonError> { Json.write(Double.NaN) }
        assertFailsWith<JsonError> { Json.write(Double.POSITIVE_INFINITY) }
        assertFailsWith<JsonError> { Json.write(mapOf(1 to "键不是文字")) }
        assertFailsWith<JsonError> { Json.write(Any()) }
    }
}
