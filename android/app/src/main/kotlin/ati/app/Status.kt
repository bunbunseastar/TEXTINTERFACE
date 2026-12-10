package ati.app

/**
 * 她现在的状态，给主界面看的：后台服务在不在跑、窗口开没开、暂停没有。
 * 后台服务负责改，主界面只听。都在主线程里用。
 */
class Status {

    fun interface Listener {
        fun statusChanged()
    }

    /** 后台服务在跑（她「在」）。 */
    var running: Boolean = false
        private set

    /** 她的窗口现在显示着。 */
    var windowShown: Boolean = false
        private set

    var paused: Boolean = false
        private set

    /** 窗口收着，而且是她自己收的（不是用户收的）。 */
    var hiddenByHer: Boolean = false
        private set

    /** 她自己去睡了，还没醒。 */
    var asleep: Boolean = false
        private set

    private val listeners = ArrayList<Listener>()

    /** 用户点了「退出」。主界面听到以后把自己也关掉。 */
    var onExit: (() -> Unit)? = null

    fun addListener(listener: Listener) {
        listeners.add(listener)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    fun update(running: Boolean, windowShown: Boolean, paused: Boolean, hiddenByHer: Boolean = false, asleep: Boolean = false) {
        if (running == this.running && windowShown == this.windowShown && paused == this.paused &&
            hiddenByHer == this.hiddenByHer && asleep == this.asleep
        ) {
            return
        }
        this.asleep = asleep
        this.running = running
        this.windowShown = windowShown
        this.paused = paused
        this.hiddenByHer = hiddenByHer
        for (listener in listeners.toList()) listener.statusChanged()
    }

    /** 上面几样没变、但主界面上别的字要跟着变（例如她睡着时又收着了一条消息）。 */
    fun touch() {
        for (listener in listeners.toList()) listener.statusChanged()
    }

    fun announceExit() {
        onExit?.invoke()
    }
}
