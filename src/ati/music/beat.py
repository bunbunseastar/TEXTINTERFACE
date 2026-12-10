"""从音量起伏里估计拍子（P22）。只用「现在有多响」这一个数，不碰声音本身。
数从哪来：系统音量表（1.20.0），或者「让她真的听」开着时播放器的声音算出的响度（1.22.0，见 hearing.py）。

做法（够晃窗口用，不求准）：
- 响度：音量表的读数先稍微平滑一下；再除以最近一段的最大值，得到 0–1 的「这一段有多响」（安静的段落晃得小）；
- 起音：响度往上跳的那一下（平滑后的读数比上一个大多少），鼓点、重音在这里最明显；
- 拍速：每隔半秒，把最近几秒的起音做自相关，在 55–200 拍每分钟里找最像的间隔。
  1.22.0 起不只看「隔一拍像不像」，还看隔两拍、三拍、四拍像不像（真的拍子每一拍都对得上），
  不然像《Главный герой》（165 拍）那样的歌会被认成三分之二的 110；
- 快歌按半拍晃：超过 150 拍的按一半（165 → 82.5），一秒左右来回将近三次太晃眼；已经有把握时，
  新估出来的拍速取和现在最接近的那一个倍数（2 倍、一半），不在两个八度之间来回跳；
- 不来回换：已经跟上一个拍速以后，最近 8 秒里有 6 秒都估成另一个拍速才换过去（《Главный герой》里隔 1.5 拍的重音
  常常比真的拍子还明显，110 和 165 一直在打架；来回换比跟着哪一个都难看）；
- 拍子的位置：按拍速往前走；碰到明显的起音，离哪一拍近（四分之一拍以内）就往那一拍上拉一点（不会一下子跳过去）；
  离得远的（反拍、按半拍晃时的另一拍）不拉。

读数的时间不均匀（后台线程每秒二三十次），所以先按时间放到固定的格子上再算。
"""
from __future__ import annotations

import collections
import math
import operator
from dataclasses import dataclass

#: 内部按每秒多少格算
GRID_RATE = 50
#: 估拍速的范围（拍每分钟），没把握时用的拍速
MIN_BPM = 55.0
MAX_BPM = 200.0
DEFAULT_BPM = 100.0
#: 晃的拍速：超过 FAST_BPM 的按一半晃，低于 SLOW_BPM 的按两倍
FAST_BPM = 150.0
SLOW_BPM = 60.0
#: 看隔几拍像不像，各占多少分量（隔一拍、两拍、三拍、四拍）
COMB_WEIGHTS = (1.0, 0.7, 0.5, 0.4)
#: 已经跟上一个拍速以后，最近这么多次估计（每次半秒）里有 SWITCH_VOTES 次都是另一个拍速才换过去
TEMPO_VOTES = 16
SWITCH_VOTES = 12
#: 差多少以内算同一个拍速（按 log2；0.06 约 4%）
SAME_TEMPO = 0.06
#: 起音离最近一拍多远以内才往那一拍拉（拍）
PULL_WINDOW = 0.25
#: 用最近几秒估拍速
TEMPO_SECONDS = 8.0
#: 多久重新估一次拍速
TEMPO_EVERY = 0.5
#: 自相关的峰至少要多明显才换拍速
MIN_CONFIDENCE = 0.15
#: 「这一段有多响」的分母：最近的最大值，按这个半衰期慢慢降下来
LOUD_HALF_LIFE = 8.0
#: 再安静也不把分母降到这以下（不然底噪会被放大成「很响」）
LOUD_FLOOR = 0.02
#: 碰到起音时，往最近一拍拉多少
PHASE_PULL = 0.3
#: 起音被认出来时，真正的那一下已经过去了多久（平滑和「往上跳」都要一点时间）
ONSET_LATENCY = 0.05
#: 弹一下之后多快落回去（每秒剩下多少）
PULSE_DECAY_PER_SECOND = 0.02


@dataclass(frozen=True)
class Beat:
    """某一刻的节奏。"""

    #: 从开始到现在走了多少拍（小数部分是这一拍走到哪了：0 在拍上）
    phase: float
    bpm: float
    #: 这一段有多响：0（没声）到 1
    energy: float
    #: 刚才那一下重音有多重：0–1，打上去以后很快落回去
    pulse: float
    #: 拍速有没有把握（没有时用的是 DEFAULT_BPM）
    confident: bool


