package ati.core.link

import ati.core.memory.*
import java.util.UUID

private const val PAGE = 128
private const val META = "link_archive_v2"

internal fun number(value: Any?): Long {
    require(value is Long || value is Int)
    return (value as Number).toLong().also { require(it >= 0) }
}

data class Cursor(val token: String = "", val pos: Long = 0) {
    fun wire() = listOf(token, pos)
    companion object {
        fun parse(raw: Any?): Cursor {
            require(raw is List<*> && raw.size == 2)
            val token = raw[0] as String
            require(token.isEmpty() || Regex("[a-f0-9]{32}").matches(token))
            return Cursor(token, number(raw[1]))
        }
    }
}

data class DesktopHistory(
    val dialogue: List<Line>,
    val related: List<Line>,
    val phoneUserAt: Long?,
    val phoneSpokeAt: Long?,
)

/** 对端只读档案。原件最后一次变化的序号由数据库记录，离线也不会漏掉修改和撤回。 */
class Archive(private val store: MemoryStore, private val pair: String, restored: Boolean = false) {
    private val db = store.database.db
    private val epoch: String
    var want = Cursor()
        private set
    private val sources = mapOf("m" to ("messages" to "at,role,text,complete,event_id"),
        "f" to ("memories" to "content,status,created_at"))

    // 老版本已有的收件记录分小批建索引，迁移期间仍能按原文查到。
    private var indexedTo: Long = 0
    private var backlogEnd: Long = 0
    private val grams = Regex("(?=([一-鿿]{2}|[a-zA-Z0-9_-]{3}))")
    private fun token(gram: String) = "g" + gram.replace("_", "x").replace("-", "y")
    private fun searchable(text: String) = grams.findAll(text).map { token(it.groupValues[1]) }.distinct().joinToString(" ")

    init {
        val meta = store.getState(META) as? Map<*, *>
        val same = meta?.get("pair") == pair
        epoch = if (same && !restored) meta?.get("epoch") as String else UUID.randomUUID().toString().replace("-", "")
        if (same) want = Cursor.parse(meta?.get("want"))
        store.transaction {
            if (meta == null) install()
            db.execute("CREATE INDEX IF NOT EXISTS link_speaker ON link_inbox(role,item)")
            db.execute("CREATE INDEX IF NOT EXISTS link_kind_time ON link_inbox(kind,at,item)")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS link_terms USING fts4(tokens,order=DESC)")
            db.execute("CREATE TRIGGER IF NOT EXISTS link_drop_terms AFTER DELETE ON link_inbox BEGIN " +
                "DELETE FROM link_terms WHERE docid=old.rowid; END")
            if (!same) db.execute("DELETE FROM link_inbox")
            val progress = store.getState("link_index_v1") as? List<*>
            if (same && progress != null) {
                indexedTo = number(progress[0])
                backlogEnd = number(progress[1])
            } else {
                backlogEnd = db.scalarLong("SELECT max(rowid) FROM link_inbox")
                store.setState("link_index_v1", listOf(0L, backlogEnd))
            }
            save(want)
        }
    }

    fun indexNext(): Boolean {
        if (indexedTo >= backlogEnd) return false
        val rows = db.query("SELECT rowid AS ref,text FROM link_inbox WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT 48",
            indexedTo, backlogEnd)
        val next = if (rows.size < 48) backlogEnd else rows.last().long("ref")
        store.transaction {
            for (row in rows) {
                db.execute("INSERT OR REPLACE INTO link_terms(docid,tokens) VALUES (?,?)",
                    row.long("ref"), searchable(row.string("text")))
            }
            store.setState("link_index_v1", listOf(next, backlogEnd))
        }
        indexedTo = next
        return next < backlogEnd
    }

