"""按意思想起来（P9）：把长期记忆、资料库的每一条和她写的日记（P10）算成向量存起来；想起来的时候，把话题也算成向量，比一比哪些意思相近。

- 向量存在同一个 memory.sqlite3 的 embeddings 表里，每个向量记着是哪个模型算的、算的时候文字是什么样。
  换了模型、改了文字，就在后台重新算；没算好之前那几条照旧按字面找。
- 程序运行时把向量读进内存。比相似度不用额外的库：向量都已归一化，点积就是余弦相似度（math.sumprod）。
- 调用向量模型和比相似度都在单独的后台线程里，不卡窗口，也不和对话模型排队。结果通过 Qt 信号交回 GUI 主线程，
  数据库只在主线程里读写。
- 每天向向量模型发出的请求有上限（[memory] max_embedding_requests_per_day），记在数据库里，重启也接着算。
- 没有在「模型配置」里给「记忆库向量」选模型时，这里什么都不做，程序照旧只按字面找。
"""
from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
import sys
import time
from array import array
from collections import OrderedDict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from ati.core.lore import LoreEntry, lore_key, lore_text
from ati.llm.base import CancelToken, LLMProviderError
from ati.llm.embeddings import BATCH_SIZE, MAX_INPUT_CHARS, EmbeddingClient
from ati.memory.store import MemoryStore

log = logging.getLogger("ati.memory")

ITEM_MEMORY = "memory"
ITEM_LORE = "lore"
ITEM_DIARY = "diary"
ITEM_GROWTH = "self_model"
#: 程序启动后等一会儿再开始算（不和启动抢网络）
SYNC_DELAY_MS = 5000
#: 出错之后隔多久再试
RETRY_AFTER_MS = 10 * 60 * 1000
#: 记住最近几段话题的向量（同一段话不重复算）
QUERY_CACHE = 64
#: 每天请求次数记在 agent_state 的这个键下
BUDGET_STATE_KEY = "embedding_requests"


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


def pack(vector: Iterable[float]) -> bytes:
    """float32、小端序。"""
    values = array("f", vector)
    if sys.byteorder != "little":
        values.byteswap()
    return values.tobytes()


def unpack(blob: bytes) -> array:
    values = array("f")
    values.frombytes(blob)
    if sys.byteorder != "little":
        values.byteswap()
    return values


@dataclass(frozen=True)
class Similarities:
    """话题和每一条的余弦相似度。只有已经算出向量的条目在里面。"""

    memory: dict[int, float] = field(default_factory=dict)
    lore: dict[str, float] = field(default_factory=dict)
    diary: dict[int, float] = field(default_factory=dict)
    growth: dict[int, float] = field(default_factory=dict)


def compare(query: array, snapshot: list[tuple[tuple[str, str], tuple[str, array]]]) -> Similarities:
    """在后台线程里调用：话题的向量和每一条比一比。"""
    memory: dict[int, float] = {}
    lore: dict[str, float] = {}
    diary: dict[int, float] = {}
    growth: dict[int, float] = {}
    for (item_type, key), (_hash, vector) in snapshot:
        if len(vector) != len(query):
            continue
        cosine = math.sumprod(query, vector)
        if item_type == ITEM_MEMORY:
            memory[int(key)] = cosine
        elif item_type == ITEM_LORE:
            lore[key] = cosine
        elif item_type == ITEM_DIARY:
            diary[int(key)] = cosine
        elif item_type == ITEM_GROWTH:
            growth[int(key)] = cosine
    return Similarities(memory, lore, diary, growth)


@dataclass(frozen=True)
class SemanticStatus:
    """给「设置」→「记忆」页看的进度。"""

    model: str
    memories_done: int
    memories_total: int
    lore_done: int
    lore_total: int
    syncing: bool
    error: str
    requests_today: int
    request_limit: int
    diary_done: int = 0
    diary_total: int = 0
    growth_done: int = 0
    growth_total: int = 0


