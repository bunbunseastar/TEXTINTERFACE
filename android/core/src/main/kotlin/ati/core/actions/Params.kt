package ati.core.actions

/*
 * 动作参数的严格校验。
 *
 * - 不认识的参数会被拒绝，而不是悄悄忽略；
 * - 类型不做猜测式转换：整数参数不接受 "360"、true 或 360.5，数字参数不接受文字；
 * - 这里的取值范围是「硬性边界」（见 [Hard]），超出即为非法参数。更细的限制
 *   （屏幕可用区域、用户设的上限）在执行时处理，见 Handlers.kt。
 */

/** 参数不合法。[message] 是一句给人看的中文说明，逐个参数列出问题。 */
class InvalidParams(message: String) : Exception(message)

/** 一个参数的说明，给动作测试页和以后的提示词用。 */
data class ParamDoc(
    val name: String,
    /** "文字" / "整数" / "数字" / "颜色" / "选项" */
    val type: String,
    val required: Boolean,
    val description: String,
)

/**
 * 照规矩从一份参数里一样一样取值。
 *
 * 取的时候遇到问题不马上停，先记下来；全部取完以后 [finish] 一次报出所有问题，
 * 包括「有不认识的参数」。
 */
class ParamReader(private val raw: Map<String, Any?>) {
    private val problems = ArrayList<String>()
    private val known = HashSet<String>()

    private fun problem(name: String, text: String) {
        problems.add("$name：$text")
    }

    /** 这个参数写了没有（写成 null 算没写）。 */
    private fun present(name: String): Boolean {
        known.add(name)
        return raw[name] != null
    }

    /** 必填的文字。[clean] 为真时统一换行符，并拒绝换行、制表符以外的控制字符。 */
    fun text(name: String, maxLength: Int, clean: Boolean = true): String {
        if (!present(name)) {
            problem(name, if (raw.containsKey(name)) "必须是文字" else "缺少这个必填参数")
            return ""
        }
        var value = raw[name] as? String ?: run {
            problem(name, "必须是文字")
            return ""
        }
        if (clean) {
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            val bad = value.firstOrNull { it != '\n' && it != '\t' && (it.code < 0x20 || it.code == 0x7F) }
            if (bad != null) {
                problem(name, "文字中含有不允许的控制字符（U+${bad.code.toString(16).uppercase().padStart(4, '0')}）")
                return ""
            }
        }
        if (value.isEmpty()) {
            problem(name, "不能为空")
            return ""
        }
        if (value.codePointCount(0, value.length) > maxLength) {
            problem(name, "太长（最多 $maxLength 个字符）")
            return ""
        }
        return value
    }

    /** 必填的一行字：去掉首尾空白，不能有换行或控制字符。 */
    fun oneLine(name: String, maxLength: Int): String {
        if (!present(name)) {
            problem(name, if (raw.containsKey(name)) "必须是文字" else "缺少这个必填参数")
            return ""
        }
        val value = (raw[name] as? String ?: run {
            problem(name, "必须是文字")
            return ""
        }).trim()
        if (value.isEmpty()) {
            problem(name, "不能是空的")
            return ""
        }
        if (value.any { it.code < 0x20 || it.code == 0x7F }) {
            problem(name, "只能是一行字，不能有换行或控制字符")
            return ""
        }
        if (value.codePointCount(0, value.length) > maxLength) {
            problem(name, "太长（最多 $maxLength 个字符）")
            return ""
        }
        return value
    }

    /** 必填的整数。 */
    fun int(name: String, min: Int, max: Int): Int {
        if (!present(name)) {
            problem(name, if (raw.containsKey(name)) "必须是整数" else "缺少这个必填参数")
            return min
        }
        return readInt(name, min, max) ?: min
    }

    /** 可以不写的整数。 */
    fun optionalInt(name: String, min: Int, max: Int): Int? =
        if (present(name)) readInt(name, min, max) else null

    private fun readInt(name: String, min: Int, max: Int): Int? {
        val value: Long = when (val item = raw[name]) {
            is Long -> item
            is Int -> item.toLong()
            is Short -> item.toLong()
            is Byte -> item.toLong()
            else -> {
                problem(name, "必须是整数")
                return null
            }
        }
        if (value < min) {
            problem(name, "不能小于 $min")
            return null
        }
        if (value > max) {
            problem(name, "不能大于 $max")
            return null
        }
        return value.toInt()
    }

