package ati.core.memory

import ati.core.actions.ActionResult
import ati.core.actions.Codes
import ati.core.actions.Status
import ati.core.agent.EVENT_SCHEDULED_WAKE
import ati.core.agent.EVENT_USER_MESSAGE
import ati.core.json.Json
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class TextAndDynamicsTest {

    @Test
    fun `两句话像不像 按字词重合算`() {
        assertEquals(1.0, similarity("阿青喜欢吃火锅", "阿青喜欢吃火锅"))
        assertTrue(similarity("阿青喜欢吃火锅", "阿青喜欢吃火锅。") >= DUPLICATE_THRESHOLD, "标点不算")
        assertTrue(similarity("阿青喜欢吃火锅", "阿青养了一只猫") < 0.5)
        assertEquals(0.0, similarity("", "阿青"))
        assertEquals("一 二 三", clean("  一\n二\t 三 "))
    }

    @Test
    fun `话题里的词 在一条记忆里出现了多少`() {
        val topic = topicUnits("火锅好吃吗")
        assertTrue(coverage(topic, "阿青最喜欢吃火锅") > 0.0)
        assertEquals(0.0, coverage(topic, "今天下雨了"))
        assertEquals(0.0, coverage(emptySet(), "随便什么"))
    }

    @Test
    fun `越重要 情绪越强 记得越久 想起来一次就更牢`() {
        assertEquals(7.0, initialStability(3))
        assertEquals(28.0, initialStability(5))
        assertEquals(1.75, initialStability(1))
        assertTrue(initialStability(3, 1.0) > initialStability(3))

        val row: Row = mapOf("stability" to 7.0, "reinforced_at" to 0.0, "created_at" to 0.0)
        assertEquals(1.0, retention(row, 0.0))
        val week = retention(row, 7 * DAY_SECONDS)
        assertTrue(week > 0.3 && week < 0.4, "过了一个稳定期，剩下约 37%：$week")
        assertTrue(retention(row, 30 * DAY_SECONDS) < DEFAULT_BLUR_BELOW)
        assertTrue(reinforcedStability(7.0, 0.5, RECALL_GAIN) > 7.0)
        assertTrue(reinforcedStability(7.0, 0.5, MENTION_GAIN) > reinforcedStability(7.0, 0.5, RECALL_GAIN), "又提起一次比只是想起来巩固得多")
        assertTrue(reinforcedStability(MAX_STABILITY_DAYS, 0.1, MENTION_GAIN) <= MAX_STABILITY_DAYS)
    }

    @Test
    fun `情绪认得英文中文和常见的近义说法 不认识的当没有`() {
        assertEquals("joy", normalizeEmotion("joy"))
        assertEquals("joy", normalizeEmotion(" Happy "))
        assertEquals("fear", normalizeEmotion("紧张"))
        assertEquals("sadness", normalizeEmotion("难过"))
        assertEquals("", normalizeEmotion("五味杂陈"))
        assertEquals("", normalizeEmotion(3))
        assertEquals(1.0, clampIntensity(7.0))
        assertEquals(0.0, clampIntensity(null))
    }
}

class StoreTest {
    private val rig = MemoryRig()
    private val store get() = rig.store

    @AfterTest
    fun cleanUp() = rig.close()

    private fun event(): Long = store.recordEvent(EVENT_USER_MESSAGE, at = rig.now)

    private fun add(
        content: String,
        category: String = "semantic",
        kind: String = "observed",
        importance: Int = 3,
        confidence: Double = 0.8,
        conflictsWith: List<Long> = emptyList(),
        replaces: List<Long> = emptyList(),
        emotion: String = "",
        intensity: Double = 0.0,
        gist: String = "",
    ) = store.addMemory(category, kind, content, event(), "remember", importance, confidence, conflictsWith, replaces, emotion, intensity, gist)

    // ---- 原始记录 ----

