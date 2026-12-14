package ati.app

import ati.core.look.WatchRules
import android.content.Context
import ati.core.agent.AutonomySettings
import ati.core.agent.AutonomyStore
import ati.core.llm.CUSTOM_ID
import ati.core.llm.MOCK_ID
import ati.core.llm.ModelChoice
import ati.core.persona.EXAMPLE_ID

/** 存在应用私有目录里的几样小设置。 */
/** 「给她看」每天最多几次：默认和最多 */
internal const val DEFAULT_SHOW_LIMIT = 30
internal const val MAX_SHOW_LIMIT = 500

class Prefs(context: Context) {

    private val store = context.getSharedPreferences("ati", Context.MODE_PRIVATE)

    /**
     * 用户亲手把她的窗口收起来了。
     * 只要这一项是真的，程序就不许自己把窗口再打开——哪怕程序被系统杀掉又重新起来。
     * 只有用户自己点「打开窗口」才会变回假；用户点「退出」也会清掉（下次是重新开始）。
     */
    var hiddenByUser: Boolean
        get() = store.getBoolean(KEY_HIDDEN, false)
        set(value) = store.edit().putBoolean(KEY_HIDDEN, value).apply()

    /** 窗口上次的位置（像素）。没有记过时是 null。 */
    var windowPosition: Pair<Int, Int>?
        get() {
            if (!store.contains(KEY_X) || !store.contains(KEY_Y)) return null
            return store.getInt(KEY_X, 0) to store.getInt(KEY_Y, 0)
        }
        set(value) {
            val editor = store.edit()
            if (value == null) {
                editor.remove(KEY_X).remove(KEY_Y)
            } else {
                editor.putInt(KEY_X, value.first).putInt(KEY_Y, value.second)
            }
            editor.apply()
        }

    /** 窗口上次的大小（dp）。没有记过时是 null。 */
    var windowSize: Pair<Int, Int>?
        get() {
            if (!store.contains(KEY_WIDTH) || !store.contains(KEY_HEIGHT)) return null
            return store.getInt(KEY_WIDTH, 0) to store.getInt(KEY_HEIGHT, 0)
        }
        set(value) {
            val editor = store.edit()
            if (value == null) {
                editor.remove(KEY_WIDTH).remove(KEY_HEIGHT)
            } else {
                editor.putInt(KEY_WIDTH, value.first).putInt(KEY_HEIGHT, value.second)
            }
            editor.apply()
        }

    /**
     * 用户在动作测试页上有没有动过某个动作的开关。没动过是 null（用程序默认的）。
     */
    fun actionAllowed(action: String): Boolean? {
        val key = KEY_ACTION + action
        return if (store.contains(key)) store.getBoolean(key, false) else null
    }

    fun setActionAllowed(action: String, allowed: Boolean) {
        store.edit().putBoolean(KEY_ACTION + action, allowed).apply()
    }

    // ---- 模型 ----

    /** 用哪一家模型服务（core 里那张预设表的名字）。没选过时是测试后端。 */
    var modelService: String
        get() = store.getString(KEY_SERVICE, null) ?: MOCK_ID
        set(value) = store.edit().putString(KEY_SERVICE, value).apply()

    /** 这一家用哪个模型。没填过时是空的（用这一家默认的）。每家各记各的。 */
    fun modelName(service: String): String = store.getString(KEY_MODEL + service, null) ?: ""

    fun setModelName(service: String, name: String) {
        store.edit().putString(KEY_MODEL + service, name.trim()).apply()
    }

    /** 「其他服务」的接口地址。 */
    var customBaseUrl: String
        get() = store.getString(KEY_CUSTOM_URL, null) ?: ""
        set(value) = store.edit().putString(KEY_CUSTOM_URL, value.trim()).apply()

    /** 现在的选择。密钥不在这里（在 [KeyVault] 里）。 */
    fun modelChoice(): ModelChoice {
        val service = modelService
        return ModelChoice(service, modelName(service), if (service == CUSTOM_ID) customBaseUrl else "", fastReplies)
    }

    var fastReplies: Boolean
        get() = store.getBoolean(KEY_FAST_REPLIES, true)
        set(value) = store.edit().putBoolean(KEY_FAST_REPLIES, value).apply()

