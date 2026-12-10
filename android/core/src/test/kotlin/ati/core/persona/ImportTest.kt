package ati.core.persona

import java.io.ByteArrayOutputStream
import java.nio.charset.Charset
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.test.Test
import kotlin.test.assertContentEquals
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

private fun file(name: String, text: String) = Incoming(name, text.toByteArray(Charsets.UTF_8))

private fun zip(vararg entries: Pair<String, ByteArray>): ByteArray {
    val out = ByteArrayOutputStream()
    ZipOutputStream(out).use { zip ->
        for ((name, bytes) in entries) {
            zip.putNextEntry(ZipEntry(name))
            if (!name.endsWith("/")) zip.write(bytes)
            zip.closeEntry()
        }
    }
    return out.toByteArray()
}

class ImportTest {

    @Test
    fun `认文件名 被系统改过名字的也认 不认识的不认`() {
        for (name in listOf(
            "identity.md", "Identity.MD", "identity(1).md", "identity (2).md", "identity（3）.md",
            "identity - 副本.md", "identity-1.md", "identity_2.md", "identity copy.md", "identity (1) (2).md",
            "identity.md.txt", "我的角色/identity.md", "C:\\人设\\identity.md", "  identity.md  ",
        )) {
            assertEquals(IDENTITY_FILE, matchPersonaFile(name), name)
        }
        assertEquals(PERSONA_FILE, matchPersonaFile("persona(1).toml"))
        assertEquals(PERSONA_FILE, matchPersonaFile("persona.toml.txt"))
        assertEquals(LORE_FILE, matchPersonaFile("lore.md"))
        assertEquals("world.md", matchPersonaFile("World.md"))
        for (name in listOf(
            "identity.txt", "identity", "identity.md.bak", "my-identity.md", "identity2.md", "readme.md",
            "notes.txt", ".md", "", "persona.md", "identity.toml", "memory.db",
        )) {
            assertNull(matchPersonaFile(name), name)
        }
    }

    @Test
    fun `挑了几个文件 认识的原样收下 不认识的说明原因`() {
        val identity = "\uFEFF我是阿澄。\r\n"
        val result = sortPersonaFiles(
            listOf(
                file("identity(1).md", identity),
                file("persona.toml", "name = \"阿澄\"\n"),
                file("照片.jpg", "x"),
                file("lore.md", "## 喜欢的\n- 下雨天\n"),
            ),
        )
        assertEquals(listOf(IDENTITY_FILE, PERSONA_FILE, LORE_FILE), result.accepted.keys.toList())
        assertContentEquals(identity.toByteArray(Charsets.UTF_8), result.accepted[IDENTITY_FILE], "一个字节都不改")
        assertEquals(listOf(Rejected("照片.jpg", "不认识的文件名（不是人设文件）")), result.rejected)
    }

    @Test
    fun `内容不对的不收 并且说清楚哪里不对`() {
        val result = sortPersonaFiles(
            listOf(
                Incoming("identity.md", "我是阿澄".toByteArray(Charset.forName("GBK"))),
                file("world.md", "   \n"),
                file("persona.toml", "user_name = \"你\""),
                Incoming("lore.md", ByteArray(MAX_IMPORT_FILE_BYTES + 1) { 'a'.code.toByte() }),
                file("biography.md", "字".repeat(MAX_FILE_CHARS + 1)),
                file("relationships.md", "阿树是邻居。"),
                file("relationships(1).md", "另一份"),
            ),
        )
        assertEquals(listOf("relationships.md"), result.accepted.keys.toList())
        val reasons = result.rejected.associate { it.name to it.reason }
        assertTrue("UTF-8" in reasons.getValue("identity.md"))
        assertEquals("是空的", reasons["world.md"])
        assertTrue("user_name" in reasons.getValue("persona.toml"))
        assertTrue("太大" in reasons.getValue("lore.md"))
        assertTrue("太长" in reasons.getValue("biography.md"))
        assertTrue("重复" in reasons.getValue("relationships(1).md"))
    }

    @Test
    fun `压缩包打开来看 里面的文件夹不管`() {
        val packed = zip(
            "我的角色/" to ByteArray(0),
            "我的角色/identity.md" to "我是阿澄。".toByteArray(),
            "我的角色/persona.toml" to "name = \"阿澄\"".toByteArray(),
            "我的角色/图/头像.png" to byteArrayOf(1, 2, 3),
            "__MACOSX/我的角色/._identity.md" to byteArrayOf(0),
        )
        val result = sortPersonaFiles(listOf(Incoming("阿澄.zip", packed), file("lore.md", "## 甲\n- 乙\n")))
        assertEquals(listOf(IDENTITY_FILE, PERSONA_FILE, LORE_FILE), result.accepted.keys.toList())
        assertEquals("我是阿澄。", result.accepted.getValue(IDENTITY_FILE).toString(Charsets.UTF_8))
        assertEquals(listOf("我的角色/图/头像.png"), result.rejected.map { it.name })
    }

    @Test
    fun `中文 Windows 自带压缩打的包 文件夹名是 GBK 的 也打得开`() {
        val out = ByteArrayOutputStream()
        ZipOutputStream(out, Charset.forName("GBK")).use { zip ->
            zip.putNextEntry(ZipEntry("我的角色/identity.md"))
            zip.write("我是阿澄。".toByteArray(Charsets.UTF_8))
            zip.closeEntry()
        }
        val result = sortPersonaFiles(listOf(Incoming("阿澄.zip", out.toByteArray())))
        assertEquals(listOf(IDENTITY_FILE), result.accepted.keys.toList())
        assertTrue(result.rejected.isEmpty())
    }

    @Test
    fun `没写扩展名的压缩包按内容认 坏的压缩包不会让程序出错`() {
        val packed = zip("identity.md" to "我是阿澄。".toByteArray())
        assertEquals(listOf(IDENTITY_FILE), sortPersonaFiles(listOf(Incoming("下载", packed))).accepted.keys.toList())

        val broken = sortPersonaFiles(listOf(Incoming("坏的.zip", "这不是压缩包".toByteArray())))
        assertTrue(broken.accepted.isEmpty())
        assertEquals("坏的.zip", broken.rejected.single().name)

        val cut = sortPersonaFiles(listOf(Incoming("半个.zip", packed.copyOf(45))))
        assertTrue(cut.accepted.isEmpty())
        assertEquals(1, cut.rejected.size)
    }

    @Test
    fun `压缩包里塞了超大的文件 不会全读进来`() {
        val huge = ByteArray(MAX_IMPORT_FILE_BYTES * 3) { 'a'.code.toByte() }
        val result = sortPersonaFiles(listOf(Incoming("大.zip", zip("identity.md" to huge))))
        assertTrue(result.accepted.isEmpty())
        assertTrue("太大" in result.rejected.single().reason)
    }

    @Test
    fun `什么都没挑也没关系`() {
        val result = sortPersonaFiles(emptyList())
        assertTrue(result.accepted.isEmpty() && result.rejected.isEmpty())
    }
}