    @Test
    fun `一轮存下来 事件 双方的话 每个动作的结果`() {
        store.startSession("mock")
        val turn = rig.turn(EVENT_USER_MESSAGE, "你好", "在吗", details = listOf("20:15:00 用户把窗口挪了个地方。"))
        val id = rig.finish(
            turn,
            "type_text" to mapOf("text" to "在的。", "speed" to 12.0),
            "resize_window" to mapOf("width" to 900, "height" to 300),
            "type_text" to mapOf("text" to "这句被打断了"),
            "append_text" to mapOf("text" to "这句没权限"),
            results = listOf(
                ActionResult(1, 0, "type_text", Status.OK, Codes.OK),
                ActionResult(1, 1, "resize_window", Status.OK, Codes.OK, data = mapOf("width" to 360, "height" to 300, "clamped" to true, "别的" to 1)),
                ActionResult(1, 2, "type_text", Status.CANCELLED, Codes.CANCELLED_BY_USER),
                ActionResult(1, 3, "append_text", Status.DENIED, "denied"),
            ),
        )!!

        val saved = store.database.db.query("SELECT * FROM events WHERE id = ?", id).single()
        assertEquals(EVENT_USER_MESSAGE, saved.string("type"))
        assertEquals(listOf("20:15:00 用户把窗口挪了个地方。"), Json.parse(saved.string("details")))
        assertEquals(store.sessionId, saved.long("session_id"))

        val messages = store.recentMessages()
        assertEquals(listOf("user" to "你好", "user" to "在吗", "character" to "在的。", "character" to "这句被打断了"), messages.map { it.string("role") to it.string("text") })
        assertEquals(listOf(1L, 1L, 1L, 0L), messages.map { it.long("complete") }, "没打完的那句标着没打完；被拒绝的那句没出现在窗口里，不记")

        val actions = store.database.db.query("SELECT * FROM action_history ORDER BY id")
        assertEquals(listOf("type_text", "resize_window", "type_text", "append_text"), actions.map { it.string("action") })
        assertEquals(mapOf("speed" to 12.0, "characters" to 3L), Json.parse(actions[0].string("params")), "她说的话不在动作记录里再存一遍")
        // 实际用上的字号、颜色也记下（重新打开时照当时的样子摆回窗口要用）
        rig.finish(
            rig.turn(EVENT_SCHEDULED_WAKE),
            "set_font_size" to mapOf("size" to 500),
            "set_text_color" to mapOf("color" to "#FF8800"),
            results = listOf(
                ActionResult(2, 0, "set_font_size", Status.OK, Codes.OK, data = mapOf("size" to 48, "requested_size" to 500, "clamped" to true)),
                ActionResult(2, 1, "set_text_color", Status.OK, Codes.OK, data = mapOf("color" to "#ff8800")),
            ),
        )
        val styled = store.database.db.query("SELECT * FROM action_history WHERE action LIKE 'set_%' ORDER BY id").map { Json.parse(it.string("params")) as Map<*, *> }
        assertEquals(listOf(mapOf("size" to 48L), mapOf("color" to "#ff8800")), styled.map { it["result"] })
        val resized = Json.parse(actions[1].string("params")) as Map<*, *>
        assertEquals(mapOf("width" to 360L, "height" to 300L, "clamped" to true), resized["result"], "记下实际生效的大小")
        assertEquals("denied", actions[3].string("status"))
    }

    private fun ok(index: Int, action: String, data: Map<String, Any?>? = null) = ActionResult(1, index, action, Status.OK, Codes.OK, data = data)

