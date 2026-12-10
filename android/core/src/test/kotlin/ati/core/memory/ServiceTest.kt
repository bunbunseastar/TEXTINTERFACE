package ati.core.memory

import ati.core.FakeMain
import ati.core.actions.Codes
import ati.core.actions.DEFAULT_PERMISSIONS
import ati.core.actions.Rig
import ati.core.actions.Status
import ati.core.agent.EVENT_SCHEDULED_WAKE
import ati.core.agent.EVENT_TASK_DUE
import ati.core.agent.EVENT_USER_MESSAGE
import ati.core.agent.Event
import ati.core.agent.describeActions
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ServiceTest {
    private val rig = MemoryRig()
    private val service get() = rig.service
    private val store get() = rig.store

    @AfterTest
    fun cleanUp() = rig.close()

    private fun remember(content: String, category: String = "semantic", kind: String = "observed", due: String? = null, gist: String = "") =
        service.remember(RememberRequest(content, category, kind, gist = gist, due = due))

    // ---- remember ----

    @Test
    fun `她在一轮里记下一件事 来源就是这一轮 这一轮结束时不会再多记一笔事件`() {
        val turn = rig.turn(EVENT_USER_MESSAGE, "我对花生过敏")
        val result = remember("阿青对花生过敏", kind = "user_stated")
        assertEquals("memory", result["saved_as"])
        assertEquals("added", result["outcome"])
        val memory = store.getMemory(result["id"] as Long)!!
        val eventId = rig.finish(turn, "remember" to mapOf("content" to "阿青对花生过敏"), "type_text" to mapOf("text" to "记下了。"))
        assertEquals(memory.long("source_event_id"), eventId)
        assertEquals(1L, store.counts()["events"])
        assertEquals("remember", memory.string("origin"))
    }

    @Test
    fun `没有正在进行的事件就记不了 自己醒来的时候不能记成用户亲口说的`() {
        assertFailsWith<MemoryRejected> { remember("阿青喜欢猫") }
        rig.turn(EVENT_SCHEDULED_WAKE)
        val error = assertFailsWith<MemoryRejected> { remember("阿青说她喜欢猫", kind = "user_stated") }
        assertTrue("回应用户消息" in error.message!!)
        assertEquals("added", remember("阿青好像喜欢猫", kind = "inferred")["outcome"])
    }

    @Test
    fun `记成没做完的事 可以定日子 日子不能是过去的 也不能乱写`() {
        rig.turn(EVENT_USER_MESSAGE, "后天提醒我交报告")
        val result = remember("提醒阿青交报告", category = "task", due = "2026-12-10")
        assertEquals("task", result["saved_as"])
        val task = store.getTask(result["id"] as Long)!!
        assertEquals(store.dayStart(rig.now) + 2 * DAY_SECONDS, task.double("due_at"))
        assertEquals("（定在 12-10）", service.dueText(task))

        assertEquals("added", remember("今天之内回阿青的问题", category = "task", due = "2026-12-08")["outcome"], "今天可以")
        assertTrue("已经过去了" in assertFailsWith<MemoryRejected> { remember("昨天该做的事", category = "task", due = "2026-12-07") }.message!!)
        assertFailsWith<MemoryRejected> { remember("日子写错的事", category = "task", due = "2026-13-45") }
        assertEquals("duplicate", remember("提醒阿青交报告", category = "task")["outcome"])
    }

    @Test
    fun `事项的日子 写成今天 以后 已经过了`() {
        rig.turn(EVENT_USER_MESSAGE, "记一下")
        val id = remember("陪阿青去看牙", category = "task", due = "2026-12-09")["id"] as Long
        assertEquals("（定在 12-09）", service.dueText(store.getTask(id)!!))
        rig.days(1.0)
        assertEquals("（定在今天 12-09）", service.dueText(store.getTask(id)!!))
        rig.days(2.0)
        assertEquals("（定在 12-09，已经过了）", service.dueText(store.getTask(id)!!))
        val plain = remember("找时间聊聊那本书", category = "task")["id"] as Long
        assertEquals("", service.dueText(store.getTask(plain)!!))
    }

    // ---- recall ----

    @Test
    fun `回想 在长期记忆 聊天记录 没做完的事里找`() {
        rig.exchange("我养了一只猫叫年糕", "年糕，好名字。")
        rig.turn(EVENT_USER_MESSAGE, "记住哦")
        remember("阿青养了一只猫，叫年糕", kind = "user_stated")
        remember("给年糕买猫粮", category = "task", due = "2026-12-20")
        remember("阿青对青霉素过敏")
        store.database.db.update("UPDATE memories SET importance = 5 WHERE content LIKE '%青霉素%'")

        val found = service.recall("年糕", 8)
        val memories = found["memories"] as List<*>
        val memory = memories.single() as Map<*, *>
        assertEquals("阿青养了一只猫，叫年糕", memory["content"], "主动回想只要有关的，最重要但无关的不带")
        assertEquals("user_stated", memory["kind"])
        assertEquals(false, memory["blurred"])
        assertEquals("12-08 20:15", memory["date"])
        assertEquals(listOf("年糕，好名字。", "我养了一只猫叫年糕"), (found["messages"] as List<*>).map { (it as Map<*, *>)["text"] }, "最新的在前")
        val task = (found["tasks"] as List<*>).single() as Map<*, *>
        assertEquals("给年糕买猫粮", task["content"])
        assertEquals("12-20", task["due"])

        val nothing = service.recall("火星探测器", 8)
        assertTrue((nothing["memories"] as List<*>).isEmpty() && (nothing["messages"] as List<*>).isEmpty() && (nothing["tasks"] as List<*>).isEmpty())
    }

    @Test
    fun `模糊了的记忆 回想起来只有大意 没写过大意的给原文并且标明记不清`() {
        rig.turn(EVENT_USER_MESSAGE, "说个小时候的事")
        remember("阿青小时候在外婆家的院子里种过一棵石榴树", gist = "阿青小时候种过树")
        remember("阿青小学三年级的同桌叫小林")
        rig.days(90.0)
        rig.turn(EVENT_USER_MESSAGE, "还记得吗")

        val tree = (service.recall("石榴树", 5)["memories"] as List<*>).single() as Map<*, *>
        assertEquals("阿青小时候种过树", tree["content"])
        assertEquals(true, tree["blurred"])

        val sections = service.contextSections("同桌小林", 10).toMap()
        val line = sections.getValue(MEMORIES_TITLE)
        assertTrue("阿青小学三年级的同桌叫小林$BLURRED_MARK" in line, line)
    }

    // ---- 附在事件前面的内容 ----

    @Test
    fun `每次做决定前 附上相关的记忆和没做完的事 写清楚种类 可信度 日期 矛盾`() {
        rig.turn(EVENT_USER_MESSAGE, "聊聊吃的")
        val hotpot = remember("阿青最喜欢吃麻辣火锅", kind = "user_stated")["id"] as Long
        val other = service.remember(RememberRequest("阿青说她其实不太能吃辣的火锅", "semantic", "inferred", confidence = 0.4, conflictsWith = listOf(hotpot), emotion = "surprise", emotionIntensity = 0.6))["id"] as Long
        remember("周末和阿青一起吃火锅", category = "task", due = "2026-12-12")

        val sections = service.contextSections("今晚吃火锅吗", 10)
        assertEquals(listOf(MEMORIES_TITLE, TASKS_TITLE), sections.map { it.first })
        val memories = sections[0].second.lines()
        assertTrue("- #$hotpot（语义记忆·用户明确告知·可信度 0.8·12-08）阿青最喜欢吃麻辣火锅（有争议：和 #$other 矛盾）" in memories, sections[0].second)
        assertTrue(memories.any { it.startsWith("- #$other（语义记忆·角色推测·惊讶·可信度 0.4·12-08）") }, sections[0].second)
        assertEquals("- #1 周末和阿青一起吃火锅（定在 12-12）（12-08 记下）", sections[1].second)

        assertTrue(service.contextSections("", 10).none { it.first == MEMORIES_TITLE }, "没有话题、也没有最重要的记忆时不附")
    }

    @Test
    fun `刚启动的头几轮 附上上一次运行最后说的话 聊开了就不附了`() {
        store.startSession("mock")
        rig.exchange("明天见", "明天见。")
        val cut = rig.turn(EVENT_USER_MESSAGE, "等等")
        rig.finish(cut, "type_text" to mapOf("text" to "我还想说"), results = listOf(ati.core.actions.ActionResult(1, 0, "type_text", Status.CANCELLED, Codes.CANCELLED_BY_PAUSE)))
        store.endSession()

        rig.now += 8 * 3600
        val next = MemoryRig(rig.dir)
        try {
            next.now = rig.now
            next.store.startSession("mock")
            val text = next.service.contextSections("", 0).toMap().getValue(PREVIOUS_TITLE)
            assertEquals(
                """
                开始于 12-08 20:15，结束于 12-08 20:15（8 小时前）。
                那之前最后的交流：
                [12-08 20:15] 用户：明天见
                [12-08 20:15] 你：明天见。
                [12-08 20:15] 用户：等等
                [12-08 20:15] 你：我还想说（没打完就被打断了）
                """.trimIndent(),
                text,
            )
            assertTrue(next.service.contextSections("", PREVIOUS_UNTIL_TURNS - 1).any { it.first == PREVIOUS_TITLE })
            assertTrue(next.service.contextSections("", PREVIOUS_UNTIL_TURNS).none { it.first == PREVIOUS_TITLE })
        } finally {
            next.database.close()
        }
    }

    @Test
    fun `上一次是被系统关掉的 照实说没有正常结束 第一次运行没有上一次`() {
        store.startSession("mock")
        assertTrue(service.contextSections("", 0).isEmpty())
        rig.exchange("在吗", "在。")
        // 没有 endSession：进程直接没了

        val next = MemoryRig(rig.dir)
        try {
            next.store.startSession("mock")
            val text = next.service.contextSections("", 0).toMap().getValue(PREVIOUS_TITLE)
            assertTrue(text.startsWith("开始于 12-08 20:15，没有正常结束（可能是程序被系统从后台关掉了）。"), text)
            assertTrue(RESTORED_NOTE !in text, text)
        } finally {
            next.database.close()
        }
    }

    @Test
    fun `记忆是刚从备份换回来的 照实说 不说成被系统关掉`() {
        store.startSession("mock")
        rig.exchange("在吗", "在。")
        // 备份是她还在的时候做的：备份里这一次运行没有结束
        store.forgetSession()
        store.startSession("mock")
        service.restoredFromBackup = true

        val text = service.contextSections("", 0).toMap().getValue(PREVIOUS_TITLE)
        val lines = text.lines()
        assertEquals("开始于 12-08 20:15，做这份备份的时候还在运行。", lines[0])
        assertEquals(RESTORED_NOTE, lines[1])
        assertEquals("那之前最后的交流：", lines[2])
        assertTrue("没有正常结束" !in text, text)
    }

    @Test
    fun `恢复或者清空以后 提前登记过的事件作废 这一轮照样能存`() {
        val turn = rig.turn(EVENT_USER_MESSAGE, "记一下")
        remember("阿青喜欢下雨天")
        rig.database.clear()
        store.forgetSession()
        service.forgetPendingEvents()
        val id = rig.finish(turn, "type_text" to mapOf("text" to "好。"))
        assertEquals(1L, store.counts()["events"])
        assertEquals(id, store.database.db.scalarLong("SELECT event_id FROM messages LIMIT 1"))
    }

    @Test
    fun `存不进去也不让她停下 日志里只有编号和数目 没有说过的话和记忆的内容`() {
        rig.exchange("我的银行卡密码是 123456", "这个不该告诉我。")
        rig.turn(EVENT_USER_MESSAGE, "记住我爱吃榴莲")
        remember("阿青爱吃榴莲")
        service.recall("榴莲", 5)
        service.contextSections("榴莲", 0)

        val turn = rig.turn(EVENT_USER_MESSAGE, "数据库坏了怎么办")
        rig.database.close()
        assertNull(rig.finish(turn, "type_text" to mapOf("text" to "别担心。")))
        assertTrue(service.contextSections("榴莲", 0).isEmpty())

        val log = rig.logText
        assertTrue("#1" in log)
        for (secret in listOf("123456", "榴莲", "银行卡", "别担心", "数据库坏了怎么办")) assertFalse(secret in log, secret)
    }

    @Test
    fun `现在在聊什么 用户刚说的话 自己醒来时看最近两轮双方说的`() {
        val first = rig.turn(EVENT_USER_MESSAGE, "最近在看一本讲海的书")
        rig.finish(first, "type_text" to mapOf("text" to "讲的是哪片海？"), "move_window" to mapOf("x" to 1, "y" to 2))
        val second = rig.turn(EVENT_USER_MESSAGE, "北冰洋")
        rig.finish(second)
        assertEquals(listOf("讲的是哪片海？"), spokenTexts(first))
        assertTrue(spokenTexts(second).isEmpty())

        val asked = rig.turn(EVENT_USER_MESSAGE, "你怕冷吗", "说实话")
        assertEquals("你怕冷吗\n说实话", topicOf(asked, listOf(first, second)))
        val woke = rig.turn(EVENT_SCHEDULED_WAKE)
        assertEquals("最近在看一本讲海的书\n讲的是哪片海？\n北冰洋", topicOf(woke, listOf(first, second)))
        assertEquals("", topicOf(woke, emptyList()))
    }
}

