"""窗口的触觉（P18，1.14.0）：用户按在窗口的哪里、按了多久、按着时挪没挪。体感本身见 body/sensation.py。

- 文字区、输入框：Qt 收得到按下、移动、松开。按着拖出一段（选文字）就不算「按住」。
- 标题栏、边框、四个角：是系统画的，Qt 收不到那里的鼠标。在 Windows 上读系统发给窗口的 WM_NCLBUTTONDOWN，
  它带着按在哪一块（标题栏、哪条边、哪个角）；按下之后系统接管拖动，松开的消息不一定发给窗口，
  所以按下之后每 50 毫秒看一次鼠标左键还按没按着。其他系统上这一块没有（只有文字区和输入框）。
- 按住到 long_press_seconds 以上、手没怎么挪就松开：发 WINDOW_PRESSED 叫醒她。拖着窗口走的那种由原来的
  「挪了、晃了」说明，这里只记体感。
"""
from __future__ import annotations

import ctypes
import logging
import sys
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from ati.body.sensation import REGIONS, BodyFeel, FeelSettings
from ati.core.events import WINDOW_PRESSED
from ati.settings.manager import MotionSection

log = logging.getLogger("ati.body.touch")

#: 按着时手挪了超过这么多像素：在文字区就是在选字，不算按住；在标题栏、边框就是在拖、在缩放
MOVE_TOLERANCE_PX = 12
#: 每隔多久看一次鼠标键（标题栏、边框按下之后）
POLL_MS = 50
#: 按下之后最多看多久（防止一直看下去）
POLL_LIMIT_SECONDS = 600

WM_NCLBUTTONDOWN = 0x00A1
#: WM_NCHITTEST 的结果 → 部位。标题栏要按横向位置再分左中右
HIT_REGIONS = {
    3: "title_left",  # HTSYSMENU（左上角的图标）
    8: "title_right", 9: "title_right", 20: "title_right",  # 最小化、最大化、关闭按钮
    10: "left", 11: "right", 12: "top", 13: "top_left", 14: "top_right",
    15: "bottom", 16: "bottom_left", 17: "bottom_right",
}
HTCAPTION = 2


def title_part(x: int, left: int, width: int) -> str:
    share = (x - left) / max(1, width)
    return "title_left" if share < 1 / 3 else ("title_middle" if share < 2 / 3 else "title_right")


def place_in(fx: float, fy: float | None = None) -> str:
    """在一块区域里的哪儿（给她看的话）：fx、fy 是在这块区域里的比例。"""
    column = "左" if fx < 1 / 3 else ("中间" if fx < 2 / 3 else "右")
    if fy is None:
        return {"左": "靠左的地方", "中间": "中间", "右": "靠右的地方"}[column]
    row = "上" if fy < 1 / 3 else ("中间" if fy < 2 / 3 else "下")
    if row == "中间" and column == "中间":
        return "正中间"
    if row == "中间":
        return f"靠{column}边的地方"
    if column == "中间":
        return f"靠{row}边的地方"
    return f"{column}{row}角那块"


def region_of_hit(hit: int, x: int, left: int, width: int) -> str | None:
    if hit == HTCAPTION:
        return title_part(x, left, width)
    return HIT_REGIONS.get(hit)


def _signed16(value: int) -> int:
    value &= 0xFFFF
    return value - 0x10000 if value & 0x8000 else value


def read_ncl_button_down(message: int) -> tuple[int, int, int] | None:
    """Windows：这条消息是不是在标题栏、边框上按下左键。是就返回 (hit, 屏幕 x, 屏幕 y)。"""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    msg = wintypes.MSG.from_address(int(message))
    if msg.message != WM_NCLBUTTONDOWN:
        return None
    return int(msg.wParam), _signed16(msg.lParam), _signed16(msg.lParam >> 16)


def left_button_down() -> bool:
    """Windows：鼠标左键（左右键对调过就是右键）现在按没按着。"""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    swapped = bool(user32.GetSystemMetrics(23))  # SM_SWAPBUTTON
    return bool(user32.GetAsyncKeyState(0x02 if swapped else 0x01) & 0x8000)


def feel_settings(section: MotionSection) -> FeelSettings:
    return FeelSettings(pressure_half_life=section.pressure_half_life, dizzy_half_life=section.dizzy_half_life)