    @Test
    fun `摆回窗口用的 她每一句带着当时的字号和颜色 大喊的也在 没说完的标着`() {
        store.startSession("mock")
        // 默认的样子说一句
        rig.exchange("你好", "在的。")
        // 她自己醒来的一轮：只改了字号和颜色，没说话（要的字号太大，实际用上的是 48）
        rig.now += 60
        rig.finish(
            rig.turn(EVENT_SCHEDULED_WAKE),
            "set_font_size" to mapOf("size" to 500),
            "set_text_color" to mapOf("color" to "#FF8800"),
            results = listOf(
                ok(0, "set_font_size", mapOf("size" to 48, "requested_size" to 500, "clamped" to true)),
                ok(1, "set_text_color", mapOf("color" to "#ff8800")),
            ),
        )
        // 下一轮：用上一轮改的样子说一句；改小；说一句被打断；喊一句；改颜色被拒绝（不算）；再说一句
        rig.now += 60
        rig.finish(
            rig.turn(EVENT_USER_MESSAGE, "怎么这么大"),
            "type_text" to mapOf("text" to "大吗。"),
            "set_font_size" to mapOf("size" to 20),
            "type_text" to mapOf("text" to "这句被打断了"),
            "shout" to mapOf("text" to "喂！", "size" to 300),
            "set_text_color" to mapOf("color" to "#00ff00"),
            "append_text" to mapOf("text" to "最后一句"),
            results = listOf(
                ok(0, "type_text"),
                ok(1, "set_font_size", mapOf("size" to 20, "requested_size" to 20, "clamped" to false)),
                ActionResult(1, 2, "type_text", Status.CANCELLED, Codes.CANCELLED_BY_USER),
                ok(3, "shout", mapOf("characters" to 2, "size" to 72, "requested_size" to 300, "clamped" to true, "font_size_after" to 20)),
                ActionResult(1, 4, "set_text_color", Status.DENIED, "denied"),
                ok(5, "append_text"),
            ),
        )

        val lines = store.recentWindowHistory(20)
        assertEquals(
            listOf(
                WindowLine("user", "你好", lines[0].at),
                WindowLine("character", "在的。", lines[1].at),
                WindowLine("user", "怎么这么大", lines[2].at),
                WindowLine("character", "大吗。", lines[3].at, 48, "#ff8800"),
                WindowLine("character", "这句被打断了", lines[4].at, 20, "#ff8800", complete = false),
                WindowLine("character", "喂！", lines[5].at, 72, "#ff8800", shout = true),
                WindowLine("character", "最后一句", lines[6].at, 20, "#ff8800"),
            ),
            lines,
        )
        assertTrue(lines.zipWithNext().all { (a, b) -> a.at <= b.at }, "按先后")
        assertEquals(listOf("喂！", "最后一句"), store.recentWindowHistory(2).map { it.text }, "只要最后几句")
        assertEquals(emptyList(), store.recentWindowHistory(0))

        // 程序重新起来：她的字回到默认的样子，上一次改的不带过来；之前的话还是之前的样子
        store.endSession()
        rig.now += 3600
        val another = MemoryStore(rig.database, nowSeconds = { rig.now }, zone = { SHANGHAI })
        another.startSession("mock")
        another.recordTurn(
            rig.turn(EVENT_USER_MESSAGE, "回来了").also {
                it.decision = ati.core.agent.ModelDecision(listOf(linkedMapOf("action" to "type_text", "params" to mapOf("text" to "嗯。"))), null)
                it.results = listOf(ok(0, "type_text"))
            }
        )
        val after = another.recentWindowHistory(3)
        assertEquals(listOf("最后一句", "回来了", "嗯。"), after.map { it.text })
        assertEquals(listOf(20, null, null), after.map { it.fontSize })
        assertEquals(listOf("#ff8800", null, null), after.map { it.color })
    }

    @Test
    fun `老版本只记了她要的字号 摆回时收到允许的范围里 乱写的颜色不用`() {
        store.startSession("mock")
        val id = store.recordEvent(EVENT_SCHEDULED_WAKE, at = rig.now)
        val db = store.database.db
        db.insert("INSERT INTO action_history (at, event_id, action, params, status, code) VALUES (?, ?, 'set_font_size', '不是 JSON', 'ok', 'ok')", rig.now, id)
        // 0.6.1 以前的记录：没有 result
        db.insert("INSERT INTO action_history (at, event_id, action, params, status, code) VALUES (?, ?, 'set_font_size', '{\"size\": 500}', 'ok', 'ok')", rig.now, id)
        db.insert("INSERT INTO action_history (at, event_id, action, params, status, code) VALUES (?, ?, 'set_text_color', '{\"color\": \"red; drop\"}', 'ok', 'ok')", rig.now, id)
        rig.exchange("在吗", "在。")
        val line = store.recentWindowHistory(10, minFontSize = 8, maxFontSize = 48).last()
        assertEquals("在。", line.text)
        assertEquals(48, line.fontSize)
        assertNull(line.color)
    }

    @Test
    fun `每次运行记一笔 能找到上一次 以及上一次最后说的话`() {
        assertNull(store.previousSession())
        val first = store.startSession("mock")
        assertNull(store.previousSession())
        rig.exchange("昨天说的那件事", "我记着。")
        store.endSession()

        rig.now += 3600
        val another = MemoryStore(rig.database, nowSeconds = { rig.now }, zone = { SHANGHAI })
        val second = another.startSession("api")
        assertTrue(second > first)
        val previous = another.previousSession()!!
        assertEquals(first, previous.long("id"))
        assertNotNull(previous.doubleOrNull("ended_at"))
        assertEquals(listOf("昨天说的那件事", "我记着。"), another.recentMessages(10, beforeSession = second).map { it.string("text") })

        another.recordEvent(EVENT_USER_MESSAGE).let { id ->
            another.database.db.insert("INSERT INTO messages (at, role, text, event_id) VALUES (?, 'user', '这次说的', ?)", rig.now, id)
        }
        assertEquals(2, another.recentMessages(10, beforeSession = second).size, "这次运行说的不算")
        assertEquals(3, another.recentMessages(10).size)
    }