class MemoryActionsTest {
    private val memory = MemoryRig()
    private var available = true
    private val rig = Rig(table = DEFAULT_PERMISSIONS + MEMORY_PERMISSIONS).also {
        registerMemoryActions(it.registry, { if (available) memory.service else null }) { rememberNaming("阿青", "阿澄") }
    }

    @AfterTest
    fun cleanUp() = memory.close()

    @Test
    fun `三个记忆动作都登记了 默认允许 说明里带着称呼`() {
        assertTrue(rig.registry.names().containsAll(MEMORY_ACTION_NAMES))
        assertEquals(MEMORY_ACTION_NAMES.toSet(), MEMORY_PERMISSIONS.keys)
        assertTrue(MEMORY_PERMISSIONS.values.all { it })
        val text = describeActions(rig.registry, MEMORY_ACTION_NAMES)
        assertTrue("content 从你自己的角度写：你自己写成「阿澄」，用户写成「阿青」。" in text)
        assertTrue("- recall：在长期记忆、过去的交流记录和还没做完的事里查找。" in text)
        assertFalse("日记" in text, "手机上还没有日记，不能说有")
        assertEquals(setOf("recall"), FOLLOW_UP_ACTIONS)
    }

    @Test
    fun `remember 走动作系统 记下来 结果里有编号`() {
        memory.turn(EVENT_USER_MESSAGE, "我怕黑")
        val result = rig.one(
            """{"actions":[{"action":"remember","params":{"content":" 阿青\n怕黑 ","category":"relational","kind":"user_stated",
               "importance":4,"confidence":0.9,"emotion":"害怕","emotion_intensity":0.5,"gist":"阿青怕黑"}}]}"""
        )
        assertEquals(Status.OK, result.status, result.message)
        assertEquals("memory", result.data!!["saved_as"])
        val row = memory.store.getMemory(result.data!!["id"] as Long)!!
        assertEquals("阿青 怕黑", row.string("content"))
        assertEquals("fear", row.string("emotion"))
        assertEquals(4, row.int("importance"))
    }

