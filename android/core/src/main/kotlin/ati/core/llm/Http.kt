package ati.core.llm

import ati.core.json.Json
import ati.core.json.JsonError
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.HttpRetryException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URI
import java.net.URISyntaxException
import java.net.UnknownHostException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import javax.net.ssl.SSLException

/*
 * 带超时和取消的 JSON 请求（照电脑版的 llm/http 重写）。只用 Java 自带的联网功能，不引入别的库。
 *
 * - 超时：连接和等待回应都受 timeout 限制。还可以给整个请求设一个总时限（deadline）：
 *   有些服务在模型思考期间会不断发送空行保持连接，单靠「多久没有收到数据」发现不了它已经拖了很久。
 * - 取消：CancelToken 被触发时直接掐断连接，正在等的请求马上结束。
 * - 密钥：错误信息在返回前会把密钥换成 ***，保证不会进日志。
 * - 不跟着跳转走：服务端让去别的地址时，当作出错——密钥不该被带到别处去。
 */

/** 回应内容的大小上限，防止异常的服务端把内存占满 */
const val MAX_RESPONSE_BYTES = 8 * 1024 * 1024

/** 错误信息中最多引用多少服务端原文 */
const val ERROR_EXCERPT_CHARS = 300

private val RETRYABLE_STATUS = setOf(408, 409, 425, 500, 502, 503, 504, 529)

/** 本机地址。只有它们可以不走加密连接。 */
val LOOPBACK_HOSTS: Set<String> = setOf("localhost", "127.0.0.1", "::1", "[::1]")

/** 把文字中出现的密钥换掉。 */
fun redact(text: String, secrets: Collection<String>): String {
    var result = text
    for (secret in secrets) {
        if (secret.length >= 4) result = result.replace(secret, "***")
    }
    return result
}

/** 从服务端的错误回应里取出最有用的一小段。 */
fun errorExcerpt(body: String): String {
    var text = body
    val data = try {
        Json.parse(body)
    } catch (_: JsonError) {
        null
    }
    if (data is Map<*, *>) {
        val reported: Any? = if (data.containsKey("error")) data["error"] else data["message"]
        val error: Any? = if (reported is Map<*, *>) {
            listOf("message", "code", "type").firstNotNullOfOrNull { key ->
                reported[key]?.takeIf { it is String && it.isNotBlank() }
            }
        } else {
            reported
        }
        if (error is String && error.isNotBlank()) text = error
    }
    text = text.split(Regex("\\s+")).filter { it.isNotEmpty() }.joinToString(" ")
    return if (text.length > ERROR_EXCERPT_CHARS) text.take(ERROR_EXCERPT_CHARS) + "…" else text
}

/** 把服务端的报错（状态码 + 回应内容）变成带种类的错误。 */
fun statusError(status: Int, body: String, secrets: Collection<String>): LlmProviderError {
    val excerpt = redact(errorExcerpt(body), secrets)
    val detail = if (excerpt.isNotEmpty()) "：$excerpt" else ""
    return when (status) {
        401, 403 -> LlmProviderError("服务端拒绝了密钥（HTTP $status）$detail", ErrorKind.AUTH, status = status)
        402 -> LlmProviderError("账户余额不足或欠费（HTTP 402）$detail", ErrorKind.BILLING, status = status)
        429 -> LlmProviderError(
            "请求太频繁或额度不足（HTTP 429）$detail", ErrorKind.RATE_LIMIT, retryable = true, status = status,
        )
        404 -> LlmProviderError("服务端找不到这个地址或模型（HTTP 404）$detail", ErrorKind.HTTP, status = status)
        else -> LlmProviderError(
            "服务端返回错误（HTTP $status）$detail",
            ErrorKind.HTTP,
            retryable = status in RETRYABLE_STATUS,
            status = status,
        )
    }
}

private fun seconds(value: Double): String =
    if (value == Math.floor(value)) value.toLong().toString() else value.toString()

/** 一个地址拆开来看。地址不像样时抛 [LlmProviderError]（CONFIG）。 */
internal class Endpoint(url: String, secrets: Collection<String> = emptyList()) {
    val scheme: String
    val host: String
    val port: Int
    val uri: URI

