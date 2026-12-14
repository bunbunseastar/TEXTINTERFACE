"""手机联通：仅用户主动配对，主角色独享。"""
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtNetwork import QNetworkInterface
from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QPushButton, QMessageBox, QPlainTextEdit, QLineEdit

from ati.phone_link import local


def addresses():
    return [a.toString() for a in QNetworkInterface.allAddresses()
            if a.toIPv4Address() and ":" not in a.toString() and not a.isLoopback() and local(a.toString())]


class PhonePage(QWidget):
    def __init__(self, link, name):
        super().__init__()
        self.link = link
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        def label(text=""):
            w = QLabel(text)
            w.setTextFormat(Qt.TextFormat.PlainText)
            w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            w.setWordWrap(True)
            layout.addWidget(w)
            return w

        title = label(f"{name} · 手机和电脑")
        font = title.font()
        font.setBold(True)
        font.setPointSize(14)
        title.setFont(font)
        label("对话文字、有效记忆和电脑日记会分批补齐，不限条数。两边共用心情、睡眠和下一次唤醒；"
              "最近聊天的一边负责主动行动。对方的模型可以回想这些记录。")
        self.status = label()
        self.address = label()
        self.code = label()
        self.code.setFont(font)
        self.button = QPushButton()
        self.button.clicked.connect(self.act)
        layout.addWidget(self.button)
        self.retry = QPushButton("重试连接")
        self.retry.clicked.connect(link._listen)
        layout.addWidget(self.retry)
        label("先确认两边选的是同一个角色。手机打开「连接电脑」，填入电脑地址和配对码。"
              "只在可信的家庭网络配对，别把配对码发给别人。电脑地址变化时可在手机修改。")
        self.summary = label()
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索手机上的全部经历，回车查找")
        self.query.returnPressed.connect(self.search)
        layout.addWidget(self.query)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        link.changed.connect(self.refresh)
        self.refresh()

    def act(self):
        link = self.link
        try:
            if link.pending:
                link.cancel()
            elif not link.key:
                link.pair()
            elif QMessageBox.question(self, "解除手机联通", "停止交换，清除电脑收到的手机副本？原始记录不变。"
                                      "要清除手机收到的副本，请在手机上也解除。") == QMessageBox.StandardButton.Yes:
                link.forget()
        except OSError:
            self.status.setText("无法更改配对，请检查数据文件夹的写入权限。")

    def showEvent(self, event):
        super().showEvent(event)
        self.address.setText("电脑地址：" + ("  /  ".join(addresses()) or "未找到局域网地址，请连接家庭网络后重新打开本页。"))
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def search(self):
        query = self.query.text().strip()
        if not query:
            self._shown = None
            self.refresh()
            return
        rows = self.link.search(query, 40)
        self.preview.setPlainText("\n\n".join(r[2] for r in rows) or "没有找到相符的记录。")

    def refresh(self):
        link = self.link
        state = "未配对 · 现在不会传输资料"
        button = "生成配对码"
        if link.pending:
            state = f"等待手机连接 · 配对码还剩 {max(0, link.timer.remainingTime() // 1000)} 秒"
            button = "取消配对"
        elif link.key:
            state = "已配对 · 等待手机连接"
            if link.last:
                when = time.strftime("%m-%d %H:%M:%S", time.localtime(link.last))
                state = ("已连接" if time.time() - link.last < 16 else "等待重连") + " · 上次收到手机记录 " + when
            button = "解除配对"
        self.retry.setVisible(bool(link.key) and link.server is None)
        self.status.setText(link.problem or state)
        self.code.setVisible(link.pending and link.server is not None)
        self.code.setText("  ".join(link.key[i:i+4] for i in range(0, 20, 4)) if link.pending else "")
        self.button.setText(button)
        peer = link.peer
        self.preview.setVisible(peer is not None)
        self.query.setVisible(peer is not None)
        if peer:
            activity = ""
            if link.last and time.time() - link.last < 16:
                life = link.life
                if life.sleep.asleep:
                    state = "睡到 " + time.strftime("%H:%M", time.localtime(life.sleep.until))
                else:
                    state = life.scheduler.blocked_reason() or "电脑负责自主活动"
                activity = " · " + state
            progress = "正在补齐" if link.more else "手机经历"
            self.summary.setText(f"{progress} · {link.counts.get('m', 0)} 条文字，{link.counts.get('f', 0)} 条记忆" + activity)
        else:
            self.summary.clear()
            self.query.clear()
        if peer is not getattr(self, "_shown", None) and not self.query.text().strip():
            self._shown = peer
            labels = {"user": "你", "character": "她", "memory": "记忆"}
            self.preview.setPlainText("\n".join(
                f"{time.strftime('%m-%d %H:%M', time.localtime(at/1000))}  {labels[role]}：{text}"
                for at, role, text in reversed(peer["memories"] + peer["messages"])
            ) if peer else "")
