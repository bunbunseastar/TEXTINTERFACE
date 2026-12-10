package ati.core.actions

import ati.core.json.Json
import ati.core.json.JsonError

/*
 * 动作的数据定义：硬性边界、动作指令和执行结果的格式、结果代码。
 *
 * 和电脑版的动作协议是同一套：模型给出的是 {"action": "名字", "params": {...}}，
 * 每条动作恰好得到一个结果。名字能对上的动作用同一个名字、同一组参数。
 *
 * 手机上不一样的只有单位：位置和大小是 dp，字号是 sp（见 ati.core.body.Body）。
 */

/** 硬性边界：参数超出这些范围就是非法参数。用户设的上限（[Limits]）只能比它们更严。 */
object Hard {
    /** 单段文字的字符数上限 */
    const val MAX_TEXT_LENGTH = 20_000

    /** 打字速度范围（每秒字符数），和逐字输出引擎一致 */
    const val MIN_SPEED = 1.0
    const val MAX_SPEED = 2000.0

    /** 窗口尺寸参数的范围（dp） */
    const val MAX_WINDOW_SIZE = 10_000

    /** 屏幕坐标参数的范围（dp） */
    const val MAX_COORDINATE = 100_000

    /** 字号参数的范围（sp） */
    const val MAX_FONT_SIZE = 500

    /** 单次等待的上限（秒） */
    const val MAX_WAIT_SECONDS = 3600.0

    /** 一次提交的动作数上限 */
    const val MAX_BATCH = 1000

    /** 动作指令 JSON 文本的长度上限（字符） */
    const val MAX_PAYLOAD_CHARS = 1_000_000

    /** 动作名字的长度上限 */
    const val MAX_ACTION_NAME = 64

    /** shout 一次最多几个字 */
    const val MAX_SHOUT_LENGTH = 40

    /** wiggle 一次最多几下 */
    const val MAX_WIGGLE_TIMES = 5

    /** offer_choices：一组最多几项、每项最多几个字 */
    const val MAX_CHOICES = 12
    const val MAX_CHOICE_LENGTH = 40

    /** draw_picture：最多多少格见方、最多几种颜色 */
    const val MAX_PICTURE_SIZE = 64
    const val MAX_PICTURE_COLORS = 9
}

/** 一条动作的结果属于哪一大类。 */
enum class Status(val wire: String) {
    OK("ok"),

    /** 指令或参数不对 */
    INVALID("invalid"),

    /** 权限规则不允许 */
    DENIED("denied"),

    /** 没做完就被取消了 */
    CANCELLED("cancelled"),

    /** 执行过程中程序出错 */
    ERROR("error"),
}

/** 结果代码：[Status] 说明大类，代码说明具体原因。和电脑版用同一组名字。 */
object Codes {
    const val OK = "ok"
    const val INVALID_FORMAT = "invalid_format" // 指令本身的格式不对
    const val UNKNOWN_ACTION = "unknown_action" // 没有注册的动作
    const val INVALID_PARAMS = "invalid_params" // 参数不合法
    const val OUT_OF_RANGE = "out_of_range" // 参数超出用户设置的上限
    const val PERMISSION_DENIED = "permission_denied" // 这个动作被禁用
    const val NOT_GRANTED = "not_granted" // 用户允许这个动作，但这项能力现在没有开放给角色
    const val RATE_LIMITED = "rate_limited" // 动作太频繁
    const val QUEUE_FULL = "queue_full" // 排队的动作太多
    const val PAUSED = "paused" // 用户暂停期间不接受动作
    const val SHUTTING_DOWN = "shutting_down" // 程序正在退出
    const val USER_CLOSED_WINDOW = "user_closed_window" // 用户亲手收起了窗口，不得擅自重新显示
    const val USER_REOPENED = "user_reopened_window" // 她收起的窗口被用户连着重新打开，过一阵才能再收
    const val NO_WAY_BACK = "no_way_back" // 收起后用户将无法找回窗口
    const val WINDOW_NOT_SHOWN = "window_not_shown" // 窗口收着，看不见
    const val CANCELLED_BY_PAUSE = "cancelled_by_pause"
    const val CANCELLED_BY_USER = "cancelled_by_user"
    const val CANCELLED_BY_SHUTDOWN = "cancelled_by_shutdown"
    const val CANCELLED_BY_NEW_EVENT = "cancelled_by_new_event" // 等待期间来了新的事件
    const val CANCELLED_BY_USER_MESSAGE = "cancelled_by_user_message" // 她自己醒来做到一半，用户发来了消息
    const val HANDLER_ERROR = "handler_error" // 执行过程中程序出错
    const val UNSUPPORTED = "unsupported" // 现在这个身体做不到
}

