package ati.core.memory

import ati.core.agent.EVENT_USER_MESSAGE
import ati.core.agent.Turn
import ati.core.agent.formatDuration
import ati.core.log.Logger
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.util.Locale

/*
 * MemoryService：角色核心和记忆库之间的一层（照电脑版的 memory/service 重写）。
 *
 * - 每一轮结束时把它保存进数据库（事件、双方的文字、动作结果）；
 * - 执行 remember / recall / finish_task 三个动作；
 * - 每次做决定之前，挑出要附在事件前面的内容：相关的长期记忆、还没做完的事（带着日子）、
 *   上一次运行最后的交流。很久没想起的记忆变模糊了，只给大意。
 *
 * 只在主线程中使用。
 */

const val MEMORIES_TITLE = "相关的长期记忆"
const val TASKS_TITLE = "还没做完的事"
const val PREVIOUS_TITLE = "上一次程序运行"

/** 记忆刚从备份换回来时，附在「上一次程序运行」里的一句 */
const val RESTORED_NOTE = "（现在这份记忆是刚从一份备份里恢复回来的：做备份之后发生的事不在里面。）"

/** 模糊了的记忆后面加的话 */
const val BLURRED_MARK = "（记不太清了，只记得个大概）"

/** 每次附上的长期记忆：最多几条、合计最多多少字 */
const val CONTEXT_MEMORY_LIMIT = 8
const val CONTEXT_MEMORY_CHARS = 1500

/** 附上几条还没做完的事 */
const val CONTEXT_TASK_LIMIT = 10

/** 这次运行刚开始时，附上上一次运行最后的几条交流 */
const val PREVIOUS_MESSAGES = 10

/** 这次运行里已经有这么多轮交流之后，就不再附上上一次运行的交流 */
const val PREVIOUS_UNTIL_TURNS = 4

private val ROLE_NAMES = mapOf("user" to "用户", "character" to "你")

/** remember 的参数（已经过动作系统的格式校验）。 */
data class RememberRequest(
    val content: String,
    /** episodic 发生过的事 / semantic 事实 / procedural 怎么用工具 / relational 关系 / task 还没做完的事 */
    val category: String,
    val kind: String = "observed",
    val importance: Int = 3,
    val confidence: Double = 0.8,
    val conflictsWith: List<Long> = emptyList(),
    val replaces: List<Long> = emptyList(),
    val emotion: String = "",
    val emotionIntensity: Double = 0.0,
    val gist: String = "",
    /** category 为 task 时：这件事定在哪一天（YYYY-MM-DD） */
    val due: String? = null,
)