    private fun install() {
        db.execute("CREATE TABLE IF NOT EXISTS link_inbox(kind TEXT,item INTEGER,at INTEGER,role TEXT,text TEXT,PRIMARY KEY(kind,item))")
        db.execute("CREATE INDEX IF NOT EXISTS link_time ON link_inbox(at)")
        db.execute("CREATE TABLE IF NOT EXISTS link_out(seq INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT,item INTEGER,UNIQUE(kind,item))")
        for ((kind, source) in sources) {
            val (table, columns) = source
            db.execute("INSERT OR IGNORE INTO link_out(kind,item) SELECT '$kind',id FROM $table ORDER BY id")
            for ((event, op) in mapOf("i" to "INSERT", "u" to "UPDATE OF $columns", "d" to "DELETE")) {
                val owner = if (event == "d") "old" else "new"
                db.execute("CREATE TRIGGER IF NOT EXISTS link_${kind}_$event AFTER $op ON $table BEGIN " +
                    "INSERT OR REPLACE INTO link_out(kind,item) VALUES ('$kind',$owner.id); END")
            }
        }
    }

    private fun save(progress: Cursor) {
        store.setState(META, mapOf("pair" to pair, "epoch" to epoch, "want" to progress.wire()))
    }

    fun page(cursor: Cursor): Map<String, Any> {
        val start = if (cursor.token == epoch) cursor.pos else 0L
        val records = db.query("""
            SELECT q.seq,q.kind,q.item,coalesce(m.at,f.created_at,0) AS at,
              coalesce(m.role,CASE WHEN f.id IS NOT NULL THEN 'memory' ELSE 'gone' END) AS role,
              coalesce(m.text,f.content,'') AS text
            FROM link_out q
            LEFT JOIN messages m ON q.kind='m' AND m.id=q.item AND m.complete=1
            LEFT JOIN memories f ON q.kind='f' AND f.id=q.item AND f.status='active'
            WHERE q.seq>? ORDER BY q.seq LIMIT ?
        """.trimIndent(), start, PAGE + 1)
        var end = start
        var size = 0
        val rows = ArrayList<List<Any>>()
        for (row in records) {
            val text = row.string("text")
            val cost = text.toByteArray().size
            if (rows.isNotEmpty() && (rows.size >= PAGE || size + cost > 240000)) break
            rows.add(listOf(row.string("kind"), row.long("item"), (row.double("at") * 1000).toLong(), row.string("role"), text))
            end = row.long("seq")
            size += cost
        }
        return mapOf("after" to Cursor(epoch, start).wire(), "end" to end, "rows" to rows, "more" to (rows.size < records.size))
    }

    fun accept(raw: Any?): Boolean {
        require(raw is Map<*, *> && raw.size == 4)
        val after = Cursor.parse(raw["after"])
        val end = number(raw["end"])
        val rows = raw["rows"] as List<*>
        val more = raw["more"] as Boolean
        require(after.token.isNotEmpty() && end >= after.pos && rows.size <= PAGE &&
            (end > after.pos) == rows.isNotEmpty() && (rows.isNotEmpty() || !more))
        val reset = after.token != want.token
        if (after.pos != (if (reset) 0L else want.pos) || !reset && rows.isEmpty()) return false
        val next = Cursor(after.token, end)
        store.transaction {
            if (reset) db.execute("DELETE FROM link_inbox")
            for (row in rows) {
                require(row is List<*> && row.size == 5)
                val kind = row[0] as String
                val item = number(row[1])
                val at = number(row[2])
                val role = row[3] as String
                val text = row[4] as String
                require(item > 0 && at < 4102444800000L && when (kind) {
                    "m" -> role in listOf("user", "character", "gone")
                    "f" -> role == "memory" || role == "gone"
                    "d" -> role == "diary" || role == "gone"
                    else -> false
                })
                db.execute("DELETE FROM link_inbox WHERE kind=? AND item=?", kind, item)
                if (role != "gone") {
                    val doc = db.insert("INSERT INTO link_inbox VALUES (?,?,?,?,?)", kind, item, at, role, text)
                    db.execute("INSERT INTO link_terms(docid,tokens) VALUES (?,?)", doc, searchable(text))
                }
            }
            save(next)
        }
        want = next
        return true
    }

    fun clear() {
        store.transaction {
            db.execute("DELETE FROM link_inbox")
            save(Cursor())
        }
    }

    fun counts() = db.query("SELECT kind,count(*) AS total FROM link_inbox GROUP BY kind").associate {
        it.string("kind") to it.long("total")
    }