class TouchSense(QObject):
    """窗口用：把按、挪、松开交给体感；按住够久就发事件。"""

    #: (种类, 说明)：和窗口的 user_window_event 一样
    event = Signal(str, object)
    #: 有新的刺激（发光层用来开始刷新）
    stirred = Signal()
    #: 标题栏、边框上按着的手松开了：部位（窗口用来决定要不要甩出去滑）
    frame_released = Signal(str)

    def __init__(
        self,
        settings: MotionSection | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        button_down: Callable[[], bool] = left_button_down,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings or MotionSection()
        self._clock = clock
        self._button_down = button_down
        self.feel = BodyFeel(feel_settings(self.settings), clock=clock)
        #: 文字区、输入框里正按着的：部位 → 按下的位置
        self._client: dict[str, tuple[int, int]] = {}
        #: 标题栏、边框上正按着的部位
        self._frame_region: str | None = None
        self._frame_since = 0.0
        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._check_button)

    def set_settings(self, section: MotionSection) -> None:
        self.settings = section
        self.feel.settings = feel_settings(section)
        if not section.enabled:
            self.feel.clear()
            self._client.clear()
            self._end_frame_press(report=False)

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    # ---- 文字区、输入框 ----

    def client_press(
        self, region: str, x: int, y: int, at: tuple[float, float] | None = None, place: str = ""
    ) -> None:
        """x、y：屏幕上的位置（判断手挪没挪）；at：在内容区的哪个点（比例，发光用）；place：给她看的「哪一块」。"""
        if not self.enabled:
            return
        self._client[region] = (x, y)
        self.feel.press(region, at, place)
        self.stirred.emit()

    def client_move(self, region: str, x: int, y: int) -> None:
        start = self._client.get(region)
        if start is None:
            return
        distance = abs(x - start[0]) + abs(y - start[1])
        if distance > MOVE_TOLERANCE_PX:
            # 在选字、拖东西：不算按住
            del self._client[region]
            self.feel.pressing.pop(region, None)
            self.feel.spots = [spot for spot in self.feel.spots if not (spot.region == region and spot.pressing)]

    def client_release(self, region: str) -> None:
        if self._client.pop(region, None) is None:
            return
        result = self.feel.release(region)
        if result is not None:
            self._report(region, result[0], result[1])

    # ---- 标题栏、边框（Windows） ----

    def frame_press(self, region: str, at: tuple[float, float] | None = None) -> None:
        if not self.enabled or region not in REGIONS:
            return
        self._end_frame_press(report=False)
        self._frame_region = region
        self._frame_since = self._clock()
        self.feel.press(region, at)
        self._poll.start()
        self.stirred.emit()

    def window_moved(self, distance: float) -> None:
        """按着标题栏、边框时窗口动了（被拖、被缩放）。"""
        if self._frame_region is not None:
            self.feel.moved_while_pressing(self._frame_region, distance)

    def _check_button(self) -> None:
        if self._frame_region is None:
            self._poll.stop()
            return
        if self._button_down() and self._clock() - self._frame_since < POLL_LIMIT_SECONDS:
            return
        self._end_frame_press(report=True)

    def _end_frame_press(self, *, report: bool) -> None:
        self._poll.stop()
        region, self._frame_region = self._frame_region, None
        if region is None:
            return
        result = self.feel.release(region)
        if report and result is not None:
            self._report(region, result[0], result[1])
            self.frame_released.emit(region)

    @property
    def frame_pressed(self) -> str | None:
        return self._frame_region

    # ---- 告诉她 ----

    def _report(self, region: str, held: float, moved: float) -> None:
        if held < self.settings.long_press_seconds or moved > MOVE_TOLERANCE_PX:
            return
        detail = f"用户按住你的{REGIONS[region]} {held:.0f} 秒，松开了。" if held >= 1.5 else (
            f"用户按住你的{REGIONS[region]}一会儿，松开了。"
        )
        log.info("用户按住了窗口：%s %.1f 秒", region, held)
        self.event.emit(WINDOW_PRESSED, (detail,))

    def describe_for_model(self) -> str:
        if not self.enabled:
            return ""
        return self.feel.describe_for_model()