    /** 必填的数字（整数、小数都行）。 */
    fun number(name: String, min: Double, max: Double): Double {
        if (!present(name)) {
            problem(name, if (raw.containsKey(name)) "必须是数字" else "缺少这个必填参数")
            return min
        }
        return readNumber(name, min, max) ?: min
    }

    /** 可以不写的数字。 */
    fun optionalNumber(name: String, min: Double, max: Double): Double? =
        if (present(name)) readNumber(name, min, max) else null

    private fun readNumber(name: String, min: Double, max: Double): Double? {
        val value: Double = when (val item = raw[name]) {
            is Double -> item
            is Float -> item.toDouble()
            is Long -> item.toDouble()
            is Int -> item.toDouble()
            is Short -> item.toDouble()
            is Byte -> item.toDouble()
            else -> {
                problem(name, "必须是数字")
                return null
            }
        }
        if (value.isNaN() || value.isInfinite()) {
            problem(name, "必须是有限的数字")
            return null
        }
        if (value < min) {
            problem(name, "不能小于 ${plain(min)}")
            return null
        }
        if (value > max) {
            problem(name, "不能大于 ${plain(max)}")
            return null
        }
        return value
    }

    /** 必填的颜色，"#rrggbb"。 */
    fun color(name: String): String {
        if (!present(name)) {
            problem(name, if (raw.containsKey(name)) "必须是文字" else "缺少这个必填参数")
            return "#000000"
        }
        val value = raw[name] as? String ?: run {
            problem(name, "必须是文字")
            return "#000000"
        }
        if (!COLOR.matches(value)) {
            problem(name, "格式不对（颜色应写成 \"#rrggbb\"）")
            return "#000000"
        }
        return value
    }

    /** 可以不写的选项：只能是 [allowed] 里的一个，不写就是 [default]。 */
    fun choice(name: String, allowed: List<String>, default: String): String {
        if (!present(name)) return default
        val value = raw[name] as? String
        if (value == null || value !in allowed) {
            problem(name, "只能是 ${allowed.joinToString("、")} 之一")
            return default
        }
        return value
    }

    /** 必填的选项：只能是 [allowed] 里的一个。 */
    fun requiredChoice(name: String, allowed: List<String>): String {
        if (!present(name)) {
            problem(name, if (raw.containsKey(name)) "只能是 ${allowed.joinToString("、")} 之一" else "缺少这个必填参数")
            return allowed.first()
        }
        val value = raw[name] as? String
        if (value == null || value !in allowed) {
            problem(name, "只能是 ${allowed.joinToString("、")} 之一")
            return allowed.first()
        }
        return value
    }

    /** 可以不写的文字，去掉首尾空白后原样给出（不写就是 null）。给要自己再检查一遍的参数用，问题用 [reject] 报。 */
    fun optionalString(name: String): String? {
        if (!present(name)) return null
        val value = raw[name] as? String ?: run {
            problem(name, "必须是文字")
            return null
        }
        return value.trim()
    }

    /** 可以不写的一行字（不写就是空的）：去掉首尾空白，不能有换行或控制字符。 */
    fun optionalOneLine(name: String, maxLength: Int): String {
        val value = optionalString(name) ?: return ""
        if (value.any { it.code < 0x20 || it.code == 0x7F }) {
            problem(name, "只能是一行字，不能有换行或控制字符")
            return ""
        }
        if (value.codePointCount(0, value.length) > maxLength) {
            problem(name, "太长（最多 $maxLength 个字符）")
            return ""
        }
        return value
    }

    /** 可以不写的一串整数（不写就是空的），例如几个编号。 */
    fun optionalIntList(name: String, min: Long, max: Long, maxSize: Int): List<Long> {
        if (!present(name)) return emptyList()
        val items = raw[name] as? List<*> ?: run {
            problem(name, "必须是一串整数，写成 [1, 2]")
            return emptyList()
        }
        if (items.size > maxSize) {
            problem(name, "太多（最多 $maxSize 个）")
            return emptyList()
        }
        val values = ArrayList<Long>()
        for (item in items) {
            val value = when (item) {
                is Long -> item
                is Int -> item.toLong()
                is Short -> item.toLong()
                is Byte -> item.toLong()
                else -> {
                    problem(name, "里面只能是整数")
                    return emptyList()
                }
            }
            if (value < min || value > max) {
                problem(name, "里面的数要在 $min 到 $max 之间")
                return emptyList()
            }
            values.add(value)
        }
        return values
    }

