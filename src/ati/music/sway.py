"""她跟着歌晃（P22）：晃法是她选的，这里只照着在窗口上动，节奏跟着音量起伏走。

几种晃法（她按自己对这首歌的理解挑，程序不按歌曲类型替她选；STYLE_HINTS 里写着各适合什么样的歌）：
- sway：左右轻轻摇，两拍一个来回，拍点上正好摇到一边；
- figure8：横着画「∞」，两拍一个，拍点上在最左或最右，中间从上下兜过去；
- swing：像荡秋千，拍点上落在一边，经过中间时往下沉；
- ellipse：四拍画一圈扁椭圆，很慢；
- shuffle：爵士摇摆，在拍点上多停一下、后半拍赶过去，拍点上微微往下顿；
- drift：慢慢转着圈飘，八拍一圈。
幅度是她定的（不超过用户设的上限），越响晃得越开，没声音时不动。

1.21.0 起动得更顺（用户：上下点头、弹「像抽搐一样」，左右「比较僵硬」）：
- 每一帧的位置都是拍子相位的平滑函数（没有突然的跳）；原来的「上下点头」「跟着鼓点弹」去掉了，
  那种一下一下的抖挪到了 shake()（给附加包用，见 AddonHost.shake_window）；
- 画面上的相位自己按速度往前走，只慢慢往拍子跟踪的相位上靠，跟踪那边纠正拍子时不会一下跳过去；
- 音量的起伏也慢慢跟（一秒左右），开始晃的头一秒半从小到大，停下时用半秒滑回原处；
- 一秒 60 帧，用精确的计时器。

什么时候停（停了窗口回到开始晃时的位置；用户接手的那几种留在用户放的地方）：
- 她自己用 stop_swaying；换歌了、歌停了（由 service 判断）；用户关了陪听歌；
- 用户按住标题栏或边框（要拖、要改大小）、窗口被挪了或改了大小（用户或她别的动作）；
- 用户暂停了她、开了免打扰、她睡着了、窗口被收起来了；
- 程序退出（直接放回原处，不做动画）。

只在 GUI 主线程里用。每一帧移动都标成「程序改的」，所以晃的时候窗口那边不会当成用户在拖。
"""
from __future__ import annotations

import logging
import math
import random
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from ati.actions.handlers import clamp, clamp_position, usable_area
from ati.body.base import Body
from ati.music.beat import BeatTracker

log = logging.getLogger("ati.music.sway")

#: 晃法 → 给人看的名字
STYLE_NAMES: dict[str, str] = {
    "sway": "左右轻轻摇",
    "figure8": "横着画八字",
    "swing": "像荡秋千",
    "ellipse": "慢慢画椭圆",
    "shuffle": "爵士摇摆",
    "drift": "慢慢转着圈飘",
}
#: 晃法 → 怎么动、适合什么样的歌（写进动作说明给她看；只是参考，挑哪种由她）
STYLE_HINTS: dict[str, str] = {
    "sway": "两拍一个来回，拍点上正好摇到一边；什么歌都行",
    "figure8": "两拍横着画一个「∞」，拍点上在最左或最右，中间从上下兜过去；流行、R&B、电子、律动强的歌",
    "swing": "拍点上落在一边，经过中间时往下沉，像荡秋千；轻快的流行、民谣、乡村",
    "ellipse": "四拍画一圈扁椭圆，很慢；抒情、慢歌、钢琴曲、氛围音乐",
    "shuffle": "在拍点上多停一下、后半拍赶过去，拍点上微微往下顿；爵士、布鲁斯、摇摆乐、老歌",
    "drift": "八拍转一圈，不太跟拍子；没有鼓的歌、纯音乐、环境音",
}
#: 以前有、1.21.0 去掉的晃法（对话记录里还会出现）
OLD_STYLE_NAMES: dict[str, str] = {"nod": "上下点头", "bounce": "跟着鼓点弹"}
#: 多少毫秒动一帧（约 60 帧）
FRAME_MS = 16
#: 窗口位置和上一帧放的差多少像素以上，算被别人挪了
MOVED_TOLERANCE = 3
#: 画面上的相位往拍子跟踪的相位上靠的快慢（秒）：越大越稳，纠正得越慢
PHASE_SMOOTH_SECONDS = 0.6
#: 音量起伏跟得多快（秒）
ENERGY_SMOOTH_SECONDS = 1.0
#: 开始晃时从小到大用多久（秒）
FADE_IN_SECONDS = 1.5
#: 停下时滑回原处用多久（秒）
GLIDE_SECONDS = 0.5
#: 抖一阵：多久、最大幅度上限（像素）
SHAKE_SECONDS = 2.4
MAX_SHAKE_PX = 30

