package ati.core.json

/** JSON 文本不合法，或者要写出去的值不是 JSON 能表示的。 */
class JsonError(message: String) : Exception(message)

/**
 * 一个小而严格的 JSON 读写器。
 *
 * 为什么自己写：这一层不依赖安卓，也不想为了读几条动作指令多带一个库；
 * 而且这里要的规矩比一般的库严——重复的键、嵌得太深、数字后面跟着别的东西，一律算错，
 * 整数和小数分得清（动作参数里「整数」不接受 360.5）。
 *
 * 读出来的值只有这几种：
 * - 对象 → `Map<String, Any?>`（保持原来的顺序）
 * - 数组 → `List<Any?>`
 * - 字符串 → `String`
 * - 没有小数点和指数、放得进 64 位的整数 → `Long`；其余数字 → `Double`
 * - true / false → `Boolean`
 * - null → `null`
 */
object Json {

    /** 对象和数组最多嵌多少层。 */
    const val MAX_DEPTH = 64

    fun parse(text: String): Any? {
        val parser = Parser(text)
        parser.skipWhitespace()
        val value = parser.readValue(0)
        parser.skipWhitespace()
        if (!parser.atEnd()) parser.fail("后面多出了别的内容")
        return value
    }

    /**
     * 从 [text] 的第 [start] 个字符起读一个值，后面跟着什么都不管。
     * 用来从夹着说明文字的模型输出里把 JSON 挑出来。读不出来时抛 [JsonError]。
     */
    fun parseAt(text: String, start: Int): Any? {
        val parser = Parser(text, start)
        parser.skipWhitespace()
        return parser.readValue(0)
    }

    fun write(value: Any?): String {
        val out = StringBuilder()
        writeValue(out, value, 0)
        return out.toString()
    }

    // ---- 写 ----

    private fun writeValue(out: StringBuilder, value: Any?, depth: Int) {
        if (depth > MAX_DEPTH) throw JsonError("嵌套层数太多")
        when (value) {
            null -> out.append("null")
            is Boolean -> out.append(if (value) "true" else "false")
            is String -> writeString(out, value)
            is Byte, is Short, is Int, is Long -> out.append(value.toString())
            is Float -> writeDouble(out, value.toDouble())
            is Double -> writeDouble(out, value)
            is Map<*, *> -> {
                out.append('{')
                var first = true
                for ((key, item) in value) {
                    if (key !is String) throw JsonError("对象的键必须是文字")
                    if (!first) out.append(',')
                    first = false
                    writeString(out, key)
                    out.append(':')
                    writeValue(out, item, depth + 1)
                }
                out.append('}')
            }
            is Iterable<*> -> {
                out.append('[')
                var first = true
                for (item in value) {
                    if (!first) out.append(',')
                    first = false
                    writeValue(out, item, depth + 1)
                }
                out.append(']')
            }
            else -> throw JsonError("这种值写不成 JSON：${value::class.simpleName}")
        }
    }

    private fun writeDouble(out: StringBuilder, value: Double) {
        if (value.isNaN() || value.isInfinite()) throw JsonError("不是有限的数字，写不成 JSON")
        out.append(value.toString())
    }

    private fun writeString(out: StringBuilder, value: String) {
        out.append('"')
        for (ch in value) {
            when (ch) {
                '"' -> out.append("\\\"")
                '\\' -> out.append("\\\\")
                '\n' -> out.append("\\n")
                '\r' -> out.append("\\r")
                '\t' -> out.append("\\t")
                '\b' -> out.append("\\b")
                '\u000C' -> out.append("\\f")
                else -> if (ch.code < 0x20) {
                    out.append("\\u").append(ch.code.toString(16).padStart(4, '0'))
                } else {
                    out.append(ch)
                }
            }
        }
        out.append('"')
    }

    // ---- 读 ----

    private class Parser(private val text: String, start: Int = 0) {
        private var pos = start

        fun atEnd(): Boolean = pos >= text.length

        fun fail(message: String): Nothing = throw JsonError("第 ${pos + 1} 个字符处：$message")

        fun skipWhitespace() {
            while (pos < text.length) {
                val ch = text[pos]
                if (ch == ' ' || ch == '\n' || ch == '\r' || ch == '\t') pos++ else break
            }
        }

        fun readValue(depth: Int): Any? {
            if (atEnd()) fail("内容不完整")
            return when (val ch = text[pos]) {
                '{' -> readObject(depth)
                '[' -> readArray(depth)
                '"' -> readString()
                't' -> readWord("true", true)
                'f' -> readWord("false", false)
                'n' -> readWord("null", null)
                else -> if (ch == '-' || ch in '0'..'9') readNumber() else fail("这里不该出现「$ch」")
            }
        }

