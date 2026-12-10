package ati.core.memory

import ati.core.agent.ModelDecision
import ati.core.agent.Turn
import ati.core.actions.ActionResult
import ati.core.actions.Codes
import ati.core.actions.Status
import ati.core.log.Logs
import ati.core.log.Record
import ati.core.log.Sink
import java.io.File
import java.nio.file.Files
import java.sql.Connection
import java.sql.DriverManager
import java.sql.PreparedStatement
import java.sql.SQLException
import java.time.ZoneId

/*
 * 测试用的 SQLite：电脑上没有安卓自带的那一个，用一个测试专用的库（sqlite-jdbc）来跑同一份 SQL。
 * 它只在自动测试里用，不进安装包。
 */

class JdbcDb(file: File) : SqlDb {
    private val connection: Connection = try {
        DriverManager.getConnection("jdbc:sqlite:${file.path}")
    } catch (error: SQLException) {
        throw SqlError(error.message ?: "打不开", error)
    }

    private fun <T> guarded(block: () -> T): T =
        try {
            block()
        } catch (error: SQLException) {
            throw SqlError(error.message ?: "数据库出错", error)
        }

    private fun prepare(sql: String, args: Array<out Any?>): PreparedStatement {
        val statement = connection.prepareStatement(sql)
        for ((index, value) in args.withIndex()) {
            when (value) {
                null -> statement.setNull(index + 1, java.sql.Types.NULL)
                is Long -> statement.setLong(index + 1, value)
                is Int -> statement.setLong(index + 1, value.toLong())
                is Double -> statement.setDouble(index + 1, value)
                is String -> statement.setString(index + 1, value)
                else -> throw SqlError("不认识的参数类型：${value::class.simpleName}")
            }
        }
        return statement
    }

    override fun execute(sql: String, vararg args: Any?) = guarded {
        prepare(sql, args).use { it.execute() }
        Unit
    }

    override fun insert(sql: String, vararg args: Any?): Long = guarded {
        prepare(sql, args).use { it.executeUpdate() }
        connection.createStatement().use { statement ->
            statement.executeQuery("SELECT last_insert_rowid()").use { rows ->
                rows.next()
                rows.getLong(1)
            }
        }
    }

    override fun update(sql: String, vararg args: Any?): Int = guarded { prepare(sql, args).use { it.executeUpdate() } }

    override fun query(sql: String, vararg args: Any?): List<Row> = guarded {
        prepare(sql, args).use { statement ->
            statement.executeQuery().use { rows ->
                val meta = rows.metaData
                val result = ArrayList<Row>()
                while (rows.next()) {
                    val row = LinkedHashMap<String, Any?>()
                    for (column in 1..meta.columnCount) {
                        row[meta.getColumnLabel(column)] = when (val value = rows.getObject(column)) {
                            null -> null
                            is Double -> value
                            is Float -> value.toDouble()
                            is Number -> value.toLong()
                            is String -> value
                            else -> value.toString()
                        }
                    }
                    result.add(row)
                }
                result
            }
        }
    }

    override fun begin() = execute("BEGIN")

    override fun commit() = execute("COMMIT")

    override fun rollback() = execute("ROLLBACK")

    override fun close() = guarded { connection.close() }
}

val JDBC_DRIVER = SqlDriver { file -> JdbcDb(file) }

val SHANGHAI: ZoneId = ZoneId.of("Asia/Shanghai")

/** 2026-12-08 20:15:30（北京时间），秒 */
const val START_SECONDS = 1_796_732_130.0

/** 一整套：临时文件夹里的记忆库、手动拨的钟、记下来的日志。 */
class MemoryRig(dir: File? = null, migrations: List<Migration> = MIGRATIONS) {
    val dir: File = dir ?: Files.createTempDirectory("ati-memory-test").toFile()
    var now = START_SECONDS

    /** 想让钟跟着别的东西走（比如假主线程）时设它 */
    var clock: (() -> Double)? = null

    private fun time(): Double = clock?.invoke() ?: now

    val records = mutableListOf<Record>()
    val logs = Logs().apply { addSink(Sink { records.add(it) }) }
    val database = MemoryDatabase(
        this.dir, JDBC_DRIVER, logs.logger("ati.memory"), migrations,
        wallClockMs = { (time() * 1000).toLong() }, zone = { SHANGHAI },
    )
    val store by lazy { MemoryStore(database, nowSeconds = { time() }, zone = { SHANGHAI }) }

    var current: Turn? = null
    val service by lazy {
        MemoryService(store, logs.logger("ati.memory"), currentTurn = { current }, nowSeconds = { time() }, zone = { SHANGHAI })
    }
    private var number = 0

    /** 日志里所有的字（用来查有没有把不该记的东西记进去）。 */
    val logText: String get() = records.joinToString("\n") { it.message + (it.error?.stackTraceToString() ?: "") }

    fun days(count: Double) {
        now += count * DAY_SECONDS
    }

    /** 新的一轮（还没结束）。 */
    fun turn(event: String = ati.core.agent.EVENT_USER_MESSAGE, vararg texts: String, details: List<String> = emptyList()): Turn {
        val turn = Turn(++number, event, texts.toList(), details, (time() * 1000).toLong())
        current = turn
        return turn
    }

    /** 这一轮她做了这些动作（都成功），然后结束并存档。 */
    fun finish(turn: Turn, vararg actions: Pair<String, Map<String, Any?>>, results: List<ActionResult>? = null): Long? {
        turn.decision = ModelDecision(actions.map { (name, params) -> linkedMapOf("action" to name, "params" to params) }, null)
        turn.results = results ?: actions.mapIndexed { index, (name, _) -> ActionResult(1, index, name, Status.OK, Codes.OK) }
        turn.finished = true
        val id = service.recordTurn(turn)
        if (current === turn) current = null
        return id
    }

    /** 用户说一句、她回一句，存档。返回事件编号。 */
    fun exchange(user: String, reply: String): Long {
        val turn = turn(ati.core.agent.EVENT_USER_MESSAGE, user)
        return finish(turn, "type_text" to mapOf("text" to reply))!!
    }

    fun close() {
        database.close()
        dir.deleteRecursively()
    }
}
