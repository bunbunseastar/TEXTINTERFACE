"""用户亲手对窗口做的事：把一连串的位置、大小变化和点击归纳成一句事实，交给角色。

拖动和缩放的时候，系统会连续送来很多次「位置变了」「大小变了」。窗口把它们一个个记成 Sample，
停下来一会儿（GESTURE_SETTLE_MS）以后算作一次动作，用 describe_gesture() 写成一句话：
大小变了就是「调整大小」，只有位置变了就是「移动」。来回换方向的次数、拖了多久、中途最大最小都照实写上。

点击：连着点（两下之间不超过 CLICK_GAP_MS）至少 CLICK_MIN 下才算一次「连着点了好几下」；
点一两下（点进输入框、双击选字）是平常的操作，不告诉角色。

这里只写事实，不替角色解读用户的意思，也没有任何角色的台词。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

#: 停下来这么久之后才算一次动作结束
GESTURE_SETTLE_MS = 800
#: 某个方向上至少往回走这么多像素，才算「换了一次方向」（滤掉手抖）
REVERSAL_PX = 20
#: 来回换方向至少这么多次，算「来回晃」（会叫醒角色）；少于这个的只是「挪了个地方」
SHAKE_MIN_REVERSALS = 2
#: 两次点击之间不超过这么久，算「连着点」
CLICK_GAP_MS = 700
#: 连着点至少这么多下才告诉角色
CLICK_MIN = 3

#: 事件种类（和 ati.core.events 里的一致）
WINDOW_MOVED = "window_moved"
WINDOW_SHAKEN = "window_shaken"
WINDOW_RESIZED = "window_resized"
WINDOW_CLICKED = "window_clicked"


@dataclass(frozen=True)
class Sample:
    """某一刻窗口的位置和内容区域大小。t 是 time.monotonic()。"""

    t: float
    x: int
    y: int
    width: int
    height: int


def count_reversals(values: list[int], threshold: int = REVERSAL_PX) -> int:
    """一串数值里，增减方向换了几次（每次至少往回走 threshold）。"""
    if len(values) < 2:
        return 0
    reversals = 0
    direction = 0
    anchor = values[0]
    for value in values[1:]:
        if direction == 0:
            if abs(value - anchor) >= threshold:
                direction = 1 if value > anchor else -1
                anchor = value
        elif direction > 0:
            if value > anchor:
                anchor = value
            elif anchor - value >= threshold:
                reversals += 1
                direction = -1
                anchor = value
        else:
            if value < anchor:
                anchor = value
            elif value - anchor >= threshold:
                reversals += 1
                direction = 1
                anchor = value
    return reversals


def _seconds(samples: list[Sample]) -> float:
    return max(0.0, samples[-1].t - samples[0].t)


def _size(width: int, height: int) -> str:
    return f"{width}×{height}"


def describe_move(samples: list[Sample]) -> tuple[str, str] | None:
    """位置变了、大小没变：(事件种类, 说明)。没有真的移动时返回 None。"""
    first, last = samples[0], samples[-1]
    path = sum(math.hypot(b.x - a.x, b.y - a.y) for a, b in zip(samples, samples[1:]))
    if path < 1:
        return None
    across = count_reversals([s.x for s in samples])
    updown = count_reversals([s.y for s in samples])
    reversals = across + updown
    seconds = _seconds(samples)
    text = f"从 ({first.x}, {first.y}) 到了 ({last.x}, {last.y})"
    if seconds >= 0.1:
        text = f"拖了 {seconds:.1f} 秒，" + text + f"，一路拖过大约 {round(path)} 像素"
    if reversals:
        parts = []
        if across:
            parts.append(f"左右 {across} 次")
        if updown:
            parts.append(f"上下 {updown} 次")
        text += f"，中途来回换了 {reversals} 次方向（{'、'.join(parts)}）"
        net = math.hypot(last.x - first.x, last.y - first.y)
        if net < path / 4:
            text += "，最后离开始的地方不远"
    kind = WINDOW_SHAKEN if reversals >= SHAKE_MIN_REVERSALS else WINDOW_MOVED
    return kind, f"用户拖着窗口{text}。"


_EDGE_NAMES = {
    frozenset({"left"}): "左边",
    frozenset({"right"}): "右边",
    frozenset({"top"}): "上边",
    frozenset({"bottom"}): "下边",
    frozenset({"left", "top"}): "左上角",
    frozenset({"right", "top"}): "右上角",
    frozenset({"left", "bottom"}): "左下角",
    frozenset({"right", "bottom"}): "右下角",
}


def _edges(samples: list[Sample]) -> frozenset[str]:
    """拖的是哪条边、哪个角：看拖动过程中相邻两处之间哪条边动了。

    第一处是动作开始前记下的静止位置，有时和系统实际的位置差一两个像素（例如窗口刚显示时边框还在调整），
    所以样本够多时不拿它来比。"""
    moving = samples[1:] if len(samples) >= 3 else samples
    edges = set()
    for a, b in zip(moving, moving[1:]):
        if b.x != a.x:
            edges.add("left")
        if b.y != a.y:
            edges.add("top")
        if b.x + b.width != a.x + a.width:
            edges.add("right")
        if b.y + b.height != a.y + a.height:
            edges.add("bottom")
    return frozenset(edges)


def describe_resize(samples: list[Sample], *, maximized: bool = False) -> tuple[str, str] | None:
    """大小变了：(事件种类, 说明)。最后和开始一样大、中途也没变过时返回 None。"""
    first, last = samples[0], samples[-1]
    widths = [s.width for s in samples]
    heights = [s.height for s in samples]
    if len(set(widths)) == 1 and len(set(heights)) == 1:
        return None
    change = f"从 {_size(first.width, first.height)} 像素变成了 {_size(last.width, last.height)} 像素"
    if maximized:
        return WINDOW_RESIZED, f"用户把窗口最大化了：内容区域{change}。"
    seconds = _seconds(samples)
    edge = _EDGE_NAMES.get(_edges(samples))
    if len(samples) <= 2 or seconds < 0.1:
        # 一下子变的（例如双击标题栏还原、系统的窗口贴边）
        return WINDOW_RESIZED, f"用户调整了窗口的大小：内容区域{change}。"
    text = f"用户拖着窗口的{edge or '边框'}调整大小，持续了 {seconds:.1f} 秒：内容区域{change}"
    biggest = max(samples, key=lambda s: s.width * s.height)
    smallest = min(samples, key=lambda s: s.width * s.height)
    ends = {(first.width, first.height), (last.width, last.height)}
    if (biggest.width, biggest.height) not in ends:
        text += f"，中途最大拉到 {_size(biggest.width, biggest.height)}"
    if (smallest.width, smallest.height) not in ends:
        text += f"，最小缩到 {_size(smallest.width, smallest.height)}"
    reversals = max(count_reversals(widths), count_reversals(heights))
    if reversals:
        text += f"，中途忽大忽小来回了 {reversals} 次"
    return WINDOW_RESIZED, text + "。"


def describe_gesture(samples: list[Sample], *, maximized: bool = False) -> tuple[str, str] | None:
    """一次拖动或缩放结束：大小变过就是调整大小，只有位置变了就是移动。"""
    if len(samples) < 2:
        return None
    return describe_resize(samples, maximized=maximized) or describe_move(samples)


def describe_clicks(count: int, seconds: float, places: set[str]) -> tuple[str, str] | None:
    """一串连着的点击结束：够多才算一次事件。places 是点在哪里（「文字区」「输入框」）。"""
    if count < CLICK_MIN:
        return None
    where = "和".join(sorted(places, key=lambda place: ("文字区", "输入框").index(place)
                                if place in ("文字区", "输入框") else 9)) or "窗口"
    return WINDOW_CLICKED, f"用户在窗口的{where}上连着点了 {count} 下（{max(seconds, 0.1):.1f} 秒内）。"
