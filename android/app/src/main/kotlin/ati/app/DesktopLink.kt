package ati.app

import android.content.Context
import android.os.Handler
import android.os.Looper
import ati.core.link.DesktopRefresh
import ati.core.link.Exchange
import ati.core.link.Archive
import ati.core.link.Cursor
import ati.core.link.Life
import ati.core.link.Line
import java.util.UUID
import java.util.concurrent.Executors

/** 只在悬浮窗服务运行时重连。配对凭据使用安卓密钥库，记忆备份不能恢复授权。 */
internal class DesktopLink(private val app: AtiApp) {
    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val prefs = app.getSharedPreferences("desktop-link", Context.MODE_PRIVATE)
    private val retry = Runnable { sync() }
    private val indexing = object : Runnable {
        override fun run() {
            val current = archive ?: return
            // 只补旧数据，断开或切人设后不再碰原来那份库。
            if (runCatching { current.indexNext() }.getOrDefault(false)) main.postDelayed(this, 50)
        }
    }
    private var generation = 0
    private var slot: String? = null
    private var key = ""
    private var pending = false
    private var busy = false
    private var refresh = DesktopRefresh()
    val waitingForDesktop get() = paired && refresh.waiting
    private var flushPending = false
    private var sendFrom: Cursor? = null
    private var life: Life? = null
    var archive: Archive? = null
        private set
    private var counts: Map<String, Long> = emptyMap()
    private var owner = ""
    private val vault get() = "desktop-link-" + slot
    private val pair get() = prefs.getString("pair-$slot", null)
    private val cache = "desktop_experiences_v1"
    var host = ""
        private set
    var peer: List<Line>? = null
        private set
    var status = "请先打开她的窗口。"
        private set
    val paired get() = key.isNotEmpty() && !pending
    val ready get() = slot != null && app.memory.store != null
    var changed: (() -> Unit)? = null

    private fun openLife(): Life = Life(checkNotNull(app.memory.store), checkNotNull(app.emotion),
        checkNotNull(app.slumber), checkNotNull(app.scheduler)).also { life = it }

    fun take() {
        life?.take()
        if (!paired) return
        refresh.request()
        if (!busy) {
            main.removeCallbacks(retry)
            main.post(retry)
        }
    }

    // 收到输入时，本轮文字还没有入库。等 recordTurn 提交，立即把完整的一来一回发给电脑。
    fun turnSaved() {
        if (!paired) return
        if (busy) {
            flushPending = true
        } else {
            main.removeCallbacks(retry)
            main.post(retry)
        }
    }

    private fun preview() {
        val current = archive ?: return
        counts = current.counts()
        peer = current.find()
    }

    private fun openArchive(restored: Boolean = false) {
        val store = checkNotNull(app.memory.store)
        archive = Archive(store, checkNotNull(pair), restored)
        main.postDelayed(indexing, 500)
        app.memory.service?.otherBody = { query, limit ->
            archive?.find(query, limit)?.map { item ->
                val start = maxOf(0, item.text.indexOf(query) - 100)
                mapOf("time" to item.display(0).take(11),
                    "role" to item.role, "text" to "【电脑上的经历】" + item.text.drop(start).take(800))
            }.orEmpty()
        }
        preview()
    }

    fun start(persona: Persona, restored: Boolean = false) {
        stop()
        val store = app.memory.store ?: return
        slot = app.memory.slot ?: return
        host = prefs.getString("host-$slot", "") ?: ""
        key = app.keys.get(vault) ?: ""
        if (key.isEmpty() || pair == null) {
            key = ""
            update("未配对")
            return
        }
        owner = Exchange.owner(key, persona.name, persona.character.identity)
        if (owner != prefs.getString("owner-$slot", null)) {
            forget()
            update("身份资料已变化，旧配对已停用。请在电脑上解除旧配对，再重新配对。")
            return
        }
        openLife()
        if (runCatching { openArchive(restored) }.isFailure) {
            update("未能打开电脑经历，检查手机空间后点立即同步。")
            return
        }
        sync()
    }

    fun stop() {
        main.removeCallbacks(retry)
        generation++
        busy = false
        pending = false
        slot = null
        clearSession()
        host = ""
        key = ""
        peer = null
        update("请先打开她的窗口。")
    }

