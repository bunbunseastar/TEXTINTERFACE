"""逐字输出引擎。

把要输出的文字排成队列，由 QTimer 驱动，按设定的速度一点一点交给显示区。
全程不阻塞 GUI 主线程：没有 sleep，没有循环等待。

引擎只负责「什么时候吐出哪些字」，不关心这些字显示在哪里，也不依赖任何窗口部件。
"""
from __future__ import annotations

import unicodedata
from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import QElapsedTimer, QObject, QTimer, Signal

MIN_CPS = 1.0
MAX_CPS = 2000.0

_ZWJ = "‍"


def _is_regional_indicator(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF


def _extends_previous(ch: str, cluster: str) -> bool:
    """ch 是否应当和前面的字符合在一起显示（不能被拆开逐个输出）。"""
    prev = cluster[-1]
    if prev == "\n":
        return False
    if ch == _ZWJ or prev == _ZWJ:  # 用零宽连接符拼成的 emoji，例如家庭、职业
        return True
    code = ord(ch)
    if 0xFE00 <= code <= 0xFE0F:  # 变体选择符
        return True
    if 0x1F3FB <= code <= 0x1F3FF:  # emoji 肤色修饰符
        return True
    if 0xE0020 <= code <= 0xE007F:  # emoji 标签字符
        return True
    if _is_regional_indicator(ch) and len(cluster) == 1 and _is_regional_indicator(prev):
        return True  # 两个区域指示符组成一面旗
    # 组合用字符，例如颜文字 ( ͡° ͜ʖ ͡°) 里的 U+0361
    return unicodedata.category(ch) in ("Mn", "Me", "Mc")


def split_clusters(text: str) -> list[str]:
    """把文字拆成逐个输出的单位。

    一般情况下一个字符一个单位；组合字符、变体选择符、拼接 emoji 等会和前面的字符
    保持在一起，避免输出过程中出现半个符号。
    """
    clusters: list[str] = []
    for ch in text:
        if clusters and _extends_previous(ch, clusters[-1]):
            clusters[-1] += ch
        else:
            clusters.append(ch)
    return clusters


def _clamp_cps(value: float) -> float:
    return max(MIN_CPS, min(MAX_CPS, float(value)))


@dataclass
class _Job:
    job_id: int
    clusters: list[str]
    cps: float
    instant: bool
    position: int = 0
    started: bool = False
    cancelled: bool = False


class TypingEngine(QObject):
    """按顺序、按速度输出文字。"""

    #: 有一小段文字该显示了
    text_ready = Signal(str)
    #: 一段文字开始输出
    job_started = Signal(int)
    #: 一段文字完整输出完毕
    job_finished = Signal(int)
    #: 一段文字在输出完之前被取消
    job_cancelled = Signal(int)
    #: 队列从有内容变为空
    became_idle = Signal()

    #: 定时器间隔（毫秒），约等于 60 帧每秒
    TICK_MS = 16
    #: 单次推进最多按这么长的时间计算，避免界面卡顿后一次吐出大量文字
    MAX_STEP_MS = 250.0

    def __init__(self, default_cps: float = 30.0, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._default_cps = _clamp_cps(default_cps)
        self._jobs: deque[_Job] = deque()
        self._next_id = 1
        self._credit = 0.0
        self._paused = False
        self._idle = True
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self._on_tick)

    # ---- 状态 ----

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def is_active(self) -> bool:
        """队列中是否还有没输出完的文字。"""
        return bool(self._jobs)

    @property
    def pending_count(self) -> int:
        return len(self._jobs)

    # ---- 操作 ----

    def enqueue(self, text: str, chars_per_second: float | None = None, *, instant: bool = False) -> int:
        """排入一段文字，返回编号。instant 为真时整段一次输出（仍按顺序排队）。"""
        job_id = self._next_id
        self._next_id += 1
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        cps = self._default_cps if chars_per_second is None else _clamp_cps(chars_per_second)
        self._jobs.append(_Job(job_id, split_clusters(normalized), cps, instant))
        self._idle = False
        self._ensure_running()
        return job_id

    def cancel_all(self) -> list[int]:
        """取消队列中的全部文字。已经显示的部分不受影响。"""
        jobs = list(self._jobs)
        self._jobs.clear()
        self._credit = 0.0
        self._timer.stop()
        for job in jobs:
            job.cancelled = True
        for job in jobs:
            self.job_cancelled.emit(job.job_id)
        if not self._jobs:  # 接收方可能在处理取消通知时又排入了新的文字
            self._announce_idle()
        return [job.job_id for job in jobs]

    def cancel(self, job_id: int) -> bool:
        """取消指定的一段文字。已经显示的部分保留。返回是否找到并取消了它。"""
        for job in self._jobs:
            if job.job_id == job_id:
                break
        else:
            return False
        if self._jobs[0] is job:
            self._credit = 0.0
        self._jobs.remove(job)
        job.cancelled = True
        self.job_cancelled.emit(job_id)
        if not self._jobs:
            self._announce_idle()
        return True

    def pause(self) -> None:
        self._paused = True
        self._timer.stop()

    def resume(self) -> None:
        self._paused = False
        self._ensure_running()

    def advance(self, elapsed_ms: float) -> None:
        """按经过的时间推进输出。由定时器调用；测试中也可以直接调用。"""
        if self._paused or not self._jobs:
            return
        elapsed = min(max(float(elapsed_ms), 0.0), self.MAX_STEP_MS)

        while self._jobs:
            job = self._jobs[0]
            if not job.started:
                job.started = True
                self._credit = 1.0  # 每段文字的第一个字立即出现
                self.job_started.emit(job.job_id)
                if job.cancelled:
                    continue

            if job.instant:
                count = len(job.clusters) - job.position
            else:
                self._credit += elapsed * job.cps / 1000.0
                elapsed = 0.0
                count = min(int(self._credit), len(job.clusters) - job.position)
                self._credit -= count

            if count > 0:
                chunk = "".join(job.clusters[job.position:job.position + count])
                job.position += count
                self.text_ready.emit(chunk)
                if job.cancelled:  # 接收方在处理这段文字时取消了输出
                    continue

            if job.position < len(job.clusters):
                break  # 这段还没输出完，等下一次推进

            if self._jobs and self._jobs[0] is job:
                self._jobs.popleft()
            self.job_finished.emit(job.job_id)

        if not self._jobs:
            self._announce_idle()

    # ---- 内部 ----

    def _announce_idle(self) -> None:
        """队列变空时停止定时器并通知一次。"""
        self._timer.stop()
        if not self._idle:
            self._idle = True
            self.became_idle.emit()

    def _ensure_running(self) -> None:
        if self._jobs and not self._paused and not self._timer.isActive():
            self._clock.restart()
            self._timer.start()

    def _on_tick(self) -> None:
        self.advance(self._clock.restart())
