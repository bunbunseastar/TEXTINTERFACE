"""睡一觉（P10）：每天一次的整理。

什么时候：每天过了设定的钟点（[memory] sleep_hour，默认夜里 3 点）之后，她空闲的时候；
程序那时没开着，就在下一次启动以后。用户离开很久（[memory] sleep_after_quiet_hours 小时没说话）也会提前睡。
一天只睡一次。

依次做：

1. 把还没整理的经历整理成长期记忆（就是平时的「记忆提取」，见 consolidation.py）；
2. 写今天的日记，顺便提出记忆之间的连线、给快要记不清的记忆写大意（一次模型调用）；
3. 攒够一周的日记，写一篇周记；攒够几篇周记、或者换了月份，写一章（各一次调用）；
4. 更新记忆强度：弱到设定值以下的标为模糊（不调用模型）。

日记由她自己的口吻写（系统提示词里有她的核心人格），只写真的发生过的事。模型的输出是数据：
连线的两头、大意的那一条都要是这次给它看过的记忆，程序检查之后才写进去。
调用次数和平时的记忆整理算在一起（[memory] max_calls_per_day）。平时的自动整理要给它留几次（1.19.3）：
以前白天、半夜补整理把次数用光，到了钟点日记就写不成，一连几天都没有日记。

漏了几天（程序没开、次数用完、模型出错）：按天补写，一天一篇，一次睡觉最多补几篇，剩下的下一次接着补（1.19.3）。
日记没写成时，过一阵再试，一天最多试几次。
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ati.core.model_runner import ModelRunner
from ati.core.protocol import ModelOutputError, extract_json_object
from ati.llm.base import LLMMessage, LLMProvider, LLMProviderError, LLMRequest
from ati.memory.consolidation import (
    EMOTION_CHOICES,
    EXTRACTION,
    MemoryConsolidator,
    _meaningful,
    _schemas,
    describe_day,
    render_events,
)
from ati.memory.service import render_diary, render_memory
from ati.memory.store import MemoryRejected, MemoryStore
from ati.settings.manager import MemorySection
from ati.memory.text import topic_units

log = logging.getLogger("ati.memory")

#: agent_state 里：上一次睡觉 {"day": "YYYY-MM-DD", "at": 时间, "summary": 说明}
SLEEP_STATE = "sleep"
#: agent_state 里：日记写到了哪个事件
DIARY_CURSOR = "diary_cursor"
#: 多久看一次是不是该睡了
CHECK_INTERVAL_MS = 10 * 60 * 1000
#: 她正忙的时候，过多久再看
BUSY_RETRY_MS = 60 * 1000
#: 离开很久时提前睡：离上一次睡至少隔这么久
MIN_HOURS_BETWEEN_SLEEPS = 12.0
#: 第一次写日记（以前没写过）时，只看最近这么久的事
FIRST_DIARY_HOURS = 24.0
#: 写日记时最多看多少个事件、给模型的经历最多多少字（太长时留下最近的）
DIARY_EVENTS = 300
DIARY_MATERIAL_CHARS = 12000
#: 一次最多给几条快要记不清的记忆写大意
GIST_BATCH = 20
#: 周记：最早的一篇日记过了这么多天就写；章节：攒够这么多篇周记，或者换了月份且至少有两篇
WEEK_DAYS = 7
CHAPTER_WEEKS = 4
CHAPTER_MIN_WEEKS = 2
#: 平时的自动整理要给「睡一觉」留几次：整理新记忆 1 次、补写日记最多 3 篇、周记 1 次（1.19.3）
SLEEP_RESERVE_CALLS = 5
#: 一次睡觉最多写几篇日记（漏了好几天时，剩下的下一次睡觉接着补）
MAX_DIARIES_PER_SLEEP = 3
#: 补日记时一次最多往后看多少个事件
BACKLOG_EVENTS = 3000
#: 日记没写成（调用次数用完、模型出错）：隔多久再试；一天最多试几次（包括第一次）
DIARY_RETRY_SECONDS = 3600
DIARY_ATTEMPTS = 3

DAY, WEEK, CHAPTER = "day", "week", "chapter"
STEPS = ("extract", DAY, WEEK, CHAPTER, "strength")


class _Item(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ProposedLink(_Item):
    a: int
    b: int
    relation: str


class ProposedGist(_Item):
    memory_id: int
    gist: str


class ProposedQuestion(_Item):
    question: str
    why: str = ""


class DiaryOutput(_Item):
    diary: str = ""
    title: str = ""
    emotion: str = ""
    links: list[ProposedLink] = Field(default_factory=list)
    gists: list[ProposedGist] = Field(default_factory=list)
    questions: list[ProposedQuestion] = Field(default_factory=list)


class SummaryOutput(_Item):
    content: str = ""
    title: str = ""
    memory_ids: list[int] = Field(default_factory=list)


DIARY_FORMAT = """\
==================== 返回格式（程序要求） ====================
只返回一个 JSON 对象，不要输出别的内容：
{"diary": ..., "title": ..., "emotion": ..., "links": [...], "gists": [...]}