    @Test
    fun `参数不合规矩的 一条都不记`() {
        memory.turn(EVENT_USER_MESSAGE, "随便说说")
        for (params in listOf(
            """{"content":"阿青喜欢猫"}""",
            """{"content":"阿青喜欢猫","category":"diary"}""",
            """{"content":"猫","category":"semantic"}""",
            """{"content":"阿青喜欢猫","category":"semantic","importance":"5"}""",
            """{"content":"阿青喜欢猫","category":"semantic","importance":9}""",
            """{"content":"阿青喜欢猫","category":"semantic","confidence":2}""",
            """{"content":"阿青喜欢猫","category":"semantic","emotion":"五味杂陈"}""",
            """{"content":"阿青喜欢猫","category":"semantic","replaces":[1.5]}""",
            """{"content":"阿青喜欢猫","category":"semantic","conflicts_with":"3"}""",
            """{"content":"阿青喜欢猫","category":"semantic","replaces":[0]}""",
            """{"content":"提醒阿青","category":"task","due":"明天"}""",
            """{"content":"阿青喜欢猫","category":"semantic","source_event_id":1}""",
        )) {
            val result = rig.one("""{"actions":[{"action":"remember","params":$params}]}""")
            assertEquals(Status.INVALID, result.status, params)
            assertEquals(Codes.INVALID_PARAMS, result.code, params)
        }
        assertEquals(0L, memory.store.counts()["memories"])
        assertEquals(0L, memory.store.counts()["tasks"])
    }

