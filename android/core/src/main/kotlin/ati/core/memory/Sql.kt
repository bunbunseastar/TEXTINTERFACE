package ati.core.memory

import java.io.File

/*
 * 记忆库用的 SQLite，只留下最少的几样操作。
 *
 * `core` 不碰安卓的东西，所以这里只有接口：手机上由安卓自带的 SQLite 来做（app 里的 AndroidSql），
 * 电脑上跑自动测试时由一个测试专用的 SQLite 库来做。两边跑的是同一份 SQL。
 *
 * 写 SQL 时要守的规矩（手机最老要支持到安卓 8.0，它带的 SQLite 是 3.18）：
 * 不用 UPSERT（ON CONFLICT DO UPDATE）、不用 RETURNING、不用窗口函数、不用 FTS5、不用 JSON 函数、
 * 不用 VACUUM INTO；一次只执行一条语句。
 */

/** 数据库这一层出的错（文件坏了、语句不对、磁盘满了……）。 */
class SqlError(message: String, cause: Throwable? = null) : Exception(message, cause)

/** 查出来的一行：列名 → 值。值只有四种：Long、Double、String、null。 */
typealias Row = Map<String, Any?>

interface SqlDb {
    /** 执行一条不返回行的语句（建表、PRAGMA 设置……）。 */
    fun execute(sql: String, vararg args: Any?)

    /** 执行一条 INSERT，返回新行的编号。 */
    fun insert(sql: String, vararg args: Any?): Long

    /** 执行一条 UPDATE 或 DELETE，返回改动了几行。 */
    fun update(sql: String, vararg args: Any?): Int

    /** 查询。 */
    fun query(sql: String, vararg args: Any?): List<Row>

    fun begin()

    fun commit()

    fun rollback()

    fun close()
}

/** 怎么打开一个数据库文件（没有就新建）。打不开、文件不是数据库时抛 [SqlError]。 */
fun interface SqlDriver {
    fun open(file: File): SqlDb
}

// ---- 从一行里取值 ----

fun Row.long(name: String): Long = (this[name] as Number).toLong()

fun Row.longOrNull(name: String): Long? = (this[name] as? Number)?.toLong()

fun Row.int(name: String): Int = (this[name] as Number).toInt()

fun Row.double(name: String): Double = (this[name] as Number).toDouble()

fun Row.doubleOrNull(name: String): Double? = (this[name] as? Number)?.toDouble()

fun Row.string(name: String): String = this[name] as? String ?: ""

/** 查询结果只有一个数的时候用。 */
fun SqlDb.scalarLong(sql: String, vararg args: Any?): Long =
    (query(sql, *args).firstOrNull()?.values?.firstOrNull() as? Number)?.toLong() ?: 0L
