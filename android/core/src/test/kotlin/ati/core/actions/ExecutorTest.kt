package ati.core.actions

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ExecutorTest {

    @Test
    fun `一条合法的动作 照做 并给出结果`() {
        val rig = Rig()
        val result = rig.one("""{"action": "type_text", "params": {"text": "你好"}}""")
        assertTrue(result.ok)
        assertEquals(Codes.OK, result.code)
        assertEquals("type_text", result.action)
        assertEquals(0, result.index)
        assertEquals(2, result.data!!["characters"])
        assertEquals("你好", rig.screen)
        assertEquals(listOf("type_text"), rig.started)
    }

    @Test
    fun `提交以后不是当场做 是之后在主线程上做`() {
        val rig = Rig()
        rig.submit("""{"action": "clear_text"}""")
        assertTrue(rig.results.isEmpty())
        assertTrue(rig.executor.isBusy)
        rig.main.runDue()
        assertEquals(1, rig.results.size)
        assertFalse(rig.executor.isBusy)
    }

    @Test
    fun `连续动作按顺序做 前一条做完才做下一条`() {
        val rig = Rig()
        rig.submit(
            """[
            {"action": "type_text", "params": {"text": "一二三"}},
            {"action": "set_font_size", "params": {"size": 20}},
            {"action": "type_text", "params": {"text": "四"}}
            ]"""
        )
        rig.main.runDue()
        assertEquals(listOf("type_text"), rig.started, "字还没打完，后面的不能抢先")
        assertEquals("type_text", rig.executor.currentAction)
        assertEquals(3, rig.executor.pendingCount)
        assertEquals(13, rig.body.fontSize)

        rig.settle()
        assertEquals(listOf("type_text", "set_font_size", "type_text"), rig.started)
        assertEquals(listOf(0, 1, 2), rig.results.map { it.index })
        assertTrue(rig.results.all { it.ok })
        assertEquals("一二三\n四", rig.screen)
        val segments = rig.body.transcript.snapshot()
        assertEquals(13, segments.first().style!!.fontSize)
        assertEquals(20, segments.last().style!!.fontSize, "改字号只影响之后的字")
    }

    @Test
    fun `一批做完有通知 结果按批内顺序 全部做完有一次空闲通知`() {
        val rig = Rig()
        val first = rig.submit("""[{"action": "clear_text"}, {"action": "clear_text"}]""")
        val second = rig.submit("""{"action": "clear_text"}""")
        rig.settle()
        assertEquals(listOf(first, second), rig.batches.map { it.first })
        assertEquals(listOf(0, 1), rig.batches[0].second.map { it.index })
        assertEquals(first, rig.batches[0].second[0].batchId)
        assertEquals(1, rig.idleCount)
    }

    @Test
    fun `空的一批也有结束通知`() {
        val rig = Rig()
        val batch = rig.submit("[]")
        rig.settle()
        assertEquals(listOf(batch to emptyList()), rig.batches)
        assertEquals(1, rig.idleCount)
    }

    @Test
    fun `没有注册的动作不存在 也没有执行代码的入口`() {
        val rig = Rig()
        for (name in listOf("run_code", "exec", "shell", "eval", "open_app", "TYPE_TEXT")) {
            val result = rig.one("""{"action": "$name", "params": {}}""")
            assertEquals(Status.INVALID, result.status, name)
            assertEquals(Codes.UNKNOWN_ACTION, result.code, name)
        }
        assertTrue(rig.started.isEmpty())
    }

    @Test
    fun `指令格式不对 得到说明 同一批里其余的照常做`() {
        val rig = Rig()
        val results = rig.run("""[42, {"action": "clear_text", "then": "x"}, {"params": {}}, {"action": "type_text", "params": {"text": "好"}}]""")
        assertEquals(listOf(Codes.INVALID_FORMAT, Codes.INVALID_FORMAT, Codes.INVALID_FORMAT, Codes.OK), results.map { it.code })
        assertEquals("", results[0].action)
        assertEquals("clear_text", results[1].action)
        assertTrue("then" in results[1].message)
        assertEquals("好", rig.screen)
    }

    @Test
    fun `参数不合法 不执行 说明哪里不对`() {
        val rig = Rig()
        val result = rig.one("""{"action": "resize_window", "params": {"width": "很宽", "height": 200, "depth": 3}}""")
        assertEquals(Status.INVALID, result.status)
        assertEquals(Codes.INVALID_PARAMS, result.code)
        assertTrue("width：必须是整数" in result.message && "depth：不认识的参数" in result.message, result.message)
        assertNull(result.data)
        assertEquals(280, rig.window.width)
        assertTrue(rig.started.isEmpty())
    }

    @Test
    fun `权限表里关掉的动作被拒绝`() {
        val rig = Rig(table = DEFAULT_PERMISSIONS + ("move_window" to false))
        val result = rig.one("""{"action": "move_window", "params": {"x": 0, "y": 0}}""")
        assertEquals(Status.DENIED, result.status)
        assertEquals(Codes.PERMISSION_DENIED, result.code)
        assertEquals(100, rig.window.x)
    }

    @Test
    fun `权限表里没写的动作被拒绝 哪怕它注册过`() {
        val rig = Rig(table = mapOf("type_text" to true))
        assertEquals(Codes.PERMISSION_DENIED, rig.one("""{"action": "wiggle"}""").code)
        assertTrue(rig.one("""{"action": "type_text", "params": {"text": "行"}}""").ok)
    }

    @Test
    fun `用户在界面上关掉 马上生效 再打开又能用`() {
        val rig = Rig()
        rig.permissions.setEnabled("clear_text", false)
        assertEquals(Codes.PERMISSION_DENIED, rig.one("""{"action": "clear_text"}""").code)
        rig.permissions.setEnabled("clear_text", true)
        assertTrue(rig.one("""{"action": "clear_text"}""").ok)
    }

    @Test
    fun `能力没开放时是另一种拒绝`() {
        val rig = Rig()
        rig.permissions.setGrantedCheck { it != "shout" }
        val result = rig.one("""{"action": "shout", "params": {"text": "喂"}}""")
        assertEquals(Status.DENIED, result.status)
        assertEquals(Codes.NOT_GRANTED, result.code)
    }

    @Test
    fun `先查权限再查参数 被禁的动作不泄露参数对不对`() {
        val rig = Rig(table = mapOf("type_text" to true))
        assertEquals(Codes.PERMISSION_DENIED, rig.one("""{"action": "move_window", "params": {"oops": 1}}""").code)
    }

    @Test
    fun `动作太频繁时被拒绝 参数不对的不占次数`() {
        val rig = Rig(limits = Limits(maxActionsPerMinute = 2))
        val results = rig.run(
            """[{"action": "clear_text"}, {"action": "wait", "params": {"seconds": "x"}},
                {"action": "clear_text"}, {"action": "clear_text"}]"""
        )
        assertEquals(listOf(Codes.OK, Codes.INVALID_PARAMS, Codes.OK, Codes.RATE_LIMITED), results.map { it.code })
        assertEquals(Status.DENIED, results[3].status)
        assertTrue("每分钟最多 2 条" in results[3].message)

        rig.main.advance(60_000)
        assertTrue(rig.one("""{"action": "clear_text"}""").ok)
    }

    @Test
    fun `排队太多时整批不收 原来排着的不受影响`() {
        val rig = Rig(limits = Limits(maxQueueLength = 3))
        val first = rig.submit("""[{"action": "wait", "params": {"seconds": 1}}, {"action": "clear_text"}]""")
        val second = rig.submit("""[{"action": "clear_text"}, {"action": "clear_text"}]""")
        rig.settle()
        val refused = rig.batches.first { it.first == second }.second
        assertTrue(refused.all { it.status == Status.DENIED && it.code == Codes.QUEUE_FULL })
        assertTrue(rig.batches.first { it.first == first }.second.all { it.ok })
        assertEquals(listOf("wait", "clear_text"), rig.started)
    }

    @Test
    fun `取消全部 正在做的和排着的都取消 各有一个结果`() {
        val rig = Rig()
        rig.submit(
            """[{"action": "type_text", "params": {"text": "一二三四五六七八九十"}},
                {"action": "clear_text"}, {"action": "wait", "params": {"seconds": 5}}]"""
        )
        rig.main.runDue()
        rig.body.tick(0.0)
        assertEquals("一", rig.screen)

        assertEquals(3, rig.executor.cancelAll())
        assertEquals(listOf(Status.CANCELLED, Status.CANCELLED, Status.CANCELLED), rig.results.map { it.status })
        assertTrue(rig.results.all { it.code == Codes.CANCELLED_BY_USER })
        assertFalse(rig.body.isTyping, "没打完的字也要停")
        rig.settle()
        assertEquals("一", rig.screen, "已经显示的留着，后面的不再出来")
        assertEquals(3, rig.results.size, "不会再多出结果")
        assertFalse(rig.executor.isBusy)
    }

    @Test
    fun `只取消某一批`() {
        val rig = Rig()
        val first = rig.submit("""[{"action": "wait", "params": {"seconds": 2}}, {"action": "type_text", "params": {"text": "甲"}}]""")
        rig.submit("""{"action": "type_text", "params": {"text": "乙"}}""")
        rig.main.runDue()
        assertEquals(2, rig.executor.cancelBatch(first))
        rig.settle()
        assertEquals("乙", rig.screen)
        assertEquals(listOf(Status.CANCELLED, Status.CANCELLED, Status.OK), rig.results.map { it.status })
    }

    @Test
    fun `用户暂停 立刻取消全部动作`() {
        val rig = Rig()
        rig.submit("""[{"action": "wait", "params": {"seconds": 30}}, {"action": "type_text", "params": {"text": "不该出现"}}]""")
        rig.main.runDue()
        rig.body.setPaused(true)
        assertEquals(2, rig.results.size)
        assertTrue(rig.results.all { it.status == Status.CANCELLED && it.code == Codes.CANCELLED_BY_PAUSE })
        rig.body.setPaused(false)
        rig.main.advance(60_000)
        rig.settle()
        assertEquals("", rig.screen, "恢复以后也不会补做")
    }

    @Test
    fun `暂停期间提交的动作不执行`() {
        val rig = Rig()
        rig.body.setPaused(true)
        val result = rig.one("""{"action": "type_text", "params": {"text": "不该出现"}}""")
        assertEquals(Status.DENIED, result.status)
        assertEquals(Codes.PAUSED, result.code)
        assertEquals("", rig.screen)
    }

    @Test
    fun `退出时取消全部 之后不再执行任何动作`() {
        val rig = Rig()
        rig.submit("""{"action": "wait", "params": {"seconds": 30}}""")
        rig.main.runDue()
        rig.executor.shutdown()
        assertEquals(Codes.CANCELLED_BY_SHUTDOWN, rig.results.single().code)
        assertTrue(rig.executor.isClosed)

        val later = rig.one("""{"action": "type_text", "params": {"text": "不该出现"}}""")
        assertEquals(Codes.SHUTTING_DOWN, later.code)
        assertEquals("", rig.screen)
        rig.executor.shutdown() // 再调一次没关系
    }

    @Test
    fun `取消以后 迟到的定时器不会再让动作完成一次`() {
        val rig = Rig()
        rig.submit("""{"action": "wait", "params": {"seconds": 1}}""")
        rig.main.runDue()
        rig.executor.cancelAll()
        rig.main.advance(5_000)
        assertEquals(1, rig.results.size)
        assertEquals(0, rig.main.pending, "取消的等待不该还留着定时器")
    }

    @Test
    fun `一个动作执行时程序出错 只影响这一条 记进日志`() {
        val rig = Rig()
        rig.registry.register(ActionSpec("boom", "测试用：一做就出错", emptyList(), { raw -> readParams(raw) { NoParams } }) { _, _, _ ->
            error("坏了")
        })
        rig.permissions.setEnabled("boom", true)
        val results = rig.run("""[{"action": "boom"}, {"action": "type_text", "params": {"text": "还在"}}]""")
        assertEquals(Status.ERROR, results[0].status)
        assertEquals(Codes.HANDLER_ERROR, results[0].code)
        assertTrue(results[1].ok)
        assertEquals("还在", rig.screen)
        assertTrue(rig.records.any { it.level.name == "ERROR" && "boom" in it.message })
    }

    @Test
    fun `很多条立即完成的动作 分几次做 中间让出主线程`() {
        val rig = Rig()
        val count = ActionExecutor.MAX_SYNC_ACTIONS_PER_PUMP * 2 + 5
        val items = List(count) { mapOf("action" to "clear_text") }
        val batch = rig.executor.submit(items)
        rig.settle()
        assertEquals(count, rig.batches.single { it.first == batch }.second.size)
        assertTrue(rig.results.all { it.ok })
    }

    @Test
    fun `听的人在动作开始的通知里取消它 不会出错`() {
        val rig = Rig()
        rig.executor.addListener(object : ActionExecutor.Listener {
            override fun actionStarted(batchId: Int, index: Int, action: String) {
                rig.executor.cancelAll()
            }
        })
        val result = rig.one("""{"action": "type_text", "params": {"text": "不该出现"}}""")
        assertEquals(Status.CANCELLED, result.status)
        assertEquals("", rig.screen)
    }

    @Test
    fun `文字在别处被取消 这条动作也算取消`() {
        val rig = Rig()
        rig.submit("""{"action": "type_text", "params": {"text": "一二三四五"}}""")
        rig.main.runDue()
        rig.body.cancelOutput()
        rig.settle()
        assertEquals(Status.CANCELLED, rig.results.single().status)
    }

    @Test
    fun `结果能写成和电脑版一样的结构`() {
        val rig = Rig()
        val map = rig.one("""{"action": "set_font_size", "params": {"size": 999}}""")
        assertEquals(Status.INVALID, map.status)
        val ok = rig.one("""{"action": "set_font_size", "params": {"size": 20}}""").toMap()
        assertEquals(
            listOf("batch_id", "index", "action", "status", "code", "message", "data", "duration_ms"),
            ok.keys.toList(),
        )
        assertEquals("ok", ok["status"])
        assertEquals(mapOf("size" to 20, "requested_size" to 20, "clamped" to false), ok["data"])
    }

    @Test
    fun `日志里不记动作的参数 只记名字和结果`() {
        val rig = Rig()
        rig.run("""[{"action": "type_text", "params": {"text": "只有我知道的悄悄话"}}, {"action": "nope"}]""")
        assertTrue(rig.records.isNotEmpty())
        assertTrue(rig.records.none { "悄悄话" in it.message })
    }
}