REASON_HERSELF = "你自己停的"
REASON_GRABBED = "用户按住了窗口（要拖或者改大小）"
REASON_MOVED = "窗口被挪了或者改了大小"
REASON_HIDDEN = "窗口被收起来了"
REASON_SHUTDOWN = "程序退出"


def _swung(phase: float) -> float:
    """爵士摇摆的时间：每一拍里，拍点附近走得慢、后半拍走得快；整数拍还落在整数上，速度处处连续。"""
    return phase - 0.5 * math.sin(2 * math.pi * phase) / (2 * math.pi)


def offset(style: str, phase: float, reach: float) -> tuple[float, float]:
    """这一刻窗口离晃的中心偏多少（像素，x 向右、y 向下）。phase 是从开始数的第几拍（带小数），
    reach 是这一刻的幅度。每一种都是 phase 的平滑函数，整数拍（拍点）上落在一个固定的点。"""
    if style == "sway":
        return reach * math.cos(math.pi * phase), 0.0
    if style == "figure8":
        t = math.pi * phase
        return reach * math.cos(t), 0.35 * reach * math.sin(2 * t)
    if style == "swing":
        t = math.pi * phase
        return reach * math.cos(t), 0.3 * reach * abs(math.sin(t)) ** 1.5
    if style == "ellipse":
        t = math.pi * phase / 2
        return reach * math.cos(t), 0.4 * reach * math.sin(t)
    if style == "shuffle":
        t = math.pi * _swung(phase)
        return reach * math.cos(t), 0.2 * reach * (0.5 + 0.5 * math.cos(2 * math.pi * phase)) ** 3
    if style == "drift":
        angle = 2 * math.pi * phase / 8
        return reach * math.cos(angle), 0.6 * reach * math.sin(angle)
    return 0.0, 0.0


def shake_offset(jolts: list[tuple[float, float, float]], t: float, seconds: float = SHAKE_SECONDS) -> tuple[float, float]:
    """抖一阵：每一下猛地往上（带一点左右）弹出去，很快落回来；越到后面越轻。jolts：(第几秒, dx, dy)。"""
    if t < 0 or t >= seconds:
        return 0.0, 0.0
    fade = 1.0 - t / seconds
    dx = dy = 0.0
    for when, jx, jy in jolts:
        if when > t:
            break
        settle = math.exp(-(t - when) / 0.07)
        dx += jx * settle
        dy += jy * settle
    return dx * fade, dy * fade


def make_jolts(strength: float, seconds: float = SHAKE_SECONDS, rng: random.Random | None = None) -> list[tuple[float, float, float]]:
    """一阵抖里每一下的时间和方向：间隔忽长忽短（0.12–0.4 秒），往上为主。"""
    rng = rng or random.Random()
    jolts: list[tuple[float, float, float]] = []
    when = 0.0
    while when < seconds * 0.85:
        size = strength * rng.uniform(0.6, 1.0)
        jolts.append((when, size * rng.uniform(-0.3, 0.3), -size))
        when += rng.uniform(0.12, 0.4)
    return jolts


class BeatSource:
    """拍子从哪来（P27）：一个 BeatTracker，谁在晃谁「加入」，读数只读一份、拍子只算一份。
    两个角色一起听歌时共用同一个，所以踩的是同一个拍子；只有一个角色时就是她自己的。"""

    def __init__(self, levels: Callable[[], list[tuple[float, float]]], set_metering: Callable[[bool], None]) -> None:
        """levels：拿走攒下的音量读数；set_metering：开关音量表（有人在晃时开着）。"""
        self._levels = levels
        self._set_metering = set_metering
        self._tracker = BeatTracker()
        self._users: set[int] = set()

    @property
    def in_use(self) -> bool:
        return bool(self._users)

    def join(self, who: object) -> None:
        """开始跟着晃。第一个人加入时从头估拍子；已经有人在晃时接着用现在的拍子。"""
        if not self._users:
            self._tracker.reset()
            self._set_metering(True)
        self._users.add(id(who))

    def leave(self, who: object) -> None:
        self._users.discard(id(who))
        if not self._users:
            self._set_metering(False)

    def state(self):  # noqa: ANN201 - beat.BeatState
        """读走新的读数，返回现在的拍子（谁先读都一样：读数只喂一次）。"""
        for t, level in self._levels():
            self._tracker.feed(t, level)
        return self._tracker.state()


