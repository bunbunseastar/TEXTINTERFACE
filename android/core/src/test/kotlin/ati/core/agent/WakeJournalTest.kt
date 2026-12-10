package ati.core.agent

import ati.core.FakeMain
import ati.core.actions.ActionResult
import ati.core.actions.Codes
import ati.core.actions.FakeWindow
import ati.core.actions.Status
import ati.core.body.TerminalBody
import ati.core.log.Logs
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private class MemoryJournalStore(var text: String = "") : WakeJournalStore {
    var saves = 0

    override fun load(): String = text

    override fun save(text: String) {
        this.text = text
        saves++
    }
}

private fun turn(event: String = EVENT_SCHEDULED_WAKE, texts: List<String> = emptyList()): Turn =
    Turn(1, event, texts, emptyList(), 0L)

private fun result(action: String, ok: Boolean = true): ActionResult =
    ActionResult(1, 0, action, if (ok) Status.OK else Status.INVALID, if (ok) Codes.OK else Codes.INVALID_PARAMS)

class WakeJournalTest {

    @Test
    fun `叫醒了她 她什么都没做 记成她自己决定不做`() {
        var now = 1000L
        val journal = WakeJournal(wallClockMs = { now })
        journal.woke(listOf(Event(EVENT_SCHEDULED_WAKE, emptyList(), now)), 0)
        val note = journal.recent().single()
        assertEquals(WakeNote.WOKE, note.kind)
        assertEquals("到了安排的时间", note.why)
        assertEquals("", note.outcome, "这一轮还没结束")

        now = 5000L
        journal.turnFinished(turn().also { it.decision = ModelDecision(emptyList(), 1800.0) })
        assertEquals("她看了一眼，决定什么都不做；她说 30 分钟后再醒", journal.recent().single().outcome)
        assertEquals(1000L, journal.recent().single().atMs)
    }

    @Test
    fun `她做了动作 只记动作的名字和数目 不记内容`() {
        val journal = WakeJournal()
        journal.woke(listOf(Event(EVENT_WINDOW_SHAKEN, emptyList(), 0), Event(EVENT_WINDOW_SHAKEN, emptyList(), 0)), 0)
        val finished = turn(EVENT_WINDOW_SHAKEN).also {
            it.decision = ModelDecision(
                listOf(mapOf("action" to "type_text", "text" to "这句话不该出现在记录里")),
                null,
            )
            it.results = listOf(result("type_text"), result("type_text"), result("move_window"), result("resize_window", ok = false))
        }
        journal.turnFinished(finished)
        val note = journal.recent().single()
        assertEquals("你晃了她的窗口", note.why)
        assertEquals("她做了：type_text ×2、move_window；另有 1 个动作没有执行", note.outcome)
        assertFalse("这句话" in note.outcome)
    }

    @Test
    fun `没有得到回应 写明是哪一种`() {
        val journal = WakeJournal()
        journal.woke(listOf(Event(EVENT_SCHEDULED_WAKE, emptyList(), 0)), 0)
        journal.turnFinished(turn().also { it.failure = Agent.FAILURE_MODEL_ERROR })
        assertEquals("没有结果：模型后端调用失败", journal.recent().single().outcome)
    }

    @Test
    fun `用户发消息的那一轮不算 结果不会记到别的唤醒头上`() {
        val journal = WakeJournal()
        journal.woke(listOf(Event(EVENT_SCHEDULED_WAKE, emptyList(), 0)), 0)
        journal.turnFinished(turn(EVENT_USER_MESSAGE, listOf("在吗")).also { it.decision = ModelDecision(emptyList(), null) })
        assertEquals("", journal.recent().single().outcome)
    }

    @Test
    fun `没有叫醒 屏幕关着 晚了 都各记一笔 最近的在前`() {
        var now = 0L
        val journal = WakeJournal(wallClockMs = { now })
        journal.wakeBlocked(Scheduler.BLOCK_DND)
        now = 10
        journal.wakeWaitingForScreen()
        now = 20
        journal.woke(listOf(Event(EVENT_SCHEDULED_WAKE, emptyList(), now)), 12 * 60_000L)
        val notes = journal.recent()
        assertEquals(listOf(WakeNote.WOKE, WakeNote.SCREEN_OFF, WakeNote.BLOCKED), notes.map { it.kind })
        assertEquals("到了安排的时间（比安排的时间晚了 12 分钟）", notes[0].why)
        assertEquals("免打扰中", notes[2].why)
    }

    @Test
    fun `记在盘上 重新起来还在 只留最近的若干笔`() {
        val store = MemoryJournalStore()
        var now = 0L
        val first = WakeJournal(store, max = 3, wallClockMs = { now })
        first.started(bySystem = false)
        repeat(4) {
            now += 1000
            first.wakeBlocked("原因\t$it\n换行")
        }
        assertEquals(3, first.recent().size)

        val second = WakeJournal(store, max = 3, wallClockMs = { now })
        assertEquals(listOf("原因 3 换行", "原因 2 换行", "原因 1 换行"), second.recent().map { it.why })
        assertEquals(4000L, second.recent().first().atMs)
    }

