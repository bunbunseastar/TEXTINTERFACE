package ati.app

import android.database.Cursor
import android.database.DatabaseErrorHandler
import android.database.SQLException
import android.database.sqlite.SQLiteCursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteProgram
import ati.core.memory.Row
import ati.core.memory.SqlDb
import ati.core.memory.SqlDriver
import ati.core.memory.SqlError
import java.io.File

/*
 * 记忆库在手机上用的 SQLite：安卓系统自带的那一个，不另外带库。
 *
 * 记什么、怎么找都在 core 里（ati.core.memory），这里只是把那边要的几样操作接到安卓的接口上。
 *
 * 几处特意的做法：
 * - 文件坏了的时候，安卓默认的做法是把文件直接删掉。这里换成「什么都不做」：
 *   坏文件由 core 那边改名留下来，再从备份恢复，不能让系统悄悄删了用户的记忆。
 * - 不用「预写日志」那种模式：备份是直接拷文件，文件旁边不能留着没写进去的改动。
 * - 不建安卓自己的那张附带的小表（NO_LOCALIZED_COLLATORS），库里只有我们自己的表。
 * - 出的错一律换成 core 认识的 SqlError。错误说明里只会有 SQL 语句本身，不会有存进去的内容。
 */
internal class AndroidSqlDb(file: File) : SqlDb {

    private val db: SQLiteDatabase = guarded {
        SQLiteDatabase.openDatabase(
            file.path,
            null,
            SQLiteDatabase.CREATE_IF_NECESSARY or SQLiteDatabase.NO_LOCALIZED_COLLATORS,
            KEEP_CORRUPT_FILE,
        ).also { it.disableWriteAheadLogging() }
    }

    private fun <T> guarded(block: () -> T): T =
        try {
            block()
        } catch (error: SQLException) {
            throw SqlError(error.message ?: "数据库出错", error)
        } catch (error: IllegalStateException) {
            // 连接已经关了、游标读不了之类
            throw SqlError(error.message ?: "数据库现在用不了", error)
        }

    private fun bind(program: SQLiteProgram, args: Array<out Any?>) {
        for ((index, value) in args.withIndex()) {
            when (value) {
                null -> program.bindNull(index + 1)
                is Long -> program.bindLong(index + 1, value)
                is Int -> program.bindLong(index + 1, value.toLong())
                is Double -> program.bindDouble(index + 1, value)
                is String -> program.bindString(index + 1, value)
                else -> throw SqlError("不认识的参数类型：${value::class.java.simpleName}")
            }
        }
    }

    override fun execute(sql: String, vararg args: Any?) = guarded {
        if (args.isEmpty()) {
            db.execSQL(sql)
        } else {
            db.compileStatement(sql).use { statement ->
                bind(statement, args)
                statement.execute()
            }
        }
    }

    override fun insert(sql: String, vararg args: Any?): Long = guarded {
        db.compileStatement(sql).use { statement ->
            bind(statement, args)
            statement.executeInsert()
        }
    }

    override fun update(sql: String, vararg args: Any?): Int = guarded {
        db.compileStatement(sql).use { statement ->
            bind(statement, args)
            statement.executeUpdateDelete()
        }
    }

    override fun query(sql: String, vararg args: Any?): List<Row> = guarded {
        // 安卓现成的查询只收文字参数；数字要照数字比，所以自己一个一个绑上去
        val cursor = db.rawQueryWithFactory(
            { _, driver, editTable, query ->
                bind(query, args)
                SQLiteCursor(driver, editTable, query)
            },
            sql, null, "",
        )
        cursor.use { rows ->
            val names = rows.columnNames
            val result = ArrayList<Row>(rows.count)
            while (rows.moveToNext()) {
                val row = LinkedHashMap<String, Any?>(names.size * 2)
                for ((index, name) in names.withIndex()) {
                    row[name] = when (rows.getType(index)) {
                        Cursor.FIELD_TYPE_NULL -> null
                        Cursor.FIELD_TYPE_INTEGER -> rows.getLong(index)
                        Cursor.FIELD_TYPE_FLOAT -> rows.getDouble(index)
                        Cursor.FIELD_TYPE_STRING -> rows.getString(index)
                        else -> null // 我们的表里没有二进制的列
                    }
                }
                result.add(row)
            }
            result
        }
    }

    override fun begin() = guarded { db.beginTransaction() }

    override fun commit() = guarded {
        db.setTransactionSuccessful()
        db.endTransaction()
    }

    override fun rollback() = guarded { db.endTransaction() }

    override fun close() = guarded { db.close() }

    private companion object {
        /** 文件坏了：什么都不做（安卓默认会把文件删掉）。 */
        val KEEP_CORRUPT_FILE = DatabaseErrorHandler { }
    }
}

internal val ANDROID_SQL = SqlDriver { file -> AndroidSqlDb(file) }
