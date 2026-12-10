package ati.core.agent

import ati.core.actions.buildDefaultRegistry
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class DecisionProtocolTest {
    private val registry = buildDefaultRegistry()

    private fun bad(text: String, maxActions: Int = 20): String =
        assertFailsWith<ModelOutputError> { parseModelOutput(text, maxActions) }.message!!

    @Test
    fun `规规矩矩的输出`() {
        val decision = parseModelOutput("""{"actions": [{"action": "type_text", "params": {"text": "在"}}, {"action": "wiggle"}]}""")
        assertEquals(2, decision.actions.size)
        assertFalse(decision.isSilent)
        assertNull(decision.nextWakeSeconds)
        assertEquals(mapOf("action" to "type_text", "params" to mapOf("text" to "在")), decision.actions[0])
    }

    @Test
    fun `空列表就是沉默`() {
        assertTrue(parseModelOutput("""{"actions": []}""").isSilent)
    }

    @Test
    fun `思考标签 代码围栏 前后的说明文字都丢掉`() {
        val wanted = listOf(mapOf("action" to "wiggle"))
        val variants = listOf(
            "<think>她在问我在不在。{\"actions\": 1}</think>\n{\"actions\": [{\"action\": \"wiggle\"}]}",
            "<THINKING>嗯</THINKING>{\"actions\": [{\"action\": \"wiggle\"}]}",
            "```json\n{\"actions\": [{\"action\": \"wiggle\"}]}\n```",
            "```\n{\"actions\": [{\"action\": \"wiggle\"}]}\n```",
            "好的，这是我的决定：\n{\"actions\": [{\"action\": \"wiggle\"}]}\n希望可以。",
            "集合写法 {a, b} 不算。真正的是 {\"actions\": [{\"action\": \"wiggle\"}]}",
            "﻿  {\"actions\": [{\"action\": \"wiggle\"}]}  ",
        )
        for (text in variants) assertEquals(wanted, parseModelOutput(text).actions, text)
    }

    @Test
    fun `不是 JSON 对象的都不收 并且说清楚哪里不对`() {
        assertTrue("空的" in bad("   "))
        assertTrue("空的" in bad("<think>只有思考</think>"))
        assertTrue("没有合法的 JSON" in bad("我在呢"))
        assertTrue("不能是数组" in bad("""[{"action": "wiggle"}]"""))
        assertTrue("过长" in bad("x".repeat(MAX_OUTPUT_CHARS + 1)))
    }

    @Test
    fun `结构不对的都不收`() {
        assertTrue("必须有" in bad("""{"text": "在"}"""))
        assertTrue("必须是列表" in bad("""{"actions": "wiggle"}"""))
        assertTrue("不认识的键" in bad("""{"actions": [], "say": "在"}"""))
        assertTrue("必须是数字" in bad("""{"actions": [], "next_wake_seconds": "60"}"""))
        assertTrue("之间" in bad("""{"actions": [], "next_wake_seconds": -1}"""))
        assertTrue("必须是对象" in bad("""{"actions": [], "feeling": "开心"}"""))
        assertTrue("最多返回 2 个" in bad("""{"actions": [{"action": "wiggle"}, {"action": "wiggle"}, {"action": "wiggle"}]}""", maxActions = 2))
    }

    @Test
    fun `下次什么时候醒和她自己说的心情 都收下`() {
        val decision = parseModelOutput(
            """{"actions": [], "next_wake_seconds": 600, "feeling": {"mood": "开心", "intensity": 3, "why": "阿青夸我了"}}"""
        )
        assertEquals(600.0, decision.nextWakeSeconds)
        assertEquals(Feeling("开心", 3, "阿青夸我了"), decision.feeling)
        assertEquals(decision, parseModelOutput(decision.toJson()), "写回去再读出来要一样")
        assertTrue(""""feeling":{"mood":"开心","intensity":3,"why":"阿青夸我了"}""" in decision.toJson().replace(" ", ""))

        assertEquals(Feeling("困", 2, ""), parseModelOutput("""{"actions": [], "feeling": {"mood": "困"}}""").feeling)
        assertEquals(null, parseModelOutput("""{"actions": [], "feeling": null}""").feeling)
        assertEquals(null, parseModelOutput("""{"actions": []}""").feeling)
        val long = parseModelOutput("""{"actions": [], "feeling": {"mood": "累", "why": "${"很长".repeat(80)}"}}""").feeling!!
        assertEquals(MAX_FEELING_WHY, long.why.length, "太长的为什么截掉，不为这个让她重来")
    }

    @Test
    fun `心情写得不对 说清楚哪里不对`() {
        assertTrue("feeling.mood：只能是这些里的一个：开心、轻快" in bad("""{"actions": [], "feeling": {"mood": 0.2}}"""))
        assertTrue("feeling.mood" in bad("""{"actions": [], "feeling": {"mood": "飘飘然"}}"""))
        assertTrue("feeling.mood" in bad("""{"actions": [], "feeling": {"intensity": 2}}"""))
        assertTrue("feeling.intensity：要在 1 到 3 之间" in bad("""{"actions": [], "feeling": {"mood": "开心", "intensity": 5}}"""))
        assertTrue("feeling.intensity：必须是 1 到 3 的整数" in bad("""{"actions": [], "feeling": {"mood": "开心", "intensity": "强"}}"""))
        assertTrue("feeling.why：必须是文字" in bad("""{"actions": [], "feeling": {"mood": "开心", "why": 3}}"""))
        assertTrue("feeling.because：不认识的键" in bad("""{"actions": [], "feeling": {"mood": "开心", "because": "x"}}"""))
    }

    @Test
    fun `开放了感受情绪 结构里才有心情那一项`() {
        @Suppress("UNCHECKED_CAST")
        fun properties(schema: Map<String, Any?>) = schema["properties"] as Map<String, Any?>
        assertFalse("feeling" in properties(decisionSchema(listOf("type_text"))))
        val schema = properties(decisionSchema(listOf("type_text"), feeling = true))
        assertTrue("feeling" in schema)
        assertTrue("开心" in ati.core.json.Json.write(schema["feeling"]))
    }

    @Test
    fun `写回去的 JSON 和她当时的决定一样`() {
        val text = """{"actions": [{"action": "type_text", "params": {"text": "在"}}]}"""
        assertEquals(parseModelOutput(text), parseModelOutput(parseModelOutput(text).toJson()))
    }

    @Test
    fun `动作写错的地方在执行之前就找出来`() {
        val problems = validateActions(
            registry,
            listOf(
                mapOf("action" to "type_text", "params" to mapOf("text" to "好")),
                mapOf("action" to "fly_away"),
                mapOf("action" to "type_text"),
                "wiggle",
                mapOf("action" to "move_window", "params" to mapOf("x" to "左边", "y" to 3L)),
            ),
        )
        assertEquals(4, problems.size, problems.toString())
        assertTrue("第 2 个动作" in problems[0] && "fly_away" in problems[0])
        assertTrue("第 3 个动作（type_text）" in problems[1])
        assertTrue("第 4 个动作的格式不对" in problems[2])
        assertTrue("第 5 个动作（move_window）" in problems[3])
        assertEquals(emptyList(), validateActions(registry, emptyList()))
    }

    @Test
    fun `交给后端的结构里只列出开放的动作`() {
        val schema = decisionSchema(listOf("type_text", "wait"))
        assertEquals(listOf("actions"), schema["required"])
        val items = ((schema["properties"] as Map<*, *>)["actions"] as Map<*, *>)["items"] as Map<*, *>
        assertEquals(listOf("type_text", "wait"), ((items["properties"] as Map<*, *>)["action"] as Map<*, *>)["enum"])
        val none = decisionSchema(emptyList())
        val noneItems = ((none["properties"] as Map<*, *>)["actions"] as Map<*, *>)["items"] as Map<*, *>
        assertFalse("enum" in ((noneItems["properties"] as Map<*, *>)["action"] as Map<*, *>))
    }

    @Test
    fun `给模型看的动作说明 每个开放的动作一行 带参数`() {
        val text = describeActions(registry, listOf("type_text", "clear_text"))
        val lines = text.split("\n")
        assertEquals(2, lines.size)
        assertTrue(lines.any { it.startsWith("- type_text：") && "text（" in it && "必填" in it })
        assertTrue(lines.any { it.startsWith("- clear_text：") && it.endsWith("参数：无") })
        assertFalse("move_window" in text)
        assertEquals("", describeActions(registry, emptyList()))
        assertEquals(registry.names().size, describeActions(registry, registry.names()).split("\n").size)
    }
}
