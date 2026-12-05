"""在后台线程中调用模型，保证 GUI 主线程不被阻塞。

请求按提交顺序一个一个执行（同一时间只有一个模型请求），结果通过 Qt 信号
送回 GUI 主线程。请求可以取消：取消后不会再有任何信号送出，
正在进行的网络连接会被直接关闭。
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Qt, Signal, Slot

from ati.llm.base import CancelToken, LLMProvider, LLMProviderError, LLMRequest

log = logging.getLogger("ati.model")


class ModelRunner(QObject):
    #: 请求成功：(请求编号, LLMResponse)
    succeeded = Signal(int, object)
    #: 请求失败：(请求编号, LLMProviderError)
    failed = Signal(int, object)

    #: 内部使用：后台线程把结果交回 GUI 主线程 (请求编号, 是否成功, 结果或错误)
    _completed = Signal(int, bool, object)

    def __init__(self, provider: LLMProvider, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._provider = provider
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ati-model")
        self._next_id = 1
        self._closed = False
        self._lock = threading.Lock()
        self._tokens: dict[int, CancelToken] = {}
        # 强制排队投递：无论外部怎样连接 succeeded / failed，它们都在 GUI 主线程中发出
        self._completed.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self._prepare_in_background(provider)

    @property
    def provider(self) -> LLMProvider:
        return self._provider

    def set_provider(self, provider: LLMProvider) -> None:
        """切换模型后端。之后提交的请求使用新的后端；已经提交的请求不受影响。"""
        self._provider = provider
        self._prepare_in_background(provider)

    def _prepare_in_background(self, provider: LLMProvider) -> None:
        """让后端在后台线程里提前做好耗时的准备（例如载入体积很大的组件），不占用界面线程。"""
        if not self._closed:
            self._executor.submit(self._prepare, provider)

    @staticmethod
    def _prepare(provider: LLMProvider) -> None:
        # 本方法在后台线程中执行
        try:
            provider.prepare()
        except Exception:  # noqa: BLE001 - 准备只是为了让第一次请求快一点，失败不影响使用
            log.debug("模型后端的准备工作没有完成", exc_info=True)

    @property
    def pending_count(self) -> int:
        """已提交、尚未结束也没有被取消的请求数。"""
        with self._lock:
            return len(self._tokens)

    def submit(self, request: LLMRequest) -> int:
        """提交一次模型请求，立即返回请求编号。结果稍后通过信号送达。"""
        if self._closed:
            raise RuntimeError("ModelRunner 已关闭")
        request_id = self._next_id
        self._next_id += 1
        token = CancelToken()
        with self._lock:
            self._tokens[request_id] = token
        self._executor.submit(self._run, request_id, request, self._provider, token)
        return request_id

    def cancel(self, request_id: int) -> bool:
        """取消一次请求。取消之后不会再收到它的任何信号。返回是否真的取消了什么。"""
        with self._lock:
            token = self._tokens.pop(request_id, None)
        if token is None:
            return False
        token.cancel()
        return True

    def cancel_all(self) -> int:
        with self._lock:
            tokens, self._tokens = list(self._tokens.values()), {}
        for token in tokens:
            token.cancel()
        return len(tokens)

    def shutdown(self) -> None:
        """停止接收新请求，取消全部未完成的请求。不等待后台线程。"""
        if self._closed:
            return
        self._closed = True
        self.cancel_all()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _run(self, request_id: int, request: LLMRequest, provider: LLMProvider, token: CancelToken) -> None:
        # 本方法在后台线程中执行
        if token.cancelled:
            return
        try:
            response = provider.generate(request, token)
        except LLMProviderError as exc:
            self._hand_back(request_id, False, exc)
        except Exception as exc:  # noqa: BLE001 - 后端的任何异常都不能让线程悄悄死掉
            log.exception("模型请求 #%d 出现未预期的错误", request_id)
            self._hand_back(
                request_id, False, LLMProviderError(f"{type(exc).__name__}: {exc}", kind="invalid_response")
            )
        else:
            self._hand_back(request_id, True, response)

    def _hand_back(self, request_id: int, ok: bool, payload: object) -> None:
        # 仍在后台线程中：只负责把结果排进 GUI 主线程的事件队列
        if self._closed:
            return
        try:
            self._completed.emit(request_id, ok, payload)
        except RuntimeError:
            pass  # 程序正在退出，对象已销毁

    @Slot(int, bool, object)
    def _deliver(self, request_id: int, ok: bool, payload: object) -> None:
        # 在 GUI 主线程中执行
        with self._lock:
            token = self._tokens.pop(request_id, None)
        if self._closed or token is None:
            return  # 已取消：结果作废
        if ok:
            self.succeeded.emit(request_id, payload)
        else:
            self.failed.emit(request_id, payload)