    @Test
    fun `记忆库不收的 如实告诉她为什么`() {
        memory.turn(EVENT_SCHEDULED_WAKE)
        val stated = rig.one("""{"actions":[{"action":"remember","params":{"content":"阿青说她喜欢猫","category":"semantic","kind":"user_stated"}}]}""")
        assertEquals(Status.INVALID, stated.status)
        assertEquals(CODE_MEMORY_REJECTED, stated.code)
        assertTrue("回应用户消息" in stated.message)

        val past = rig.one("""{"actions":[{"action":"remember","params":{"content":"昨天该做的事","category":"task","due":"2020-01-01"}}]}""")
        assertEquals(CODE_MEMORY_REJECTED, past.code)
    }

    @Test
    fun `recall 和 finish_task 走动作系统`() {
        memory.exchange("我养了一只猫叫年糕", "年糕，好名字。")
        memory.turn(EVENT_USER_MESSAGE, "记一下")
        val task = rig.one("""{"actions":[{"action":"remember","params":{"content":"给年糕买猫粮","category":"task","due":"2026-12-20"}}]}""")
        assertEquals("task", task.data!!["saved_as"])

        val found = rig.one("""{"actions":[{"action":"recall","params":{"query":"年糕"}}]}""")
        assertEquals(Status.OK, found.status, found.message)
        assertEquals(2, (found.data!!["messages"] as List<*>).size)
        assertEquals(1, (found.data!!["tasks"] as List<*>).size)
        assertEquals(1, (rig.one("""{"actions":[{"action":"recall","params":{"query":"年糕","limit":1}}]}""").data!!["messages"] as List<*>).size)
        for (params in listOf("""{}""", """{"query":"   "}""", """{"query":"年糕","limit":0}""", """{"query":"年糕","limit":21}""")) {
            assertEquals(Codes.INVALID_PARAMS, rig.one("""{"actions":[{"action":"recall","params":$params}]}""").code, params)
        }

        val done = rig.one("""{"actions":[{"action":"finish_task","params":{"task_id":${task.data!!["id"]},"status":"dropped","note":"阿青自己买了"}}]}""")
        assertEquals(Status.OK, done.status, done.message)
        assertEquals(mapOf("task_id" to task.data!!["id"], "status" to "dropped"), done.data)
        assertEquals("dropped", memory.store.getTask(task.data!!["id"] as Long)!!.string("status"))
        assertEquals(CODE_NO_SUCH_TASK, rig.one("""{"actions":[{"action":"finish_task","params":{"task_id":999}}]}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"actions":[{"action":"finish_task","params":{"task_id":1,"status":"open"}}]}""").code)
    }

