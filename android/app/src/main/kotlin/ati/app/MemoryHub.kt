package ati.app

import ati.core.agent.Turn
import ati.core.memory.DatabaseError
import ati.core.memory.MemoryDatabase
import ati.core.memory.MemoryService
import ati.core.memory.MemoryStore
import ati.core.memory.SqlError
import java.io.File

/**
 * 她的记忆库在手机上放在哪儿、现在开着哪一份。
 *
 * 记忆跟着人设走：示例人设和用户自己导入的人设各有一份，互不相干，
 * 分别在应用私有目录的 files/memory/example/ 和 files/memory/mine/ 里（别的应用读不到，
 * 系统的备份和换机搬家也不带它；要备份由用户在「记忆」页里手动点）。
 *
 * 后台服务（她在的时候）和「记忆」页用的是这里的同一个连接，都只在主线程里用。
 * 记忆的内容不进日志。
 */
class MemoryHub(private val app: AtiApp) {

    private val log = app.logs.logger("ati.memory")

    /** 现在开着的是哪一份（[SLOT_EXAMPLE] / [SLOT_MINE]）；没开时为 null */
    var slot: String? = null
        private set

    var database: MemoryDatabase? = null
        private set

    /** 现在的记忆；打不开时为 null（原因在 [problem] 里） */
    var service: MemoryService? = null
        private set

    val store: MemoryStore? get() = service?.store

    /** 记忆库用不了的原因（能用时是空的） */
    var problem: String = ""
        private set

    /** 打开时发生的、要告诉用户的事（例如文件坏了、已经从备份恢复）。告诉过以后由调用的人清掉 */
    var notice: String = ""

    /** 她正在进行的是哪一轮（后台服务给）。记忆用它确定「这条记忆来自哪一次事件」 */
    var turnSource: (() -> Turn?)? = null

    /** 她在不在：在的时候记忆库里记着「这一次运行」 */
    private var sessionProvider: String? = null

    fun directory(slot: String): File = File(app.filesDir, "memory/$slot")

    /** 现在该用哪一份：看实际在用的人设（导入的人设用不了、退回示例时，用的就是示例的那一份）。 */
    fun wantedSlot(): String = if (loadPersona(app).isExample) SLOT_EXAMPLE else SLOT_MINE

    /**
     * 打开 [wanted] 这一份记忆（已经开着就什么都不做；开着的是另一份就先关掉）。
     * 打不开时返回 null，[problem] 里是原因——这时她照常能用，只是这一次什么都记不下来。
     */
    fun ensureOpen(wanted: String = wantedSlot()): MemoryService? {
        if (slot == wanted && service != null) return service
        close()
        slot = wanted
        problem = ""
        val opened = MemoryDatabase(directory(wanted), ANDROID_SQL, log)
        try {
            opened.open()
        } catch (error: DatabaseError) {
            problem = (error.message ?: "记忆数据库用不了").trimEnd('。')
            log.error("记忆库（$wanted）没有打开：$problem")
            return null
        } catch (error: SqlError) {
            problem = "记忆数据库打不开"
            log.error("记忆库（$wanted）打不开", error)
            return null
        }
        database = opened
        val made = MemoryService(MemoryStore(opened), log, currentTurn = { turnSource?.invoke() })
        if (opened.problem.isNotEmpty()) {
            // 文件坏了、已经自动换成了最近的备份（或者从头开始）
            notice = opened.problem
            made.restoredFromBackup = true
        }
        service = made
        log.info("记忆库（$wanted）打开了：版本 ${opened.version()}，" + describeCounts(made.store))
        sessionProvider?.let { made.store.startSession(it) }
        return made
    }

    private fun describeCounts(store: MemoryStore): String {
        val counts = store.counts()
        return "交流记录 ${counts["messages"]} 条，长期记忆 ${counts["memories"]} 条，没做完的事 ${counts["tasks"]} 件"
    }

    /** 她出现了：记下这一次运行的开始。 */
    fun beginSession(provider: String) {
        sessionProvider = provider
        try {
            store?.startSession(provider)
        } catch (error: SqlError) {
            log.error("记下这一次运行的开始时出错", error)
        }
    }

    /** 她走了（退出、被停掉）：记下这一次运行的结束。 */
    fun endSession() {
        if (sessionProvider == null) return
        sessionProvider = null
        try {
            store?.endSession()
            store?.forgetSession()
        } catch (error: SqlError) {
            log.error("记下这一次运行的结束时出错", error)
        }
    }

    /** 换成另一份记忆之前（换人设）：给现在这一份的这次运行收尾。她还在，所以新的一份打开时会接着记。 */
    fun switchTo(wanted: String): MemoryService? {
        if (slot == wanted && service != null) return service
        try {
            store?.endSession()
        } catch (error: SqlError) {
            log.error("换记忆库之前收尾时出错", error)
        }
        return ensureOpen(wanted)
    }

    /** 数据库整个换过了（从备份恢复、清空）：之前登记的那些编号都不算数了，重新开始记这一次运行。 */
    fun afterReplaced(restored: Boolean) {
        val current = service ?: return
        current.restoredFromBackup = restored
        current.forgetPendingEvents()
        current.store.forgetSession()
        try {
            sessionProvider?.let { current.store.startSession(it) }
        } catch (error: SqlError) {
            log.error("恢复之后重新开始记录时出错", error)
        }
        log.info("记忆库（$slot）换过了：" + describeCounts(current.store))
    }

    /** 离上一份自动备份够久了就备一份。出错只记日志。 */
    fun autoBackup() {
        val current = database ?: return
        try {
            current.autoBackupIfDue()?.let { log.info("自动备份了记忆：${it.name}") }
        } catch (error: SqlError) {
            log.error("自动备份记忆时出错", error)
        }
    }

    fun close() {
        database?.close()
        database = null
        service = null
        slot = null
    }

    companion object {
        const val SLOT_EXAMPLE = "example"
        const val SLOT_MINE = "mine"
    }
}