    fun connect(address: String, code: String) {
        if (!ready || busy) return
        if (runCatching { Exchange.address(address) }.isFailure) {
            update("请填写电脑上显示的内网地址，例如 192.168.1.8。")
            return
        }
        if (!paired) {
            if (!Exchange.validCode(code)) {
                update("请核对电脑上的 20 位配对码。")
                return
            }
            key = code
            val persona = loadPersona(app)
            owner = Exchange.owner(key, persona.name, persona.character.identity)
            pending = true
        }
        host = address
        sync()
    }

    private fun clearSession() {
        main.removeCallbacks(indexing)
        sendFrom = null
        refresh = DesktopRefresh()
        flushPending = false
        life?.close()
        life = null
        archive = null
        counts = emptyMap()
    }

    fun forget() {
        if (!ready) return
        generation++
        main.removeCallbacks(retry)
        busy = false
        pending = false
        peer = null
        key = ""
        host = ""
        app.keys.clear(vault)
        runCatching { archive?.clear() }
        clearSession()
        prefs.edit().remove("pair-$slot").remove("host-$slot").remove("owner-$slot").apply()
        runCatching { app.memory.store?.setState(cache, null) }
        update("已解除配对，原来的记录没有改动。")
    }

    private fun update(text: String) {
        status = text
        changed?.invoke()
    }

    private fun sync() {
        main.removeCallbacks(retry)
        val store = app.memory.store ?: return
        if (slot != app.memory.slot || key.isEmpty() || busy) return
        val data = runCatching {
            if (paired && archive == null) openArchive()
            val current = archive
            mapOf("page" to sendFrom?.let { current?.page(it) },
                "want" to (current?.want ?: Cursor()).wire(),
                "life" to (life ?: openLife()).snapshot())
        }.getOrNull()
        if (data == null) {
            refresh.failed()
            update("暂时读不到记忆，稍后再试。")
            main.postDelayed(retry, 30000)
            return
        }
        val ticket = refresh.ticket()
        busy = true
        if (pending || peer == null) update("正在连接电脑…")
        val session = generation
        val secret = key
        val address = host
        worker.execute {
            val response = runCatching { Exchange.exchange(address, secret, data) }.getOrNull()
            main.post {
                if (generation != session || app.memory.store !== store || app.memory.slot != slot) return@post
                busy = false
                var delay = 4000L
                if (response == null) {
                    refresh.failed()
                    if (pending) {
                        key = ""
                        pending = false
                        clearSession()
                        update("没连上。核对地址与配对码，确认同一网络、电脑允许专用网络连接，再点配对。")
                        return@post
                    }
                    delay = 12000L
                    update("暂时离线，保留已同步的经历。会自动重连，请确认电脑已升到 1.34.0。")
                } else {
                    try {
                        if (pending) {
                            check(app.keys.put(vault, key))
                            prefs.edit().putString("pair-$slot", UUID.randomUUID().toString())
                                .putString("owner-$slot", owner).apply()
                            pending = false
                        }
                        if (prefs.getString("host-$slot", null) != host) prefs.edit().putString("host-$slot", host).apply()
                        if (archive == null) openArchive()
                        val current = checkNotNull(archive)
                        val page = response["page"] as Map<*, *>
                        if (current.accept(page)) {
                            if (store.getState(cache) != null) store.setState(cache, null)
                            preview()
                        }
                        life?.receive(response["life"])
                        val want = Cursor.parse(response["want"])
                        val sent = data["page"] as? Map<*, *>
                        val more = sent == null || sent["more"] == true || sent["end"] != want.pos || page["more"] == true
                        sendFrom = want
                        check(current.want.pos == (page["end"] as Number).toLong())
                        if (refresh.received(ticket, caughtUp = page["more"] == false)) delay = 0L
                        else if (more) delay = 120L
                        val clock = android.text.format.DateFormat.format("HH:mm:ss", System.currentTimeMillis())
                        val label = if (more) "正在补齐" else "已连接"
                        val active = app.slumber?.until?.let {
                            "睡到 " + android.text.format.DateFormat.format("HH:mm", (it * 1000).toLong())
                        } ?: app.scheduler?.blockedReason() ?: "手机负责自主活动"
                        update("$label · $clock · $active\n电脑的 ${counts["m"] ?: 0} 条文字、${counts["f"] ?: 0} 条记忆、${counts["d"] ?: 0} 篇日记")
                    } catch (_: Exception) {
                        refresh.failed()
                        sendFrom = null
                        delay = 12000L
                        update("本批未完成，会从断点重试。请检查两边时间和剩余空间。")
                    }
                }
                main.postDelayed(retry, if (flushPending && response != null) 0L else delay)
                flushPending = false
            }
        }
    }
}
