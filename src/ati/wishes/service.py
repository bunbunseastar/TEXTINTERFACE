"""她想要的东西（P16）。

用户 2026-12-05 定：「她说出来之后加入她想要清单，放进工作区才算给」。

- 她用 want 说想要什么、为什么：记进记忆库的 wishes 表，并在工作区「收到的」文件夹里给这件东西建一个文件夹
  （「收到的/3 一张猫的照片」）；
- 用户把文件放进那个文件夹：这件东西算给了，叫醒她告诉她收到了什么（文件名、种类、大小）；
- 直接放在「收到的」里、不在哪件东西文件夹里的文件：也告诉她多了什么；
- 用户在「设置」→「她想要的」里点「不给」：同样告诉她，可以写一句原因。

她能不能打开文件看内容（P17 的 read_file，并且工作区是默认的这个）由 can_read 决定，告诉她的时候照实说。
文件刚放进来可能还在复制：大小两次检查都一样才算放好了。程序没开着时放进来的，下次启动时也会发现。

只在 GUI 主线程里用（和 MemoryStore 同一个数据库连接）。
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal

from ati.core.events import WISH_ANSWERED, Event
from ati.memory.store import MemoryRejected, MemoryStore

log = logging.getLogger("ati.wishes")

#: 「收到的」文件夹的名字（在工作区里）
RECEIVED = "收到的"
MAX_ITEM = 40
MAX_WHY = 200
#: 同时最多几件还没有回音的
MAX_OPEN = 10
#: 文件放进来以后，隔多久再看一次大小（毫秒）：两次一样才算放好了
SETTLE_MS = 2000
#: 不靠系统通知、自己每隔多久看一次（毫秒）
POLL_MS = 60_000
#: 正在复制、下载的临时文件，不算
_TEMPORARY = re.compile(r"^(~\$|\.)|\.(tmp|part|crdownload|download|partial)$", re.IGNORECASE)
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

STATUS_TEXT = {"open": "还在等", "given": "给了", "declined": "不给"}

KINDS = (
    ((".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff"), "图片"),
    ((".mp4", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".flv", ".m4v"), "视频"),
    ((".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"), "音频"),
    ((".pdf",), "PDF"),
    ((".doc", ".docx"), "Word 文档"),
    ((".ppt", ".pptx"), "PPT"),
    ((".xls", ".xlsx", ".csv"), "表格"),
    ((".epub", ".mobi", ".azw3"), "电子书"),
    ((".txt", ".md"), "文字"),
    ((".zip", ".rar", ".7z"), "压缩包"),
)


def kind_of(name: str) -> str:
    suffix = Path(name).suffix.lower()
    for suffixes, kind in KINDS:
        if suffix in suffixes:
            return kind
    return f"{suffix[1:].upper()} 文件" if suffix else "文件"


def human_size(size: int) -> str:
    if size < 1024:
        return f"{size} 字节"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    if size < 1024 ** 3:
        return f"{size / 1024 / 1024:.1f} MB"
    return f"{size / 1024 ** 3:.1f} GB"


def folder_name(wish_id: int, item: str) -> str:
    """给一件东西建的文件夹名：「3 一张猫的照片」。去掉文件名里不能用的字符。"""
    safe = _UNSAFE.sub("", item).strip().strip(".")
    safe = " ".join(safe.split())[:MAX_ITEM]
    return f"{wish_id} {safe}".strip()


def _normal(item: str) -> str:
    return "".join(item.split()).lower()


@dataclass(frozen=True)
class WantResult:
    wish_id: int
    #: added 新记下 / duplicate 和一件还在等的一样，没有新增
    outcome: str
    #: 给它建的文件夹（相对工作区）
    folder: str
    open_count: int


class WishService(QObject):
    #: 清单变了（新的、给了、不给）
    changed = Signal()
    #: 有了回音：(wish_id, "given" / "declined")
    answered = Signal(int, str)

    def __init__(
        self,
        store: MemoryStore,
        workspace: Path,
        *,
        publish: Callable[[Event], None],
        clock: Callable[[], float] = time.time,
        watch: bool = True,
        can_read: Callable[[], bool] = lambda: False,
        parent: QObject | None = None,
    ) -> None:
        """can_read：她现在能不能用 read_file 打开「收到的」里的文件（开放了，并且工作区就是这个文件夹）。"""
        super().__init__(parent)
        self.store = store
        self._can_read = can_read
        self.workspace = Path(workspace)
        self._publish = publish
        self._clock = clock
        #: 刚看到、还没确认放好的文件：相对路径 → 大小
        self._settling: dict[str, int] = {}
        self._closed = False
        self._watcher: QFileSystemWatcher | None = None
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.timeout.connect(self.scan)
        self._poll: QTimer | None = None
        self.problem = ""
        try:
            self.received_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.problem = f"建不了工作区文件夹 {self.received_dir}：{exc}"
            log.error(self.problem)
        if watch:
            self._watcher = QFileSystemWatcher(self)
            self._watcher.directoryChanged.connect(lambda _path: self._soon())
            self._watch_folders()
            self._poll = QTimer(self)
            self._poll.setInterval(POLL_MS)
            self._poll.timeout.connect(self.scan)
            self._poll.start()

    @property
    def conn(self):
        return self.store.conn

    @property
    def received_dir(self) -> Path:
        return self.workspace / RECEIVED

    def close(self) -> None:
        # 关掉之后文件夹的变化（例如退出时删掉临时文件夹）不能再触发查看：记忆库已经关了
        self._closed = True
        self._settle_timer.stop()
        if self._poll is not None:
            self._poll.stop()
        if self._watcher is not None:
            self._watcher.blockSignals(True)

    # ---- 她要 ----

    def want(self, item: str, why: str = "", *, event_id: int | None = None) -> WantResult:
        item = " ".join(item.split())[:MAX_ITEM]
        why = " ".join(why.split())[:MAX_WHY]
        if not item:
            raise MemoryRejected("没写要什么")
        for row in self.open_wishes():
            if _normal(row["item"]) == _normal(item):
                return WantResult(row["id"], "duplicate", f"{RECEIVED}/{row['folder']}", len(self.open_wishes()))
        if len(self.open_wishes()) >= MAX_OPEN:
            raise MemoryRejected(f"还在等的已经有 {MAX_OPEN} 件了，等用户回音之后再要")
        if event_id is not None and not self.store.event_exists(event_id):
            event_id = None
        with self.store.transaction():
            cursor = self.conn.execute(
                "INSERT INTO wishes (at, item, why, folder, event_id) VALUES (?, ?, ?, '', ?)",
                (self._clock(), item, why, event_id),
            )
            wish_id = int(cursor.lastrowid)
            folder = folder_name(wish_id, item)
            self.conn.execute("UPDATE wishes SET folder = ? WHERE id = ?", (folder, wish_id))
        try:
            (self.received_dir / folder).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.error("建不了「%s」的文件夹：%s", item, exc)
        self._watch_folders()
        log.info("她想要：%s（%s）", item, why)
        self.changed.emit()
        return WantResult(wish_id, "added", f"{RECEIVED}/{folder}", len(self.open_wishes()))

    # ---- 用户 ----

    def decline(self, wish_id: int, reason: str = "") -> None:
        """用户说不给。"""
        wish = self.get(wish_id)
        if wish is None or wish["status"] != "open":
            return
        reason = " ".join(reason.split())[:MAX_WHY]
        self.conn.execute(
            "UPDATE wishes SET status = 'declined', answered_at = ?, answer = ? WHERE id = ?",
            (self._clock(), reason, wish_id),
        )
        detail = f"用户说你想要的「{wish['item']}」（第 {wish_id} 件）不给" + (f"：{reason}" if reason else "。")
        log.info("不给：%s（%s）", wish["item"], reason)
        self._publish(Event(WISH_ANSWERED, (detail,)))
        self.answered.emit(wish_id, "declined")
        self.changed.emit()

    # ---- 收到的文件 ----

    def _soon(self) -> None:
        if not self._closed:
            self._settle_timer.start(SETTLE_MS)

    def _watch_folders(self) -> None:
        if self._watcher is None or not self.received_dir.is_dir():
            return
        folders = [str(self.received_dir)] + [str(p) for p in self.received_dir.iterdir() if p.is_dir()]
        missing = [f for f in folders if f not in self._watcher.directories()]
        if missing:
            self._watcher.addPaths(missing)

    def _files(self) -> dict[str, int]:
        """「收到的」里现在的文件（只看这一层和下一层）：相对路径 → 大小。"""
        found: dict[str, int] = {}
        if not self.received_dir.is_dir():
            return found
        try:
            for entry in self.received_dir.iterdir():
                children = [entry] if entry.is_file() else (list(entry.iterdir()) if entry.is_dir() else [])
                for path in children:
                    if path.is_file() and not _TEMPORARY.search(path.name):
                        found[path.relative_to(self.received_dir).as_posix()] = path.stat().st_size
        except OSError as exc:
            log.warning("看不了「收到的」文件夹：%s", exc)
        return found

    def scan(self) -> list[Event]:
        """看看「收到的」里有没有新放好的文件；有就记下、告诉她。返回发出去的事件。"""
        if self._closed:
            return []
        self._watch_folders()
        known = {row["path"] for row in self.conn.execute("SELECT path FROM received_files")}
        current = self._files()
        ready: dict[str, int] = {}
        waiting: dict[str, int] = {}
        for path, size in current.items():
            if path in known:
                continue
            if self._settling.get(path) == size:
                ready[path] = size
            else:
                waiting[path] = size
        self._settling = waiting
        if waiting:
            self._soon()
        if not ready:
            return []
        folders = {row["folder"]: dict(row) for row in self.conn.execute("SELECT * FROM wishes")}
        by_wish: dict[int, list[tuple[str, int]]] = {}
        loose: list[tuple[str, int]] = []
        now = self._clock()
        with self.store.transaction():
            for path, size in sorted(ready.items()):
                top, _, rest = path.partition("/")
                wish = folders.get(top) if rest else None
                self.conn.execute(
                    "INSERT OR IGNORE INTO received_files (at, path, size, wish_id) VALUES (?, ?, ?, ?)",
                    (now, path, size, wish["id"] if wish else None),
                )
                if wish is not None:
                    by_wish.setdefault(wish["id"], []).append((rest, size))
                else:
                    loose.append((path, size))
        events = []
        details: list[str] = []
        given: list[int] = []
        for wish_id, files in by_wish.items():
            wish = next(w for w in folders.values() if w["id"] == wish_id)
            listing = "、".join(f"{name}（{kind_of(name)}，{human_size(size)}）" for name, size in files)
            if wish["status"] == "open":
                self.conn.execute(
                    "UPDATE wishes SET status = 'given', answered_at = ?, answer = ? WHERE id = ?",
                    (now, "、".join(name for name, _ in files)[:500], wish_id),
                )
                given.append(wish_id)
                details.append(f"你想要的「{wish['item']}」（第 {wish_id} 件），用户放进来了：{listing}。")
            else:
                details.append(f"用户又往「{wish['item']}」（第 {wish_id} 件）的文件夹里放了：{listing}。")
        if loose:
            listing = "、".join(f"{path}（{kind_of(path)}，{human_size(size)}）" for path, size in loose)
            details.append(f"工作区「{RECEIVED}」文件夹里多了：{listing}（不在哪件你想要的东西的文件夹里）。")
        if details:
            if self._can_read():
                details.append(f"想看里面的内容，可以用 read_file 打开（路径从「{RECEIVED}/」开始写）。")
            else:
                details.append("现在你还打不开文件看里面的内容，只知道文件名、种类和大小。")
            event = Event(WISH_ANSWERED, tuple(details))
            log.info("收到的文件：%s", "；".join(details[:-1]))
            self._publish(event)
            events.append(event)
        for wish_id in given:
            self.answered.emit(wish_id, "given")
        self.changed.emit()
        return events

    # ---- 查询 ----

    def get(self, wish_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM wishes WHERE id = ?", (wish_id,)).fetchone()
        return dict(row) if row is not None else None

    def wishes(self) -> list[dict[str, Any]]:
        """全部，最近的在前，每件带上收到的文件。"""
        rows = [dict(row) for row in self.conn.execute("SELECT * FROM wishes ORDER BY id DESC")]
        for row in rows:
            row["files"] = [
                dict(f) for f in self.conn.execute(
                    "SELECT path, size, at FROM received_files WHERE wish_id = ? ORDER BY id", (row["id"],)
                )
            ]
        return rows

    def open_wishes(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.conn.execute("SELECT * FROM wishes WHERE status = 'open' ORDER BY id")]

    def folder_of(self, wish_id: int) -> Path | None:
        wish = self.get(wish_id)
        return self.received_dir / wish["folder"] if wish is not None else None

    def describe_for_model(self) -> str:
        """「你想要的东西」：还在等的（最多 MAX_OPEN 件）和三天内有了回音的。没有时为空。"""
        lines = []
        for row in self.open_wishes():
            lines.append(f"- 第 {row['id']} 件「{row['item']}」：还在等" + (f"（你说：{row['why']}）" if row["why"] else ""))
        recent = self.conn.execute(
            "SELECT * FROM wishes WHERE status != 'open' AND answered_at >= ? ORDER BY answered_at DESC LIMIT 5",
            (self._clock() - 3 * 86400,),
        ).fetchall()
        for row in recent:
            if row["status"] == "given":
                lines.append(f"- 第 {row['id']} 件「{row['item']}」：用户给了（{row['answer']}）")
            else:
                lines.append(f"- 第 {row['id']} 件「{row['item']}」：用户说不给" + (f"（{row['answer']}）" if row["answer"] else ""))
        return "\n".join(lines)
