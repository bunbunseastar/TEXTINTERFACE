package ati.app

import android.app.Activity
import android.app.AlertDialog
import android.os.Bundle
import android.view.View
import android.view.WindowManager
import ati.core.link.Line

class DesktopActivity : Activity() {
    private val app get() = application as AtiApp
    private val link get() = app.desktopLink
    private lateinit var refresh: () -> Unit

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        val (page, column) = settingsPage("连接电脑")
        val persona = loadPersona(app)
        column.addView(textLine("当前角色：" + (persona.name ?: if (persona.isExample) "示例人设" else "我的人设"), 16f, R.color.ati_text))
        column.addView(spacer(8))
        column.addView(textLine("确认电脑选的是同一个角色。打开电脑版「设置 → 手机联通」，生成配对码。两边连同一个家庭网络。", 14f, R.color.ati_dim))
        column.addView(spacer(16))
        val status = textLine("", 15f, R.color.ati_text)
        column.addView(status)
        column.addView(spacer(12))
        val host = inputBox("电脑地址").apply { setText(link.host) }
        val code = inputBox("配对码 · 20 位，空格可省略", true)
        column.addView(host)
        column.addView(spacer(8))
        column.addView(code)
        column.addView(spacer(12))
        column.addView(textLine("对话文字、有效记忆和电脑日记会分批补齐，不限条数。另一端的模型可回想这些经历。两端共用心情、睡眠和下一次唤醒，最近聊天的一边负责主动行动。", 14f, R.color.ati_dim))
        column.addView(spacer(12))
        val connect = textButton("配对并同步") {
            link.connect(host.text.toString().trim(), code.text.toString().filterNot { it.isWhitespace() }.uppercase())
        }
        val forget = textButton("解除配对") {
            AlertDialog.Builder(this).setTitle("解除电脑联通？")
                .setMessage("清除手机收到的电脑副本，保留本机原始记录。要清除电脑收到的副本，请在电脑上也解除。")
                .setNegativeButton("取消", null).setPositiveButton("解除") { _, _ -> host.text.clear(); link.forget() }.show()
        }
        column.addView(buttonRow(connect, forget))
        column.addView(spacer(18))
        val preview = textLine("", 14f, R.color.ati_text)
        val query = inputBox("搜索电脑上的全部经历")
        val search = textButton("查找") {
            val term = query.text.toString().trim()
            val results = link.archive?.find(term).orEmpty()
            preview.text = results.joinToString("\n\n") {
                if (term.isEmpty()) it.display(180) else it.display()
            }.ifEmpty { "没有找到相符的记录。" }
        }
        column.addView(query)
        column.addView(search)
        column.addView(preview)
        var shown: List<Line>? = null
        refresh = {
            status.text = link.status
            connect.isEnabled = link.ready
            connect.text = if (link.paired) "立即同步" else "配对并同步"
            if (link.paired) code.text.clear()
            code.visibility = if (link.paired) View.GONE else View.VISIBLE
            forget.visibility = if (link.paired) View.VISIBLE else View.GONE
            search.visibility = forget.visibility
            query.visibility = forget.visibility
            if (!link.paired) query.text.clear()
            if (shown !== link.peer && query.text.isBlank()) {
                shown = link.peer
                preview.text = link.peer?.let { peer ->
                    "电脑上的经历（最新在前）\n\n" + peer.joinToString("\n\n") { it.display(180) }
                } ?: ""
            }
        }
        setContentView(page)
    }

    override fun onResume() {
        super.onResume()
        link.changed = refresh
        refresh()
    }

    override fun onPause() {
        link.changed = null
        super.onPause()
    }
}