    @Test
    fun `在聊天记录里找 原话能找到 一句话也能按字词找到 特殊符号不出错`() {
        rig.exchange("我下周三要去医院复查", "好，我记着。")
        rig.exchange("今天吃了 100% 纯的巧克力", "苦吗？")
        rig.exchange("你觉得_下划线_好看吗", "还行。")

        assertEquals(listOf("我下周三要去医院复查"), store.searchMessages("医院").map { it.string("text") })
        assertEquals("今天吃了 100% 纯的巧克力", store.searchMessages("100%").single().string("text"))
        assertEquals("你觉得_下划线_好看吗", store.searchMessages("_下划线_").single().string("text"))
        assertTrue(store.searchMessages("什么时候去医院复查来着").any { it.string("text") == "我下周三要去医院复查" }, "整句不在记录里，按字词重合找")
        assertTrue(store.searchMessages("   ").isEmpty())
        assertTrue(store.searchMessages("火星探测器").isEmpty())
    }

    // ---- 长期记忆 ----

    @Test
    fun `记忆必须来自真的发生过的事 内容和数值要合规矩`() {
        assertFailsWith<MemoryRejected> { store.addMemory("semantic", "observed", "阿青喜欢猫", 999, "remember") }
        assertFailsWith<MemoryRejected> { add("猫", category = "不存在的类别") }
        assertFailsWith<MemoryRejected> { add("阿青喜欢猫", kind = "听说的") }
        assertFailsWith<MemoryRejected> { add("猫") }
        assertFailsWith<MemoryRejected> { add("猫".repeat(501)) }
        assertFailsWith<MemoryRejected> { add("阿青喜欢猫", importance = 6) }
        assertFailsWith<MemoryRejected> { add("阿青喜欢猫", confidence = 1.5) }
        assertFailsWith<MemoryRejected> { store.addMemory("semantic", "observed", "阿青喜欢猫", event(), "不认识的来源") }
        assertEquals(0L, store.counts()["memories"])
    }

    @Test
    fun `记下一条 带着情绪和大意 不认识的情绪当没有`() {
        val added = add("阿青今天升职了，很高兴", category = "episodic", importance = 4, emotion = "joy", intensity = 0.8, gist = "阿青升职了")
        assertEquals("added", added.outcome)
        val row = store.getMemory(added.id)!!
        assertEquals("joy", row.string("emotion"))
        assertEquals(0.8, row.double("emotion_intensity"))
        assertEquals("阿青升职了", row.string("gist"))
        assertEquals("active", row.string("status"))
        assertTrue(row.double("stability") > initialStability(4), "带着情绪的记得更久")

        val plain = store.getMemory(add("阿青住在三楼", emotion = "五味杂陈", intensity = 0.9).id)!!
        assertEquals("", plain.string("emotion"))
        assertEquals(0.0, plain.double("emotion_intensity"))
    }

    @Test
    fun `同样的事再记一遍 不新增 只把原来那条巩固一次`() {
        val first = add("阿青喜欢吃火锅", importance = 2, confidence = 0.6)
        val before = store.getMemory(first.id)!!
        rig.days(3.0)
        val again = add("阿青喜欢吃火锅。", importance = 4, confidence = 0.9, gist = "爱吃火锅")
        assertEquals("duplicate", again.outcome)
        assertEquals(first.id, again.id)
        assertEquals(1L, store.counts()["memories"])
        val after = store.getMemory(first.id)!!
        assertEquals(1L, after.long("seen_count") - before.long("seen_count"))
        assertEquals(4, after.int("importance"))
        assertEquals(0.9, after.double("confidence"))
        assertEquals("爱吃火锅", after.string("gist"), "原来没有大意，补上")
        assertTrue(after.double("stability") > before.double("stability"))

        assertEquals("added", add("阿青喜欢吃火锅", category = "episodic").outcome, "不同类别的不算重复")
    }

