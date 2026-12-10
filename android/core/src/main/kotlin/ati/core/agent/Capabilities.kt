package ati.core.agent

/*
 * 能力管理：现在开放给角色哪些能力（照电脑版的 core/capabilities 重写）。
 *
 * 和权限表（动作测试页上的开关）的关系：一个动作要同时被权限表允许、并且作为能力开放，角色才能使用。
 *
 * 能力等级只是一组预设（L0 只能打字、L1 会记事和等待……），不是好感度，也不是技能树。
 * 每一项能力都可以单独开放、收回。
 *
 * 能力有两种：
 * - 动作：名称就是动作名称（type_text、remember……）；
 * - 不是动作的能力：schedule_wake（自己决定下次什么时候醒来，即决定里的 next_wake_seconds）、
 *   feel_emotion（感受自己的情绪：每次做决定时看得到「你现在的状态」，决定里可以带 feeling）。
 *
 * 存下来的是「收回了哪些」，不是「开放了哪些」：默认全部开放；以后的版本多出来的能力，默认也是开放的。
 * 存在哪里是外面的事（手机上是应用自己的设置）。角色不能通过任何动作改变它。
 */

class CapabilityLevel(
    val key: String,
    val name: String,
    val description: String,
    /** 这一级新增的能力 */
    val capabilities: List<String>,
)

/** 手机版的等级。和电脑版同名的等级里，只列手机上有的能力。 */
val CAPABILITY_LEVELS: List<CapabilityLevel> = listOf(
    CapabilityLevel("L0", "文字通信", "只能打字、读取用户输入", listOf("type_text", "append_text")),
    CapabilityLevel(
        "L1", "自主经验", "等待；保存经验、回顾经历、安排活动；感受自己的情绪；困了自己去睡觉",
        listOf("wait", "remember", "recall", "finish_task", SCHEDULE_WAKE, FEEL_EMOTION, "go_to_sleep"),
    ),
    CapabilityLevel(
        "L2", "文字表达", "利用文字大小、颜色表达自己；突然用很大的字喊一句；给用户出选项、画小图（可以点），等用户来点",
        // 选项和小图在电脑版是 L5「互动」；手机上用户 2026-12-09 定了放在 L2
        listOf("set_font_size", "set_text_color", "clear_text", "shout", "offer_choices", "draw_picture", "withdraw_choices"),
    ),
    CapabilityLevel(
        "L3", "窗口身体", "移动、缩放和透明度；抖一下、跳一下；把窗口收起来、再显示出来",
        listOf("resize_window", "move_window", "set_opacity", "show_window", "hide_window", "wiggle"),
    ),
    CapabilityLevel("L4", "环境感知", "了解自己窗口现在的样子", listOf("observe_body")),
)

val CAPABILITY_LEVEL_KEYS: List<String> = CAPABILITY_LEVELS.map { it.key }

val ALL_CAPABILITIES: List<String> = CAPABILITY_LEVELS.flatMap { it.capabilities }

/** 给人看的能力名称 */
val CAPABILITY_NAMES: Map<String, String> = linkedMapOf(
    "type_text" to "逐字打字",
    "append_text" to "一下子写出一段字",
    "wait" to "等待",
    "remember" to "主动记住",
    "recall" to "回想",
    "finish_task" to "了结待办",
    SCHEDULE_WAKE to "安排下次醒来的时间",
    FEEL_EMOTION to "感受自己的情绪",
    "go_to_sleep" to "自己去睡觉",
    "set_font_size" to "改字号",
    "set_text_color" to "改文字颜色",
    "clear_text" to "清空窗口里的字",
    "shout" to "用很大的字喊一句",
    "offer_choices" to "给选项让用户点",
    "draw_picture" to "画小图",
    "withdraw_choices" to "收回还开着的选项",
    "resize_window" to "调整窗口大小",
    "move_window" to "移动窗口",
    "set_opacity" to "改窗口透明度",
    "show_window" to "显示窗口",
    "hide_window" to "收起窗口",
    "wiggle" to "抖一下、跳一下",
    "observe_body" to "观察自己的窗口",
)

/** 某一级（含）以下的全部能力。 */
fun capabilitiesUpTo(levelKey: String): List<String> {
    val index = CAPABILITY_LEVEL_KEYS.indexOf(levelKey)
    require(index >= 0) { "没有这个能力等级：$levelKey（可以用 ${CAPABILITY_LEVEL_KEYS.joinToString("、")}）" }
    return CAPABILITY_LEVELS.take(index + 1).flatMap { it.capabilities }
}

class CapabilityManager(
    revoked: Set<String> = emptySet(),
    /** 变了以后存下来（存的是收回了哪些） */
    private val save: (Set<String>) -> Unit = {},
) {
    fun interface Listener {
        fun changed()
    }

    private val revoked = LinkedHashSet(revoked.filter { it in ALL_CAPABILITIES })
    private val listeners = ArrayList<Listener>()

    fun addListener(listener: Listener) {
        listeners.add(listener)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    /** 这项能力开放了没有。不在名单里的（以后新加的动作）一律算开放。 */
    fun isGranted(capability: String): Boolean = capability !in revoked

    /** 现在收回了哪些。 */
    fun revoked(): Set<String> = revoked.toSet()

    /** 开放或者收回一项能力。不认识的名字不理。 */
    fun setGranted(capability: String, on: Boolean) {
        if (capability !in ALL_CAPABILITIES) return
        val changed = if (on) revoked.remove(capability) else revoked.add(capability)
        if (changed) commit()
    }

    /** 按等级开放：这一级（含）以下的全部开放，以上的全部收回。 */
    fun setLevel(levelKey: String) {
        val granted = capabilitiesUpTo(levelKey).toSet()
        val next = ALL_CAPABILITIES.filter { it !in granted }
        if (next.toSet() == revoked) return
        revoked.clear()
        revoked.addAll(next)
        commit()
    }

    /** 现在正好是哪一级（开放的和那一级的预设一模一样）；自己单独调过、对不上任何一级时为 null。 */
    fun level(): String? = CAPABILITY_LEVEL_KEYS.lastOrNull { key ->
        val granted = capabilitiesUpTo(key).toSet()
        ALL_CAPABILITIES.all { (it in granted) == (it !in revoked) }
    }

    /** 给人看的一句话：「L4 环境感知（全部开放）」「自己调过：开放 17 项，收回 3 项」。 */
    fun describe(): String {
        val key = level()
        if (key != null) {
            val level = CAPABILITY_LEVELS.first { it.key == key }
            return "${level.key} ${level.name}" + if (revoked.isEmpty()) "（全部开放）" else ""
        }
        return "自己调过：开放 ${ALL_CAPABILITIES.size - revoked.size} 项，收回 ${revoked.size} 项"
    }

    private fun commit() {
        save(revoked.toSet())
        for (listener in listeners.toList()) listener.changed()
    }
}
