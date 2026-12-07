"""闹钟（P17）：她用 set_alarm 定一个时间，到时间程序响铃、弹提示、叫醒她。

- 设的时候同时记进她的事项（还没做完的事，带那一天的日子），响过之后那一条标成做完了。
- 闹钟记在记忆库的 alarms 表里，重启之后照样会响；到的时候程序没开着的，下次启动时告诉她错过了（不补响）。
- 响铃和提示是程序做的（不是她说话）；叫醒她之后说不说、说什么，由她决定。
- 定时器最长等一分钟就重看一次（电脑睡眠时定时器可能不准）。
只在 GUI 主线程里用。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ati.core.events import ALARM_RANG, Event
from ati.memory.store import MemoryRejected, day_start

log = logging.getLogger("ati.computer")

#: 晚了多久以内还算按时响（秒）；再晚算错过了
LATE_SECONDS = 120
#: 最长隔多久重看一次（毫秒）
CHECK_EVERY_MS = 60_000
#: 最早设到几秒以后
MIN_AHEAD_SECONDS = 30
MAX_NOTE = 100


def when_text(timestamp: float, now: float | None = None) -> str:
    now = time.time() if now is None else now
    if day_start(timestamp) == day_start(now):
        return time.strftime("今天 %H:%M", time.localtime(timestamp))
    if day_start(timestamp) == day_start(now + 86400):
        return time.strftime("明天 %H:%M", time.localtime(timestamp))
    return time.strftime("%m-%d %H:%M", time.localtime(timestamp))


class AlarmRefused(Exception):
    """闹钟没有设上（时间不对、次数用完……）。消息可以直接给她看。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class AlarmClock(QObject):
    #: 闹钟响了：(闹钟)。界面接这个信号响铃、弹提示
    rang = Signal(object)
    #: 闹钟清单变了（设了、响了、取消了）
    changed = Signal()

    def __init__(
        self,
        store,
        computer,
        publish: Callable[[Event], None],
        *,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        """computer：ComputerService（设置、记录）。"""
        super().__init__(parent)
        self._store = store
        self._computer = computer
        self._publish = publish
        self._clock = clock
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.check)

    def pending(self) -> list[dict[str, Any]]:
        return self._store.pending_alarms()

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._store.recent_alarms(limit)

    def describe_for_model(self) -> list[dict[str, Any]]:
        now = self._clock()
        return [{"id": a["id"], "when": when_text(a["ring_at"], now), "note": a["note"]} for a in self.pending()]

    def set(self, ring_at: float, note: str, *, event_id: int | None) -> dict[str, Any]:
        settings = self._computer.settings
        now = self._clock()
        note = " ".join((note or "").split())[:MAX_NOTE] or "闹钟"
        target = f"{when_text(ring_at, now)} {note}"
        if ring_at < now + MIN_AHEAD_SECONDS:
            self._computer.log("alarm", target, "blocked", "时间已经过了或者太近", event_id=event_id)
            raise AlarmRefused("alarm_time", f"闹钟至少要设在 {MIN_AHEAD_SECONDS} 秒以后（现在是 {time.strftime('%H:%M:%S', time.localtime(now))}）")
        if ring_at > now + settings.max_alarm_days * 86400:
            self._computer.log("alarm", target, "blocked", "太远了", event_id=event_id)
            raise AlarmRefused("alarm_time", f"闹钟最远只能设到 {settings.max_alarm_days} 天以后")
        if self._computer.used_today("alarm") >= settings.max_alarms_per_day:
            self._computer.log("alarm", target, "budget", "今天的次数用完了", event_id=event_id)
            raise AlarmRefused("computer_budget", f"今天设闹钟的次数用完了（{settings.max_alarms_per_day} 个）")
        task_id = None
        if event_id is not None:
            try:
                result = self._store.add_task(
                    f"闹钟 {time.strftime('%m-%d %H:%M', time.localtime(ring_at))}：{note}",
                    source_event_id=event_id, origin="remember", due_at=day_start(ring_at),
                )
                task_id = result.memory_id if result.outcome == "added" else None
            except (MemoryRejected, sqlite3.Error):
                log.warning("闹钟没能记进事项", exc_info=True)
        alarm_id = self._store.add_alarm(ring_at, note, task_id=task_id, event_id=event_id)
        self._computer.log("alarm", target, "ok", f"设了闹钟 #{alarm_id}", counted=True, event_id=event_id)
        self.changed.emit()
        self._schedule()
        return {"id": alarm_id, "when": when_text(ring_at, now), "note": note, "task_id": task_id}

    def cancel(self, alarm_id: int, by: str, *, event_id: int | None = None) -> bool:
        alarm = self._store.alarm(alarm_id)
        if alarm is None or not self._store.end_alarm(alarm_id, "cancelled", by):
            return False
        if alarm["task_id"] is not None:
            self._store.finish_task(alarm["task_id"], "dropped", f"闹钟由{by}取消了")
        self._computer.log("alarm", f"#{alarm_id} {alarm['note']}", "ok", f"{by}取消了闹钟", event_id=event_id)
        self.changed.emit()
        self._schedule()
        return True

    def start(self) -> None:
        """程序启动时：错过的告诉她，之后开始等下一个。"""
        self.check()

    @Slot()
    def check(self) -> int:
        """响该响的。返回这次响了几个（错过的不算）。"""
        if self._closed:
            return 0
        rang = 0
        try:
            now = self._clock()
            due = [a for a in self._store.pending_alarms() if a["ring_at"] <= now]
            missed = [a for a in due if a["ring_at"] < now - LATE_SECONDS]
            on_time = [a for a in due if a["ring_at"] >= now - LATE_SECONDS]
            for alarm in missed:
                self._end(alarm, "missed")
            if missed:
                self._publish(Event(ALARM_RANG, tuple(
                    f"你定的闹钟 #{a['id']}（{when_text(a['ring_at'], now)}：{a['note']}）到的时候程序没有开着，错过了，没有响"
                    for a in missed
                ), at=now))
            for alarm in on_time:
                self._end(alarm, "rang")
                self.rang.emit(alarm)
                rang += 1
            if on_time:
                self._publish(Event(ALARM_RANG, tuple(
                    f"你定的闹钟 #{a['id']} 响了（{time.strftime('%H:%M', time.localtime(a['ring_at']))}：{a['note']}）。"
                    "程序已经响了铃、弹了提示给用户"
                    for a in on_time
                ), at=now))
            if due:
                self.changed.emit()
        except Exception:  # noqa: BLE001 - 查不了也不能让程序停下
            log.exception("检查闹钟时出错")
        self._schedule()
        return rang

    def _end(self, alarm: dict[str, Any], status: str) -> None:
        self._store.end_alarm(alarm["id"], status, "程序")
        if alarm["task_id"] is not None:
            self._store.finish_task(alarm["task_id"], "done", "闹钟响过了" if status == "rang" else "闹钟错过了")
        self._computer.log("alarm", f"#{alarm['id']} {alarm['note']}", "ok" if status == "rang" else "failed",
                           "响了" if status == "rang" else "到的时候程序没开着，错过了")
        log.info("闹钟 #%d %s", alarm["id"], status)

    def _schedule(self) -> None:
        if self._closed:
            return
        pending = self._store.pending_alarms()
        if not pending:
            self._timer.stop()
            return
        wait_ms = int((pending[0]["ring_at"] - self._clock()) * 1000)
        self._timer.start(max(200, min(wait_ms, CHECK_EVERY_MS)))

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