/** 一条格式正确的动作指令（参数还没有按具体动作校验）。 */
data class ActionRequest(val action: String, val params: Map<String, Any?> = emptyMap())

/** 一条动作的执行结果。每条提交的动作都恰好对应一个结果。 */
data class ActionResult(
    /** 这条动作所属的提交批次，以及它在批次中的位置（从 0 开始） */
    val batchId: Int,
    val index: Int,
    val action: String,
    val status: Status,
    val code: String,
    /** 给人看的说明 */
    val message: String = "",
    /** 动作返回的数据。没有成功执行时为 null。 */
    val data: Map<String, Any?>? = null,
    val durationMs: Long = 0,
) {
    val ok: Boolean get() = status == Status.OK

    /** 写成和电脑版一样的结构，可以直接转成 JSON。 */
    fun toMap(): Map<String, Any?> = linkedMapOf(
        "batch_id" to batchId,
        "index" to index,
        "action" to action,
        "status" to status.wire,
        "code" to code,
        "message" to message,
        "data" to data,
        "duration_ms" to durationMs,
    )
}

/** 动作指令整体无法解析（不是合法的 JSON，或者最外层结构不对）。 */
class ActionFormatError(message: String) : Exception(message)

/**
 * 把一份动作指令整理成「动作列表」。
 *
 * 接受三种写法：单个动作对象、动作数组、`{"actions": [...]}`。
 * 可以传 JSON 文本，也可以传已经解析好的对象。
 *
 * 这里只检查最外层结构。列表中每一项是否合法由执行器逐条校验，
 * 这样一条写错的动作不会让同一批里其他动作都得不到结果。
 */
fun parseActionPayload(payload: Any?): List<Any?> {
    var value = payload
    if (value is String) {
        if (value.length > Hard.MAX_PAYLOAD_CHARS) {
            throw ActionFormatError("指令太长（超过 ${Hard.MAX_PAYLOAD_CHARS} 个字符）")
        }
        if (value.isBlank()) throw ActionFormatError("没有输入任何内容")
        value = try {
            Json.parse(value)
        } catch (error: JsonError) {
            throw ActionFormatError("不是合法的 JSON：${error.message}")
        }
    }

    val items: List<Any?> = when (value) {
        is Map<*, *> -> {
            if (value.containsKey("actions") && !value.containsKey("action")) {
                val extra = value.keys.filter { it != "actions" }.map { it.toString() }.sorted()
                if (extra.isNotEmpty()) throw ActionFormatError("最外层有不认识的键：${extra.joinToString(", ")}")
                (value["actions"] as? List<*>) ?: throw ActionFormatError("\"actions\" 必须是数组")
            } else {
                listOf(value)
            }
        }
        is List<*> -> value
        else -> throw ActionFormatError("最外层必须是一个动作对象或者动作数组")
    }

    if (items.size > Hard.MAX_BATCH) throw ActionFormatError("一次最多提交 ${Hard.MAX_BATCH} 条动作")
    return items.toList()
}

/** 一条指令的格式不对时的说明。 */
internal class InvalidRequest(message: String) : Exception(message)

/** 检查一条指令的格式：只能有 action（文字）和 params（对象，可以不写）。 */
internal fun toRequest(item: Any?): ActionRequest {
    if (item is ActionRequest) return item
    if (item !is Map<*, *>) throw InvalidRequest("必须是对象，例如 {\"action\": \"observe_body\"}")
    val problems = ArrayList<String>()
    for (key in item.keys) {
        if (key != "action" && key != "params") problems.add("$key：不认识的键")
    }
    val action = item["action"]
    when {
        !item.containsKey("action") -> problems.add("action：缺少这个必填项")
        action !is String -> problems.add("action：必须是文字")
        action.isEmpty() -> problems.add("action：不能为空")
        action.length > Hard.MAX_ACTION_NAME -> problems.add("action：太长（最多 ${Hard.MAX_ACTION_NAME} 个字符）")
    }
    val params = item["params"]
    val cleanParams = LinkedHashMap<String, Any?>()
    if (item.containsKey("params")) {
        if (params is Map<*, *>) {
            for ((key, value) in params) {
                if (key is String) cleanParams[key] = value else problems.add("params：键必须是文字")
            }
        } else {
            problems.add("params：必须是对象")
        }
    }
    if (problems.isNotEmpty()) throw InvalidRequest(problems.joinToString("；"))
    return ActionRequest(action as String, cleanParams)
}

/** 尽量从一条（可能不合法的）指令里取出动作名称，仅用于结果显示。 */
internal fun itemName(item: Any?): String = when (item) {
    is ActionRequest -> item.action
    is Map<*, *> -> (item["action"] as? String)?.take(Hard.MAX_ACTION_NAME) ?: ""
    else -> ""
}