    init {
        val parsed = try {
            URI(url.trim())
        } catch (_: URISyntaxException) {
            null
        }
        val parsedScheme = parsed?.scheme?.lowercase()
        val parsedHost = parsed?.host
        if (parsed == null || parsedHost.isNullOrEmpty() || (parsedScheme != "http" && parsedScheme != "https")) {
            throw LlmProviderError("地址不合法：${redact(url, secrets)}（必须以 https:// 开头）")
        }
        uri = parsed
        scheme = parsedScheme
        host = parsedHost
        port = if (parsed.port > 0) parsed.port else if (parsedScheme == "https") 443 else 80
    }

    val isHttps: Boolean get() = scheme == "https"

    /** 给人看的「连的是哪儿」，不带路径。 */
    val where: String get() = "$scheme://$host:$port"
}

/**
 * 发送 JSON，返回解析后的 JSON 对象。任何失败都以 [LlmProviderError] 抛出。
 *
 * [timeoutSeconds] 是「多久没有收到任何数据」的上限；
 * [deadlineSeconds] 是整个请求从开始到读完的总时限，不填表示不限。
 */
fun postJson(
    url: String,
    payload: Map<String, Any?>,
    headers: Map<String, String> = emptyMap(),
    timeoutSeconds: Double = 60.0,
    cancel: CancelToken? = null,
    secrets: Collection<String> = emptyList(),
    deadlineSeconds: Double? = null,
    connectLimitMs: Int? = null,
    onTiming: ((String) -> Unit)? = null,
): Map<String, Any?> = requestJson("POST", url, payload, headers, timeoutSeconds, cancel, secrets, deadlineSeconds,
    connectLimitMs, onTiming)

/** 用 GET 读取一个 JSON 对象（例如服务端的模型列表）。超时、取消和报错的规则与 [postJson] 相同。 */
fun getJson(
    url: String,
    headers: Map<String, String> = emptyMap(),
    timeoutSeconds: Double = 30.0,
    cancel: CancelToken? = null,
    secrets: Collection<String> = emptyList(),
    deadlineSeconds: Double? = null,
): Map<String, Any?> = requestJson("GET", url, null, headers, timeoutSeconds, cancel, secrets, deadlineSeconds)

private fun requestJson(
    method: String,
    url: String,
    payload: Map<String, Any?>?,
    headers: Map<String, String>,
    timeoutSeconds: Double,
    cancel: CancelToken?,
    secrets: Collection<String>,
    deadlineSeconds: Double?,
    connectLimitMs: Int? = null,
    onTiming: ((String) -> Unit)? = null,
): Map<String, Any?> {
    val endpoint = Endpoint(url, secrets)
    val where = endpoint.where
    val body: ByteArray? = payload?.let { Json.write(it).toByteArray(Charsets.UTF_8) }
    val timeoutMs = (timeoutSeconds * 1000).toLong().coerceIn(1L, Int.MAX_VALUE.toLong()).toInt()

    cancel?.raiseIfCancelled()
    val connection = try {
        endpoint.uri.toURL().openConnection() as HttpURLConnection
    } catch (error: Exception) {
        throw LlmProviderError("地址不合法：${redact(url, secrets)}（${error.javaClass.simpleName}）")
    }
    // 连接单个地址和等待完整回答是两个阶段。别把整轮的限时都花在一个连不通的地址上。
    connection.connectTimeout = connectLimitMs?.coerceIn(1, timeoutMs) ?: timeoutMs
    connection.readTimeout = timeoutMs
    connection.instanceFollowRedirects = false
    connection.useCaches = false
    connection.requestMethod = method
    connection.setRequestProperty("Accept", "application/json")
    if (body != null) {
        connection.doOutput = true
        connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
    }
    for ((name, value) in headers) connection.setRequestProperty(name, value)

    val abort = { runCatching { connection.disconnect() } }
    cancel?.onCancel { abort() }

    // 总时限：到时间就掐断连接，并记下「是因为超时」
    val finished = CountDownLatch(1)
    val expired = AtomicBoolean(false)
    if (deadlineSeconds != null && deadlineSeconds > 0) {
        val watchdog = Thread {
            val done = try {
                finished.await((deadlineSeconds * 1000).toLong(), TimeUnit.MILLISECONDS)
            } catch (_: InterruptedException) {
                true
            }
            if (!done) {
                expired.set(true)
                abort()
            }
        }
        watchdog.isDaemon = true
        watchdog.name = "ati-http-deadline"
        watchdog.start()
    }

    var connected = false
    val status: Int
    val raw: ByteArray
    val started = System.nanoTime()
    var sentAt = 0L
    var headersAt = 0L
    try {
        connection.connect()
        connected = true
        cancel?.raiseIfCancelled()
        if (expired.get()) throw SocketTimeoutException("deadline")
        if (body != null) connection.outputStream.use { it.write(body) }
        sentAt = System.nanoTime()
        status = connection.responseCode
        headersAt = System.nanoTime()
        val stream: InputStream? = if (status in 200..299) connection.inputStream else connection.errorStream
        raw = stream?.use { readLimited(it) } ?: ByteArray(0)
    } catch (error: LlmProviderError) {
        throw error
    } catch (error: Exception) {
        if (cancel != null && cancel.cancelled) throw LlmProviderError("请求已取消", ErrorKind.CANCELLED)
        if (expired.get()) {
            throw LlmProviderError(
                "$where 没有在 ${seconds(deadlineSeconds ?: 0.0)} 秒内给出完整的回应", ErrorKind.TIMEOUT, retryable = true,
            )
        }
        throw translate(error, where, connected, timeoutSeconds, secrets)
    } finally {
        val ended = System.nanoTime()
        finished.countDown()
        abort()
        onTiming?.let { report ->
            fun ms(duration: Long) = duration / 1_000_000
            val sent = if (sentAt == 0L) ended else sentAt
            val received = if (headersAt == 0L) ended else headersAt
            report("连接和提交 ${ms(sent - started)} 毫秒，等响应头 ${ms(received - sent)} 毫秒，接收正文 ${ms(ended - received)} 毫秒")
        }
    }

    cancel?.raiseIfCancelled()
    if (raw.size > MAX_RESPONSE_BYTES) {
        throw LlmProviderError("$where 返回的内容过大，已放弃读取", ErrorKind.INVALID_RESPONSE)
    }
    val text = String(raw, Charsets.UTF_8)
    if (status !in 200..299) throw statusError(status, text, secrets)
    val data = try {
        Json.parse(text)
    } catch (_: JsonError) {
        throw LlmProviderError(
            "$where 返回的不是 JSON：${redact(errorExcerpt(text), secrets)}", ErrorKind.INVALID_RESPONSE, retryable = true,
        )
    }
    @Suppress("UNCHECKED_CAST")
    return data as? Map<String, Any?>
        ?: throw LlmProviderError("$where 返回的 JSON 不是对象", ErrorKind.INVALID_RESPONSE, retryable = true)
}

