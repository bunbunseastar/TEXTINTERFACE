package ati.core.memory

import ati.core.log.Logger
import java.io.File
import java.io.IOException
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/*
 * 记忆数据库：memory.sqlite3 的打开、版本迁移、损坏处理、备份与恢复（照电脑版的 memory/database 重写）。
 *
 * 这里只管「文件和表结构」，不管记忆的含义（见 Store.kt）。
 *
 * 保护用户数据的原则：
 *
 * - 任何情况下都不删除数据库文件。损坏的文件改名留在原处（memory.corrupt-时间.sqlite3），
 *   然后从最近一次备份恢复；没有备份时才新建一个空的数据库。发生了什么写进 problem，由界面告诉用户。
 * - 升级表结构之前先做一次备份。迁移在一个事务里完成，失败时数据库保持原样。
 * - 数据库版本比程序认识的还新（例如用新版本程序打开过）时不做任何修改：直接报错，
 *   避免旧程序把新数据写坏。
 * - 只在主线程里使用同一个连接。
 *
 * 表的名字和列，能对上的都和电脑版的一样（为以后把电脑上的记忆带过来留路）。和电脑版不一样的地方：
 * 没有全文索引（电脑版用的那一种，老一些的安卓没有），手机上找聊天记录是逐条比较；
 * 电脑版后来才加的那些表（向量、日记、自我认识、上网、学习、情绪……）手机上还没有的，这里不建。
 * 所以这里的版本号是手机版自己的，和电脑版的不通用。
 */

const val FILENAME = "memory.sqlite3"
const val BACKUP_DIR = "backups"
const val BACKUP_PREFIX = "memory-"

/** 自动备份最多保留几份（别的备份不计入，也不会被自动删除） */
const val KEEP_AUTO_BACKUPS = 10

/** 自动备份的间隔：离上一份自动备份不到这么久就不再备（手机上服务常被系统重启，不能每次启动都备一份） */
const val AUTO_BACKUP_EVERY_MS = 20L * 3600 * 1000

/** 数据库无法使用，并且程序不能自行处理（例如版本比程序新、备份是坏的）。 */
class DatabaseError(message: String) : Exception(message)

/** 一次表结构的升级。[statements] 里一条就是一条 SQL。 */
class Migration(val version: Int, val description: String, val statements: List<String>)