        private fun readWord(word: String, value: Any?): Any? {
            if (!text.startsWith(word, pos)) fail("这里不该出现「${text[pos]}」")
            pos += word.length
            return value
        }

        private fun readObject(depth: Int): Map<String, Any?> {
            if (depth >= MAX_DEPTH) fail("嵌套层数太多")
            pos++ // {
            val result = LinkedHashMap<String, Any?>()
            skipWhitespace()
            if (!atEnd() && text[pos] == '}') {
                pos++
                return result
            }
            while (true) {
                skipWhitespace()
                if (atEnd() || text[pos] != '"') fail("这里应该是用双引号括起来的键")
                val key = readString()
                skipWhitespace()
                if (atEnd() || text[pos] != ':') fail("键后面应该是冒号")
                pos++
                skipWhitespace()
                val value = readValue(depth + 1)
                if (result.containsKey(key)) fail("键「$key」出现了两次")
                result[key] = value
                skipWhitespace()
                if (atEnd()) fail("对象没有结束")
                when (text[pos]) {
                    ',' -> pos++
                    '}' -> {
                        pos++
                        return result
                    }
                    else -> fail("这里应该是逗号或者右花括号")
                }
            }
        }

        private fun readArray(depth: Int): List<Any?> {
            if (depth >= MAX_DEPTH) fail("嵌套层数太多")
            pos++ // [
            val result = ArrayList<Any?>()
            skipWhitespace()
            if (!atEnd() && text[pos] == ']') {
                pos++
                return result
            }
            while (true) {
                skipWhitespace()
                result.add(readValue(depth + 1))
                skipWhitespace()
                if (atEnd()) fail("数组没有结束")
                when (text[pos]) {
                    ',' -> pos++
                    ']' -> {
                        pos++
                        return result
                    }
                    else -> fail("这里应该是逗号或者右方括号")
                }
            }
        }

        private fun readString(): String {
            pos++ // 开头的引号
            val out = StringBuilder()
            while (true) {
                if (atEnd()) fail("文字没有用双引号结束")
                val ch = text[pos++]
                when {
                    ch == '"' -> return out.toString()
                    ch == '\\' -> {
                        if (atEnd()) fail("反斜杠后面没有内容")
                        when (val escape = text[pos++]) {
                            '"' -> out.append('"')
                            '\\' -> out.append('\\')
                            '/' -> out.append('/')
                            'n' -> out.append('\n')
                            'r' -> out.append('\r')
                            't' -> out.append('\t')
                            'b' -> out.append('\b')
                            'f' -> out.append('\u000C')
                            'u' -> out.append(readUnicodeEscape())
                            else -> {
                                pos--
                                fail("不认识的转义「\\$escape」")
                            }
                        }
                    }
                    ch.code < 0x20 -> {
                        pos--
                        fail("文字里不能直接出现控制字符（换行要写成 \\n）")
                    }
                    else -> out.append(ch)
                }
            }
        }

        private fun readUnicodeEscape(): Char {
            if (pos + 4 > text.length) fail("\\u 后面要有四位十六进制数")
            var code = 0
            repeat(4) {
                val digit = Character.digit(text[pos], 16)
                if (digit < 0) fail("\\u 后面要有四位十六进制数")
                code = code * 16 + digit
                pos++
            }
            return code.toChar()
        }

        private fun readNumber(): Any {
            val start = pos
            if (text[pos] == '-') pos++
            if (atEnd()) fail("数字不完整")
            if (text[pos] == '0') {
                pos++
            } else if (text[pos] in '1'..'9') {
                while (!atEnd() && text[pos] in '0'..'9') pos++
            } else {
                fail("数字不完整")
            }
            var whole = true
            if (!atEnd() && text[pos] == '.') {
                whole = false
                pos++
                if (atEnd() || text[pos] !in '0'..'9') fail("小数点后面要有数字")
                while (!atEnd() && text[pos] in '0'..'9') pos++
            }
            if (!atEnd() && (text[pos] == 'e' || text[pos] == 'E')) {
                whole = false
                pos++
                if (!atEnd() && (text[pos] == '+' || text[pos] == '-')) pos++
                if (atEnd() || text[pos] !in '0'..'9') fail("指数后面要有数字")
                while (!atEnd() && text[pos] in '0'..'9') pos++
            }
            val literal = text.substring(start, pos)
            if (whole) {
                val asLong = literal.toLongOrNull()
                if (asLong != null) return asLong
            }
            val asDouble = literal.toDoubleOrNull()
            if (asDouble == null || asDouble.isNaN() || asDouble.isInfinite()) {
                pos = start
                fail("数字太大了")
            }
            return asDouble
        }
    }
}
