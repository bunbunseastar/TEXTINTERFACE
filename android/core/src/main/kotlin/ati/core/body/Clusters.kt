package ati.core.body

private const val ZWJ = 0x200D

private fun isRegionalIndicator(codePoint: Int): Boolean = codePoint in 0x1F1E6..0x1F1FF

/** [codePoint] 是否应当和前面的字符合在一起显示（不能被拆开逐个输出）。 */
private fun extendsPrevious(codePoint: Int, previous: Int, countInCluster: Int): Boolean {
    if (previous == '\n'.code) return false
    if (codePoint == ZWJ || previous == ZWJ) return true // 用零宽连接符拼成的 emoji，例如家庭、职业
    if (codePoint in 0xFE00..0xFE0F) return true // 变体选择符
    if (codePoint in 0x1F3FB..0x1F3FF) return true // emoji 肤色修饰符
    if (codePoint in 0xE0020..0xE007F) return true // emoji 标签字符
    if (isRegionalIndicator(codePoint) && countInCluster == 1 && isRegionalIndicator(previous)) {
        return true // 两个区域指示符组成一面旗
    }
    // 组合用字符，例如颜文字 ( ͡° ͜ʖ ͡°) 里的 U+0361
    return when (Character.getType(codePoint)) {
        Character.NON_SPACING_MARK.toInt(),
        Character.ENCLOSING_MARK.toInt(),
        Character.COMBINING_SPACING_MARK.toInt() -> true
        else -> false
    }
}

/**
 * 把文字拆成逐个输出的单位。
 *
 * 一般情况下一个字符一个单位；组合字符、变体选择符、拼接 emoji 等会和前面的字符
 * 保持在一起，避免输出过程中出现半个符号。
 */
fun splitClusters(text: String): List<String> {
    val clusters = ArrayList<String>()
    val current = StringBuilder()
    var previous = -1
    var count = 0
    var index = 0
    while (index < text.length) {
        val codePoint = text.codePointAt(index)
        index += Character.charCount(codePoint)
        if (count > 0 && extendsPrevious(codePoint, previous, count)) {
            current.appendCodePoint(codePoint)
            count++
        } else {
            if (count > 0) clusters.add(current.toString())
            current.setLength(0)
            current.appendCodePoint(codePoint)
            count = 1
        }
        previous = codePoint
    }
    if (count > 0) clusters.add(current.toString())
    return clusters
}
