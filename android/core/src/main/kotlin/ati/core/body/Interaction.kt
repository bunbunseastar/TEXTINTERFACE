package ati.core.body

/*
 * 她放在窗口里、等用户来点的东西：一组选项，或者一张小像素画（可以设成能点）。照电脑版的
 * body/base.py（Interaction、InteractionSurface）和 body/picture.py（格子的检查）重写。
 *
 * 这些东西不替她说话：要说的话她自己用打字动作先说。用户点了以后，程序把「点了哪一项」写成一条
 * 用户消息交给她（[choiceMessage]），她再自己决定怎么回应。
 *
 * 同一时间最多开着一个：放新的选项、或者新的可以点的图时，还开着的那个自动收回。用户点了之后，那个就结束了。
 */

/** 表示空格子的字符 */
const val EMPTY_CELL = '.'

/** 可以用来涂色的字符：1 对应 colors 的第一种颜色 */
const val COLOR_CELLS = "123456789"

const val MAX_PICTURE_COLORS = 9

/** 格子写得不对。说明是给她看的，所以用她能照着改的话写。 */
class PictureError(message: String) : IllegalArgumentException(message)

/** 检查每一格，把各行在右边补空格子补成一样长。返回补齐之后的各行。 */
fun normalizeRows(rows: List<String>, colorCount: Int): List<String> {
    if (rows.isEmpty()) throw PictureError("rows 至少要有一行")
    val allowed = COLOR_CELLS.take(colorCount).toSet() + EMPTY_CELL
    val width = rows.maxOf { it.length }
    if (width == 0) throw PictureError("每一行都是空的，至少要有一个格子")
    var painted = false
    for ((number, row) in rows.withIndex()) {
        for (ch in row) {
            if (ch !in allowed) {
                val usable = if (colorCount > 1) "1–$colorCount" else "1"
                throw PictureError("第 ${number + 1} 行有不认识的格子「$ch」：只能用 $usable（colors 里的第几种颜色）或「.」（空着）")
            }
            if (ch != EMPTY_CELL) painted = true
        }
    }
    if (!painted) throw PictureError("所有格子都是空的（「.」），至少要涂一格")
    return rows.map { it.padEnd(width, EMPTY_CELL) }
}

/** 她画的一张小像素画。[rows] 已经检查、补齐过；[colors] 是 "#rrggbb"。 */
data class PixelPicture(val rows: List<String>, val colors: List<String>, val label: String = "") {
    val width: Int get() = rows.firstOrNull()?.length ?: 0
    val height: Int get() = rows.size

    /** 第 [x] 列、第 [y] 行的颜色（"#rrggbb"）；空格子是 null。 */
    fun colorAt(x: Int, y: Int): String? {
        val ch = rows[y][x]
        return if (ch == EMPTY_CELL) null else colors[COLOR_CELLS.indexOf(ch)]
    }
}

enum class InteractionKind { CHOICES, PICTURE }

/** 一个互动：一组选项，或者一张可以点的图（图只有一项，就是它的说明，可以是空的）。 */
data class Interaction(
    val id: Int,
    val kind: InteractionKind,
    val options: List<String>,
    /** 图上画的是什么（她自己写的说明，可以没有） */
    val label: String = "",
)

/** 窗口里的一段字属于哪个互动的第几项；图还带着画本身。 */
data class InlineTag(val id: Int, val index: Int, val picture: PixelPicture? = null)

/** 窗口里一个选项、一张图现在是什么样子。 */
enum class InlineState {
    /** 还开着，可以点 */
    OPEN,

    /** 用户点的就是这一项 */
    CHOSEN,

    /** 收回了、被新的取代了、或者用户点了同一组里的别的项：不能再点 */
    CLOSED,

    /** 本来就不能点的图 */
    STILL,
}

/** 身体上放「给用户点的东西」的地方。不是每种身体都有（[Body.interaction] 为 null）。 */
interface InteractionSurface {
    /** 接着已经显示的字，另起一行放一组选项。返回 (编号, 因此收回了几个还开着的)。 */
    fun offerChoices(options: List<String>): Pair<Int, Int>

    /** 另起一行显示一张图。返回 (编号, 收回了几个, 能不能点)。 */
    fun showPicture(picture: PixelPicture, clickable: Boolean): Triple<Int, Int, Boolean>

    /** 收回还开着的（变灰、不能再点）。返回收回了几个。 */
    fun withdraw(): Int

    /** 用户点了：把它标成「选了这一项」并结束它。它已经不开着、或者序号不对时返回 null。 */
    fun resolve(id: Int, index: Int): Interaction?

    /** 现在还开着、等用户点的。 */
    val current: Interaction?
}

/** 用户点了她给的选项、她画的图：程序把这件事写成一条用户消息交给她（不是用户的原话）。和电脑版一样。 */
const val CHOICE_MESSAGE = "（点了你给的选项「%s」）"
const val PICTURE_MESSAGE = "（点了你画的图%s）"

/** 暂停时用户点了：不交给她，选项留着。 */
const val PAUSED_CHOICE_NOTICE = "[已暂停] 暂停期间点了也不会有回应。选项还留着，取消暂停后再点。"

/** 用户点了之后交给她的那条消息。[chosen] 是 [InteractionSurface.resolve] 返回的（只剩点了的那一项）。 */
fun choiceMessage(chosen: Interaction): String = when (chosen.kind) {
    InteractionKind.CHOICES -> CHOICE_MESSAGE.format(chosen.options.first())
    InteractionKind.PICTURE -> PICTURE_MESSAGE.format(if (chosen.label.isNotEmpty()) "「${chosen.label}」" else "")
}
