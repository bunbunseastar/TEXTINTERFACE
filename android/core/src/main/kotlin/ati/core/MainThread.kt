package ati.core

/** 一件排好了、还没做的事。[cancel] 之后它不会再被做；可以重复调用。 */
fun interface Cancellable {
    fun cancel()
}

/**
 * 界面主线程的「稍后再做」。
 *
 * 这一层不碰安卓，所以把「排到主线程上」「过一会儿再做」「现在几点」抽成这三样。
 * 安卓那一边用主线程的 Handler 实现；测试里用一个手动拨的假钟。
 *
 * 规矩：[post] 和 [postDelayed] 的事一定是之后才做，不会在调用的当场就做。
 */
interface MainThread {
    fun post(task: () -> Unit)

    fun postDelayed(delayMs: Long, task: () -> Unit): Cancellable

    /** 只增不减的钟（毫秒）。只用来算「过了多久」，和几点几分无关。 */
    fun nowMs(): Long
}
