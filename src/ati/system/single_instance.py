"""只运行一个程序：同一个数据文件夹只允许一个 ATI 在运行。

第二次启动时，新启动的程序发现已经有一个在运行，就通知它把角色窗口显示出来，然后自己退出。
这样不会有两个程序同时写同一份记忆。

- 用数据文件夹里的锁文件（ati.lock）判断有没有别的在运行。程序异常退出留下的锁，
  下一次启动时会被认出来（记录的进程已经不在了）并自动清掉。
- 用本机的命名管道（QLocalServer）传话。名字由数据文件夹的路径算出来，不同的数据文件夹互不影响。
"""
from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger("ati.system")

LOCK_FILENAME = "ati.lock"
SHOW_MESSAGE = b"show\n"
#: 已经在运行的程序收到以后回这一句（1.29.1）：新启动的等到它才挂断，免得话还没被读就断了
ACK_MESSAGE = b"ok\n"


def server_name(data_dir: Path) -> str:
    key = str(Path(data_dir).resolve()).lower().encode("utf-8")
    return "ATI-" + hashlib.sha1(key).hexdigest()[:16]


class SingleInstance(QObject):
    #: 另一个启动的程序请求显示窗口
    show_requested = Signal()

    def __init__(self, data_dir: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.name = server_name(self.data_dir)
        self._lock: QLockFile | None = None
        self._server: QLocalServer | None = None
        self._sockets: list[QLocalSocket] = []

    def acquire(self) -> bool:
        """抢到锁返回 True（这是唯一在运行的程序），并开始等别的程序传话。别的程序已经在运行时返回 False。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.data_dir / LOCK_FILENAME))
        lock.setStaleLockTime(0)  # 不按时间判断过期，只看记录的进程还在不在
        if not lock.tryLock(200):
            return False
        self._lock = lock
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.name):
            QLocalServer.removeServer(self.name)  # 类 Unix 系统上上次异常退出可能留下旧的
            if not server.listen(self.name):
                log.warning("无法接收第二次启动的通知：%s（不影响使用）", server.errorString())
                return True
        server.newConnection.connect(self._on_connection)
        self._server = server
        return True

    def notify_running(self, timeout_s: float = 3.0) -> bool:
        """告诉已经在运行的程序把窗口显示出来。它可能还在启动，多试几次。返回是否送到了。"""
        deadline = time.monotonic() + timeout_s
        while True:
            socket = QLocalSocket()
            socket.connectToServer(self.name)
            if socket.waitForConnected(300):
                socket.write(SHOW_MESSAGE)
                socket.flush()
                socket.waitForBytesWritten(500)
                # 1.29.1：等它回「收到」再挂断（以前写完马上断，Windows 上有时话没被读到就丢了）。
                # 老版本不回话，最多等一秒照样算送到
                socket.waitForReadyRead(1000)
                socket.disconnectFromServer()
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    def release(self) -> None:
        for socket in self._sockets:
            socket.abort()
            socket.deleteLater()
        self._sockets.clear()
        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
        if self._lock is not None:
            self._lock.unlock()
            self._lock = None

    def _on_connection(self) -> None:
        assert self._server is not None
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            self._sockets.append(socket)
            socket.readyRead.connect(self._on_ready)
            if socket.bytesAvailable():
                self._on_ready(socket)

    def _on_ready(self, socket: QLocalSocket | None = None) -> None:
        for item in [socket] if socket is not None else list(self._sockets):
            if not item.bytesAvailable():
                continue
            data = bytes(item.readAll())
            if SHOW_MESSAGE.strip() in data:
                item.write(ACK_MESSAGE)
                item.flush()
                log.info("又启动了一次：把已经在运行的窗口显示出来")
                self.show_requested.emit()