private fun readLimited(stream: InputStream): ByteArray {
    val out = ByteArrayOutputStream()
    val buffer = ByteArray(16 * 1024)
    while (out.size() <= MAX_RESPONSE_BYTES) {
        val count = stream.read(buffer)
        if (count < 0) break
        out.write(buffer, 0, count)
    }
    return out.toByteArray()
}

private fun translate(
    error: Exception,
    where: String,
    connected: Boolean,
    timeoutSeconds: Double,
    secrets: Collection<String>,
): LlmProviderError {
    val reason = redact(error.message ?: error.javaClass.simpleName, secrets)
    return when {
        error is HttpRetryException -> statusError(error.responseCode(), "", secrets)
        error is SocketTimeoutException && !connected ->
            LlmProviderError("无法连接 $where：连接超时", ErrorKind.CONNECTION, retryable = true)
        error is SocketTimeoutException ->
            LlmProviderError("等待 $where 响应超时（超过 ${seconds(timeoutSeconds)} 秒）", ErrorKind.TIMEOUT, retryable = true)
        error is UnknownHostException ->
            LlmProviderError("无法连接 $where：找不到这个地址（没有网络，或者地址写错了）", ErrorKind.CONNECTION, retryable = true)
        error is SSLException ->
            LlmProviderError("与 $where 建立加密连接失败：$reason", ErrorKind.CONNECTION)
        // 安卓默认不许不加密的连接：系统拦下来时说的是这一句
        error is IOException && reason.contains("Cleartext", ignoreCase = true) ->
            LlmProviderError("系统不允许不加密的连接：$where（地址要以 https:// 开头）", ErrorKind.CONFIG)
        error is SecurityException ->
            LlmProviderError("程序没有联网的权限，连不了 $where", ErrorKind.CONFIG)
        error is IOException ->
            LlmProviderError("无法连接 $where：$reason", ErrorKind.CONNECTION, retryable = true)
        else ->
            LlmProviderError("请求 $where 时出错：${error.javaClass.simpleName}: $reason", ErrorKind.CONNECTION)
    }
}