    // ---- 看图（B1） ----

    /** 「看图」用哪一家（和对话的那家可以不同；密钥按服务各存一份，同一家共用）。空的表示没选：图片、PDF、视频她看不了。 */
    var visionService: String
        get() = store.getString(KEY_VISION_SERVICE, null) ?: ""
        set(value) = store.edit().putString(KEY_VISION_SERVICE, value).apply()

    /** 这一家看图用哪个模型。必须自己填（各家能看图的模型名不一样，程序不替你猜）。 */
    fun visionModelName(service: String): String = store.getString(KEY_VISION_MODEL + service, null) ?: ""

    fun setVisionModelName(service: String, name: String) {
        store.edit().putString(KEY_VISION_MODEL + service, name.trim()).apply()
    }

    /** 看图选「其他服务」时的接口地址。 */
    var visionCustomUrl: String
        get() = store.getString(KEY_VISION_URL, null) ?: ""
        set(value) = store.edit().putString(KEY_VISION_URL, value.trim()).apply()

    /** 看图现在的选择；没选时是 null。 */
    fun visionChoice(): ModelChoice? {
        val service = visionService.ifEmpty { return null }
        return ModelChoice(service, visionModelName(service), if (service == CUSTOM_ID) visionCustomUrl else "")
    }

    /** 每天最多给她看几次（每次是一次看图或摘录的调用）。 */
    var showDailyLimit: Int
        get() = store.getInt(KEY_SHOW_LIMIT, DEFAULT_SHOW_LIMIT)
        set(value) = store.edit().putInt(KEY_SHOW_LIMIT, value.coerceIn(1, MAX_SHOW_LIMIT)).apply()

    /** 今天（[today]，形如 2026-12-09）已经给她看了几次。 */
    fun showsOn(today: String): Int = if (store.getString(KEY_SHOW_DATE, null) == today) store.getInt(KEY_SHOW_COUNT, 0) else 0

    fun countShow(today: String) {
        store.edit().putString(KEY_SHOW_DATE, today).putInt(KEY_SHOW_COUNT, showsOn(today) + 1).apply()
    }

    // ---- 摄像头（B2）：多久看一眼、每天最多几眼、一次最长多久、画面没变跳不跳 ----

    /**
     * 摄像头多久看一眼（0.1 秒为单位）。0.10.1 以前存的是整数秒：换算过来，超过 60 秒的按 60 秒
     * （用户 2026-12-10 把范围改成了 0–60 秒）。
     */
    private fun cameraIntervalTenths(): Int = when {
        store.contains(KEY_CAMERA_INTERVAL_TENTHS) -> store.getInt(KEY_CAMERA_INTERVAL_TENTHS, WatchRules.DEFAULT_INTERVAL_TENTHS)
        store.contains(KEY_CAMERA_INTERVAL) -> (store.getInt(KEY_CAMERA_INTERVAL, 60) * 10)
            .coerceIn(WatchRules.MIN_INTERVAL_TENTHS, WatchRules.MAX_INTERVAL_TENTHS)
        else -> WatchRules.DEFAULT_INTERVAL_TENTHS
    }

    /** 摄像头的几条规矩。存坏了（超出范围）就用默认的。 */
    var watchRules: WatchRules
        get() = try {
            WatchRules(
                cameraIntervalTenths(),
                store.getInt(KEY_CAMERA_LIMIT, WatchRules.DEFAULT_DAILY_GLANCES),
                store.getInt(KEY_CAMERA_MAX_MINUTES, WatchRules.DEFAULT_MAX_MINUTES),
                store.getBoolean(KEY_CAMERA_SKIP_SIMILAR, true),
            )
        } catch (_: IllegalArgumentException) {
            WatchRules()
        }
        set(value) = store.edit()
            .putInt(KEY_CAMERA_INTERVAL_TENTHS, value.intervalTenths)
            .remove(KEY_CAMERA_INTERVAL)
            .putInt(KEY_CAMERA_LIMIT, value.dailyLimit)
            .putInt(KEY_CAMERA_MAX_MINUTES, value.maxMinutes)
            .putBoolean(KEY_CAMERA_SKIP_SIMILAR, value.skipSimilar)
            .apply()

