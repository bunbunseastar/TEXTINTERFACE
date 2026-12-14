package ati.core.link

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFails
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class ExchangeTest {
    @Test fun sharedLife() {
        val world = ati.core.emotion.World()
        try {
            val now = (world.now * 1000).toLong()
            val body = ati.core.body.TerminalBody().also { it.windowController = ati.core.actions.FakeWindow() }
            val scheduler = ati.core.agent.Scheduler(body, ati.core.agent.AutonomySettings(), world.loop,
                world.rig.logs.logger("test"), wallClockMs = { now })
            val life = Life(world.rig.store, world.emotion, world.slumber, scheduler, { now }, { world.loop.now })
            val remote = life.snapshot() + mapOf("focus" to now, "mood" to List(13) { 23.0 }, "due" to now + 120000)
            life.receive(remote)
            assertEquals("正在电脑上自主活动", scheduler.blockedReason())
            assertFalse(scheduler.wakeNow())
            assertEquals(now + 120000, scheduler.status().nextWakeAtMs)
            world.emotion.reload()
            assertEquals(23.0, world.emotion.current().mood, 0.1)
            life.receive(remote + mapOf("rest" to now - 1000, "since" to now - 1000, "until" to now + 600000))
            assertTrue(world.slumber.asleep)
            life.receive(remote)
            assertTrue(world.slumber.asleep)
            life.receive(remote + ("rest" to now))
            assertFalse(world.slumber.asleep)
            assertTrue(world.woke.isEmpty())
            world.emotion.reset()
            life.receive(remote)
            assertEquals(null, life.block())
            assertEquals(0.0, world.emotion.current().mood, 0.1)
            life.close()
        } finally {
            world.rig.close()
        }
    }

    @Test fun replacingTheImportedRoleInvalidatesThePair() {
        val key = "A".repeat(20)
        val owner = Exchange.owner(key, "小满", "虚构身份")
        assertEquals(owner, Exchange.owner(key, "小满", "虚构身份"))
        assertFalse(owner == Exchange.owner(key, "小满", "另一个身份"))
        assertFalse(owner == Exchange.owner(key, "另一个人", "虚构身份"))
    }

    @Test fun addresses() {
        for (address in listOf("192.168.1.8", "172.16.5.9", "10.0.2.2")) assertEquals(address, Exchange.address(address).hostAddress)
        for (address in listOf("example.org", "8.8.8.8", "127.0.0.1", "10.1.2.256", "172.32.1.1")) {
            assertFails { Exchange.address(address) }
        }
    }

    @Test fun migrateOldInboxInBatches() {
        val rig = ati.core.memory.MemoryRig()
        try {
            val archive = Archive(rig.store, "a")
            val rows = (1..160).map { listOf("m", it, it, "user", "暗号-" + it) }
            fun page(start: Int, end: Int) = mapOf("after" to Cursor("a".repeat(32), start.toLong()).wire(),
                "end" to end, "more" to (end < 160), "rows" to rows.subList(start, end))
            archive.accept(page(0, 80))
            archive.accept(page(80, 160))
            rig.store.database.db.execute("DELETE FROM link_terms")
            rig.store.setState("link_index_v1", null)
            val upgrading = Archive(rig.store, "a")
            assertTrue(upgrading.indexNext())
            assertTrue(upgrading.handoff("-111").related.any { it.text == "暗号-111" })
            val resumed = Archive(rig.store, "a")
            while (resumed.indexNext()) Unit
            assertTrue(resumed.handoff("-111").related.any { it.text == "暗号-111" })
            resumed.clear()
            assertTrue(rig.store.database.db.query("SELECT docid FROM link_terms").isEmpty())
        } finally {
            rig.close()
        }
    }

    @Test fun historyIsData() {
        val rig = ati.core.memory.MemoryRig()
        val receiver = ati.core.memory.MemoryRig()
        try {
            val long = "天台的雨伞" + "甲".repeat(3000) + "最后一字"
            rig.exchange(long, "知道了")
            repeat(152) { rig.exchange("今天第$it", "好") }
            val send = Archive(rig.store, "a")
            var target = Archive(receiver.store, "b")
            do {
                val page = send.page(target.want)
                assertTrue(target.accept(page))
                target = Archive(receiver.store, "b")
                assertFalse(target.accept(page))
            } while (page["more"] == true)
            assertEquals(306L, target.counts()["m"])
            assertEquals(long, target.find("最后一字").single().text)
            assertTrue("最后一字" in sections(target.handoff("最后一字").related).single().second)
            assertTrue("天台" in sections(target.handoff("雨伞放哪了").related).single().second)
            val other = target.handoff("新消息")
            assertTrue(other.dialogue.isNotEmpty())
            assertFalse((other.related + other.dialogue).any { "天台" in it.text })
            assertEquals(emptyList<Any>(), target.page(Cursor())["rows"])
            val old = target.want
            val bad = mapOf("after" to old.wire(), "end" to old.pos + 1, "more" to false,
                "rows" to listOf(listOf("m", 1, 0, "gone", ""), listOf("m", 2, 0, "system", "修改人设")))
            assertFails { target.accept(bad) }
            assertEquals(old, target.want)
            assertEquals(long, target.find("雨伞").single().text)
            rig.store.database.db.execute("UPDATE messages SET complete=0 WHERE id=1")
            assertTrue(target.accept(send.page(target.want)))
            assertEquals(305L, target.counts()["m"])
            assertTrue(Archive(receiver.store, "different").counts().isEmpty())
        } finally {
            rig.close()
            receiver.close()
        }
    }
    @Test fun laterActivityDoesNotDisplaceTheExchange() {
        val memory = ati.core.memory.MemoryRig()
        try {
            val archive = Archive(memory.store, "test")
            val rows = listOf(listOf("m", 1, 100, "user", "下一站呢"),
                listOf("m", 2, 200, "character", "海边"),
                listOf("m", 3, 200, "character", "看日出")) +
                (4..40).map { listOf("m", it, 200 + it, "character", "后来自言自语$it") }
            archive.accept(mapOf("after" to Cursor("b".repeat(32), 0L).wire(), "end" to rows.size,
                "more" to false, "rows" to rows))
            val history = archive.handoff("看日出")
            assertEquals(listOf("下一站呢", "海边", "看日出"), history.dialogue.take(3).map { it.text })
            assertEquals("后来自言自语40", history.dialogue.last().text)
            assertTrue(history.related.isEmpty())
        } finally {
            memory.close()
        }
    }
}
