package ati.core.body

/*
 * 身体接口。
 *
 * 角色通过「身体」与外界交互。文字窗口是第一种身体。
 * 上层（动作执行器、Agent）只依赖这里的接口，不直接碰任何界面对象。
 *
 * 这里的方法只负责「照做」，不做权限判断，也不限制数值范围；
 * 权限和范围由动作系统（ati.core.actions）负责，角色的所有行为都必须经过动作系统。
 *
 * 单位：位置和大小用 dp（安卓上和屏幕密度无关的长度单位，一部手机大约 360–430 dp 宽），
 * 字号用 sp。这样「窗口多宽、字多大」在不同的手机上是一回事。
 *
 * 线程约定：都在界面主线程里调用。
 */

/** 屏幕上可以放窗口的区域。左上角是 (0, 0)，已经不含状态栏和导航条。 */
data class ScreenArea(val x: Int, val y: Int, val width: Int, val height: Int)

/** 窗口当前的真实状态。x、y 是窗口左上角在 [ScreenArea] 里的位置。 */
data class WindowState(
    val x: Int,
    val y: Int,
    val width: Int,
    val height: Int,
    val visible: Boolean,
    val opacity: Double,
    /** 用户亲手把窗口收起来了。此时程序不得擅自把窗口重新显示出来。 */
    val hiddenByUser: Boolean,
)

/** 身体当前的真实状态。 */
data class BodyState(
    val bodyType: String,
    val window: WindowState,
    val paused: Boolean,
    /** 是否正在输出文字 */
    val typing: Boolean,
    /** 尚未输出完的文字段数（包括正在输出的那一段） */
    val pendingOutputs: Int,
    /** 角色之后输出的文字将使用的字号（sp）和颜色 */
    val fontSize: Int,
    val textColor: String,
)

/** 对窗口本身的控制。 */
interface WindowController {
    /** 显示窗口，不抢键盘焦点。 */
    fun showPassive()

    /** 收起窗口（程序继续运行）。这是「她自己收起」，不是用户收起。 */
    fun hide()

    fun resize(width: Int, height: Int)

    fun move(x: Int, y: Int)

    /**
     * 平滑地把窗口移到 (x, y)、调整为 width×height，完成后调用 [onFinished]。
     * 返回一个函数，调用它会停止动画（窗口停在当时的位置，不再调用 onFinished）。
     * 默认没有动画：直接到位。
     */
    fun animateGeometry(x: Int, y: Int, width: Int, height: Int, onFinished: () -> Unit): () -> Unit {
        val state = state()
        if (width != state.width || height != state.height) resize(width, height)
        if (x != state.x || y != state.y) move(x, y)
        onFinished()
        return {}
    }

    /** 设置窗口不透明度，1.0 为完全不透明。 */
    fun setOpacity(opacity: Double)

    /** 窗口允许的最小宽度和高度。 */
    fun minimumSize(): Pair<Int, Int>

    /** 可以放窗口的屏幕区域。 */
    fun workArea(): ScreenArea

    fun state(): WindowState

    /** 用户把她自己收起来的窗口重新打开的时间（秒，只增不减的钟）。 */
    fun hideReversals(): List<Double> = emptyList()
}

/** 身体向外发出的通知。 */
interface BodyListener {
    /** 用户发了一条消息（已经去掉首尾空白，不是空的）。 */
    fun userMessage(text: String) {}

    /** 用户正在输入框里打字（还没有发出来）。只说「在打」，不带打了什么。 */
    fun userTyping() {}

    fun pausedChanged(paused: Boolean) {}

    /** 一段文字输出完成（参数是 typeText / appendText 返回的编号）。 */
    fun outputFinished(outputId: Int) {}

    /** 一段文字在输出完成前被取消。 */
    fun outputCancelled(outputId: Int) {}
}

interface Body {
    /** 身体类型名 */
    val bodyType: String

    val windowController: WindowController

    fun addListener(listener: BodyListener)

    fun removeListener(listener: BodyListener)

    /**
     * 逐字输出一段文字。立即返回这段输出的编号，不等输出完成。
     * 「输出完成」的通知一定在本方法返回之后才发出。[appendText] 同理。
     */
    fun typeText(text: String, charsPerSecond: Double? = null): Int

    /** 把一段文字整段输出（排在还没输出完的文字后面）。返回这段输出的编号。 */
    fun appendText(text: String): Int

    /** 显示一条程序的提示（不是她说的话），马上显示，不排队。 */
    fun showNotice(text: String)

    /** 取消尚未输出完的文字，返回被取消的编号。已显示的保留。不给编号就是全部。 */
    fun cancelOutput(outputId: Int? = null): List<Int>

    /** 清空显示区域。 */
    fun clearText()

    /** 设置角色之后输出的文字的字号（sp）。已经显示的文字不变。 */
    fun setFontSize(size: Int)

    /** 设置角色之后输出的文字的颜色（"#rrggbb"）。已经显示的文字不变。 */
    fun setTextColor(color: String)

    /** 暂停或恢复角色的输出。暂停不影响用户输入。 */
    fun setPaused(paused: Boolean)

    val isPaused: Boolean

    /** 读取身体当前的真实状态。 */
    fun observe(): BodyState

    /** 放选项、可以点的图的地方。这种身体做不到时为 null。 */
    val interaction: InteractionSurface? get() = null
}
