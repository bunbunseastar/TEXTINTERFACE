"""记得要做的事（P10，前瞻记忆）：事项定了日子，到了那天，程序叫醒她一次。

- 程序启动时看一次，之后每天过了 0 点再看一次（另外每小时补看一次，防止电脑睡眠错过）。
- 到了日子（或者日子已经过了、那天程序没开着）、还没叫醒过的事项，发一个 TASK_DUE 事件，事件说明里写明是哪件事、
  定在哪天。说不说、说什么，还是她自己决定——这里只告诉她「到日子了」，不替她说话。
- 每件事只叫醒一次。用户在「设置」→「记忆」里改了日子，到了新的日子会再叫一次。
- 自主活动关着、暂停、免打扰时，这个事件先留着，下一次醒来（或者用户发消息时）一并告诉她。
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Slot

from ati.core.events import TASK_DUE, Event
from ati.memory.store import MemoryStore, day_start

log = logging.getLogger("ati.memory")

#: 每隔多久补看一次（电脑睡眠时定时器可能不准）
CHECK_EVERY_MS = 60 * 60 * 1000
#: 过了 0 点多少秒再看
AFTER_MIDNIGHT_SECONDS = 5


def _date(timestamp: float) -> str:
    return time.strftime("%m-%d", time.localtime(timestamp))


def describe_due(task: dict, now: float) -> str:
    """事件说明里的一句。"""
    when = _date(task["due_at"])
    if day_start(task["due_at"]) >= day_start(now):
        return f"今天（{when}）是你记着的那件事的日子：#{task['id']} {task['content']}"
    return f"你记着的事 #{task['id']}「{task['content']}」定在 {when}，那天已经过去了（那天程序可能没有运行）"


class TaskReminders(QObject):
    def __init__(
        self,
        store: MemoryStore,
        publish: Callable[[Event], None],
        *,
        enabled: Callable[[], bool] = lambda: True,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self._publish = publish
        self._enabled = enabled
        self._clock = clock
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.check)

    @Slot()
    def check(self) -> int:
        """看一次有没有到了日子的事。返回这次提醒了几件。"""
        if self._closed:
            return 0
        count = 0
        try:
            if self._enabled():
                tasks = self.store.due_tasks()
                if tasks:
                    now = self._clock()
                    details = tuple(describe_due(task, now) for task in tasks)
                    self.store.mark_reminded(task["id"] for task in tasks)
                    log.info("到了日子的事项：%s", "、".join(f"#{task['id']}" for task in tasks))
                    self._publish(Event(TASK_DUE, details, at=now))
                    count = len(tasks)
        except Exception:  # noqa: BLE001 - 查不了也不能让程序停下
            log.exception("检查到了日子的事项时出错")
        self._schedule_next()
        return count

    def _schedule_next(self) -> None:
        now = self._clock()
        tomorrow = dt.datetime.combine(dt.date.fromtimestamp(now) + dt.timedelta(days=1), dt.time()).timestamp()
        wait_ms = int((tomorrow - now + AFTER_MIDNIGHT_SECONDS) * 1000)
        self._timer.start(max(1000, min(wait_ms, CHECK_EVERY_MS)))

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
