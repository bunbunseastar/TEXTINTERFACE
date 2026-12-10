package ati.core.memory

import ati.core.actions.ActionRegistry
import ati.core.actions.ActionRejected
import ati.core.actions.ActionSpec
import ati.core.actions.ParamDoc
import ati.core.actions.readParams

/*
 * 记忆相关的动作：remember（主动记住）、recall（回想）、finish_task（了结一件事）。照电脑版的 memory/actions 重写。
 *
 * 和别的动作一样经过动作执行器：要在权限表里允许才能用，参数严格校验。
 * 执行的时候只通过 MemoryService 接触记忆库，不碰窗口，也不碰别的任何东西。
 *
 * 记忆库是跟着人设走的（示例人设和用户自己的人设各有一份），所以登记的时候给的不是一个固定的
 * MemoryService，而是「现在用的是哪一个」；记忆库打不开的时候它是 null，这三个动作也就不开放
 * （见 [MEMORY_ACTION_NAMES] 和权限管理的 setGrantedCheck）。
 */

val MEMORY_ACTION_NAMES: List<String> = listOf("remember", "recall", "finish_task")

/** 结果要尽快告诉角色的动作：执行之后很快再醒来一次（见调度器） */
val FOLLOW_UP_ACTIONS: Set<String> = setOf("recall")

/** 记忆动作默认都允许。和 DEFAULT_PERMISSIONS 一样一条一条明写。 */
val MEMORY_PERMISSIONS: Map<String, Boolean> = linkedMapOf(
    "remember" to true, // 主动记住一件事
    "recall" to true, // 回想以前的事
    "finish_task" to true, // 把一件没做完的事了结
)

const val CODE_MEMORY_REJECTED = "memory_rejected"
const val CODE_NO_SUCH_TASK = "no_such_task"
const val CODE_MEMORY_UNAVAILABLE = "memory_unavailable"

private const val MAX_QUERY = 200
private const val MAX_NOTE = 200
private const val MAX_IDS = 10
private val DUE_FORMAT = Regex("^\\d{4}-\\d{2}-\\d{2}$")

private val REMEMBER_CATEGORIES = CATEGORIES.keys.toList() + "task"

data class RecallParams(val query: String, val limit: Int)

data class FinishTaskParams(val taskId: Long, val status: String, val note: String)

/** remember 的说明里加的一句：记下的内容怎么称呼（称呼来自人设）。 */
fun rememberNaming(userName: String, selfName: String): String =
    "content 从你自己的角度写：你自己写成「$selfName」，用户写成「$userName」。"

internal fun parseRemember(raw: Map<String, Any?>): RememberRequest = readParams(raw) {
    val content = clean(text("content", MAX_CONTENT))
    if (raw["content"] is String && content.length < MIN_CONTENT && content.isNotEmpty()) {
        reject("content", "太短（至少 $MIN_CONTENT 个字）")
    }
    val category = requiredChoice("category", REMEMBER_CATEGORIES)
    val kind = choice("kind", KINDS.keys.toList(), "observed")
    val importance = optionalInt("importance", 1, 5) ?: 3
    val confidence = optionalNumber("confidence", 0.0, 1.0) ?: 0.8
    val conflictsWith = optionalIntList("conflicts_with", 1, Long.MAX_VALUE, MAX_IDS)
    val replaces = optionalIntList("replaces", 1, Long.MAX_VALUE, MAX_IDS)
    // 情绪：中文名或常见的近义说法（「害怕」「紧张」「nervous」）换成程序的写法；真不认识的照样不合法
    val written = optionalString("emotion") ?: ""
    val emotion = normalizeEmotion(written)
    if (written.isNotEmpty() && emotion.isEmpty()) {
        reject("emotion", "只能是 ${MEMORY_EMOTIONS.keys.joinToString("、")} 之一，没有情绪就不写")
    }
    val intensity = optionalNumber("emotion_intensity", 0.0, 1.0) ?: 0.0
    val gist = optionalOneLine("gist", MAX_GIST)
    val due = optionalString("due")
    if (due != null && !DUE_FORMAT.matches(due)) reject("due", "日子要写成 YYYY-MM-DD")
    RememberRequest(
        content = content,
        category = category,
        kind = kind,
        importance = importance,
        confidence = confidence,
        conflictsWith = conflictsWith,
        replaces = replaces,
        emotion = emotion,
        emotionIntensity = intensity,
        gist = gist,
        due = due,
    )
}

internal fun parseRecall(raw: Map<String, Any?>): RecallParams = readParams(raw) {
    val query = clean(text("query", MAX_QUERY))
    if (raw["query"] is String && query.isEmpty() && (raw["query"] as String).isNotEmpty()) reject("query", "不能是空的")
    RecallParams(query, optionalInt("limit", 1, 20) ?: 8)
}

