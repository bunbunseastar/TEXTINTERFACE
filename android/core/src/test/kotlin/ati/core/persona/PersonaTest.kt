package ati.core.persona

import ati.core.agent.Naming
import java.io.File
import java.nio.charset.Charset
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PersonaTest {

    private fun bad(block: () -> Unit): String = assertFailsWith<PersonaError> { block() }.message!!

    @Test
    fun `随程序带的示例人设读得出来`() {
        val example = loadExampleCharacter()
        assertEquals(EXAMPLE_ID, example.characterId)
        assertTrue(example.identity!!.contains("小满"))
        assertEquals(Naming(name = "小满", userName = "阿青", pronoun = "她", selfName = "我"), example.naming())
        assertTrue(parseLore(example.lore).isNotEmpty())
        assertEquals(listOf(PERSONA_FILE, IDENTITY_FILE, LORE_FILE), example.provided)
        assertEquals(listOf("biography.md", "relationships.md", "world.md"), example.missing)
        assertTrue(example.persona!!.unused.isEmpty())
    }

    @Test
    fun `提供了什么就是什么 没提供的如实记为没有`() {
        val files = mapOf(
            IDENTITY_FILE to "﻿\r\n我是阿澄。\r\n说话很短。\r\n\r\n",
            "world.md" to "海边的小城。",
            "biography.md" to "   \n",
            "别的.md" to "不认识的文件不读",
        )
        val profile = loadCharacter("mine") { files[it] }
        assertEquals("我是阿澄。\n说话很短。", profile.identity)
        assertEquals(mapOf("world.md" to "海边的小城。"), profile.documents)
        assertNull(profile.lore)
        assertNull(profile.persona)
        assertEquals(listOf(IDENTITY_FILE, "world.md"), profile.provided)
        assertEquals(Naming(name = "阿澄的窗口", userName = "用户", pronoun = "她", selfName = "我"), profile.naming("阿澄的窗口"))
    }

    @Test
    fun `一个文件都没有也不报错 只是什么都没提供`() {
        val profile = loadCharacter("mine") { null }
        assertNull(profile.identity)
        assertEquals(PERSONA_FILES, profile.missing)
    }

    @Test
    fun `太长的文件拒绝 不悄悄截断`() {
        assertTrue("太长" in bad { loadCharacter("mine") { if (it == IDENTITY_FILE) "字".repeat(MAX_FILE_CHARS + 1) else null } })
        loadCharacter("mine") { if (it == IDENTITY_FILE) "字".repeat(MAX_FILE_CHARS) else null }
    }

    @Test
    fun `从文件夹里读 只认 UTF-8`() {
        val directory = Files.createTempDirectory("ati-persona").toFile()
        try {
            File(directory, IDENTITY_FILE).writeText("我是阿澄。", Charsets.UTF_8)
            File(directory, PERSONA_FILE).writeText("name = \"阿澄\"\nuser_name = \"小周\"\n", Charsets.UTF_8)
            File(directory, LORE_FILE).writeText("## 喜欢的\n- 喜欢下雨天。\n", Charsets.UTF_8)
            File(directory, "identity.md.bak").writeText("不读", Charsets.UTF_8)
            val profile = loadCharacterFrom(directory, "mine")
            assertEquals("我是阿澄。", profile.identity)
            assertEquals("阿澄", profile.naming().name)
            assertEquals("小周", profile.naming().userName)
            assertEquals(1, parseLore(profile.lore).size)

            File(directory, "world.md").writeBytes("海边的小城".toByteArray(Charset.forName("GBK")))
            val message = bad { loadCharacterFrom(directory, "mine") }
            assertTrue("world.md" in message && "UTF-8" in message)
        } finally {
            directory.deleteRecursively()
        }
    }

    @Test
    fun `名字和称呼 写了哪项用哪项`() {
        val info = parsePersona(
            """
            # 名字和称呼
            name = "阿澄"          # 简短的叫法
            pronoun = '他'
            user_name = "小周"
            self_name = "我"
            """.trimIndent(),
        )
        assertEquals(PersonaInfo(name = "阿澄", pronoun = "他", userName = "小周", selfName = "我"), info)
        assertEquals(PersonaInfo(), parsePersona("# 什么都没写\n\n"))
        assertEquals("带\"引号\"和\\斜杠", parsePersona("name = \"带\\\"引号\\\"和\\\\斜杠\"").name)
        assertEquals("阿澄", parsePersona("﻿name = \"\\u963F\\u6F84\"\r\n").name)
    }

    @Test
    fun `电脑版才用得上的项收下 告诉用户没用上 不报错`() {
        val info = parsePersona(
            """
            name = "阿澄"
            age = 17
            tags = ["a", "b"]

            [growth]
            name = "这是表里面的，不是她的名字"
            enabled = true

            [growth.detail]
            x = 1
            """.trimIndent(),
        )
        assertEquals("阿澄", info.name)
        assertEquals(listOf("growth", "age", "tags"), info.unused)
    }

    @Test
    fun `写得不对的时候说清楚哪一行哪一项`() {
        assertTrue("第 2 行" in bad { parsePersona("name = \"a\"\n这一行看不懂") })
        assertTrue("写了两次" in bad { parsePersona("name = \"a\"\nname = \"b\"") })
        assertTrue("引号没有合上" in bad { parsePersona("name = \"a") })
        assertTrue("多出了别的内容" in bad { parsePersona("name = \"a\" b") })
        assertTrue("没有内容" in bad { parsePersona("name =") })
        assertTrue("多行文字" in bad { parsePersona("name = \"\"\"\n阿澄\n\"\"\"") })
        assertTrue("引号括起来" in bad { parsePersona("name = 17") })
        assertTrue("不能是空的" in bad { parsePersona("name = \"  \"") })
        assertTrue("太长" in bad { parsePersona("pronoun = \"他们大家伙\"") })
        assertTrue("太长" in bad { parsePersona("name = \"${"长".repeat(31)}\"") })
    }

    @Test
    fun `称呼用户不能写成你`() {
        assertTrue("user_name" in bad { parsePersona("user_name = \"你\"") })
        assertTrue("user_name" in bad { parsePersona("user_name = \"您\"") })
    }

    @Test
    fun `人设写坏了 整个人设就读不出来 而不是带着半截用`() {
        val files = mapOf(IDENTITY_FILE to "我是阿澄。", PERSONA_FILE to "name = ")
        assertTrue(PERSONA_FILE in bad { loadCharacter("mine") { files[it] } })
    }
}