class BeatTracker:
    def __init__(self) -> None:
        self._step = 1.0 / GRID_RATE
        self._t: float | None = None
        self._smooth = 0.0
        self._loud = LOUD_FLOOR
        self._energy = 0.0
        self._onsets: collections.deque[float] = collections.deque(maxlen=int(TEMPO_SECONDS * GRID_RATE))
        self._since_tempo = 0.0
        #: 最近几次估计：和现在的拍速一样是 None，不一样是估出来的拍速
        self._votes: collections.deque[float | None] = collections.deque(maxlen=TEMPO_VOTES)
        self.bpm = DEFAULT_BPM
        self.confident = False
        self._phase = 0.0
        self._pulse = 0.0
        self._last_raw = 0.0

    def reset(self) -> None:
        self.__init__()

    def feed(self, t: float, level: float) -> None:
        """一个音量表读数（time.monotonic()，0–1）。时间要往前走；往回走的读数不要。"""
        level = min(1.0, max(0.0, float(level)))
        if self._t is None:
            self._t = t
            self._last_raw = level
            return
        if t <= self._t:
            return
        # 两个读数之间的格子：读数线性插过去（中间断了很久就当那段一直是后一个值）
        gap = t - self._t
        steps = int(gap / self._step)
        if steps == 0:
            self._last_raw = max(self._last_raw, level)  # 同一格里的几个读数取最响的
            return
        start = self._last_raw
        for index in range(1, steps + 1):
            share = index / steps if gap < 1.0 else 1.0
            self._advance(start + (level - start) * share)
        self._t += steps * self._step
        self._last_raw = level

    def _advance(self, raw: float) -> None:
        step = self._step
        before = self._smooth
        # 平滑：大约 40 毫秒
        self._smooth += (raw - self._smooth) * min(1.0, step / 0.04)
        rise = max(0.0, self._smooth - before)
        # 分母慢慢降、碰到更响的马上升
        self._loud = max(LOUD_FLOOR, self._smooth, self._loud * 0.5 ** (step / LOUD_HALF_LIFE))
        target = min(1.0, self._smooth / self._loud)
        # 「这一段有多响」再慢一点（约 0.3 秒），晃的幅度不跟着每一下抖
        self._energy += (target - self._energy) * min(1.0, step / 0.3)
        onset = rise / self._loud
        self._onsets.append(onset)
        self._phase += step * self.bpm / 60.0
        self._pulse *= PULSE_DECAY_PER_SECOND ** step
        if self._is_strong(onset):
            self._pulse = max(self._pulse, min(1.0, onset * 4))
            # 那一下其实在 ONSET_LATENCY 秒之前：现在应该已经过了拍子一点点
            ahead = ONSET_LATENCY * self.bpm / 60.0
            error = round(self._phase - ahead) + ahead - self._phase
            if abs(error) <= PULL_WINDOW:
                self._phase += error * PHASE_PULL
        self._since_tempo += step
        if self._since_tempo >= TEMPO_EVERY:
            self._since_tempo = 0.0
            self._estimate_tempo()

    def _is_strong(self, onset: float) -> bool:
        values = self._onsets
        if len(values) < GRID_RATE:
            return onset > 0.08
        mean = sum(values) / len(values)
        spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
        return onset > 0.03 and onset > mean + 2.0 * spread

    def _estimate_tempo(self) -> None:
        values = list(self._onsets)
        if len(values) < GRID_RATE * 3:
            return
        mean = sum(values) / len(values)
        centred = [v - mean for v in values]
        zero = sum(v * v for v in centred)
        if zero <= 1e-12:
            self.confident = False
            return
        count = len(centred)
        cache: dict[int, float] = {}

        def ac(lag: int) -> float:
            if lag not in cache:
                cache[lag] = sum(map(operator.mul, centred[lag:], centred[:count - lag])) / zero if 0 < lag < count else 0.0
            return cache[lag]

        def at(lag: float) -> float:
            """隔 lag 格（可以带小数）像不像：两边的整数格插一下。"""
            below = int(lag)
            share = lag - below
            return ac(below) * (1 - share) + ac(below + 1) * share

        def comb(lag: float) -> float:
            """隔一拍、两拍、三拍、四拍都像，才是真的拍子；看得到的倍数才算。"""
            total = weight = 0.0
            for multiple, share in enumerate(COMB_WEIGHTS, start=1):
                if lag * multiple + 1 >= count * 0.6:
                    break
                total += share * at(lag * multiple)
                weight += share
            return total / weight if weight else 0.0

        low = max(2, int(GRID_RATE * 60.0 / MAX_BPM))
        high = int(GRID_RATE * 60.0 / MIN_BPM) + 1
        best_score, best_lag, best_value = 0.0, 0, 0.0
        for lag in range(low, high + 1):
            value = comb(lag)
            bpm = 60.0 * GRID_RATE / lag
            # 稍微偏向常见的拍速，免得在 2 倍、一半之间来回跳
            score = value * math.exp(-0.5 * (math.log2(bpm / 110.0) / 1.2) ** 2)
            if score > best_score:
                best_score, best_lag, best_value = score, lag, value
        if not best_lag or best_value < MIN_CONFIDENCE:
            self.confident = False
            self._votes.clear()
            return
        # 在相邻两格之间插一下，拍速别只能取那几个整数格
        refined = float(best_lag)
        left, right = comb(best_lag - 1), comb(best_lag + 1)
        bend = left - 2 * best_value + right
        if bend < 0:
            refined = best_lag + max(-0.5, min(0.5, 0.5 * (left - right) / bend))
        target = 60.0 * GRID_RATE / refined
        if self.confident:
            # 取和现在最接近的倍数，不在两个八度之间来回跳
            options = [target * factor for factor in (0.5, 1.0, 2.0) if SLOW_BPM * 0.9 <= target * factor <= FAST_BPM * 1.1]
            if options:
                target = min(options, key=lambda option: abs(math.log2(option / self.bpm)))
            if abs(math.log2(target / self.bpm)) <= SAME_TEMPO:
                self._votes.append(None)
                self.bpm += (target - self.bpm) * 0.3
            else:
                self._votes.append(target)
                others = sorted(vote for vote in self._votes if vote is not None)
                if len(others) >= SWITCH_VOTES:
                    middle = others[len(others) // 2]
                    agree = [vote for vote in others if abs(math.log2(vote / middle)) <= SAME_TEMPO]
                    if len(agree) >= SWITCH_VOTES:
                        self.bpm = sum(agree) / len(agree)
                        self._votes.clear()
        else:
            while target > FAST_BPM:
                target /= 2
            while target < SLOW_BPM:
                target *= 2
            self.bpm = target
            self._votes.clear()
        self.confident = True

    def state(self) -> Beat:
        return Beat(phase=self._phase, bpm=self.bpm, energy=self._energy, pulse=self._pulse, confident=self.confident)
