package ati.core.actions

import ati.core.body.ScreenArea
import ati.core.body.Voice
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ClampTest {

    private val area = ScreenArea(0, 0, 400, 800)

    @Test
    fun `数值限制在范围里 范围矛盾时以下限为准`() {
        assertEquals(5, clamp(5, 0, 10))
        assertEquals(0, clamp(-3, 0, 10))
        assertEquals(10, clamp(99, 0, 10))
        assertEquals(7, clamp(99, 7, 3))
    }

    @Test
    fun `窗口留在屏幕里 比屏幕还大时对齐左上角`() {
        assertEquals(50 to 60, clampPosition(50, 60, 100, 100, area))
        assertEquals(0 to 0, clampPosition(-20, -5, 100, 100, area))
        assertEquals(300 to 700, clampPosition(999, 999, 100, 100, area))
        assertEquals(0 to 0, clampPosition(30, 30, 500, 900, area))
    }

    @Test
    fun `连着被改回去几次`() {
        assertEquals(0, streakOf(emptyList(), 1000.0, 60.0))
        assertEquals(1, streakOf(listOf(990.0), 1000.0, 60.0))
        assertEquals(0, streakOf(listOf(900.0), 1000.0, 60.0), "最近一次已经过了很久")
        assertEquals(3, streakOf(listOf(100.0, 900.0, 950.0, 990.0), 1000.0, 60.0), "中间断开的不算")
    }
}

class TextActionsTest {

    @Test
    fun `逐字输出 可以指定速度 太快的按上限`() {
        val rig = Rig(limits = Limits(maxTypingSpeed = 20.0))
        val normal = rig.one("""{"action": "type_text", "params": {"text": "好", "speed": 5}}""")
        assertEquals(5.0, normal.data!!["speed"])
        assertEquals(false, normal.data!!["clamped"])
        val fast = rig.one("""{"action": "type_text", "params": {"text": "好", "speed": 500}}""")
        assertEquals(20.0, fast.data!!["speed"])
        assertEquals(true, fast.data!!["clamped"])
        val default = rig.one("""{"action": "type_text", "params": {"text": "好"}}""")
        assertNull(default.data!!["speed"])
    }

    @Test
    fun `速度出了硬性范围是非法参数`() {
        val rig = Rig()
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "type_text", "params": {"text": "好", "speed": 0}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "type_text", "params": {"text": "好", "speed": 5000}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "type_text", "params": {"text": ""}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "type_text", "params": {}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "type_text", "params": {"text": "响\u0007"}}""").code)
    }

    @Test
    fun `文字超过用户设的上限时拒绝 不是截断`() {
        val rig = Rig(limits = Limits(maxTextLength = 5))
        val result = rig.one("""{"action": "type_text", "params": {"text": "一二三四五六"}}""")
        assertEquals(Status.INVALID, result.status)
        assertEquals(Codes.OUT_OF_RANGE, result.code)
        assertEquals("", rig.screen)
        assertTrue(rig.one("""{"action": "append_text", "params": {"text": "一二三四五"}}""").ok)
        assertEquals(Codes.OUT_OF_RANGE, rig.one("""{"action": "append_text", "params": {"text": "一二三四五六"}}""").code)
    }

    @Test
    fun `整段追加是一下子出来的 但仍然排在没打完的字后面`() {
        val rig = Rig()
        rig.submit("""[{"action": "type_text", "params": {"text": "一二三"}}, {"action": "append_text", "params": {"text": "整段"}}]""")
        rig.main.runDue()
        rig.body.tick(0.0)
        assertEquals("一", rig.screen)
        rig.settle()
        assertEquals("一二三\n整段", rig.screen)
        assertEquals(2, rig.results.last().data!!["characters"])
    }

    @Test
    fun `字数按字算 一个表情算一个`() {
        val rig = Rig()
        assertEquals(3, rig.one("""{"action": "append_text", "params": {"text": "好😀的"}}""").data!!["characters"])
    }

    @Test
    fun `清空显示`() {
        val rig = Rig()
        rig.run("""{"action": "append_text", "params": {"text": "有字"}}""")
        assertTrue(rig.one("""{"action": "clear_text"}""").ok)
        assertEquals("", rig.screen)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "clear_text", "params": {"all": true}}""").code)
    }

    @Test
    fun `字号超出范围时调到最近的允许值 并如实说明`() {
        val rig = Rig(limits = Limits(minFontSize = 10, maxFontSize = 30))
        val big = rig.one("""{"action": "set_font_size", "params": {"size": 200}}""")
        assertEquals(mapOf("size" to 30, "requested_size" to 200, "clamped" to true), big.data)
        assertEquals(30, rig.body.fontSize)
        val small = rig.one("""{"action": "set_font_size", "params": {"size": 2}}""")
        assertEquals(10, small.data!!["size"])
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "set_font_size", "params": {"size": 12.5}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "set_font_size", "params": {"size": 0}}""").code)
    }

    @Test
    fun `改颜色只影响之后的字 颜色统一成小写`() {
        val rig = Rig()
        rig.run(
            """[{"action": "append_text", "params": {"text": "绿"}},
                {"action": "set_text_color", "params": {"color": "#FFAA00"}},
                {"action": "append_text", "params": {"text": "橙"}}]"""
        )
        assertEquals("#ffaa00", rig.results[1].data!!["color"])
        val her = rig.body.transcript.snapshot().filter { it.voice == Voice.HER }
        assertEquals("#b8e6bd", her.first().style!!.color)
        assertEquals("#ffaa00", her.last().style!!.color)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "set_text_color", "params": {"color": "orange"}}""").code)
    }
}