private val V1 = listOf(
    // 所有运行事件：用户消息、自主唤醒、程序启动、窗口事件……
    """
    CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        at REAL NOT NULL,
        type TEXT NOT NULL,
        details TEXT NOT NULL DEFAULT '[]',
        session_id INTEGER,
        turn INTEGER
    )
    """,
    "CREATE INDEX events_at ON events(at)",
    // 用户和角色之间实际出现在窗口里的文字。complete：角色的话没输出完就被取消时为 0
    """
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY,
        at REAL NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('user', 'character')),
        text TEXT NOT NULL,
        event_id INTEGER REFERENCES events(id),
        complete INTEGER NOT NULL DEFAULT 1
    )
    """,
    "CREATE INDEX messages_at ON messages(at)",
    // 每个动作的执行结果
    """
    CREATE TABLE action_history (
        id INTEGER PRIMARY KEY,
        at REAL NOT NULL,
        event_id INTEGER REFERENCES events(id),
        action TEXT NOT NULL,
        params TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL,
        code TEXT NOT NULL DEFAULT '',
        message TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX action_history_at ON action_history(at)",
    // 长期记忆。category：episodic 情景 / semantic 语义 / procedural 程序性 / relational 关系。
    // kind：user_stated 用户明确告知 / observed 实际发生 / inferred 角色推测 / experience 自己形成的经验。
    // status：active 有效 / disputed 与其他记忆矛盾，待确认 / superseded 被更新的记忆取代 / invalid 已失效。
    // stability：稳定度（天）。强度 = exp(-距离上次巩固的天数 / 稳定度)。reinforced_at：上一次被想起、被再次提起的时间。
    // emotion、emotion_intensity：这件事带着的情绪和强度。gist：大意。blurred_at：从什么时候起变模糊了（为空表示清楚）。
    """
    CREATE TABLE memories (
        id INTEGER PRIMARY KEY,
        category TEXT NOT NULL,
        kind TEXT NOT NULL,
        content TEXT NOT NULL,
        source_event_id INTEGER REFERENCES events(id),
        origin TEXT NOT NULL,
        importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
        confidence REAL NOT NULL DEFAULT 0.7 CHECK (confidence BETWEEN 0 AND 1),
        status TEXT NOT NULL DEFAULT 'active',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        last_accessed_at REAL,
        access_count INTEGER NOT NULL DEFAULT 0,
        seen_count INTEGER NOT NULL DEFAULT 1,
        replaced_by INTEGER REFERENCES memories(id),
        note TEXT NOT NULL DEFAULT '',
        stability REAL NOT NULL DEFAULT 0,
        reinforced_at REAL,
        emotion TEXT NOT NULL DEFAULT '',
        emotion_intensity REAL NOT NULL DEFAULT 0,
        gist TEXT NOT NULL DEFAULT '',
        blurred_at REAL
    )
    """,
    "CREATE INDEX memories_status ON memories(status)",
    // 互相矛盾的记忆
    """
    CREATE TABLE memory_conflicts (
        memory_id INTEGER NOT NULL REFERENCES memories(id),
        other_id INTEGER NOT NULL REFERENCES memories(id),
        at REAL NOT NULL,
        resolved INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (memory_id, other_id)
    )
    """,
    // 两条记忆之间的关系。手机上眼下只用到 later_known（a 是旧的，b 是后来知道的新版本）
    """
    CREATE TABLE memory_links (
        a INTEGER NOT NULL REFERENCES memories(id),
        b INTEGER NOT NULL REFERENCES memories(id),
        relation TEXT NOT NULL,
        weight REAL NOT NULL DEFAULT 0.5,
        origin TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        PRIMARY KEY (a, b, relation)
    )
    """,
    "CREATE INDEX memory_links_b ON memory_links(b)",
    // 尚未完成的事项。due_at 是定的那一天 0 点的时间；reminded_at 是程序到了日子叫醒她的时间（只叫一次）
    """
    CREATE TABLE pending_tasks (
        id INTEGER PRIMARY KEY,
        content TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dropped')),
        source_event_id INTEGER REFERENCES events(id),
        origin TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        due_at REAL,
        reminded_at REAL
    )
    """,
    // 角色状态（键值）
    """
    CREATE TABLE agent_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
    // 每一次程序运行
    """
    CREATE TABLE sessions (
        id INTEGER PRIMARY KEY,
        started_at REAL NOT NULL,
        ended_at REAL,
        provider TEXT NOT NULL DEFAULT ''
    )
    """,
    // 这是手机版建的库（表和电脑版能对上，版本号不通用）
    "INSERT INTO agent_state (key, value, updated_at) VALUES ('schema_flavor', '\"android\"', 0)",
)

/** 她的情绪每一次变化（A6）。列和电脑版的 emotion_log 一样。 */
private val V2 = listOf(
    """
    CREATE TABLE emotion_log (
        id INTEGER PRIMARY KEY,
        at REAL NOT NULL,
        kind TEXT NOT NULL,
        cause TEXT NOT NULL DEFAULT '',
        mood_before REAL,
        energy_before REAL,
        boredom_before REAL,
        mood REAL NOT NULL,
        energy REAL NOT NULL,
        boredom REAL NOT NULL,
        feeling TEXT,
        intensity INTEGER,
        why TEXT NOT NULL DEFAULT '',
        event_id INTEGER,
        feelings_before TEXT,
        feelings TEXT
    )
    """,
    "CREATE INDEX idx_emotion_log_at ON emotion_log (at)",
)

/**
 * 按事件取它的消息和动作（整理记忆、重开时摆回聊天记录、情绪的详情都这样取）。
 * 以前没有这两个索引，每取一件事都要把整张表翻一遍：记录多了以后会越来越慢（0.7.1；电脑版 1.19.3 查出来的）。
 */
private val V3 = listOf(
    "CREATE INDEX IF NOT EXISTS messages_event ON messages (event_id, id)",
    "CREATE INDEX IF NOT EXISTS action_history_event ON action_history (event_id, id)",
)

