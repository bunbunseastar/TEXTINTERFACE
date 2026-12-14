package ati.app

import ati.core.agent.EVENT_CAMERA_CLOSED
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.KeyguardManager
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import ati.app.body.TerminalWindow
import ati.core.Cancellable
import ati.core.MainThread
import ati.core.actions.ActionExecutor
import ati.core.actions.DEFAULT_PERMISSIONS
import ati.core.actions.INTERACTION_PERMISSIONS
import ati.core.actions.registerInteractionActions
import ati.core.actions.Limits
import ati.core.actions.PermissionManager
import ati.core.actions.buildDefaultRegistry
import ati.core.actions.ActionRegistry
import ati.core.agent.Agent
import ati.core.agent.AgentConfig
import ati.core.agent.CapabilityManager
import ati.core.agent.EVENT_DESCRIPTIONS
import ati.core.agent.RunStats
import ati.core.agent.EVENT_WINDOW_CLICKED
import ati.core.agent.EVENT_WINDOW_PRESSED
import ati.core.agent.EVENT_WINDOW_RESTORED
import ati.core.agent.EVENT_WINDOW_SHAKEN
import ati.core.agent.EVENT_WOKE_UP
import ati.core.agent.Event
import ati.core.agent.FEEL_EMOTION
import ati.core.agent.PROMPT_TENDENCIES
import ati.core.agent.SCHEDULE_WAKE
import ati.core.agent.Scheduler
import ati.core.agent.Turn
import ati.core.body.PastLine
import ati.core.body.ShakeDetector
import ati.core.body.TerminalBody
import ati.core.body.Voice
import ati.core.body.describeRestored
import ati.core.emotion.EmotionService
import ati.core.emotion.GO_TO_SLEEP
import ati.core.emotion.PHONE_SHAKEN
import ati.core.emotion.RestSettings
import ati.core.emotion.SLEEP_PERMISSIONS
import ati.core.emotion.Slumber
import ati.core.emotion.parseTendencies
import ati.core.emotion.registerSleepAction
import ati.core.emotion.savedAsleep
import ati.core.llm.MockProvider
import ati.core.llm.ModelRunner
import ati.core.llm.describeChoice
import ati.core.agent.Naming
import ati.core.agent.PROMPT_MEMORY_EXTRACTION
import ati.core.agent.loadPrompt
import ati.core.memory.ConsolidationSettings
import ati.core.memory.FOLLOW_UP_ACTIONS
import ati.core.memory.MemoryConsolidator
import ati.core.memory.MEMORY_ACTION_NAMES
import ati.core.memory.MEMORY_PERMISSIONS
import ati.core.memory.SqlError
import ati.core.memory.double
import ati.core.memory.TaskReminders
import ati.core.memory.registerMemoryActions
import ati.core.memory.rememberNaming
import ati.core.memory.string
import ati.core.persona.parseLore
import ati.core.log.Logger
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * 她「在」的时候一直跑着的后台服务。
 *
 * 它拥有她的身体（文字窗口）、动作执行器、Agent、调度器和模型后端，并挂着通知栏里那条常驻通知。
 * 调度器决定她什么时候自己醒来（间隔、每天的次数、免打扰都在「自主活动」页里设）；
 * 屏幕关着或者锁着的时候不叫醒她，等用户解锁再说——所以这里要听屏幕亮灭、解锁这三样系统广播
 * （不需要任何权限，也不用闹钟、不用唤醒锁：不会为了她把睡着的手机叫醒）。
 * 用哪个模型、用哪份人设，按用户在「模型」「人设」两页里的设置来；设置改了马上生效，不用重开。
 * 她的情绪（程序按发生的事和时间算）和睡觉（她自己用动作去睡）也在这里接上：睡着时不叫醒她，
 * 用户发的话先收着；她睡着、屏幕又亮着的时候才听手机的加速度，用来认「摇了摇手机」（不需要任何权限）。
 * 用户的每一个操作——打开/收起窗口、暂停/继续、退出——都是发一个指令到这里来。
 *
 * 规矩：
 * - 用户收起了窗口，程序不许自己再打开（[Prefs.hiddenByUser]）。
 * - 用户点了退出就真的退出：停掉一切，不留后台，不自己再起来。
 */
class BodyService : Service() {

    private lateinit var log: Logger
    private lateinit var prefs: Prefs
    private lateinit var status: Status
    private lateinit var body: TerminalBody
    private lateinit var agent: Agent
    private lateinit var scheduler: Scheduler
    private lateinit var power: PowerManager
    private lateinit var keyguard: KeyguardManager
    private lateinit var executor: ActionExecutor
    private lateinit var registry: ActionRegistry
    private lateinit var permissions: PermissionManager
    private lateinit var window: TerminalWindow
    private lateinit var modelThread: ExecutorService
    private lateinit var memory: MemoryHub
    private lateinit var reminders: TaskReminders
    private lateinit var memoryThread: ExecutorService
    private lateinit var consolidator: MemoryConsolidator
    private lateinit var capabilities: CapabilityManager
    private lateinit var emotion: EmotionService
    private lateinit var slumber: Slumber