- diary：今天的日记（{day}），第一人称，她自己写给自己看的。她自己写成「{self}」，用户写成「{user}」。
  只写下面记录里真的发生过的事和当时的想法；今天没什么可写的就写 ""
- title：给这一天起一个很短的题目，可以写 ""
- emotion：这一天总的情绪，从 {emotions} 里选一个；说不上来就写 ""
- links：记忆之间的关系 [{"a": 编号, "b": 编号, "relation": ...}]，只能用下面列出的记忆编号。
  relation：same_person 说的是同一个第三者（不算{user}，也不算她自己：几乎每条都和他们俩有关，这不算关系）/ same_event 同一件事 /
  cause 前因后果（a 导致了 b）/ same_topic 同一个具体的话题（比如都在说考级）。拿不准就不连
- gists：给「快要记不清的记忆」里的每一条写大意 [{"memory_id": 编号, "gist": 一句很短的话}]；没有这一栏就写 []"""

#: 自主学习开着时，日记格式后面再加这一段（P13）
QUESTIONS_FORMAT = """
- questions：今天的经历里你不懂、想多了解的事（比如{user}提到了而你不知道的东西、你没答上来或拿不准的问题，
  也可以是你自己的兴趣），最多 {n} 个 [{"question": 一句话的问题, "why": 为什么想知道}]；没有就写 []。
  只写上网能查到的公开知识，不写{user}的私事（那些要问{user}本人）。"""

SUMMARY_FORMAT = """\
==================== 返回格式（程序要求） ====================
只返回一个 JSON 对象，不要输出别的内容：
{"content": ..., "title": ..., "memory_ids": [...]}

