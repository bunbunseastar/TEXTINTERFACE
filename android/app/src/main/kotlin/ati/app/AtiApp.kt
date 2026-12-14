package ati.app

import android.app.Application
import android.os.Build
import android.util.Log
import ati.core.agent.CapabilityManager
import ati.core.agent.Scheduler
import ati.core.agent.WakeJournal
import ati.core.agent.WakeJournalStore
import ati.core.emotion.EmotionService
import ati.core.emotion.Slumber
import ati.core.log.Level
import ati.core.log.Logs
import ati.core.log.Record
import ati.core.log.RotatingFileSink
import ati.core.log.Sink
import ati.core.log.formatRecord
import ati.core.log.installCrashLogging
import java.io.File

/**
 * 整个应用最先起来的东西：把日志接好，记一条「启动」。
 *
 * 日志写在应用自己的私有目录里（files/logs/ati.log），别的应用读不到；
 * 同时打一份到安卓的系统日志，连着电脑调试时能看到。
 */
class AtiApp : Application() {
    internal val desktopLink by lazy { DesktopLink(this) }

    lateinit var logs: Logs
        private set

    lateinit var logFile: RotatingFileSink
        private set

    lateinit var prefs: Prefs
        private set

    /** 模型服务的密钥（加密存着）。 */
    lateinit var keys: KeyVault
        private set

    /** 用户自己导入的人设。 */
    lateinit var personas: PersonaStore
        private set

    /** 她的记忆库（跟着人设走，一份人设一份）。 */
    lateinit var memory: MemoryHub
        private set

    /** 她在的时候，设置页改了模型或人设就从这里告诉后台服务，马上生效；她不在时是 null。 */
    interface Brain {
        fun modelChanged()

        fun personaChanged()

        /** 用户在「记忆」页里把记忆整个换了：从备份恢复（[cleared] 为假）或者清空（为真）。 */
        fun memoryReplaced(cleared: Boolean)

        /** 用户在「记忆」页里开关了「空闲时自动整理」。 */
        fun consolidationChanged()

        /** 用户在「记忆」页里点了「现在整理一次」。返回一句说明。 */
        fun consolidateNow(): String

        /** 整理记忆的现状：今天调用了几次、上一次的结果（只有数目）、是不是正在整理。 */
        fun consolidationStatus(): Triple<Int, String, Boolean>

        /** 用户在主界面开关了「她可以把你收起的窗口自己叫出来」。 */
        fun reappearChanged()

        /** 用户在「她的情绪」页开关了「摇手机能叫醒她」。 */
        fun shakeChanged()

        /** 这次运行的数：开了多久、几轮、几次请求、多少 token（主界面的「运行状态」）。 */
        fun runStats(): List<String>

        /**
         * 用户在「给她看」里交给她一样东西：[event] 里是单独一次看图或摘录得出的描述，[note] 是附的话（可能是空的），
         * [what] 是给用户看的一句「是什么」（例如：图片「猫.jpg」（12 KB）），记在窗口里。
         */
        fun showed(event: ati.core.agent.Event, note: String, what: String)

        /** 「给她看」调了一次看图或摘录（成没成都算），记进运行状态。 */
        fun looked()

        /** 摄像头那一页（B2）：现在不能看一眼的原因（暂停了、她睡着了）；能看时是 null。 */
        fun glanceBlocked(): String?

        /** 摄像头打开了（每 [seconds] 秒看一眼，已经写成给人看的样子，比如「0.5」）：窗口里记一行。 */
        fun cameraOpened(seconds: String)

        /** 摄像头看的一眼：[event] 里是单独一次看图得出的描述。怎么反应由她决定。 */
        fun glanced(event: ati.core.agent.Event)

        /** 摄像头关了：窗口里记一行，下一次一并告诉她（不单独叫醒她）。 */
        fun cameraClosed(reason: String, looks: Int)
    }

    var brain: Brain? = null

    /** 她在的时候，「自主活动」页从这里看现状、改设置、开免打扰；她不在时是 null。后台服务负责放和收。 */
    var scheduler: Scheduler? = null

    /** 现在开放给她哪些能力（「能力」页改；她不在的时候也能改，存下来下次生效）。 */
    lateinit var capabilities: CapabilityManager
        private set

    /** 她在的时候，「她的情绪」页从这里看她的情绪、睡着没有；她不在时是 null。后台服务负责放和收。 */
    var emotion: EmotionService? = null
    var slumber: Slumber? = null

    /** 她现在的状态（后台服务改，主界面看）。 */
    val status = Status()

    /** 最近几次「该自己醒来了」各自怎么样了（「自主活动」页给用户看）。只有时间、原因和结果的种类。 */
    lateinit var wakeJournal: WakeJournal
        private set

    /** 她在的时候，动作测试页从这里递动作指令；她不在时是 null。后台服务负责放和收。 */
    var actionDesk: ActionDesk? = null

    override fun onCreate() {
        super.onCreate()
        logs = Logs()
        logFile = RotatingFileSink(
            file = File(filesDir, "logs/ati.log"),
            maxBytes = LOG_MAX_BYTES,
            backups = LOG_BACKUPS,
        )
        logs.addSink(logFile)
        logs.addSink(LogcatSink())
        installCrashLogging(logs.logger("ati.crash"))
        prefs = Prefs(this)
        keys = KeyVault(this, logs.logger("ati.keys"))
        personas = PersonaStore(filesDir, logs.logger("ati.persona"))
        memory = MemoryHub(this)
        capabilities = CapabilityManager(prefs.revokedCapabilities) { prefs.revokedCapabilities = it }
        val journalFile = File(filesDir, "wake_journal.txt")
        wakeJournal = WakeJournal(object : WakeJournalStore {
            override fun load(): String = if (journalFile.isFile) journalFile.readText(Charsets.UTF_8) else ""

            override fun save(text: String) = journalFile.writeText(text, Charsets.UTF_8)
        })

        logs.logger("ati.app").info(
            "ATI ${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}）启动；" +
                "安卓 ${Build.VERSION.RELEASE}（API ${Build.VERSION.SDK_INT}）；" +
                "${Build.MANUFACTURER} ${Build.MODEL}"
        )
    }

    companion object {
        const val LOG_MAX_BYTES = 1_000_000L
        const val LOG_BACKUPS = 3
    }
}

/** 把日志也打到安卓的系统日志里。 */
private class LogcatSink : Sink {
    override fun write(record: Record) {
        val priority = when (record.level) {
            Level.DEBUG -> Log.DEBUG
            Level.INFO -> Log.INFO
            Level.WARNING -> Log.WARN
            Level.ERROR -> Log.ERROR
            Level.CRITICAL -> Log.ASSERT
        }
        // 系统日志自己带时间和级别，这里只要名字后面的部分
        val text = formatRecord(record).substringAfter(" | ")
        Log.println(priority, TAG, "${record.name} | $text")
    }

    private companion object {
        const val TAG = "ATI"
    }
}
