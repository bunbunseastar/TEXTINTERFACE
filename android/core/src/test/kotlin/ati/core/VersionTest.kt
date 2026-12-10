package ati.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

class VersionTest {

    @Test
    fun `认得出 主点次点修订`() {
        val version = Version.parse("0.1.0")
        assertEquals(Version(0, 1, 0), version)
        assertEquals("0.1.0", version.toString())
    }

    @Test
    fun `前后的空白不算`() {
        assertEquals(Version(1, 19, 1), Version.parse("  1.19.1\n"))
    }

    @Test
    fun `数字版本号是 主乘一万 加 次乘一百 加 修订`() {
        assertEquals(100, Version.parse("0.1.0").code)
        assertEquals(11901, Version.parse("1.19.1").code)
        assertEquals(20000, Version.parse("2.0.0").code)
    }

    @Test
    fun `版本越新 数字版本号越大`() {
        val ordered = listOf("0.1.0", "0.1.1", "0.2.0", "0.10.0", "1.0.0", "1.0.1", "1.19.1", "2.0.0")
            .map(Version::parse)
        for (index in 1 until ordered.size) {
            assertTrue(ordered[index] > ordered[index - 1], "${ordered[index]} 应该比 ${ordered[index - 1]} 新")
            assertTrue(ordered[index].code > ordered[index - 1].code)
        }
    }

    @Test
    fun `写得不对的认不出来`() {
        for (bad in listOf("", "1", "1.2", "1.2.3.4", "v1.2.3", "1.2.x", "1.100.0", "1.0.100", "-1.0.0", "1..0", "1.2.3-beta")) {
            assertNull(Version.parseOrNull(bad), "不该认出：「$bad」")
        }
    }

    @Test
    fun `parse 认不出来时说清楚是哪一个`() {
        val error = assertFailsWith<IllegalArgumentException> { Version.parse("abc") }
        assertTrue("abc" in error.message.orEmpty())
    }

    @Test
    fun `直接造一个超范围的也不行`() {
        assertFailsWith<IllegalArgumentException> { Version(1, 100, 0) }
        assertFailsWith<IllegalArgumentException> { Version(1, 0, -1) }
    }
}
