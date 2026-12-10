package ati.core.memory

import ati.core.Cancellable
import ati.core.MainThread
import ati.core.agent.ModelOutputError
import ati.core.agent.Naming
import ati.core.agent.extractJsonObject
import ati.core.llm.CancelToken
import ati.core.llm.LlmMessage
import ati.core.llm.LlmProvider
import ati.core.llm.LlmRequest
import ati.core.llm.ModelRunner
import ati.core.llm.Role
import ati.core.log.Logger
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException

/*
 * 记忆整理：在她空闲的时候，单独调用一次模型，把最近真实发生过的事整理成长期记忆
 * （照电脑版的 memory/consolidation 重写；只搬了「记忆提取」，「经验总结」手机上还没有）。
 *
 * 流程：原始事件和交流记录 → 模型判断哪些值得长期记住、给出结构化的记忆 → 程序逐条检查
 * （来源事件必须是这次给它看的事件之一、类别和种类合法、「用户明确告知」只能来自有用户消息的事件、
 * 去重、矛盾）→ 保存。模型的输出是数据，只能提议，不能直接写数据库。
 *
 * 不在她正在想或正在做动作的时候进行；同一时间只做一次；每天的调用次数有上限；
 * 用的是测试后端时不整理（测试后端不是模型）。记忆的内容不进日志。
 */

/** 日子最远可以定到几年以后 */
const val MAX_DUE_YEARS = 5

private const val CURSOR_KEY = "extraction_cursor"
private const val USAGE_KEY = "consolidation_calls"

data class ConsolidationSettings(
    /** 是否在空闲时自动整理（单独调用模型）。关掉以后原始记录照样保存，她也照样可以用 remember 自己记。 */
    val enabled: Boolean = true,
    /** 攒够多少个新事件之后整理一次 */
    val extractAfterEvents: Int = 8,
    /** 一次最多整理多少个事件（太多会让请求很长） */
    val maxEventsPerRun: Int = 40,
    /** 她空闲多少秒之后才开始整理（不和对话抢） */
    val idleDelaySeconds: Double = 30.0,
    /** 每天最多为整理记忆调用模型多少次 */
    val maxCallsPerDay: Int = 24,
)

private val STATUS_TEXT = mapOf("ok" to "成功", "invalid" to "无效", "denied" to "被拒绝", "cancelled" to "取消", "error" to "出错")
private val ROLE_TEXT = mapOf("user" to "用户", "character" to "角色")
private val TEXT_ACTIONS = setOf("type_text", "append_text")
private val IDLE_ACTIONS = setOf("wait", "observe_body")
private const val WEEKDAYS = "一二三四五六日"
private val EVENT_TIME: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd HH:mm")

/** 要求模型只回这样一个对象（只说大的形状；每一条的检查由程序做） */
private val EXTRACTION_SCHEMA: Map<String, Any?> = linkedMapOf(
    "type" to "object",
    "properties" to linkedMapOf(
        "memories" to linkedMapOf("type" to "array", "items" to linkedMapOf("type" to "object")),
        "tasks" to linkedMapOf("type" to "array", "items" to linkedMapOf("type" to "object")),
        "finished_tasks" to linkedMapOf("type" to "array", "items" to linkedMapOf("type" to "object")),
    ),
    "required" to listOf("memories", "tasks", "finished_tasks"),
)

