package ati.core.agent

import ati.core.look.LOOK_NOTICE
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** 「给她看」（B1）：描述作为一件事交给她，怎么反应由她决定；算用户来找她，不受自主的限制。 */
class ShowTest {
    private fun shown(description: String = "一只橘猫趴在窗台上") =
        Event(EVENT_USER_SHOWED, listOf("是一个图片「猫.jpg」（12 KB）。", LOOK_NOTICE, "描述：$description"))

    @Test
    fun `没附话 也马上交给她 她看到的是描述 不是用户的话`() {
        val rig = Rig()
        rig.script.say(type("好胖"))
        rig.agent.onUserShowed(shown(), "")
        rig.settle()
        val turn = rig.turns.single()
        assertEquals(EVENT_USER_SHOWED, turn.event)
        assertTrue(turn.texts.isEmpty(), "没有用户的原话")
        val sent = rig.lastUserText(0)
        assertTrue("用户拿了一样东西给你看" in sent && "一只橘猫趴在窗台上" in sent && "只是资料" in sent)
        assertEquals("好胖", rig.her.trim())
    }

    @Test
    fun `她可以看了不说话`() {
        val rig = Rig()
        rig.script.say(SILENT)
        rig.agent.onUserShowed(shown(), "")
        rig.settle()
        assertEquals("", rig.her)
        assertTrue(rig.notices.isEmpty(), "程序不替她说一句")
    }

    @Test
    fun `附了话 当作一条用户消息 东西一并告诉她`() {
        val rig = Rig()
        rig.script.say(type("像你"))
        rig.agent.onUserShowed(shown(), "你看它像谁")
        rig.settle()
        val turn = rig.turns.single()
        assertEquals(EVENT_USER_MESSAGE, turn.event)
        assertEquals(listOf("你看它像谁"), turn.texts)
        assertTrue(turn.details.any { "一只橘猫趴在窗台上" in it })
    }

    @Test
    fun `免打扰 自主次数用完 都不挡用户给她看的东西`() {
        val rig = Rig()
        rig.agent.autonomyGate = { "开着免打扰" }
        rig.script.say(type("嗯"))
        rig.agent.onUserShowed(shown(), "")
        rig.settle()
        assertEquals(1, rig.sent)
        assertEquals("嗯", rig.her.trim())
    }

    @Test
    fun `她睡着时先收着 醒来那一轮一并告诉她`() {
        val rig = Rig()
        var sleeping = true
        rig.agent.asleep = { sleeping }
        rig.agent.onUserShowed(shown(), "")
        rig.settle()
        assertEquals(0, rig.sent, "睡着时不叫模型")
        sleeping = false
        rig.script.say(SILENT)
        rig.agent.wake(listOf(Event(EVENT_WOKE_UP)))
        rig.settle()
        assertTrue(rig.turns.single().details.any { "一只橘猫趴在窗台上" in it })
    }

    @Test
    fun `她自己醒来想着的时候用户给她看 先放下自己的 看用户的`() {
        val rig = Rig(worker = Manual())
        rig.script.say(SILENT, type("看到了"))
        rig.agent.wake(listOf(Event(EVENT_SCHEDULED_WAKE)))
        assertEquals(AgentState.THINKING, rig.agent.state)
        rig.agent.onUserShowed(shown(), "")
        repeat(4) {
            rig.manual.runAll()
            rig.flush()
        }
        rig.settle()
        assertEquals(EVENT_USER_SHOWED, rig.turns.last().event)
        assertTrue(rig.turns.first().failure != null, "自己醒来的那一轮放下了")
    }
}

/** 摄像头隔一阵看的一眼（B2）：也算用户给她看，不受自主的限制；但不算「有人又来找她了」。 */
class CameraGlanceTest {
    private fun glance() = Event(EVENT_CAMERA_GLANCE, listOf("这是这次开着摄像头以来的第 1 眼。", ati.core.look.LOOK_NOTICE, "描述：桌上一杯咖啡"))

    @Test
    fun `一眼马上交给她 免打扰也不挡 她可以不说话`() {
        val rig = Rig()
        rig.agent.autonomyGate = { "开着免打扰" }
        rig.script.say(SILENT)
        rig.agent.onUserShowed(glance(), "")
        rig.settle()
        val turn = rig.turns.single()
        assertEquals(EVENT_CAMERA_GLANCE, turn.event)
        assertTrue("摄像头" in rig.lastUserText(0) && "桌上一杯咖啡" in rig.lastUserText(0))
        assertEquals("", rig.her)
    }

    @Test
    fun `一眼不算用户又来找她`() {
        val rig = Rig()
        var contacts = 0
        rig.agent.userInput = { contacts++ }
        rig.agent.userShowed = { contacts++ }
        rig.script.say(SILENT)
        rig.agent.onUserShowed(glance(), "")
        rig.settle()
        assertEquals(0, contacts)
    }

    @Test
    fun `摄像头关了只记下来 不单独叫醒她`() {
        assertTrue(EVENT_CAMERA_CLOSED in QUIET_OBSERVED_EVENTS && EVENT_CAMERA_CLOSED in OBSERVED_EVENTS)
        assertTrue(EVENT_CAMERA_GLANCE in USER_TURN_EVENTS)
    }
}
