"""动作执行器：按顺序执行动作队列，并为每条动作给出执行结果。

一条动作在真正执行之前依次经过：
指令格式 → 注册表查找 → 权限检查 → 参数校验 → 频率限制。任何一步不通过，
这条动作都不会执行，并得到一个说明原因的结果；同一批中其余的动作照常继续。

执行器从不阻塞：需要时间的动作（逐字输出、等待）由定时器和信号驱动，
期间界面保持响应，用户随时可以暂停或退出。

用户暂停时，正在执行和排队等待的动作全部立即取消；暂停期间提交的动作不会执行。
程序退出时同样立即取消全部动作。

线程约定：执行器只能在 GUI 主线程中使用。
"""
from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ati.actions.permissions import PermissionManager
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import (
    CODE_CANCELLED_BY_NEW_EVENT,
    CODE_CANCELLED_BY_PAUSE,
    CODE_CANCELLED_BY_SHUTDOWN,
    CODE_CANCELLED_BY_USER,
    CODE_HANDLER_ERROR,
    CODE_INVALID_FORMAT,
    CODE_INVALID_PARAMS,
    CODE_OK,
    CODE_PAUSED,
    CODE_NOT_GRANTED,
    CODE_PERMISSION_DENIED,
    CODE_QUEUE_FULL,
    CODE_RATE_LIMITED,
    CODE_SHUTTING_DOWN,
    CODE_UNKNOWN_ACTION,
    ActionData,
    ActionRequest,
    ActionResult,
    Status,
    describe_validation_error,
)
from ati.body.base import Body

log = logging.getLogger("ati.actions")

#: 连续执行多少条「立即完成」的动作后让出一次事件循环，保证界面不卡顿
MAX_SYNC_ACTIONS_PER_PUMP = 20

_CANCEL_MESSAGES = {
    CODE_CANCELLED_BY_PAUSE: "用户暂停，动作已取消",
    CODE_CANCELLED_BY_SHUTDOWN: "程序退出，动作已取消",
    CODE_CANCELLED_BY_USER: "动作已被取消",
    CODE_CANCELLED_BY_NEW_EVENT: "等待期间收到了新的事件，等待和它之后的动作没有执行",
}


class ActionError(Exception):
    """动作的执行函数用它说明「这条动作不能执行」。"""

    status: Status = "error"

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ActionRejected(ActionError):
    """参数在当前条件下不可接受。"""

    status = "invalid"


class ActionDenied(ActionError):
    """权限规则不允许。"""

    status = "denied"


