package ati.core.log

/**
 * 把没有被接住的异常（任何线程里的）记进日志，然后照原样交给系统原来的处理办法。
 *
 * 它只是多记一笔，不拦着程序崩溃：该崩还是崩，这样问题不会被藏起来。
 */
class CrashLogger(
    private val logger: Logger,
    private val previous: Thread.UncaughtExceptionHandler?,
) : Thread.UncaughtExceptionHandler {

    override fun uncaughtException(thread: Thread, error: Throwable) {
        try {
            logger.critical("线程 ${thread.name} 中未捕获的异常", error)
        } catch (_: Throwable) {
            // 记不下来也要把异常交出去
        }
        previous?.uncaughtException(thread, error)
    }
}

fun installCrashLogging(logger: Logger) {
    val previous = Thread.getDefaultUncaughtExceptionHandler()
    if (previous is CrashLogger) return
    Thread.setDefaultUncaughtExceptionHandler(CrashLogger(logger, previous))
}