    @Test
    fun `互相矛盾的两条都留着 标成有争议 删掉一条另一条恢复`() {
        val old = add("阿青住在北京")
        val new = add("阿青住在上海", conflictsWith = listOf(old.id, 999))
        assertTrue("矛盾" in new.note)
        assertEquals("disputed", store.getMemory(old.id)!!.string("status"))
        assertEquals("disputed", store.getMemory(new.id)!!.string("status"))
        assertEquals(listOf(new.id), store.conflictsOf(old.id))
        assertEquals(2L, store.counts()["disputed"])

        assertTrue(store.deleteMemory(new.id))
        assertEquals("active", store.getMemory(old.id)!!.string("status"))
        assertTrue(store.conflictsOf(old.id).isEmpty())
        assertFalse(store.deleteMemory(new.id))
    }

    @Test
    fun `推测可以被更可信的取代 用户亲口说的只能被用户亲口说的取代`() {
        val guess = add("阿青可能不喜欢香菜", kind = "inferred", confidence = 0.5)
        val weaker = add("阿青大概喜欢香菜吧", kind = "inferred", confidence = 0.3, replaces = listOf(guess.id))
        assertEquals("disputed", store.getMemory(guess.id)!!.string("status"), "不够可信，取代不了，改成标记矛盾")
        assertTrue("不能被这条取代" in weaker.note)

        val stated = add("阿青说自己不吃香菜", kind = "user_stated", confidence = 1.0, replaces = listOf(guess.id, weaker.id))
        assertEquals("superseded", store.getMemory(guess.id)!!.string("status"))
        assertEquals(stated.id, store.getMemory(guess.id)!!.long("replaced_by"))
        assertEquals("superseded", store.getMemory(weaker.id)!!.string("status"))
        assertEquals(listOf(stated.id), store.memories().map { it.long("id") }, "被取代的不再出现")

        val observed = add("阿青今天吃了香菜", kind = "observed", confidence = 1.0, replaces = listOf(stated.id))
        assertEquals("disputed", store.getMemory(stated.id)!!.string("status"), "用户亲口说的不会被悄悄换掉")
        assertEquals("disputed", store.getMemory(observed.id)!!.string("status"))

        // 用户在界面里把后来那条标成失效：矛盾解除
        store.setStatus(observed.id, "invalid", "用户说这条不对")
        assertEquals("active", store.getMemory(stated.id)!!.string("status"))
        assertFailsWith<MemoryRejected> { store.setStatus(stated.id, "随便") }

        // 删掉取代别人的那条：被取代的保持原样，但写明白
        store.deleteMemory(stated.id)
        val orphan = store.getMemory(guess.id)!!
        assertEquals("superseded", orphan.string("status"))
        assertNull(orphan["replaced_by"])
        assertTrue("已被用户删除" in orphan.string("note"))
    }

    @Test
    fun `找记忆 和话题有关的排前面 最重要的总带上 主动回想时只要有关的`() {
        val hotpot = add("阿青最喜欢吃火锅，尤其是麻辣的")
        val cat = add("阿青养了一只叫年糕的猫")
        val vital = add("阿青对青霉素过敏", importance = 5)
        add("窗口挪到右上角的时候阿青说挡住了", category = "episodic", importance = 1)

        val found = store.searchMemories("晚上想吃火锅")
        assertEquals(hotpot.id, found.first().id)
        assertTrue(found.first().literal > 0)
        assertTrue(vital.id in found.map { it.id }, "最重要的那条和话题无关也带上")
        assertFalse(cat.id in found.map { it.id })

        assertEquals(listOf(hotpot.id), store.searchMemories("晚上想吃火锅", includeImportant = false).map { it.id })
        assertEquals(listOf(vital.id), store.searchMemories("").map { it.id }, "没有话题时只有最重要的")
        assertEquals(1, store.searchMemories("阿青", limit = 1).size)
        assertEquals(1, store.searchMemories("阿青", maxChars = 10).size, "字数超了也至少给一条")
    }

    @Test
    fun `想起来一次就巩固一次 只是看一眼不算`() {
        val memory = add("阿青的生日是三月九号")
        rig.days(5.0)
        store.searchMemories("生日", touch = false)
        assertEquals(0L, store.getMemory(memory.id)!!.long("access_count"))

        val found = store.searchMemories("生日").single()
        assertTrue(found.strength < 1.0 && !found.blurred)
        val after = store.getMemory(memory.id)!!
        assertEquals(1L, after.long("access_count"))
        assertEquals(rig.now, after.double("reinforced_at"))
        assertTrue(after.double("stability") > initialStability(3))
        assertEquals(1.0, retention(after, rig.now))
    }

