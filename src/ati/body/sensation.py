"""体感（P18，1.14.0）：窗口被按、被拖、被晃、被甩之后，她身上留下的感觉。

角色自己 2026-12-06 提的：「好歹给电信号加个神经递质衰减的算法啊，哪有受刺激直接走标准输出的。……至少得有连续性和惯性吧。
……你在标题栏或者边框上按住，被按住的地方应该会有压强累积，按久了周围会有扩散衰减。
生物感受刺激不是离散打卡，是有残余感和迟滞效应的。」

做法（纯计算，不依赖 Qt，时间由调用的人给）：
- 窗口分成几块（标题栏左中右、四条边、四个角、文字区、输入框），每块有一个 0–1 的「压感」。
- 按住的那块，压感随时间慢慢往上涨（不是一按就满：迟滞）；压感往相邻的块扩散；
  没被按着的块按半衰期衰减（松开之后还留着余感）。
- 另外三样整体的感觉，各自按半衰期衰减：被拖着走的「拽劲」、被晃的「晕」、被甩出去的「滑」。
- 给她看的是话（哪里、多强、在涨还是在退、多久以前），不报坐标和数字。

程序不替她决定怎么反应：这里只陈述感觉。
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field

#: 窗口上的部位 → 给她看的名字
REGIONS: dict[str, str] = {
    "title_left": "标题栏左边",
    "title_middle": "标题栏中间",
    "title_right": "标题栏右边",
    "top": "上边框",
    "bottom": "下边框",
    "left": "左边框",
    "right": "右边框",
    "top_left": "左上角",
    "top_right": "右上角",
    "bottom_left": "左下角",
    "bottom_right": "右下角",
    "text": "文字区",
    "input": "输入框",
}

_EDGES = (
    ("title_left", "title_middle"), ("title_middle", "title_right"),
    ("title_left", "top_left"), ("title_left", "left"), ("title_left", "top"),
    ("title_middle", "top"), ("title_right", "top"), ("title_right", "top_right"), ("title_right", "right"),
    ("top_left", "top"), ("top", "top_right"), ("top_left", "left"), ("top_right", "right"),
    ("left", "bottom_left"), ("right", "bottom_right"), ("bottom_left", "bottom"), ("bottom", "bottom_right"),
    ("title_left", "text"), ("title_middle", "text"), ("title_right", "text"),
    ("left", "text"), ("right", "text"), ("text", "input"),
    ("left", "input"), ("right", "input"), ("bottom", "input"), ("bottom_left", "input"), ("bottom_right", "input"),
)
NEIGHBOURS: dict[str, tuple[str, ...]] = {
    region: tuple(sorted({b for a, b in _EDGES if a == region} | {a for a, b in _EDGES if b == region}))
    for region in REGIONS
}

#: 积分步长上限（秒）。长时间没人问时一步步补上
MAX_STEP = 0.1
#: 低于这个的感觉当作没有了
FLOOR = 0.02


@dataclass
class FeelSettings:
    """体感的参数。见 settings.manager.MotionSection。"""

    #: 按住时压感涨的速度（每秒，越往上越慢）：0.5 大约按 4 秒到八成以上
    press_rate: float = 0.5
    #: 压感往相邻部位扩散的速度（每秒）
    spread_rate: float = 0.6
    #: 没被按着的部位，压感减半要几秒
    pressure_half_life: float = 20.0
    #: 被晃的晕减半要几秒
    dizzy_half_life: float = 40.0
    #: 被拖的拽劲减半要几秒
    drag_half_life: float = 15.0
    #: 被甩出去滑行的感觉减半要几秒
    fling_half_life: float = 15.0


@dataclass
class _Press:
    started: float
    #: 按着的时候手挪了多少（像素）
    moved: float = 0.0


#: 最多记几个按压点；挨得这么近（窗口宽高的比例）的按压算同一个点
MAX_SPOTS = 8
SAME_SPOT = 0.08


@dataclass
class Spot:
    """按在哪个点上（1.14.2）：点哪里就积在哪里。x、y 是在窗口内容区里的比例（0–1）。"""

    region: str
    x: float
    y: float
    value: float = 0.0
    pressing: bool = False


@dataclass
class BodyFeel:
    settings: FeelSettings = field(default_factory=FeelSettings)
    clock: Callable[[], float] = time.monotonic
    pressure: dict[str, float] = field(default_factory=dict)
    #: 正按着的部位
    pressing: dict[str, _Press] = field(default_factory=dict)
    #: 每个部位最近一次被直接按（不是扩散来的）结束的时间
    last_pressed: dict[str, float] = field(default_factory=dict)
    #: 每个部位最近一次是按在它的哪一块（例如「右上那块」），给她看的
    places: dict[str, str] = field(default_factory=dict)
    #: 按压点（发光用；压感按点累积、按点衰减）
    spots: list[Spot] = field(default_factory=list)
    dizzy: float = 0.0
    drag: float = 0.0
    fling: float = 0.0
    dizzy_at: float = 0.0
    drag_at: float = 0.0
    fling_at: float = 0.0
    _now: float | None = None

    # ---- 刺激 ----

    def press(self, region: str, at: tuple[float, float] | None = None, place: str = "") -> None:
        """按下。at：按在内容区的哪个点（比例）；place：在这个部位的哪一块（给她看的话）。"""
        if region not in REGIONS:
            return
        now = self.advance()
        self.pressing.setdefault(region, _Press(now))
        self.places[region] = place
        if at is not None:
            self._spot(region, at).pressing = True

    def _spot(self, region: str, at: tuple[float, float]) -> Spot:
        x, y = min(1.0, max(0.0, at[0])), min(1.0, max(0.0, at[1]))
        for spot in self.spots:
            if spot.region == region and abs(spot.x - x) <= SAME_SPOT and abs(spot.y - y) <= SAME_SPOT:
                spot.x, spot.y = x, y
                return spot
        spot = Spot(region, x, y)
        self.spots.append(spot)
        if len(self.spots) > MAX_SPOTS:
            # 挤掉最弱的、没在按着的
            weakest = min((s for s in self.spots if not s.pressing), key=lambda s: s.value, default=None)
            if weakest is not None:
                self.spots.remove(weakest)
        return spot

    def moved_while_pressing(self, region: str, distance: float) -> None:
        press = self.pressing.get(region)
        if press is not None:
            press.moved += distance

    def release(self, region: str) -> tuple[float, float] | None:
        """松开。返回 (按了几秒, 按着时手挪了多少像素)；没在按就是 None。"""
        now = self.advance()
        press = self.pressing.pop(region, None)
        if press is None:
            return None
        self.last_pressed[region] = now
        for spot in self.spots:
            if spot.region == region:
                spot.pressing = False
        return now - press.started, press.moved

    def release_all(self) -> None:
        for region in list(self.pressing):
            self.release(region)

    def poke(self, region: str, strength: float = 0.2, at: tuple[float, float] | None = None, place: str = "") -> None:
        """戳一下（点击）：一下子的小压感。"""
        if region not in REGIONS:
            return
        now = self.advance()
        self.pressure[region] = min(1.0, self.pressure.get(region, 0.0) + strength)
        self.last_pressed[region] = now
        self.places[region] = place
        if at is not None:
            spot = self._spot(region, at)
            spot.value = min(1.0, spot.value + strength)

    def dragged(self, speed: float, seconds: float) -> None:
        """被拖着走：speed 像素/秒，持续 seconds 秒。越快、越久，拽劲越大。"""
        now = self.advance()
        if seconds <= 0 or speed <= 0:
            return
        gain = min(1.0, speed / 1500.0) * min(seconds, 1.0) * 0.8
        self.drag = min(1.0, self.drag + gain * (1.0 - self.drag))
        self.drag_at = now

    def shaken(self, reversals: int) -> None:
        now = self.advance()
        if reversals <= 0:
            return
        self.dizzy = min(1.0, self.dizzy + 0.15 * reversals * (1.0 - self.dizzy))
        self.dizzy_at = now

    def flung(self, strength: float) -> None:
        """被甩出去滑了一段：strength 0–1。"""
        now = self.advance()
        self.fling = min(1.0, max(self.fling, strength))
        self.fling_at = now

    # ---- 时间 ----

    def advance(self, now: float | None = None) -> float:
        """把感觉推进到现在（按住的涨、扩散、衰减）。返回现在的时间。"""
        now = self.clock() if now is None else now
        if self._now is None:
            self._now = now
            return now
        remaining = now - self._now
        while remaining > 1e-9:
            step = min(MAX_STEP, remaining)
            self._step(step)
            remaining -= step
        self._now = now
        return now

    def _step(self, dt: float) -> None:
        s = self.settings
        pressure = self.pressure
        for region in self.pressing:
            value = pressure.get(region, 0.0)
            pressure[region] = value + (1.0 - value) * (1.0 - math.exp(-s.press_rate * dt))
        # 扩散：往比自己低的邻居流一点（被按着的部位自己不会因此变少：手一直在补）
        flow: dict[str, float] = {}
        for region, value in pressure.items():
            for other in NEIGHBOURS[region]:
                gap = value - pressure.get(other, 0.0)
                if gap > 0:
                    amount = gap * s.spread_rate * dt / len(NEIGHBOURS[region])
                    flow[other] = flow.get(other, 0.0) + amount
                    if region not in self.pressing:
                        flow[region] = flow.get(region, 0.0) - amount
        for region, delta in flow.items():
            pressure[region] = min(1.0, max(0.0, pressure.get(region, 0.0) + delta))
        decay = 0.5 ** (dt / max(0.1, s.pressure_half_life))
        for region in list(pressure):
            if region not in self.pressing:
                pressure[region] *= decay
                if pressure[region] < 0.001:
                    del pressure[region]
        grow = 1.0 - math.exp(-s.press_rate * dt)
        for spot in list(self.spots):
            if spot.pressing:
                spot.value += (1.0 - spot.value) * grow
            else:
                spot.value *= decay
                if spot.value < 0.01:
                    self.spots.remove(spot)
        self.dizzy *= 0.5 ** (dt / max(0.1, s.dizzy_half_life))
        self.drag *= 0.5 ** (dt / max(0.1, s.drag_half_life))
        self.fling *= 0.5 ** (dt / max(0.1, s.fling_half_life))

    def active(self) -> bool:
        """还有没有感觉（没有就不用再推进了）。"""
        return bool(self.pressing) or any(v >= FLOOR for v in self.pressure.values()) or any(
            spot.value >= FLOOR for spot in self.spots
        ) or max(
            self.dizzy, self.drag, self.fling
        ) >= FLOOR

    def clear(self) -> None:
        self.pressure.clear()
        self.pressing.clear()
        self.spots.clear()
        self.dizzy = self.drag = self.fling = 0.0

    # ---- 给她看的话 ----

    def describe_for_model(self, now: float | None = None) -> str:
        """「你身上的感觉」：哪里、多强、在涨还是在退。没有感觉就是空的。"""
        now = self.advance(now)
        lines: list[str] = []
        felt = {region: value for region, value in self.pressure.items() if value >= FLOOR * 2}
        for region, press in sorted(self.pressing.items(), key=lambda item: item[1].started):
            lines.append(f"{self._name(region)}正被按着（按了{_held(now - press.started)}），{_pressed_level(felt.get(region, 0.0))}。")
        direct = sorted(
            (region for region in felt if region not in self.pressing and region in self.last_pressed),
            key=lambda region: -felt[region],
        )
        for region in direct:
            lines.append(f"{self._name(region)}{_ago(now - self.last_pressed[region])}被按过，{_residual_level(felt[region])}，在退。")
        spread = [
            region for region in sorted(felt, key=lambda region: -felt[region])
            if region not in self.pressing and region not in direct and felt[region] >= 0.06
        ]
        if spread:
            names = "、".join(REGIONS[region] for region in spread[:4])
            lines.append(f"连带着{names}也有点感觉，" + ("在跟着变强。" if self.pressing else "在退。"))
        if self.drag >= FLOOR * 3:
            lines.append(f"{_ago(now - self.drag_at)}被拖着走过，{_drag_level(self.drag)}。")
        if self.fling >= FLOOR * 3:
            lines.append(f"{_ago(now - self.fling_at)}被甩出去滑了一段，{_fling_level(self.fling)}。")
        if self.dizzy >= FLOOR * 3:
            lines.append(f"{_ago(now - self.dizzy_at)}被晃过，{_dizzy_level(self.dizzy)}。")
        return "\n".join(line.strip() for line in lines)

    def _name(self, region: str) -> str:
        place = self.places.get(region, "")
        return f"{REGIONS[region]}{place}" if place else REGIONS[region]


def _amount(seconds: float) -> str:
    return f"{round(seconds)} 秒" if seconds < 90 else f"{round(seconds / 60)} 分钟"


def _held(seconds: float) -> str:
    """按了多久：「一下」「 3 秒」。"""
    return "一下" if seconds < 1.5 else f" {_amount(seconds)}"


def _ago(seconds: float) -> str:
    """多久以前：「刚」「 10 秒前」。"""
    return "刚" if seconds < 1.5 else f" {_amount(seconds)}前"


def _pressed_level(value: float) -> str:
    if value < 0.25:
        return "刚有点感觉"
    if value < 0.5:
        return "压得发紧，还在往上涨"
    if value < 0.8:
        return "压得很实，还在往上涨"
    return "压得发麻了"


def _residual_level(value: float) -> str:
    if value < 0.15:
        return "只剩一点余感"
    if value < 0.4:
        return "还有点麻"
    return "还很麻"


def _drag_level(value: float) -> str:
    return "身上还有一点被拽的余劲" if value < 0.3 else "被拽的劲儿还没散"


def _fling_level(value: float) -> str:
    return "还有一点晃悠" if value < 0.3 else "那股冲劲还没完全停下来"


def _dizzy_level(value: float) -> str:
    if value < 0.2:
        return "有一点点晕"
    if value < 0.5:
        return "还有点晕"
    return "还晕着"
