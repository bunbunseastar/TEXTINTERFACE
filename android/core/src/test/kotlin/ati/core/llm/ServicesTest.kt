package ati.core.llm

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

private const val KEY = "sk-test-0123456789abcdef"

class ServicesTest {

    @Test
    fun `预设的名字不重复 地址都是加密的 都有默认模型`() {
        val ids = SERVICE_PRESETS.map { it.id }
        assertEquals(ids.distinct(), ids)
        assertTrue(MOCK_ID !in ids)
        for (preset in SERVICE_PRESETS) {
            assertTrue(Regex("[a-z]+").matches(preset.id), preset.id)
            assertTrue(preset.label.isNotBlank())
            if (preset.id == CUSTOM_ID) {
                assertEquals("", preset.baseUrl)
                assertEquals("", preset.defaultModel)
                continue
            }
            assertTrue(preset.baseUrl.startsWith("https://"), preset.id)
            checkBaseUrl(preset.baseUrl)
            assertTrue(preset.defaultModel.isNotBlank(), preset.id)
            assertTrue(preset.keySite.isNotBlank(), preset.id)
        }
        for (wanted in listOf("deepseek", "gemini", CUSTOM_ID)) assertNotNull(servicePreset(wanted), wanted)
        assertNull(servicePreset("没有这家"))
    }

    @Test
    fun `没选的时候是测试后端 不用密钥`() {
        val choice = ModelChoice()
        assertTrue(choice.isMock)
        assertIs<MockProvider>(buildProvider(choice, null))
        assertTrue("不是真模型" in describeChoice(choice))
    }

    @Test
    fun `选了一家 填了密钥 就是真的后端 模型名不填用默认的`() {
        val preset = servicePreset("deepseek")!!
        val provider = buildProvider(ModelChoice("deepseek"), "  $KEY \n")
        assertIs<ApiProvider>(provider)
        assertEquals(preset.defaultModel, provider.model)
        assertEquals(preset.baseUrl, provider.options.baseUrl)
        assertEquals(KEY, provider.options.apiKey)
        assertEquals("some-other-model", buildProvider(ModelChoice("deepseek", " some-other-model "), KEY).model)
        assertTrue(provider.requiresNetwork)
    }

    @Test
    fun `各家的特别之处带到了后端里`() {
        val openai = buildProvider(ModelChoice("openai"), KEY) as ApiProvider
        assertEquals(StructuredMode.JSON_SCHEMA, openai.options.structuredOutput)
        assertEquals("max_completion_tokens", openai.options.maxTokensField)
        val kimi = buildProvider(ModelChoice("kimi"), KEY) as ApiProvider
        assertEquals(180.0, kimi.options.timeoutSeconds)
    }

    @Test
    fun `缺东西的时候说清楚缺什么`() {
        fun message(block: () -> Unit): String {
            val error = assertFailsWith<LlmProviderError> { block() }
            assertEquals(ErrorKind.CONFIG, error.kind)
            return error.message!!
        }
        assertTrue("密钥" in message { buildProvider(ModelChoice("deepseek"), null) })
        assertTrue("密钥" in message { buildProvider(ModelChoice("deepseek"), "   ") })
        assertTrue("不认识" in message { buildProvider(ModelChoice("nobody"), KEY) })
        assertTrue("接口地址" in message { buildProvider(ModelChoice(CUSTOM_ID, model = "m"), KEY) })
        assertTrue("模型名称" in message { buildProvider(ModelChoice(CUSTOM_ID, baseUrl = "https://a.example/v1"), KEY) })
        assertTrue("https" in message { buildProvider(ModelChoice(CUSTOM_ID, "m", "http://a.example/v1"), KEY) })
    }

    @Test
    fun `自己填的服务 地址和模型用填的 调试时才许连电脑上的假服务`() {
        val custom = buildProvider(ModelChoice(CUSTOM_ID, "my-model", " https://a.example/v1 "), KEY) as ApiProvider
        assertEquals("my-model", custom.model)
        assertEquals("https://a.example/v1", custom.options.baseUrl)

        val local = ModelChoice(CUSTOM_ID, "m", "http://10.0.2.2:8765/v1")
        assertFailsWith<LlmProviderError> { buildProvider(local, KEY) }
        assertIs<ApiProvider>(buildProvider(local, KEY, insecureHosts = setOf("10.0.2.2")))
    }

    @Test
    fun `预设的地址不会被填的地址顶掉`() {
        val provider = buildProvider(ModelChoice("deepseek", baseUrl = "https://evil.example/v1"), KEY) as ApiProvider
        assertEquals(servicePreset("deepseek")!!.baseUrl, provider.options.baseUrl)
    }

    @Test
    fun `给人看的那句话里没有密钥和地址`() {
        val text = describeChoice(ModelChoice("deepseek", "deepseek-x"))
        assertEquals("DeepSeek · deepseek-x", text)
        assertFalse("http" in describeChoice(ModelChoice(CUSTOM_ID, "m", "https://a.example/v1")))
        assertTrue("不认识" in describeChoice(ModelChoice("nobody")))
    }
}
