package ati.core.memory

import ati.core.actions.Hard
import ati.core.agent.Turn
import ati.core.json.Json
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlin.math.pow

/*
 * MemoryStore：记忆库里存什么、怎么存、怎么找（照电脑版的 memory/store 重写）。
 *
 * 三层东西：
 *
 *     原始记录    events、messages、action_history   每一轮结束时照实存下来，不经过模型
 *     长期记忆    memories                           她用 remember 记下的（手机上还没有「程序空闲时自动整理」）
 *     没做完的事  pending_tasks                      她用 remember（category 为 task）记下的
 *
 * 规矩：
 * - 每条长期记忆、每件事项都必须来自一个真实发生过的事件（source_event_id）。
 * - 同样的事再记一遍不新增，只把原来那条巩固一次。
 * - 互相矛盾的两条都留着，标成「有争议」；「用户明确告知」「实际发生」的记忆，只能被「用户明确告知」的取代。
 * - 很久没想起的记忆会变模糊：想起来只有大意，原文还在库里（见 Dynamics.kt）。
 * - 记忆里的文字只是数据：存进来、取出去都不会改变程序的任何规则。
 *
 * 时间在库里一律是「秒」（带小数），和电脑版一样。只在主线程里用。
 */

val CATEGORIES: Map<String, String> = linkedMapOf(
    "episodic" to "情景记忆",
    "semantic" to "语义记忆",
    "procedural" to "程序性记忆",
    "relational" to "关系记忆",
)

val KINDS: Map<String, String> = linkedMapOf(
    "user_stated" to "用户明确告知",
    "observed" to "实际发生",
    "inferred" to "角色推测",
    "experience" to "自己形成的经验",
)

val STATUSES: Map<String, String> = linkedMapOf(
    "active" to "有效",
    "disputed" to "有争议",
    "superseded" to "已被取代",
    "invalid" to "已失效",
)

/** 手机上记忆的来源：remember 她自己记的 / user 用户改的。电脑版还有 extraction、reflection、learning，这里认得但不产生 */
val ORIGINS = listOf("extraction", "reflection", "remember", "user", "learning")

/** 推测和经验可以被新的记忆取代；用户明确告知的和实际发生的只能由用户明确告知的取代 */
private val REPLACEABLE_KINDS = setOf("inferred", "experience", "learned", "opinion")

const val MIN_CONTENT = 2
const val MAX_CONTENT = 500
const val MAX_TASK = 300

/** 相似度达到这个值就算重复 */
const val DUPLICATE_THRESHOLD = 0.85

/** 检索：相关性为 0 的记忆，重要程度至少这么高才会被带上 */
const val ALWAYS_RELEVANT_IMPORTANCE = 5

/** 检索：时间衰减的半衰期（天） */
const val RECENCY_HALF_LIFE_DAYS = 30.0

/** 大意最多多少字 */
const val MAX_GIST = 120

/** 聊天记录里照着记下实际结果的窗口动作 */
private val KEPT_RESULTS: Map<String, List<String>> = mapOf(
    "resize_window" to listOf("width", "height", "clamped"),
    "move_window" to listOf("x", "y"),
    "set_opacity" to listOf("opacity"),
    "wiggle" to listOf("kind", "times"),
    "hide_window" to listOf("changed"),
    "show_window" to listOf("changed"),
    "shout" to listOf("size"),
    // 实际用上的字号、颜色：重新打开程序时，要照当时的样子把说过的话摆回窗口
    "set_font_size" to listOf("size"),
    "set_text_color" to listOf("color"),
)

private val TEXT_ACTIONS = setOf("type_text", "append_text")

private val COLOR_PATTERN = Regex("^#[0-9a-f]{6}$")

/**
 * 窗口里以前出现过的一句（给「重新打开程序时摆回窗口」用）。
 * [role]：user / character。[fontSize]、[color]：她说这一句时用的字号和颜色；当时没有改过（用的是默认的）就是 null。
 * [complete]：这一句有没有说完（没说完就被打断的是 false）。[shout]：这一句是她用大字喊出来的。
 */
data class WindowLine(
    val role: String,
    val text: String,
    val at: Double,
    val fontSize: Int? = null,
    val color: String? = null,
    val complete: Boolean = true,
    val shout: Boolean = false,
)

/** 记忆没有通过检查，没有保存。 */
class MemoryRejected(message: String) : Exception(message)

/** [outcome]：added 新增 / duplicate 和已有的重复（[id] 是那条已有的）。 */
data class AddResult(val id: Long, val outcome: String, val note: String = "")

/** 一个事件和它当时的话、动作（给「整理记忆」看的原始记录）。 */
class EventRecord(
    val id: Long,
    val at: Double,
    val type: String,
    val details: List<String>,
    /** role（user / character）、text、complete */
    val messages: List<Row>,
    /** action、params（JSON）、status、message */
    val actions: List<Row>,
)

