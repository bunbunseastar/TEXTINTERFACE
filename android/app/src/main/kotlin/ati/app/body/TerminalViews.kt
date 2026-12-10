package ati.app.body

import android.content.Context
import android.content.res.Configuration
import android.graphics.Canvas
import android.graphics.Paint
import android.view.KeyEvent
import android.view.MotionEvent
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

/*
 * 悬浮窗里用到的三个小部件。它们只管画和把手指、按键的事报上去，不做任何决定。
 */

/** 整个悬浮窗最外面的一层。 */
internal class RootView(context: Context) : LinearLayout(context) {

    /** 按了返回键。处理了就返回 true。 */
    var onBack: (() -> Boolean)? = null

    /** 手指点在了窗口外面。 */
    var onOutsideTouch: (() -> Unit)? = null

    /** 屏幕转了方向、大小变了。 */
    var onScreenChanged: (() -> Unit)? = null

    /** 这个窗口得到或失去了键盘焦点。 */
    var onWindowFocus: ((Boolean) -> Unit)? = null

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.keyCode == KeyEvent.KEYCODE_BACK && event.action == KeyEvent.ACTION_UP) {
            if (onBack?.invoke() == true) return true
        }
        return super.dispatchKeyEvent(event)
    }

    override fun dispatchTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_OUTSIDE) {
            onOutsideTouch?.invoke()
            return true
        }
        return super.dispatchTouchEvent(event)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        onScreenChanged?.invoke()
    }

    override fun onWindowFocusChanged(hasWindowFocus: Boolean) {
        super.onWindowFocusChanged(hasWindowFocus)
        onWindowFocus?.invoke(hasWindowFocus)
    }
}

/** 显示文字的地方。在文字的末尾画一个会闪的方块光标。 */
internal class TerminalTextView(context: Context) : TextView(context) {

    private val cursorPaint = Paint()

    /** 光标这一刻是亮着还是灭着。 */
    var blockCursorOn: Boolean = false
        set(value) {
            if (field != value) {
                field = value
                invalidate()
            }
        }

    var cursorColor: Int
        get() = cursorPaint.color
        set(value) {
            cursorPaint.color = value
            invalidate()
        }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        if (!blockCursorOn) return
        val layout = layout ?: return
        // 排版可能比字慢半拍：只在排版认识的范围里找位置
        val end = minOf(text.length, layout.text.length)
        try {
            val line = layout.getLineForOffset(end)
            val left = layout.getPrimaryHorizontal(end) + totalPaddingLeft
            val top = (layout.getLineTop(line) + totalPaddingTop).toFloat()
            val bottom = (layout.getLineBaseline(line) + layout.getLineDescent(line) + totalPaddingTop).toFloat()
            val width = paint.measureText("M") * 0.6f
            canvas.drawRect(left, top + (bottom - top) * 0.12f, left + width, bottom, cursorPaint)
        } catch (error: IndexOutOfBoundsException) {
            // 光标只是个装饰：这一下画不出来就不画，不能因为它让整个程序崩掉
        }
    }
}

/** 输入框。键盘开着的时候按返回键，先告诉外面一声。 */
internal class InputField(context: Context) : EditText(context) {

    var onBackWhileTyping: (() -> Unit)? = null

    override fun onKeyPreIme(keyCode: Int, event: KeyEvent): Boolean {
        if (keyCode == KeyEvent.KEYCODE_BACK && event.action == KeyEvent.ACTION_UP) {
            onBackWhileTyping?.invoke()
        }
        return super.onKeyPreIme(keyCode, event)
    }
}