private const val EXTRACTION_FORMAT = """==================== 返回格式（程序要求） ====================
只返回一个 JSON 对象，不要输出别的内容：
{"memories": [...], "tasks": [...], "finished_tasks": [...]}

memories 里每一条：
- category：episodic（发生过的具体事）/ semantic（关于用户、世界和角色自己的事实）/ procedural（怎么用窗口和工具）/ relational（关系和互动）
- kind：user_stated（用户明确说的）/ observed（实际发生的）/ inferred（推测）/ experience（角色自己形成的经验）
- {content_rule}
- content 和 gist 里的「今天」「明天」「下周三」「这个月 20 号」这样的说法，按事件的日期换成具体的日子（例如「12 月 9 日」），
  过了很久再看也不会弄错是哪天
- source_event_id：来源事件的编号，必须是下面列出的事件之一
- importance：1 到 5 的整数；confidence：0 到 1
- conflicts_with：和哪几条已有记忆矛盾（编号），没有就写 []
- replaces：明确取代哪几条已有记忆（编号），没有就写 []
- emotion：这件事带着的情绪，从 {emotions} 里选一个。原话里有情绪（紧张、怕、开心、难过、生气……）或者事情本身让人有感受，
  就一定要标；真的平平淡淡才写 ""
- emotion_intensity：情绪有多强，0 到 1（随口一提 0.2–0.4，明显 0.5–0.7，很强烈 0.8 以上；没有情绪写 0）
- gist：大意，一句很短的话，只留下过了很久以后还会记得的轮廓，不要细节（例如「{user}换过一次工作」）
tasks 里每一条：以后要记着的事 {"content": ..., "source_event_id": ..., "due": ...}（content 的称呼和上面一样）。包括：
  说好了还没做的事；以及定了日子的事，不管是谁的（例如{user}下周三要去拔牙、20 号考试、月底搬家）——到了那天程序会提醒她。
  这样的事除了记成记忆，也要单独记成一件事项
- due：这件事定在哪一天，写成 "YYYY-MM-DD"。今天是 {today}；「明天」「下周三」「这个月 20 号」这样的说法按今天换算成日期。
  原话里没说日子就写 null，不要自己定日子
finished_tasks 里每一条：已有事项里做完或不做了的 {"task_id": ..., "status": "done" 或 "dropped"}
没有就返回空列表。"""

/** 记忆内容怎么写：从她自己的角度，用人设里定的称呼。 */
fun contentRule(naming: Naming): String {
    val user = naming.userName
    val me = naming.selfName
    val mapping = if (user != "用户") "下面记录里的「用户」就是$user，「角色」就是她自己" else "下面记录里的「角色」就是她自己"
    return "content：一句准确的话，从她自己的角度写：她自己写成「$me」，用户写成「$user」（$mapping）。" +
        "例如「${user}说她不吃香菜」「${me}试过把窗口移到屏幕外，窗口会停在边上」。"
}

/** 把原始记录写成给模型看的文字。 */
fun renderEvents(events: List<EventRecord>, zone: ZoneId): String = events.joinToString("\n\n") { item ->
    val lines = ArrayList<String>()
    val time = EVENT_TIME.format(Instant.ofEpochMilli((item.at * 1000).toLong()).atZone(zone))
    lines.add("[事件 #${item.id}] $time ${item.type}")
    item.details.forEach { lines.add("  说明：$it") }
    for (message in item.messages) {
        val unfinished = if (message.long("complete") != 0L) "" else "（没打完）"
        val role = message.string("role")
        lines.add("  ${ROLE_TEXT[role] ?: role}：${message.string("text")}$unfinished")
    }
    for (action in item.actions) {
        val name = action.string("action")
        val status = action.string("status")
        if (name in TEXT_ACTIONS && status == "ok") continue // 打出的文字上面已经有了
        val params = action.string("params").let { if (it.isEmpty() || it == "{}") "" else it }
        var text = "  动作 $name$params：${STATUS_TEXT[status] ?: status}"
        if (action.string("message").isNotEmpty()) text += "（${action.string("message")}）"
        lines.add(text)
    }
    lines.joinToString("\n")
}

/** 有没有值得整理的东西：有人说过话，或者做过等待之外的动作。 */
fun meaningful(events: List<EventRecord>): Boolean =
    events.any { it.messages.isNotEmpty() } || events.any { item -> item.actions.any { it.string("action") !in IDLE_ACTIONS } }