    @Test
    fun `用户关掉了这个动作 或者记忆库不能用 就用不了`() {
        memory.turn(EVENT_USER_MESSAGE, "记一下")
        rig.permissions.setEnabled("remember", false)
        val denied = rig.one("""{"actions":[{"action":"remember","params":{"content":"阿青喜欢猫","category":"semantic"}}]}""")
        assertEquals(Status.DENIED, denied.status)
        rig.permissions.setEnabled("remember", true)

        available = false
        val gone = rig.one("""{"actions":[{"action":"recall","params":{"query":"猫"}}]}""")
        assertEquals(CODE_MEMORY_UNAVAILABLE, gone.code)

        // 实际使用时，记忆库不能用的时候这三个动作干脆不开放
        rig.permissions.setGrantedCheck { it !in MEMORY_ACTION_NAMES }
        assertEquals(Codes.NOT_GRANTED, rig.one("""{"actions":[{"action":"recall","params":{"query":"猫"}}]}""").code)
        assertEquals(0L, memory.store.counts()["memories"])
    }
}

class RemindersTest {
    private val main = FakeMain()
    private val published = ArrayList<Event>()
    private var available = true

    /** 墙上的钟跟着假主线程走 */
    private val wallMs: Long get() = (START_SECONDS * 1000).toLong() + main.now
    private val memory = MemoryRig().also { it.clock = { wallMs / 1000.0 } }

