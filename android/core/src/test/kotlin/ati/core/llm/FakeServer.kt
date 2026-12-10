package ati.core.llm

import ati.core.json.Json
import com.sun.net.httpserver.HttpServer
import java.net.InetAddress
import java.net.InetSocketAddress
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors

/**
 * 测试用的假服务端：开在本机的一个随机端口上，照安排好的顺序一条一条回，并记下收到的每个请求。
 * 只在这台电脑里自己连自己，不出门。
 */
class FakeServer : AutoCloseable {
    class Seen(val method: String, val path: String, val headers: Map<String, String>, val body: String) {
        @Suppress("UNCHECKED_CAST")
        val json: Map<String, Any?> get() = Json.parse(body) as Map<String, Any?>
    }

    class Reply(val status: Int, val body: ByteArray, val delayMs: Long, val headers: Map<String, String>)

    val seen = CopyOnWriteArrayList<Seen>()
    private val replies = ConcurrentLinkedQueue<Reply>()
    private val threads = Executors.newCachedThreadPool { task -> Thread(task, "fake-server").apply { isDaemon = true } }
    private val server = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0)

    init {
        server.createContext("/") { exchange ->
            try {
                val body = exchange.requestBody.use { it.readBytes() }.toString(Charsets.UTF_8)
                val headers = exchange.requestHeaders.entries.associate { it.key.lowercase() to it.value.joinToString(",") }
                seen.add(Seen(exchange.requestMethod, exchange.requestURI.path, headers, body))
                val reply = replies.poll()
                    ?: Reply(500, """{"error":{"message":"测试没有安排这一次的回应"}}""".toByteArray(), 0, emptyMap())
                if (reply.delayMs > 0) Thread.sleep(reply.delayMs)
                for ((name, value) in reply.headers) exchange.responseHeaders.add(name, value)
                exchange.sendResponseHeaders(reply.status, if (reply.body.isEmpty()) -1 else reply.body.size.toLong())
                if (reply.body.isNotEmpty()) exchange.responseBody.use { it.write(reply.body) }
            } catch (_: Exception) {
                // 对面已经挂断了（取消、超时的测试）：没什么可做的
            } finally {
                exchange.close()
            }
        }
        server.executor = threads
        server.start()
    }

    val port: Int get() = server.address.port

    /** 不带路径的地址。 */
    val origin: String get() = "http://127.0.0.1:$port"

    /** 接口地址（写到 /chat/completions 的上一级）。 */
    val baseUrl: String get() = "$origin/v1"

    fun reply(status: Int = 200, body: String = "{}", delayMs: Long = 0, headers: Map<String, String> = emptyMap()) {
        replies.add(Reply(status, body.toByteArray(Charsets.UTF_8), delayMs, headers))
    }

    fun replyBytes(status: Int, body: ByteArray) {
        replies.add(Reply(status, body, 0, emptyMap()))
    }

    /** 安排一次正常的模型回话。 */
    fun say(content: String, finishReason: String = "stop", usage: Map<String, Any?>? = null, extra: Map<String, Any?> = emptyMap()) {
        val message = LinkedHashMap<String, Any?>()
        message["role"] = "assistant"
        message["content"] = content
        message.putAll(extra)
        val data = LinkedHashMap<String, Any?>()
        data["choices"] = listOf(mapOf("index" to 0, "message" to message, "finish_reason" to finishReason))
        if (usage != null) data["usage"] = usage
        reply(200, Json.write(data))
    }

    override fun close() {
        server.stop(0)
        threads.shutdownNow()
    }
}