class MemoryService(
    val store: MemoryStore,
    private val log: Logger,
    private val currentTurn: () -> Turn? = { null },
    private val nowSeconds: () -> Double = { System.currentTimeMillis() / 1000.0 },
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    /** 这次运行里已经提前登记过事件的轮：轮的编号 → 事件编号 */
    var otherBody: ((String, Int) -> List<Map<String, String>>)? = null
    private val eventIds = HashMap<Int, Long>()

    // ---- 时间的写法 ----

    private fun format(seconds: Double?, pattern: DateTimeFormatter, missing: String): String =
        if (seconds == null || seconds == 0.0) missing
        else pattern.format(Instant.ofEpochMilli((seconds * 1000).toLong()).atZone(zone()))

    private fun date(seconds: Double?): String = format(seconds, DATE, "")

    private fun dateTime(seconds: Double?): String = format(seconds, DATE_TIME, "?")

    // ---- 保存 ----

    /** 这一轮在数据库里的事件编号；还没登记就先登记。 */
    fun eventFor(turn: Turn): Long =
        eventIds.getOrPut(turn.number) { store.recordEvent(turn.event, turn.details, turn.atMs / 1000.0, turn.number) }

    /** 记忆从备份恢复了、或者清空了：提前登记过的事件已经不在数据库里，这一轮结束时重新登记。 */
    fun forgetPendingEvents() {
        eventIds.clear()
    }

    /** 一轮结束了：保存它。出错时只记日志，不影响角色继续活动。 */
    fun recordTurn(turn: Turn): Long? =
        try {
            store.recordTurn(turn, eventIds.remove(turn.number))
        } catch (error: Exception) {
            log.error("保存第 ${turn.number} 轮到记忆数据库时出错", error)
            null
        }

    // ---- 动作 ----

    private fun source(): Pair<Turn, Long> {
        val turn = currentTurn() ?: throw MemoryRejected("现在没有正在进行的事件，无法确定这条记忆的来源")
        return turn to eventFor(turn)
    }

    /** 返回给模型看的结果：id、saved_as（memory / task）、outcome（added / duplicate）、note。 */
    fun remember(request: RememberRequest): Map<String, Any?> {
        val (turn, source) = source()
        if (request.kind == "user_stated" && !(turn.event == EVENT_USER_MESSAGE && turn.texts.isNotEmpty())) {
            throw MemoryRejected("只有在回应用户消息的时候，才能把一件事记为「用户明确告知」")
        }
        val result: AddResult
        val savedAs: String
        if (request.category == "task") {
            var dueAt: Double? = null
            if (request.due != null) {
                val day = try {
                    LocalDate.parse(request.due)
                } catch (_: DateTimeParseException) {
                    throw MemoryRejected("日子写得不对：${request.due}")
                }
                if (day.isBefore(store.dateOf(nowSeconds()))) throw MemoryRejected("日子 ${request.due} 已经过去了")
                dueAt = store.dateStart(day)
            }
            result = store.addTask(request.content, source, "remember", dueAt)
            savedAs = "task"
        } else {
            result = store.addMemory(
                category = request.category,
                kind = request.kind,
                content = request.content,
                sourceEventId = source,
                origin = "remember",
                importance = request.importance,
                confidence = request.confidence,
                conflictsWith = request.conflictsWith,
                replaces = request.replaces,
                emotion = request.emotion,
                emotionIntensity = request.emotionIntensity,
                gist = request.gist,
            )
            savedAs = "memory"
        }
        log.info("角色用 remember 记下了${if (savedAs == "task") "事项" else "记忆"} #${result.id}（${result.outcome}）")
        return linkedMapOf("id" to result.id, "saved_as" to savedAs, "outcome" to result.outcome, "note" to result.note)
    }

    /** 在长期记忆、过去的交流记录和还没做完的事里查找。模糊了的记忆只给大意。 */
    fun recall(query: String, limit: Int): Map<String, Any?> {
        val memories = store.searchMemories(query, limit = limit, maxChars = 4000, includeImportant = false)
        logRecalled("recall 查到了", memories)
        val messages = store.searchMessages(query, limit)
        val tasks = store.recallTasks(query, limit)
        return linkedMapOf(
            "memories" to memories.map { item ->
                val row = item.row
                linkedMapOf(
                    "id" to item.id,
                    "category" to row.string("category"),
                    "kind" to row.string("kind"),
                    "content" to rememberedText(item),
                    "status" to row.string("status"),
                    "confidence" to row.double("confidence"),
                    "date" to dateTime(row.doubleOrNull("created_at")),
                    "blurred" to item.blurred,
                    "emotion" to emotionText(row),
                )
            },
            "messages" to messages.map { row ->
                linkedMapOf("time" to dateTime(row.doubleOrNull("at")), "role" to row.string("role"), "text" to row.string("text"))
            } + otherBody?.invoke(query, limit).orEmpty(),
            "tasks" to tasks.map { row ->
                linkedMapOf(
                    "id" to row.long("id"),
                    "content" to row.string("content"),
                    "date" to dateTime(row.doubleOrNull("created_at")),
                    "due" to date(row.doubleOrNull("due_at")),
                )
            },
        )
    }

    fun finishTask(taskId: Long, status: String, note: String = ""): Boolean {
        store.getTask(taskId) ?: return false
        return store.finishTask(taskId, status, note)
    }

    // ---- 给模型看的样子 ----

    /** 她现在记得的样子。模糊了的只有大意；还没有大意的照旧给原文（另外标上记不太清）。 */
    fun rememberedText(item: Recalled): String =
        if (item.blurred) item.row.string("gist").ifEmpty { item.row.string("content") } else item.row.string("content")

    private fun emotionText(row: Row): String {
        val emotion = row.string("emotion")
        return if (emotion.isNotEmpty() && (row.doubleOrNull("emotion_intensity") ?: 0.0) >= 0.3) MEMORY_EMOTIONS[emotion] ?: "" else ""
    }

    /** 一条记忆给模型看的样子。 */
    fun renderMemory(item: Recalled, conflicts: List<Long> = emptyList()): String {
        val row = item.row
        var label = "${CATEGORIES[row.string("category")] ?: row.string("category")}·${KINDS[row.string("kind")] ?: row.string("kind")}"
        val feeling = emotionText(row)
        if (feeling.isNotEmpty()) label += "·$feeling"
        val confidence = String.format(Locale.ROOT, "%.1f", row.double("confidence"))
        val line = StringBuilder("- #${item.id}（$label·可信度 $confidence·${date(row.doubleOrNull("created_at"))}）${rememberedText(item)}")
        if (item.blurred) line.append(BLURRED_MARK)
        if (row.string("status") == "disputed") {
            val others = conflicts.joinToString("、") { "#$it" }
            line.append("（${STATUSES["disputed"]}").append(if (others.isNotEmpty()) "：和 $others 矛盾" else "").append("）")
        }
        return line.toString()
    }

    /** 事项的日子：「（定在 12-09）」「（定在今天 12-05）」「（定在 12-03，已经过了）」。没有日子时为空。 */
    fun dueText(task: Row, now: Double = nowSeconds()): String {
        val due = task.doubleOrNull("due_at") ?: return ""
        val today = store.dayStart(now)
        val day = date(due)
        return when {
            store.dayStart(due) == today -> "（定在今天 $day）"
            due < today -> "（定在 $day，已经过了）"
            else -> "（定在 $day）"
        }
    }

    private fun logRecalled(what: String, items: List<Recalled>) {
        if (items.isEmpty()) return
        // 只记编号和分数，不记内容
        val text = items.joinToString("，") { item ->
            "#${item.id}（${if (item.literal > 0) "字面 " + String.format(Locale.ROOT, "%.2f", item.literal) else "重要"}）"
        }
        log.info("$what ${items.size} 条记忆：$text")
    }

    // ---- 附在事件前面的内容 ----

    /** [topic]：现在在聊什么（见 [topicOf]）；[historySize]：这次运行里已经结束了几轮。返回（标题，内容）。 */
    fun contextSections(topic: String, historySize: Int): List<Pair<String, String>> {
        val sections = ArrayList<Pair<String, String>>()
        try {
            val items = store.searchMemories(topic, limit = CONTEXT_MEMORY_LIMIT, maxChars = CONTEXT_MEMORY_CHARS)
            logRecalled("这一次想起了", items)
            if (items.isNotEmpty()) {
                sections.add(MEMORIES_TITLE to items.joinToString("\n") { renderMemory(it, store.conflictsOf(it.id)) })
            }
            val tasks = store.openTasks(CONTEXT_TASK_LIMIT)
            if (tasks.isNotEmpty()) {
                val now = nowSeconds()
                sections.add(
                    TASKS_TITLE to tasks.joinToString("\n") { task ->
                        "- #${task.long("id")} ${task.string("content")}${dueText(task, now)}（${date(task.doubleOrNull("created_at"))} 记下）"
                    }
                )
            }
            if (historySize < PREVIOUS_UNTIL_TURNS) {
                val previous = previousSessionText()
                if (previous.isNotEmpty()) sections.add(PREVIOUS_TITLE to previous)
            }
        } catch (error: Exception) {
            // 读不出记忆也要能继续做决定
            log.error("读取记忆时出错，这一次不附上记忆", error)
        }
        return sections
    }

    /**
     * 现在这份记忆是不是这一次运行当中从备份换回来的（用户点了恢复，或者文件坏了自动换的）。
     * 是的话要照实告诉她：备份之后发生的事不在里面。只管到这一次运行结束。
     */
    var restoredFromBackup: Boolean = false

    private fun previousSessionText(): String {
        val previous = store.previousSession() ?: return ""
        val now = nowSeconds()
        val ended = previous.doubleOrNull("ended_at")
        val lines = ArrayList<String>()
        lines.add(
            "开始于 ${dateTime(previous.doubleOrNull("started_at"))}，" +
                when {
                    ended != null -> "结束于 ${dateTime(ended)}（${formatDuration(maxOf(0.0, now - ended))}前）。"
                    // 备份多半是她还在的时候做的：那一次运行在备份里本来就没有结束，不是被关掉了
                    restoredFromBackup -> "做这份备份的时候还在运行。"
                    else -> "没有正常结束（可能是程序被系统从后台关掉了）。"
                }
        )
        if (restoredFromBackup) lines.add(RESTORED_NOTE)
        val messages = store.recentMessages(PREVIOUS_MESSAGES, beforeSession = store.sessionId ?: Long.MAX_VALUE)
        if (messages.isNotEmpty()) {
            lines.add("那之前最后的交流：")
            for (message in messages) {
                val unfinished = if (message.long("complete") != 0L) "" else "（没打完就被打断了）"
                val role = ROLE_NAMES[message.string("role")] ?: message.string("role")
                lines.add("[${dateTime(message.doubleOrNull("at"))}] $role：${message.string("text")}$unfinished")
            }
        }
        return lines.joinToString("\n")
    }

    private companion object {
        val DATE: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd")
        val DATE_TIME: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd HH:mm")
    }
}

private val TEXT_ACTIONS = setOf("type_text", "append_text")

/** 这一轮角色真的打在窗口里的文字。 */
fun spokenTexts(turn: Turn): List<String> {
    val decision = turn.decision ?: return emptyList()
    val texts = ArrayList<String>()
    for ((position, result) in turn.results.withIndex()) {
        if (result.action !in TEXT_ACTIONS || !result.ok || position >= decision.actions.size) continue
        val params = (decision.actions[position] as? Map<*, *>)?.get("params") as? Map<*, *>
        val text = params?.get("text") as? String
        if (!text.isNullOrBlank()) texts.add(text)
    }
    return texts
}

/** 现在在聊什么：用户这次发来的文字。没有的话（自己醒来），用最近几轮双方说过的话。 */
fun topicOf(current: Turn, history: List<Turn>, lookBack: Int = 2): String {
    if (current.event == EVENT_USER_MESSAGE && current.texts.isNotEmpty()) return current.texts.joinToString("\n")
    val parts = ArrayList<String>()
    for (turn in history.takeLast(lookBack)) {
        parts.addAll(turn.texts)
        parts.addAll(spokenTexts(turn))
    }
    return parts.joinToString("\n")
}