internal fun parseFinishTask(raw: Map<String, Any?>): FinishTaskParams = readParams(raw) {
    FinishTaskParams(
        taskId = int("task_id", 1, Int.MAX_VALUE).toLong(),
        status = choice("status", listOf("done", "dropped"), "done"),
        note = optionalOneLine("note", MAX_NOTE),
    )
}

/**
 * 把记忆动作登记进注册表。[service]：现在用的那个 MemoryService，记忆库不可用时为 null。
 * [naming]：remember 的说明后面加的一句（见 [rememberNaming]）；人设会换，所以每次现取。
 */
fun registerMemoryActions(registry: ActionRegistry, service: () -> MemoryService?, naming: () -> String = { "" }) {
    fun current(): MemoryService = service() ?: throw ActionRejected(CODE_MEMORY_UNAVAILABLE, "记忆库现在不能用")

    registry.register(ActionSpec(
        "remember",
        "把一件事记进长期记忆（category 为 task 时记成还没做完的事）。来源自动记为当前这次事件。" +
            "kind 为 user_stated 只能用在回应用户消息的时候。",
        listOf(
            ParamDoc("content", "文字", true, "要记住的内容，一句准确的话（$MIN_CONTENT–$MAX_CONTENT 个字）"),
            ParamDoc(
                "category", "选项", true,
                "episodic 发生过的事 / semantic 事实 / procedural 怎么用工具 / relational 关系 / task 还没做完的事",
            ),
            ParamDoc(
                "kind", "选项", false,
                "user_stated 用户明确告诉你的 / observed 实际发生的 / inferred 你的推测 / experience 你形成的经验，不填是 observed",
            ),
            ParamDoc("importance", "整数", false, "重要程度 1–5，不填是 3"),
            ParamDoc("confidence", "数字", false, "可信度 0–1，不填是 0.8"),
            ParamDoc("conflicts_with", "整数列表", false, "和哪几条记忆矛盾（记忆编号，写成 [3, 7]）"),
            ParamDoc("replaces", "整数列表", false, "要取代哪几条记忆（记忆编号）"),
            ParamDoc(
                "emotion", "选项", false,
                "这件事带着的情绪：" + MEMORY_EMOTIONS.entries.joinToString(" / ") { "${it.key} ${it.value}" } + "；没有就不写",
            ),
            ParamDoc("emotion_intensity", "数字", false, "情绪有多强，0–1"),
            ParamDoc("gist", "文字", false, "大意：过了很久以后还会记得的轮廓，一句很短的话（最多 $MAX_GIST 个字）"),
            ParamDoc("due", "文字", false, "category 为 task 时：这件事定在哪一天（YYYY-MM-DD），到了那天程序会叫醒你一次"),
        ),
        ::parseRemember,
    ) { params, _, completion ->
        val data = try {
            current().remember(params)
        } catch (error: MemoryRejected) {
            throw ActionRejected(CODE_MEMORY_REJECTED, error.message ?: "这条记忆没有保存")
        }
        completion.succeed(data)
    }.also { it.descriptionNote = naming })

    registry.register(ActionSpec(
        "recall",
        "在长期记忆、过去的交流记录和还没做完的事里查找。" +
            "很久以前的事可能只记得大概（blurred），原话可以在交流记录里找。" +
            "结果在下一次事件里告诉你（自主活动开着时，几秒后就会再醒来一次）。",
        listOf(
            ParamDoc("query", "文字", true, "想回想什么（关键词或一句话，最多 $MAX_QUERY 个字）"),
            ParamDoc("limit", "整数", false, "最多几条（1–20），不填是 8"),
        ),
        ::parseRecall,
    ) { params, _, completion -> completion.succeed(current().recall(params.query, params.limit)) })

    registry.register(ActionSpec(
        "finish_task",
        "把一件还没做完的事标记为做完了（done）或不做了（dropped）。",
        listOf(
            ParamDoc("task_id", "整数", true, "事项的编号"),
            ParamDoc("status", "选项", false, "done 做完了 / dropped 不做了，不填是 done"),
            ParamDoc("note", "文字", false, "想补一句的说明（一行，最多 $MAX_NOTE 个字）"),
        ),
        ::parseFinishTask,
    ) { params, _, completion ->
        if (!current().finishTask(params.taskId, params.status, params.note)) {
            throw ActionRejected(CODE_NO_SUCH_TASK, "没有编号为 ${params.taskId} 的事项")
        }
        completion.succeed(linkedMapOf("task_id" to params.taskId, "status" to params.status))
    })
}
