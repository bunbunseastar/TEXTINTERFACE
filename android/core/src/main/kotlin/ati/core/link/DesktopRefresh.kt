package ati.core.link

/** 主线程上使用。输入以前就发出的同步，即使刚回来也不能代表本轮已追平。 */
class DesktopRefresh {
    private var requested = 0L
    private var completed = 0L
    private var offline = false
    val waiting get() = !offline && completed != requested

    fun request() { requested++ }
    fun ticket() = requested

    /** 返回是否要立刻再取一次，而不是等下一次周期同步。 */
    fun received(ticket: Long, caughtUp: Boolean): Boolean {
        offline = false
        if (caughtUp) completed = ticket
        return waiting
    }

    fun failed() {
        offline = true
        completed = requested
    }
}
