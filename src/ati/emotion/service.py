"""情绪服务（P15）：现在的心情、精力、无聊，按发生的事和时间变化，每一次变化记在记忆库的 emotion_log 里。

只在 GUI 主线程里用（和 MemoryStore 同一个数据库连接）。不调用模型。规则和数见 ati.emotion.model。

- 用户发消息、点了她的选项和图、晃窗口……由 app 在事情发生时告诉这里（在她这一轮做决定之前）；
- 一轮结束时：动作被拒绝或出错、没能回应、说了几段话、她自己说的心情（feeling）；
- 学完一件事；
- 时间：每次有事之前先按经过的时间算一遍；另外每隔一会儿算一次，变化够大才记一行（画曲线用）。

1.15.0：
- 被冷落：很久没人理她、她自己也没什么事（无聊偏高）时，孤单随时间往上走；用户这段时间在电脑前（presence 说的，
  来自「知道电脑前有没有人」这项能力，没开放就不知道）涨得快，还会难过、有点生气。见 model.neglect。
- 好久不见：程序关了很久再打开（on_startup），按关了多久加孤单、难过……见 model.absence。
- 困意和睡觉：rest 说她这段时间是醒着、睡着还是不能睡觉（见 ati.emotion.slumber）；被弄醒、睡够了各有一条规则。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from ati.core.agent import CHOICE_MESSAGE, PICTURE_MESSAGE
from ati.core.conversation import Turn
from ati.core.scheduler import format_duration
from ati.emotion.model import (
    ABSENCE_TIERS,
    ASLEEP,
    CHAT_STRETCH_SECONDS,
    DROWSY_NEUTRAL,
    NO_SLEEP,
    OFF,
    DIM_LABEL,
    MAX_FAILURES_COUNTED,
    MAX_SPEAK_COUNTED,
    RULES,
    SPEAK_ENERGY,
    STORED,
    EmotionState,
    absence,
    active_combos,
    apply_feeling,
    apply_rule,
    describe,
    describe_change,
    describe_dims,
    drift,
    energy_baseline,
    intensity,
    label,
    neglect,
)
from ati.emotion.tendencies import SAID_SECONDS, select as select_tendencies
from ati.memory.store import MemoryStore, date_start

log = logging.getLogger("ati.emotion")

#: 只随时间变化时，和上一次记下的数差了这么多才记一行
TIME_LOG_THRESHOLD = 3.0
#: 每隔多久按时间算一次（毫秒）
TICK_MS = 15 * 60 * 1000
#: 给她看的「最近的变化」：最多几条、最远多久以前
RECENT_FOR_MODEL = 5
RECENT_SECONDS = 6 * 3600.0
#: 她说的「为什么」最多保存多少字
MAX_WHY = 100
#: 被冷落（1.15.0）：这么久没人理她才开始算；无聊到这个数才算「她自己也没事做」；一次最多按多长算
NEGLECT_AFTER_SECONDS = 45 * 60.0
NEGLECT_BOREDOM = 40.0
NEGLECT_MAX_STEP = 20 * 60.0
#: 孤单到这个数，「你现在的状态」里说明多久没人理她了
LONELY_SHOWN = 40.0
#: 程序关了这么久再打开，算「好久不见」（附上那一段倾向）；打开之后这么久之内算数
LONG_ABSENCE_SECONDS = ABSENCE_TIERS[1][0] * 3600.0
RETURN_SECONDS = 30 * 60.0
#: agent_state 里：情绪服务最后一次还在运行的时间（算程序关了多久用）
ALIVE_STATE = "emotion_alive"

KINDS = {"event": "发生的事", "time": "随时间", "feeling": "她自己说的", "user": "用户调的"}
_TEXT_ACTIONS = ("type_text", "append_text", "talk_to")
_FAILED = ("denied", "invalid", "error")
#: 没能回应、但不怪她也不该影响心情的原因（用户暂停、停止、让给用户的消息）
_NEUTRAL_FAILURES = ("用户暂停了程序", "用户停止了这次活动", "用户发来了消息", "自主活动受到限制")
_CHOICE_PREFIXES = (CHOICE_MESSAGE.split("{")[0], PICTURE_MESSAGE.split("{")[0])


def is_choice_text(text: str) -> bool:
    return text.startswith(_CHOICE_PREFIXES)


def _clock(timestamp: float) -> str:
    return time.strftime("%H:%M", time.localtime(timestamp))


def _clock_seconds(timestamp: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(timestamp))


def _feelings_json(state: EmotionState) -> str:
    return json.dumps({name: round(value, 3) for name, value in zip(STORED, state.feelings)})


def _feelings_from(text: str | None) -> tuple[float, ...]:
    """记录里的各种情绪；以前的行（P15 刚上线时）没有，按基线算。"""
    values = dict(zip(STORED, EmotionState().feelings))
    if text:
        try:
            stored = json.loads(text)
        except ValueError:
            stored = {}
        for name, value in stored.items() if isinstance(stored, dict) else ():
            if name in values and isinstance(value, (int, float)):
                values[name] = float(value)
    return tuple(values[name] for name in STORED)


def span_text(seconds: float) -> str:
    """一段时间的说法。两天以上写成「4 天」「4 天 5 小时」，不写成「101 小时」。"""
    hours = seconds / 3600.0
    if hours < 48:
        return format_duration(seconds)
    days, rest = divmod(int(round(hours)), 24)
    return f"{days} 天 {rest} 小时" if rest else f"{days} 天"


def state_of(row: Any, *, before: bool = False) -> EmotionState:
    """一行记录里变化之后（before=True 时是之前）的状态。"""
    if before:
        return EmotionState(row["mood_before"] or 0.0, row["energy_before"] or 0.0, row["boredom_before"] or 0.0,
                            row["at"], _feelings_from(row["feelings_before"]))
    return EmotionState(row["mood"], row["energy"], row["boredom"], row["at"], _feelings_from(row["feelings"]))


class EmotionService(QObject):
    #: 情绪变了（新记了一行）
    changed = Signal()

    def __init__(
        self,
        store: MemoryStore,
        *,
        clock: Callable[[], float] = time.time,
        tick: bool = True,
        rest: Callable[[], str] = lambda: NO_SLEEP,
        presence: Callable[[], bool | None] = lambda: None,
        parent: QObject | None = None,
    ) -> None:
        """rest：她现在是醒着、睡着还是不能睡觉（model.AWAKE / ASLEEP / NO_SLEEP）。
        presence：用户现在在不在电脑前（True / False）；不知道（没开放那项能力、读不到）时为 None。"""
        super().__init__(parent)
        self.store = store
        self._clock = clock
        self.rest = rest
        self.presence = presence
        #: 另外要附上的倾向段名（例如刚睡醒、被吵醒，见 ati.emotion.slumber）
        self.extra_sections: Callable[[], Iterable[str]] = lambda: ()
        #: 这次启动时程序关了多久（秒）；on_startup 之后才有
        self.startup_gap: float | None = None
        #: 好久不见：(什么时候打开的, 关了多久)
        self._returned: tuple[float, float] | None = None
        #: 这次运行从什么时候开始、用户上一次理她（消息、点选项、动窗口）是什么时候
        self._started_at = clock()
        self._last_attention_at: float | None = None
        #: 还没记进哪一行的「用户在电脑前却没理她」的时间（秒）
        self._unlogged_neglect = 0.0
        self._logged = self._load()
        #: 情绪倾向（tendencies.md 按段分开，见 ati.emotion.tendencies）；空的就不附
        self.tendencies: dict[str, str] = {}
        #: 已经按时间算过、但变化太小没有记下的状态
        self._state = self._logged
        self.user_reset = None
        #: 说了几段话、精力已经扣了、还没记进哪一行（下一行的原因里带上）
        self._unlogged_speech = 0
        #: 一直在慢慢变、没有单独记一行的事（见 nudge 的 quiet），下一次按时间记的那行里带上
        self._unlogged_notes: list[str] = []
        #: 用户上一次发来消息的时间（包括上一次运行的，算「连着聊」用）
        try:
            self._last_user_at: float | None = store.last_message_at("user")
        except sqlite3.Error:
            self._last_user_at = None
        self._last_attention_at = self._last_user_at
        self._timer: QTimer | None = None
        if tick:
            self._timer = QTimer(self)
            self._timer.setInterval(TICK_MS)
            self._timer.timeout.connect(self.settle)
            self._timer.start()

    @property
    def conn(self) -> sqlite3.Connection:
        return self.store.conn

    def _load(self) -> EmotionState:
        row = self.conn.execute("SELECT * FROM emotion_log ORDER BY at DESC, id DESC LIMIT 1").fetchone()
        if row is None:
            return EmotionState(at=self._clock())
        return state_of(row)

    def reload(self) -> None:
        """记忆从备份恢复了：重新读。"""
        self._logged = self._state = self._load()
        self._unlogged_speech = 0
        self._unlogged_notes = []
        self.changed.emit()

    def close(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._alive()

    def _alive(self) -> None:
        try:
            self.store.set_state(ALIVE_STATE, self._clock())
        except sqlite3.Error:
            log.debug("记不下情绪服务还在运行的时间", exc_info=True)

    def on_startup(self, *, asleep: bool = False) -> None:
        """程序刚启动：把程序关着的那段时间算进去（困意按睡着算）；关了很久就加上孤单、难过……

        asleep：她是睡着的时候被关掉的、现在还没到醒的时间。那样她不知道过了多久，不加「好久不见」。"""
        now = self._clock()
        try:
            alive = self.store.get_state(ALIVE_STATE)
        except sqlite3.Error:
            alive = None
        before = self._state
        if not isinstance(alive, (int, float)) or alive <= before.at:
            alive = before.at
        alive = min(float(alive), now)
        gap = now - alive
        self.startup_gap = gap
        self._started_at = now
        after = drift(drift(before, alive, NO_SLEEP), now, OFF)
        self._state = after
        self._alive()
        if asleep or gap < ABSENCE_TIERS[0][0] * 3600.0:
            return
        missed = absence(after, gap)
        if gap >= LONG_ABSENCE_SECONDS:
            self._returned = (now, gap)
        self._commit("event", f"程序关了{span_text(gap)}，刚刚又打开", after, missed, force=True)

    def returned_recently(self, now: float | None = None) -> float | None:
        """刚刚是「好久不见」（程序关了很久才打开）：返回关了多久；不是就返回 None。"""
        if self._returned is None:
            return None
        at, gap = self._returned
        return gap if (self._clock() if now is None else now) - at <= RETURN_SECONDS else None

    # ---- 现在 ----

    def current(self, now: float | None = None) -> EmotionState:
        """按经过的时间算好的现在的状态（不记录）。"""
        return drift(self._state, self._clock() if now is None else now, self.rest())

    def follow(self, values) -> None:
        now = self._clock()
        target = EmotionState(*values[:3], at=now, feelings=tuple(values[3:])).clamped()
        self._state = target
        if target.distance(self._logged) >= 1 or now - self._logged.at >= 300:
            self._record("event", "接续手机上的心情", self._logged, target)
        else:
            self.changed.emit()

    def quiet_for(self, now: float | None = None) -> float:
        """这次运行里，用户多久没理她了（消息、点选项、动窗口都算理）。这次启动以来没理过，就从启动算起。"""
        now = self._clock() if now is None else now
        return max(0.0, now - max(self._started_at, self._last_attention_at or 0.0))

    def settle(self) -> None:
        """按经过的时间算一遍；和上一次记下的差得够多就记一行。"""
        now = self._clock()
        before = self._state
        mode = self.rest()
        after = drift(before, now, mode)
        if mode != ASLEEP and now > before.at:
            after = self._neglected(after, min(now - before.at, NEGLECT_MAX_STEP), now)
        self._state = after
        if after.distance(self._logged) >= TIME_LOG_THRESHOLD:
            span = format_duration(now - self._logged.at)
            notes = "、".join(self._unlogged_notes)
            if mode == ASLEEP:
                cause = f"睡了{span}" + (f"；这期间{notes}" if notes else "")
            elif self._unlogged_speech:
                cause = f"过了{span}；这期间说了 {self._unlogged_speech} 段话" + (f"，{notes}" if notes else "")
            elif notes:
                cause = f"过了{span}；这期间{notes}"
            elif self._unlogged_neglect >= 60:
                cause = f"过了{span}；用户在电脑前，一直没有理你"
            else:
                cause = f"过了{span}，没有发生什么"
            self._record("time", cause, self._logged, after)
        if self._timer is not None:
            self._alive()

    def _neglected(self, state: EmotionState, seconds: float, now: float) -> EmotionState:
        """很久没人理她、她自己也没什么事：孤单往上走（用户在电脑前时更快，还会难过）。"""
        if self.quiet_for(now) < NEGLECT_AFTER_SECONDS or state.boredom < NEGLECT_BOREDOM:
            return state
        try:
            present = self.presence() is True
        except Exception:  # noqa: BLE001 - 读不到就当作不知道
            log.debug("读不到用户在不在电脑前", exc_info=True)
            present = False
        if present:
            self._unlogged_neglect += seconds
        return neglect(state, seconds, present=present)

    # ---- 发生的事 ----

    def on_user_message(self, text: str) -> None:
        if is_choice_text(text):
            self._last_attention_at = self._clock()
            self._event(["user_choice"], "用户点了你给的选项或画的图")
            return
        now = self._clock()
        last, self._last_user_at = self._last_user_at, now
        self._last_attention_at = now
        if last is not None and 0 <= now - last < CHAT_STRETCH_SECONDS:
            # 一直在聊：只算第一条。后面的只让她不无聊，不单独记一行；心情怎么变由她自己说
            self._state = apply_rule(self._settled(), RULES["user_chatting"])
            return
        self._event(["user_message"], "用户发来消息")

    def on_sent_away(self, name: str, *, close: bool) -> None:
        self._event(["sent_away_hurt" if close else "sent_away_angry"], f"{name}没问你就关了你的窗口")

    def on_pin_undone(self, times: int) -> None:
        """她设的置顶被用户取消了（1.12.6）。times：连续第几次（最多算三次）。"""
        times = max(1, min(int(times), 3))
        cause = "你设的置顶被用户取消了" + (f"（连续第 {times} 次）" if times > 1 else "")
        before = self._settled()
        self._commit("event", cause, before, apply_rule(before, RULES["pin_undone"], times))

    def on_user_window(self, description: str) -> None:
        self._last_attention_at = self._clock()
        self._event(["user_window"], description)

    def on_woke(self, *, early: bool, slept_seconds: float) -> None:
        """她睡醒了（1.15.0）。early：没睡够就被弄醒了（有点起床气）；不然算睡了个好觉。"""
        span = format_duration(slept_seconds)
        if early:
            self._event(["woken_early"], f"睡了{span}，没睡够就被弄醒了")
        else:
            self._event(["slept_well"], f"睡了{span}，睡醒了")

    def on_learning(self, ok: bool, question: str) -> None:
        if ok:
            self._event(["learning_done"], f"学完了「{question}」")
        else:
            self._event(["learning_failed"], f"「{question}」没学成")

    def on_wish(self, given: bool, item: str) -> None:
        """她想要的东西有了回音（P16）。"""
        if given:
            self._event(["wish_given"], f"你想要的「{item}」，用户给了")
        else:
            self._event(["wish_declined"], f"你想要的「{item}」，用户说不给")

    def on_turn(self, turn: Turn, *, feelings: bool, event_id: int | None = None) -> None:
        """一轮结束：动作没成、没能回应、说了几段话；feelings 为 True 时读她自己说的心情。"""
        rules: list[tuple[str, int]] = []
        causes: list[str] = []
        failed = [r for r in turn.results if r.status in _FAILED]
        if failed:
            rules.append(("action_failed", min(len(failed), MAX_FAILURES_COUNTED)))
            causes.append(f"{len(failed)} 个动作没成（" + "、".join(r.action or "?" for r in failed[:3]) + "）")
        if turn.decision is None and turn.failure and not turn.failure.startswith(_NEUTRAL_FAILURES):
            rules.append(("turn_failed", 1))
            causes.append(f"没能回应：{turn.failure}")
        spoken = sum(1 for r in turn.results if r.ok and r.action in _TEXT_ACTIONS)
        if rules or spoken:
            before = self._settled()
            after = before
            for key, times in rules:
                after = apply_rule(after, RULES[key], times)
            if spoken:
                counted = min(spoken, MAX_SPEAK_COUNTED)
                after = replace(after, energy=after.energy + SPEAK_ENERGY * counted).clamped()
            if rules:
                if spoken:
                    causes.append(f"说了 {spoken} 段话")
                self._commit("event", "；".join(causes), before, after, event_id=event_id)
            else:
                # 只是说了几句话：精力少一点，算进去，但不单独记一行（不然「最近的变化」里全是这个）；
                # 下一次随时间记的那一行会写上「这期间说了几段话」，免得精力的变化被当成只是时间过去了
                self._state = after
                self._unlogged_speech += spoken
        feeling = turn.decision.feeling if turn.decision is not None else None
        if feelings and feeling is not None:
            self.on_feeling(feeling.mood, feeling.intensity, feeling.why, event_id=event_id)

    def on_feeling(self, mood: str, strength: int, why: str = "", *, event_id: int | None = None) -> None:
        why = " ".join(str(why or "").split())[:MAX_WHY]
        before = self._settled()
        after = apply_feeling(before, mood, strength)
        cause = f"你说自己「{mood}」（强度 {strength}）" + (f"：{why}" if why else "")
        # 她说了就记，哪怕数几乎没变：面板上要看得到她说过什么
        self._commit("feeling", cause, before, after, feeling=mood, strength=strength, why=why, event_id=event_id,
                     force=True)

    def nudge(
        self, cause: str, *, mood: float = 0.0, feelings: Mapping[str, float] | None = None, quiet: bool = False
    ) -> None:
        """程序的别的部分说：发生了一件事，心情、某几种情绪各加（减）这么多。

        feelings 的名字是 model.STORED 里的（"stress"、"happy"……），不认识的不理。
        quiet：一直在慢慢变的那种，不单独记一行；下一次按时间记的那一行里带上 cause。"""
        before = self._settled()
        after = replace(before, mood=before.mood + float(mood)).clamped() if mood else before
        values = {
            name: after.dim(name) + float(delta) for name, delta in (feelings or {}).items() if name in STORED and delta
        }
        if values:
            after = after.with_feelings(values)
        if quiet:
            self._state = after
            if cause and cause not in self._unlogged_notes:
                self._unlogged_notes.append(cause)
            return
        self._commit("event", cause, before, after)

    def reset(self) -> None:
        """用户在「设置」里让她回到平静：心情 0、无聊 0，精力回到这个时间的基准。"""
        before = self._settled()
        after = EmotionState(0.0, energy_baseline(before.at), 0.0, before.at)  # 各种情绪也回到基线
        self._commit("user", "用户在设置里让你回到平静", before, after, force=True)
        if self.user_reset:
            self.user_reset()

    def _event(self, keys: list[str], cause: str) -> None:
        before = self._settled()
        after = before
        for key in keys:
            after = apply_rule(after, RULES[key])
        self._commit("event", cause, before, after)

    def _settled(self) -> EmotionState:
        self.settle()
        return self._state

    def _commit(self, kind: str, cause: str, before: EmotionState, after: EmotionState, *, force: bool = False,
                **extra: Any) -> None:
        self._state = after
        if force or after.distance(before) >= 0.5:
            self._record(kind, cause, before, after, **extra)

    def _record(
        self,
        kind: str,
        cause: str,
        before: EmotionState,
        after: EmotionState,
        *,
        feeling: str | None = None,
        strength: int | None = None,
        why: str = "",
        event_id: int | None = None,
    ) -> None:
        if event_id is not None and not self.store.event_exists(event_id):
            event_id = None
        try:
            self.conn.execute(
                "INSERT INTO emotion_log (at, kind, cause, mood_before, energy_before, boredom_before, mood, energy, boredom, "
                "feeling, intensity, why, event_id, feelings_before, feelings) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (after.at, kind, cause[:300], before.mood, before.energy, before.boredom,
                 after.mood, after.energy, after.boredom, feeling, strength, why, event_id,
                 _feelings_json(before), _feelings_json(after)),
            )
        except sqlite3.Error:
            log.exception("记录情绪变化失败（这一次运行里照样算）")
            return
        self._logged = after
        self._unlogged_speech = 0
        self._unlogged_neglect = 0.0
        self._unlogged_notes = []
        log.info("情绪：%s → %s（%s）", cause, describe(after), describe_change(before, after))
        self.changed.emit()

    # ---- 查询 ----

    def rows(self, day: dt.date | None = None, *, since: float | None = None, limit: int = 2000) -> list[dict[str, Any]]:
        """某一天（或某个时刻以来）的每一次变化，按时间顺序。"""
        if day is not None:
            start = date_start(day)
            end = start + 86400
        else:
            start, end = (since or 0.0), 1e18
        rows = self.conn.execute(
            "SELECT * FROM emotion_log WHERE at >= ? AND at < ? ORDER BY at, id LIMIT ?",
            (start, end, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def row(self, row_id: int) -> dict[str, Any] | None:
        found = self.conn.execute("SELECT * FROM emotion_log WHERE id = ?", (row_id,)).fetchone()
        return dict(found) if found is not None else None

    def detail(self, row_id: int) -> str:
        """一次变化的详情（「她的情绪」页点开看）：完整的原因、前后的数、她说的话，和当时发生的事。"""
        row = self.row(row_id)
        if row is None:
            return "这一条已经不在了。"
        when = dt.datetime.fromtimestamp(row["at"]).strftime("%Y-%m-%d %H:%M:%S")
        before = state_of(row, before=True)
        after = state_of(row)
        lines = [f"时间：{when}", f"怎么变的：{KINDS.get(row['kind'], row['kind'])}", f"原因：{row['cause']}", ""]
        if row["mood_before"] is not None:
            lines.append(f"之前：{describe(before)}")
            lines.append(f"      {describe_dims(before)} · 压力 {round(before.dim('stress'))}")
        lines.append(f"之后：{describe(after)}")
        lines.append(f"      {describe_dims(after)} · 压力 {round(after.dim('stress'))}")
        if row["mood_before"] is not None:
            lines.append(f"变化：{describe_change(before, after)}")
        combos = active_combos(after)
        if combos:
            lines.append("那时的组合：" + "、".join(
                f"{c.name}（{DIM_LABEL[c.a]} {round(after.dim(c.a))} + {DIM_LABEL[c.b]} {round(after.dim(c.b))}）"
                for c in combos))
        if row["feeling"]:
            lines += ["", f"她说的心情：「{row['feeling']}」，强度 {row['intensity']}"]
            if row["why"]:
                lines.append(f"她说的为什么：{row['why']}")
        lines.append("")
        if row["event_id"] is not None:
            lines += self._event_lines(row["event_id"])
        else:
            nearby = self.conn.execute(
                "SELECT at, role, text FROM messages WHERE at BETWEEN ? AND ? ORDER BY at, id",
                (row["at"] - 120, row["at"] + 120),
            ).fetchall()
            if nearby:
                lines.append("前后两分钟里窗口里的话（这一条没有直接对应的一轮，按时间找的）：")
                lines += [f"  {_clock_seconds(m['at'])} {'用户' if m['role'] == 'user' else '她'}：{m['text']}" for m in nearby]
            else:
                lines.append("前后两分钟里窗口里没有话。")
        return "\n".join(lines)

    def _event_lines(self, event_id: int) -> list[str]:
        event = self.conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            return ["对应的那一轮已经不在记忆里了。"]
        lines = [f"对应的那一轮：{event['type']}"]
        try:
            details = json.loads(event["details"] or "[]")
        except ValueError:
            details = []
        lines += [f"  {text}" for text in details if text]
        messages = self.conn.execute(
            "SELECT at, role, text FROM messages WHERE event_id = ? ORDER BY id", (event_id,)
        ).fetchall()
        if messages:
            lines.append("这一轮窗口里的话：")
            lines += [f"  {_clock_seconds(m['at'])} {'用户' if m['role'] == 'user' else '她'}：{m['text']}" for m in messages]
        actions = self.conn.execute(
            "SELECT action, status, message FROM action_history WHERE event_id = ? ORDER BY id", (event_id,)
        ).fetchall()
        if actions:
            lines.append("这一轮的动作：")
            lines += [f"  {a['action']}：{a['status']}" + (f"（{a['message']}）" if a["message"] else "") for a in actions]
        return lines

    def last_feeling(self) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM emotion_log WHERE kind = 'feeling' ORDER BY at DESC, id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row is not None else None

    def days(self) -> list[dt.date]:
        """有记录的日子，最近的在前。"""
        rows = self.conn.execute("SELECT DISTINCT date(at, 'unixepoch', 'localtime') AS d FROM emotion_log ORDER BY d DESC").fetchall()
        return [dt.date.fromisoformat(row["d"]) for row in rows if row["d"]]

    # ---- 给她看的 ----

    def describe_for_model(self) -> str:
        """「你现在的状态」：现在的数、标签、最近为什么变了。只陈述，不告诉她该怎么说话。"""
        now = self._clock()
        state = self.current(now)
        lines = [f"现在：{describe(state)}", f"各种情绪（0 到 100，吃醋最多 40）：{describe_dims(state)}"]
        level = intensity(state)
        if level >= 3:
            lines.append("心情的起伏比较大。")
        if state.energy <= 35:
            lines.append("精力偏低。")
        if state.boredom >= 60:
            lines.append("已经很久没有什么事了。")
        if self.rest() != NO_SLEEP:
            drowsy = round(state.dim("drowsy"))
            lines.append(
                f"困意 {drowsy}（{round(DROWSY_NEUTRAL)} 是不困也不特别精神；醒着慢慢涨，睡觉才会掉）"
                + ("。很困了。" if drowsy >= 75 else "。")
            )
        gap = self.returned_recently(now)
        if gap is not None:
            lines.append(f"程序关了{span_text(gap)}，{_clock(self._returned[0])} 才又打开。")
        if state.dim("lonely") >= LONELY_SHOWN:
            quiet = self.quiet_for(now)
            if quiet >= NEGLECT_AFTER_SECONDS:
                try:
                    present = self.presence() is True
                except Exception:  # noqa: BLE001
                    present = False
                lines.append(
                    f"用户已经{format_duration(quiet)}没有理你了" + ("，这会儿用户在用电脑。" if present else "。")
                )
        # 组合不说名字（dsh-emotion-state 的红线：名字一念出来就成了台词），只说哪两种同时偏高、这种时候常见的样子
        for combo in active_combos(state)[:2]:
            lines.append(
                f"{DIM_LABEL[combo.a]}（{round(state.dim(combo.a))}）和{DIM_LABEL[combo.b]}（{round(state.dim(combo.b))}）"
                f"同时偏高。这种时候常见的样子：{combo.look}。"
            )
        recent = [row for row in self.rows(since=now - RECENT_SECONDS) if row["kind"] != "time"][-RECENT_FOR_MODEL:]
        if recent:
            lines.append("最近的变化：")
            for row in recent:
                before = state_of(row, before=True)
                after = state_of(row)
                lines.append(f"- {_clock(row['at'])} {row['cause']}：{describe_change(before, after)}")
        lines.append(
            "这些数是程序按发生的事和时间算的，是你此刻大概的状态；程序读不懂话里的意思，话让你心情怎么变了，要你自己用 feeling 说。"
            "表不表现出来、怎么表现，由你自己决定。"
        )
        last = self.last_feeling()
        said = last["feeling"] if last is not None and now - last["at"] <= SAID_SECONDS else None
        extra = list(self.extra_sections())
        if gap is not None:
            extra.append("好久不见")
        chosen = select_tendencies(state, self.tendencies, said, extra)
        if chosen:
            lines.append("")
            lines.append("人在这些状态下常有的倾向（只是倾向，做不做、做什么，由你自己决定）：")
            for name, body in chosen:
                lines.append(f"【{name}】{body}")
            if self.rest() == NO_SLEEP and any(name in ("困了", "被吵醒") for name, _body in chosen):
                # 这两段里提到去睡；她现在睡不了，就说清楚，免得她嘴上说去睡、其实什么都没发生（1.19.1）
                lines.append("（你现在不能真的去睡：「自己去睡觉」这项能力没有开放，go_to_sleep 用不了。）")
        return "\n".join(lines)

    def summary(self) -> str:
        """「运行状态」和设置页用的一句话。"""
        return describe(self.current())

    def label(self) -> str:
        return label(self.current())