    /** 用前面还是后面的摄像头 */
    var cameraFront: Boolean
        get() = store.getBoolean(KEY_CAMERA_FRONT, false)
        set(value) = store.edit().putBoolean(KEY_CAMERA_FRONT, value).apply()

    /** 今天（[today]）摄像头已经看了几眼。 */
    fun glancesOn(today: String): Int =
        if (store.getString(KEY_CAMERA_DATE, null) == today) store.getInt(KEY_CAMERA_COUNT, 0) else 0

    fun countGlance(today: String) {
        store.edit().putString(KEY_CAMERA_DATE, today).putInt(KEY_CAMERA_COUNT, glancesOn(today) + 1).apply()
    }

    // ---- 人设 ----

    /** 用哪一份人设：随程序带的示例，还是用户自己导入的（[PersonaStore.MINE]）。 */
    var persona: String
        get() = store.getString(KEY_PERSONA, null) ?: EXAMPLE_ID
        set(value) = store.edit().putString(KEY_PERSONA, value).apply()

    /**
     * 空闲时自动整理记忆（单独调用模型，把最近的经历里值得记的事记成长期记忆）。
     * 默认开着，和电脑版一样；关掉以后说过的话照样保存，她也照样可以自己记。
     */
    var memoryConsolidate: Boolean
        get() = store.getBoolean(KEY_MEMORY_CONSOLIDATE, true)
        set(value) = store.edit().putBoolean(KEY_MEMORY_CONSOLIDATE, value).apply()

    // ---- 能力、睡觉 ----

    /**
     * 用户收回了哪些能力（「能力」页）。存的是「收回了哪些」：没动过就是全部开放，
     * 以后的版本多出来的能力默认也是开放的。
     */
    var revokedCapabilities: Set<String>
        get() = store.getStringSet(KEY_REVOKED, null)?.toSet() ?: emptySet()
        set(value) = store.edit().putStringSet(KEY_REVOKED, value.toSet()).apply()

    /** 她在话里说去睡了、却没有用「去睡觉」这个动作时，把这件事告诉她、让她重新输出一次（多一次模型调用）。默认开着。 */
    var remindWhenOnlySaid: Boolean
        get() = store.getBoolean(KEY_REMIND_ONLY_SAID, true)
        set(value) = store.edit().putBoolean(KEY_REMIND_ONLY_SAID, value).apply()

    /** 她睡着时，摇手机能把她弄醒（「她的情绪」页）。默认开着；关了就不听手机的加速度。 */
    var shakeToWake: Boolean
        get() = store.getBoolean(KEY_SHAKE_TO_WAKE, true)
        set(value) = store.edit().putBoolean(KEY_SHAKE_TO_WAKE, value).apply()

    // ---- 窗口 ----

    /** 用户收起的窗口，她能不能自己叫出来（主界面「她的窗口」）。默认不能，要用户明确打开。 */
    var allowReappear: Boolean
        get() = store.getBoolean(KEY_ALLOW_REAPPEAR, false)
        set(value) = store.edit().putBoolean(KEY_ALLOW_REAPPEAR, value).apply()

    // ---- 自主活动 ----

    /** 自主活动的设置。没改过的用程序默认的；存坏了（几个数对不上）也退回默认的。 */
    fun autonomySettings(): AutonomySettings {
        val defaults = AutonomySettings()
        return try {
            AutonomySettings(
                enabled = store.getBoolean(KEY_AUTO_ENABLED, defaults.enabled),
                wakeOnStart = store.getBoolean(KEY_AUTO_ON_START, defaults.wakeOnStart),
                minWakeSeconds = store.getInt(KEY_AUTO_MIN, defaults.minWakeSeconds),
                maxWakeSeconds = store.getInt(KEY_AUTO_MAX, defaults.maxWakeSeconds),
                defaultWakeSeconds = store.getInt(KEY_AUTO_DEFAULT, defaults.defaultWakeSeconds),
                dailyCallBudget = store.getInt(KEY_AUTO_BUDGET, defaults.dailyCallBudget),
            )
        } catch (_: IllegalArgumentException) {
            defaults
        }
    }

