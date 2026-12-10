package ati.app

import ati.core.actions.ActionExecutor
import ati.core.actions.ActionFormatError
import ati.core.actions.ActionRegistry
import ati.core.actions.PermissionManager
import ati.core.actions.parseActionPayload
import ati.core.body.Body
import ati.core.log.Logger

/**
 * 动作测试页递动作指令的地方。
 *
 * 她在的时候（后台服务跑着），后台服务把它放到 [AtiApp.actionDesk] 上；她不在时那里是空的。
 * 从这里递进去的指令，和以后模型发出来的指令走的是同一条路：
 * 同一个执行器、同一张权限表、同样的校验和上限。测试页没有任何「后门」。
 *
 * 都在主线程里用。
 */
class ActionDesk(
    val registry: ActionRegistry,
    val permissions: PermissionManager,
    val executor: ActionExecutor,
    val body: Body,
    private val prefs: Prefs,
    private val log: Logger,
) {

    /**
     * 提交一段用 JSON 写的动作指令（一个动作、一组动作，或者 {"actions": [...]}）。
     * 返回这一批的编号，结果从执行器的通知里来。
     * 最外层的格式不对（不是 JSON、不是动作）时抛出 [ActionFormatError]，什么都不执行。
     */
    @Throws(ActionFormatError::class)
    fun submitJson(text: String): Int {
        val items = parseActionPayload(text)
        // 日志里只记条数，不记写了什么
        log.info("测试页提交了 ${items.size} 条动作")
        return executor.submit(items)
    }

    /** 取消正在做的和排着队的全部动作。返回取消了几条。 */
    fun cancelAll(): Int {
        val count = executor.cancelAll()
        log.info("测试页点了全部取消，取消了 $count 条")
        return count
    }

    /** 用户在测试页上打开或关掉一个动作。马上生效，并且记下来，下次启动还是这样。 */
    fun setAllowed(action: String, allowed: Boolean) {
        permissions.setEnabled(action, allowed)
        prefs.setActionAllowed(action, allowed)
        log.info("用户把动作 $action ${if (allowed) "打开" else "关掉"}了")
    }
}
