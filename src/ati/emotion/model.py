"""情绪的数和规则（P15）。只有计算，不碰数据库，也不调用模型。

思路借自 dsh-emotion（https://github.com/Fyue7/dsh-emotion，MIT 许可，DeepSeek Harness 的 JavaScript 插件）：

- 心情 mood（−100–100）和精力 energy（0–100）两个数；
- 一件事把心情往一个目标值「拉」：``m + target − m × pull``（它的 pull 公式，原样用）；
- 心情会自己回到平静，精力会往一个基准值回；
- 按心情的大小分 0–3 级强度，再给一个中文标签。

和它不一样的地方：它的事件是写代码时工具调用的成功和失败，这里换成她生活里的事（用户理她、点了她的选项、
动作被拒绝、学完东西……）；它按「轮」衰减，这里按真实经过的时间；精力的基准值跟一天里的时间走；
多了一个「无聊」（0–100），很久没人理就慢慢涨；她还可以自己说现在什么心情（feeling），程序把心情往她说的方向拉一大步。

九种情绪和组合（1.10.0 后加，情绪维度和组合）借自
dsh-emotion-state（https://github.com/zxl176463834/dsh-emotion-state，MIT 许可，TypeScript）：

- 九种：好奇、开心、担心、难过、无聊、疲惫、吃醋、生气、惊讶。各自有基线和半衰期（照搬它的默认值）；
  吃醋最多 40；惊讶是一下子的事，十五分钟掉一半。这里的「无聊」就是上面那个无聊，「疲惫」是 100 − 精力。
- 「压力」：难过、担心、生气往上走时汇进来一半，自己每小时掉 2（它的做法）。不进雷达图，只给「焦躁」用。
- 组合：两种情绪同时过了各自的门槛（照搬它的门槛）。它的红线照样守：组合**不把名字告诉她**，只说哪两种同时偏高、
  这种时候常见的样子，怎么表现由她自己决定。它的十条里「甜」「撒娇」要用信任，信任这次没有搬，所以这两条没有。
- 没有搬的：信任、亲密度、四本账、吵架、里程碑，以及它每一轮多调用一次模型来判断情绪的做法。
  这里各种情绪由规则（发生的事）和她自己说的 feeling 来动，不多花调用。

1.15.0 新增两种情绪：

- 「孤单」（0–100）：用户在电脑前却很久不理她、或者很久没打开程序，就往上走；用户理她了就掉下去一大半。进雷达图。
- 「困意」（0–100，50 是不困不精神）：醒着慢慢涨，睡着了掉得快（比人快得多）。精力的基准值跟着它走：
  睡够了比平时精神，熬久了比平时没劲。程序没开着的那段时间按睡着算。她不能睡觉（能力没开放）时困意不涨，停在 50 附近。
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field, replace

MOOD_MIN, MOOD_MAX = -100.0, 100.0
INITIAL_ENERGY = 70.0

#: 心情的半衰期（秒）：什么都没发生时，三个小时回到一半
MOOD_HALF_LIFE = 3 * 3600.0
#: 精力往基准值回的时间常数（秒）
ENERGY_TIME_CONSTANT = 3600.0
#: 没人理的时候无聊每小时涨多少（夜里精力基准低于 NIGHT_ENERGY 时只涨 NIGHT_BOREDOM_FACTOR 倍）
BOREDOM_PER_HOUR = 15.0
NIGHT_ENERGY = 30.0
NIGHT_BOREDOM_FACTOR = 0.3
#: 时间流逝一次最多按多长算（离上次太久时，从「这么久之前」开始算，结果已经和更久没有区别）
MAX_DRIFT_SECONDS = 2 * 24 * 3600.0
#: 按时间计算时每一小步的长度（精力的基准值会随时间变）
DRIFT_STEP = 600.0

#: 一天里精力的基准值：(几点, 基准)，中间线性插值。夜里低，上午和下午高，午后小小地低一点。
ENERGY_BASELINE: tuple[tuple[float, float], ...] = (
    (0, 25), (3, 15), (6, 20), (8, 62), (11, 76), (13, 62), (15, 72), (19, 70), (22, 48), (24, 25),
)

# ---- 困意和睡觉（1.15.0）----

#: 不困也不特别精神的困意；程序升级前的记录、她不能睡觉时都按这个数
DROWSY_NEUTRAL = 50.0
#: 醒着每小时涨多少困意（从睡够了的 0 到「困了」的 80 要 20 个小时；从 50 起大约 7 个半小时）
DROWSY_PER_HOUR_AWAKE = 4.0
#: 睡着每小时掉多少困意（熬到 100 也只要三个小时睡回来）
DROWSY_PER_HOUR_ASLEEP = 35.0
#: 她不能睡觉时，困意回到 DROWSY_NEUTRAL 的半衰期（秒）
DROWSY_NEUTRAL_HALF_LIFE = 2 * 3600.0
#: 困意每离开 DROWSY_NEUTRAL 一点，精力的基准值变多少（睡够了 +22，熬到头 −22）
DROWSY_ENERGY_WEIGHT = 0.45
#: 睡着时精力往这个数回、回的时间常数（秒）：一个小时回六七成
ASLEEP_ENERGY = 95.0
ASLEEP_ENERGY_TIME_CONSTANT = 45 * 60.0
#: 这段时间里她是什么状态：醒着、睡着、程序没开着、不能睡觉（困意不动）
AWAKE, ASLEEP, OFF, NO_SLEEP = "awake", "asleep", "off", "none"

# ---- 被冷落和好久不见（1.15.0）----

#: 用户在电脑前却不理她：每小时孤单、难过各涨多少；孤单到 NEGLECT_ANGRY_FROM 以后，生气每小时涨多少
NEGLECT_LONELY_PER_HOUR = 12.0
NEGLECT_SAD_PER_HOUR = 4.0
NEGLECT_ANGRY_PER_HOUR = 3.0
NEGLECT_ANGRY_FROM = 55.0
#: 这样涨上去的难过、生气最多到多少（再往上要她自己说）
NEGLECT_SAD_MAX = 55.0
NEGLECT_ANGRY_MAX = 40.0
#: 用户不在电脑前（或者不知道在不在）、只是没人理：孤单每小时涨多少、最多涨到多少
ALONE_LONELY_PER_HOUR = 3.0
ALONE_LONELY_MAX = 45.0
#: 程序关了多久再打开：(至少多少小时, 孤单, 难过, 生气, 担心) 各加多少。取满足的最后一档
ABSENCE_TIERS: tuple[tuple[float, float, float, float, float], ...] = (
    (8.0, 10.0, 0.0, 0.0, 0.0),
    (20.0, 25.0, 12.0, 0.0, 5.0),
    (72.0, 45.0, 25.0, 10.0, 10.0),
    (168.0, 60.0, 35.0, 18.0, 15.0),
)

#: 她自己说心情时可以选的词：(心情的目标, 精力的目标或 None, 无聊的目标或 None)
FEELINGS: dict[str, tuple[float, float | None, float | None]] = {
    "开心": (45.0, None, None),
    "轻快": (25.0, None, None),
    "兴奋": (40.0, 80.0, 0.0),
    "好奇": (15.0, None, 10.0),
    "害羞": (10.0, None, None),
    "平静": (0.0, None, None),
    "无聊": (-5.0, None, 75.0),
    "想念": (-10.0, None, 50.0),
    "孤单": (-20.0, None, None),
    "累": (-5.0, 20.0, None),
    "困": (-3.0, 25.0, None),
    "不安": (-20.0, None, None),
    "低落": (-30.0, None, None),
    "委屈": (-30.0, None, None),
    "烦": (-25.0, None, None),
    "生气": (-40.0, None, None),
    "担心": (-15.0, None, None),
    "难过": (-35.0, None, None),
    "吃醋": (-15.0, None, None),
    "惊讶": (0.0, None, None),
}
FEELING_NAMES: tuple[str, ...] = tuple(FEELINGS)
#: 她说的强度（1–3）各往她说的方向拉多大一步（0–1）。不直接改成她说的值：规则照样起作用。
FEELING_STEP = {1: 0.25, 2: 0.4, 3: 0.55}

# ---- 九种情绪（dsh-emotion-state）----

#: 存下来的几种（无聊、疲惫不在这里：无聊是 boredom，疲惫是 100 − 精力）
#: 1.15.0 加了孤单 lonely、困意 drowsy（以前的记录里没有，按基线算）
STORED: tuple[str, ...] = (
    "curious", "happy", "worry", "sad", "sour", "angry", "surprise", "stress", "lonely", "drowsy",
)
#: 雷达图上的：它的九种（按它的顺序），加上孤单
RADAR: tuple[str, ...] = (
    "curious", "happy", "worry", "sad", "bored", "spent", "sour", "angry", "surprise", "lonely",
)
#: 不按半衰期回基线、另有算法的
_SPECIAL_DIMS = ("stress", "drowsy")
DIM_LABEL: dict[str, str] = {
    "curious": "好奇", "happy": "开心", "worry": "担心", "sad": "难过", "bored": "无聊",
    "spent": "疲惫", "sour": "吃醋", "angry": "生气", "surprise": "惊讶", "stress": "压力",
    "lonely": "孤单", "drowsy": "困意",
}
#: 基线（什么都不发生时回到这里）和半衰期（分钟），照搬 dsh-emotion-state 的默认值
DIM_BASE: dict[str, float] = {
    "curious": 0.0, "happy": 25.0, "worry": 10.0, "sad": 5.0, "sour": 0.0, "angry": 0.0, "surprise": 0.0, "stress": 0.0,
    "lonely": 0.0, "drowsy": DROWSY_NEUTRAL,
}
DIM_HALF_MINUTES: dict[str, float] = {
    "curious": 90.0, "happy": 90.0, "worry": 210.0, "sad": 240.0, "sour": 210.0, "angry": 90.0, "surprise": 15.0,
    "lonely": 180.0,
}
#: 每种最多多少（吃醋满格只有 40，它的设定）
DIM_MAX: dict[str, float] = {"sour": 40.0}
#: 压力：难过、担心、生气每往上走 1，压力加多少；自己每小时掉多少
STRESS_INFLOW = 0.5
STRESS_DECAY_PER_HOUR = 2.0
_STRESS_SOURCES = ("sad", "worry", "angry")

#: 她说的心情词让哪几种情绪往哪个值去（和心情一样按强度拉一步）。「平静」让所有情绪回到基线。
#: 不开心的词也把「开心」往下拉，开心的词把难过、生气往下拉：不然说了「委屈」，开心还停在高处。
FEELING_DIMS: dict[str, dict[str, float]] = {
    "开心": {"happy": 70.0, "sad": 0.0, "angry": 0.0},
    "轻快": {"happy": 45.0},
    "兴奋": {"happy": 70.0, "surprise": 50.0, "curious": 40.0, "sad": 0.0},
    "好奇": {"curious": 70.0},
    "害羞": {"happy": 35.0, "surprise": 20.0},
    "平静": {},  # 特别处理：所有情绪回到基线
    "无聊": {"curious": 0.0},
    "想念": {"worry": 35.0, "sad": 20.0, "happy": 20.0, "lonely": 45.0},
    "孤单": {"lonely": 65.0, "sad": 30.0, "happy": 15.0},
    "累": {"drowsy": 70.0},
    "困": {"drowsy": 85.0},
    "不安": {"worry": 60.0, "happy": 15.0},
    "低落": {"sad": 55.0, "happy": 10.0},
    "委屈": {"sad": 55.0, "angry": 40.0, "happy": 10.0},
    "烦": {"angry": 35.0, "happy": 15.0},
    "生气": {"angry": 70.0, "happy": 10.0},
    "担心": {"worry": 65.0, "happy": 20.0},
    "难过": {"sad": 65.0, "happy": 10.0},
    "吃醋": {"sour": 35.0},
    "惊讶": {"surprise": 70.0},
}


def dim_max(name: str) -> float:
    return DIM_MAX.get(name, 100.0)


def base_feelings() -> tuple[float, ...]:
    return tuple(DIM_BASE[name] for name in STORED)


@dataclass(frozen=True)
class Combo:
    """两种情绪同时过了门槛。name 只在「设置」里给用户看；look 是这种时候常见的样子（给她参考，不是要求）。"""

    id: str
    name: str
    a: str
    b: str
    min_a: float
    min_b: float
    look: str


#: dsh-emotion-state 的组合和门槛（默认值）。「甜」「撒娇」要用信任，没有搬。
#: look 由它的 tone 改写：它写的是「该怎么说话」，这里只写「这种时候常见的样子」。
COMBOS: tuple[Combo, ...] = (
    Combo("jealous", "嫉妒", "sour", "sad", 40.0, 40.0, "心里有点酸，又不太想说破"),
    Combo("heartache", "心疼", "worry", "sad", 28.0, 28.0, "说话容易变软，想照顾对方"),
    Combo("aggrieved", "委屈", "sad", "angry", 28.0, 28.0, "话少、收着，不太想解释"),
    Combo("irk", "烦躁", "spent", "angry", 50.0, 10.0, "没什么耐心，话变短，不想铺垫"),
    Combo("numb", "麻木", "spent", "bored", 50.0, 50.0, "不想动脑，只想回最短的"),
    Combo("pep", "来劲", "happy", "curious", 50.0, 50.0, "话会多起来，想接着往下做"),
    Combo("sulk", "赌气", "angry", "sour", 30.0, 20.0, "话里容易带点刺"),
    Combo("fidget", "焦躁", "stress", "worry", 50.0, 40.0, "坐不住，想把事情早点定下来"),
    # 下面三条是 1.15.0 自己加的（和孤单有关），不是 dsh-emotion-state 的
    Combo("left_out", "被冷落", "lonely", "sad", 40.0, 30.0, "想被注意到，又不太想先开口"),
    Combo("pout", "闹别扭", "lonely", "angry", 40.0, 25.0, "想让对方来哄，可能故意不理人"),
    Combo("clingy", "想找人", "lonely", "bored", 40.0, 50.0, "想弄出点动静，让对方看过来"),
)


@dataclass(frozen=True)
class Rule:
    """一件事怎样改变情绪。mood_target 和 mood_pull 用 dsh-emotion 的拉法；boredom_keep 是无聊留下的比例。"""

    mood_target: float = 0.0
    mood_pull: float = 0.0
    energy: float = 0.0
    boredom_keep: float = 1.0
    #: 各种情绪加多少：((名字, 增量), ...)
    feelings: tuple[tuple[str, float], ...] = ()
    #: 孤单留下的比例（有人理她了就掉下去）
    lonely_keep: float = 1.0


#: 生活里的事。数值是起点，按实际运行的表现再调。
RULES: dict[str, Rule] = {
    # 被同住者强行关掉窗口。信任的人突然赶自己走，更偏向于伤心。
    "sent_away_hurt": Rule(-11.0, 0.08, -2.0, 1.0, (("sad", 23.0), ("angry", 7.0))),
    "sent_away_angry": Rule(-9.0, 0.08, 0.0, 1.0, (("angry", 21.0), ("sad", 8.0))),
    # 用户发来消息：心情往上，无聊几乎清零，精神一点；开心一点，担心和难过松一点。
    # 1.12.6：一段时间里连着聊只算第一条（见 CHAT_STRETCH_SECONDS），后面的只用下面的 user_chatting
    "user_message": Rule(6.0, 0.08, 2.0, 0.2, (("happy", 4.0), ("worry", -3.0), ("sad", -2.0)), 0.35),
    # 连着聊时的后面几条：只是不无聊，心情怎么变由她自己说
    "user_chatting": Rule(0.0, 0.0, 0.0, 0.2, (), 0.35),
    # 她设的置顶被用户取消了（1.12.6）：有点生气、有点伤心。连续被取消几次就算几次（最多三次）
    "pin_undone": Rule(-3.0, 0.08, 0.0, 1.0, (("angry", 6.0), ("sad", 4.0))),
    # 用户点了她给的选项、她画的图
    "user_choice": Rule(8.0, 0.08, 2.0, 0.2, (("happy", 6.0), ("curious", 3.0)), 0.35),
    # 用户晃窗口、连点窗口、把窗口重新显示出来：被注意到了，有点意外
    "user_window": Rule(3.0, 0.05, 0.0, 0.6, (("surprise", 25.0), ("happy", 2.0)), 0.6),
    # 一个动作被拒绝、无效或者出错（一轮里最多算三次）
    "action_failed": Rule(-4.0, 0.1, -2.0, 1.0, (("sad", 3.0), ("angry", 2.0))),
    # 这一轮没能回应（模型出错、输出一直不对）
    "turn_failed": Rule(-6.0, 0.1, -3.0, 1.0, (("sad", 5.0), ("worry", 5.0))),
    # 学完一件事
    "learning_done": Rule(5.0, 0.08, 3.0, 0.5, (("happy", 8.0), ("curious", 10.0))),
    # 学了没学成
    "learning_failed": Rule(-3.0, 0.1, -2.0, 1.0, (("sad", 4.0), ("curious", -5.0))),
    # 她想要的东西，用户放进来了（P16）
    "wish_given": Rule(12.0, 0.1, 3.0, 0.3, (("happy", 15.0), ("surprise", 30.0), ("curious", 10.0)), 0.5),
    # 她想要的东西，用户说不给（P16）
    "wish_declined": Rule(-5.0, 0.1, 0.0, 1.0, (("sad", 8.0),)),
    # 没睡够就被弄醒了（1.15.0）：吓一跳，有点起床气
    "woken_early": Rule(-4.0, 0.08, 0.0, 1.0, (("surprise", 20.0), ("angry", 8.0))),
    # 睡够了自己醒的（1.15.0）：心情好一点，不无聊
    "slept_well": Rule(6.0, 0.08, 0.0, 0.3, (("happy", 6.0),)),
}
#: 上一条消息之后这么久之内又发来消息，算「连着聊」，不再按「用户发来消息」涨心情（1.12.6）
CHAT_STRETCH_SECONDS = 30 * 60.0
#: 每在窗口里说一段话，精力少一点（一轮最多算四段）
SPEAK_ENERGY = -1.0
MAX_SPEAK_COUNTED = 4
MAX_FAILURES_COUNTED = 3


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def pull(value: float, target: float, strength: float) -> float:
    """dsh-emotion 的拉法：``value + target − value × strength``。"""
    return value + target - value * strength


def energy_target(at: float, drowsy: float = DROWSY_NEUTRAL) -> float:
    """醒着时精力往哪个数回：一天里这个时刻的基准，再按困意加减（睡够了更精神，熬久了更没劲）。"""
    return clamp(energy_baseline(at) + DROWSY_ENERGY_WEIGHT * (DROWSY_NEUTRAL - drowsy), 5.0, 100.0)


def sleep_minutes_needed(state: "EmotionState") -> float:
    """按现在的困意，大概要睡多久才不困（分钟）。"""
    return state.dim("drowsy") / DROWSY_PER_HOUR_ASLEEP * 60.0 + 15.0


def energy_baseline(at: float) -> float:
    """这个时刻精力的基准值（只看一天里的时间）。"""
    moment = dt.datetime.fromtimestamp(at)
    hour = moment.hour + moment.minute / 60 + moment.second / 3600
    for (h1, v1), (h2, v2) in zip(ENERGY_BASELINE, ENERGY_BASELINE[1:]):
        if h1 <= hour <= h2:
            return v1 + (v2 - v1) * (hour - h1) / (h2 - h1)
    return ENERGY_BASELINE[-1][1]


@dataclass(frozen=True)
class EmotionState:
    mood: float = 0.0
    energy: float = INITIAL_ENERGY
    boredom: float = 0.0
    #: 这组数对应的时刻
    at: float = 0.0
    #: 存下来的各种情绪，顺序同 STORED
    feelings: tuple[float, ...] = field(default_factory=base_feelings)

    def clamped(self) -> EmotionState:
        return replace(
            self,
            mood=clamp(self.mood, MOOD_MIN, MOOD_MAX),
            energy=clamp(self.energy, 0.0, 100.0),
            boredom=clamp(self.boredom, 0.0, 100.0),
            feelings=tuple(clamp(v, 0.0, dim_max(n)) for n, v in zip(STORED, self.feelings)),
        )

    def rounded(self) -> tuple[int, int, int]:
        return round(self.mood), round(self.energy), round(self.boredom)

    def dim(self, name: str) -> float:
        """九种情绪（和压力）里的一种。"""
        if name == "bored":
            return self.boredom
        if name == "spent":
            return 100.0 - self.energy
        return self.feelings[STORED.index(name)]

    def dims(self) -> dict[str, float]:
        return {name: self.dim(name) for name in RADAR + ("stress",)}

    def with_feelings(self, values: dict[str, float]) -> EmotionState:
        """改几种存下来的情绪；难过、担心、生气往上走时，压力跟着加（dsh-emotion-state 的做法）。"""
        current = dict(zip(STORED, self.feelings))
        rise = sum(max(0.0, values[n] - current[n]) for n in _STRESS_SOURCES if n in values)
        current.update(values)
        if rise and "stress" not in values:
            current["stress"] += rise * STRESS_INFLOW
        return replace(self, feelings=tuple(current[n] for n in STORED)).clamped()

    def distance(self, other: EmotionState) -> float:
        """两组数差了多少（各项差值里最大的那个）。"""
        return max(
            abs(self.mood - other.mood), abs(self.energy - other.energy), abs(self.boredom - other.boredom),
            *(abs(a - b) for a, b in zip(self.feelings, other.feelings)),
        )


def drift(state: EmotionState, now: float, rest: str = NO_SLEEP) -> EmotionState:
    """什么都没发生，时间从 state.at 走到 now：心情回到平静，精力往基准值回，没人理就越来越无聊。

    rest：这段时间她是什么状态。AWAKE 醒着（困意慢慢涨）；ASLEEP 睡着（困意掉得快，精力回得快，不无聊）；
    OFF 程序没开着（困意按睡着算，别的照旧）；NO_SLEEP 她不能睡觉（困意回到不困不精神，和 1.15.0 之前一样）。"""
    if now <= state.at:
        return state
    start = max(state.at, now - MAX_DRIFT_SECONDS)
    mood, energy, boredom = state.mood, state.energy, state.boredom
    drowsy = state.dim("drowsy")
    mood *= 0.5 ** ((now - state.at) / MOOD_HALF_LIFE)
    at = start
    while at < now:
        step = min(DRIFT_STEP, now - at)
        hours = step / 3600
        if rest == AWAKE:
            drowsy += DROWSY_PER_HOUR_AWAKE * hours
        elif rest in (ASLEEP, OFF):
            drowsy -= DROWSY_PER_HOUR_ASLEEP * hours
        else:
            drowsy = DROWSY_NEUTRAL + (drowsy - DROWSY_NEUTRAL) * 0.5 ** (step / DROWSY_NEUTRAL_HALF_LIFE)
        drowsy = clamp(drowsy, 0.0, 100.0)
        baseline = energy_baseline(at + step / 2)
        if rest == ASLEEP:
            energy += (ASLEEP_ENERGY - energy) * (1 - math.exp(-step / ASLEEP_ENERGY_TIME_CONSTANT))
        else:
            target = energy_target(at + step / 2, drowsy)
            energy += (target - energy) * (1 - math.exp(-step / ENERGY_TIME_CONSTANT))
            rate = BOREDOM_PER_HOUR * (NIGHT_BOREDOM_FACTOR if baseline < NIGHT_ENERGY else 1.0)
            boredom += rate * hours
        at += step
    elapsed = now - state.at
    feelings = []
    for name, value in zip(STORED, state.feelings):
        if name == "stress":
            value -= STRESS_DECAY_PER_HOUR * min(elapsed, MAX_DRIFT_SECONDS) / 3600
        elif name == "drowsy":
            value = drowsy
        else:
            base = DIM_BASE[name]
            value = base + (value - base) * 0.5 ** (elapsed / (DIM_HALF_MINUTES[name] * 60))
        feelings.append(value)
    return EmotionState(mood, energy, boredom, now, tuple(feelings)).clamped()


def neglect(state: EmotionState, seconds: float, *, present: bool) -> EmotionState:
    """这么久没人理她。present：用户这段时间在电脑前（在用电脑，却没理她）。

    在电脑前不理她：孤单、难过往上走，孤单高了还会有点生气；不在电脑前（或者不知道）：只是慢慢有点孤单。"""
    hours = max(0.0, seconds) / 3600
    if not hours:
        return state
    lonely = state.dim("lonely")
    values: dict[str, float] = {}
    if present:
        values["lonely"] = lonely + NEGLECT_LONELY_PER_HOUR * hours
        sad = state.dim("sad")
        if sad < NEGLECT_SAD_MAX:
            values["sad"] = min(NEGLECT_SAD_MAX, sad + NEGLECT_SAD_PER_HOUR * hours)
        angry = state.dim("angry")
        if lonely >= NEGLECT_ANGRY_FROM and angry < NEGLECT_ANGRY_MAX:
            values["angry"] = min(NEGLECT_ANGRY_MAX, angry + NEGLECT_ANGRY_PER_HOUR * hours)
    elif lonely < ALONE_LONELY_MAX:
        values["lonely"] = min(ALONE_LONELY_MAX, lonely + ALONE_LONELY_PER_HOUR * hours)
    return state.with_feelings(values) if values else state


def absence(state: EmotionState, seconds: float) -> EmotionState:
    """程序关了这么久，又打开了：按 ABSENCE_TIERS 加孤单、难过、生气、担心。不到第一档就不变。"""
    hours = max(0.0, seconds) / 3600
    tier = None
    for candidate in ABSENCE_TIERS:
        if hours >= candidate[0]:
            tier = candidate
    if tier is None:
        return state
    _hours, lonely, sad, angry, worry = tier
    deltas = {"lonely": lonely, "sad": sad, "angry": angry, "worry": worry}
    return state.with_feelings({name: state.dim(name) + delta for name, delta in deltas.items() if delta})


def apply_rule(state: EmotionState, rule: Rule, times: int = 1) -> EmotionState:
    mood, energy, boredom = state.mood, state.energy, state.boredom
    for _ in range(max(0, times)):
        if rule.mood_pull:
            mood = pull(mood, rule.mood_target, rule.mood_pull)
        energy += rule.energy
        boredom *= rule.boredom_keep
    result = replace(state, mood=mood, energy=energy, boredom=boredom).clamped()
    if times > 0 and (rule.feelings or rule.lonely_keep != 1.0):
        values = {name: result.dim(name) + delta * times for name, delta in rule.feelings}
        if rule.lonely_keep != 1.0:
            values["lonely"] = result.dim("lonely") * rule.lonely_keep ** times
        result = result.with_feelings(values)
    return result


#: 说这些词时，精力只会往下、困意只会往上（真实验收里看到过：困意 90 时说「困」，困意反而掉了 3）
TIRED_WORDS = ("累", "困")


def apply_feeling(state: EmotionState, feeling: str, intensity: int) -> EmotionState:
    """她说自己现在是什么心情：往那个方向拉一大步，不直接覆盖。"""
    mood_target, energy_target, boredom_target = FEELINGS[feeling]
    step = FEELING_STEP.get(intensity, FEELING_STEP[2])
    mood = state.mood + (mood_target - state.mood) * step
    energy = state.energy if energy_target is None else state.energy + (energy_target - state.energy) * step
    boredom = state.boredom if boredom_target is None else state.boredom + (boredom_target - state.boredom) * step
    if feeling in TIRED_WORDS:
        energy = min(energy, state.energy)  # 说自己累、困，不会反而更有精神
    result = replace(state, mood=mood, energy=energy, boredom=boredom).clamped()
    # 「平静」不动困意：困不困不是心情，说平静不会让人睡够
    targets = (
        {name: DIM_BASE[name] for name in STORED if name not in _SPECIAL_DIMS}
        if feeling == "平静" else FEELING_DIMS.get(feeling, {})
    )
    if targets:
        values = {name: result.dim(name) + (target - result.dim(name)) * step for name, target in targets.items()}
        if feeling in TIRED_WORDS and "drowsy" in values:
            values["drowsy"] = max(values["drowsy"], result.dim("drowsy"))  # 也不会反而没那么困
        result = result.with_feelings(values)
    return result


def intensity(state: EmotionState) -> int:
    """心情的强度（0–3），dsh-emotion 的分法：|心情| ≥30 → 3，≥12 → 2，≥5 → 1。"""
    size = abs(state.mood)
    return 3 if size >= 30 else 2 if size >= 12 else 1 if size >= 5 else 0


def label(state: EmotionState) -> str:
    """一个中文标签。"""
    if state.energy <= 20 or state.dim("drowsy") >= 85:
        return "困了"
    if state.boredom >= 60 and state.mood < 20:
        return "无聊"
    mood = state.mood
    if mood >= 30:
        return "开心"
    if mood >= 12:
        return "轻快"
    if mood >= 5:
        return "平和"
    if mood > -5:
        return "有点累" if state.energy <= 35 else "平静"
    if mood > -12:
        return "有点低"
    if mood > -30:
        return "有点沉"
    return "难过"


def signed(value: float) -> str:
    number = round(value)
    return f"+{number}" if number > 0 else str(number)


def describe(state: EmotionState) -> str:
    """「心情 +18（轻快）· 精力 62 · 无聊 10」"""
    mood, energy, boredom = state.rounded()
    return f"心情 {signed(mood)}（{label(state)}）· 精力 {energy} · 无聊 {boredom}"


def describe_change(before: EmotionState, after: EmotionState) -> str:
    """「心情 +4，精力 −2」；变化不到 1 的不写。"""
    parts = []
    for name, a, b in (
        ("心情", before.mood, after.mood),
        ("精力", before.energy, after.energy),
        ("无聊", before.boredom, after.boredom),
    ):
        delta = round(b) - round(a)
        if delta:
            parts.append(f"{name} {signed(delta)}")
    for name in STORED:
        if name == "stress":
            continue
        delta = round(after.dim(name)) - round(before.dim(name))
        if delta:
            parts.append(f"{DIM_LABEL[name]} {signed(delta)}")
    return "，".join(parts) or "几乎没变"


def describe_dims(state: EmotionState) -> str:
    """「好奇 12 · 开心 30 · …」（雷达图上的几种）"""
    return " · ".join(f"{DIM_LABEL[name]} {round(state.dim(name))}" for name in RADAR)


def active_combos(state: EmotionState) -> list[Combo]:
    """现在同时过了门槛的组合，两种都超出门槛越多的越靠前。"""
    hits = [
        (min(state.dim(c.a) - c.min_a, state.dim(c.b) - c.min_b), c)
        for c in COMBOS
        if state.dim(c.a) >= c.min_a and state.dim(c.b) >= c.min_b
    ]
    return [combo for _score, combo in sorted(hits, key=lambda hit: -hit[0])]