class SwayStage(QObject):
    """正在晃的那一段：从哪开始、怎么晃、什么时候停。也管「抖一阵」（shake，附加包用）。"""

    #: 停了：(原因)
    stopped = Signal(str)

    def __init__(
        self,
        body: Body,
        *,
        levels: Callable[[], list[tuple[float, float]]] = lambda: [],
        set_metering: Callable[[bool], None] = lambda _on: None,
        beat: BeatSource | None = None,
        guard: Callable[[], str | None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        frame_ms: int = FRAME_MS,
        parent: QObject | None = None,
    ) -> None:
        """levels：拿走攒下的音量表读数；set_metering：开关音量表；guard：现在不该晃的原因（暂停、免打扰、睡着）。
        beat：和别人共用的拍子（P27 两个角色一起听歌）；不给就用 levels、set_metering 自己算一份。"""
        super().__init__(parent)
        self.body = body
        self.beat = beat if beat is not None else BeatSource(levels, set_metering)
        self._guard = guard
        self._clock = clock
        self._wall = wall
        self.style = ""
        self.amplitude = 0
        #: 跟着哪一首晃的（service 用它判断换没换歌）
        self.song_key: tuple[str, str, str] | None = None
        #: 什么时候开始晃的（time.time()）
        self.since = 0.0
        #: 停下时滑回原处用几秒（0 就是直接放回去）
        self.glide_seconds = GLIDE_SECONDS
        self._home: tuple[int, int] | None = None
        #: 开始晃之前窗口在哪（贴着屏幕边时晃的原点会往里挪一点；停了放回这里）
        self._origin: tuple[int, int] = (0, 0)
        self._size: tuple[int, int] = (0, 0)
        self._last: tuple[int, int] = (0, 0)
        #: 画面上的相位、慢慢跟着的音量、开始晃的时刻、上一帧的时刻（clock）
        self._phase = 0.0
        self._energy = 0.0
        self._started_at = 0.0
        self._last_tick = 0.0
        #: 正在滑回原处：(从哪, 到哪, 开始的时刻)
        self._glide: tuple[tuple[int, int], tuple[int, int], float] | None = None
        #: 正在抖：(开始的时刻, 每一下)；只抖不晃时窗口的原处
        self._shake: tuple[float, list[tuple[float, float, float]]] | None = None
        self._shake_anchor: tuple[int, int] | None = None
        #: 只抖不晃时抖的中心（贴着屏幕上边时往下让出一点）
        self._anchor_shift: tuple[int, int] = (0, 0)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(frame_ms)
        self._timer.timeout.connect(self.frame)
        body.signals.paused_changed.connect(self._on_paused)
        body.signals.window_event.connect(self._on_window_event)

    @property
    def is_swaying(self) -> bool:
        return self._home is not None

    @property
    def is_shaking(self) -> bool:
        return self._shake is not None

    def start(self, style: str, amplitude: int, song_key: tuple[str, str, str] | None) -> None:
        """开始晃（已经在晃就换成这种晃法，从现在的原处接着晃）。调用之前动作那边已经检查过能不能晃。"""
        if style not in STYLE_NAMES:
            raise ValueError(f"没有这种晃法：{style}")
        controller = self.body.window_controller
        if self._home is None:
            self._finish_glide()
            self._end_shake()
            state = controller.state()
            area = usable_area(controller)
            # 贴着屏幕边时往里挪一点再晃，免得晃到屏幕外面
            self._origin = (state.x, state.y)
            x, y = clamp_position(state.x, state.y, state.frame_width, state.frame_height, area)
            x = clamp(x, area.x + amplitude, max(area.x + amplitude, area.x + area.width - state.frame_width - amplitude))
            y = clamp(y, area.y + amplitude, max(area.y + amplitude, area.y + area.height - state.frame_height - amplitude))
            if (x, y) != (state.x, state.y):
                controller.move(x, y)
            self._home = (x, y)
            self._size = (state.width, state.height)
            self._last = self._position()
            self.beat.join(self)
            self._phase = self.beat.state().phase
            self._energy = 0.0
            self._started_at = self._last_tick = self._clock()
            self.since = self._wall()
        self.style = style
        self.amplitude = int(amplitude)
        self.song_key = song_key
        self._timer.start()
        log.info("陪听歌：她开始跟着晃（%s，%d 像素）", style, self.amplitude)

    def stop(self, reason: str, *, go_home: bool = True) -> bool:
        """停下来。go_home：滑回开始晃之前的位置（用户接手的时候不回去）。返回之前是不是在晃。"""
        if self._home is None:
            return False
        self._home = None
        home = self._origin
        self.beat.leave(self)
        self._end_shake()
        controller = self.body.window_controller
        state = controller.state()
        visible = state.visible and not state.minimized
        if go_home and visible and (state.x, state.y) != home:
            if self.glide_seconds > 0 and reason != REASON_SHUTDOWN:
                self._glide = ((state.x, state.y), home, self._clock())
                self._last = (state.x, state.y)
                self._timer.start()
            else:
                controller.move(*home)
        if self._glide is None:
            self._timer.stop()
        log.info("陪听歌：不晃了（%s）", reason)
        self.stopped.emit(reason)
        return True

    def shake(self, strength: int, *, rng: random.Random | None = None) -> bool:
        """抖一阵（SHAKE_SECONDS 秒，越来越轻）：猛地往上弹、很快落回来，一下一下。在晃的时候叠在晃上面。
        窗口没显示、最小化、最大化时不抖（暂停、免打扰、睡着由调用的一方先看）。返回抖没抖。"""
        strength = int(clamp(int(strength), 0, MAX_SHAKE_PX))
        if strength <= 0:
            return False
        controller = self.body.window_controller
        state = controller.state()
        if not state.visible or state.minimized or state.maximized:
            return False
        self._finish_glide()
        if self._home is None and self._shake_anchor is None:
            area = usable_area(controller)
            x, y = clamp_position(state.x, state.y, state.frame_width, state.frame_height, area)
            # 往上弹：贴着屏幕上边时先往下让出地方（抖完放回原处）
            y = max(y, area.y + strength)
            self._shake_anchor = (state.x, state.y)
            self._anchor_shift = (x, y)
            self._size = (state.width, state.height)
            self._last = (state.x, state.y)
        self._shake = (self._clock(), make_jolts(strength, rng=rng))
        self._timer.start()
        log.info("窗口抖了一阵（%d 像素）", strength)
        return True

    def grabbed(self) -> None:
        """用户在标题栏、边框上按下了（Windows）：马上停，窗口留给用户。"""
        had = self.is_swaying or self._glide is not None or self._shake is not None
        self._glide = None
        self._abandon_shake()
        stopped = self.stop(REASON_GRABBED, go_home=False)
        if not self.is_swaying:
            self._timer.stop()
        if stopped or had:
            clear = getattr(self.body.window_controller, "clear_programmatic_grace", None)
            if callable(clear):
                clear()  # 用户这一拖要照常算用户的（晃的时候每一帧都标成了程序改的）

    def frame(self) -> None:
        now = self._clock()
        dt = min(0.1, max(0.0, now - self._last_tick))
        self._last_tick = now
        controller = self.body.window_controller
        state = controller.state()
        if self._glide is not None:
            self._glide_frame(now, state)
            return
        home = self._home
        if home is None and self._shake_anchor is None:
            self._timer.stop()
            return
        if home is not None:
            reason = self._guard()
            if reason:
                self.stop(reason)
                return
        if not state.visible or state.minimized:
            self._abandon_shake()
            self.stop(REASON_HIDDEN, go_home=False)
            self._timer.stop()
            return
        if (state.width, state.height) != self._size or state.maximized or (
            abs(state.x - self._last[0]) > MOVED_TOLERANCE or abs(state.y - self._last[1]) > MOVED_TOLERANCE
        ):
            self._abandon_shake()
            self.stop(REASON_MOVED, go_home=False)
            self._timer.stop()
            return
        dx = dy = 0.0
        if home is not None:
            beat = self.beat.state()
            # 画面上的相位按速度往前走，再慢慢靠到跟踪出来的相位上（纠正拍子时不会一下跳过去）
            self._phase += dt * beat.bpm / 60.0
            error = max(-0.5, min(0.5, beat.phase - self._phase))
            self._phase += error * min(1.0, dt / PHASE_SMOOTH_SECONDS)
            self._energy += (beat.energy - self._energy) * min(1.0, dt / ENERGY_SMOOTH_SECONDS)
            fade = min(1.0, (now - self._started_at) / FADE_IN_SECONDS)
            fade = 0.5 - 0.5 * math.cos(math.pi * fade)
            # 音量是相对最近最响的（一般在 0.5 上下）：一般响就晃满，轻的段落小一点，没声音不动
            reach = self.amplitude * fade * min(1.0, max(0.0, self._energy) * 2.0)
            dx, dy = offset(self.style, self._phase, reach)
            base = home
        else:
            base = self._anchor_shift
        if self._shake is not None:
            started, jolts = self._shake
            sx, sy = shake_offset(jolts, now - started)
            dx, dy = dx + sx, dy + sy
            if now - started >= SHAKE_SECONDS:
                self._end_shake()
                if home is None:
                    return
        target = (base[0] + round(dx), base[1] + round(dy))
        if target != (state.x, state.y):
            controller.move(*target)
        self._last = self._position()

    def _glide_frame(self, now: float, state) -> None:  # noqa: ANN001 - 窗口状态
        start, end, began = self._glide
        if not state.visible or state.minimized or state.maximized or (
            abs(state.x - self._last[0]) > MOVED_TOLERANCE or abs(state.y - self._last[1]) > MOVED_TOLERANCE
        ):
            self._glide = None  # 用户接手了：留在那里
            self._timer.stop()
            return
        u = min(1.0, (now - began) / max(1e-6, self.glide_seconds))
        k = 0.5 - 0.5 * math.cos(math.pi * u)
        target = (round(start[0] + (end[0] - start[0]) * k), round(start[1] + (end[1] - start[1]) * k))
        if target != (state.x, state.y):
            self.body.window_controller.move(*target)
        self._last = self._position()
        if u >= 1.0:
            self._glide = None
            self._timer.stop()

    def _finish_glide(self) -> None:
        """正在滑回原处：直接放到原处。"""
        if self._glide is None:
            return
        end = self._glide[1]
        self._glide = None
        state = self.body.window_controller.state()
        if state.visible and not state.minimized and (state.x, state.y) != end:
            self.body.window_controller.move(*end)

    def _end_shake(self) -> None:
        """抖完了（或者要开始晃了）：只抖不晃时放回原处。"""
        self._shake = None
        anchor, self._shake_anchor = self._shake_anchor, None
        if anchor is not None:
            state = self.body.window_controller.state()
            if state.visible and not state.minimized and (state.x, state.y) != anchor:
                self.body.window_controller.move(*anchor)
            if self._home is None and self._glide is None:
                self._timer.stop()

    def _abandon_shake(self) -> None:
        """用户接手了：不抖了，留在那里。"""
        self._shake = None
        self._shake_anchor = None

    def _on_paused(self, paused: bool) -> None:
        if paused:
            self._end_shake()
            self.stop("用户暂停了你")

    def _position(self) -> tuple[int, int]:
        state = self.body.window_controller.state()
        return state.x, state.y

    def _on_window_event(self, kind: str, _details: object) -> None:
        # 用户动了窗口（挪、缩放、最小化……）：留在用户放的地方。连着点、按住不算（不挡用户点）
        if kind in ("window_clicked", "window_pressed"):
            return
        if self._glide is not None or self._shake is not None:
            self._glide = None
            self._abandon_shake()
            if self._home is None:
                self._timer.stop()
        if self._home is not None:
            self.stop(REASON_MOVED, go_home=False)

    def go_home_now(self) -> None:
        """程序要退出：直接放回原处。"""
        self._finish_glide()
        self._end_shake()
        self.stop(REASON_SHUTDOWN)
