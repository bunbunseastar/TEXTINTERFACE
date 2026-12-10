package ati.core.memory

import java.io.File
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class DatabaseTest {
    private val rigs = ArrayList<MemoryRig>()

    private fun rig(dir: File? = null, migrations: List<Migration> = MIGRATIONS) = MemoryRig(dir, migrations).also { rigs.add(it) }

    @AfterTest
    fun cleanUp() {
        for (rig in rigs) rig.close()
    }

    private fun MemoryRig.tables(): Set<String> =
        database.db.query("SELECT name FROM sqlite_master WHERE type = 'table'").map { it.string("name") }.toSet()

    @Test
    fun `第一次打开 建好所有的表 版本是最新的 记着这是手机版的库`() {
        val rig = rig()
        rig.database.open()
        assertTrue(rig.database.file.isFile)
        assertEquals(latestVersion(), rig.database.version())
        assertEquals("", rig.database.problem)
        val expected = setOf(
            "events", "messages", "action_history", "memories", "memory_conflicts", "memory_links",
            "pending_tasks", "agent_state", "sessions", "schema_version", "emotion_log",
        )
        assertTrue(rig.tables().containsAll(expected), (expected - rig.tables()).toString())
        assertEquals("android", rig.store.getState("schema_flavor"))
    }

    @Test
    fun `关了再开 里面的东西还在 不重复升级`() {
        val rig = rig()
        rig.exchange("我叫阿青", "记住了。")
        rig.database.close()

        val again = rig(rig.dir)
        again.database.open()
        assertEquals(2L, again.database.db.scalarLong("SELECT count(*) FROM messages"))
        assertEquals(MIGRATIONS.size.toLong(), again.database.db.scalarLong("SELECT count(*) FROM schema_version"))
        assertTrue(again.database.listBackups().isEmpty(), "没有升级就不该多出备份")
    }

    @Test
    fun `库的版本比程序认识的新 就不碰它`() {
        val rig = rig()
        rig.database.open()
        rig.database.db.insert("INSERT INTO schema_version (version, applied_at, description) VALUES (99, 0, '以后的版本')")
        rig.database.close()
        val before = rig.database.file.readBytes()

        val again = rig(rig.dir)
        val error = assertFailsWith<DatabaseError> { again.database.open() }
        assertTrue("比这个程序认识的" in error.message!!)
        assertFalse(again.database.isOpen)
        assertTrue(before.contentEquals(rig.database.file.readBytes()), "文件一个字节都不能变")
    }

    @Test
    fun `第 2 版的库升到第 3 版 先备份 按事件取消息和动作走索引 数据都在`() {
        val old = rig(migrations = MIGRATIONS.take(2)) // 0.7.0 的库
        old.exchange("在吗", "在。")
        old.database.close()

        val rig = rig(old.dir)
        rig.database.open()
        assertEquals(3, rig.database.version())
        assertTrue(rig.database.listBackups().any { "before-v3" in it.name })
        val indexes = rig.database.db.query("SELECT name FROM sqlite_master WHERE type = 'index'").map { it.string("name") }
        assertTrue("messages_event" in indexes && "action_history_event" in indexes, indexes.toString())
        for ((table, index) in listOf("messages" to "messages_event", "action_history" to "action_history_event")) {
            val plan = rig.database.db.query("EXPLAIN QUERY PLAN SELECT * FROM $table WHERE event_id = ? ORDER BY id", 1L)
            assertTrue(plan.any { index in it.values.joinToString() }, "$table 没有走索引：$plan")
        }
        assertEquals(2L, rig.database.db.scalarLong("SELECT count(*) FROM messages"))
        assertEquals(2, rig.store.eventsAfter(0, 100).sumOf { it.messages.size })
    }

    @Test
    fun `以后升级表结构 先备份再升级 升到一半出错就保持原样`() {
        val rig = rig()
        rig.exchange("在吗", "在。")
        rig.database.close()

        val next = latestVersion() + 1
        val broken = MIGRATIONS + Migration(next, "坏的", listOf("ALTER TABLE memories ADD COLUMN extra TEXT", "这不是一条 SQL"))
        val failed = rig(rig.dir, broken)
        assertFailsWith<SqlError> { failed.database.open() }
        assertFalse(failed.database.isOpen)

        val good = MIGRATIONS + Migration(next, "加一列", listOf("ALTER TABLE memories ADD COLUMN extra TEXT"))
        val upgraded = rig(rig.dir, good)
        upgraded.database.open()
        assertEquals(next, upgraded.database.version())
        assertTrue(upgraded.database.db.query("SELECT extra FROM memories").isEmpty(), "上一次没升成的那一列不该留下，这一次才加上")
        assertEquals(2L, upgraded.database.db.scalarLong("SELECT count(*) FROM messages"))
        assertTrue(upgraded.database.listBackups().any { "before-v$next" in it.name })
    }

    @Test
    fun `事务里出错 全部撤销`() {
        val rig = rig()
        rig.database.open()
        assertFailsWith<IllegalStateException> {
            rig.database.transaction {
                rig.database.db.insert("INSERT INTO sessions (started_at) VALUES (1)")
                rig.database.transaction { rig.database.db.insert("INSERT INTO sessions (started_at) VALUES (2)") }
                error("中途出错")
            }
        }
        assertEquals(0L, rig.database.db.scalarLong("SELECT count(*) FROM sessions"))
        rig.database.transaction { rig.database.db.insert("INSERT INTO sessions (started_at) VALUES (3)") }
        assertEquals(1L, rig.database.db.scalarLong("SELECT count(*) FROM sessions"))
    }

    // ---- 损坏 ----

    @Test
    fun `文件坏了又没有备份 坏文件改名留着 从空的开始 并且告诉用户`() {
        val rig = rig()
        rig.database.open()
        rig.database.close()
        rig.database.file.writeText("这不是数据库".repeat(200))

        val again = rig(rig.dir)
        again.database.open()
        assertTrue(again.database.isOpen)
        assertTrue("没有可用的备份" in again.database.problem)
        val kept = rig.dir.listFiles()!!.filter { it.name.startsWith("memory.corrupt-") }
        assertEquals(1, kept.size, "坏文件不能删")
        assertTrue(kept.single().readText().startsWith("这不是数据库"))
        assertEquals(0L, again.database.db.scalarLong("SELECT count(*) FROM messages"))
    }

    @Test
    fun `文件坏了但有备份 从最近的备份接上`() {
        val rig = rig()
        rig.exchange("我养了一只猫", "它叫什么？")
        rig.database.backup("auto")
        rig.now += 60
        rig.exchange("叫年糕", "好名字。")
        rig.database.close()
        rig.database.file.writeBytes(ByteArray(4096) { 7 })

        val again = rig(rig.dir)
        again.database.open()
        assertTrue("已经从备份" in again.database.problem)
        assertEquals(2L, again.database.db.scalarLong("SELECT count(*) FROM messages"), "备份之后说的那两句没有了")
        assertEquals(1, rig.dir.listFiles()!!.count { it.name.startsWith("memory.corrupt-") })
    }

    // ---- 备份和恢复 ----

    @Test
    fun `备份以后接着用 恢复回到备份那时候 恢复之前的也留一份`() {
        val rig = rig()
        rig.exchange("第一句", "嗯。")
        val backup = rig.database.backup("manual")
        assertTrue(backup.isFile && backup.parentFile == rig.database.backupDir)
        rig.now += 60
        rig.exchange("第二句", "嗯嗯。")
        assertEquals(4L, rig.database.db.scalarLong("SELECT count(*) FROM messages"), "备份之后库还能接着用")

        val safety = rig.database.restore(backup)
        assertEquals(2L, rig.database.db.scalarLong("SELECT count(*) FROM messages"))
        assertTrue("before-restore" in safety.name)

        // 反悔：从刚才那份「恢复之前」的再恢复回去
        rig.now += 60
        rig.database.restore(safety)
        assertEquals(4L, rig.database.db.scalarLong("SELECT count(*) FROM messages"))
    }

    @Test
    fun `备份到外面的文件 再从那个文件恢复`() {
        val rig = rig()
        rig.exchange("记得带伞", "好。")
        val outside = File(rig.dir, "给用户的备份.sqlite3")
        rig.database.copyOut(outside)
        assertTrue(rig.database.isOpen)
        rig.database.clear()
        assertEquals(0L, rig.database.db.scalarLong("SELECT count(*) FROM messages"))

        rig.now += 60
        rig.database.checkBackup(outside)
        rig.database.restore(outside)
        assertEquals(2L, rig.database.db.scalarLong("SELECT count(*) FROM messages"))
    }

    @Test
    fun `不是备份的文件 坏的 电脑版的 版本太新的 都不拿来恢复 原来的记忆不动`() {
        val rig = rig()
        rig.exchange("在吗", "在。")

        val garbage = File(rig.dir, "随便一个文件.sqlite3").apply { writeText("哈哈哈".repeat(500)) }
        assertFailsWith<DatabaseError> { rig.database.restore(garbage) }

        val other = rig()
        other.database.open()
        other.database.db.execute("DELETE FROM agent_state WHERE key = 'schema_flavor'")
        other.database.close()
        val error = assertFailsWith<DatabaseError> { rig.database.restore(other.database.file) }
        assertTrue("不是手机版的记忆备份" in error.message!!)

        val newer = rig()
        newer.database.open()
        newer.database.db.insert("INSERT INTO schema_version (version, applied_at, description) VALUES (99, 0, '新')")
        newer.database.close()
        assertFailsWith<DatabaseError> { rig.database.restore(newer.database.file) }

        val empty = rig()
        JDBC_DRIVER.open(File(empty.dir, "empty.sqlite3")).apply { execute("CREATE TABLE t (x)") }.close()
        assertFailsWith<DatabaseError> { rig.database.restore(File(empty.dir, "empty.sqlite3")) }

        assertTrue(rig.database.isOpen)
        assertEquals(2L, rig.database.db.scalarLong("SELECT count(*) FROM messages"))
        assertTrue(rig.database.listBackups().none { "before-restore" in it.name }, "没恢复成就不该留下多余的备份")
    }

    @Test
    fun `清空 从头开始 原来的挪进备份里不删`() {
        val rig = rig()
        rig.exchange("我喜欢下雨天", "我也是。")
        val kept = rig.database.clear()
        assertEquals(0L, rig.database.db.scalarLong("SELECT count(*) FROM events"))
        assertEquals(latestVersion(), rig.database.version())
        assertTrue("before-clear" in kept.name)

        rig.now += 60
        rig.database.restore(kept)
        assertEquals(2L, rig.database.db.scalarLong("SELECT count(*) FROM messages"))
    }

    @Test
    fun `自动备份隔够久才备一份 最多留十份 别的备份不删`() {
        val rig = rig()
        rig.database.open()
        val first = rig.database.autoBackupIfDue()
        assertNotNull(first)
        rig.now += 3600.0 * 19
        assertNull(rig.database.autoBackupIfDue(), "离上一份还不到 20 小时")
        rig.now += 3600.0 * 2
        assertNotNull(rig.database.autoBackupIfDue())

        val manual = rig.database.backup("manual")
        repeat(15) {
            rig.now += 3600.0 * 21
            rig.database.autoBackupIfDue()
        }
        val names = rig.database.listBackups().map { it.name }
        assertEquals(KEEP_AUTO_BACKUPS, names.count { it.endsWith("-auto.sqlite3") })
        assertTrue(manual.name in names)
        assertFalse(first.name in names, "最早的自动备份被换掉了")
        assertEquals(names.sortedDescending(), names, "最新的在前")
    }

    @Test
    fun `同一秒里备份两次 不会互相盖掉`() {
        val rig = rig()
        rig.database.open()
        val a = rig.database.backup("manual")
        val b = rig.database.backup("manual")
        assertTrue(a.isFile && b.isFile && a != b)
    }
}