class ActionContext(QObject):
    """动作的执行函数能接触到的全部东西：身体接口、权限规则和两个等待工具。

    这里没有窗口对象，也没有执行器本身。
    """

    def __init__(
        self,
        body: Body,
        permissions: PermissionManager,
        window_recoverable: Callable[[], bool],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.body = body
        self.permissions = permissions
        self._window_recoverable = window_recoverable
        self._output_waiters: dict[int, tuple[Callable[[], None], Callable[[], None]]] = {}
        self._timer_callbacks: dict[QTimer, Callable[[], None]] = {}
        body.signals.output_finished.connect(self._on_output_finished)
        body.signals.output_cancelled.connect(self._on_output_cancelled)

    def window_recoverable(self) -> bool:
        """窗口被隐藏后，用户是否有办法自己把它找回来（例如托盘图标）。"""
        try:
            return bool(self._window_recoverable())
        except Exception:  # noqa: BLE001 - 判断不了就按「找不回来」处理
            log.exception("判断窗口能否找回时出错")
            return False

    def watch_output(
        self, output_id: int, on_finished: Callable[[], None], on_cancelled: Callable[[], None]
    ) -> None:
        """在某段文字输出完成或被取消时得到通知（只通知一次）。"""
        self._output_waiters[output_id] = (on_finished, on_cancelled)

    def forget_output(self, output_id: int) -> None:
        self._output_waiters.pop(output_id, None)

    def start_timer(self, milliseconds: int, callback: Callable[[], None]) -> QTimer:
        """启动一个一次性定时器。不阻塞。要提前结束时调用 cancel_timer。

        回调由上下文自己保管，不直接接在定时器上：这样定时器被销毁时不会连带释放别的对象，
        销毁的先后顺序就不会出问题。
        """
        timer = QTimer(self)
        timer.setSingleShot(True)
        self._timer_callbacks[timer] = callback
        timer.timeout.connect(self._on_timer_fired)
        timer.start(max(0, int(milliseconds)))
        return timer

    def cancel_timer(self, timer: QTimer | None) -> None:
        """停止并丢弃一个定时器。它的回调不会再被调用。可以重复调用。"""
        if timer is None or self._timer_callbacks.pop(timer, None) is None:
            return
        timer.stop()
        timer.deleteLater()

    @Slot()
    def _on_timer_fired(self) -> None:
        timer = self.sender()
        callback = self._timer_callbacks.pop(timer, None)
        if callback is None:
            return
        timer.deleteLater()
        callback()

    @Slot(int)
    def _on_output_finished(self, output_id: int) -> None:
        waiter = self._output_waiters.pop(output_id, None)
        if waiter is not None:
            waiter[0]()

    @Slot(int)
    def _on_output_cancelled(self, output_id: int) -> None:
        waiter = self._output_waiters.pop(output_id, None)
        if waiter is not None:
            waiter[1]()


class Completion:
    """交给执行函数的「完成凭证」。

    立即完成的动作在函数内直接调用 succeed；需要时间的动作先用 on_cancel 登记
    「被取消时如何收尾」，等事情做完再调用 succeed。每个凭证只生效一次。
    """

    def __init__(self, executor: "ActionExecutor", spec: ActionSpec) -> None:
        self._executor = executor
        self._spec = spec
        self._resolved = False
        self._cancel_callback: Callable[[], None] | None = None

    @property
    def resolved(self) -> bool:
        return self._resolved

    def on_cancel(self, callback: Callable[[], None]) -> None:
        self._cancel_callback = callback

    def succeed(self, data: ActionData) -> None:
        if self._resolved:
            return
        if not isinstance(data, self._spec.result_model):
            self.fail(
                CODE_HANDLER_ERROR,
                f"动作 {self._spec.name} 返回的数据类型不对：{type(data).__name__}",
            )
            return
        self._resolved = True
        self._executor._complete(self, "ok", CODE_OK, "", data.model_dump(mode="json"))

    def fail(self, code: str, message: str, status: Status = "error") -> None:
        if self._resolved:
            return
        self._resolved = True
        self._executor._complete(self, status, code, message, None)

    def _cancel(self) -> None:
        """由执行器调用：让执行函数收尾。之后这个凭证不再生效。"""
        if self._resolved:
            return
        self._resolved = True
        callback, self._cancel_callback = self._cancel_callback, None
        if callback is not None:
            try:
                callback()
            except Exception:  # noqa: BLE001 - 收尾出错不能妨碍取消
                log.exception("取消动作 %s 时收尾出错", self._spec.name)


@dataclass
class _Entry:
    batch_id: int
    index: int
    item: Any
    #: 提交时就已经确定的结果（例如队列已满）
    preset: tuple[Status, str, str] | None = None


@dataclass
class _Batch:
    size: int
    results: list[ActionResult] = field(default_factory=list)


@dataclass
class _Running:
    entry: _Entry
    name: str
    completion: Completion
    started_at: float


def _item_name(item: Any) -> str:
    """尽量从一条（可能不合法的）指令里取出动作名称，仅用于结果显示。"""
    if isinstance(item, ActionRequest):
        return item.action
    if isinstance(item, dict):
        name = item.get("action")
        if isinstance(name, str):
            return name[:64]
    return ""


class ActionExecutor(QObject):
    #: 一条动作通过了全部检查，开始执行（批次编号、批内序号、动作名称）
    action_started = Signal(int, int, str)
    #: 一条动作有了结果（ActionResult）
    action_finished = Signal(object)
    #: 一批动作全部有了结果（批次编号、list[ActionResult]）
    batch_finished = Signal(int, object)
    #: 队列里的动作全部处理完了
    idle = Signal()

    def __init__(
        self,
        registry: ActionRegistry,
        permissions: PermissionManager,
        body: Body,
        *,
        window_recoverable: Callable[[], bool] = lambda: False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._registry = registry
        self._permissions = permissions
        self._body = body
        # 不设父对象：执行函数无法从上下文反过来找到执行器
        self._context = ActionContext(body, permissions, window_recoverable)
        self._queue: deque[_Entry] = deque()
        self._batches: dict[int, _Batch] = {}
        self._current: _Running | None = None
        self._next_batch_id = 1
        self._pump_scheduled = False
        self._pumping = False
        self._closed = False
        self._was_busy = False
        self._empty_batches: list[int] = []
        body.signals.paused_changed.connect(self._on_paused_changed)

    # ---- 状态 ----

    @property
    def registry(self) -> ActionRegistry:
        return self._registry

    @property
    def permissions(self) -> PermissionManager:
        return self._permissions

    @property
    def is_busy(self) -> bool:
        return self._current is not None or bool(self._queue)

    @property
    def pending_count(self) -> int:
        """正在执行和排队等待执行的动作数。提交时就被拒绝的动作不占位置。"""
        waiting = sum(1 for entry in self._queue if entry.preset is None)
        return waiting + (1 if self._current is not None else 0)

    @property
    def current_action(self) -> str | None:
        return self._current.name if self._current is not None else None

    @property
    def is_closed(self) -> bool:
        return self._closed

    # ---- 提交与取消 ----

    def submit(self, items: Iterable[Any]) -> int:
        """提交一批动作，按顺序执行。立即返回批次编号，结果通过信号给出。

        每一项可以是 ActionRequest，也可以是尚未校验的字典（例如模型输出解析后的内容）。
        """
        entries = list(items)
        batch_id = self._next_batch_id
        self._next_batch_id += 1
        self._batches[batch_id] = _Batch(size=len(entries))

        preset: tuple[Status, str, str] | None = None
        if self._closed:
            preset = ("denied", CODE_SHUTTING_DOWN, "程序正在退出，不再执行动作")
        elif self._body.is_paused:
            preset = ("denied", CODE_PAUSED, "已暂停：暂停期间不执行动作")
        else:
            limit = self._permissions.limits.max_queue_length
            if self.pending_count + len(entries) > limit:
                preset = (
                    "denied",
                    CODE_QUEUE_FULL,
                    f"排队的动作太多（上限 {limit} 条），这一批没有执行",
                )

        if not entries:
            # 空的一批（例如角色选择什么都不做）也要有「这一批结束了」的通知
            self._empty_batches.append(batch_id)
        for index, item in enumerate(entries):
            self._queue.append(_Entry(batch_id, index, item, preset))
        self._was_busy = True
        self._schedule_pump()
        return batch_id

    def cancel_all(self, code: str = CODE_CANCELLED_BY_USER) -> int:
        """立即取消正在执行和排队等待的全部动作。返回被取消的动作数。"""
        return self._cancel(lambda entry: True, code)

    def cancel_batch(self, batch_id: int, code: str = CODE_CANCELLED_BY_USER) -> int:
        """立即取消某一批中尚未完成的动作。返回被取消的动作数。"""
        return self._cancel(lambda entry: entry.batch_id == batch_id, code)

    def cancel_queued_in_batch(self, batch_id: int, code: str = CODE_CANCELLED_BY_USER) -> int:
        """取消某一批中还没有开始执行的动作；正在执行的那一条让它做完。返回被取消的动作数。"""
        running = self._current.entry if self._current is not None else None
        return self._cancel(lambda entry: entry.batch_id == batch_id and entry is not running, code)

    def shutdown(self) -> None:
        """程序退出时调用：取消全部动作，之后不再执行任何动作。可以重复调用。"""
        if self._closed:
            return
        self._closed = True
        cancelled = self.cancel_all(CODE_CANCELLED_BY_SHUTDOWN)
        if cancelled:
            log.info("退出时取消了 %d 条尚未完成的动作", cancelled)

    # ---- 内部：取消 ----

    def _cancel(self, selector: Callable[[_Entry], bool], code: str) -> int:
        message = _CANCEL_MESSAGES.get(code, "动作已被取消")
        cancelled: list[tuple[_Entry, str, float | None]] = []

        running = self._current
        if running is not None and selector(running.entry):
            self._current = None
            running.completion._cancel()
            cancelled.append((running.entry, running.name, running.started_at))

        kept: deque[_Entry] = deque()
        refused: list[_Entry] = []
        for entry in self._queue:
            if not selector(entry):
                kept.append(entry)
            elif entry.preset is not None:
                refused.append(entry)  # 提交时就被拒绝的动作：照原样给出结果
            else:
                cancelled.append((entry, _item_name(entry.item), None))
        self._queue = kept

        for entry, name, started_at in cancelled:
            self._emit_result(entry, name, "cancelled", code, message, None, started_at)
        for entry in refused:
            status, refused_code, refused_message = entry.preset
            self._emit_result(
                entry, _item_name(entry.item), status, refused_code, refused_message, None, None
            )
        if cancelled or refused:
            self._schedule_pump()
        return len(cancelled)

    @Slot(bool)
    def _on_paused_changed(self, paused: bool) -> None:
        if paused:
            cancelled = self.cancel_all(CODE_CANCELLED_BY_PAUSE)
            if cancelled:
                log.info("用户暂停：取消了 %d 条尚未完成的动作", cancelled)

    # ---- 内部：执行 ----

    def _schedule_pump(self) -> None:
        if not self._pump_scheduled:
            self._pump_scheduled = True
            QTimer.singleShot(0, self._pump)

    @Slot()
    def _pump(self) -> None:
        self._pump_scheduled = False
        if self._pumping:
            return
        self._pumping = True
        try:
            while self._empty_batches:
                self.batch_finished.emit(self._empty_batches.pop(0), [])
            handled = 0
            while self._current is None and self._queue:
                if handled >= MAX_SYNC_ACTIONS_PER_PUMP:
                    self._schedule_pump()
                    return
                self._start(self._queue.popleft())
                handled += 1
        finally:
            self._pumping = False
        if not self.is_busy and self._was_busy:
            self._was_busy = False
            self.idle.emit()

    def _start(self, entry: _Entry) -> None:
        name = _item_name(entry.item)

        if entry.preset is not None:
            status, code, message = entry.preset
            self._emit_result(entry, name, status, code, message, None, None)
            return

        # 1. 指令格式
        try:
            request = (
                entry.item
                if isinstance(entry.item, ActionRequest)
                else ActionRequest.model_validate(entry.item)
            )
        except ValidationError as exc:
            self._emit_result(
                entry, name, "invalid", CODE_INVALID_FORMAT,
                f"动作指令格式不对：{describe_validation_error(exc)}", None, None,
            )
            return
        name = request.action

        # 2. 注册表：只有注册过的动作才存在
        spec = self._registry.get(name)
        if spec is None:
            self._emit_result(
                entry, name, "invalid", CODE_UNKNOWN_ACTION, f"没有名为 {name} 的动作", None, None
            )
            return

        # 3. 权限
        if not self._permissions.is_configured(name):
            self._emit_result(
                entry, name, "denied", CODE_PERMISSION_DENIED, f"动作 {name} 没有被允许", None, None
            )
            return
        if not self._permissions.is_granted(name):
            self._emit_result(
                entry, name, "denied", CODE_NOT_GRANTED, f"{name} 这项能力现在没有开放给你", None, None
            )
            return

        # 4. 参数
        try:
            params = spec.params_model.model_validate(request.params)
        except ValidationError as exc:
            self._emit_result(
                entry, name, "invalid", CODE_INVALID_PARAMS,
                f"参数不合法：{describe_validation_error(exc)}", None, None,
            )
            return

        # 5. 频率
        if not self._permissions.try_consume_rate():
            limit = self._permissions.limits.max_actions_per_minute
            self._emit_result(
                entry, name, "denied", CODE_RATE_LIMITED,
                f"动作太频繁（每分钟最多 {limit} 条）", None, None,
            )
            return

        completion = Completion(self, spec)
        self._current = _Running(entry, name, completion, time.monotonic())
        self.action_started.emit(entry.batch_id, entry.index, name)
        if completion.resolved:  # 接收方在收到「开始」通知时取消了它
            return
        try:
            spec.handler(params, self._context, completion)
        except ActionError as exc:
            completion.fail(exc.code, exc.message, exc.status)
        except Exception:  # noqa: BLE001 - 任何执行错误都只影响这一条动作
            log.exception("执行动作 %s 时出错", name)
            completion._cancel()  # 让已经登记的收尾逻辑有机会运行
            if self._current is not None and self._current.completion is completion:
                self._complete_running(
                    "error", CODE_HANDLER_ERROR, "执行动作时程序出错，详细原因已写入日志", None
                )

    def _complete(
        self,
        completion: Completion,
        status: Status,
        code: str,
        message: str,
        data: dict[str, Any] | None,
    ) -> None:
        """由 Completion 调用。"""
        running = self._current
        if running is None or running.completion is not completion:
            return  # 这条动作已经被取消，迟到的结果不再生效
        self._complete_running(status, code, message, data)

    def _complete_running(
        self, status: Status, code: str, message: str, data: dict[str, Any] | None
    ) -> None:
        running = self._current
        assert running is not None
        self._current = None
        self._emit_result(running.entry, running.name, status, code, message, data, running.started_at)
        self._schedule_pump()

    def _emit_result(
        self,
        entry: _Entry,
        name: str,
        status: Status,
        code: str,
        message: str,
        data: dict[str, Any] | None,
        started_at: float | None,
    ) -> None:
        duration = 0 if started_at is None else int(round((time.monotonic() - started_at) * 1000))
        result = ActionResult(
            batch_id=entry.batch_id,
            index=entry.index,
            action=name,
            status=status,
            code=code,
            message=message,
            data=data,
            duration_ms=max(0, duration),
        )
        if status == "ok":
            log.debug("动作 #%d.%d %s 完成", entry.batch_id, entry.index, name)
        else:
            log.info("动作 #%d.%d %s 未执行或未完成：%s / %s %s",
                     entry.batch_id, entry.index, name or "（无名称）", status, code, message)

        batch = self._batches.get(entry.batch_id)
        if batch is not None:
            batch.results.append(result)
        self.action_finished.emit(result)
        if batch is not None and len(batch.results) >= batch.size:
            del self._batches[entry.batch_id]
            ordered = sorted(batch.results, key=lambda item: item.index)
            self.batch_finished.emit(entry.batch_id, ordered)