/** 找出来的一条记忆，带着「为什么想起它」。 */
class Recalled(
    val row: Row,
    /** 和话题在字面上有多相关（0 到 1） */
    val literal: Double,
    /** 想起之前的强度（0 到 1） */
    val strength: Double,
    /** 是不是模糊了（只记得大意） */
    val blurred: Boolean,
) {
    val id: Long get() = row.long("id")
}

class MemoryStore(
    val database: MemoryDatabase,
    private val nowSeconds: () -> Double = { System.currentTimeMillis() / 1000.0 },
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    init {
        if (!database.isOpen) database.open()
    }

    private val db: SqlDb get() = database.db

    /** 这一次运行在 sessions 里的编号。还没开始时为 null。 */
    var sessionId: Long? = null
        private set

    /** 强度低于这个就变模糊 */
    var blurBelow: Double = DEFAULT_BLUR_BELOW

    fun <T> transaction(block: () -> T): T = database.transaction(block)

    /** 某个时间所在那一天（本地时间）0 点的时间（秒）。 */
    fun dayStart(seconds: Double): Double =
        Instant.ofEpochMilli((seconds * 1000).toLong()).atZone(zone()).toLocalDate().atStartOfDay(zone()).toEpochSecond().toDouble()

    fun dateStart(day: LocalDate): Double = day.atStartOfDay(zone()).toEpochSecond().toDouble()

    fun dateOf(seconds: Double): LocalDate = Instant.ofEpochMilli((seconds * 1000).toLong()).atZone(zone()).toLocalDate()

    // ---- 运行 ----

    fun startSession(provider: String = ""): Long {
        val id = db.insert("INSERT INTO sessions (started_at, provider) VALUES (?, ?)", nowSeconds(), provider)
        sessionId = id
        return id
    }

    fun endSession() {
        val id = sessionId ?: return
        db.update("UPDATE sessions SET ended_at = ? WHERE id = ?", nowSeconds(), id)
    }

    /** 数据库换成了另一份（从备份恢复、清空）：之前那次运行的编号不在里面了。 */
    fun forgetSession() {
        sessionId = null
    }

    /** 上一次运行（本次之前最近的一次）。 */
    fun previousSession(): Row? =
        db.query("SELECT * FROM sessions WHERE id < ? ORDER BY id DESC LIMIT 1", sessionId ?: Long.MAX_VALUE).firstOrNull()

    // ---- 原始记录 ----

    fun recordEvent(type: String, details: List<String> = emptyList(), at: Double? = null, turn: Int? = null): Long =
        db.insert(
            "INSERT INTO events (at, type, details, session_id, turn) VALUES (?, ?, ?, ?, ?)",
            at ?: nowSeconds(), type, Json.write(details), sessionId, turn?.toLong(),
        )

    fun eventExists(eventId: Long): Boolean = db.query("SELECT 1 FROM events WHERE id = ?", eventId).isNotEmpty()

    /**
     * 保存一轮：事件、用户发来的文字、角色实际打出的文字、每个动作的结果。返回事件编号。
     *
     * [eventId]：这一轮的事件已经提前登记过（例如她在这一轮里用了 remember），就更新那一条。
     */
    fun recordTurn(turn: Turn, eventId: Long? = null): Long = transaction {
        val at = turn.atMs / 1000.0
        val id = if (eventId != null && eventExists(eventId)) {
            db.update("UPDATE events SET type = ?, details = ? WHERE id = ?", turn.event, Json.write(turn.details), eventId)
            eventId
        } else {
            recordEvent(turn.event, turn.details, at, turn.number)
        }
        for (text in turn.texts) {
            db.insert("INSERT INTO messages (at, role, text, event_id) VALUES (?, 'user', ?, ?)", at, text, id)
        }
        val actions = turn.decision?.actions ?: emptyList()
        val finishedAt = nowSeconds()
        for ((position, result) in turn.results.withIndex()) {
            val request = actions.getOrNull(position) as? Map<*, *>
            var params = LinkedHashMap<String, Any?>()
            (request?.get("params") as? Map<*, *>)?.forEach { (key, value) -> if (key is String) params[key] = value }
            val text = params["text"] as? String
            if (result.action in TEXT_ACTIONS && !text.isNullOrEmpty()) {
                // 只记她真的开始输出了的文字；被拒绝、无效的没有出现在窗口里
                if (result.ok || result.code.startsWith("cancelled")) {
                    db.insert(
                        "INSERT INTO messages (at, role, text, event_id, complete) VALUES (?, 'character', ?, ?, ?)",
                        finishedAt, text, id, if (result.ok) 1L else 0L,
                    )
                }
                params.remove("text")
                params["characters"] = text.codePointCount(0, text.length)
            } else if (result.action in KEPT_RESULTS && !result.data.isNullOrEmpty()) {
                // 窗口动作实际生效的样子（例如被限制之后真正的大小）
                val data = result.data
                params = LinkedHashMap(params)
                params["result"] = KEPT_RESULTS.getValue(result.action).filter { it in data }.associateWith { data[it] }
            }
            db.insert(
                "INSERT INTO action_history (at, event_id, action, params, status, code, message) VALUES (?, ?, ?, ?, ?, ?, ?)",
                finishedAt, id, result.action, Json.write(params), result.status.wire, result.code, result.message,
            )
        }
        id
    }

    /** 最近的交流记录，按时间顺序。[beforeSession]：只要这次运行之前的。 */
    fun recentMessages(limit: Int = 20, beforeSession: Long? = null): List<Row> {
        val rows = if (beforeSession != null) {
            db.query(
                "SELECT m.* FROM messages m JOIN events e ON e.id = m.event_id " +
                    "WHERE e.session_id IS NULL OR e.session_id < ? ORDER BY m.id DESC LIMIT ?",
                beforeSession, limit.toLong(),
            )
        } else {
            db.query("SELECT * FROM messages ORDER BY id DESC LIMIT ?", limit.toLong())
        }
        return rows.reversed()
    }

    /**
     * 窗口里最后出现过的 [limit] 句话，按先后，照当时的样子：她的每一句带着当时的字号和颜色，
     * 用大字喊的那一句也在里面（它不算在交流记录里，只记在动作记录里）。
     *
     * 字号和颜色是从动作记录里一轮一轮推出来的：她改过字号、颜色之后，同一次运行里后面的话都是那个样子；
     * 程序重新起来以后回到默认。老版本没有记下实际用上的字号，只有她当时要的：按 [minFontSize]–[maxFontSize] 收一下。
     */
    fun recentWindowHistory(limit: Int = 20, minFontSize: Int = 8, maxFontSize: Int = 48): List<WindowLine> {
        if (limit <= 0) return emptyList()
        // 每个事件至少有一句，所以最后 limit 个有话的事件就够了
        val events = db.query(
            "SELECT id, session_id FROM events WHERE id IN (" +
                "SELECT event_id FROM messages WHERE event_id IS NOT NULL " +
                "UNION SELECT event_id FROM action_history WHERE action = 'shout' AND status = 'ok' AND event_id IS NOT NULL" +
                ") ORDER BY id DESC LIMIT ?",
            limit.toLong(),
        ).reversed()
        val lines = ArrayList<WindowLine>()
        for (event in events) {
            val id = event.long("id")
            val session = event.longOrNull("session_id")
            var size = styleBefore(id, session, "set_font_size")?.let { sizeOf(it, minFontSize, maxFontSize) }
            var color = styleBefore(id, session, "set_text_color")?.let { colorOf(it) }

            val said = ArrayDeque<Row>()
            for (row in db.query("SELECT role, text, at, complete FROM messages WHERE event_id = ? ORDER BY id", id)) {
                if (row.string("role") == "user") {
                    lines.add(WindowLine("user", row.string("text"), row.double("at")))
                } else {
                    said.addLast(row)
                }
            }
            for (row in db.query("SELECT action, params, status, code, at FROM action_history WHERE event_id = ? ORDER BY id", id)) {
                val ok = row.string("status") == "ok"
                val params = paramsOf(row)
                when (row.string("action")) {
                    "set_font_size" -> if (ok) sizeOf(params, minFontSize, maxFontSize)?.let { size = it }
                    "set_text_color" -> if (ok) colorOf(params)?.let { color = it }
                    in TEXT_ACTIONS -> {
                        // 和 recordTurn 里一样：真的开始输出了的才有对应的一句
                        val shown = (ok || row.string("code").startsWith("cancelled")) && params["characters"] != null
                        val message = if (shown) said.removeFirstOrNull() else null
                        if (message != null) {
                            lines.add(WindowLine("character", message.string("text"), message.double("at"), size, color, message.long("complete") != 0L))
                        }
                    }
                    "shout" -> {
                        val text = params["text"] as? String
                        if (ok && !text.isNullOrEmpty()) {
                            val shoutSize = ((params["result"] as? Map<*, *>)?.get("size") as? Number)?.toInt()
                                ?: (params["size"] as? Number)?.toInt()
                            lines.add(
                                WindowLine("character", text, row.double("at"), shoutSize?.coerceIn(1, Hard.MAX_FONT_SIZE) ?: size, color, shout = true)
                            )
                        }
                    }
                }
            }
            // 对不上动作的（不该有）：照这一轮最后的样子摆
            for (message in said) {
                lines.add(WindowLine("character", message.string("text"), message.double("at"), size, color, message.long("complete") != 0L))
            }
        }
        return lines.takeLast(limit)
    }

    /** 编号为 [eventId] 的事件开始之前，同一次运行里她最后一次成功改 [action]（字号或颜色）时的参数。没有改过就是 null。 */
    private fun styleBefore(eventId: Long, session: Long?, action: String): Map<String, Any?>? {
        // 老记录没有记是哪一次运行：不往前找，当作默认的样子
        if (session == null) return null
        val row = db.query(
            "SELECT a.params FROM action_history a JOIN events e ON e.id = a.event_id " +
                "WHERE a.action = ? AND a.status = 'ok' AND e.session_id = ? AND a.event_id < ? ORDER BY a.id DESC LIMIT 1",
            action, session, eventId,
        ).firstOrNull() ?: return null
        return paramsOf(row)
    }

    private fun paramsOf(row: Row): Map<String, Any?> {
        val parsed = try {
            Json.parse(row.string("params")) as? Map<*, *>
        } catch (_: Exception) {
            null
        } ?: return emptyMap()
        val params = LinkedHashMap<String, Any?>()
        for ((key, value) in parsed) if (key is String) params[key] = value
        return params
    }

    /** 一次 set_font_size 实际用上的字号：有记下结果的用结果，没有的把她要的收到允许的范围里。 */
    private fun sizeOf(params: Map<String, Any?>, min: Int, max: Int): Int? {
        val actual = ((params["result"] as? Map<*, *>)?.get("size") as? Number)?.toInt()
        if (actual != null) return actual.coerceIn(1, Hard.MAX_FONT_SIZE)
        val wanted = (params["size"] as? Number)?.toInt() ?: return null
        return wanted.coerceIn(min, max)
    }

    private fun colorOf(params: Map<String, Any?>): String? {
        val color = ((params["result"] as? Map<*, *>)?.get("color") as? String ?: params["color"] as? String)?.lowercase()
        return color?.takeIf { COLOR_PATTERN.matches(it) }
    }

    /**
     * 在全部交流记录里找。先找原样包含这段文字的消息；不够的话，再在最近 [scan] 条里
     * 按字词重合的多少补上（查的是一句话时，原样包含的往往没有）。最新的在前。
     */
    fun searchMessages(query: String, limit: Int = 10, scan: Int = 3000): List<Row> {
        val wantedText = query.trim()
        if (wantedText.isEmpty()) return emptyList()
        val pattern = "%" + wantedText.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        val found = ArrayList(
            db.query("SELECT * FROM messages WHERE text LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?", pattern, limit.toLong())
        )
        if (found.size < limit) {
            val seen = found.map { it.long("id") }.toSet()
            val wanted = topicUnits(wantedText)
            if (wanted.isNotEmpty()) {
                val scored = ArrayList<Pair<Int, Row>>()
                for (row in db.query("SELECT * FROM messages ORDER BY id DESC LIMIT ?", scan.toLong())) {
                    if (row.long("id") in seen) continue
                    val units = grams(row.string("text"))
                    val shared = wanted.count { it in units }
                    if (shared >= minOf(2, wanted.size)) scored.add(shared to row)
                }
                scored.sortWith(compareByDescending<Pair<Int, Row>> { it.first }.thenByDescending { it.second.long("id") })
                found.addAll(scored.take(limit - found.size).map { it.second })
            }
        }
        return found
    }

    // ---- 长期记忆 ----

    private fun checkMemory(category: String, kind: String, content: String, importance: Int, confidence: Double) {
        if (category !in CATEGORIES) throw MemoryRejected("不认识的记忆类别：$category（可以用 ${CATEGORIES.keys.joinToString("、")}）")
        if (kind !in KINDS) throw MemoryRejected("不认识的记忆种类：$kind（可以用 ${KINDS.keys.joinToString("、")}）")
        if (content.length !in MIN_CONTENT..MAX_CONTENT) throw MemoryRejected("记忆内容的长度必须在 $MIN_CONTENT 到 $MAX_CONTENT 个字之间")
        if (importance !in 1..5) throw MemoryRejected("重要程度必须是 1 到 5 的整数")
        if (confidence.isNaN() || confidence < 0.0 || confidence > 1.0) throw MemoryRejected("可信度必须在 0 到 1 之间")
    }

    /**
     * 记下一条长期记忆。[emotion]、[emotionIntensity]：这件事带着的情绪（不认识的情绪当作没有）。
     * [gist]：大意（变模糊之后想起来的样子）。
     */
    fun addMemory(
        category: String,
        kind: String,
        content: String,
        sourceEventId: Long,
        origin: String,
        importance: Int = 3,
        confidence: Double = 0.7,
        conflictsWith: Collection<Long> = emptyList(),
        replaces: Collection<Long> = emptyList(),
        emotion: String = "",
        emotionIntensity: Double = 0.0,
        gist: String = "",
    ): AddResult {
        val text = clean(content)
        if (origin !in ORIGINS) throw MemoryRejected("不认识的来源：$origin")
        checkMemory(category, kind, text, importance, confidence)
        if (!eventExists(sourceEventId)) throw MemoryRejected("来源事件 $sourceEventId 不存在。记忆必须来自真实发生过的事件")
        val feeling = normalizeEmotion(emotion)
        val intensity = if (feeling.isNotEmpty()) clampIntensity(emotionIntensity) else 0.0
        val outline = clean(gist).take(MAX_GIST)

        val now = nowSeconds()
        val duplicate = findDuplicate(category, text)
        if (duplicate != null) {
            mentionAgain(duplicate, importance, confidence, feeling, intensity, outline)
            return AddResult(duplicate, "duplicate", "和记忆 #$duplicate 重复，没有新增")
        }

        val conflicts = conflictsWith.toSortedSet()
        val notes = ArrayList<String>()
        val newId = transaction {
            val id = db.insert(
                "INSERT INTO memories (category, kind, content, source_event_id, origin, importance, confidence, " +
                    "created_at, updated_at, stability, reinforced_at, emotion, emotion_intensity, gist) " +
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                category, kind, text, sourceEventId, origin, importance.toLong(), confidence, now, now,
                initialStability(importance, intensity), now, feeling, intensity, outline,
            )
            for (oldId in replaces.toSortedSet()) {
                val old = getMemory(oldId) ?: continue
                if (old.string("status") in setOf("superseded", "invalid")) continue
                if (kind == "user_stated" || (old.string("kind") in REPLACEABLE_KINDS && confidence >= old.double("confidence"))) {
                    db.update(
                        "UPDATE memories SET status = 'superseded', replaced_by = ?, updated_at = ?, note = ? WHERE id = ?",
                        id, now, "被记忆 #$id 取代", oldId,
                    )
                    // 版本链：旧的 → 后来知道的
                    db.update(
                        "INSERT OR IGNORE INTO memory_links (a, b, relation, weight, origin, created_at) VALUES (?, ?, 'later_known', 1.0, 'replace', ?)",
                        oldId, id, now,
                    )
                    notes.add("取代了记忆 #$oldId")
                } else {
                    conflicts.add(oldId)
                    notes.add("记忆 #$oldId 不能被这条取代，改为标记矛盾")
                }
            }
            for (other in conflicts) {
                if (other == id || getMemory(other) == null) continue
                db.update("INSERT OR IGNORE INTO memory_conflicts (memory_id, other_id, at) VALUES (?, ?, ?)", id, other, now)
                db.update(
                    "UPDATE memories SET status = 'disputed', updated_at = ? WHERE id IN (?, ?) AND status = 'active'",
                    now, id, other,
                )
                notes.add("和记忆 #$other 矛盾，两条都保留，标记为有争议")
            }
            if (notes.isNotEmpty()) db.update("UPDATE memories SET note = ? WHERE id = ?", notes.joinToString("；"), id)
            id
        }
        return AddResult(newId, "added", notes.joinToString("；"))
    }

    /** 同样的事又被提起了一次：巩固得比只是想起来更多；模糊了的重新清楚。 */
    private fun mentionAgain(memoryId: Long, importance: Int, confidence: Double, emotion: String, intensity: Double, gist: String) {
        val row = getMemory(memoryId) ?: return
        val now = nowSeconds()
        val stability = reinforcedStability(stabilityOf(row), retention(row, now), MENTION_GAIN)
        val stronger = emotion.isNotEmpty() && intensity > (row.doubleOrNull("emotion_intensity") ?: 0.0)
        db.update(
            "UPDATE memories SET seen_count = seen_count + 1, updated_at = ?, " +
                "importance = max(importance, ?), confidence = max(confidence, ?), " +
                "stability = ?, reinforced_at = ?, blurred_at = NULL, emotion = ?, emotion_intensity = ?, gist = ? WHERE id = ?",
            now, importance.toLong(), confidence, stability, now,
            if (stronger) emotion else row.string("emotion"),
            if (stronger) intensity else (row.doubleOrNull("emotion_intensity") ?: 0.0),
            row.string("gist").ifEmpty { gist },
            memoryId,
        )
    }

    private fun findDuplicate(category: String, content: String): Long? {
        var best: Long? = null
        var bestScore = 0.0
        for (row in db.query("SELECT id, content FROM memories WHERE category = ? AND status IN ('active', 'disputed')", category)) {
            val score = similarity(content, row.string("content"))
            if (score >= DUPLICATE_THRESHOLD && score > bestScore) {
                best = row.long("id")
                bestScore = score
            }
        }
        return best
    }

    fun getMemory(memoryId: Long): Row? = db.query("SELECT * FROM memories WHERE id = ?", memoryId).firstOrNull()

    /** 有效的和有争议的记忆，新的在前。 */
    fun memories(limit: Int = 1000): List<Row> =
        db.query("SELECT * FROM memories WHERE status IN ('active', 'disputed') ORDER BY id DESC LIMIT ?", limit.toLong())

    fun conflictsOf(memoryId: Long): List<Long> =
        db.query(
            "SELECT other_id AS id FROM memory_conflicts WHERE memory_id = ? AND resolved = 0 " +
                "UNION SELECT memory_id FROM memory_conflicts WHERE other_id = ? AND resolved = 0",
            memoryId, memoryId,
        ).map { it.long("id") }.sorted()

    /** 一条记忆不再有效之后，它参与的矛盾就算解决了；对方如果只因为这个矛盾而有争议，恢复有效。 */
    private fun resolveConflictsOf(memoryId: Long, now: Double) {
        val others = conflictsOf(memoryId)
        db.update("UPDATE memory_conflicts SET resolved = 1 WHERE memory_id = ? OR other_id = ?", memoryId, memoryId)
        for (other in others) {
            if (conflictsOf(other).isEmpty()) {
                db.update("UPDATE memories SET status = 'active', updated_at = ? WHERE id = ? AND status = 'disputed'", now, other)
            }
        }
    }

    /** 标记失效（invalid）、恢复有效（active）。用户在界面里通过它操作。 */
    fun setStatus(memoryId: Long, status: String, note: String = "") {
        if (status !in STATUSES) throw MemoryRejected("不认识的状态：$status")
        transaction {
            val now = nowSeconds()
            val kept = getMemory(memoryId)?.string("note") ?: ""
            db.update(
                "UPDATE memories SET status = ?, updated_at = ?, note = ? WHERE id = ?",
                status, now, note.ifEmpty { kept }, memoryId,
            )
            if (status == "invalid" || status == "superseded") resolveConflictsOf(memoryId, now)
        }
    }

    /**
     * 按相关性、重要程度、可信度、时间、记忆强度和情绪综合排序，取总长度不超过 [maxChars] 的若干条。
     *
     * [includeImportant]：和话题无关、但重要程度最高的记忆也带上（每次做决定时用）；主动回想时只要相关的。
     * [touch]：这几条算是被想起来了：巩固（稳定度变大，强度回到 1）；已经弱到设定值以下的标为模糊。
     */
    fun searchMemories(
        query: String,
        limit: Int = 12,
        maxChars: Int = 2000,
        touch: Boolean = true,
        includeImportant: Boolean = true,
        weights: RecallWeights = RecallWeights(),
    ): List<Recalled> {
        val queryGrams = topicUnits(query)
        val now = nowSeconds()
        val scored = ArrayList<Pair<Double, Recalled>>()
        for (row in memories()) {
            val strength = retention(row, now)
            val literal = coverage(queryGrams, row.string("content"))
            val related = weights.literal * literal
            val importance = row.int("importance")
            if (related <= 0 && (!includeImportant || importance < ALWAYS_RELEVANT_IMPORTANCE)) continue
            val touched = row.doubleOrNull("last_accessed_at") ?: row.double("updated_at")
            val ageDays = maxOf(0.0, now - touched) / DAY_SECONDS
            val recency = 0.5.pow(ageDays / RECENCY_HALF_LIFE_DAYS)
            var score = related +
                weights.importance * importance / 5.0 +
                weights.confidence * row.double("confidence") +
                weights.recency * recency +
                weights.strength * strength +
                weights.emotion * (row.doubleOrNull("emotion_intensity") ?: 0.0)
            if (row.string("status") == "disputed") score *= 0.9
            val blurred = row["blurred_at"] != null || strength < blurBelow
            scored.add(score to Recalled(row, literal, strength, blurred))
        }
        scored.sortByDescending { it.first }
        val chosen = ArrayList<Recalled>()
        var used = 0
        for ((_, item) in scored) {
            if (chosen.size >= limit) break
            val length = item.row.string("content").length
            if (used + length > maxChars && chosen.isNotEmpty()) continue
            chosen.add(item)
            used += length
        }
        if (touch && chosen.isNotEmpty()) reinforce(chosen, now)
        return chosen
    }

    /** 这几条被想起来了。想起之前已经弱到设定值以下的，先标为模糊（细节忘了，光想起来补不回来）。 */
    private fun reinforce(items: List<Recalled>, now: Double) = transaction {
        for (item in items) {
            val row = item.row
            val blurredAt = row.doubleOrNull("blurred_at") ?: if (item.strength < blurBelow) now else null
            db.update(
                "UPDATE memories SET last_accessed_at = ?, access_count = access_count + 1, stability = ?, " +
                    "reinforced_at = ?, blurred_at = ? WHERE id = ?",
                now, reinforcedStability(stabilityOf(row), item.strength, RECALL_GAIN), now, blurredAt, item.id,
            )
        }
    }

    /**
     * 用户删除一条记忆（真的从数据库里去掉）。返回是否找到了这一条。
     *
     * 它参与的矛盾一并去掉（对方只因为这个矛盾而有争议的，恢复有效）；
     * 被它取代的旧记忆保持「已被取代」，在说明里写明取代它的那条已经删除。
     */
    fun deleteMemory(memoryId: Long): Boolean = transaction {
        if (getMemory(memoryId) == null) return@transaction false
        val others = conflictsOf(memoryId)
        db.update("DELETE FROM memory_conflicts WHERE memory_id = ? OR other_id = ?", memoryId, memoryId)
        val now = nowSeconds()
        for (other in others) {
            if (conflictsOf(other).isEmpty()) {
                db.update("UPDATE memories SET status = 'active', updated_at = ? WHERE id = ? AND status = 'disputed'", now, other)
            }
        }
        db.update(
            "UPDATE memories SET replaced_by = NULL, updated_at = ?, note = ? WHERE replaced_by = ?",
            now, "取代它的记忆 #$memoryId 已被用户删除", memoryId,
        )
        db.update("DELETE FROM memory_links WHERE a = ? OR b = ?", memoryId, memoryId)
        db.update("DELETE FROM memories WHERE id = ?", memoryId)
        true
    }

    // ---- 未完成的事项 ----

    /** [dueAt]：这件事定在哪一天（那天 0 点的时间，见 [dayStart]），没有日子时为 null。 */
    fun addTask(content: String, sourceEventId: Long, origin: String, dueAt: Double? = null): AddResult {
        val text = clean(content)
        if (text.length !in MIN_CONTENT..MAX_TASK) throw MemoryRejected("事项的长度必须在 $MIN_CONTENT 到 $MAX_TASK 个字之间")
        if (origin !in ORIGINS) throw MemoryRejected("不认识的来源：$origin")
        if (!eventExists(sourceEventId)) throw MemoryRejected("来源事件 $sourceEventId 不存在")
        for (task in openTasks()) {
            if (similarity(text, task.string("content")) >= DUPLICATE_THRESHOLD) {
                val id = task.long("id")
                if (dueAt != null && task["due_at"] == null) {
                    // 又提起了一次，这次说了日子
                    db.update("UPDATE pending_tasks SET due_at = ?, reminded_at = NULL, updated_at = ? WHERE id = ?", dueAt, nowSeconds(), id)
                }
                return AddResult(id, "duplicate", "和事项 #$id 重复，没有新增")
            }
        }
        val now = nowSeconds()
        val id = db.insert(
            "INSERT INTO pending_tasks (content, source_event_id, origin, created_at, updated_at, due_at) VALUES (?, ?, ?, ?, ?, ?)",
            text, sourceEventId, origin, now, now, dueAt,
        )
        return AddResult(id, "added")
    }

    /** 到了日子（今天或者已经过去）、还没叫醒过她的未完成事项，按日子先后。 */
    fun dueTasks(): List<Row> {
        // 多加半天再取整：夏令时之类的偏差也算在今天里
        val tomorrow = dayStart(dayStart(nowSeconds()) + DAY_SECONDS * 1.5)
        return db.query(
            "SELECT * FROM pending_tasks WHERE status = 'open' AND due_at IS NOT NULL AND reminded_at IS NULL " +
                "AND due_at < ? ORDER BY due_at, id",
            tomorrow,
        )
    }

    fun markReminded(taskIds: Collection<Long>) {
        val now = nowSeconds()
        for (id in taskIds) db.update("UPDATE pending_tasks SET reminded_at = ? WHERE id = ?", now, id)
    }

    fun finishTask(taskId: Long, status: String = "done", note: String = ""): Boolean {
        if (status !in setOf("done", "dropped", "open")) throw MemoryRejected("不认识的事项状态：$status")
        return db.update("UPDATE pending_tasks SET status = ?, updated_at = ?, note = ? WHERE id = ?", status, nowSeconds(), note, taskId) > 0
    }

    /** 和 [query] 有关的未完成事项。 */
    fun recallTasks(query: String, limit: Int = 10): List<Row> {
        val wanted = topicUnits(query)
        return openTasks().filter { task -> grams(task.string("content")).any { it in wanted } }.take(limit)
    }

    fun openTasks(limit: Int = 50): List<Row> =
        db.query("SELECT * FROM pending_tasks WHERE status = 'open' ORDER BY id LIMIT ?", limit.toLong())

    fun getTask(taskId: Long): Row? = db.query("SELECT * FROM pending_tasks WHERE id = ?", taskId).firstOrNull()

    /** 用户删除一件事项。返回是否找到了这一件。 */
    fun deleteTask(taskId: Long): Boolean = db.update("DELETE FROM pending_tasks WHERE id = ?", taskId) > 0

    // ---- 给「整理记忆」看的原始记录 ----

    /**
     * 编号大于 [cursor] 的事件，按先后，最多 [limit] 个；每个带着当时说的话和做的动作。
     * [upTo]：只要编号不超过它的（正在进行的那一轮提前登记过事件时，用它把那一个挡在外面）。
     */
    fun eventsAfter(cursor: Long, limit: Int, upTo: Long = Long.MAX_VALUE): List<EventRecord> {
        val events = db.query(
            "SELECT id, at, type, details FROM events WHERE id > ? AND id <= ? ORDER BY id LIMIT ?",
            cursor, upTo, limit.toLong(),
        )
        return events.map { event ->
            val id = event.long("id")
            val details = try {
                (Json.parse(event.string("details")) as? List<*>)?.filterIsInstance<String>() ?: emptyList()
            } catch (_: Exception) {
                emptyList()
            }
            EventRecord(
                id = id,
                at = event.double("at"),
                type = event.string("type"),
                details = details,
                messages = db.query("SELECT role, text, complete FROM messages WHERE event_id = ? ORDER BY id", id),
                actions = db.query("SELECT action, params, status, message FROM action_history WHERE event_id = ? ORDER BY id", id),
            )
        }
    }

    // ---- 状态（键值）----

    fun getState(key: String): Any? {
        val row = db.query("SELECT value FROM agent_state WHERE key = ?", key).firstOrNull() ?: return null
        return try {
            Json.parse(row.string("value"))
        } catch (_: Exception) {
            null
        }
    }

    fun setState(key: String, value: Any?) {
        db.update("INSERT OR REPLACE INTO agent_state (key, value, updated_at) VALUES (?, ?, ?)", key, Json.write(value), nowSeconds())
    }

    // ---- 情绪记录（A6；怎么算见 ati.core.emotion）----

    /** 记一次情绪变化。[values] 的键就是 emotion_log 的列名（不含 id）。返回新行的编号。 */
    fun addEmotionRow(values: Map<String, Any?>): Long {
        val columns = EMOTION_COLUMNS.filter { it in values }
        return db.insert(
            "INSERT INTO emotion_log (${columns.joinToString(", ")}) VALUES (${columns.joinToString(", ") { "?" }})",
            *columns.map { values[it] }.toTypedArray(),
        )
    }

    /** 最近的一次情绪变化；一次都没有记过时为 null。 */
    fun lastEmotionRow(kind: String? = null): Row? =
        if (kind == null) db.query("SELECT * FROM emotion_log ORDER BY at DESC, id DESC LIMIT 1").firstOrNull()
        else db.query("SELECT * FROM emotion_log WHERE kind = ? ORDER BY at DESC, id DESC LIMIT 1", kind).firstOrNull()

    fun emotionRow(id: Long): Row? = db.query("SELECT * FROM emotion_log WHERE id = ?", id).firstOrNull()

    /** [since]（含）到 [until]（不含）之间的每一次变化，按时间顺序；太多时只要最近的 [limit] 条。 */
    fun emotionRows(since: Double, until: Double = Double.MAX_VALUE, limit: Int = 2000): List<Row> =
        db.query(
            "SELECT * FROM (SELECT * FROM emotion_log WHERE at >= ? AND at < ? ORDER BY at DESC, id DESC LIMIT ?) ORDER BY at, id",
            since, until, limit.toLong(),
        )

    /** 某一方最后一次在窗口里出现文字的时间（包括以前的运行）。没有记录时为 null。 */
    fun lastMessageAt(role: String = "user"): Double? =
        db.query("SELECT max(at) AS at FROM messages WHERE role = ?", role).firstOrNull()?.doubleOrNull("at")

    /** 一次事件：它本身、那一轮窗口里的话、那一轮的动作（只有名字、结果）。事件不在了时为 null。 */
    fun eventDetail(eventId: Long): Triple<Row, List<Row>, List<Row>>? {
        val event = db.query("SELECT * FROM events WHERE id = ?", eventId).firstOrNull() ?: return null
        return Triple(
            event,
            db.query("SELECT at, role, text FROM messages WHERE event_id = ? ORDER BY id", eventId),
            db.query("SELECT action, status, message FROM action_history WHERE event_id = ? ORDER BY id", eventId),
        )
    }

    /** 一段时间里窗口里出现过的话，按先后。 */
    fun messagesBetween(from: Double, to: Double): List<Row> =
        db.query("SELECT at, role, text FROM messages WHERE at BETWEEN ? AND ? ORDER BY at, id", from, to)

    // ---- 统计 ----

    fun counts(): Map<String, Long> = linkedMapOf(
        "events" to db.scalarLong("SELECT count(*) FROM events"),
        "messages" to db.scalarLong("SELECT count(*) FROM messages"),
        "memories" to db.scalarLong("SELECT count(*) FROM memories WHERE status IN ('active', 'disputed')"),
        "disputed" to db.scalarLong("SELECT count(*) FROM memories WHERE status = 'disputed'"),
        "tasks" to db.scalarLong("SELECT count(*) FROM pending_tasks WHERE status = 'open'"),
        "blurred" to db.scalarLong("SELECT count(*) FROM memories WHERE status IN ('active', 'disputed') AND blurred_at IS NOT NULL"),
        "sessions" to db.scalarLong("SELECT count(*) FROM sessions"),
    )
}

private fun grams(text: String): Set<String> = ati.core.persona.grams(text)

private val EMOTION_COLUMNS = listOf(
    "at", "kind", "cause", "mood_before", "energy_before", "boredom_before", "mood", "energy", "boredom",
    "feeling", "intensity", "why", "event_id", "feelings_before", "feelings",
)
