package ati.app

import android.app.Activity
import android.content.Context
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/*
 * 几个页面共用的小零件：一行字、一个按钮、一排按钮、一段空白、输入框、设置页的架子。
 * 界面都是用代码搭的，没有另外的布局文件。
 */

internal fun Context.dp(value: Int): Int =
    TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), resources.displayMetrics).toInt()

/** 一行（或一段）字。[color] 是颜色资源。 */
internal fun Context.textLine(text: CharSequence, sizeSp: Float, color: Int): TextView = TextView(this).apply {
    this.text = text
    typeface = Typeface.MONOSPACE
    setTextSize(TypedValue.COMPLEX_UNIT_SP, sizeSp)
    setTextColor(getColor(color))
    setLineSpacing(dp(3).toFloat(), 1f)
}

/** 带边框的背景：按钮、输入框用。 */
internal fun Context.boxBackground(): GradientDrawable = GradientDrawable().apply {
    setColor(getColor(R.color.ati_bg))
    setStroke(dp(1), getColor(R.color.ati_line))
    cornerRadius = dp(6).toFloat()
}

internal fun Context.textButton(label: CharSequence, sizeSp: Float = 15f, onClick: () -> Unit): TextView =
    TextView(this).apply {
        text = label
        typeface = Typeface.MONOSPACE
        setTextSize(TypedValue.COMPLEX_UNIT_SP, sizeSp)
        setTextColor(getColor(R.color.ati_text))
        gravity = Gravity.CENTER
        setPadding(dp(18), dp(11), dp(18), dp(11))
        background = boxBackground()
        isClickable = true
        isFocusable = true
        setOnClickListener { onClick() }
    }

/** 几个按钮排成一行，各占自己的宽度。 */
internal fun Context.buttonRow(vararg items: View): View = LinearLayout(this).apply {
    orientation = LinearLayout.HORIZONTAL
    for ((index, item) in items.withIndex()) {
        val params = LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT)
        if (index > 0) params.marginStart = dp(10)
        addView(item, params)
    }
}

/** 很多按钮排成几行，每行 [columns] 个，一样宽。 */
internal fun Context.buttonGrid(columns: Int, items: List<View>): View = LinearLayout(this).apply {
    orientation = LinearLayout.VERTICAL
    for ((rowIndex, row) in items.chunked(columns).withIndex()) {
        val line = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        for (column in 0 until columns) {
            val params = LinearLayout.LayoutParams(0, MATCH_PARENT, 1f)
            if (column > 0) params.marginStart = dp(8)
            // 最后一行不满时用空白占位，按钮才不会被拉宽
            line.addView(row.getOrNull(column) ?: View(context), params)
        }
        val params = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT)
        if (rowIndex > 0) params.topMargin = dp(8)
        addView(line, params)
    }
}

internal fun Context.spacer(heightDp: Int): View = View(this).apply {
    layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, dp(heightDp))
}

/**
 * 框里自己滚动的那一块：最多露出前 [visibleRows] 条那么高，多出来的在框里上下滑着看。
 * 条数不够时有多少占多少。滑到头以后手指接着滑，就轮到整页动。
 */
internal class RowScroll(context: Context) : ScrollView(context) {
    /** 一次露出几条 */
    var visibleRows = 4

    private var lastY = 0f

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        // 先按内容有多高量一遍，再收到「前几条」那么高
        super.onMeasure(widthMeasureSpec, MeasureSpec.makeMeasureSpec(0, MeasureSpec.UNSPECIFIED))
        val column = getChildAt(0) as? ViewGroup ?: return
        if (column.childCount <= visibleRows) return
        var height = paddingTop + paddingBottom + column.paddingTop
        for (index in 0 until visibleRows) {
            val row = column.getChildAt(index)
            val margins = row.layoutParams as? ViewGroup.MarginLayoutParams
            height += row.measuredHeight + (margins?.topMargin ?: 0) + (margins?.bottomMargin ?: 0)
        }
        // 再露出下一条的一个边，看得出下面还有
        height += context.dp(PEEK_DP)
        setMeasuredDimension(measuredWidth, minOf(height, measuredHeight))
    }

    override fun dispatchTouchEvent(event: MotionEvent): Boolean {
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                lastY = event.y
                parent?.requestDisallowInterceptTouchEvent(true)
            }
            MotionEvent.ACTION_MOVE -> {
                val moved = event.y - lastY
                lastY = event.y
                // 手指往上推是要看下面的。框里这个方向已经到头了，就把这一下让给整页
                val canGoOn = when {
                    moved < 0 -> canScrollVertically(1)
                    moved > 0 -> canScrollVertically(-1)
                    else -> true
                }
                parent?.requestDisallowInterceptTouchEvent(canGoOn)
            }
        }
        return super.dispatchTouchEvent(event)
    }

    private companion object {
        const val PEEK_DP = 22
    }
}

/**
 * 一个带边框、里面自己滚动的列表框。返回整个框和往里放一条一条东西的那一栏。
 * 每一条要作为一个整体放进去（框的高度是照前 [visibleRows] 条算的）。
 */