    /**
     * 必填的一串文字（例如几个选项、图的各行）。[oneLine] 为真时每一项去掉首尾空白、不能是空的、不能有换行；
     * 不管怎样都不能有控制字符。
     */
    fun stringList(name: String, maxItems: Int, maxLength: Int, oneLine: Boolean): List<String> {
        if (!present(name)) {
            problem(name, if (raw.containsKey(name)) "必须是一串文字，写成 [\"…\", \"…\"]" else "缺少这个必填参数")
            return emptyList()
        }
        val items = raw[name] as? List<*> ?: run {
            problem(name, "必须是一串文字，写成 [\"…\", \"…\"]")
            return emptyList()
        }
        if (items.isEmpty()) {
            problem(name, "至少要有一项")
            return emptyList()
        }
        if (items.size > maxItems) {
            problem(name, "太多（最多 $maxItems 项）")
            return emptyList()
        }
        val values = ArrayList<String>()
        for ((number, item) in items.withIndex()) {
            var value = item as? String ?: run {
                problem(name, "第 ${number + 1} 项必须是文字")
                return emptyList()
            }
            if (oneLine) value = value.trim()
            if (value.any { it.code < 0x20 || it.code == 0x7F }) {
                problem(name, "第 ${number + 1} 项只能是一行字，不能有换行或控制字符")
                return emptyList()
            }
            if (oneLine && value.isEmpty()) {
                problem(name, "第 ${number + 1} 项是空的")
                return emptyList()
            }
            if (value.codePointCount(0, value.length) > maxLength) {
                problem(name, "第 ${number + 1} 项太长（最多 $maxLength 个字符）")
                return emptyList()
            }
            values.add(value)
        }
        return values
    }

    /** 必填的一串颜色，每一个都写成 "#rrggbb"。 */
    fun colorList(name: String, maxItems: Int): List<String> {
        val values = stringList(name, maxItems, 7, oneLine = true)
        val bad = values.indexOfFirst { !COLOR.matches(it) }
        if (bad >= 0) {
            problem(name, "第 ${bad + 1} 个颜色格式不对（应写成 \"#rrggbb\"）")
            return emptyList()
        }
        return values.map { it.lowercase() }
    }

    /** 可以不写的是非（true / false），不写就是 [default]。 */
    fun optionalBool(name: String, default: Boolean): Boolean {
        if (!present(name)) return default
        return raw[name] as? Boolean ?: run {
            problem(name, "只能是 true 或 false")
            default
        }
    }

    /** 调用的人自己查出来的问题（和别的问题一起在 [finish] 里报）。 */
    fun reject(name: String, text: String) {
        problem(name, text)
    }

    /** 全部取完了：有问题（包括不认识的参数）就报出来。 */
    fun finish() {
        for (key in raw.keys) {
            if (key !in known) problem(key, "不认识的参数")
        }
        if (problems.isNotEmpty()) throw InvalidParams(problems.joinToString("；"))
    }

    private companion object {
        val COLOR = Regex("^#[0-9a-fA-F]{6}$")
    }
}

/** 把数字写得好看一点：600.0 → 600，0.3 → 0.3。 */
internal fun plain(value: Double): String =
    if (value == Math.floor(value) && Math.abs(value) < 1e15) value.toLong().toString() else value.toString()

/** 照 [build] 取出参数；有任何问题抛 [InvalidParams]。 */
fun <P> readParams(raw: Map<String, Any?>, build: ParamReader.() -> P): P {
    val reader = ParamReader(raw)
    val value = reader.build()
    reader.finish()
    return value
}

// ---- 各个动作的参数 ----

/** 不需要参数的动作。 */
object NoParams

data class TypeTextParams(
    /** 要逐字输出的文字 */
    val text: String,
    /** 速度（每秒字符数）。不填时使用默认速度。 */
    val speed: Double?,
)

data class AppendTextParams(val text: String)

/** 窗口的宽度和高度（dp） */
data class ResizeWindowParams(val width: Int, val height: Int)

/** 窗口左上角在屏幕可用区域里的位置（dp） */
data class MoveWindowParams(val x: Int, val y: Int)

/** 字号（sp） */
data class SetFontSizeParams(val size: Int)

/** 颜色，"#rrggbb" */
data class SetTextColorParams(val color: String)

/** 不透明度，0 到 1。过低的值会被提高到允许的最低值。 */
data class SetOpacityParams(val opacity: Double)

data class WaitParams(val seconds: Double)

data class WiggleParams(
    /** shake：左右抖；jump：上下跳 */
    val kind: String,
    val times: Int,
)

data class ShoutParams(
    /** 喊的话（一行） */
    val text: String,
    /** 字号（sp）。不填时用允许的最大值。 */
    val size: Int?,
)