    private fun line(row: Row) = Line(row.long("at"), row.string("role"), row.string("text"))
    fun find(query: String = "", limit: Int = 20, group: String = ""): List<Line> {
        val where = when (group) { "m" -> " AND kind='m'"; "f" -> " AND kind!='m'"; else -> "" }
        val order = " ORDER BY at DESC,item DESC LIMIT ?"
        val sql = "SELECT at,role,text FROM link_inbox WHERE 1=1$where"
        return (if (query.isEmpty()) db.query(sql + order, limit)
                else db.query("$sql AND instr(text,?)>0$order", query, limit)).map(::line)
    }

    // 电脑同轮的多条文字共用一个时间戳；按原消息编号还原顺序，不按收到的先后。
    private fun conversation(): List<Line> {
        val rows = sortedMapOf<Long, Line>()
        val anchors = db.query("SELECT item FROM link_inbox WHERE role='user' ORDER BY item DESC LIMIT 4")
        for (anchor in anchors) {
            val id = anchor.long("item")
            var replyAt: Long? = null
            for (row in db.query("SELECT item,at,role,text FROM link_inbox WHERE kind='m' AND item>=? ORDER BY item LIMIT 9", id)) {
                val item = row.long("item")
                if (item != id) {
                    if (row.string("role") == "user" || (replyAt != null && row.long("at") != replyAt)) break
                    replyAt = row.long("at")
                }
                rows[item] = line(row)
            }
        }
        // 也保留末尾单独说的话，但它们再多也不能挤掉最近的问答。
        for (row in db.query("SELECT item,at,role,text FROM link_inbox WHERE kind='m' ORDER BY item DESC LIMIT 4")) {
            rows[row.long("item")] = line(row)
        }
        return rows.values.toList()
    }

    fun handoff(topic: String): DesktopHistory {
        val recent = conversation()
        fun local(role: String) = store.lastMessageAt(role)?.let { (it * 1000).toLong() }
        val keys = Regex("(?=([一-鿿]{2}))|[a-zA-Z0-9_-]{3,}").findAll(topic.take(180))
            .map { it.value.ifEmpty { it.groupValues[1] } }.distinct().take(16).toList()
        val matches = if (keys.isEmpty()) emptyList() else {
            // 先按索引找候选，再对原文评分。显式搜索仍直接查全库。
            val candidates = LinkedHashSet<Long>()
            for (key in keys) {
                db.query("SELECT docid FROM link_terms WHERE tokens MATCH ? ORDER BY docid DESC LIMIT 32",
                    token(key.take(3))).forEach { candidates.add(it.long("docid")) }
            }
            val args = ArrayList<Any>()
            args.addAll(keys)
            val rank = keys.joinToString("+") { "(instr(text,?)>0)" }
            val filters = mutableListOf<String>()
            if (candidates.isNotEmpty()) {
                filters.add("rowid IN (" + candidates.joinToString(",") { "?" } + ")")
                args.addAll(candidates)
            }
            if (indexedTo < backlogEnd) {
                filters.add("(rowid>? AND rowid<=?)")
                args.add(indexedTo)
                args.add(backlogEnd)
            }
            if (filters.isEmpty()) emptyList() else {
                val where = filters.joinToString(" OR ")
                db.query("SELECT at,role,text,$rank AS score FROM link_inbox WHERE ($where) AND score>0 " +
                    "ORDER BY score DESC,at DESC LIMIT 14", *args.toTypedArray()).map(::line)
            }
        }
        val lines = ((matches + find(limit = 4, group = "f")).distinct() - recent.toSet()).take(4)
        val related = lines.sortedBy { it.at }.map { line ->
            if (line.text.length <= 260) return@map line
            var pos = line.text.indexOf(topic)
            if (pos < 0) pos = keys.firstOrNull { it in line.text }?.let { line.text.indexOf(it) } ?: 0
            if (pos > 80) line.copy(text = "…" + line.text.drop(pos - 80).take(259)) else line
        }
        return DesktopHistory(recent, related, local("user"), local("character"))
    }
}
