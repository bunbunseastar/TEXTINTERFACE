package ati.core.llm

import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.TimeUnit
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private fun userRequest(text: String, trace: Map<String, String> = emptyMap()) =
    LlmRequest(listOf(LlmMessage(Role.USER, text)), trace = trace)

/** 当场就做。 */
private val DIRECT = Executor { it.run() }

/** 先攒着，叫它跑才跑。 */
private class Manual : Executor {
    val tasks = ArrayDeque<Runnable>()
    override fun execute(command: Runnable) { tasks.addLast(command) }
    fun runAll() { while (tasks.isNotEmpty()) tasks.removeFirst().run() }
}

class CancelTokenTest {

    @Test
    fun `一开始没取消 取消以后是取消的 再取消一次没关系`() {
        val token = CancelToken()
        assertFalse(token.cancelled)
        token.raiseIfCancelled()
        token.cancel()
        token.cancel()
        assertTrue(token.cancelled)
        val error = assertFailsWith<LlmProviderError> { token.raiseIfCancelled() }
        assertEquals(ErrorKind.CANCELLED, error.kind)
    }

    @Test
    fun `登记的事在取消时做一次 已经取消了再登记就马上做`() {
        val token = CancelToken()
        var count = 0
        token.onCancel { count++ }
        token.onCancel { throw IllegalStateException("清理失败") }
        token.onCancel { count++ }
        token.cancel()
        token.cancel()
        assertEquals(2, count, "一个清理失败不影响别的，也不重复做")

        token.onCancel { count++ }
        assertEquals(3, count)
    }

    @Test
    fun `等的时候被取消就提前回来`() {
        val token = CancelToken()
        assertFalse(token.wait(1))
        val started = System.nanoTime()
        Thread { Thread.sleep(50); token.cancel() }.start()
        assertTrue(token.wait(10_000))
        assertTrue((System.nanoTime() - started) / 1_000_000 < 5_000)
        assertTrue(token.wait(0))
    }
}

class RequestTest {

    @Test
    fun `请求里至少要有一条消息 数值要在范围里`() {
        assertFailsWith<IllegalArgumentException> { LlmRequest(emptyList()) }
        assertFailsWith<IllegalArgumentException> { LlmRequest(listOf(LlmMessage(Role.USER, "x")), temperature = 2.5) }
        assertFailsWith<IllegalArgumentException> { LlmRequest(listOf(LlmMessage(Role.USER, "x")), maxTokens = 0) }
        LlmRequest(listOf(LlmMessage(Role.USER, "x")), temperature = 0.0, maxTokens = 1)
    }

    @Test
    fun `用量的合计`() {
        assertEquals(15, TokenUsage(promptTokens = 10, completionTokens = 5, cachedTokens = 4).totalTokens)
    }
}

class MockProviderTest {

    @Test
    fun `默认把用户的话原样回显 带着测试标记和次数`() {
        val mock = MockProvider()
        val first = mock.generate(userRequest("在吗"))
        val second = mock.generate(userRequest("喂"))
        assertEquals("[测试] #1 回显：在吗", first.text)
        assertEquals("[测试] #2 回显：喂", second.text)
        assertEquals("mock", first.provider)
        assertEquals("mock-echo", first.model)
        assertEquals(2, mock.callCount)
        assertTrue(first.text.startsWith(MockProvider.MOCK_TAG))
    }

    @Test
    fun `说明里写明不是真实模型 也不用联网`() {
        val mock = MockProvider()
        assertFalse(mock.requiresNetwork)
        assertTrue("不是真实模型" in mock.describe())
    }

    @Test
    fun `有 trace 里的用户原话就用它 没有用户消息的事件回显事件名`() {
        val mock = MockProvider()
        val withTrace = mock.generate(userRequest("一大段程序组装的上下文", mapOf("event" to "user_message", "user_text" to "原话")))
        assertEquals("[测试] #1 回显：原话", withTrace.text)
        val wake = mock.generate(userRequest("上下文", mapOf("event" to "wake")))
        assertEquals("[测试] #2 回显：（没有用户消息，事件：wake）", wake.text)
    }

    @Test
    fun `给了脚本就照脚本轮着来`() {
        val mock = MockProvider(responses = listOf("甲", "乙"))
        assertEquals(listOf("甲", "乙", "甲"), (0 until 3).map { mock.generate(userRequest("x")).text })
    }

    @Test
    fun `用量按字数算`() {
        val response = MockProvider(responses = listOf("四个字啊")).generate(userRequest("三个字"))
        assertEquals(TokenUsage(promptTokens = 3, completionTokens = 4), response.usage)
    }

    @Test
    fun `配置不对时说清楚`() {
        assertFailsWith<LlmProviderError> { MockProvider(responses = emptyList()) }
        assertFailsWith<LlmProviderError> { MockProvider(latencyMs = -1) }
        assertFailsWith<LlmProviderError> { MockProvider(latencyMs = MockProvider.MAX_LATENCY_MS + 1) }
        assertEquals("mock-echo", MockProvider(model = "").model)
    }

