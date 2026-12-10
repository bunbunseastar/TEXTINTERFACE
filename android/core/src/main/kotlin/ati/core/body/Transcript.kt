package ati.core.body

/** 屏幕上的一段字是谁的。决定用什么颜色显示。 */
enum class Voice {
    /** 她说的 */
    HER,

    /** 用户输入的 */
    USER,

    /** 程序的提示（例如「现在用的是测试后端」） */
    NOTICE,
}

/** 她的字的样子：字号（sp）和颜色（"#rrggbb"）。 */
data class TextStyle(val fontSize: Int, val color: String)

/**
 * 一段字。[style] 只有她的字才有；没有的按窗口默认的样子画。
 * [tag]：这段字是她放的一个选项、一张图（图是一个占位的字），画的一边照它画成可以点的样子；平常的字是 null。
 */
data class Segment(val voice: Voice, val text: String, val style: TextStyle? = null, val tag: InlineTag? = null)

/**
 * 她的窗口里现在显示着的全部文字。
 *
 * 只记「有哪些字、各是谁的、她的字是什么样子」，不管怎么画。画的那一边（安卓的悬浮窗）听 [Listener]，
 * 照着增、删、清；窗口收起再打开时，用 [snapshot] 重新画一遍。
 *
 * 文字有上限：超过 [maxChars] 时从最前面成行地删掉，留下大约四分之三。
 */
class Transcript(private val maxChars: Int = 20_000) {

    interface Listener {
        fun appended(voice: Voice, text: String, style: TextStyle?, tag: InlineTag?)

        /** 最前面的 [chars] 个字被删掉了。 */
        fun trimmed(chars: Int)

        fun cleared()
    }

    private class Run(val voice: Voice, val style: TextStyle?, val text: StringBuilder, val tag: InlineTag? = null)

    var listener: Listener? = null

    private val runs = ArrayDeque<Run>()

    var length: Int = 0
        private set

    init {
        require(maxChars >= 16) { "maxChars 太小：$maxChars" }
    }

    val endsWithNewline: Boolean
        get() = runs.lastOrNull()?.text?.lastOrNull() == '\n'

    fun append(voice: Voice, text: String, style: TextStyle? = null, tag: InlineTag? = null) {
        if (text.isEmpty()) return
        val normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        val last = runs.lastOrNull()
        // 选项、图各自单独一段，不和前后的字连在一起
        if (last != null && tag == null && last.tag == null && last.voice == voice && last.style == style) {
            last.text.append(normalized)
        } else {
            runs.addLast(Run(voice, style, StringBuilder(normalized), tag))
        }
        length += normalized.length
        listener?.appended(voice, normalized, style, tag)
        trimIfNeeded()
    }

    /** 接下来的字要从新的一行开始：现在不在行首的话，先换行。 */
    fun beginLine() {
        val last = runs.lastOrNull() ?: return
        if (last.text.lastOrNull() != '\n') append(last.voice, "\n", last.style)
    }

    /** 在末尾空出一行。已经空着、或者什么都还没有时不做。 */
    fun blankLine() {
        val last = runs.lastOrNull() ?: return
        if (endsWithBlankLine) return
        append(last.voice, if (last.text.lastOrNull() == '\n') "\n" else "\n\n", last.style)
    }

    /** 末尾已经有一个空行（最后两个字都是换行）。 */
    val endsWithBlankLine: Boolean
        get() {
            if (length < 2) return false
            return charAt(length - 1) == '\n' && charAt(length - 2) == '\n'
        }

    fun clear() {
        if (length == 0) return
        runs.clear()
        length = 0
        listener?.cleared()
    }

    fun snapshot(): List<Segment> = runs.map { Segment(it.voice, it.text.toString(), it.style, it.tag) }

    fun plainText(): String = runs.joinToString("") { it.text }

    private fun trimIfNeeded() {
        if (length <= maxChars) return
        val keep = maxChars * 3 / 4
        var remove = length - keep

        // 尽量删到一整行的末尾
        val newline = indexOfNewlineFrom(remove - 1)
        if (newline >= 0 && newline + 1 < length) {
            remove = newline + 1
        } else if (Character.isLowSurrogate(charAt(remove))) {
            remove++ // 没有换行可以对齐时，至少不把一个字切成两半
        }

        var left = remove
        while (left > 0) {
            val first = runs.first()
            if (first.text.length <= left) {
                left -= first.text.length
                runs.removeFirst()
            } else {
                first.text.delete(0, left)
                left = 0
            }
        }
        length -= remove
        listener?.trimmed(remove)
    }

    private fun charAt(index: Int): Char {
        var offset = index
        for (run in runs) {
            if (offset < run.text.length) return run.text[offset]
            offset -= run.text.length
        }
        throw IndexOutOfBoundsException("index=$index length=$length")
    }

    /** 从 [start] 起（含）第一个换行的位置；没有则 -1。 */
    private fun indexOfNewlineFrom(start: Int): Int {
        var base = 0
        for (run in runs) {
            val end = base + run.text.length
            if (end > start) {
                val found = run.text.indexOf("\n", maxOf(0, start - base))
                if (found >= 0) return base + found
            }
            base = end
        }
        return -1
    }
}