class SemanticMemory(QObject):
    #: 进度变了（算好了一批、出错了、换了模型）
    status_changed = Signal()
    #: 内部使用：后台线程把结果交回 GUI 主线程 (任务编号, 是否成功, 结果或错误)
    _job_done = Signal(int, bool, object)

    def __init__(
        self,
        store: MemoryStore,
        *,
        max_requests_per_day: int = 2000,
        growth_items: Callable[[], Iterable[dict]] = tuple,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.max_requests_per_day = max_requests_per_day
        self._growth_items = growth_items
        self._clock = clock
        self._client: EmbeddingClient | None = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ati-embed")
        self._closed = False
        #: (种类, 编号) → (算的时候文字的摘要值, 向量)
        self._index: dict[tuple[str, str], tuple[str, array]] = {}
        #: 资料库：编号 → 送去算向量的文字
        self._lore: dict[str, str] = {}
        self._queries: OrderedDict[str, array] = OrderedDict()
        self._jobs: dict[int, tuple[Callable[[bool, Any], None], CancelToken]] = {}
        self._next_job = 1
        self._syncing = False
        self._last_error = ""
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self.sync)
        self._job_done.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    # ---- 配置 ----

    @property
    def client(self) -> EmbeddingClient | None:
        return self._client

    @property
    def signature(self) -> str:
        return self._client.signature if self._client is not None else ""

    @property
    def available(self) -> bool:
        return self._client is not None and not self._closed

    def set_client(self, client: EmbeddingClient | None) -> None:
        """换向量模型（None 表示不用）。换了之后只用新模型算的向量，缺的在后台补算。"""
        old = self.signature
        self._client = client
        if self.signature == old:
            return
        self._index.clear()
        self._queries.clear()
        self._last_error = ""
        if client is not None:
            self._load()
            log.info("按意思想起来：使用向量模型 %s，已经算好的有 %d 条", client.signature, len(self._index))
            self.schedule_sync()
        else:
            log.info("按意思想起来：没有选向量模型，只按字面找")
        self.status_changed.emit()

    def set_lore(self, entries: Iterable[LoreEntry]) -> None:
        self._lore = {lore_key(entry): lore_text(entry) for entry in entries}
        self.schedule_sync()

    def reload(self) -> None:
        """记忆从备份恢复了：重新读入向量。"""
        self._index.clear()
        if self.available:
            self._load()
            self.schedule_sync()
        self.status_changed.emit()

    def _load(self) -> None:
        try:
            rows = self.store.load_embeddings(self.signature)
        except sqlite3.Error:
            log.exception("读取向量失败，这一次全部重新算")
            return
        for row in rows:
            vector = unpack(row["vector"])
            if len(vector) == row["dim"] and len(vector) > 0:
                self._index[(row["item_type"], row["item_key"])] = (row["text_hash"], vector)

    # ---- 每天的上限 ----

    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self._clock()))

    def requests_today(self) -> int:
        try:
            state = self.store.get_state(BUDGET_STATE_KEY) or {}
        except sqlite3.Error:
            return 0
        return int(state.get("count", 0)) if state.get("day") == self._today() else 0

    def _take_budget(self) -> bool:
        used = self.requests_today()
        if self.max_requests_per_day <= 0 or used >= self.max_requests_per_day:
            return False
        try:
            self.store.set_state(BUDGET_STATE_KEY, {"day": self._today(), "count": used + 1})
        except sqlite3.Error:
            log.warning("记录向量模型的请求次数失败", exc_info=True)
        return True

    # ---- 后台任务 ----

    def _submit(self, work: Callable[[CancelToken], Any], finish: Callable[[bool, Any], None]) -> None:
        job_id = self._next_job
        self._next_job += 1
        token = CancelToken()
        self._jobs[job_id] = (finish, token)
        self._executor.submit(self._run, job_id, work, token)

    def _run(self, job_id: int, work: Callable[[CancelToken], Any], token: CancelToken) -> None:
        # 本方法在后台线程中执行
        if token.cancelled:
            return
        try:
            result = work(token)
        except Exception as exc:  # noqa: BLE001 - 任何异常都要交回主线程，不能让线程悄悄死掉
            if not isinstance(exc, LLMProviderError):
                log.exception("向量任务 #%d 出现未预期的错误", job_id)
            ok, payload = False, exc
        else:
            ok, payload = True, result
        if self._closed:
            return
        try:
            self._job_done.emit(job_id, ok, payload)
        except RuntimeError:
            pass  # 程序正在退出，对象已销毁

    @Slot(int, bool, object)
    def _deliver(self, job_id: int, ok: bool, payload: object) -> None:
        job = self._jobs.pop(job_id, None)
        if job is None or self._closed:
            return
        finish, _token = job
        finish(ok, payload)

    # ---- 想起来 ----

    def lookup(self, text: str, done: Callable[[Similarities | None], None]) -> None:
        """话题和每一条的相似度。done 一定会在 GUI 主线程里被调用一次（可能马上就调用）；
        用不了（没选模型、超过每天上限、出错）时给 None。"""
        text = text.strip()[:MAX_INPUT_CHARS]
        if not self.available or not text:
            done(None)
            return
        client = self._client
        assert client is not None
        snapshot = list(self._index.items())
        cached = self._queries.get(text)
        if cached is None and not self._take_budget():
            log.info("向量模型今天的请求次数用完了（%d 次），这一次只按字面找", self.max_requests_per_day)
            done(None)
            return

        def work(cancel: CancelToken) -> tuple[array, Similarities]:
            vector = cached if cached is not None else array("f", client.embed([text], cancel).vectors[0])
            return vector, compare(vector, snapshot)

        def finish(ok: bool, payload: Any) -> None:
            if not ok:
                log.warning("算话题的向量失败，这一次只按字面找：%s", payload)
                done(None)
                return
            vector, similarities = payload
            if client is self._client:
                self._queries[text] = vector
                self._queries.move_to_end(text)
                while len(self._queries) > QUERY_CACHE:
                    self._queries.popitem(last=False)
            done(similarities)

        self._submit(work, finish)

    # ---- 算向量 ----

    def schedule_sync(self, delay_ms: int = SYNC_DELAY_MS) -> None:
        """过一会儿检查有没有还没算向量的条目（新的记忆、改过的、换了模型）。"""
        if not self.available or self._syncing:
            return
        if not self._sync_timer.isActive() or self._sync_timer.remainingTime() > delay_ms:
            self._sync_timer.start(max(0, delay_ms))

    def _wanted(self) -> dict[tuple[str, str], tuple[str, str]]:
        """现在应该有向量的条目：(种类, 编号) → (文字的摘要值, 文字)。"""
        wanted: dict[tuple[str, str], tuple[str, str]] = {}
        for row in self.store.memories(limit=1_000_000):
            wanted[(ITEM_MEMORY, str(row["id"]))] = (text_hash(row["content"]), row["content"])
        for key, text in self._lore.items():
            wanted[(ITEM_LORE, key)] = (key, text)
        for row in self.store.diary_entries(limit=1_000_000):
            text = (row["title"] + "\n" + row["content"]).strip()
            wanted[(ITEM_DIARY, str(row["id"]))] = (text_hash(text), text)
        for row in self._growth_items():
            wanted[(ITEM_GROWTH, str(row["id"]))] = (text_hash(row["content"]), row["content"])
        return wanted

    def pending(self) -> list[tuple[str, str, str, str]]:
        """还没算、或者文字改过要重算的条目：(种类, 编号, 摘要值, 文字)。"""
        wanted = self._wanted()
        # 已经删掉、失效、被取代的记忆，以及资料库里去掉的条目，不再参与比较（数据库里的向量留着，恢复有效时不用重算）
        self._index = {key: value for key, value in self._index.items() if key in wanted}
        todo = []
        for (item_type, key), (digest, text) in wanted.items():
            known = self._index.get((item_type, key))
            if known is None or known[0] != digest:
                todo.append((item_type, key, digest, text))
        return todo

    @Slot()
    def sync(self) -> None:
        """算一批（最多 BATCH_SIZE 条），算完接着算下一批，直到都算好。"""
        if not self.available or self._syncing:
            return
        try:
            todo = self.pending()
        except sqlite3.Error:
            log.exception("检查哪些记忆还没算向量时出错")
            return
        if not todo:
            self.status_changed.emit()
            return
        if not self._take_budget():
            log.info("向量模型今天的请求次数用完了（%d 次），还有 %d 条没算，明天接着算", self.max_requests_per_day, len(todo))
            self._sync_timer.start(RETRY_AFTER_MS)
            return
        client = self._client
        assert client is not None
        batch = todo[:BATCH_SIZE]
        texts = [text for _type, _key, _digest, text in batch]
        self._syncing = True
        self.status_changed.emit()

        def work(cancel: CancelToken):
            return client.embed(texts, cancel)

        def finish(ok: bool, payload: Any) -> None:
            self._syncing = False
            if client is not self._client:
                self.schedule_sync(0)  # 算的时候换了模型：这一批作废
                return
            if not ok:
                self._last_error = str(payload)
                log.warning("算向量失败（还有 %d 条没算），%d 分钟后再试：%s", len(todo), RETRY_AFTER_MS // 60000, payload)
                self._sync_timer.start(RETRY_AFTER_MS)
                self.status_changed.emit()
                return
            rows = []
            for (item_type, key, digest, _text), vector in zip(batch, payload.vectors):
                rows.append((item_type, key, digest, len(vector), pack(vector)))
            try:
                self.store.save_embeddings(client.signature, rows)
            except sqlite3.Error:
                log.exception("保存向量失败")
                self._last_error = "保存向量失败"
                self.status_changed.emit()
                return
            for item_type, key, digest, _dim, blob in rows:
                self._index[(item_type, key)] = (digest, unpack(blob))
            self._last_error = ""
            log.info("算好了 %d 条的向量（还剩 %d 条）", len(rows), len(todo) - len(rows))
            self.status_changed.emit()
            if len(todo) > len(rows):
                self._sync_timer.start(0)

        self._submit(work, finish)

    def rebuild(self) -> str:
        """用户要求重新计算：删掉现在这个模型算的全部向量，从头再算。"""
        if not self.available:
            return "没有选向量模型"
        if self._syncing:
            return "正在算，请等这一批算完再试"
        try:
            removed = self.store.delete_embeddings(self.signature)
        except sqlite3.Error as exc:
            return f"删除旧的向量失败：{exc}"
        self._index.clear()
        self._queries.clear()
        self._last_error = ""
        log.info("用户要求重新计算向量：删掉了 %s 的 %d 条", self.signature, removed)
        self.schedule_sync(0)
        self.status_changed.emit()
        return f"已经删掉 {removed} 条旧的向量，正在重新计算"

    def status(self) -> SemanticStatus:
        counts = {name: [0, 0] for name in (ITEM_MEMORY, ITEM_LORE, ITEM_DIARY, ITEM_GROWTH)}
        if self.available:
            try:
                wanted = self._wanted()
            except sqlite3.Error:
                wanted = {}
            for (item_type, key), (digest, _text) in wanted.items():
                known = self._index.get((item_type, key))
                done = known is not None and known[0] == digest
                counts[item_type][0] += done
                counts[item_type][1] += 1
        return SemanticStatus(
            model=self.signature,
            memories_done=counts[ITEM_MEMORY][0], memories_total=counts[ITEM_MEMORY][1],
            lore_done=counts[ITEM_LORE][0], lore_total=counts[ITEM_LORE][1],
            diary_done=counts[ITEM_DIARY][0], diary_total=counts[ITEM_DIARY][1],
            growth_done=counts[ITEM_GROWTH][0], growth_total=counts[ITEM_GROWTH][1],
            syncing=self._syncing,
            error=self._last_error,
            requests_today=self.requests_today() if self.available else 0,
            request_limit=self.max_requests_per_day,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._sync_timer.stop()
        for _finish, token in self._jobs.values():
            token.cancel()
        self._jobs.clear()
        self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "ITEM_LORE",
    "ITEM_MEMORY",
    "SemanticMemory",
    "SemanticStatus",
    "Similarities",
    "compare",
    "pack",
    "text_hash",
    "unpack",
]