/** 全部迁移，按版本从小到大。只能在末尾追加，不能修改已经发布的迁移。 */
val MIGRATIONS: List<Migration> = listOf(
    Migration(1, "第一版：事件、消息、动作、记忆、事项、状态", V1),
    Migration(2, "情绪记录", V2),
    Migration(3, "按事件取消息和动作的索引", V3),
)

fun latestVersion(migrations: List<Migration> = MIGRATIONS): Int = migrations.lastOrNull()?.version ?: 0

class MemoryDatabase(
    /** 放数据库文件的文件夹（应用自己的私有目录里） */
    val dir: File,
    private val driver: SqlDriver,
    private val log: Logger,
    private val migrations: List<Migration> = MIGRATIONS,
    filename: String = FILENAME,
    private val wallClockMs: () -> Long = System::currentTimeMillis,
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    val file = File(dir, filename)
    val backupDir = File(dir, BACKUP_DIR)

    private var conn: SqlDb? = null
    private var depth = 0

    /** 打开时发生、需要告诉用户的事（没有时为空） */
    var problem: String = ""
        private set

    val isOpen: Boolean get() = conn != null

    /** 现在的连接。备份、恢复之后连接会换成新的，所以每次用都从这里拿，不要自己存着。 */
    val db: SqlDb get() = conn ?: throw SqlError("记忆数据库没有打开")

    // ---- 打开 ----

    /** 打开数据库，必要时迁移。损坏时隔离并恢复。版本太新时抛 [DatabaseError]。 */
    fun open() {
        close()
        if (!dir.isDirectory && !dir.mkdirs()) throw SqlError("建不了放记忆的文件夹")
        problem = ""
        val existed = file.exists()
        var opened = if (existed) tryConnect() else null
        if (existed && opened == null) opened = recoverFromCorruption()
        conn = opened ?: connect(file)
        try {
            migrate()
        } catch (error: Exception) {
            close()
            throw error
        }
    }

    fun close() {
        val current = conn ?: return
        conn = null
        depth = 0
        try {
            current.close()
        } catch (error: Exception) {
            log.warning("关闭记忆数据库时出错：${error.message}")
        }
    }

    private fun connect(path: File): SqlDb {
        val opened = driver.open(path)
        try {
            opened.execute("PRAGMA foreign_keys = ON")
        } catch (error: Exception) {
            opened.close()
            throw error
        }
        return opened
    }

    /** 打开已有的文件并检查完整性。文件损坏时返回 null。 */
    private fun tryConnect(path: File = file): SqlDb? {
        var opened: SqlDb? = null
        try {
            opened = connect(path)
            val result = opened.query("PRAGMA quick_check").firstOrNull()?.values?.firstOrNull()
            if (result != "ok") throw SqlError("完整性检查没有通过")
            opened.query("SELECT count(*) FROM sqlite_master")
            return opened
        } catch (error: SqlError) {
            log.error("记忆数据库 ${path.name} 已损坏：${error.message}")
            try {
                opened?.close()
            } catch (_: Exception) {
            }
            return null
        }
    }

    /** 把损坏的文件改名保留，再从最近一次可用的备份恢复。没有可用备份时返回 null（之后新建）。 */
    private fun recoverFromCorruption(): SqlDb? {
        val quarantine = File(dir, "memory.corrupt-${timestamp()}.sqlite3")
        if (!file.renameTo(quarantine)) throw SqlError("记忆数据库损坏了，而且没法把它改名保留下来")
        for (extra in SIDE_FILES) {
            val leftover = File(file.path + extra)
            if (leftover.exists()) leftover.renameTo(File(quarantine.path + extra))
        }
        for (backup in listBackups()) {
            try {
                copy(backup, file)
            } catch (error: IOException) {
                log.error("无法从备份 ${backup.name} 恢复：${error.message}")
                continue
            }
            val opened = tryConnect()
            if (opened != null) {
                problem = "记忆数据库损坏了。损坏的文件已改名保留为 ${quarantine.name}，" +
                    "已经从备份 ${backup.name} 恢复。备份之后的记忆没有了。"
                log.warning(problem)
                return opened
            }
            removeWithSides(file)
        }
        problem = "记忆数据库损坏了，也没有可用的备份。损坏的文件已改名保留为 ${quarantine.name}，这一次从空的记忆开始。"
        log.warning(problem)
        return null
    }

    // ---- 事务 ----

    /** 中间出错时全部撤销。可以嵌套（内层不另开事务）。 */
    fun <T> transaction(block: () -> T): T {
        val current = db
        if (depth > 0) {
            depth++
            try {
                return block()
            } finally {
                depth--
            }
        }
        current.begin()
        depth = 1
        try {
            val value = block()
            depth = 0
            current.commit()
            return value
        } catch (error: Throwable) {
            depth = 0
            try {
                current.rollback()
            } catch (_: Exception) {
            }
            throw error
        }
    }

    // ---- 版本迁移 ----

    fun version(): Int = versionOf(db)

    private fun versionOf(source: SqlDb): Int {
        val table = source.query("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'")
        if (table.isEmpty()) return 0
        return source.scalarLong("SELECT max(version) FROM schema_version").toInt()
    }

    private fun migrate() {
        val current = version()
        val target = latestVersion(migrations)
        if (current > target) {
            throw DatabaseError(
                "记忆数据库的版本（$current）比这个程序认识的（$target）还新。" +
                    "可能用更新版本的程序打开过。为了不把数据写坏，这一次不使用它。"
            )
        }
        val pending = migrations.filter { it.version > current }
        if (pending.isEmpty()) return
        if (current > 0) {
            val backup = backup("before-v${pending.last().version}")
            log.info("升级记忆数据库之前做了备份：${backup.name}")
        }
        try {
            transaction {
                db.execute(
                    "CREATE TABLE IF NOT EXISTS schema_version " +
                        "(version INTEGER PRIMARY KEY, applied_at REAL NOT NULL, description TEXT NOT NULL)"
                )
                for (migration in pending) {
                    for (statement in migration.statements) db.execute(statement.trimIndent().trim())
                    db.insert(
                        "INSERT INTO schema_version (version, applied_at, description) VALUES (?, ?, ?)",
                        migration.version.toLong(), wallClockMs() / 1000.0, migration.description,
                    )
                }
            }
        } catch (error: Exception) {
            log.error("记忆数据库升级失败，保持原样", error)
            throw error
        }
        log.info("记忆数据库：版本 $current → $target")
    }

    // ---- 备份与恢复 ----

    /** 全部备份，最新的在前。 */
    fun listBackups(): List<File> {
        val files = backupDir.listFiles { item ->
            item.isFile && item.name.startsWith(BACKUP_PREFIX) && item.name.endsWith(".sqlite3")
        } ?: return emptyList()
        return files.sortedWith(compareByDescending<File> { it.lastModified() }.thenByDescending { it.name })
    }

    /**
     * 做一份完整的副本，放进备份文件夹。[reason] 只是文件名的一部分。
     *
     * 做法：先把连接关掉（这时文件是完整、静止的），整个文件拷一份，再重新打开。
     */
    fun backup(reason: String = "auto"): File {
        if (!backupDir.isDirectory && !backupDir.mkdirs()) throw SqlError("建不了放备份的文件夹")
        val stamp = timestamp()
        var target = File(backupDir, "$BACKUP_PREFIX$stamp-$reason.sqlite3")
        var counter = 1
        while (target.exists()) {
            counter++
            target = File(backupDir, "$BACKUP_PREFIX$stamp-$counter-$reason.sqlite3")
        }
        copyOut(target)
        if (reason == "auto") pruneAutoBackups()
        return target
    }

    /** 离上一份自动备份够久了（或者还没有）就备一份。返回备份的文件；这次没备时返回 null。 */
    fun autoBackupIfDue(everyMs: Long = AUTO_BACKUP_EVERY_MS): File? {
        val latest = listBackups().firstOrNull { it.name.endsWith("-auto.sqlite3") }
        if (latest != null && wallClockMs() - latest.lastModified() < everyMs) return null
        return backup("auto")
    }

    /** 把现在的数据库完整地拷到 [target]（给「备份到文件」用，不进备份文件夹）。 */
    fun copyOut(target: File) {
        if (depth > 0) throw SqlError("正在写数据库，现在不能备份")
        val wasOpen = conn != null
        close()
        try {
            copy(file, target)
        } catch (error: IOException) {
            throw SqlError("拷贝数据库文件时出错：${error.message}", error)
        } finally {
            if (wasOpen) conn = connect(file)
        }
    }

    private fun pruneAutoBackups() {
        val autos = listBackups().filter { it.name.endsWith("-auto.sqlite3") }
        for (old in autos.drop(KEEP_AUTO_BACKUPS)) {
            if (!old.delete()) log.warning("无法删除旧的自动备份 ${old.name}")
        }
    }

    /** 检查一个文件能不能用来恢复。不能时抛 [DatabaseError]，说明原因。 */
    fun checkBackup(backup: File) {
        val source = try {
            driver.open(backup)
        } catch (error: SqlError) {
            throw DatabaseError("${backup.name} 无法读取：它不是记忆数据库的备份")
        }
        try {
            val check = source.query("PRAGMA quick_check").firstOrNull()?.values?.firstOrNull()
            if (check != "ok") throw DatabaseError("${backup.name} 已损坏，不能用来恢复")
            val version = versionOf(source)
            if (version == 0) throw DatabaseError("${backup.name} 不是记忆数据库的备份")
            if (version > latestVersion(migrations)) {
                throw DatabaseError("${backup.name} 的版本（$version）比这个程序认识的还新，不能用来恢复")
            }
            val flavor = source.query("SELECT value FROM agent_state WHERE key = 'schema_flavor'").firstOrNull()?.string("value")
            if (flavor != "\"android\"") {
                throw DatabaseError("${backup.name} 不是手机版的记忆备份（电脑版的记忆现在还带不过来）")
            }
        } catch (error: SqlError) {
            throw DatabaseError("${backup.name} 无法读取：它不是记忆数据库的备份")
        } finally {
            try {
                source.close()
            } catch (_: Exception) {
            }
        }
    }

    /** 用一份备份替换当前的数据库。替换之前先把当前的数据库也备份一份，返回那份备份。 */
    fun restore(backup: File): File {
        checkBackup(backup)
        // 检查的时候打开过它：可能留下了日志文件，不能一起拷过来
        for (extra in SIDE_FILES) File(backup.path + extra).delete()
        val safety = backup("before-restore")
        close()
        val staged = File(dir, "${file.name}.restoring")
        try {
            copy(backup, staged)
            removeWithSides(file)
            if (!staged.renameTo(file)) throw IOException("换不了数据库文件")
        } catch (error: IOException) {
            staged.delete()
            // 没换成：把刚才备份的那一份放回去
            if (!file.exists()) copy(safety, file)
            conn = connect(file)
            throw SqlError("恢复时出错，记忆保持原样：${error.message}", error)
        }
        conn = connect(file)
        migrate()
        log.info("记忆数据库已从 ${backup.name} 恢复（恢复之前的数据备份为 ${safety.name}）")
        return safety
    }

    /** 从空的记忆重新开始。原来的数据库挪进备份文件夹（不删），返回它。 */
    fun clear(): File {
        val kept = backup("before-clear")
        close()
        removeWithSides(file)
        conn = connect(file)
        migrate()
        log.info("记忆已清空（清空之前的数据备份为 ${kept.name}）")
        return kept
    }

    // ---- 小工具 ----

    private fun timestamp(): String = STAMP.format(Instant.ofEpochMilli(wallClockMs()).atZone(zone()))

    private fun copy(from: File, to: File) {
        val temp = File(to.path + ".tmp")
        from.inputStream().use { input -> temp.outputStream().use { output -> input.copyTo(output) } }
        if (to.exists() && !to.delete()) {
            temp.delete()
            throw IOException("换不掉 ${to.name}")
        }
        if (!temp.renameTo(to)) {
            temp.delete()
            throw IOException("写不了 ${to.name}")
        }
        to.setLastModified(wallClockMs())
    }

    private fun removeWithSides(target: File) {
        target.delete()
        for (extra in SIDE_FILES) File(target.path + extra).delete()
    }

    private companion object {
        val STAMP: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss")

        /** SQLite 可能留在数据库文件旁边的日志文件。换掉数据库文件时必须一起拿走，不然会被当成没写完的改动 */
        val SIDE_FILES = listOf("-journal", "-wal", "-shm")
    }
}