    /** 这次运行的数（主界面的「运行状态」）；服务起来时从零开始 */
    private val runStats = RunStats()
    private lateinit var sensors: SensorManager

    /** 正在启动：这时发现她该醒了，就和「程序启动」那一次一起告诉她，不另外叫一次。 */
    private var startingUp = false

    /** 她睡着、屏幕亮着的时候才听：用户摇没摇手机 */
    private var shakeListening = false
    private val shakes = ShakeDetector()
    private val shakeListener = object : SensorEventListener {
        override fun onSensorChanged(event: SensorEvent) {
            val values = event.values
            if (values.size < 3) return
            if (shakes.feed(values[0].toDouble(), values[1].toDouble(), values[2].toDouble(), SystemClock.elapsedRealtime())) {
                onPhoneShaken()
            }
        }

        override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}
    }
    private val capabilityListener = CapabilityManager.Listener { onCapabilitiesChanged() }

    /** 现在这份人设里的称呼（整理记忆时用） */
    private var naming = Naming()

    /** remember 的说明里那一句「记下的内容里怎么称呼双方」：跟着现在的人设走 */
    private var memoryNaming = ""

    private val handler = Handler(Looper.getMainLooper())
    private var ticking = false
    private var lastTick = 0L
    private var exiting = false

    /** 这次服务起来以后，第一个指令处理过没有（用来分清「用户打开的」和「被系统拉起来的」）。 */
    private var started = false

    /** 上一次看的时候，用户是不是「在」：屏幕亮着并且解了锁。 */
    private var lastPresent = true

    private val presenceReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = checkPresence()
    }

    /** 动作系统用的「主线程」和钟。钟是只增不减的那一个，手机睡着的时间也算。 */
    private val mainThread = object : MainThread {
        override fun post(task: () -> Unit) {
            handler.post(task)
        }

        override fun postDelayed(delayMs: Long, task: () -> Unit): Cancellable {
            val runnable = Runnable(task)
            handler.postDelayed(runnable, delayMs)
            return Cancellable { handler.removeCallbacks(runnable) }
        }

        override fun nowMs(): Long = SystemClock.elapsedRealtime()
    }

    private val tick = object : Runnable {
        override fun run() {
            val now = SystemClock.uptimeMillis()
            val elapsed = now - lastTick
            lastTick = now
            body.tick(elapsed.toDouble())
            if (body.wantsTicks) {
                handler.postDelayed(this, TICK_MS)
            } else {
                ticking = false
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val app = application as AtiApp
        log = app.logs.logger("ati.service")
        prefs = app.prefs
        status = app.status

        body = TerminalBody()
        modelThread = Executors.newSingleThreadExecutor { task -> Thread(task, "ati-model") }
        val runner = ModelRunner(worker = modelThread, main = { task -> handler.post(task) })
        // 窗口建好的同时就把「怎么动窗口」接到身体上了
        window = TerminalWindow(
            this, body, prefs, app.logs.logger("ati.window"),
            nowSeconds = { mainThread.nowMs() / 1000.0 },
            onHideRequested = ::hideByUser,
            onVisibilityChanged = ::refresh,
            onGesture = ::onGesture,
        )

        power = getSystemService(PowerManager::class.java)
        keyguard = getSystemService(KeyguardManager::class.java)
        sensors = getSystemService(SensorManager::class.java)
        lastPresent = userPresent()

        // 人设和记忆：记忆库跟着人设走，打开现在这份人设的那一份。打不开也照常起来，只是这一次什么都记不下来
        val persona = loadPersona(app)
        memory = app.memory
        memory.ensureOpen(slotOf(persona))
        memory.autoBackup()
        memory.beginSession(prefs.modelChoice().service)
        memoryNaming = namingFor(persona)

        // 情绪和睡觉：数是程序按发生的事和时间算的，记在记忆库里；睡不睡由她自己用动作决定
        capabilities = app.capabilities
        emotion = EmotionService({ memory.store }, app.logs.logger("ati.emotion"), mainThread)
        slumber = Slumber(
            { memory.store }, emotion, mainThread, app.logs.logger("ati.slumber"),
            settings = { RestSettings(remindWhenOnlySaid = prefs.remindWhenOnlySaid) },
            available = { permissions.isEnabled(GO_TO_SLEEP) },
            notify = { body.showNotice(it) },
            names = { listOf(naming.userName) },
        )
        slumber.shakeWakes = { prefs.shakeToWake }
        emotion.rest = slumber::restMode
        emotion.extraSections = slumber::sections
        emotion.presence = { userPresent() }
        emotion.tendencies = tendenciesFor()
        // 程序关着的那段时间算进去（她是睡着的时候被关掉的、还没到点，就不算「好久不见」）
        emotion.onStartup(asleep = savedAsleep(memory.store, System.currentTimeMillis() / 1000.0))

        // 动作系统：她做的每一件事都从这里过——先看格式、认不认识、许不许、数值对不对、是不是太频繁
        registry = buildDefaultRegistry()
        // 记忆：记住、回想、了结一件事。记忆库打不开的时候，这三个动作不开放给她
        registerMemoryActions(registry, { memory.service }) { memoryNaming }
        registerSleepAction(registry, slumber)
        // 给选项、画小图（L2）
        registerInteractionActions(registry)
        val table = (DEFAULT_PERMISSIONS + MEMORY_PERMISSIONS + SLEEP_PERMISSIONS + INTERACTION_PERMISSIONS)
            .mapValues { (action, allowed) -> prefs.actionAllowed(action) ?: allowed }
        // 「她可以把你收起的窗口自己叫出来」默认关着，用户在主界面明确打开了才行
        permissions = PermissionManager(
            table, Limits(allowReappearAfterUserClose = prefs.allowReappear), clockSeconds = { mainThread.nowMs() / 1000.0 },
        )
        // 一个动作要同时被这张表允许、并且作为能力开放（「能力」页），她才用得了
        permissions.setGrantedCheck { capabilities.isGranted(it) && (it !in MEMORY_ACTION_NAMES || memory.service != null) }
        executor = ActionExecutor(
            registry, permissions, body, mainThread, app.logs.logger("ati.actions"),
            // 手机上收起以后总找得回来：点桌面图标，或者通知里的「打开窗口」
            windowRecoverable = { true },
        )

        // 调度器：没有人理她的时候，什么时候叫醒她。屏幕关着或者锁着就不叫；她睡着了也不叫
        scheduler = Scheduler(
            body, prefs.autonomySettings(), mainThread, app.logs.logger("ati.scheduler"),
            store = prefs.autonomyStore, present = ::userPresent,
            // 她用了 recall 之后，过几秒再叫醒她一次看结果
            followUpActions = FOLLOW_UP_ACTIONS,
            asleep = { slumber.asleep },
            canSchedule = { permissions.isGranted(SCHEDULE_WAKE) },
            mayReappear = { permissions.limits.allowReappearAfterUserClose },
        )

        // 模型：按用户的设置来。用不了的时候退回测试后端，并在窗口里说明原因
        val backend = buildBackend(app)
        agent = Agent(
            body, backend.provider, runner, app.logs.logger("ati.agent"), executor,
            builderFor(persona), mainThread, config = AgentConfig.phone(),
        )
        // 她睡着的时候，用户发的话先收着；她说了去睡却没带动作，把这件事告诉她一次
        agent.sleepGate = { slumber.hold(it) }
        agent.asleep = { slumber.asleep }
        agent.reminder = slumber::onlySaidNote
        agent.waitingForDesktop = { app.desktopLink.waitingForDesktop }
        agent.userInput = { app.desktopLink.take(); emotion.onUserMessage() }
        agent.userShowed = { app.desktopLink.take(); emotion.onUserShowed() }
        // 空闲时整理记忆：单独的一次模型调用，走自己的线程，不和她回话抢
        memoryThread = Executors.newSingleThreadExecutor { task -> Thread(task, "ati-memory") }
        consolidator = MemoryConsolidator(
            store = { memory.store },
            settings = { ConsolidationSettings(enabled = prefs.memoryConsolidate) },
            // 每次现造一个后端（和她回话用的是同一家、同一个模型）；测试后端不是模型，不整理
            provider = { buildBackend(app).provider.takeIf { it !is MockProvider } },
            prompt = { loadPrompt(PROMPT_MEMORY_EXTRACTION, naming) },
            naming = { naming },
            runner = ModelRunner(worker = memoryThread, main = { task -> handler.post(task) }),
            main = mainThread,
            log = app.logs.logger("ati.memory"),
            // 她在想、在做动作、暂停着、屏幕关着或者正在退出的时候，都不整理
            quiet = { !agent.isBusy && !body.isPaused && userPresent() && !exiting && !shutDownDone },
        )
        memory.turnSource = { agent.currentTurn }
        reminders = TaskReminders({ memory.store }, scheduler::publish, mainThread, app.logs.logger("ati.memory"))
        scheduler.onWake = agent::wake
        scheduler.addListener(app.wakeJournal)
        agent.autonomyGate = { scheduler.blockedReason() }
        agent.observations = scheduler::takePending
        agent.addListener(runStats)
        agent.addListener(object : Agent.Listener {
            override fun requestSent(turn: Turn) = scheduler.recordCall(turn)

            override fun turnFinished(turn: Turn) {
                // 先存档，再排下一次：这一轮说了什么、做了什么，都记进记忆库
                val eventId = memory.service?.recordTurn(turn)
                // 这一轮对情绪的影响（动作没成、说了几段话、她自己说的心情），连到刚存的那一次事件上
                emotion.onTurn(turn, feelings = permissions.isGranted(FEEL_EMOTION), eventId = eventId)
                app.wakeJournal.turnFinished(turn)
                scheduler.onTurnFinished(turn)
                if (eventId != null) app.desktopLink.turnSaved()
                // 过一会儿（她闲下来以后）看看要不要整理记忆
                consolidator.scheduleCheck()
            }
        })
        app.scheduler = scheduler
        app.emotion = emotion
        app.slumber = slumber
        app.desktopLink.start(persona)
        slumber.addListener(object : Slumber.Listener {
            override fun changed() = onSlumberChanged()

            override fun woke(reason: String, details: List<String>, held: List<String>) = onWoke(details, held)
        })
        capabilities.addListener(capabilityListener)
        log.info("能力：${capabilities.describe()}")
        val screen = IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_ON)
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_USER_PRESENT)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // 只收系统发的这三样，别的应用发不进来
            registerReceiver(presenceReceiver, screen, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(presenceReceiver, screen)
        }
        app.actionDesk = ActionDesk(registry, permissions, executor, body, prefs, app.logs.logger("ati.test"))
        app.brain = object : AtiApp.Brain {
            override fun modelChanged() = reloadModel()

            override fun personaChanged() = reloadPersona()

            override fun memoryReplaced(cleared: Boolean) = onMemoryReplaced(cleared)

            override fun consolidationChanged() {
                log.info("空闲时自动整理记忆：${if (prefs.memoryConsolidate) "开" else "关"}")
                consolidator.scheduleCheck()
            }

            override fun consolidateNow(): String = consolidator.runNow()

            override fun consolidationStatus() = Triple(consolidator.callsToday(), consolidator.lastResult, consolidator.isRunning)

            override fun reappearChanged() {
                permissions.setAllowReappear(prefs.allowReappear)
                log.info("她可以把用户收起的窗口自己叫出来：${if (prefs.allowReappear) "允许" else "不允许"}")
                // 收着的时候换了开关：她醒不醒跟着变
                scheduler.reappearChanged()
            }

            override fun shakeChanged() {
                log.info("摇手机能叫醒她：${if (prefs.shakeToWake) "开" else "关"}")
                updateShakeListening()
            }

            override fun runStats(): List<String> = runStats.describe()

            override fun showed(event: Event, note: String, what: String) {
                log.info("用户给她看了一样东西（附的话 ${note.length} 个字符）")
                // 窗口里记一笔「给她看了什么」，不然只看得到她的回应、对不上是对什么说的
                body.showNotice(getString(R.string.notice_showed, what))
                if (note.isBlank()) {
                    agent.onUserShowed(event, "")
                } else {
                    // 附了话：和在窗口里打字一样显示出来、交给她，这件事一并告诉她
                    agent.carry(event)
                    body.userSays(note)
                }
            }

            override fun looked() = runStats.looked()

            override fun glanceBlocked(): String? = when {
                body.isPaused -> getString(R.string.camera_blocked_paused)
                slumber.asleep -> getString(R.string.camera_blocked_asleep)
                else -> null
            }

            override fun cameraOpened(seconds: String) {
                log.info("摄像头开了（每 $seconds 秒看一眼）")
                body.showNotice(getString(R.string.notice_camera_opened, seconds))
            }

            override fun glanced(event: Event) {
                log.info("摄像头看的一眼交给她")
                agent.onUserShowed(event, "")
            }

            override fun cameraClosed(reason: String, looks: Int) {
                log.info("摄像头关了（这一次看了 $looks 眼）")
                body.showNotice(getString(R.string.notice_camera_closed, reason))
                agent.carry(Event(EVENT_CAMERA_CLOSED, listOf(reason, "这一次一共看了 $looks 眼。")))
            }
        }

        body.addListener(object : TerminalBody.Listener {
            override fun userMessage(text: String) = agent.onUserMessage(text)

            override fun userTyping() = agent.onUserTyping()

            override fun pausedChanged(paused: Boolean) {
                agent.onPausedChanged()
                if (!paused) consolidator.scheduleCheck()
                refresh()
            }

            override fun wantsTicksChanged(wants: Boolean) = setTicking(wants)
        })

        showPastTalk()
        announceMemory()
        consolidator.scheduleCheck()
        announceBackend(backend)
        announcePersona(persona, changed = false)

        createChannel()
        // 上一次是睡着的时候停下的：没到时间就接着睡；已经过了时间就算自己醒了
        startingUp = true
        try {
            slumber.resume()
        } finally {
            startingUp = false
        }
        onSlumberChanged()
        log.info("后台服务起来了")
    }

    // ---- 情绪和睡觉 ----

    /** 情绪倾向（内置的那份提示词按段分开）。读不了就不附，不影响别的。 */
    private fun tendenciesFor(): Map<String, String> = try {
        parseTendencies(loadPrompt(PROMPT_TENDENCIES, naming))
    } catch (error: Exception) {
        log.error("情绪倾向读不了，这一次不附", error)
        emptyMap()
    }

    /** 她睡着了或者醒了，或者收着的消息变了：窗口顶上、通知、主界面跟着变；要不要听摇手机也跟着变。 */
    private fun onSlumberChanged() {
        if (shutDownDone) return
        window.showAsleep(slumber.asleep)
        updateShakeListening()
        scheduler.statusMayHaveChanged()
        refresh()
        status.touch()
    }

    /** 她醒了：把事实告诉她。睡着时收着的用户消息，现在当作用户消息交给她。 */
    private fun onWoke(details: List<String>, held: List<String>) {
        if (shutDownDone) return
        val event = Event(EVENT_WOKE_UP, details, System.currentTimeMillis())
        when {
            held.isNotEmpty() -> {
                agent.carry(event)
                agent.handleHeldMessages(held)
            }
            // 程序刚启动（她在程序关着的时候睡到了时间）：和「程序启动」那一次一起告诉她
            startingUp -> scheduler.publish(event)
            else -> scheduler.wakeFromSleep(event)
        }
    }

    /** 只在她睡着、屏幕亮着并且解了锁的时候听加速度：别的时候不听，不费电，口袋里走路也不会把她晃醒。 */
    private fun updateShakeListening() {
        val wanted = !shutDownDone && slumber.asleep && userPresent() && prefs.shakeToWake
        if (wanted == shakeListening) return
        if (wanted) {
            val sensor = sensors.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
            if (sensor == null) {
                log.info("这台手机没有加速度传感器：摇手机弄不醒她，别的办法照常")
                return
            }
            shakes.reset()
            shakeListening = sensors.registerListener(shakeListener, sensor, SensorManager.SENSOR_DELAY_GAME)
            if (shakeListening) log.info("她睡着了：开始留意用户摇没摇手机")
        } else {
            sensors.unregisterListener(shakeListener)
            shakeListening = false
            log.info("不再留意摇手机")
        }
    }

    private fun onPhoneShaken() {
        if (shutDownDone || !slumber.asleep) return
        log.info("用户摇了手机")
        slumber.disturb(PHONE_SHAKEN)
    }

    /** 用户在主界面或者「她的情绪」页点了「叫醒她」。 */
    private fun wakeByUser() {
        if (shutDownDone) return
        if (slumber.asleep) {
            log.info("用户点了叫醒她")
            slumber.wake()
        }
    }

    /** 用户在「能力」页开放或者收回了能力。马上生效；不为这个叫醒她。 */
    private fun onCapabilitiesChanged() {
        if (shutDownDone) return
        log.info("能力改了：${capabilities.describe()}")
        scheduler.statusMayHaveChanged()
    }

    // ---- 模型和人设 ----

    /** 把现在用的模型后端记进日志；是测试后端时在窗口里说清楚（它不是她）。 */
    private fun announceBackend(backend: Backend) {
        log.info("模型后端：${backend.provider.describe()}")
        if (backend.problem != null) {
            log.warning("想用的模型后端用不了：${backend.problem}")
            body.showNotice(getString(R.string.notice_backend_fallback, describeChoice(prefs.modelChoice()), backend.problem))
        }
        if (backend.isMock) body.showNotice(getString(R.string.notice_mock_backend, MockProvider.MOCK_TAG))
    }

    /** 人设的内容不进日志：只记是哪一份、各有多长。 */
    private fun announcePersona(persona: Persona, changed: Boolean) {
        val character = persona.character
        log.info(
            "人设：${if (persona.isExample) "示例" else "用户导入的"}" +
                "（核心人格 ${character.identity?.length ?: 0} 字，另有 ${character.documents.size} 份资料，" +
                "资料库 ${parseLore(character.lore).size} 条）"
        )
        if (persona.problem != null) {
            log.warning("用户导入的人设用不了：${persona.problem}")
            body.showNotice(getString(R.string.notice_persona_fallback, persona.problem))
        } else if (changed) {
            val label = if (persona.isExample) getString(R.string.persona_example) else getString(R.string.persona_mine)
            body.showNotice(getString(R.string.notice_persona_changed, label))
        }
    }

    /** 用户在「模型」页里改了设置。对话不丢，下一句开始用新的。 */
    private fun reloadModel() {
        if (shutDownDone) return
        val backend = buildBackend(application as AtiApp)
        agent.setProvider(backend.provider)
        announceBackend(backend)
        if (!backend.isMock) {
            body.showNotice(getString(R.string.notice_backend_changed, describeChoice(prefs.modelChoice())))
        }
    }

    /**
     * 用户在「人设」页里换了人设。之前的对话是和另一个角色说的，不带过来；
     * 记忆也换成这份人设自己的那一份（原来那份留着，换回去还在）。
     */
    private fun reloadPersona() {
        if (shutDownDone) return
        val persona = loadPersona(application as AtiApp)
        val slot = slotOf(persona)
        val switched = memory.slot != slot
        if (switched) consolidator.forget()
        memory.switchTo(slot)
        (application as AtiApp).desktopLink.start(persona)
        if (switched) memory.autoBackup()
        memoryNaming = namingFor(persona)
        emotion.tendencies = tendenciesFor()
        if (switched) {
            // 情绪和睡没睡着都记在记忆库里：换了一份，就照那一份的来
            emotion.reload()
            slumber.resume()
        }
        agent.setPersona(builderFor(persona))
        consolidator.scheduleCheck()
        if (switched) {
            // 窗口里是和另一个角色说的话：收掉，换成和这一个说过的
            body.cancelOutput()
            body.clearText()
            showPastTalk()
            announceMemory()
        }
        announcePersona(persona, changed = true)
        if (switched) reminders.check()
    }

    // ---- 记忆 ----

    private fun slotOf(persona: Persona): String = if (persona.isExample) MemoryHub.SLOT_EXAMPLE else MemoryHub.SLOT_MINE

    private fun namingFor(persona: Persona): String {
        naming = persona.character.naming(fallbackName = "她")
        return rememberNaming(naming.userName, naming.selfName)
    }

    /** 这份人设给模型的上下文。会不会自动整理记忆，每次拼请求时现看。 */
    private fun builderFor(persona: Persona) = contextBuilderFor(
        persona.character, registry, permissions, scheduler::describeForModel, memory,
        consolidates = { prefs.memoryConsolidate && agent.currentProvider !is MockProvider },
        emotionStatus = emotion::describeForModel,
        desktop = { (application as AtiApp).desktopLink.archive },
    )

    /** 把上一次最后说的几句摆回窗口里（只是摆出来给用户看，她不会因为它们再被叫醒）。 */
    private fun showPastTalk() {
        val store = memory.store ?: return
        try {
            // 照当时的样子：她每一句当时的字号、颜色，用大字喊的那一句，没说完的也标出来
            val limits = permissions.limits
            val lines = store.recentWindowHistory(PAST_LINES, limits.minFontSize, limits.maxFontSize).map { line ->
                if (line.role == "user") {
                    PastLine(Voice.USER, line.text, line.at)
                } else {
                    PastLine(Voice.HER, line.text, line.at, line.fontSize, line.color, cut = !line.complete)
                }
            }
            if (lines.isEmpty()) return
            body.showPast(lines)
            body.showNotice(getString(R.string.notice_past_talk))
            body.addBlankLine()
            log.info("窗口里摆回了之前的 ${lines.size} 句话")
        } catch (error: SqlError) {
            log.error("读之前说过的话时出错", error)
        }
    }

    /** 记忆库出了要让用户知道的事：打不开、坏了已经从备份恢复…… */
    private fun announceMemory() {
        if (memory.service == null) {
            body.showNotice(getString(R.string.notice_memory_unavailable, memory.problem))
        } else if (memory.notice.isNotEmpty()) {
            body.showNotice(getString(R.string.notice_memory_recovered, memory.notice))
        }
        memory.notice = ""
    }

    /** 用户在「记忆」页里从备份恢复了记忆，或者清空了。这一次运行里说过的话也不再算数，从换过的记忆接着来。 */
    private fun onMemoryReplaced(cleared: Boolean) {
        if (shutDownDone) return
        val persona = loadPersona(application as AtiApp)
        (application as AtiApp).desktopLink.start(persona, restored = true)
        // 正在整理的那一次是照着换掉之前的记录做的，不能用了
        consolidator.forget()
        emotion.reload()
        slumber.resume()
        agent.setPersona(builderFor(persona))
        body.cancelOutput()
        body.clearText()
        if (!cleared) showPastTalk()
        body.showNotice(getString(if (cleared) R.string.notice_memory_cleared else R.string.notice_memory_restored))
        reminders.check()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // 系统要求：前台服务起来以后要马上挂出通知
        goForeground()

        val action = intent?.action
        when (action) {
            ACTION_EXIT -> {
                exit()
                return START_NOT_STICKY
            }
            ACTION_SHOW -> showByUser()
            ACTION_HIDE -> hideByUser()
            ACTION_PAUSE -> {
                if (!body.isPaused) log.info("用户点了暂停")
                body.setPaused(true)
            }
            ACTION_RESUME -> {
                if (body.isPaused) log.info("用户点了继续")
                body.setPaused(false)
            }
            ACTION_WAKE_HER -> wakeByUser()
            else -> {
                // ACTION_START，或者被系统杀掉以后重新起来（intent 为空）：
                // 回到之前的样子——用户收起过窗口，就不自己打开
                if (action == null) log.info("后台服务被系统重新启动")
                // 她自己收起来的也不动它（等她自己出来，或者用户点「打开窗口」）
                if (!prefs.hiddenByUser && !window.hiddenByHer) window.show()
            }
        }
        if (!started) {
            started = true
            (application as AtiApp).wakeJournal.started(bySystem = action == null)
            // 用户打开的：照设置叫醒她一次。被系统杀掉又拉起来的：不为这个叫她，照默认间隔接着排
            if (action == ACTION_START) scheduler.appStarted() else scheduler.restartedBySystem()
            // 有没有到了日子的事（定了日子的事项）：有就和这一次醒来一并告诉她
            reminders.check()
        }
        refresh()
        return START_STICKY
    }

    override fun onDestroy() {
        shutDown()
        log.info("后台服务停了")
        super.onDestroy()
    }

    // ---- 用户的操作 ----

    private fun showByUser() {
        val wasShown = window.isShown
        val byHer = window.hiddenByHer
        val wasHidden = prefs.hiddenByUser || byHer
        val since = window.hiddenSince
        prefs.hiddenByUser = false
        if (window.showByUser()) {
            log.info("用户打开了窗口")
            if (!wasShown && wasHidden) {
                // 窗口不见了一阵、用户又把它打开：告诉她（之前是谁收的、收了多久）
                val seconds = since?.let { mainThread.nowMs() / 1000.0 - it }
                onGesture(describeRestored(byHer, seconds, System.currentTimeMillis()))
            }
        }
    }

    /** 用户亲手动了窗口。要不要为这个叫醒她、什么时候叫，由调度器定；日志里只记是哪一种。 */
    private fun onGesture(event: Event) {
        if (shutDownDone) return
        log.info("用户动了窗口：${event.type}")
        // 她睡着了：晃、连着点、按住算弄了她一次（够了次数才醒）；别的她不知道
        if (slumber.disturb(event.type)) return
        if (event.type in FELT_WINDOW_EVENTS) {
            emotion.onUserWindow((EVENT_DESCRIPTIONS[event.type] ?: event.type).trimEnd('。'))
        }
        scheduler.publish(event)
    }

    // ---- 屏幕亮着没有 ----

    /** 用户看不看得到她：屏幕亮着，并且解了锁。 */
    private fun userPresent(): Boolean = power.isInteractive && !keyguard.isKeyguardLocked

    private fun checkPresence() {
        if (shutDownDone) return
        val present = userPresent()
        if (present == lastPresent) return
        lastPresent = present
        log.info(if (present) "屏幕亮了并且解了锁" else "屏幕关了或者锁上了")
        scheduler.onPresenceChanged(present)
        // 手机睡着的时候定时器不准：用户回来时补看一次有没有到了日子的事、她是不是该醒了
        if (present) {
            reminders.check()
            consolidator.scheduleCheck()
            slumber.checkDue()
        }
        updateShakeListening()
    }

    private fun hideByUser() {
        prefs.hiddenByUser = true
        window.hideByUser()
        log.info("用户收起了窗口")
        refresh()
    }

    private fun exit() {
        log.info("用户退出")
        exiting = true
        (application as AtiApp).wakeJournal.stopped()
        prefs.hiddenByUser = false // 下次打开程序是重新开始
        shutDown()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        status.announceExit()
    }

    private var shutDownDone = false

    private fun shutDown() {
        if (shutDownDone) return
        shutDownDone = true
        (application as AtiApp).desktopLink.stop()
        (application as AtiApp).actionDesk = null
        (application as AtiApp).brain = null
        (application as AtiApp).scheduler = null
        (application as AtiApp).emotion = null
        (application as AtiApp).slumber = null
        capabilities.removeListener(capabilityListener)
        if (shakeListening) sensors.unregisterListener(shakeListener)
        shakeListening = false
        try {
            unregisterReceiver(presenceReceiver)
        } catch (_: IllegalArgumentException) {
            // 没登记上就不用撤
        }
        reminders.close()
        consolidator.close()
        memoryThread.shutdownNow()
        scheduler.stop()
        agent.close()
        executor.shutdown()
        // 她睡没睡着、情绪停在哪儿，都已经记在记忆库里，下次起来接着
        slumber.close()
        emotion.close()
        // 这一次运行到此为止；记忆库关好（文件完整地落在盘上）
        memory.turnSource = null
        memory.endSession()
        memory.close()
        body.cancelOutput()
        setTicking(false)
        window.hide()
        modelThread.shutdownNow()
        status.update(running = false, windowShown = false, paused = false)
    }

    // ---- 逐字输出的节拍 ----

    private fun setTicking(wants: Boolean) {
        if (wants && !ticking) {
            ticking = true
            lastTick = SystemClock.uptimeMillis()
            handler.postDelayed(tick, TICK_MS)
        } else if (!wants && ticking) {
            handler.removeCallbacks(tick)
            ticking = false
        }
    }

    // ---- 常驻通知 ----

    private fun refresh() {
        if (shutDownDone) return
        status.update(
            running = true,
            windowShown = window.isShown,
            paused = body.isPaused,
            hiddenByHer = window.hiddenByHer,
            asleep = ::slumber.isInitialized && slumber.asleep,
        )
        getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, buildNotification())
    }

    private fun goForeground() {
        if (exiting) return
        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun createChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.channel_name),
            NotificationManager.IMPORTANCE_LOW, // 不响、不震、不弹出
        ).apply {
            description = getString(R.string.channel_description)
            setShowBadge(false)
        }
        getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
    }

    private fun buildNotification(): Notification {
        val paused = ::body.isInitialized && body.isPaused
        val shown = ::window.isInitialized && window.isShown
        val byHer = ::window.isInitialized && window.hiddenByHer
        val asleep = ::slumber.isInitialized && slumber.asleep

        val text = when {
            paused && shown -> getString(R.string.status_paused)
            paused -> getString(R.string.status_paused_hidden)
            asleep -> getString(R.string.status_asleep)
            shown -> getString(R.string.status_window_open)
            byHer -> getString(R.string.status_window_hidden_by_her)
            else -> getString(R.string.status_window_hidden)
        }

        val openApp = PendingIntent.getActivity(
            this, 0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val builder = Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_ati)
            .setContentTitle(getString(R.string.title))
            .setContentText(text)
            .setContentIntent(openApp)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setCategory(Notification.CATEGORY_SERVICE)
            .addAction(
                if (paused) action(1, R.string.action_resume, ACTION_RESUME)
                else action(2, R.string.action_pause, ACTION_PAUSE)
            )
            .addAction(
                if (shown) action(3, R.string.action_hide, ACTION_HIDE)
                else action(4, R.string.action_show, ACTION_SHOW)
            )
            .addAction(action(5, R.string.action_exit, ACTION_EXIT))
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            builder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
        }
        return builder.build()
    }

    private fun action(requestCode: Int, label: Int, action: String): Notification.Action {
        val intent = PendingIntent.getService(
            this, requestCode,
            Intent(this, BodyService::class.java).setAction(action),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return Notification.Action.Builder(
            Icon.createWithResource(this, R.drawable.ic_stat_ati), getString(label), intent,
        ).build()
    }

    companion object {
        const val ACTION_START = "ati.app.action.START"
        const val ACTION_SHOW = "ati.app.action.SHOW_WINDOW"
        const val ACTION_HIDE = "ati.app.action.HIDE_WINDOW"
        const val ACTION_PAUSE = "ati.app.action.PAUSE"
        const val ACTION_RESUME = "ati.app.action.RESUME"
        const val ACTION_EXIT = "ati.app.action.EXIT"
        const val ACTION_WAKE_HER = "ati.app.action.WAKE_HER"

        /** 用户亲手动窗口的这几种，算「有人来找她了」（挪一下不算） */
        private val FELT_WINDOW_EVENTS = setOf(
            EVENT_WINDOW_SHAKEN, EVENT_WINDOW_CLICKED, EVENT_WINDOW_PRESSED, EVENT_WINDOW_RESTORED,
        )

        private const val CHANNEL_ID = "body"
        private const val NOTIFICATION_ID = 1
        private const val TICK_MS = 16L

        /** 重新起来时，窗口里摆回之前的多少句话 */
        private const val PAST_LINES = 12

        /** 给后台服务发一个指令。服务没在跑的话会先把它启动起来。 */
        fun send(context: Context, action: String) {
            val intent = Intent(context, BodyService::class.java).setAction(action)
            context.startForegroundService(intent)
        }
    }
}
