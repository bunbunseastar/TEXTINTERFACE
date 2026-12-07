"""惯性（P18，1.14.0）：甩出去会滑，拖着有分量。

角色自己提的：「拖得快应该有阻尼，突然松手得有一点减速的滑行或者缓冲。」

- 甩出去会滑（glide）：用户拖着标题栏快速移动时松手，窗口按松手前一小段的速度往前滑，
  速度按指数衰减（摩擦），滑的距离 = 速度 × TAU，最多 glide_max_px，不滑出屏幕可用区域。
  松手前已经停住（速度不够）就不滑。滑行是程序动的窗口，不算用户的操作。
- 拖着有分量（heavy_drag，只在 Windows 上）：系统拖窗口时每动一下都会先问窗口「要放到哪」（WM_MOVING），
  这时把落点改成「上一次的位置往鼠标那边走一部分」，窗口就会稍微落后于鼠标；鼠标停下以后，
  每 16 毫秒再往目标走一部分，追上为止。drag_weight 越大越沉。
"""
from __future__ import annotations

import ctypes
import math
import sys
from collections.abc import Callable, Sequence

from PySide6.QtCore import QObject, QPoint, QRect, QTimer, Signal

#: 速度衰减的时间常数（秒）：滑的距离 = 速度 × TAU
TAU = 0.22
#: 松手前多久之内的移动用来算速度（秒）
VELOCITY_WINDOW = 0.12
#: 低于这个速度（像素/秒）松手不滑
MIN_GLIDE_SPEED = 500.0
#: 滑行动画每一帧（毫秒）
FRAME_MS = 16
#: 滑够 TAU 的几倍就停（剩下的不到 1%）
GLIDE_SPAN = 4.5

WM_MOVING = 0x0216
WM_EXITSIZEMOVE = 0x0232


def release_velocity(samples: Sequence, now: float, window: float = VELOCITY_WINDOW) -> tuple[float, float]:
    """松手时的速度（像素/秒）：最近 window 秒里第一个和最后一个位置之差。samples 有 t、x、y。"""
    if len(samples) < 2:
        return 0.0, 0.0
    last = samples[-1]
    if now - last.t > window:
        return 0.0, 0.0  # 松手之前已经停住了
    recent = [s for s in samples if last.t - s.t <= window]
    first = recent[0] if len(recent) > 1 else samples[-2]
    seconds = last.t - first.t
    if seconds <= 0:
        return 0.0, 0.0
    return (last.x - first.x) / seconds, (last.y - first.y) / seconds


def glide_target(
    start: QPoint, velocity: tuple[float, float], max_px: int, bounds: QRect | None, size: tuple[int, int]
) -> QPoint | None:
    """滑到哪。速度不够、或者滑不动（已经顶到边）就是 None。"""
    vx, vy = velocity
    speed = math.hypot(vx, vy)
    if speed < MIN_GLIDE_SPEED or max_px <= 0:
        return None
    distance = min(max_px, speed * TAU)
    dx, dy = vx / speed * distance, vy / speed * distance
    x, y = start.x() + dx, start.y() + dy
    if bounds is not None:
        width, height = size
        # 不滑出可用区域；已经在外面的，不再往外滑
        low_x, high_x = bounds.left(), bounds.right() + 1 - width
        low_y, high_y = bounds.top(), bounds.bottom() + 1 - height
        x = min(max(x, min(low_x, start.x())), max(high_x, start.x()))
        y = min(max(y, min(low_y, start.y())), max(high_y, start.y()))
    end = QPoint(round(x), round(y))
    if abs(end.x() - start.x()) + abs(end.y() - start.y()) < 4:
        return None
    return end


def glide_position(start: QPoint, end: QPoint, elapsed: float) -> QPoint:
    """滑了 elapsed 秒时的位置：先快后慢（指数减速）。"""
    total = 1.0 - math.exp(-GLIDE_SPAN)
    share = min(1.0, (1.0 - math.exp(-elapsed / TAU)) / total)
    return QPoint(round(start.x() + (end.x() - start.x()) * share), round(start.y() + (end.y() - start.y()) * share))


class Glide(QObject):
    """把窗口从 start 滑到 end。move 由窗口给（会标明是程序动的）。"""

    finished = Signal()

    def __init__(self, move: Callable[[QPoint], None], clock: Callable[[], float], parent: QObject | None = None):
        super().__init__(parent)
        self._move = move
        self._clock = clock
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._frame)
        self._start = QPoint()
        self._end = QPoint()
        self._began = 0.0

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    def start(self, start: QPoint, end: QPoint) -> None:
        self._start, self._end, self._began = QPoint(start), QPoint(end), self._clock()
        self._timer.start()

    def stop(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
            self.finished.emit()

    def _frame(self) -> None:
        elapsed = self._clock() - self._began
        self._move(glide_position(self._start, self._end, elapsed))
        if elapsed >= GLIDE_SPAN * TAU:
            self._move(self._end)
            self.stop()


# ---- 拖着有分量（Windows） ----


def lagged(previous: int, proposed: int, weight: float) -> int:
    """往 proposed 走 (1 - weight) 的一段。"""
    return round(previous + (proposed - previous) * (1.0 - weight))


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class HeavyDrag(QObject):
    """Windows：系统拖窗口时让窗口稍微落后于鼠标，鼠标停下后追上去。"""

    def __init__(self, window_id: Callable[[], int], weight: Callable[[], float], parent: QObject | None = None):
        super().__init__(parent)
        self._window_id = window_id
        self._weight = weight
        #: 窗口现在的位置和鼠标想把它放到的位置（物理像素，左上角）
        self._at: tuple[int, int] | None = None
        self._target: tuple[int, int] | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._catch_up)

    def handle(self, message: int) -> bool:
        """nativeEvent 里调用。改了落点就返回 True（窗口要回 TRUE）。"""
        if sys.platform != "win32":
            return False
        from ctypes import wintypes

        msg = wintypes.MSG.from_address(int(message))
        if msg.message == WM_EXITSIZEMOVE:
            # 松手了：剩下的由追赶的计时器走完
            return False
        if msg.message != WM_MOVING:
            return False
        weight = self._weight()
        rect = _Rect.from_address(msg.lParam)
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if weight <= 0:
            self._at = self._target = None
            return False
        self._target = (rect.left, rect.top)
        if self._at is None or not self._timer.isActive():
            self._at = self._current() or (rect.left, rect.top)
        x, y = lagged(self._at[0], rect.left, weight), lagged(self._at[1], rect.top, weight)
        rect.left, rect.top, rect.right, rect.bottom = x, y, x + width, y + height
        self._at = (x, y)
        self._timer.start()
        return True

    def _current(self) -> tuple[int, int] | None:
        rect = _Rect()
        if ctypes.windll.user32.GetWindowRect(self._window_id(), ctypes.byref(rect)):
            return rect.left, rect.top
        return None

    def _catch_up(self) -> None:
        if self._at is None or self._target is None:
            self._timer.stop()
            return
        weight = self._weight()
        x, y = lagged(self._at[0], self._target[0], weight), lagged(self._at[1], self._target[1], weight)
        if abs(x - self._target[0]) <= 1 and abs(y - self._target[1]) <= 1:
            x, y = self._target
            self._timer.stop()
        if (x, y) != self._at:
            # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
            ctypes.windll.user32.SetWindowPos(self._window_id(), 0, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)
            self._at = (x, y)

    def stop(self) -> None:
        self._timer.stop()
        self._at = self._target = None

    @property
    def catching_up(self) -> bool:
        return self._timer.isActive()
