package ati.core.actions

import ati.core.FakeMain
import ati.core.body.ScreenArea
import ati.core.body.TerminalBody
import ati.core.body.WindowController
import ati.core.body.WindowState
import ati.core.log.Logs
import ati.core.log.Record
import ati.core.log.Sink

/** 测试用的假窗口：记着自己的位置、大小，照做，不画任何东西。 */
class FakeWindow(var area: ScreenArea = ScreenArea(0, 0, 400, 800)) : WindowController {
    var x = 100
    var y = 500
    var width = 280
    var height = 210
    var visible = true
    var alpha = 1.0
    var hiddenByUser = false
    var minimum = 160 to 100
    var reversals = listOf<Double>()

    /** 每一次 move 到了哪儿。 */
    val moves = mutableListOf<Pair<Int, Int>>()

    /** 为真时动画不马上结束，要等测试调用 [finishAnimation]。 */
    var slowAnimation = false
    private var pending: (() -> Unit)? = null
    var animationsStopped = 0

    override fun showPassive() {
        visible = true
    }

    override fun hide() {
        visible = false
    }

    override fun resize(width: Int, height: Int) {
        this.width = width
        this.height = height
    }

    override fun move(x: Int, y: Int) {
        this.x = x
        this.y = y
        moves.add(x to y)
    }

    override fun animateGeometry(x: Int, y: Int, width: Int, height: Int, onFinished: () -> Unit): () -> Unit {
        if (!slowAnimation) return super.animateGeometry(x, y, width, height, onFinished)
        pending = {
            resize(width, height)
            move(x, y)
            onFinished()
        }
        return {
            pending = null
            animationsStopped++
        }
    }

    fun finishAnimation() {
        val run = pending
        pending = null
        run?.invoke()
    }

    override fun setOpacity(opacity: Double) {
        alpha = opacity
    }

    override fun minimumSize(): Pair<Int, Int> = minimum

    override fun workArea(): ScreenArea = area

    override fun state(): WindowState = WindowState(x, y, width, height, visible, alpha, hiddenByUser)

    override fun hideReversals(): List<Double> = reversals
}

/** 一整套：身体、假窗口、假主线程、权限、执行器，并把每条结果记下来。 */
class Rig(
    limits: Limits = Limits(),
    table: Map<String, Boolean> = DEFAULT_PERMISSIONS,
    recoverable: Boolean = true,
    cps: Double = 10.0,
) {
    val main = FakeMain()
    val records = mutableListOf<Record>()
    val logs = Logs().apply { addSink(Sink { records.add(it) }) }
    val window = FakeWindow()
    val body = TerminalBody(defaultCps = cps).also { it.windowController = window }
    val permissions = PermissionManager(table, limits, clockSeconds = { main.now / 1000.0 })
    val registry = buildDefaultRegistry()
    val executor = ActionExecutor(registry, permissions, body, main, logs.logger("ati.actions")) { recoverable }

    val results = mutableListOf<ActionResult>()
    val started = mutableListOf<String>()
    val batches = mutableListOf<Pair<Int, List<ActionResult>>>()
    var idleCount = 0

    init {
        executor.addListener(object : ActionExecutor.Listener {
            override fun actionStarted(batchId: Int, index: Int, action: String) {
                started.add(action)
            }

            override fun actionFinished(result: ActionResult) {
                results.add(result)
            }

            override fun batchFinished(batchId: Int, results: List<ActionResult>) {
                batches.add(batchId to results)
            }

            override fun idle() {
                idleCount++
            }
        })
    }

    /** 提交一份 JSON 写的指令。 */
    fun submit(json: String): Int = executor.submit(parseActionPayload(json))

    /** 提交并一直跑到全部做完（字打完、等待等完）。返回这一批的结果。 */
    fun run(json: String): List<ActionResult> {
        val batch = submit(json)
        settle()
        return batches.last { it.first == batch }.second
    }

    /** 只跑一条，返回它的结果。 */
    fun one(json: String): ActionResult = run(json).single()

    /** 一直跑到执行器闲下来：主线程上的事做掉，字打完，钟往前拨。 */
    fun settle() {
        var guard = 0
        while (true) {
            main.runDue()
            while (body.wantsTicks) body.tick(250.0)
            main.runDue()
            if (!executor.isBusy && !body.wantsTicks) return
            if (body.isPaused) return
            main.advance(50)
            check(guard++ < 200_000) { "一直没闲下来" }
        }
    }

    val screen: String get() = body.transcript.plainText()
}
