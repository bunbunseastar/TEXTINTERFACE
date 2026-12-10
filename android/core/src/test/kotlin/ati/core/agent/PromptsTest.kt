package ati.core.agent

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class PromptsTest {
    private val naming = Naming(name = "小满", userName = "阿青", pronoun = "她", selfName = "我")

    @Test
    fun `两份内置提示词都随程序带着 不是空的`() {
        for (name in BUILTIN_PROMPTS) {
            val text = builtinPrompt(name)
            assertTrue(text.length > 100, name)
            assertFalse("\r" in text, name)
            assertFalse(text.startsWith("﻿"), name)
        }
        assertFailsWith<PromptError> { builtinPrompt("没有这份.md") }
        assertFailsWith<PromptError> { builtinPrompt("../characters/example/identity.md") }
    }

    @Test
    fun `称呼都换成人设里写的 没有漏下的变量`() {
        for (name in BUILTIN_PROMPTS) {
            val raw = builtinPrompt(name)
            val text = loadPrompt(name, naming)
            for (variable in listOf("{name}", "{user_name}", "{pronoun}", "{self_name}")) assertFalse(variable in text, "$name 里还有 $variable")
            if ("{user_name}" in raw) assertTrue("阿青" in text, name)
            assertFalse(Regex("\\{[a-z_]+\\}").containsMatchIn(text), "$name 里有不认识的变量")
        }
    }

    @Test
    fun `系统规则里说的是手机 她会自己醒来 没有还做不到的事`() {
        val text = loadPrompt(PROMPT_SYSTEM, naming)
        val decision = loadPrompt(PROMPT_DECISION, naming)
        assertTrue("手机" in text)
        assertTrue("你也会自己醒来" in text)
        assertTrue("阿青暂停、开免打扰、收起窗口或退出的时候" in text)
        assertTrue("如果是你自己醒来的" in decision)
        assertTrue("沉默也是一种选择" in decision)
        // 情绪、睡觉能不能用，要看能力开没开放：只写在动作协议和「载体的实际情况」里，不写进这两份
        for (later in listOf("心情", "去睡", "go_to_sleep", "feeling")) {
            assertFalse(later in text, later)
            assertFalse(later in decision, later)
        }
    }

    @Test
    fun `别的花括号原样保留`() {
        assertEquals("阿青说 {\"actions\": []} 和 {别的}", fillPrompt("{user_name}说 {\"actions\": []} 和 {别的}", naming))
    }

    @Test
    fun `核心人格在最前面 规则在后面 没有人格就不拼`() {
        assertEquals("我是小满。\n\n规则", composeSystem("  我是小满。\n", "\n规则  "))
        assertFailsWith<PromptError> { composeSystem(null, "规则") }
        assertFailsWith<PromptError> { composeSystem("   ", "规则") }
    }
}