class WindowActionsTest {

    @Test
    fun `移动到指定位置`() {
        val rig = Rig()
        val result = rig.one("""{"action": "move_window", "params": {"x": 20, "y": 30}}""")
        assertEquals(mapOf("x" to 20, "y" to 30, "requested_x" to 20, "requested_y" to 30, "clamped" to false), result.data)
        assertEquals(20 to 30, rig.window.x to rig.window.y)
    }

    @Test
    fun `移不出屏幕 实际到了哪里如实说`() {
        val rig = Rig()
        val result = rig.one("""{"action": "move_window", "params": {"x": 5000, "y": -300}}""")
        assertTrue(result.ok, "超出范围是调整，不是整条作废")
        assertEquals(400 - 280, result.data!!["x"])
        assertEquals(0, result.data!!["y"])
        assertEquals(true, result.data!!["clamped"])
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "move_window", "params": {"x": 1000000, "y": 0}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "move_window", "params": {"x": 1.5, "y": 0}}""").code)
    }

    @Test
    fun `调整大小 不小于最小 不大于屏幕和用户设的上限`() {
        val rig = Rig(limits = Limits(maxWindowWidth = 350, maxWindowHeight = 4000))
        val ok = rig.one("""{"action": "resize_window", "params": {"width": 300, "height": 240}}""")
        assertEquals(300 to 240, rig.window.width to rig.window.height)
        assertEquals(false, ok.data!!["clamped"])

        val tiny = rig.one("""{"action": "resize_window", "params": {"width": 5, "height": 5}}""")
        assertEquals(160, tiny.data!!["width"])
        assertEquals(100, tiny.data!!["height"])
        assertEquals(true, tiny.data!!["clamped"])

        val huge = rig.one("""{"action": "resize_window", "params": {"width": 9000, "height": 9000}}""")
        assertEquals(350, huge.data!!["width"], "用户设的上限")
        assertEquals(800, huge.data!!["height"], "屏幕的高度")
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "resize_window", "params": {"width": 0, "height": 100}}""").code)
    }

    @Test
    fun `变大以后会伸出屏幕的话 一并挪回屏幕里`() {
        val rig = Rig()
        rig.window.x = 300
        rig.window.y = 700
        rig.one("""{"action": "resize_window", "params": {"width": 300, "height": 300}}""")
        assertEquals(100 to 500, rig.window.x to rig.window.y)
    }

    @Test
    fun `窗口动画做完才算完成 后面的动作等着`() {
        val rig = Rig()
        rig.window.slowAnimation = true
        rig.submit("""[{"action": "move_window", "params": {"x": 0, "y": 0}}, {"action": "append_text", "params": {"text": "到了"}}]""")
        rig.main.runDue()
        assertEquals(listOf("move_window"), rig.started)
        assertTrue(rig.results.isEmpty())
        rig.window.finishAnimation()
        rig.window.slowAnimation = false
        rig.settle()
        assertEquals(listOf("move_window", "append_text"), rig.started)
        assertEquals(0 to 0, rig.results[0].data!!["x"] to rig.results[0].data!!["y"])
    }

    @Test
    fun `动画做到一半被取消 动画停下 不再报完成`() {
        val rig = Rig()
        rig.window.slowAnimation = true
        rig.submit("""{"action": "resize_window", "params": {"width": 300, "height": 300}}""")
        rig.main.runDue()
        rig.body.setPaused(true)
        assertEquals(1, rig.window.animationsStopped)
        assertEquals(Codes.CANCELLED_BY_PAUSE, rig.results.single().code)
        rig.window.finishAnimation()
        assertEquals(1, rig.results.size)
    }

    @Test
    fun `透明度太低时提到允许的最低值`() {
        val rig = Rig(limits = Limits(minOpacity = 0.3))
        val low = rig.one("""{"action": "set_opacity", "params": {"opacity": 0}}""")
        assertEquals(0.3, low.data!!["opacity"])
        assertEquals(true, low.data!!["clamped"])
        assertEquals(0.3, rig.window.alpha, "窗口不会完全看不见")

        val fine = rig.one("""{"action": "set_opacity", "params": {"opacity": 0.756}}""")
        assertEquals(0.76, fine.data!!["opacity"])
        assertEquals(false, fine.data!!["clamped"])
        assertTrue(rig.one("""{"action": "set_opacity", "params": {"opacity": 1}}""").ok)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "set_opacity", "params": {"opacity": 1.5}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "set_opacity", "params": {"opacity": "half"}}""").code)
    }

    @Test
    fun `她自己收起 再自己打开`() {
        val rig = Rig()
        val hidden = rig.one("""{"action": "hide_window"}""")
        assertEquals(mapOf("visible" to false, "changed" to true), hidden.data)
        assertFalse(rig.window.visible)
        assertEquals(false, rig.one("""{"action": "hide_window"}""").data!!["changed"], "已经收着，再收一次什么都不做")

        val shown = rig.one("""{"action": "show_window"}""")
        assertEquals(mapOf("visible" to true, "changed" to true), shown.data)
        assertEquals(false, rig.one("""{"action": "show_window"}""").data!!["changed"])
    }

    @Test
    fun `用户亲手收起的窗口 她打不开`() {
        val rig = Rig()
        rig.window.visible = false
        rig.window.hiddenByUser = true
        val result = rig.one("""{"action": "show_window"}""")
        assertEquals(Status.DENIED, result.status)
        assertEquals(Codes.USER_CLOSED_WINDOW, result.code)
        assertFalse(rig.window.visible)
    }

    @Test
    fun `除非用户明确开了允许重新出现`() {
        val rig = Rig(limits = Limits(allowReappearAfterUserClose = true))
        rig.window.visible = false
        rig.window.hiddenByUser = true
        assertTrue(rig.one("""{"action": "show_window"}""").ok)
        assertTrue(rig.window.visible)
    }

    @Test
    fun `用户在设置里打开 允许重新出现 当场生效 关掉又不行了`() {
        val rig = Rig()
        rig.window.visible = false
        rig.window.hiddenByUser = true
        rig.permissions.setAllowReappear(true)
        assertTrue(rig.permissions.limits.allowReappearAfterUserClose)
        assertTrue(rig.one("""{"action": "show_window"}""").ok)
        assertTrue(rig.window.visible)

        rig.window.visible = false
        rig.window.hiddenByUser = true
        rig.permissions.setAllowReappear(false)
        assertEquals(Codes.USER_CLOSED_WINDOW, rig.one("""{"action": "show_window"}""").code)
        assertFalse(rig.window.visible)
        assertEquals(Limits().maxWindowWidth, rig.permissions.limits.maxWindowWidth, "别的上限不跟着变")
    }

    @Test
    fun `收起以后用户找不回来的话 不许收`() {
        val rig = Rig(recoverable = false)
        val result = rig.one("""{"action": "hide_window"}""")
        assertEquals(Status.DENIED, result.status)
        assertEquals(Codes.NO_WAY_BACK, result.code)
        assertTrue(rig.window.visible)
    }

    @Test
    fun `她收起的窗口被用户连着打开三次 过一阵才能再收`() {
        val rig = Rig()
        rig.main.advance(10 * 60_000)
        val now = rig.main.now / 1000.0
        rig.window.reversals = listOf(now - 100, now - 50)
        assertTrue(rig.one("""{"action": "hide_window"}""").ok, "两次还可以")
        rig.window.visible = true

        rig.window.reversals = listOf(now - 100, now - 50, now - 5)
        val refused = rig.one("""{"action": "hide_window"}""")
        assertEquals(Status.DENIED, refused.status)
        assertEquals(Codes.USER_REOPENED, refused.code)
        assertTrue("30 分钟" in refused.message, refused.message)
        assertTrue(rig.window.visible)

        rig.main.advance(31 * 60_000)
        assertTrue(rig.one("""{"action": "hide_window"}""").ok, "过了半小时又可以")
    }
}

class BodyLanguageTest {

    @Test
    fun `抖两下 左右各一下 最后回到原处`() {
        val rig = Rig()
        val result = rig.one("""{"action": "wiggle"}""")
        assertEquals(mapOf("kind" to "shake", "times" to 2), result.data)
        assertEquals(
            listOf(112 to 500, 88 to 500, 112 to 500, 88 to 500, 100 to 500, 100 to 500),
            rig.window.moves,
        )
        assertEquals(100 to 500, rig.window.x to rig.window.y)
        assertEquals(5 * WIGGLE_STEP_MS, result.durationMs, "不是一下子做完的")
    }

    @Test
    fun `跳三下 往上再回来`() {
        val rig = Rig()
        rig.one("""{"action": "wiggle", "params": {"kind": "jump", "times": 3}}""")
        assertEquals(List(3) { listOf(100 to 480, 100 to 500) }.flatten() + listOf(100 to 500), rig.window.moves)
    }

    @Test
    fun `贴着屏幕边时往里挪一点再抖 不抖到屏幕外面`() {
        val rig = Rig()
        rig.window.x = 0
        rig.one("""{"action": "wiggle", "params": {"times": 1}}""")
        assertTrue(rig.window.moves.all { it.first >= 0 }, rig.window.moves.toString())
        assertEquals(0, rig.window.x, "做完回到原来贴边的位置")

        rig.window.moves.clear()
        rig.window.y = 0
        rig.one("""{"action": "wiggle", "params": {"kind": "jump", "times": 1}}""")
        assertTrue(rig.window.moves.all { it.second >= 0 })
        assertEquals(0, rig.window.y)
    }

    @Test
    fun `抖到一半被取消 马上回到原处`() {
        val rig = Rig()
        rig.submit("""{"action": "wiggle", "params": {"times": 5}}""")
        rig.main.runDue()
        rig.main.advance(WIGGLE_STEP_MS)
        rig.body.setPaused(true)
        assertEquals(100 to 500, rig.window.x to rig.window.y)
        val moved = rig.window.moves.size
        rig.main.advance(5_000)
        assertEquals(moved, rig.window.moves.size, "取消以后不再动")
    }

    @Test
    fun `窗口收着的时候抖不了 参数出了范围是非法参数`() {
        val rig = Rig()
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "wiggle", "params": {"times": 6}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "wiggle", "params": {"kind": "spin"}}""").code)
        rig.window.visible = false
        val result = rig.one("""{"action": "wiggle"}""")
        assertEquals(Status.INVALID, result.status)
        assertEquals(Codes.WINDOW_NOT_SHOWN, result.code)
        assertTrue(rig.window.moves.isEmpty())
    }

    @Test
    fun `喊一句 用大字整句出现 喊完字号回到原来的`() {
        val rig = Rig(limits = Limits(maxShoutFontSize = 80))
        rig.run("""{"action": "set_font_size", "params": {"size": 15}}""")
        val result = rig.one("""{"action": "shout", "params": {"text": "  喂！  "}}""")
        assertEquals(
            mapOf("characters" to 2, "size" to 80, "requested_size" to null, "clamped" to false, "font_size_after" to 15),
            result.data,
        )
        assertEquals("喂！", rig.screen)
        assertEquals(80, rig.body.transcript.snapshot().single().style!!.fontSize)
        assertEquals(15, rig.body.fontSize)

        rig.run("""{"action": "append_text", "params": {"text": "平常的"}}""")
        assertEquals(15, rig.body.transcript.snapshot().last().style!!.fontSize)
    }

    @Test
    fun `喊的字号可以自己指定 太大的按上限`() {
        val rig = Rig(limits = Limits(maxShoutFontSize = 80))
        assertEquals(40, rig.one("""{"action": "shout", "params": {"text": "喂", "size": 40}}""").data!!["size"])
        val big = rig.one("""{"action": "shout", "params": {"text": "喂", "size": 300}}""")
        assertEquals(80, big.data!!["size"])
        assertEquals(true, big.data!!["clamped"])
    }

    @Test
    fun `喊的话只能是一行 最多四十个字`() {
        val rig = Rig()
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "shout", "params": {"text": "一\n二"}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "shout", "params": {"text": "   "}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "shout", "params": {"text": "${"啊".repeat(41)}"}}""").code)
        assertTrue(rig.one("""{"action": "shout", "params": {"text": "${"啊".repeat(40)}"}}""").ok)
    }

    @Test
    fun `喊到一半被取消 字号也要放回去`() {
        val rig = Rig()
        rig.submit("""{"action": "shout", "params": {"text": "喂"}}""")
        rig.main.runDue()
        assertEquals(64, rig.body.fontSize)
        rig.body.setPaused(true)
        assertEquals(13, rig.body.fontSize)
        assertEquals(Status.CANCELLED, rig.results.single().status)
        assertEquals("", rig.screen)
    }
}

class WaitAndObserveTest {

    @Test
    fun `等待不阻塞 到时间才完成 后面的动作等着`() {
        val rig = Rig()
        rig.submit("""[{"action": "wait", "params": {"seconds": 1.5}}, {"action": "append_text", "params": {"text": "到点了"}}]""")
        rig.main.runDue()
        rig.main.advance(1_499)
        assertTrue(rig.results.isEmpty())
        rig.main.advance(1)
        rig.settle()
        assertEquals(1.5, rig.results[0].data!!["seconds"])
        assertEquals(1_500L, rig.results[0].durationMs)
        assertEquals("到点了", rig.screen)
    }

    @Test
    fun `等待时间超过用户设的上限时拒绝`() {
        val rig = Rig(limits = Limits(maxWaitSeconds = 10.0))
        val result = rig.one("""{"action": "wait", "params": {"seconds": 11}}""")
        assertEquals(Codes.OUT_OF_RANGE, result.code)
        assertTrue("上限 10 秒" in result.message, result.message)
        assertTrue(rig.one("""{"action": "wait", "params": {"seconds": 0}}""").ok)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "wait", "params": {"seconds": -1}}""").code)
        assertEquals(Codes.INVALID_PARAMS, rig.one("""{"action": "wait", "params": {"seconds": 99999}}""").code)
    }

    @Test
    fun `观察自己 看到的是真实的状态和实际允许的范围`() {
        val rig = Rig(limits = Limits(maxWindowWidth = 350, maxWindowHeight = 4000, minOpacity = 0.4))
        rig.run("""[{"action": "set_font_size", "params": {"size": 18}}, {"action": "set_opacity", "params": {"opacity": 0.5}}]""")
        val data = rig.one("""{"action": "observe_body"}""").data!!

        @Suppress("UNCHECKED_CAST")
        val body = data["body"] as Map<String, Any?>
        @Suppress("UNCHECKED_CAST")
        val window = body["window"] as Map<String, Any?>
        assertEquals("terminal", body["body_type"])
        assertEquals(18, body["font_size"])
        assertEquals("#b8e6bd", body["text_color"])
        assertEquals(false, body["paused"])
        assertEquals(
            mapOf("x" to 100, "y" to 500, "width" to 280, "height" to 210, "visible" to true, "opacity" to 0.5, "hidden_by_user" to false),
            window,
        )
        assertEquals(mapOf("x" to 0, "y" to 0, "width" to 400, "height" to 800), data["screen"])

        @Suppress("UNCHECKED_CAST")
        val limits = data["limits"] as Map<String, Any?>
        assertEquals(160, limits["min_width"])
        assertEquals(350, limits["max_width"], "用户设的上限比屏幕窄")
        assertEquals(800, limits["max_height"], "屏幕的高度比用户设的上限小")
        assertEquals(0.4, limits["min_opacity"])
        assertTrue("dp" in (data["units"] as String))
    }

    @Test
    fun `观察的结果写得成 JSON`() {
        val rig = Rig()
        val text = ati.core.json.Json.write(rig.one("""{"action": "observe_body"}""").toMap())
        assertTrue("\"hidden_by_user\":false" in text)
    }
}
