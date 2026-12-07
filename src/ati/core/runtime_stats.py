"""运行状态：这次运行调用了几次模型、出了几次错、占了多少资源。给「设置」窗口的「运行状态」页和长时间运行测试用。

只做统计，不改变程序的任何行为。读取资源占用用的是 Windows 自带的接口（ctypes），不引入新的依赖；
在别的系统上读不到的项目显示为「无法读取」。
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: 「警告和错误」最多保留多少条
MAX_PROBLEMS = 200
_FORMAT = "%(asctime)s %(levelname)-8s %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class ProblemCounter(logging.Handler):
    """挂在 "ati" 日志器上，数这次运行里的警告和错误，并保留最近的若干条。"""

    def __init__(self, keep: int = MAX_PROBLEMS) -> None:
        super().__init__(level=logging.WARNING)
        self.setFormatter(logging.Formatter(_FORMAT, _DATE_FORMAT))
        self.warnings = 0
        self.errors = 0
        self.recent: collections.deque[str] = collections.deque(maxlen=keep)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.levelno >= logging.ERROR:
                self.errors += 1
            else:
                self.warnings += 1
            self.recent.append(self.format(record))
        except Exception:  # noqa: BLE001 - 统计失败不能影响日志本身
            self.handleError(record)


@dataclass
class RunCounts:
    """这次运行（从启动到现在）的计数。"""

    turns: int = 0
    #: 向模型发出的请求数（包括重试和让模型改正）
    model_requests: int = 0
    failed_turns: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    #: 输入里命中缓存的 token（1.12.5）
    cached_tokens: int = 0
    consolidations: int = 0
    by_trigger: dict[str, int] = field(default_factory=dict)


@dataclass
class DayCounts:
    """今天（从活动记录里数出来的，包括今天之前几次运行）。"""

    turns: int = 0
    model_requests: int = 0
    failed_turns: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    #: 输入里命中缓存的 token（1.12.5）
    cached_tokens: int = 0


class RuntimeStats:
    def __init__(self, *, clock=time.time) -> None:
        self._clock = clock
        self.started_at = clock()
        self.counts = RunCounts()
        self.problems = ProblemCounter()

    def attach(self, logger_name: str = "ati") -> None:
        logger = logging.getLogger(logger_name)
        if self.problems not in logger.handlers:
            logger.addHandler(self.problems)

    def detach(self, logger_name: str = "ati") -> None:
        logging.getLogger(logger_name).removeHandler(self.problems)

    @property
    def uptime_seconds(self) -> float:
        return max(0.0, self._clock() - self.started_at)

    def record_turn(self, turn: Any) -> None:
        counts = self.counts
        counts.turns += 1
        counts.model_requests += int(getattr(turn, "attempts", 0) or 0)
        counts.prompt_tokens += int(getattr(turn, "prompt_tokens", 0) or 0)
        counts.cached_tokens += int(getattr(turn, "cached_tokens", 0) or 0)
        counts.completion_tokens += int(getattr(turn, "completion_tokens", 0) or 0)
        if getattr(turn, "decision", None) is None:
            counts.failed_turns += 1
        trigger = str(getattr(turn, "event", "") or "?")
        counts.by_trigger[trigger] = counts.by_trigger.get(trigger, 0) + 1

    def record_consolidation(self, kind: str = "", summary: str = "") -> None:
        self.counts.consolidations += 1


def count_today(activity_path: Path, today: dt.date | None = None) -> DayCounts:
    """从活动记录里数出今天的轮数、请求数和 token。文件不存在或读不了时全是 0。"""
    prefix = (today or dt.date.today()).isoformat()
    counts = DayCounts()
    try:
        lines = Path(activity_path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return counts
    for line in lines:
        if not line.startswith('{"time":"' + prefix):
            # 每行都以时间开头（见 activity_log.turn_record），不是今天的直接跳过，不必解析
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        counts.turns += 1
        counts.model_requests += _int(record.get("attempts"))
        counts.prompt_tokens += _int(record.get("prompt_tokens"))
        counts.cached_tokens += _int(record.get("cached_tokens"))
        counts.completion_tokens += _int(record.get("completion_tokens"))
        if record.get("failure"):
            counts.failed_turns += 1
    return counts


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


# ---- 资源占用 ----


@dataclass
class Resources:
    #: 进程现在占用的物理内存（字节）
    memory_bytes: int | None = None
    #: 启动以来物理内存的最高值
    peak_memory_bytes: int | None = None
    #: 进程私有内存（提交的内存，泄漏时一直涨的通常是它）
    private_bytes: int | None = None
    #: 系统句柄数（Windows）
    handles: int | None = None
    #: 窗口相关的 GDI / USER 对象数（Windows）
    gdi_objects: int | None = None
    user_objects: int | None = None
    threads: int = 0
    #: 进程累计用掉的 CPU 时间（秒）
    cpu_seconds: float = 0.0


def read_resources() -> Resources:
    times = os.times()
    resources = Resources(threads=threading.active_count(), cpu_seconds=times.user + times.system)
    if sys.platform == "win32":
        try:
            _read_windows(resources)
        except Exception:  # noqa: BLE001 - 读不到就显示「无法读取」
            pass
    else:
        try:
            import resource  # noqa: PLC0415 - 只有类 Unix 系统有

            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            resources.peak_memory_bytes = peak if sys.platform == "darwin" else peak * 1024
        except Exception:  # noqa: BLE001
            pass
    return resources


def _read_windows(resources: Resources) -> None:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    process = kernel32.GetCurrentProcess()

    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    if kernel32.K32GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
        resources.memory_bytes = int(counters.WorkingSetSize)
        resources.peak_memory_bytes = int(counters.PeakWorkingSetSize)
        resources.private_bytes = int(counters.PrivateUsage)

    handles = wintypes.DWORD()
    kernel32.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    if kernel32.GetProcessHandleCount(process, ctypes.byref(handles)):
        resources.handles = int(handles.value)

    user32.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    user32.GetGuiResources.restype = wintypes.DWORD
    resources.gdi_objects = int(user32.GetGuiResources(process, 0))
    resources.user_objects = int(user32.GetGuiResources(process, 1))


def path_size(path: Path) -> int:
    """文件或文件夹（含子文件夹）的总大小。不存在时为 0。"""
    path = Path(path)
    try:
        if path.is_file():
            return path.stat().st_size
        total = 0
        for item in path.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                continue
        return total
    except OSError:
        return 0


def format_bytes(value: int | None) -> str:
    if value is None:
        return "无法读取"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def format_uptime(seconds: float) -> str:
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days} 天 {hours} 小时 {minutes} 分"
    if hours:
        return f"{hours} 小时 {minutes} 分"
    if minutes:
        return f"{minutes} 分 {secs} 秒"
    return f"{secs} 秒"
