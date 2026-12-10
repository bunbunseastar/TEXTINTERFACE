package ati.core

/**
 * 程序的版本号，写成「主.次.修订」。
 *
 * [code] 是安卓安装包里那个只增不减的数字版本号：主*10000 + 次*100 + 修订。
 * 所以次版本和修订号都只能是 0–99。
 */
data class Version(val major: Int, val minor: Int, val patch: Int) : Comparable<Version> {

    init {
        require(major in 0..9999) { "主版本号要在 0–9999 之间：$major" }
        require(minor in 0..99) { "次版本号要在 0–99 之间：$minor" }
        require(patch in 0..99) { "修订号要在 0–99 之间：$patch" }
    }

    val code: Int get() = major * 10000 + minor * 100 + patch

    override fun compareTo(other: Version): Int = code.compareTo(other.code)

    override fun toString(): String = "$major.$minor.$patch"

    companion object {
        private val PATTERN = Regex("""^(\d{1,4})\.(\d{1,2})\.(\d{1,2})$""")

        /** 认不出来就返回 null。 */
        fun parseOrNull(text: String): Version? {
            val match = PATTERN.matchEntire(text.trim()) ?: return null
            val (major, minor, patch) = match.destructured
            return Version(major.toInt(), minor.toInt(), patch.toInt())
        }

        fun parse(text: String): Version =
            parseOrNull(text) ?: throw IllegalArgumentException("版本号要写成 主.次.修订，现在是：$text")
    }
}
