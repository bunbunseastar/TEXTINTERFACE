package ati.core.llm

import java.util.concurrent.Executor
import java.util.concurrent.RejectedExecutionException

/**
 * 把模型调用放到工作线程里做，结果交回主线程。界面主线程因此不会被模型卡住。
 *
 * [worker]：真正去调模型的地方（一个后台线程）。
 * [main]：把结果送回来的地方（界面主线程）。
 *
 * 取消以后，不会再收到这一次的任何结果。
 */
class ModelRunner(private val worker: Executor, private val main: Executor) {

    fun submit(
        provider: LlmProvider,
        request: LlmRequest,
        onResult: (LlmResponse) -> Unit,
        onError: (LlmProviderError) -> Unit,
    ): CancelToken {
        val cancel = CancelToken()

        fun deliver(action: () -> Unit) {
            try {
                main.execute { if (!cancel.cancelled) action() }
            } catch (_: RejectedExecutionException) {
                // 主线程那边已经收摊了，结果没有人要了
            }
        }

        try {
            worker.execute {
                try {
                    val response = provider.generate(request, cancel)
                    deliver { onResult(response) }
                } catch (error: LlmProviderError) {
                    if (error.kind != ErrorKind.CANCELLED) deliver { onError(error) }
                } catch (error: Exception) {
                    val detail = error.message ?: error.javaClass.simpleName
                    deliver {
                        onError(LlmProviderError("模型后端出了意料之外的错：$detail", kind = ErrorKind.INVALID_RESPONSE))
                    }
                }
            }
        } catch (_: RejectedExecutionException) {
            deliver { onError(LlmProviderError("程序正在退出，没有发出这次请求", kind = ErrorKind.CANCELLED)) }
        }
        return cancel
    }
}