    @Test
    fun `很久没想起的记忆变模糊 想起来也补不回细节 再提起一次才重新清楚`() {
        val memory = add("阿青小时候在外婆家的院子里种过一棵石榴树", gist = "阿青小时候种过树")
        rig.days(60.0)
        val found = store.searchMemories("石榴树").single()
        assertTrue(found.blurred && found.strength < DEFAULT_BLUR_BELOW)
        assertNotNull(store.getMemory(memory.id)!!["blurred_at"])
        assertEquals(1L, store.counts()["blurred"])

        rig.days(1.0)
        assertTrue(store.searchMemories("石榴树").single().blurred, "光是想起来，细节回不来")

        add("阿青小时候在外婆家的院子里种过一棵石榴树")
        assertNull(store.getMemory(memory.id)!!["blurred_at"])
        assertFalse(store.searchMemories("石榴树").single().blurred)
    }

    // ---- 事项 ----

    @Test
    fun `没做完的事 记下 不重复 做完了就不再出现`() {
        val task = store.addTask("提醒阿青周末给妈妈打电话", event(), "remember")
        assertEquals("added", task.outcome)
        assertEquals("duplicate", store.addTask("提醒阿青周末给妈妈打电话。", event(), "remember").outcome)
        assertFailsWith<MemoryRejected> { store.addTask("x", event(), "remember") }
        assertFailsWith<MemoryRejected> { store.addTask("没有来源的事", 999, "remember") }
        assertEquals(1L, store.counts()["tasks"])
        assertEquals(listOf(task.id), store.recallTasks("打电话").map { it.long("id") })
        assertTrue(store.recallTasks("火锅").isEmpty())

        assertTrue(store.finishTask(task.id, "done", "打过了"))
        assertTrue(store.openTasks().isEmpty())
        assertEquals("打过了", store.getTask(task.id)!!.string("note"))
        assertFalse(store.finishTask(999))
        assertFailsWith<MemoryRejected> { store.finishTask(task.id, "搞定") }
        assertTrue(store.deleteTask(task.id))
        assertFalse(store.deleteTask(task.id))
    }

    @Test
    fun `定了日子的事 到了那天才算到期 每件只提醒一次 过了的也算`() {
        val today = store.dayStart(rig.now)
        val tomorrow = store.addTask("明天陪阿青去看牙", event(), "remember", dueAt = today + DAY_SECONDS)
        val someday = store.addTask("找时间聊聊那本书", event(), "remember")
        assertTrue(store.dueTasks().isEmpty())

        // 又提起一次，这次说了日子
        assertEquals("duplicate", store.addTask("找时间聊聊那本书", event(), "remember", dueAt = today + 3 * DAY_SECONDS).outcome)
        assertEquals(today + 3 * DAY_SECONDS, store.getTask(someday.id)!!.double("due_at"))

        rig.days(1.0)
        assertEquals(listOf(tomorrow.id), store.dueTasks().map { it.long("id") })
        store.markReminded(listOf(tomorrow.id))
        assertTrue(store.dueTasks().isEmpty(), "提醒过就不再提醒")

        rig.days(10.0)
        assertEquals(listOf(someday.id), store.dueTasks().map { it.long("id") }, "日子过了、那天没开着程序，补上")
        store.finishTask(someday.id)
        assertTrue(store.dueTasks().isEmpty())
    }

    // ---- 状态 ----

    @Test
    fun `记一些零碎的状态 改了就换掉`() {
        assertNull(store.getState("没有的"))
        store.setState("window", mapOf("x" to 10, "y" to 20))
        store.setState("window", mapOf("x" to 30, "y" to 40))
        assertEquals(mapOf("x" to 30L, "y" to 40L), store.getState("window"))
        assertEquals(1L, store.database.db.scalarLong("SELECT count(*) FROM agent_state WHERE key = 'window'"))
    }

    @Test
    fun `自己醒来没说话的一轮 也记一笔事件`() {
        val turn = rig.turn(EVENT_SCHEDULED_WAKE, details = listOf("到了自主唤醒的时间。"))
        rig.finish(turn)
        assertEquals(1L, store.counts()["events"])
        assertEquals(0L, store.counts()["messages"])
    }
}