    private val reminders = TaskReminders(
        { if (available) memory.store else null }, { published.add(it) }, main, memory.logs.logger("ati.memory"),
        wallClockMs = { wallMs }, zone = { SHANGHAI },
    )

    @AfterTest
    fun cleanUp() {
        reminders.close()
        memory.close()
    }

    private fun advance(ms: Long) = main.advance(ms)

    private fun task(content: String, due: String?) {
        memory.turn(EVENT_USER_MESSAGE, "记一下")
        memory.service.remember(RememberRequest(content, "task", due = due))
    }

    @Test
    fun `到了日子 告诉她一次 只说是哪件事 不替她说话`() {
        task("陪阿青去看牙", "2026-12-09")
        task("找时间聊聊那本书", null)
        assertEquals(0, reminders.check())
        assertTrue(published.isEmpty())

        // 20:15 开始；过了零点 5 秒会自己再看一次
        advance(4 * 3600_000L)
        assertEquals(1, published.size, "过了零点自己看了一次")
        val event = published.single()
        assertEquals(EVENT_TASK_DUE, event.type)
        assertEquals(listOf("今天（12-09）是你记着的那件事的日子：#1 陪阿青去看牙"), event.details)

        advance(48 * 3600_000L)
        assertEquals(1, published.size, "每件事只提醒一次")
        assertEquals(0, reminders.check())
    }

    @Test
    fun `那天程序没开着 过后补上 照实说已经过了`() {
        task("给阿青的妈妈寄明信片", "2026-12-09")
        advance(3 * 24 * 3600_000L)
        assertEquals(1, reminders.check())
        assertEquals(listOf("你记着的事 #1「给阿青的妈妈寄明信片」定在 12-09，那天已经过去了（那天程序可能没有运行）"), published.single().details)
    }

    @Test
    fun `每小时补看一次 记忆库不能用时不出错 关掉以后不再看`() {
        reminders.check()
        assertEquals(1, main.pending)
        available = false
        advance(3600_000L)
        assertEquals(1, main.pending, "看完又排了下一次")
        available = true
        task("今天就要做的事", "2026-12-08")
        advance(3600_000L)
        assertEquals(1, published.size)

        reminders.close()
        assertEquals(0, main.pending)
        assertEquals(0, reminders.check())
        assertFalse(memory.logText.contains("今天就要做的事"), "日志里只有编号")
    }
}
