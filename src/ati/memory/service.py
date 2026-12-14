"""MemoryService：角色核心和记忆库之间的一层。

- 每一轮结束时把它保存进数据库（事件、双方的文字、动作结果）；
- 执行 remember / recall / finish_task 三个动作；
- 每次做决定之前，挑出要附在事件前面的内容：相关的长期记忆（连同联想到的）、还没做完的事（带着日子）、
  相关的日记、上一次运行最后的交流。很久没想起的记忆变模糊了，只给大意（见 ati.memory.dynamics）。

只在 GUI 主线程中使用。
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from ati.core.conversation import Turn
from ati.core.events import USER_MESSAGE
from ati.core.scheduler import format_duration
from ati.memory.actions import (
    FinishTaskParams,
    RecallData,
    RecalledDiary,
    RecalledMemory,
    RecalledMessage,
    RecalledTask,
    RememberData,
    RememberParams,
)
from ati.memory.dynamics import EMOTIONS
from ati.memory.retrieval import describe_reason
from ati.memory.store import (
    remembered_details,
    CATEGORIES,
    DIARY_LEVELS,
    KINDS,
    LINK_RELATIONS,
    STATUSES,
    MemoryRejected,
    MemoryStore,
    date_start,
    day_start,
)

log = logging.getLogger("ati.memory")

MEMORIES_TITLE = "相关的长期记忆"
TASKS_TITLE = "还没做完的事"
PREVIOUS_TITLE = "上一次程序运行"
DIARY_TITLE = "你写过的日记"
#: 模糊了的记忆后面加的话
BLURRED_MARK = "（记不太清了，只记得个大概）"

#: 每次附上的长期记忆：最多几条、合计最多多少字
CONTEXT_MEMORY_LIMIT = 8
#: 保存过的轮里，还记得「它是哪个事件」的最近几轮
RECORDED_TURNS_KEPT = 8
CONTEXT_MEMORY_CHARS = 1500
#: 附上几条还没做完的事
CONTEXT_TASK_LIMIT = 10
#: 这次运行刚开始时，附上上一次运行最后的几条交流
PREVIOUS_MESSAGES = 10
#: 这次运行里已经有这么多轮交流之后，就不再附上上一次运行的交流（也不再附上最近的一篇日记）
PREVIOUS_UNTIL_TURNS = 4
#: 联想：每次顺带想起几条
CONTEXT_ASSOCIATIONS = 2
#: 附上几篇相关的日记、合计最多多少字
CONTEXT_DIARY_LIMIT = 2
CONTEXT_DIARY_CHARS = 1200
#: 刚开始运行时附上最近一篇日记：只要它是这么多天以内写的
RECENT_DIARY_DAYS = 2

_ROLE_NAMES = {"user": "用户", "character": "你"}


def _date(timestamp: float | None) -> str:
    return time.strftime("%m-%d", time.localtime(timestamp)) if timestamp else ""


def _datetime(timestamp: float | None) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(timestamp)) if timestamp else "?"


def remembered_text(row: dict[str, Any], *, blur: bool = True) -> tuple[str, bool]:
    """她现在记得的样子：(文字, 是不是模糊了)。模糊了的只有大意；还没有大意的照旧给原文，但标上记不太清。"""
    if blur and row.get("blurred_at"):
        return (row.get("gist") or row["content"]), True
    return row["content"], False


def emotion_text(row: dict[str, Any]) -> str:
    emotion = row.get("emotion") or ""
    return EMOTIONS.get(emotion, "") if emotion and (row.get("emotion_intensity") or 0) >= 0.3 else ""


def via_text(row: dict[str, Any]) -> str:
    via = row.get("recall_via")
    if not via:
        return ""
    origin, relation = via
    return f"#{origin}·{LINK_RELATIONS.get(relation, relation)}"


def render_memory(row: dict[str, Any], conflicts: list[int] = (), *, blur: bool = True) -> str:
    """一条记忆给模型看的样子。blur：模糊了的只给大意（整理记忆时给原文）。"""
    label = f"{CATEGORIES.get(row['category'], row['category'])}·{KINDS.get(row['kind'], row['kind'])}"
    feeling = emotion_text(row)
    if feeling:
        label += f"·{feeling}"
    text, blurred = remembered_text(row, blur=blur)
    line = f"- #{row['id']}（{label}·可信度 {row['confidence']:.1f}·{_date(row['created_at'])}）{text}"
    if blurred:
        line += BLURRED_MARK
    via = via_text(row)
    if via:
        line += f"（由 {via} 联想到）"
    if row["status"] == "disputed":
        others = "、".join(f"#{other}" for other in conflicts)
        line += f"（{STATUSES['disputed']}" + (f"：和 {others} 矛盾" if others else "") + "）"
    return line


def due_text(task: dict[str, Any], now: float | None = None) -> str:
    """事项的日子：「（定在 12-09）」「（定在今天 12-05）」「（定在 12-03，已经过了）」。没有日子时为空。"""
    due = task.get("due_at")
    if not due:
        return ""
    today = day_start(time.time() if now is None else now)
    day = _date(due)
    if day_start(due) == today:
        return f"（定在今天 {day}）"
    if due < today:
        return f"（定在 {day}，已经过了）"
    return f"（定在 {day}）"


def period_text(row: dict[str, Any]) -> str:
    start, end = _date(row["period_start"]), _date(row["period_end"])
    return start if start == end else f"{start} 到 {end}"


def render_diary(row: dict[str, Any]) -> str:
    title = f"「{row['title']}」" if row.get("title") else ""
    return f"[{DIARY_LEVELS.get(row['level'], row['level'])}·{period_text(row)}]{title}\n{row['content']}"


def _reason(row: dict[str, Any]) -> str:
    via = row.get("recall_via")
    if via is not None:
        return f"由 #{via[0]} 联想"
    return describe_reason(row.get("recall_literal", 0.0), row.get("recall_cosine"))


def _log_recalled(what: str, rows: list[dict[str, Any]]) -> None:
    """日志里写下想起了哪几条、为什么（意思和字面的分数）。"""
    if rows:
        log.info(
            "%s %d 条记忆：%s",
            what,
            len(rows),
            "，".join(f"#{row['id']}（{_reason(row)}）" for row in rows),
        )


class MemoryService:
    def __init__(
        self,
        store: MemoryStore,
        *,
        current_turn: Callable[[], Turn | None] = lambda: None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self._current_turn = current_turn
        self._clock = clock
        #: 这次运行里已经提前登记过事件的轮：轮的编号 → 事件 ID
        self.other_body = None
        self._event_ids: dict[int, int] = {}
        #: 最近保存过的几轮：(轮的编号, 开始的时间) → 事件 ID。情绪这些在一轮保存之后才来问「这一轮是哪个事件」；
        #: 1.19.2 之前保存完就不记得了，再问会另外登记一个空的事件——每一轮都多出一件空的事，
        #: 「攒够几件就整理」快了一倍。
        self._recorded: dict[tuple[int, float], int] = {}

    # ---- 保存 ----

    def event_for(self, turn: Turn) -> int:
        """这一轮在数据库里的事件 ID；还没登记就先登记。"""
        event_id = self._event_ids.get(turn.number)
        if event_id is None:
            event_id = self._recorded.get((turn.number, turn.at))  # 已经保存过的一轮：就是保存时的那个事件
            if event_id is not None:
                return event_id
            event_id = self.store.record_event(turn.event, remembered_details(turn), at=turn.at, turn=turn.number)
            self._event_ids[turn.number] = event_id
        return event_id

    def forget_pending_events(self) -> None:
        """记忆从备份恢复了：提前登记过的事件已经不在数据库里，这一轮结束时重新登记。"""
        self._event_ids.clear()
        self._recorded.clear()

    def record_turn(self, turn: Turn) -> int | None:
        """一轮结束了：保存它。出错时只记日志，不影响角色继续活动。"""
        try:
            event_id = self.store.record_turn(turn, event_id=self._event_ids.pop(turn.number, None))
            self._recorded[(turn.number, turn.at)] = event_id
            while len(self._recorded) > RECORDED_TURNS_KEPT:
                del self._recorded[next(iter(self._recorded))]
            return event_id
        except Exception:  # noqa: BLE001 - 保存失败不能让程序停下
            log.exception("保存第 %d 轮到记忆数据库时出错", turn.number)
            return None

    # ---- 动作 ----

    def _source(self) -> tuple[Turn, int]:
        turn = self._current_turn()
        if turn is None:
            raise MemoryRejected("现在没有正在进行的事件，无法确定这条记忆的来源")
        return turn, self.event_for(turn)

    def remember(self, params: RememberParams) -> RememberData:
        turn, source = self._source()
        if params.kind == "user_stated" and not (turn.event == USER_MESSAGE and turn.texts):
            raise MemoryRejected("只有在回应用户消息的时候，才能把一件事记为「用户明确告知」")
        if params.category == "task":
            due_at = None
            if params.due:
                try:
                    day = dt.date.fromisoformat(params.due)
                except ValueError as exc:
                    raise MemoryRejected(f"日子写得不对：{params.due}") from exc
                if day < dt.date.fromtimestamp(self._clock()):
                    raise MemoryRejected(f"日子 {params.due} 已经过去了")
                due_at = date_start(day)
            result = self.store.add_task(params.content, source_event_id=source, origin="remember", due_at=due_at)
            saved_as = "task"
        else:
            result = self.store.add_memory(
                category=params.category,
                kind=params.kind,
                content=params.content,
                source_event_id=source,
                origin="remember",
                importance=params.importance,
                confidence=params.confidence,
                conflicts_with=params.conflicts_with,
                replaces=params.replaces,
                emotion=params.emotion,
                emotion_intensity=params.emotion_intensity,
                gist=params.gist,
            )
            saved_as = "memory"
        log.info("角色用 remember 记下了%s #%d（%s）", "事项" if saved_as == "task" else "记忆", result.memory_id, result.outcome)
        return RememberData(id=result.memory_id, saved_as=saved_as, outcome=result.outcome, note=result.note)

    def recall(
        self,
        query: str,
        limit: int,
        semantic: Mapping[int, float] | None = None,
        weights=None,
        *,
        diary_semantic: Mapping[int, float] | None = None,
    ) -> RecallData:
        """semantic、diary_semantic：按意思想起来时每条记忆、每篇日记和 query 的相似度（见 ati.memory.semantic）；
        没有时只按字面。模糊了的记忆只给大意。"""
        memories = self.store.search_memories(
            query,
            limit=limit,
            max_chars=4000,
            include_important=False,
            semantic=semantic,
            weights=weights,
            associate=CONTEXT_ASSOCIATIONS,
        )
        _log_recalled("recall 查到了", memories)
        messages = self.store.search_messages(query, limit=limit)
        tasks = self.store.recall_tasks(query, limit=limit)
        diary = self.store.search_diary(query, limit=3, max_chars=3000, semantic=diary_semantic, weights=weights)
        recalled = []
        for row in memories:
            text, blurred = remembered_text(row)
            recalled.append(
                RecalledMemory(
                    id=row["id"],
                    category=row["category"],
                    kind=row["kind"],
                    content=text,
                    status=row["status"],
                    confidence=row["confidence"],
                    date=_datetime(row["created_at"]),
                    blurred=blurred,
                    emotion=emotion_text(row),
                    via=via_text(row),
                )
            )
        if self.other_body:
            for at, role, text in self.other_body(query, limit):
                pos = max(0, text.find(query) - 100)
                messages.append({"at": at/1000, "role": role, "text": "【手机上的经历】" + text[pos:pos+800]})
        return RecallData(
            memories=recalled,
            messages=[
                RecalledMessage(time=_datetime(row["at"]), role=row["role"], text=row["text"]) for row in messages
            ],
            tasks=[
                RecalledTask(
                    id=row["id"],
                    content=row["content"],
                    date=_datetime(row["created_at"]),
                    due=_date(row["due_at"]) if row["due_at"] else "",
                )
                for row in tasks
            ],
            diary=[
                RecalledDiary(
                    level=DIARY_LEVELS.get(row["level"], row["level"]),
                    period=period_text(row),
                    title=row["title"],
                    content=row["content"],
                )
                for row in diary
            ],
        )

    def finish_task(self, task_id: int, status: str, note: str = "") -> bool:
        task = self.store.get_task(task_id)
        if task is None:
            return False
        return self.store.finish_task(task_id, status, note)

    # ---- 附在事件前面的内容 ----

    def context_sections(
        self,
        topic: str,
        history: list[Turn],
        semantic: Mapping[int, float] | None = None,
        weights=None,
        *,
        diary_semantic: Mapping[int, float] | None = None,
    ) -> list[tuple[str, str]]:
        sections: list[tuple[str, str]] = []
        try:
            rows = self.store.search_memories(
                topic,
                limit=CONTEXT_MEMORY_LIMIT,
                max_chars=CONTEXT_MEMORY_CHARS,
                semantic=semantic,
                weights=weights,
                associate=CONTEXT_ASSOCIATIONS,
            )
            _log_recalled("这一次想起了", rows)
            if rows:
                sections.append(
                    (MEMORIES_TITLE, "\n".join(render_memory(row, self.store.conflicts_of(row["id"])) for row in rows))
                )
            tasks = self.store.open_tasks(limit=CONTEXT_TASK_LIMIT)
            if tasks:
                now = self._clock()
                sections.append(
                    (
                        TASKS_TITLE,
                        "\n".join(
                            f"- #{task['id']} {task['content']}{due_text(task, now)}（{_date(task['created_at'])} 记下）"
                            for task in tasks
                        ),
                    )
                )
            diary = self._diary_text(topic, history, diary_semantic, weights)
            if diary:
                sections.append((DIARY_TITLE, diary))
            if len(history) < PREVIOUS_UNTIL_TURNS:
                previous = self._previous_session_text()
                if previous:
                    sections.append((PREVIOUS_TITLE, previous))
        except Exception:  # noqa: BLE001 - 读不出记忆也要能继续做决定
            log.exception("读取记忆时出错，这一次不附上记忆")
        return sections

    def _diary_text(self, topic: str, history: list[Turn], semantic, weights) -> str:
        """和话题有关的日记；这次运行刚开始时，再加上最近的一篇日记（两天以内写的）。"""
        chosen = self.store.search_diary(
            topic, limit=CONTEXT_DIARY_LIMIT, max_chars=CONTEXT_DIARY_CHARS, semantic=semantic, weights=weights
        ) if topic.strip() else []
        if len(history) < PREVIOUS_UNTIL_TURNS:
            latest = self.store.diary_entries("day", limit=1)
            if latest and self._clock() - latest[0]["period_end"] <= RECENT_DIARY_DAYS * 86400:
                if all(row["id"] != latest[0]["id"] for row in chosen):
                    chosen.insert(0, latest[0])
        if chosen:
            log.info("这一次想起了 %d 篇日记：%s", len(chosen), "，".join(f"#{row['id']}" for row in chosen))
        return "\n\n".join(render_diary(row) for row in chosen)

    def _previous_session_text(self) -> str:
        previous = self.store.previous_session()
        if previous is None:
            return ""
        now = self._clock()
        ended = previous["ended_at"]
        lines = [
            f"开始于 {_datetime(previous['started_at'])}，"
            + (f"结束于 {_datetime(ended)}（{format_duration(max(0.0, now - ended))}前）。" if ended else "没有正常结束（可能是程序被强行关闭了）。")
        ]
        messages = self.store.recent_messages(PREVIOUS_MESSAGES, before_session=self.store.session_id)
        if messages:
            lines.append("那之前最后的交流：")
            for message in messages:
                unfinished = "" if message["complete"] else "（没打完就被打断了）"
                lines.append(f"[{_datetime(message['at'])}] {_ROLE_NAMES.get(message['role'], message['role'])}：{message['text']}{unfinished}")
        return "\n".join(lines)


__all__ = ["MemoryService", "FinishTaskParams"]