    @Test
    fun `已经取消的请求直接放弃`() {
        val token = CancelToken().apply { cancel() }
        val error = assertFailsWith<LlmProviderError> { MockProvider().generate(userRequest("x"), token) }
        assertEquals(ErrorKind.CANCELLED, error.kind)
    }

    @Test
    fun `等待的时候被取消 马上放弃 不用等满`() {
        val mock = MockProvider(latencyMs = 30_000)
        val token = CancelToken()
        Thread { Thread.sleep(50); token.cancel() }.start()
        val started = System.nanoTime()
        assertFailsWith<LlmProviderError> { mock.generate(userRequest("x"), token) }
        assertTrue((System.nanoTime() - started) / 1_000_000 < 10_000)
    }
}

class ModelRunnerTest {

    private class Failing(private val error: Exception) : LlmProvider {
        override val typeName = "failing"
        override val model = "x"
        override fun generate(request: LlmRequest, cancel: CancelToken?): LlmResponse = throw error
    }

    @Test
    fun `结果交回来`() {
        val results = mutableListOf<String>()
        ModelRunner(DIRECT, DIRECT).submit(MockProvider(), userRequest("喂"), { results.add(it.text) }, { error(it) })
        assertEquals(listOf("[测试] #1 回显：喂"), results)
    }

    @Test
    fun `调模型在工作线程 结果在主线程那边才交`() {
        val worker = Manual()
        val main = Manual()
        val results = mutableListOf<String>()
        ModelRunner(worker, main).submit(MockProvider(), userRequest("喂"), { results.add(it.text) }, { error(it) })

        assertTrue(results.isEmpty())
        worker.runAll()
        assertTrue(results.isEmpty(), "模型返回了，但主线程还没轮到")
        main.runAll()
        assertEquals(1, results.size)
    }

    @Test
    fun `真的不在调用的线程里跑`() {
        val pool = Executors.newSingleThreadExecutor()
        try {
            val done = CountDownLatch(1)
            var workerThread: Thread? = null
            val provider = object : LlmProvider {
                override val typeName = "probe"
                override val model = "x"
                override fun generate(request: LlmRequest, cancel: CancelToken?): LlmResponse {
                    workerThread = Thread.currentThread()
                    return LlmResponse("ok", typeName, model)
                }
            }
            ModelRunner(pool, DIRECT).submit(provider, userRequest("x"), { done.countDown() }, { done.countDown() })
            assertTrue(done.await(10, TimeUnit.SECONDS))
            assertTrue(workerThread != null && workerThread !== Thread.currentThread())
        } finally {
            pool.shutdownNow()
        }
    }

    @Test
    fun `后端报的错原样交回来`() {
        val errors = mutableListOf<LlmProviderError>()
        val failure = LlmProviderError("连不上", kind = ErrorKind.CONNECTION, retryable = true, status = 503)
        ModelRunner(DIRECT, DIRECT).submit(Failing(failure), userRequest("x"), { error("不该成功") }, { errors.add(it) })
        assertEquals(listOf(failure), errors)
        assertEquals(ErrorKind.CONNECTION, errors[0].kind)
        assertTrue(errors[0].retryable)
        assertEquals(503, errors[0].status)
    }

    @Test
    fun `后端出了意料之外的错 也变成一条说得清的错交回来 不会没有下文`() {
        val errors = mutableListOf<LlmProviderError>()
        ModelRunner(DIRECT, DIRECT).submit(
            Failing(IllegalStateException("内部坏了")), userRequest("x"), { error("不该成功") }, { errors.add(it) },
        )
        assertEquals(ErrorKind.INVALID_RESPONSE, errors.single().kind)
        assertTrue("内部坏了" in errors.single().message.orEmpty())
    }

    @Test
    fun `结果还没交回来就取消了 就不交了`() {
        val worker = Manual()
        val main = Manual()
        val seen = mutableListOf<String>()
        val token = ModelRunner(worker, main).submit(MockProvider(), userRequest("x"), { seen.add("ok") }, { seen.add("err") })
        worker.runAll()
        token.cancel()
        main.runAll()
        assertTrue(seen.isEmpty())
    }

    @Test
    fun `还没开始调就取消了 成功和失败都不通知`() {
        val worker = Manual()
        val seen = mutableListOf<String>()
        val token = ModelRunner(worker, DIRECT).submit(MockProvider(), userRequest("x"), { seen.add("ok") }, { seen.add("err") })
        token.cancel()
        worker.runAll()
        assertTrue(seen.isEmpty())
    }

    @Test
    fun `工作线程已经收摊了 不抛错`() {
        val closed = Executor { throw RejectedExecutionException("收摊了") }
        val errors = mutableListOf<LlmProviderError>()
        ModelRunner(closed, DIRECT).submit(MockProvider(), userRequest("x"), { error("不该成功") }, { errors.add(it) })
        assertEquals(ErrorKind.CANCELLED, errors.single().kind)

        // 主线程那边也收摊了：什么都不发生
        val token = ModelRunner(DIRECT, closed).submit(MockProvider(), userRequest("x"), { error("x") }, { error("x") })
        assertFalse(token.cancelled)
    }
}
