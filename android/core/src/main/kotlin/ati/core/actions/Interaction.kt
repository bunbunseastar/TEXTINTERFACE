package ati.core.actions

import ati.core.body.InteractionSurface
import ati.core.body.MAX_PICTURE_COLORS
import ati.core.body.PictureError
import ati.core.body.PixelPicture
import ati.core.body.normalizeRows

/*
 * 互动动作：给用户几个选项让用户点、画一张小像素画、收回还开着的选项。照电脑版的 actions/interaction.py。
 *
 * 这些动作只在窗口里放东西，不替她说话：要说的话她自己用打字动作先说。
 * 用户点了之后，程序把「点了哪一项」当作一条用户消息交给她（见 ati.core.body.choiceMessage），她再决定怎么回应。
 *
 * 手机上和电脑版不一样的地方：选项一项一行（手指点得准）；图没有「鼠标停在上面显示说明」，说明只在用户点了以后告诉她。
 */

const val OFFER_CHOICES = "offer_choices"
const val DRAW_PICTURE = "draw_picture"
const val WITHDRAW_CHOICES = "withdraw_choices"

val INTERACTION_ACTION_NAMES: List<String> = listOf(OFFER_CHOICES, DRAW_PICTURE, WITHDRAW_CHOICES)

/** 这三个动作的默认权限：用户没有另外关掉时都允许（在动作测试页上可以逐个关掉）。 */
val INTERACTION_PERMISSIONS: Map<String, Boolean> = linkedMapOf(
    OFFER_CHOICES to true, // 给用户几个可以点的选项
    DRAW_PICTURE to true, // 在窗口里画一张小像素画（可以设成能点）
    WITHDRAW_CHOICES to true, // 收回还开着的选项
)

data class OfferChoicesParams(val options: List<String>)

data class DrawPictureParams(
    /** 从上到下每一行的格子：1–9 是 colors 里的第几种颜色，「.」是空着 */
    val rows: List<String>,
    /** "#rrggbb"，第一种对应格子里的 1 */
    val colors: List<String>,
    val clickable: Boolean,
    /** 画的是什么（可以是空的） */
    val label: String,
)

private const val OFFER_DESCRIPTION =
    "接着窗口里已经显示的字，另起几行放几个选项，每项一行、显示成一个可以点的 [ 选项 ]，等用户点一个。" +
        "用户点了以后，你会收到一条用户消息，写明点了哪一项；用户也可能不点、直接打字。" +
        "同一时间只开着一组：再放新的选项或可以点的图时，还开着的那组自动收回。" +
        "选项不会替你说话，想先说的话用打字动作先说。"

private const val DRAW_DESCRIPTION =
    "在窗口里另起一行画一张小像素画。rows 是从上到下的每一行，一个字符一格：" +
        "1–9 表示用 colors 里的第几种颜色涂这一格，「.」表示空着；各行不一样长时，短的在右边补空格子。" +
        "colors 是颜色列表（#rrggbb），第一种对应 1。" +
        "clickable 为 true 时用户可以点这张图，算一个互动（和选项一样：点了你会收到一条用户消息；" +
        "同一时间只开着一个）。label 写这张图画的是什么，用户点了这张图时，告诉你的那句话里会带上它。"

private const val WITHDRAW_DESCRIPTION = "收回还开着的选项或可以点的图：它们变成灰色，不能再点。"

private fun surface(ctx: ActionContext): InteractionSurface =
    ctx.body.interaction ?: throw ActionRejected(Codes.UNSUPPORTED, "现在这个身体放不了可以点的东西")

private fun offerChoices(params: OfferChoicesParams, ctx: ActionContext, completion: Completion) {
    val limits = ctx.permissions.limits
    if (params.options.size > limits.maxChoiceOptions) {
        throw ActionRejected(Codes.OUT_OF_RANGE, "选项太多：${params.options.size} 项，最多 ${limits.maxChoiceOptions} 项")
    }
    val tooLong = params.options.firstOrNull { it.codePointCount(0, it.length) > limits.maxChoiceLength }
    if (tooLong != null) {
        throw ActionRejected(Codes.OUT_OF_RANGE, "选项「$tooLong」太长：每项最多 ${limits.maxChoiceLength} 个字")
    }
    val (id, replaced) = surface(ctx).offerChoices(params.options)
    completion.succeed(linkedMapOf("choice_id" to id, "options" to params.options, "withdrew_previous" to replaced))
}

private fun drawPicture(params: DrawPictureParams, ctx: ActionContext, completion: Completion) {
    val limits = ctx.permissions.limits
    val rows = try {
        normalizeRows(params.rows, params.colors.size)
    } catch (error: PictureError) {
        throw ActionRejected(Codes.INVALID_PARAMS, error.message ?: "格子写得不对")
    }
    val picture = PixelPicture(rows, params.colors, params.label)
    if (picture.width > limits.maxPictureSize || picture.height > limits.maxPictureSize) {
        throw ActionRejected(
            Codes.OUT_OF_RANGE,
            "图太大：${picture.width}×${picture.height} 格，最大 ${limits.maxPictureSize}×${limits.maxPictureSize} 格",
        )
    }
    val (id, replaced, clickable) = surface(ctx).showPicture(picture, params.clickable)
    completion.succeed(
        linkedMapOf(
            "picture_id" to id, "width" to picture.width, "height" to picture.height,
            "clickable" to clickable, "withdrew_previous" to replaced,
        ),
    )
}

/** 把这三个动作登记进注册表。 */
fun registerInteractionActions(registry: ActionRegistry) {
    registry.register(ActionSpec(
        OFFER_CHOICES, OFFER_DESCRIPTION,
        listOf(ParamDoc("options", "一串文字", true, "各个选项的文字，每项一行字，不能重复，写成 [\"…\", \"…\"]")),
        { raw ->
            readParams(raw) {
                val options = stringList("options", Hard.MAX_CHOICES, Hard.MAX_CHOICE_LENGTH, oneLine = true)
                if (options.toSet().size != options.size) reject("options", "有重复的选项")
                OfferChoicesParams(options)
            }
        },
        ::offerChoices,
    ))
    registry.register(ActionSpec(
        DRAW_PICTURE, DRAW_DESCRIPTION,
        listOf(
            ParamDoc("rows", "一串文字", true, "从上到下每一行的格子（1–9 或「.」），最多 ${Hard.MAX_PICTURE_SIZE} 行、每行最多 ${Hard.MAX_PICTURE_SIZE} 格"),
            ParamDoc("colors", "一串颜色", true, "用到的颜色（#rrggbb），最多 $MAX_PICTURE_COLORS 种，第一种对应 1"),
            ParamDoc("clickable", "是非", false, "true：用户可以点这张图；不填是 false"),
            ParamDoc("label", "文字", false, "画的是什么（一行，最多 ${Hard.MAX_CHOICE_LENGTH} 个字）"),
        ),
        { raw ->
            readParams(raw) {
                DrawPictureParams(
                    stringList("rows", Hard.MAX_PICTURE_SIZE, Hard.MAX_PICTURE_SIZE, oneLine = false),
                    colorList("colors", Hard.MAX_PICTURE_COLORS),
                    optionalBool("clickable", false),
                    optionalOneLine("label", Hard.MAX_CHOICE_LENGTH),
                )
            }
        },
        ::drawPicture,
    ))
    registry.register(ActionSpec(
        WITHDRAW_CHOICES, WITHDRAW_DESCRIPTION, emptyList(),
        { raw -> readParams(raw) { NoParams } },
    ) { _, ctx, completion -> completion.succeed(linkedMapOf("withdrawn" to surface(ctx).withdraw())) })
}