- content：{what}，第一人称，她自己写成「{self}」，用户写成「{user}」。只根据下面的{source}写，不要添加里面没有的事
- title：{title_rule}
- memory_ids：这段时间最要紧的几条记忆的编号（只能用下面列出的），没有就写 []"""

_WHAT = {
    WEEK: ("这一周的周记：把下面几篇日记压成一段", "日记", "给这一周起一个很短的题目，可以写 \"\""),
    CHAPTER: (
        "人生的一章：把下面几篇周记（和之后的日记）压成一段，像回头看「那段时间」",
        "周记和日记",
        "这一章的名字，像「刚开始用这个窗口的那个月」这样，一句很短的话",
    ),
}


def sleep_day(timestamp: float, sleep_hour: int) -> str:
    """睡觉按哪一天算：过了 sleep_hour 点才算新的一天（凌晨 1 点还算前一天）。"""
    moment = dt.datetime.fromtimestamp(timestamp) - dt.timedelta(hours=sleep_hour)
    return moment.date().isoformat()


def _date(timestamp: float) -> str:
    return time.strftime("%m-%d", time.localtime(timestamp))


class MemorySleep(QObject):
    #: 睡完了：说明
    finished = Signal(str)
    #: 开始睡、睡完、进行到哪一步（「设置」→「记忆」页用）
    status_changed = Signal()

    def __init__(
        self,
        store: MemoryStore,
        settings: MemorySection,
        consolidator: MemoryConsolidator,
        *,
        provider_for: Callable[[], LLMProvider | None],
        prompt: Callable[[], str],
        identity: Callable[[], str | None] = lambda: None,
        agent_idle: Callable[[], bool] = lambda: True,
        last_user_message_at: Callable[[], float | None] = lambda: None,
        growth=None,
        curious: Callable[[], int] = lambda: 0,
        add_question: Callable[[str, str, int | None], str] | None = None,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        """provider_for()：写日记用的模型后端（和「记忆提取」用同一个），None 表示现在不能（例如测试后端）。
        prompt()：写日记的提示词（用户可以在「设置」→「提示词」里改）。identity()：她的核心人格，日记用她的口吻写。"""
        super().__init__(parent)
        self.store = store
        self.settings = settings
        self.consolidator = consolidator
        self._provider_for = provider_for
        self._prompt = prompt
        self._identity = identity
        self._agent_idle = agent_idle
        self._last_user_message_at = last_user_message_at
        self.growth = growth
        #: 自主学习（P13）：每晚最多想几件想了解的事（0 表示不想），以及怎么记下来（返回说明）
        self._curious = curious
        self._add_question = add_question
        if growth is not None:
            growth.finished.connect(self._on_growth)
        self._clock = clock
        self._runner: ModelRunner | None = None
        self._closed = False
        #: 正在睡：还剩哪几步
        self._steps: list[str] | None = None
        self._step = ""
        self._request: tuple[int, str, dict[str, Any]] | None = None
        self._notes: list[str] = []
        self._reason = ""
        self._waiting_extraction = False
        #: 这一次睡觉：日记有没有没写成、写了几篇、是不是在补写前几天的
        self._diary_missed = False
        self._diaries = 0
        self._catching_up = False
        self.last_result = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.check)
        consolidator.finished.connect(self._on_consolidated)
        consolidator.sleep_reserve = self.reserve

    # ---- 什么时候睡 ----

    @property
    def active(self) -> bool:
        return self.settings.enabled and self.settings.consolidate and self.settings.sleep

    @property
    def is_running(self) -> bool:
        return self._steps is not None

    @property
    def step(self) -> str:
        return self._step

    def last(self) -> dict[str, Any]:
        return self.store.get_state(SLEEP_STATE, {}) or {}

    @staticmethod
    def _retry_left(last: dict[str, Any]) -> bool:
        """上一次睡觉日记没写成，并且今天还能再试。"""
        return bool(last.get("diary_pending")) and int(last.get("attempts", 1)) < DIARY_ATTEMPTS

    def reserve(self) -> int:
        """平时的自动整理今天要给睡觉留几次。

        调用次数按日历上的日子算，用今天这份次数的是今天钟点上的那一次睡觉（钟点是 3 点的话，就是今天凌晨 3 点那次）。
        那一次睡完了（日记也写成了），今天剩下的次数就不用再留。"""
        if not self.active:
            return 0
        last = self.last()
        today = dt.date.fromtimestamp(self._clock()).isoformat()
        if last.get("day") == today and not self._retry_left(last):
            return 0
        return min(SLEEP_RESERVE_CALLS, self.settings.max_calls_per_day // 2)

    def schedule_check(self, delay_ms: int = CHECK_INTERVAL_MS) -> None:
        if not self._closed and self.active:
            self._timer.start(max(0, delay_ms))

    def due(self) -> str | None:
        """现在该睡了吗：返回原因，不该睡时为 None。"""
        if not self.active:
            return None
        now = self._clock()
        last = self.last()
        today = sleep_day(now, self.settings.sleep_hour)
        if last.get("day") != today:
            return f"过了 {self.settings.sleep_hour} 点，该睡了"
        if self._retry_left(last) and now - float(last.get("at", 0)) >= DIARY_RETRY_SECONDS:
            return "上一次日记没写成，再试一次"
        quiet = self.settings.sleep_after_quiet_hours
        if quiet > 0 and now - float(last.get("at", 0)) >= MIN_HOURS_BETWEEN_SLEEPS * 3600:
            spoke = self._last_user_message_at()
            if spoke is not None and now - spoke >= quiet * 3600 and self._new_events():
                return f"已经 {quiet:g} 小时没人说话了，先睡一觉"
        return None

    def _new_events(self) -> list[dict[str, Any]]:
        cursor = self.store.get_state(DIARY_CURSOR)
        if cursor is None:
            since = self._clock() - FIRST_DIARY_HOURS * 3600
            events = self.store.events_after(0, limit=100_000)
            return [item for item in events if item["at"] >= since][-DIARY_EVENTS:]
        return self.store.events_after(int(cursor), limit=DIARY_EVENTS)

    @Slot()
    def check(self) -> bool:
        """该睡了、并且她空闲，就开始睡。返回是否开始了。"""
        if self._closed or not self.active or self.is_running:
            return False
        reason = self.due()
        if reason is None:
            self.schedule_check()
            return False
        if not self._agent_idle() or self.consolidator.is_running:
            self.schedule_check(BUSY_RETRY_MS)
            return False
        self.start(reason)
        return True

    def run_now(self) -> str:
        """「记忆」页的「现在睡一觉」：不管是不是到了时间。"""
        if self.is_running:
            return "已经在睡了"
        if self.consolidator.is_running:
            return "正在整理记忆，请稍后再试"
        self.start("用户让她现在睡一觉")
        return "开始睡一觉"

    # ---- 睡觉的几步 ----

    def start(self, reason: str) -> None:
        self._steps = list(STEPS)
        if self.growth is not None:
            self._steps.append("growth")
        self._notes = []
        self._reason = reason
        self._diary_missed = False
        self._diaries = 0
        self._catching_up = False
        log.info("睡一觉：开始（%s）", reason)
        self.status_changed.emit()
        QTimer.singleShot(0, self._advance)

    @Slot()
    def _advance(self) -> None:
        if self._closed or self._steps is None:
            return
        while self._steps:
            self._step = self._steps.pop(0)
            try:
                started = getattr(self, f"_step_{self._step}")()
            except Exception as exc:  # noqa: BLE001 - 一步出错不影响后面几步，也不能让程序停下
                log.exception("睡一觉：%s 这一步出错", self._step)
                self._notes.append(f"{self._step} 出错：{exc}")
                started = False
            self.status_changed.emit()
            if started:
                return  # 等模型回来再接着做
        self._finish()

    def _step_extract(self) -> bool:
        events = self.consolidator.pending(EXTRACTION)
        if not events or not _meaningful(events):
            return False
        if not self.consolidator.calls_left:
            self._notes.append("整理新记忆：今天整理记忆的调用次数已经用完，明天再整理")
            return False
        result = self.consolidator.run_now(EXTRACTION)
        if result != "已开始整理":
            self._notes.append(f"整理新记忆：{result}")
            return False
        self._waiting_extraction = True
        return True

    @Slot(str, str)
    def _on_consolidated(self, kind: str, summary: str) -> None:
        if not self._waiting_extraction or kind != EXTRACTION:
            return
        self._waiting_extraction = False
        self._notes.append(f"整理新记忆：{summary}")
        QTimer.singleShot(0, self._advance)

    def _step_strength(self) -> bool:
        newly, total = self.store.update_strengths()
        self._notes.append(f"记忆强度：这次变模糊 {newly} 条，现在模糊的一共 {total} 条")
        return False

    def _step_growth(self) -> bool:
        return self.growth.nightly()

    def _on_growth(self, note: str) -> None:
        if self.is_running and self._step == "growth":
            self._notes.append("自我认识：" + note)
            QTimer.singleShot(0, self._advance)

    def _diary_events(self) -> tuple[list[dict[str, Any]], int]:
        """这一篇日记写哪些事件：还没写进日记的事里最早的那一天（按睡觉的钟点分天）。

        返回 (那一天的事件, 后面还有几天没写)。都是今天的事时，就是今天到现在的（和以前一样）；
        补写前几天的时候（_catching_up）不写今天。前面没什么可写的日子直接跳过，不调用模型。"""
        cursor = self.store.get_state(DIARY_CURSOR)
        events = self._new_events() if cursor is None else self.store.events_after(int(cursor), limit=BACKLOG_EVENTS)
        hour = self.settings.sleep_hour
        today = sleep_day(self._clock(), hour)
        groups: list[tuple[str, list[dict[str, Any]]]] = []
        for item in events:
            day = sleep_day(item["at"], hour)
            if groups and groups[-1][0] == day:
                groups[-1][1].append(item)
            else:
                groups.append((day, [item]))
        while len(groups) > 1 and not _meaningful(groups[0][1]):
            self.store.set_state(DIARY_CURSOR, groups[0][1][-1]["id"])
            groups.pop(0)
        if not groups or (self._catching_up and groups[0][0] >= today):
            return [], 0
        later = sum(1 for day, _items in groups[1:] if day < today)
        # 一天里的事太多：给模型看最后的那些（和以前一样），但这一天的都算写过了
        return groups[0][1], later

    def _step_day(self) -> bool:
        events, later = self._diary_events()
        if self._catching_up and not events:
            return False
        meaningful = bool(events) and _meaningful(events)
        fading = [] if self._catching_up else self.store.fading_without_gist(GIST_BATCH)
        if not meaningful and not fading:
            if events:
                self.store.set_state(DIARY_CURSOR, events[-1]["id"])
            self._notes.append("日记：今天没有什么可写的")
            return False
        now = self._clock()
        since = float(self.last().get("at", 0)) or (now - FIRST_DIARY_HOURS * 3600)
        new_memories = self.store.memories_since(since, limit=40)
        topic = "\n".join(message["text"] for item in events[-DIARY_EVENTS:] for message in item["messages"])
        shown_ids = {row["id"] for row in new_memories} | {row["id"] for row in fading}
        older = [
            row for row in self.store.search_memories(topic, limit=15, max_chars=3000, touch=False, include_important=False)
            if row["id"] not in shown_ids
        ] if topic_units(topic) else []
        material = render_events(events) if meaningful else ""
        if len(material) > DIARY_MATERIAL_CHARS:
            material = "（更早的部分略去）\n" + material[-DIARY_MATERIAL_CHARS:]
        render = lambda rows: "\n".join(render_memory(row, blur=False) for row in rows) or "（没有）"  # noqa: E731
        parts = [
            "今天的经历（按时间顺序）：\n" + (material or "（今天没有什么事）"),
            "今天新记下的记忆：\n" + render(new_memories),
            "相关的旧记忆：\n" + render(older),
            "快要记不清的记忆（给每一条写大意）：\n" + render(fading),
        ]
        period = (events[0]["at"], events[-1]["at"]) if events else (since, now)
        context = {
            "events": events,
            "allowed": shown_ids | {row["id"] for row in older},
            "fading": {row["id"] for row in fading},
            "period": period,
            "write_diary": meaningful,
            "later": later if meaningful else 0,
        }
        curious = self._curious() if self._add_question is not None and meaningful else 0
        context["curious"] = curious
        diary_format = DIARY_FORMAT
        if curious > 0:
            diary_format += QUESTIONS_FORMAT.replace("{n}", str(curious))
        # 日记是哪一天的：那一天第一件事的日子（凌晨 3 点写的日记写的是前一天，补写的写的是那一天）
        day = describe_day(period[0] if events else now)
        system = self._system(diary_format.replace("{day}", day).replace("{emotions}", EMOTION_CHOICES))
        started = self._ask(DAY, system, "\n\n".join(parts), DiaryOutput, context)
        if started:
            self._diaries += 1
        elif meaningful:
            self._diary_missed = True
        return started

    def _step_week(self) -> bool:
        last_week = self.store.diary_entries(WEEK, limit=1)
        after = last_week[0]["period_end"] if last_week else None
        days = sorted(self.store.diary_entries(DAY, after=after, limit=60), key=lambda row: row["period_start"])
        if not days:
            return False
        waited = self._clock() - days[0]["period_start"]
        # 一周只有一篇日记时，周记就是把它再抄一遍：再等等，等到两周还是只有一篇再写
        if waited < WEEK_DAYS * 86400 or (len(days) < 2 and waited < 2 * WEEK_DAYS * 86400):
            return False
        days = days[:14]
        return self._summary(WEEK, days)

    def _step_chapter(self) -> bool:
        last_chapter = self.store.diary_entries(CHAPTER, limit=1)
        after = last_chapter[0]["period_end"] if last_chapter else None
        weeks = sorted(self.store.diary_entries(WEEK, after=after, limit=60), key=lambda row: row["period_start"])
        if not weeks:
            return False
        month_changed = dt.date.fromtimestamp(weeks[0]["period_start"]).month != dt.date.fromtimestamp(self._clock()).month
        if len(weeks) < CHAPTER_WEEKS and not (month_changed and len(weeks) >= CHAPTER_MIN_WEEKS):
            return False
        weeks = weeks[:8]
        days = sorted(
            self.store.diary_entries(DAY, after=weeks[-1]["period_end"], limit=14), key=lambda row: row["period_start"]
        )
        return self._summary(CHAPTER, weeks + days)

    def _summary(self, level: str, entries: list[dict[str, Any]]) -> bool:
        start, end = entries[0]["period_start"], entries[-1]["period_end"]
        key = [
            row for row in self.store.memories(limit=1000)
            if start <= row["created_at"] <= end and (row["importance"] >= 4 or (row["emotion_intensity"] or 0) >= 0.6)
        ][:30]
        what, source, title_rule = _WHAT[level]
        system = self._system(
            SUMMARY_FORMAT.replace("{what}", what).replace("{source}", source).replace("{title_rule}", title_rule)
        )
        parts = [
            f"{_date(start)} 到 {_date(end)} 写过的：\n" + "\n\n".join(render_diary(row) for row in entries),
            "这段时间要紧的记忆：\n" + ("\n".join(render_memory(row, blur=False) for row in key) or "（没有）"),
        ]
        context = {"period": (start, end), "allowed": {row["id"] for row in key}}
        return self._ask(level, system, "\n\n".join(parts), SummaryOutput, context)

    def _system(self, format_text: str) -> str:
        text = format_text.replace("{self}", self.settings.self_name).replace("{user}", self.settings.user_name)
        identity = (self._identity() or "").strip()
        prompt = self._prompt().strip()
        return "\n\n".join(part for part in (identity, prompt, text) if part)

    def _ask(self, level: str, system: str, material: str, model: type[BaseModel], context: dict[str, Any]) -> bool:
        if not self.consolidator.calls_left:
            self._notes.append(f"{level}：今天整理记忆的调用次数已经用完，明天再写")
            return False
        try:
            provider = self._provider_for()
        except LLMProviderError as exc:
            self._notes.append(f"写日记用的模型后端无法使用：{exc}")
            return False
        if provider is None:
            self._notes.append("现在的模型后端不能用来写日记（测试后端不是模型）")
            return False
        if self._runner is None:
            self._runner = ModelRunner(provider, self)
            self._runner.succeeded.connect(self._on_succeeded)
            self._runner.failed.connect(self._on_failed)
        else:
            self._runner.set_provider(provider)
        schema, strict = _schemas(model)
        request = LLMRequest(
            messages=[LLMMessage(role="system", content=system), LLMMessage(role="user", content=material)],
            response_schema=schema,
            strict_schema=strict,
            schema_name=f"sleep_{level}",
            trace={"event": f"memory_sleep_{level}"},
        )
        self.consolidator.count_call()
        request_id = self._runner.submit(request)
        self._request = (request_id, level, context)
        log.info("睡一觉：写%s（后端 %s）", {DAY: "日记", WEEK: "周记", CHAPTER: "章节"}[level], provider.describe())
        return True

    @Slot(int, object)
    def _on_succeeded(self, request_id: int, response) -> None:
        if self._request is None or self._request[0] != request_id:
            return
        _id, level, context = self._request
        self._request = None
        try:
            note = self.apply(level, context, response.text)
        except ModelOutputError as exc:
            note = f"模型的输出无法使用：{exc}"
            if level == DAY and context.get("write_diary"):
                self._diary_missed = True
        else:
            if (
                level == DAY and context.get("later", 0) > 0 and self._diaries < MAX_DIARIES_PER_SLEEP
                and self._steps is not None
            ):
                # 前几天还有没写的：接着补下一天（周记、章节等补完再看）
                self._catching_up = True
                self._steps.insert(0, DAY)
        self._notes.append(note)
        QTimer.singleShot(0, self._advance)

    @Slot(int, object)
    def _on_failed(self, request_id: int, error: LLMProviderError) -> None:
        if self._request is None or self._request[0] != request_id:
            return
        _id, level, _context = self._request
        self._request = None
        self._notes.append(f"{level}：模型调用失败：{error}")
        if level == DAY:
            self._diary_missed = True
            # 日记没写成：后面的周记、章节也等明天
            self._steps = [step for step in (self._steps or []) if step not in (WEEK, CHAPTER)]
        QTimer.singleShot(0, self._advance)

    def apply(self, level: str, context: dict[str, Any], text: str) -> str:
        """检查模型的输出，写进去。返回说明。整体无法解析时抛出 ModelOutputError。"""
        data = extract_json_object(text)
        if not isinstance(data, dict):
            raise ModelOutputError("输出不是 JSON 对象")
        start, end = context["period"]
        if level == DAY:
            return self._apply_day(data, context, start, end)
        try:
            output = SummaryOutput.model_validate(data)
        except ValidationError as exc:
            raise ModelOutputError(f"格式不对：{exc.errors()[0]['msg']}") from exc
        name = {WEEK: "周记", CHAPTER: "章节"}[level]
        if not output.content.strip():
            return f"{name}：模型没有写"
        ids = [i for i in output.memory_ids if i in context["allowed"]]
        try:
            diary_id = self.store.add_diary(
                level, output.content, period_start=start, period_end=end, title=output.title, memory_ids=ids
            )
        except MemoryRejected as exc:
            return f"{name}没有采用：{exc}"
        return f"写了{name} #{diary_id}（{_date(start)} 到 {_date(end)}）"

    def _apply_day(self, data: dict[str, Any], context: dict[str, Any], start: float, end: float) -> str:
        diary = str(data.get("diary") or "").strip()
        problems: list[str] = []
        links = gists = 0
        for raw in data.get("links") or []:
            try:
                link = ProposedLink.model_validate(raw)
            except ValidationError:
                problems.append("有一条连线格式不对")
                continue
            if link.a not in context["allowed"] or link.b not in context["allowed"]:
                problems.append(f"连线 #{link.a}–#{link.b} 用了没给它看过的记忆")
                continue
            if link.relation == "later_known":
                problems.append("「后来知道」只在取代旧记忆时由程序连上")
                continue
            try:
                links += self.store.add_link(link.a, link.b, link.relation, origin="sleep")
            except MemoryRejected as exc:
                problems.append(str(exc))
        for raw in data.get("gists") or []:
            try:
                gist = ProposedGist.model_validate(raw)
            except ValidationError:
                problems.append("有一条大意格式不对")
                continue
            if gist.memory_id not in context["fading"]:
                problems.append(f"大意 #{gist.memory_id} 不是快要记不清的那几条")
                continue
            gists += self.store.set_gist(gist.memory_id, gist.gist)
        parts = []
        if diary and context["write_diary"]:
            try:
                diary_id = self.store.add_diary(
                    DAY, diary, period_start=start, period_end=end, title=str(data.get("title") or ""),
                    emotion=str(data.get("emotion") or ""),
                )
                parts.append(f"写了日记 #{diary_id}（{_date(end)}）")
            except MemoryRejected as exc:
                problems.append(f"日记没有采用：{exc}")
        elif context["write_diary"]:
            parts.append("模型觉得今天没什么可写")
        if context["events"]:
            self.store.set_state(DIARY_CURSOR, context["events"][-1]["id"])
        parts.append(f"新连线 {links} 条，补了大意 {gists} 条")
        curious = context.get("curious", 0)
        if curious > 0 and self._add_question is not None:
            source = context["events"][-1]["id"] if context["events"] else None
            added = 0
            for raw in (data.get("questions") or [])[:curious]:
                try:
                    item = ProposedQuestion.model_validate(raw)
                except ValidationError:
                    problems.append("有一件想了解的事格式不对")
                    continue
                outcome = self._add_question(item.question, item.why, source)
                if outcome == "added":
                    added += 1
                elif outcome != "duplicate":
                    problems.append(outcome)
            parts.append(f"想了解的事新记下 {added} 件")
        for problem in problems[:5]:
            log.info("睡一觉：没有采用：%s", problem)
        if problems:
            parts.append(f"没有采用 {len(problems)} 处")
        return "，".join(parts)

    def _finish(self) -> None:
        now = self._clock()
        summary = "；".join(self._notes) or "没有要做的"
        day = sleep_day(now, self.settings.sleep_hour)
        state: dict[str, Any] = {"day": day, "at": now, "summary": summary}
        if self._diary_missed:
            # 日记没写成：过一阵再试（见 due）。同一天里第几次没写成
            last = self.last()
            tried = int(last.get("attempts", 1)) + 1 if last.get("day") == day and last.get("diary_pending") else 1
            state.update(diary_pending=True, attempts=tried)
            if tried < DIARY_ATTEMPTS:
                summary += f"（日记没写成，{DIARY_RETRY_SECONDS // 60} 分钟后再试）"
                state["summary"] = summary
        self.store.set_state(SLEEP_STATE, state)
        self._steps = None
        self._step = ""
        self.last_result = summary
        log.info("睡一觉：结束（%s）", summary)
        self.finished.emit(summary)
        self.status_changed.emit()
        self.schedule_check()

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
        self._steps = None
        if self._runner is not None:
            self._runner.shutdown()