    @Test
    fun `盘上的东西读不懂 就当没有`() {
        val journal = WakeJournal(MemoryJournalStore("乱七八糟\n12\t只有两段\n\n"))
        assertTrue(journal.recent().isEmpty())
    }

    @Test
    fun `上一次不是点退出结束的 再打开时说明`() {
        val store = MemoryJournalStore()
        val journal = WakeJournal(store)
        journal.started(bySystem = false)
        assertEquals("你打开了程序", journal.recent().first().why)
        journal.stopped()
        journal.started(bySystem = false)
        assertEquals("你打开了程序", journal.recent().first().why)

        // 这一次没有点退出（程序被系统关掉了）
        val again = WakeJournal(store)
        again.started(bySystem = false)
        assertTrue("上一次不是你点「退出」结束的" in again.recent().first().why)
        again.started(bySystem = true)
        assertEquals("程序被系统关掉以后，又被系统拉了起来", again.recent().first().why)
    }

    @Test
    fun `接在调度器上 到点叫醒 被拦住 屏幕关着 都会记下来`() {
        val loop = FakeMain()
        val body = TerminalBody().also { it.windowController = FakeWindow() }
        var present = true
        val scheduler = Scheduler(body, AutonomySettings(), loop, Logs().logger("t"), present = { present })
        val journal = WakeJournal(wallClockMs = { loop.now })
        var changes = 0
        journal.onChanged = { changes++ }
        scheduler.addListener(journal)
        scheduler.onWake = {}

        fun finish() = scheduler.onTurnFinished(turn().also { it.decision = ModelDecision(emptyList(), null) })

        finish()
        loop.advance(300_000)
        assertEquals(listOf(WakeNote.WOKE), journal.recent().map { it.kind })

        finish()
        scheduler.setDoNotDisturb(null)
        loop.advance(300_000)
        assertEquals(WakeNote.BLOCKED, journal.recent().first().kind)
        assertEquals(Scheduler.BLOCK_DND, journal.recent().first().why)

        scheduler.clearDoNotDisturb()
        present = false
        scheduler.onPresenceChanged(false)
        loop.advance(600_000)
        assertEquals(WakeNote.SCREEN_OFF, journal.recent().first().kind)
        assertEquals(3, journal.recent().size, "屏幕关着只记一笔，不是每次检查都记")
        assertEquals(3, changes)
    }

    @Test
    fun `她回完用户的消息 下一次重新排到什么时候 记一笔 连着聊只留最后一笔`() {
        val loop = FakeMain()
        val body = TerminalBody().also { it.windowController = FakeWindow() }
        val scheduler = Scheduler(body, AutonomySettings(), loop, Logs().logger("t"))
        val journal = WakeJournal(wallClockMs = { loop.now })
        scheduler.addListener(journal)
        var wakes = 0
        scheduler.onWake = { wakes++ }

        // 她自己醒来的那一轮：不记这种
        scheduler.onTurnFinished(turn().also { it.decision = ModelDecision(emptyList(), 120.0) })
        assertTrue(journal.recent().isEmpty())

        // 用户发了消息，她回的时候说 30 分钟后再醒
        loop.advance(10_000)
        scheduler.onTurnFinished(turn(EVENT_USER_MESSAGE, listOf("在吗")).also { it.decision = ModelDecision(emptyList(), 1800.0) })
        val note = journal.recent().single()
        assertEquals(WakeNote.TALKED, note.kind)
        assertEquals("你发了消息，她回了", note.why)
        assertEquals("下一次自己醒来从这时重新算：30 分钟后（这是她回你的时候自己说的）", note.outcome)
        assertFalse("在吗" in note.why + note.outcome)

        // 又聊了一句，这回她没说多久：只留这一笔
        loop.advance(20_000)
        scheduler.onTurnFinished(turn(EVENT_USER_MESSAGE, listOf("好")).also { it.decision = ModelDecision(emptyList(), null) })
        assertEquals(1, journal.recent().size)
        assertEquals("下一次自己醒来从这时重新算：5 分钟后（她回你的时候没有说多久，按默认的间隔）", journal.recent().single().outcome)
        assertEquals(30_000L, journal.recent().single().atMs)

        // 之后没人理她：到了重新排的时间，照样叫醒
        loop.advance(300_000)
        assertEquals(1, wakes)
        assertEquals(listOf(WakeNote.WOKE, WakeNote.TALKED), journal.recent().map { it.kind })
    }

    @Test
    fun `聊过天以后没点退出 再打开时照样说明`() {
        val store = MemoryJournalStore()
        val journal = WakeJournal(store)
        journal.started(bySystem = false)
        journal.stopped()
        journal.rescheduledAfterUser(300_000, byHer = false)
        assertEquals("你打开了程序", WakeJournal(store).also { it.started(bySystem = false) }.recent().first().why)

        journal.started(bySystem = false)
        journal.rescheduledAfterUser(300_000, byHer = false)
        val again = WakeJournal(store)
        again.started(bySystem = false)
        assertTrue("上一次不是你点「退出」结束的" in again.recent().first().why)
    }
}