internal fun Context.listBox(visibleRows: Int = 4): Pair<View, LinearLayout> {
    val column = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        showDividers = LinearLayout.SHOW_DIVIDER_MIDDLE
        dividerDrawable = GradientDrawable().apply {
            setColor(getColor(R.color.ati_line))
            setSize(0, dp(1))
        }
    }
    val scroll = RowScroll(this).apply {
        this.visibleRows = visibleRows
        background = boxBackground()
        // 边框那一圈不让内容盖住
        setPadding(dp(1), dp(1), dp(1), dp(1))
        isVerticalScrollBarEnabled = true
        isScrollbarFadingEnabled = false
        isFocusable = false
        addView(column, MATCH_PARENT, WRAP_CONTENT)
    }
    return scroll to column
}

/**
 * 列表框里的一条：上面一行小字（[head]），右边一个小按钮（[actionLabel]），下面是正文（[body]，最多露三行）。
 * [onOpen]：点正文时做什么（看全文）。
 */
internal fun Context.listRow(
    head: CharSequence,
    body: CharSequence?,
    actionLabel: CharSequence?,
    onAction: (() -> Unit)?,
    onOpen: (() -> Unit)? = null,
): View = LinearLayout(this).apply {
    orientation = LinearLayout.VERTICAL
    setPadding(dp(12), dp(8), dp(10), dp(10))
    val top = LinearLayout(context).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
    }
    top.addView(textLine(head, 12f, if (body == null) R.color.ati_text else R.color.ati_dim), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
    if (actionLabel != null && onAction != null) {
        val button = textButton(actionLabel, 12f, onAction).apply { setPadding(dp(12), dp(6), dp(12), dp(6)) }
        top.addView(button, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = dp(8) })
    }
    addView(top, MATCH_PARENT, WRAP_CONTENT)
    if (body != null) {
        val text = textLine(body, 14f, R.color.ati_text).apply {
            maxLines = 3
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        addView(text, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(4) })
    }
    if (onOpen != null) {
        isClickable = true
        setOnClickListener { onOpen() }
    }
}

internal data class Edges(val left: Int, val top: Int, val right: Int, val bottom: Int)

/**
 * 界面四边要让出多少：状态栏、导航条、挖孔。
 * [withKeyboard]：键盘弹出来时，底下把键盘的高度也让出来。
 */
internal fun systemEdges(insets: WindowInsets, withKeyboard: Boolean = false): Edges {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
        val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
        val keyboard = if (withKeyboard) insets.getInsets(WindowInsets.Type.ime()).bottom else 0
        return Edges(bars.left, bars.top, bars.right, maxOf(bars.bottom, keyboard))
    }
    // 老系统上这几个数已经把键盘算进去了
    @Suppress("DEPRECATION")
    return Edges(
        insets.systemWindowInsetLeft,
        insets.systemWindowInsetTop,
        insets.systemWindowInsetRight,
        insets.systemWindowInsetBottom,
    )
}

/** 一个输入框。[secret] 为真时输入的字显示成圆点（填密钥用）。 */
internal fun Context.inputBox(hint: CharSequence, secret: Boolean = false): EditText = EditText(this).apply {
    typeface = Typeface.MONOSPACE
    setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
    setTextColor(getColor(R.color.ati_text))
    setHintTextColor(getColor(R.color.ati_dim))
    this.hint = hint
    background = boxBackground()
    setPadding(dp(12), dp(10), dp(12), dp(10))
    isSingleLine = true
    inputType = if (secret) {
        InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
    } else {
        InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
    }
    // 密钥和地址不交给系统的「自动填充」去记
    importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
}

/**
 * 设置页的架子：顶上固定一条（标题和「返回」），下面是可以滑动的内容。
 * 返回整页和放内容的那一栏。
 */
internal fun Activity.settingsPage(title: CharSequence, onBack: (() -> Unit)? = null): Pair<View, LinearLayout> {
    val top = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        setPadding(dp(20), dp(14), dp(20), dp(12))
    }
    top.addView(textLine(title, 18f, R.color.ati_text), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
    top.addView(textButton(getString(R.string.page_back), 13f) { if (onBack != null) onBack() else finish() })

    val content = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        // 底下多留一截：她的窗口挡着的时候，能把内容滑到窗口上面来
        setPadding(dp(20), dp(16), dp(20), dp(260))
    }
    val scroll = ScrollView(this).apply {
        isFillViewport = true
        isFocusable = false
        addView(content, MATCH_PARENT, WRAP_CONTENT)
    }
    val page = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        addView(top, MATCH_PARENT, WRAP_CONTENT)
        addView(View(context).apply { setBackgroundColor(getColor(R.color.ati_line)) }, MATCH_PARENT, dp(1))
        addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
    }
    // 界面会铺到状态栏和导航条底下，把内容让出来；键盘弹出时底下也让出来
    page.setOnApplyWindowInsetsListener { view, insets ->
        val edges = systemEdges(insets, withKeyboard = true)
        view.setPadding(edges.left, edges.top, edges.right, edges.bottom)
        insets
    }
    return page to content
}
