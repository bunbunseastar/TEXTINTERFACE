package ati.core.actions

/**
 * 一种动作的完整定义。
 *
 * [parse] 把一份原始参数校验成这个动作自己的参数对象（不合法时抛 [InvalidParams]）；
 * [handler] 拿着校验过的参数去做事，做完（或做不了）通过 [Completion] 交代。
 */
class ActionSpec<P : Any>(
    val name: String,
    description: String,
    /** 参数的说明，给动作测试页和以后的提示词用 */
    val params: List<ParamDoc>,
    private val parse: (Map<String, Any?>) -> P,
    private val handler: (P, ActionContext, Completion) -> Unit,
) {
    private val baseDescription = description

    /** 说明后面现加的一句：会跟着人设变的那种（例如记下的内容里怎么称呼双方）。默认没有。 */
    var descriptionNote: () -> String = { "" }

    /** 给人和模型看的一句话说明 */
    val description: String get() = baseDescription + descriptionNote()

    /** 校验参数。通过以后返回「去执行」的那一步。 */
    internal fun prepare(raw: Map<String, Any?>): (ActionContext, Completion) -> Unit {
        val parsed = parse(raw)
        return { context, completion -> handler(parsed, context, completion) }
    }

    /** 这种动作的说明：名称、用途、参数。 */
    fun describe(): Map<String, Any?> = linkedMapOf(
        "name" to name,
        "description" to description,
        "params" to params.map {
            linkedMapOf(
                "name" to it.name,
                "type" to it.type,
                "required" to it.required,
                "description" to it.description,
            )
        },
    )
}

/**
 * 动作注册表。
 *
 * 角色能做的事情只有注册在这里的动作。执行器只按名称在注册表中查找，
 * 没有「执行一段代码」「调用任意函数」这样的入口。
 */
class ActionRegistry : Iterable<ActionSpec<*>> {
    private val specs = LinkedHashMap<String, ActionSpec<*>>()

    fun register(spec: ActionSpec<*>) {
        require(NAME.matches(spec.name)) { "动作名称不合法：「${spec.name}」（只能使用小写字母、数字和下划线）" }
        require(spec.name !in specs) { "动作「${spec.name}」已经注册过了" }
        specs[spec.name] = spec
    }

    fun get(name: String): ActionSpec<*>? = specs[name]

    /** 已注册的动作名称，按注册顺序。 */
    fun names(): List<String> = specs.keys.toList()

    fun describe(): List<Map<String, Any?>> = specs.values.map { it.describe() }

    operator fun contains(name: String): Boolean = name in specs

    override fun iterator(): Iterator<ActionSpec<*>> = specs.values.iterator()

    val size: Int get() = specs.size

    private companion object {
        val NAME = Regex("^[a-z][a-z0-9_]{0,63}$")
    }
}