class MemoryConsolidator(
    /** 现在的记忆库；用不了时为 null */
    private val store: () -> MemoryStore?,
    private val settings: () -> ConsolidationSettings,
    /** 整理用的模型后端；返回 null 表示现在不能整理（测试后端不是模型） */
    private val provider: () -> LlmProvider?,
    /** 整理记忆的提示词全文（称呼已经换好） */
    private val prompt: () -> String,
    private val naming: () -> Naming,
    private val runner: ModelRunner,
    private val main: MainThread,
    private val log: Logger,
    /** 现在合不合适整理：她空闲着、没有暂停、屏幕亮着…… */
    private val quiet: () -> Boolean = { true },
    private val wallClockMs: () -> Long = System::currentTimeMillis,
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    private class Running(val store: MemoryStore, val events: List<EventRecord>, val cancel: CancelToken)

    private var running: Running? = null
    private var timer: Cancellable? = null
    private var closed = false

    /** 上一次整理的结果（给「记忆」页看；只有数目，没有内容） */
    var lastResult: String = ""
        private set

    /** 一次整理结束了（成功或失败） */
    var onFinished: ((String) -> Unit)? = null

    val isRunning: Boolean get() = running != null

    private fun today(): LocalDate = Instant.ofEpochMilli(wallClockMs()).atZone(zone()).toLocalDate()

    // ---- 什么时候整理 ----

    /** 稍后看看要不要整理（每一轮结束、程序启动时调用）。 */
    fun scheduleCheck(delaySeconds: Double? = null) {
        if (closed || !settings().enabled) return
        timer?.cancel()
        val delay = delaySeconds ?: settings().idleDelaySeconds
        timer = main.postDelayed((maxOf(0.0, delay) * 1000).toLong()) {
            timer = null
            check()
        }
    }

    /** 今天为整理记忆调用了几次模型。 */
    fun callsToday(): Int {
        val usage = try {
            store()?.getState(USAGE_KEY) as? Map<*, *>
        } catch (_: SqlError) {
            null
        } ?: return 0
        return if (usage["date"] == today().toString()) (usage["count"] as? Number)?.toInt() ?: 0 else 0
    }

    private fun countCall(target: MemoryStore) {
        target.setState(USAGE_KEY, linkedMapOf("date" to today().toString(), "count" to callsToday() + 1))
    }

    /** 还没整理过的事件。 */
    fun pending(target: MemoryStore? = store()): List<EventRecord> {
        target ?: return emptyList()
        val cursor = (target.getState(CURSOR_KEY) as? Number)?.toLong() ?: 0L
        return target.eventsAfter(cursor, settings().maxEventsPerRun)
    }

    /** 现在合适就开始一次整理。返回是否开始了。 */
    fun check(): Boolean {
        if (closed || !settings().enabled || running != null) return false
        val target = store() ?: return false
        // 现在不合适（她在忙、暂停着、屏幕关着）：这一次算了，不在这里反复重试——
        // 每一轮结束、继续、解锁的时候，外面会再叫 scheduleCheck
        if (!quiet()) return false
        return try {
            val events = pending(target)
            if (events.size < settings().extractAfterEvents || !meaningful(events)) return false
            if (callsToday() >= settings().maxCallsPerDay) {
                log.info("记忆整理：今天的调用次数（${settings().maxCallsPerDay}）已经用完")
                return false
            }
            start(target, events)
        } catch (error: SqlError) {
            log.error("记忆整理：读记录时出错", error)
            false
        }
    }

    /** 「记忆」页的「现在整理一次」：不管攒了多少，只要有新事件就整理。返回说明。 */
    fun runNow(): String {
        if (running != null) return "已经在整理了"
        val target = store() ?: return "记忆库现在用不了"
        return try {
            val events = pending(target)
            if (events.isEmpty()) "没有新的事需要整理"
            else if (start(target, events)) "已开始整理"
            else lastResult
        } catch (error: SqlError) {
            log.error("记忆整理：读记录时出错", error)
            "读记录时出错"
        }
    }

    // ---- 整理 ----

    private fun start(target: MemoryStore, events: List<EventRecord>): Boolean {
        val backend = provider()
        if (backend == null) {
            lastResult = "现在用的是测试后端，不能用来整理记忆（它不是模型）"
            log.info("记忆整理：$lastResult")
            return false
        }
        val request = try {
            buildRequest(target, events)
        } catch (error: Exception) {
            lastResult = "没能准备好整理用的请求"
            log.error("记忆整理：$lastResult", error)
            return false
        }
        countCall(target)
        timer?.cancel()
        timer = null
        log.info("记忆整理开始：事件 #${events.first().id}–#${events.last().id}，共 ${events.size} 个，后端 ${backend.describe()}")
        val cancel = runner.submit(
            backend, request,
            onResult = { response ->
                val current = running
                if (current != null && current.events === events) {
                    running = null
                    val summary = try {
                        if (store() !== target) "记忆库换过了，这一次的结果不用"
                        else apply(target, events, response.text)
                    } catch (error: ModelOutputError) {
                        "模型给的东西程序看不懂：${error.message}"
                    } catch (error: SqlError) {
                        log.error("记忆整理：保存时出错", error)
                        "保存时出错"
                    }
                    finish(summary)
                }
            },
            onError = { error ->
                val current = running
                if (current != null && current.events === events) {
                    running = null
                    finish("模型调用失败：${error.message}")
                }
            },
        )
        running = Running(target, events, cancel)
        return true
    }

    private fun finish(summary: String) {
        lastResult = summary
        log.info("记忆整理结束：$summary")
        onFinished?.invoke(summary)
        // 一次可能没整理完（事件很多），过一会儿再看
        scheduleCheck()
    }

    fun buildRequest(target: MemoryStore, events: List<EventRecord>): LlmRequest {
        val names = naming()
        val service = MemoryService(target, log, nowSeconds = { wallClockMs() / 1000.0 }, zone = zone)
        val topic = events.joinToString("\n") { item -> item.messages.joinToString("\n") { it.string("text") } }
        val known = target.searchMemories(topic, limit = 20, maxChars = 3000, touch = false)
        val tasks = target.openTasks(20)
        val day = today()
        val parts = listOf(
            "已经记得的相关记忆：\n" + known.joinToString("\n") { service.renderMemory(it, target.conflictsOf(it.id)) }.ifEmpty { "（没有）" },
            "还没做完的事：\n" + tasks.joinToString("\n") { "- #${it.long("id")} ${it.string("content")}${service.dueText(it)}" }.ifEmpty { "（没有）" },
            "最近真实发生的事（按时间顺序）：\n" + renderEvents(events, zone()),
        )
        val system = prompt().trim() + "\n\n" + EXTRACTION_FORMAT
            .replace("{content_rule}", contentRule(names))
            .replace("{emotions}", MEMORY_EMOTIONS.entries.joinToString(" / ") { "${it.key} ${it.value}" })
            .replace("{today}", "$day（星期${WEEKDAYS[day.dayOfWeek.value - 1]}）")
            .replace("{user}", names.userName)
        return LlmRequest(
            messages = listOf(LlmMessage(Role.SYSTEM, system), LlmMessage(Role.USER, parts.joinToString("\n\n"))),
            responseSchema = EXTRACTION_SCHEMA,
            schemaName = "extraction",
            trace = mapOf("event" to "memory_extraction"),
        )
    }

    /** 模型写的日子 → （那天 0 点的时间，没采用时的说明）。格式不对、早于今天、太远的都不要。 */
    private fun parseDue(target: MemoryStore, value: Any?): Pair<Double?, String> {
        val text = (value as? String)?.trim().orEmpty()
        if (text.isEmpty() || text.lowercase() in setOf("null", "none")) return null to ""
        val day = try {
            LocalDate.parse(text.take(10))
        } catch (_: DateTimeParseException) {
            return null to "有一件事的日子看不懂，先不定日子"
        }
        val now = today()
        if (day.isBefore(now)) return null to "有一件事的日子已经过去了，先不定日子"
        if (day.year > now.year + MAX_DUE_YEARS) return null to "有一件事的日子太远了，先不定日子"
        return target.dateStart(day) to ""
    }

    /**
     * 检查模型的输出，逐条保存。返回结果说明（只有数目）。
     * 输出整体看不懂时抛 [ModelOutputError]（不移动进度，下次重新整理这一批）。
     */
    fun apply(target: MemoryStore, events: List<EventRecord>, text: String): String {
        val data = extractJsonObject(text)
        val allowed = events.associateBy { it.id }
        var added = 0
        var duplicate = 0
        var rejected = 0
        var tasksAdded = 0
        var tasksFinished = 0
        val notes = ArrayList<String>()

        fun sourceProblem(eventId: Long?, kind: String): String? {
            val event = allowed[eventId] ?: return "来源事件 #$eventId 不在这次给的事件里"
            if (kind == "user_stated" && event.messages.none { it.string("role") == "user" }) {
                return "事件 #$eventId 里没有用户说的话，不能记为「用户明确告知」"
            }
            return null
        }

        fun items(key: String): List<Map<*, *>> {
            val list = data[key] as? List<*> ?: return emptyList()
            val valid = ArrayList<Map<*, *>>()
            for (raw in list) {
                if (raw is Map<*, *>) valid.add(raw) else {
                    rejected++
                    notes.add("$key 里有一条不是对象")
                }
            }
            return valid
        }

        fun ids(value: Any?): List<Long> = (value as? List<*>)?.mapNotNull { (it as? Number)?.toLong() } ?: emptyList()

        for (item in items("memories")) {
            val category = item["category"] as? String ?: ""
            val kind = item["kind"] as? String ?: ""
            val source = (item["source_event_id"] as? Number)?.toLong()
            val problem = if (category == "task") "记忆的类别不能是 task" else sourceProblem(source, kind)
            if (problem != null || source == null) {
                rejected++
                notes.add(problem ?: "没有写来源事件")
                continue
            }
            val importance = (item["importance"] as? Number)?.toInt() ?: 3
            val confidence = (item["confidence"] as? Number)?.toDouble() ?: 0.7
            try {
                val result = target.addMemory(
                    category = category,
                    kind = kind,
                    content = item["content"] as? String ?: "",
                    sourceEventId = source,
                    origin = "extraction",
                    importance = importance,
                    confidence = confidence,
                    conflictsWith = ids(item["conflicts_with"]),
                    replaces = ids(item["replaces"]),
                    emotion = item["emotion"] as? String ?: "",
                    emotionIntensity = (item["emotion_intensity"] as? Number)?.toDouble() ?: 0.0,
                    gist = item["gist"] as? String ?: "",
                )
                if (result.outcome == "duplicate") duplicate++ else added++
            } catch (error: MemoryRejected) {
                rejected++
                notes.add(safeNote(error))
            }
        }
        for (item in items("tasks")) {
            val source = (item["source_event_id"] as? Number)?.toLong()
            val problem = sourceProblem(source, "observed")
            if (problem != null || source == null) {
                rejected++
                notes.add(problem ?: "没有写来源事件")
                continue
            }
            val (dueAt, dueProblem) = parseDue(target, item["due"])
            if (dueProblem.isNotEmpty()) notes.add(dueProblem)
            try {
                if (target.addTask(item["content"] as? String ?: "", source, "extraction", dueAt).outcome == "added") tasksAdded++
            } catch (error: MemoryRejected) {
                rejected++
                notes.add(safeNote(error))
            }
        }
        for (item in items("finished_tasks")) {
            val id = (item["task_id"] as? Number)?.toLong() ?: continue
            val status = (item["status"] as? String)?.takeIf { it == "done" || it == "dropped" } ?: "done"
            if (target.getTask(id) != null && target.finishTask(id, status, "记忆整理时判断")) tasksFinished++
        }

        target.setState(CURSOR_KEY, events.last().id)
        // 说明里只有程序自己写的话和编号，没有记忆的内容
        notes.take(5).forEach { log.info("记忆整理没有采用：$it") }
        return "新记下 $added 条，重复 $duplicate 条，新事项 $tasksAdded 件，了结事项 $tasksFinished 件，没有采用 $rejected 条"
    }

    /** 没通过检查的原因，写进日志用：「不认识的类别：……」后面跟着模型写的字，只留前半句。 */
    private fun safeNote(error: MemoryRejected): String {
        val message = error.message ?: return "没有通过检查"
        return if (message.startsWith("不认识的")) message.substringBefore("：") else message
    }

    /** 记忆库换过了（恢复、清空、换人设）：正在进行的那一次作废。 */
    fun forget() {
        running?.cancel?.cancel()
        running = null
    }

    fun close() {
        closed = true
        timer?.cancel()
        timer = null
        forget()
    }
}