    fun setAutonomySettings(settings: AutonomySettings) {
        store.edit()
            .putBoolean(KEY_AUTO_ENABLED, settings.enabled)
            .putBoolean(KEY_AUTO_ON_START, settings.wakeOnStart)
            .putInt(KEY_AUTO_MIN, settings.minWakeSeconds)
            .putInt(KEY_AUTO_MAX, settings.maxWakeSeconds)
            .putInt(KEY_AUTO_DEFAULT, settings.defaultWakeSeconds)
            .putInt(KEY_AUTO_BUDGET, settings.dailyCallBudget)
            .apply()
    }

    /** 今天她自己醒来调用了几次模型、免打扰到什么时候：记在盘上，程序被系统杀掉重来也不清零。 */
    val autonomyStore: AutonomyStore = object : AutonomyStore {
        override fun callsOn(date: String): Int =
            if (store.getString(KEY_AUTO_USAGE_DATE, null) == date) store.getInt(KEY_AUTO_USAGE_CALLS, 0) else 0

        override fun setCalls(date: String, calls: Int) {
            store.edit().putString(KEY_AUTO_USAGE_DATE, date).putInt(KEY_AUTO_USAGE_CALLS, calls).apply()
        }

        override var dndUntilMs: Long?
            get() = if (store.contains(KEY_AUTO_DND)) store.getLong(KEY_AUTO_DND, 0L) else null
            set(value) {
                val editor = store.edit()
                if (value == null) editor.remove(KEY_AUTO_DND) else editor.putLong(KEY_AUTO_DND, value)
                editor.apply()
            }
    }

    private companion object {
        const val KEY_AUTO_ENABLED = "autonomy.enabled"
        const val KEY_AUTO_ON_START = "autonomy.wake_on_start"
        const val KEY_AUTO_MIN = "autonomy.min_wake_seconds"
        const val KEY_AUTO_MAX = "autonomy.max_wake_seconds"
        const val KEY_AUTO_DEFAULT = "autonomy.default_wake_seconds"
        const val KEY_AUTO_BUDGET = "autonomy.daily_call_budget"
        const val KEY_AUTO_USAGE_DATE = "autonomy.usage_date"
        const val KEY_AUTO_USAGE_CALLS = "autonomy.usage_calls"
        const val KEY_AUTO_DND = "autonomy.dnd_until_ms"
        const val KEY_SERVICE = "model.service"
        const val KEY_MODEL = "model.name."
        const val KEY_FAST_REPLIES = "model.gemini38.fastReplies"
        const val KEY_CUSTOM_URL = "model.custom_url"
        const val KEY_PERSONA = "persona.active"
        const val KEY_VISION_SERVICE = "vision.service"
        const val KEY_VISION_MODEL = "vision.name."
        const val KEY_VISION_URL = "vision.custom_url"
        const val KEY_SHOW_LIMIT = "show.daily_limit"
        const val KEY_SHOW_DATE = "show.date"
        const val KEY_SHOW_COUNT = "show.count"
        /** 0.10.1 以前存的是整数秒（20–600） */
        const val KEY_CAMERA_INTERVAL = "camera.interval"
        /** 0.10.2 起：单位 0.1 秒（1–600） */
        const val KEY_CAMERA_INTERVAL_TENTHS = "camera.interval_tenths"
        const val KEY_CAMERA_LIMIT = "camera.daily_limit"
        const val KEY_CAMERA_MAX_MINUTES = "camera.max_minutes"
        const val KEY_CAMERA_SKIP_SIMILAR = "camera.skip_similar"
        const val KEY_CAMERA_FRONT = "camera.front"
        const val KEY_CAMERA_DATE = "camera.date"
        const val KEY_CAMERA_COUNT = "camera.count"
        const val KEY_MEMORY_CONSOLIDATE = "memory.consolidate"
        const val KEY_REVOKED = "capabilities.revoked"
        const val KEY_REMIND_ONLY_SAID = "rest.remind_when_only_said"
        const val KEY_SHAKE_TO_WAKE = "rest.shake_to_wake"
        const val KEY_ALLOW_REAPPEAR = "window.allow_reappear"
        const val KEY_HIDDEN = "window.hidden_by_user"
        const val KEY_X = "window.x"
        const val KEY_Y = "window.y"
        const val KEY_WIDTH = "window.width_dp"
        const val KEY_HEIGHT = "window.height_dp"
        const val KEY_ACTION = "action.allowed."
    }
}
