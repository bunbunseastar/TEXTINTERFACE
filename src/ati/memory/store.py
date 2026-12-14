"""记忆库：保存真实发生过的事，管理长期记忆和未完成的事项。

分类（对应项目书的六类记忆）：

    核心人格      characters/ 下的文件，用户维护。程序和角色都只读，不进数据库。
    情景记忆      category = episodic     发生过的具体事件
    语义记忆      category = semantic     关于用户、世界和自己的事实（允许修正）
    程序性记忆    category = procedural   怎样使用窗口和工具的经验（允许积累）
    关系记忆      category = relational   互动经历和逐渐形成的关系认知（允许更新）
    工作记忆      pending_tasks + agent_state + 本次运行的近期对话（短期维护）

每条长期记忆都写明来源事件、时间、类别、可信度、有效状态，以及它属于哪一种：
用户明确告知（user_stated）、实际发生（observed）、角色推测（inferred）、自己形成的经验（experience）。

保存长期记忆时程序做的检查：

- 来源事件必须真实存在于数据库里——不能凭空制造经历；
- 内容长度、类别、种类、重要程度、可信度必须合法；
- 和已有记忆几乎一样时不新增，而是记一次「又被提起」（去重）；
- 标明和哪条记忆矛盾时，两条都保留并标记为「有争议」，不直接覆盖；
- 要取代旧记忆时，只有「用户明确告知」可以取代任何记忆，其他情况只能取代推测和经验，
  并且新的可信度不能更低；不满足时改为标记矛盾。

只在 GUI 主线程中使用。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from ati.memory.database import MemoryDatabase
from ati.memory.dynamics import (
    DEFAULT_BLUR_BELOW,
    MENTION_GAIN,
    ASSOCIATE_GAIN,
    RECALL_GAIN,
    clamp_intensity,
    initial_stability,
    normalize_emotion,
    reinforced_stability,
    retention,
    stability_of,
)
from ati.memory.retrieval import LITERAL_ONLY, RecallWeights, relevance
from ati.memory.text import coverage, grams, similarity, topic_units

log = logging.getLogger("ati.memory")

CATEGORIES = {
    "episodic": "情景记忆",
    "semantic": "语义记忆",
    "procedural": "程序性记忆",
    "relational": "关系记忆",
}
KINDS = {
    "user_stated": "用户明确告知",
    "observed": "实际发生",
    "inferred": "角色推测",
    "experience": "自己形成的经验",
    "learned": "自己学来的（有出处）",
    "opinion": "自己的看法",
}
STATUSES = {"active": "有效", "disputed": "有争议", "superseded": "已被取代", "invalid": "已失效"}
ORIGINS = ("extraction", "reflection", "remember", "user", "learning")
#: 推测、经验、学来的、看法可以被新的记忆取代；用户明确告知的和实际发生的只能由用户明确告知的取代
_REPLACEABLE_KINDS = ("inferred", "experience", "learned", "opinion")

MIN_CONTENT = 2
MAX_CONTENT = 500
MAX_TASK = 300
#: 相似度达到这个值就算重复
DUPLICATE_THRESHOLD = 0.85
#: 检索：相关性为 0 的记忆，重要程度至少这么高才会被带上
ALWAYS_RELEVANT_IMPORTANCE = 5
#: 检索：时间衰减的半衰期（天）
RECENCY_HALF_LIFE_DAYS = 30.0
#: 大意最多多少字
MAX_GIST = 120
#: 两条记忆之间的关系（P10）
LINK_RELATIONS = {
    "same_person": "同一个人",
    "same_event": "同一件事",
    "cause": "前因后果",
    "same_topic": "同一个话题",
    "later_known": "后来知道",
}
#: 没有方向的关系：存的时候小的编号在前
_SYMMETRIC_RELATIONS = ("same_person", "same_event", "same_topic")
#: 联想：从排在最前面的几条记忆出发
ASSOCIATE_FROM = 3
#: 日记的三层
DIARY_LEVELS = {"day": "日记", "week": "周记", "chapter": "章节"}
MAX_DIARY = 4000
MAX_DIARY_TITLE = 60


#: edit_task 的 due_at 不传时：不改日子
KEEP = object()


def day_start(timestamp: float) -> float:
    """某个时间所在那一天（本地时间）0 点的时间。"""
    moment = dt.datetime.fromtimestamp(timestamp)
    return dt.datetime.combine(moment.date(), dt.time()).timestamp()


def date_start(day: dt.date) -> float:
    return dt.datetime.combine(day, dt.time()).timestamp()


class MemoryRejected(ValueError):
    """记忆没有通过检查，没有保存。"""


@dataclass(frozen=True)
class AddResult:
    memory_id: int
    #: added 新增 / duplicate 和已有记忆重复（memory_id 是那条已有的）
    outcome: str
    note: str = ""


#: 事件说明里她听到的话前面的标记
HEARD_PREFIX = "听到："


def remembered_details(turn: Any) -> list[str]:
    """一轮记进记忆库的事件说明：程序写的事实，加上她听到的话（P25，两个角色时才有）。"""
    return [*turn.details, *(f"{HEARD_PREFIX}{line}" for line in getattr(turn, "heard", ()))]


def _now() -> float:
    return time.time()


def _clean(text: str) -> str:
    return " ".join(str(text).split())


#: 用户在「设置」窗口里改过的记忆和事项，说明里写这句
USER_EDITED_NOTE = "用户在「设置」窗口里修改过"


def _check_memory(*, category: str, kind: str, content: str, importance: Any, confidence: Any) -> None:
    if category not in CATEGORIES:
        raise MemoryRejected(f"不认识的记忆类别：{category}（可以用 {'、'.join(CATEGORIES)}）")
    if kind not in KINDS:
        raise MemoryRejected(f"不认识的记忆种类：{kind}（可以用 {'、'.join(KINDS)}）")
    if not MIN_CONTENT <= len(content) <= MAX_CONTENT:
        raise MemoryRejected(f"记忆内容的长度必须在 {MIN_CONTENT} 到 {MAX_CONTENT} 个字之间")
    if not isinstance(importance, int) or isinstance(importance, bool) or not 1 <= importance <= 5:
        raise MemoryRejected("重要程度必须是 1 到 5 的整数")
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
        raise MemoryRejected("可信度必须在 0 到 1 之间")


#: 在窗口里放东西的互动动作（聊天记录里要显示）
_INTERACTIVE_ACTIONS = ("offer_choices", "draw_picture")
_INTERACTIVE_SQL = ", ".join(f"'{name}'" for name in _INTERACTIVE_ACTIONS)
#: 聊天记录里照着写出来的窗口动作，和记下来的实际结果（1.12.8）
KEPT_RESULTS: dict[str, tuple[str, ...]] = {
    "resize_window": ("width", "height", "clamped"),
    "move_window": ("x", "y"),
    "set_opacity": ("opacity",),
    "wiggle": ("kind", "times"),
    "bump_window": ("to", "pushed"),
    "squeeze_window": ("to", "pushed", "shrunk"),
    "stick_to_window": ("to", "already"),
    "unstick_window": ("was_stuck",),
    "drag_other_window": ("to", "pushed"),
    "pop_out": ("mode", "width", "height", "seconds"),
    "pop_back": ("went_back",),
    "pin_window": ("on", "changed"),
    "sway_to_music": ("style", "amplitude", "switched"),
    "stop_swaying": ("was_swaying",),
    "note_song": ("title", "feeling", "words"),
    "control_music": ("command", "pressed", "confirmed"),
    "minimize": ("changed",),
    "restore": ("changed",),
    "hide_window": ("changed",),
    "show_window": ("changed",),
    "shout": ("size",),
    "go_to_sleep": ("minutes", "until", "already_asleep"),
}
#: 只为整理记忆留下的动作结果（不放回窗口）：她读文件时拿到的摘录，读完以后要合成一份读书笔记
KEPT_FOR_MEMORY: dict[str, tuple[str, ...]] = {
    "read_file": ("kind", "title", "part", "parts", "summary", "description"),
}
_SHOWN_ACTIONS = _INTERACTIVE_ACTIONS + tuple(KEPT_RESULTS) + ("set_font_size", "set_text_color")
_SHOWN_SQL = ", ".join(f"'{name}'" for name in _SHOWN_ACTIONS)
#: 一条话也没有时，放回窗口的东西从这几种动作里取
_WINDOW_CONTENT_SQL = ", ".join(f"'{name}'" for name in _INTERACTIVE_ACTIONS + ("shout",))


def _day_range(day: str) -> tuple[float, float]:
    """本地日期 YYYY-MM-DD → 那一天从几点到几点（时间戳）。按范围查能用上时间的索引，不用把每一行都换算成日期。"""
    try:
        start = dt.datetime.fromisoformat(day)
    except ValueError:
        return 0.0, 0.0
    return start.timestamp(), (start + dt.timedelta(days=1)).timestamp()


def _message_item(row: Mapping[str, Any]) -> dict[str, Any]:
    return {"kind": "message", "at": row["at"], "role": row["role"], "text": row["text"], "complete": bool(row["complete"])}


def _params_of(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        params = json.loads(row["params"] or "{}")
    except (ValueError, TypeError):
        return {}
    return params if isinstance(params, dict) else {}


def _interaction_item(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """动作记录里的一次选项或画图 → 聊天记录里的一项。参数读不出来的跳过。"""
    try:
        params = json.loads(row["params"] or "{}")
    except ValueError:
        return None
    if not isinstance(params, dict):
        return None
    if row["action"] == "offer_choices":
        options = params.get("options")
        if isinstance(options, list) and options:
            return {"kind": "choices", "at": row["at"], "options": [str(option) for option in options]}
        return None
    rows, colors = params.get("rows"), params.get("colors")
    if isinstance(rows, list) and isinstance(colors, list) and rows and colors:
        return {
            "kind": "picture", "at": row["at"], "rows": [str(r) for r in rows], "colors": [str(c) for c in colors],
            "label": str(params.get("label") or ""), "clickable": bool(params.get("clickable")),
        }
    return None


class MemoryStore:
    def __init__(self, db: MemoryDatabase, *, clock: Callable[[], float] = _now) -> None:
        if db.conn is None:
            db.open()
        self.db = db
        self._clock = clock
        self.session_id: int | None = None
        #: 强度低于这个就变模糊（[memory] blur_below，程序启动和改设置时设定）
        self.blur_below = DEFAULT_BLUR_BELOW

    @property
    def conn(self):
        assert self.db.conn is not None, "记忆数据库没有打开"
        return self.db.conn

    def transaction(self):
        return _Transaction(self.conn)

    _tx = transaction

    # ---- 运行 ----

    def start_session(self, provider: str = "") -> int:
        cursor = self.conn.execute(
            "INSERT INTO sessions (started_at, provider) VALUES (?, ?)", (self._clock(), provider)
        )
        self.session_id = int(cursor.lastrowid)
        return self.session_id

    def end_session(self) -> None:
        if self.session_id is not None:
            self.conn.execute("UPDATE sessions SET ended_at = ? WHERE id = ?", (self._clock(), self.session_id))

    def previous_session(self) -> dict[str, Any] | None:
        """上一次运行（本次之前最近的一次）。"""
        row = self.conn.execute(
            "SELECT * FROM sessions WHERE id < ? ORDER BY id DESC LIMIT 1", (self.session_id or 2**62,)
        ).fetchone()
        return dict(row) if row else None

    # ---- 原始记录 ----

    def record_event(self, type_: str, details: Iterable[str] = (), *, at: float | None = None, turn: int | None = None) -> int:
        cursor = self.conn.execute(
            "INSERT INTO events (at, type, details, session_id, turn) VALUES (?, ?, ?, ?, ?)",
            (at if at is not None else self._clock(), type_, json.dumps(list(details), ensure_ascii=False), self.session_id, turn),
        )
        return int(cursor.lastrowid)

    def record_turn(self, turn: Any, *, event_id: int | None = None) -> int:
        """保存一轮：事件、用户发来的文字、角色实际打出的文字、每个动作的结果。返回事件 ID。

        event_id：这一轮的事件已经提前登记过（例如角色在这一轮里用了 remember），就更新那一条。"""
        with self._tx():
            if event_id is not None and self.event_exists(event_id):
                self.conn.execute(
                    "UPDATE events SET type = ?, details = ? WHERE id = ?",
                    (turn.event, json.dumps(remembered_details(turn), ensure_ascii=False), event_id),
                )
            else:
                event_id = self.record_event(turn.event, remembered_details(turn), at=turn.at, turn=turn.number)
            for text in turn.texts:
                self.conn.execute(
                    "INSERT INTO messages (at, role, text, event_id) VALUES (?, 'user', ?, ?)", (turn.at, text, event_id)
                )
            actions = list(turn.decision.actions) if turn.decision is not None else []
            finished_at = self._clock()
            # 她每段话当时的字号和颜色：从这一轮开始时的样子，按这一轮里改字号、改颜色的结果往下推（1.12.8）
            style = getattr(turn, "style", None)
            size, color = style if style else (None, None)
            for position, result in enumerate(turn.results):
                request = actions[position] if position < len(actions) else {}
                params = request.get("params", {}) if isinstance(request, dict) else {}
                data = result.data if isinstance(result.data, dict) else {}
                if result.ok and result.action == "set_font_size" and "size" in data:
                    size = data["size"]
                elif result.ok and result.action == "set_text_color" and "color" in data:
                    color = data["color"]
                text = params.get("text") if isinstance(params, dict) else None
                if result.action in ("type_text", "append_text", "talk_to") and isinstance(text, str) and text:
                    # 只记角色真的开始输出了的文字；被拒绝、无效的没有出现在窗口里
                    if result.status == "ok" or result.code.startswith("cancelled"):
                        self.conn.execute(
                            "INSERT INTO messages (at, role, text, event_id, complete) VALUES (?, 'character', ?, ?, ?)",
                            (finished_at, text, event_id, 1 if result.status == "ok" else 0),
                        )
                    params = {key: value for key, value in params.items() if key != "text"}
                    params["characters"] = len(text)
                    if result.action == "talk_to" and data.get("to"):
                        params["to"] = data["to"]  # 对谁说的（1.28.2：聊天记录里写「→ 她」）
                    if size is not None:
                        params["font_size"] = size
                    if color is not None:
                        params["color"] = color
                elif result.action in KEPT_RESULTS and data:
                    # 窗口动作实际生效的样子（例如被限制之后真正的大小），聊天记录里照着写
                    params = {**params, "result": {key: data[key] for key in KEPT_RESULTS[result.action] if key in data}}
                elif result.ok and result.action in KEPT_FOR_MEMORY and data and isinstance(params, dict):
                    params = {**params, "result": {key: data[key] for key in KEPT_FOR_MEMORY[result.action] if data.get(key)}}
                self.conn.execute(
                    "INSERT INTO action_history (at, event_id, action, params, status, code, message) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (finished_at, event_id, result.action, json.dumps(params, ensure_ascii=False), result.status, result.code, result.message),
                )
        return event_id

    def last_action(self, actions: Iterable[str]) -> dict[str, Any] | None:
        """这几种动作里最近做的那一次（at、action、params、status）。没有做过就是 None。"""
        names = tuple(actions)
        if not names:
            return None
        marks = ", ".join("?" for _ in names)
        row = self.conn.execute(
            f"SELECT at, action, params, status FROM action_history WHERE action IN ({marks}) ORDER BY id DESC LIMIT 1", names
        ).fetchone()
        return dict(row) if row is not None else None

    def event_exists(self, event_id: int) -> bool:
        return self.conn.execute("SELECT 1 FROM events WHERE id = ?", (event_id,)).fetchone() is not None

    def events_after(self, event_id: int, limit: int = 200) -> list[dict[str, Any]]:
        """某个事件之后的事件，连同它们的消息和动作结果（给记忆整理用）。"""
        rows = self.conn.execute("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?", (event_id, limit)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item["details"])
            item["messages"] = [
                dict(m) for m in self.conn.execute(
                    "SELECT role, text, complete FROM messages WHERE event_id = ? ORDER BY id", (row["id"],)
                )
            ]
            item["actions"] = [
                dict(a) for a in self.conn.execute(
                    "SELECT action, params, status, code, message FROM action_history WHERE event_id = ? ORDER BY id",
                    (row["id"],),
                )
            ]
            result.append(item)
        return result

    def last_event_id(self) -> int:
        return int(self.conn.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0])

    def last_message_at(self, role: str = "user") -> float | None:
        """某一方最后一次在窗口里出现文字的时间（包括以前的运行）。没有记录时为 None。"""
        row = self.conn.execute("SELECT max(at) FROM messages WHERE role = ?", (role,)).fetchone()
        return None if row is None or row[0] is None else float(row[0])

    def recent_messages(self, limit: int = 20, *, before_session: int | None = None) -> list[dict[str, Any]]:
        """最近的交流记录，按时间顺序。before_session：只要这次运行之前的。"""
        if before_session is not None:
            rows = self.conn.execute(
                "SELECT m.* FROM messages m JOIN events e ON e.id = m.event_id "
                "WHERE e.session_id IS NULL OR e.session_id < ? ORDER BY m.id DESC LIMIT ?",
                (before_session, limit),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def recent_window_history(self, limit: int) -> list[dict[str, Any]]:
        """主窗口恢复用：最近 limit 条话，和这些话那几轮里窗口上出现过的别的东西（她画的图、给的选项、喊的那句），
        按当时出现的顺序排。每一项的写法和 chat_on 一样（她的话带当时的 font_size、color），不含窗口动作。

        比这些话更早的图不取。1.15.1 之前图和话各取最近 limit 条再按时间排：图比话少得多，
        取到的图大多比这些话早，全堆在最前面。
        一条话也没有时，取最近 limit 个图、选项、喊的那句。"""
        if limit <= 0:
            return []
        messages = self.recent_messages(limit)
        cut = 0
        if not messages:
            oldest = self.conn.execute(
                f"SELECT min(id) AS id FROM (SELECT id FROM action_history WHERE action IN ({_WINDOW_CONTENT_SQL}) "
                "AND status = 'ok' ORDER BY id DESC LIMIT ?)", (limit,)
            ).fetchone()
            if oldest is None or oldest["id"] is None:
                return []
            where, args = "id >= ?", (oldest["id"],)
        elif messages[0]["event_id"] is None:
            where, args = "at >= ?", (messages[0]["at"],)
        else:
            # 条数上限可能正好截在一轮中间：把那一轮取全了排好（字号、颜色、图的位置才对得上），再去掉截掉的那几条
            first = messages[0]
            kept = {row["id"] for row in messages}
            earlier = [
                dict(row) for row in self.conn.execute(
                    "SELECT * FROM messages WHERE event_id = ? ORDER BY id", (first["event_id"],)
                ) if row["id"] not in kept
            ]
            cut = len(earlier)
            messages = earlier + messages
            where, args = "(event_id >= ? OR (event_id IS NULL AND at >= ?))", (first["event_id"], first["at"])
        actions = [
            dict(row) for row in self.conn.execute(
                f"SELECT * FROM action_history WHERE {where} AND action IN ({_SHOWN_SQL}) AND status = 'ok' ORDER BY id",
                args,
            )
        ]
        items = self._timeline(messages, actions)
        if cut:
            passed = 0
            for index, item in enumerate(items):
                if item["kind"] == "message" and not item.get("shout"):
                    passed += 1
                    if passed == cut:
                        items = items[index + 1:]
                        break
        return [item for item in items if item["kind"] != "window"]

    def message_days(self) -> list[tuple[str, int]]:
        """有聊天记录的每一天（本地日期 YYYY-MM-DD）和那天的条数（说的话，加上她给的选项、画的图），最近的在前。
        给「设置」→「聊天记录」用。"""
        rows = self.conn.execute(
            "SELECT day, sum(n) AS n FROM ("
            " SELECT date(at, 'unixepoch', 'localtime') AS day, count(*) AS n FROM messages GROUP BY day"
            " UNION ALL"
            " SELECT date(at, 'unixepoch', 'localtime') AS day, count(*) AS n FROM action_history"
            f" WHERE action IN ({_INTERACTIVE_SQL}) AND status = 'ok' GROUP BY day"
            ") GROUP BY day ORDER BY day DESC"
        ).fetchall()
        return [(row["day"], int(row["n"])) for row in rows]

    def chat_on(self, day: str, *, heard: bool = False) -> list[dict[str, Any]]:
        """某一天（本地日期）窗口里出现过的东西，按出现的顺序：说的话，和她给的选项、画的图。

        每一项有 kind：message（role、text、complete；她的话还有 font_size、color，喊的那句 shout 为真）、
        choices（options）、picture（rows、colors、label、clickable）、window（action、params：她动了窗口），都有 at。
        choices、picture 还有 font_size：她当时的字号（图的格子大小跟着它）。
        同一轮里她先打字、再给选项、再打字……的顺序按动作的先后排（文字和动作记在两张表里，时间是同一个）。
        1.12.8 之前的记录没有记字号和颜色：按那天她改字号、改颜色的先后推算，推不出来的为 None。
        她的话还有 action（type_text、append_text、talk_to）；talk_to 的有 to（对谁说的，1.28.2 起才记）。
        heard=True 时加上 heard 项（line：她听到的一句，例如「小满对你说：……」，排在那一轮最前面；两个角色时才有）。"""
        messages = self.messages_on(day)
        actions = [
            dict(row) for row in self.conn.execute(
                "SELECT * FROM action_history WHERE at >= ? AND at < ? "
                f"AND action IN ({_SHOWN_SQL}) AND status = 'ok' ORDER BY id",
                _day_range(day),
            )
        ]
        return self._timeline(messages, actions, heard=heard, day=day if heard else None)

    def _timeline(
        self, messages: list[dict[str, Any]], actions: list[dict[str, Any]], *, heard: bool = False, day: str | None = None
    ) -> list[dict[str, Any]]:
        """这些话和这些动作，按事件（一轮）分组，一轮一轮地排成窗口里出现的顺序。"""
        rounds: dict[Any, dict[str, Any]] = {}
        for row in messages:
            key = row["event_id"] if row["event_id"] is not None else ("message", row["id"])
            entry = rounds.setdefault(key, {"at": row["at"], "messages": [], "actions": []})
            entry["at"] = min(entry["at"], row["at"])
            entry["messages"].append(row)
        for row in actions:
            key = row["event_id"] if row["event_id"] is not None else ("action", row["id"])
            entry = rounds.setdefault(key, {"at": row["at"], "messages": [], "actions": []})
            entry["at"] = min(entry["at"], row["at"])
            entry["actions"].append(row["id"])
        if heard and day is not None:
            # 她只听到、没有说话的那几轮（聊够了以后对方说的、旁听到的）：也要显示出来
            for row in self.conn.execute(
                "SELECT id, at FROM events WHERE at >= ? AND at < ? AND details LIKE '%听到：%'", _day_range(day)
            ):
                rounds.setdefault(row["id"], {"at": row["at"], "messages": [], "actions": []})
        # 每一轮的动作、听到的话一次取出来（以前一轮查一次，聊得多的一天要查几百次）
        turns = [key for key in rounds if isinstance(key, int)]
        history: dict[int, list[sqlite3.Row]] = {}
        for row in self._rows_in("SELECT event_id, id, at, action, params, status, code FROM action_history "
                                 "WHERE event_id IN ({}) ORDER BY id", turns):
            history.setdefault(row["event_id"], []).append(row)
        told = {row["id"]: row for row in self._rows_in("SELECT id, at, details FROM events WHERE id IN ({})", turns)
                } if heard else {}
        items: list[dict[str, Any]] = []
        style: dict[str, Any] = {"font_size": None, "color": None}
        for key, entry in sorted(rounds.items(), key=lambda pair: (pair[1]["at"], str(pair[0]))):
            if key in told:
                items += self._heard_items(told[key])
            items += self._round_items(
                history.get(key, []) if isinstance(key, int) else None, entry["messages"], set(entry["actions"]), style
            )
        return items

    def _rows_in(self, sql: str, keys: list[int]) -> Iterator[sqlite3.Row]:
        """sql 里的 {} 换成一批编号，分批查（SQLite 一次能带的编号有上限）。"""
        for start in range(0, len(keys), 500):
            part = keys[start:start + 500]
            yield from self.conn.execute(sql.format(",".join("?" * len(part))), part)

    def _heard_items(self, row: sqlite3.Row) -> list[dict[str, Any]]:
        """这一轮她听到的话（事件说明里「听到：……」那几条）。"""
        try:
            details = json.loads(row["details"] or "[]")
        except ValueError:
            return []
        return [
            {"kind": "heard", "at": row["at"], "line": line[len(HEARD_PREFIX):]}
            for line in details if isinstance(line, str) and line.startswith(HEARD_PREFIX)
        ]

    def _round_items(
        self, history: list[sqlite3.Row] | None, messages: list[dict[str, Any]], wanted: set[int],
        style: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """一轮里的东西按顺序排好：用户的话在前，然后按她的动作顺序排她的话、选项、图、窗口动作。
        history：这一轮的全部动作；None 表示不属于哪一轮，只取 wanted 里的那几个动作。
        style：她现在的字号和颜色（一天里一轮一轮往下推）。"""
        style = style if style is not None else {"font_size": None, "color": None}
        items = [_message_item(row) for row in messages if row["role"] == "user"]
        said = [row for row in messages if row["role"] != "user"]
        if history is None:
            history = self.conn.execute(
                "SELECT id, at, action, params, status, code FROM action_history WHERE id IN (%s)" % ",".join("?" * len(wanted)),
                tuple(wanted),
            ).fetchall() if wanted else []
        for row in history:
            params = _params_of(row)
            ok = row["status"] == "ok"
            if row["action"] in ("type_text", "append_text", "talk_to"):
                # 和 record_turn 一样：成功的、被取消的才在窗口里出现过，各对应一条她的话
                if params.get("font_size") is not None:
                    style["font_size"] = params["font_size"]
                if params.get("color"):
                    style["color"] = params["color"]
                if (ok or str(row["code"]).startswith("cancelled")) and said:
                    item = {**_message_item(said.pop(0)), **style, "action": row["action"]}
                    if row["action"] == "talk_to":
                        item["to"] = str(params.get("to") or "")
                    items.append(item)
            elif not ok:
                continue
            elif row["action"] == "set_font_size":
                style["font_size"] = (params.get("result") or {}).get("size") or params.get("size")
            elif row["action"] == "set_text_color":
                style["color"] = str(params.get("color") or "").lower() or None
            elif row["action"] == "shout" and str(params.get("text") or "").strip():
                size = (params.get("result") or {}).get("size") or params.get("size")
                items.append({"kind": "message", "at": row["at"], "role": "character", "text": str(params["text"]),
                              "complete": True, "font_size": size, "color": style["color"], "shout": True})
            elif row["action"] in KEPT_RESULTS:
                items.append({"kind": "window", "at": row["at"], "action": row["action"], "params": params})
            elif row["id"] in wanted:
                item = _interaction_item(row)
                if item is not None:
                    items.append({**item, "font_size": style["font_size"]})
        items += [{**_message_item(row), **style} for row in said]  # 对不上动作的（以前的记录）放在这一轮最后
        return items

    def messages_on(self, day: str) -> list[dict[str, Any]]:
        """某一天（本地日期 YYYY-MM-DD）的全部聊天记录，按时间顺序。"""
        rows = self.conn.execute(
            "SELECT * FROM messages WHERE at >= ? AND at < ? ORDER BY at, id", _day_range(day)
        ).fetchall()
        return [dict(row) for row in rows]

    def message_counts(self) -> dict[str, Any]:
        """一共多少条、各自说了多少条、最早和最近一条的时间。"""
        row = self.conn.execute(
            "SELECT count(*) AS total, sum(role = 'user') AS user, sum(role = 'character') AS character, "
            "min(at) AS first, max(at) AS last FROM messages"
        ).fetchone()
        return {
            "total": int(row["total"] or 0), "user": int(row["user"] or 0), "character": int(row["character"] or 0),
            "first": row["first"], "last": row["last"],
        }

    def search_messages(self, query: str, limit: int = 10, *, scan: int = 3000) -> list[dict[str, Any]]:
        """在全部交流记录里找。先找原样包含这段文字的消息；不够的话，再在最近 scan 条里
        按字词重合的多少补上（查的是一句话时，原样包含的往往没有）。最新的在前。"""
        query = query.strip()
        if not query:
            return []
        found = self._search_exact(query, limit)
        if len(found) < limit:
            seen = {row["id"] for row in found}
            wanted = topic_units(query)
            if wanted:
                scored = []
                for row in self.conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (scan,)):
                    if row["id"] in seen:
                        continue
                    shared = len(wanted & grams(row["text"]))
                    if shared >= min(2, len(wanted)):
                        scored.append((shared, row["id"], dict(row)))
                scored.sort(key=lambda item: (-item[0], -item[1]))
                found += [row for _shared, _id, row in scored[: limit - len(found)]]
        return found

    def find_messages(self, query: str, limit: int = 300) -> list[dict[str, Any]]:
        """在全部聊天记录里找原样包含这段文字的（给用户在「设置」里搜，不按字词猜）。最新的在前。"""
        query = query.strip()
        return self._search_exact(query, limit) if query else []

    def _search_exact(self, query: str, limit: int) -> list[dict[str, Any]]:
        if len(query) >= 3:
            phrase = '"' + query.replace('"', '""') + '"'
            rows = self.conn.execute(
                "SELECT m.* FROM messages_fts f JOIN messages m ON m.id = f.rowid WHERE messages_fts MATCH ? "
                "ORDER BY m.id DESC LIMIT ?",
                (phrase, limit),
            ).fetchall()
        else:
            # 三元组全文索引查不了一两个字，直接逐条比较
            pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            rows = self.conn.execute(
                "SELECT * FROM messages WHERE text LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?", (pattern, limit)
            ).fetchall()
        return [dict(row) for row in rows]

    # ---- 长期记忆 ----

    def add_memory(
        self,
        *,
        category: str,
        kind: str,
        content: str,
        source_event_id: int,
        origin: str,
        importance: int = 3,
        confidence: float = 0.7,
        conflicts_with: Iterable[int] = (),
        replaces: Iterable[int] = (),
        emotion: str = "",
        emotion_intensity: float = 0.0,
        gist: str = "",
    ) -> AddResult:
        """emotion、emotion_intensity：这件事带着的情绪（不认识的情绪当作没有）。gist：大意（变模糊之后想起来的样子）。"""
        content = _clean(content)
        if origin not in ORIGINS:
            raise MemoryRejected(f"不认识的来源：{origin}")
        _check_memory(category=category, kind=kind, content=content, importance=importance, confidence=confidence)
        if not self.event_exists(source_event_id):
            raise MemoryRejected(f"来源事件 {source_event_id} 不存在。记忆必须来自真实发生过的事件")
        emotion = normalize_emotion(emotion)
        intensity = clamp_intensity(emotion_intensity) if emotion else 0.0
        gist = _clean(gist)[:MAX_GIST]

        now = self._clock()
        duplicate = self._find_duplicate(category, content)
        if duplicate is not None:
            self._mention_again(duplicate, importance=importance, confidence=confidence, emotion=emotion, intensity=intensity, gist=gist)
            return AddResult(duplicate, "duplicate", f"和记忆 #{duplicate} 重复，没有新增")

        conflicts = {int(i) for i in conflicts_with}
        replace_ids = {int(i) for i in replaces}
        notes = []
        with self._tx():
            cursor = self.conn.execute(
                "INSERT INTO memories (category, kind, content, source_event_id, origin, importance, confidence, "
                "created_at, updated_at, stability, reinforced_at, emotion, emotion_intensity, gist) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    category, kind, content, source_event_id, origin, importance, float(confidence), now, now,
                    initial_stability(importance, intensity), now, emotion, intensity, gist,
                ),
            )
            new_id = int(cursor.lastrowid)
            for old_id in sorted(replace_ids):
                old = self.get_memory(old_id)
                if old is None or old["status"] in ("superseded", "invalid"):
                    continue
                if kind == "user_stated" or (old["kind"] in _REPLACEABLE_KINDS and confidence >= old["confidence"]):
                    self.conn.execute(
                        "UPDATE memories SET status = 'superseded', replaced_by = ?, updated_at = ?, note = ? WHERE id = ?",
                        (new_id, now, f"被记忆 #{new_id} 取代", old_id),
                    )
                    # 版本链：旧的 → 后来知道的
                    self.add_link(old_id, new_id, "later_known", weight=1.0, origin="replace")
                    notes.append(f"取代了记忆 #{old_id}")
                else:
                    conflicts.add(old_id)
                    notes.append(f"记忆 #{old_id} 不能被这条取代，改为标记矛盾")
            for other in sorted(conflicts):
                if other == new_id or self.get_memory(other) is None:
                    continue
                self.conn.execute(
                    "INSERT OR IGNORE INTO memory_conflicts (memory_id, other_id, at) VALUES (?, ?, ?)", (new_id, other, now)
                )
                self.conn.execute(
                    "UPDATE memories SET status = 'disputed', updated_at = ? WHERE id IN (?, ?) AND status = 'active'",
                    (now, new_id, other),
                )
                notes.append(f"和记忆 #{other} 矛盾，两条都保留，标记为有争议")
            if notes:
                self.conn.execute("UPDATE memories SET note = ? WHERE id = ?", ("；".join(notes), new_id))
        return AddResult(new_id, "added", "；".join(notes))

    def _mention_again(
        self, memory_id: int, *, importance: int, confidence: float, emotion: str = "", intensity: float = 0.0, gist: str = ""
    ) -> None:
        """同样的事又被提起了一次：记一次「又被提起」，巩固得比只是想起来更多；模糊了的重新清楚。"""
        row = self.get_memory(memory_id)
        if row is None:
            return
        now = self._clock()
        stability = reinforced_stability(stability_of(row), retention(row, now), MENTION_GAIN)
        stronger = bool(emotion) and intensity > (row["emotion_intensity"] or 0.0)
        self.conn.execute(
            "UPDATE memories SET seen_count = seen_count + 1, updated_at = ?, "
            "importance = max(importance, ?), confidence = max(confidence, ?), "
            "stability = ?, reinforced_at = ?, blurred_at = NULL, "
            "emotion = CASE WHEN ? THEN ? ELSE emotion END, "
            "emotion_intensity = CASE WHEN ? THEN ? ELSE emotion_intensity END, "
            "gist = CASE WHEN gist = '' THEN ? ELSE gist END WHERE id = ?",
            (now, importance, float(confidence), stability, now, stronger, emotion, stronger, intensity, gist, memory_id),
        )

    def _find_duplicate(self, category: str, content: str) -> int | None:
        rows = self.conn.execute(
            "SELECT id, content FROM memories WHERE category = ? AND status IN ('active', 'disputed')", (category,)
        ).fetchall()
        best, best_score = None, 0.0
        for row in rows:
            score = similarity(content, row["content"])
            if score >= DUPLICATE_THRESHOLD and score > best_score:
                best, best_score = int(row["id"]), score
        return best

    def get_memory(self, memory_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return dict(row) if row else None

    def memories(self, *, statuses: Iterable[str] = ("active", "disputed"), category: str | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        statuses = tuple(statuses)
        sql = f"SELECT * FROM memories WHERE status IN ({','.join('?' * len(statuses))})"
        args: list[Any] = list(statuses)
        if category is not None:
            sql += " AND category = ?"
            args.append(category)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [dict(row) for row in self.conn.execute(sql, args)]

    def conflicts_of(self, memory_id: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT other_id AS id FROM memory_conflicts WHERE memory_id = ? AND resolved = 0 "
            "UNION SELECT memory_id FROM memory_conflicts WHERE other_id = ? AND resolved = 0",
            (memory_id, memory_id),
        ).fetchall()
        return sorted(int(row["id"]) for row in rows)

    def set_status(self, memory_id: int, status: str, note: str = "") -> None:
        """标记失效（invalid）、恢复有效（active）等。用户在界面里也通过它操作。"""
        if status not in STATUSES:
            raise MemoryRejected(f"不认识的状态：{status}")
        with self._tx():
            self.conn.execute(
                "UPDATE memories SET status = ?, updated_at = ?, note = CASE WHEN ? = '' THEN note ELSE ? END WHERE id = ?",
                (status, self._clock(), note, note, memory_id),
            )
            if status in ("invalid", "superseded"):
                # 一条失效之后，它参与的矛盾就算解决了；对方如果只因为这个矛盾而有争议，恢复有效
                others = self.conflicts_of(memory_id)
                self.conn.execute(
                    "UPDATE memory_conflicts SET resolved = 1 WHERE memory_id = ? OR other_id = ?", (memory_id, memory_id)
                )
                for other in others:
                    if not self.conflicts_of(other):
                        self.conn.execute(
                            "UPDATE memories SET status = 'active', updated_at = ? WHERE id = ? AND status = 'disputed'",
                            (self._clock(), other),
                        )

    def search_memories(
        self,
        query: str,
        *,
        limit: int = 12,
        max_chars: int = 2000,
        touch: bool = True,
        include_important: bool = True,
        semantic: Mapping[int, float] | None = None,
        weights: RecallWeights | None = None,
        associate: int = 0,
    ) -> list[dict[str, Any]]:
        """按相关性、重要程度、可信度、时间、记忆强度和情绪综合排序，取总长度不超过 max_chars 的若干条。

        include_important：和话题无关、但重要程度最高的记忆也带上（每次做决定时用）；
        主动回想时只要相关的。
        semantic：按意思想起来时，每条记忆和话题的余弦相似度（记忆编号 → 相似度，没算出向量的不在里面）。
        为 None 时（没有配向量模型）只按字面找。
        associate：联想——沿着连线，顺带想起最多几条强度高的（不受 limit 限制，但算进 max_chars）。
        touch：这几条算是被想起来了：巩固（稳定度变大，强度回到 1）；已经弱到设定值以下的标为模糊。

        选出的每一条多带几个值：recall_literal（字面）、recall_cosine（意思，没有时为 None）、
        recall_strength（想起之前的强度）、recall_via（联想来的：(从哪一条, 关系)，不是联想的没有这个键）。"""
        if semantic is None:
            # 没有向量：前五项和以前只按字面找时一样；强度和情绪照用户的设置
            weights = LITERAL_ONLY if weights is None else replace(LITERAL_ONLY, strength=weights.strength, emotion=weights.emotion)
        else:
            weights = weights or RecallWeights()
        query_grams = topic_units(query)
        now = self._clock()
        scored = []
        everything: dict[int, dict[str, Any]] = {}
        for row in self.memories():
            everything[int(row["id"])] = row
            strength = retention(row, now)
            row["recall_strength"] = strength
            literal = coverage(query_grams, row["content"])
            cosine = semantic.get(int(row["id"])) if semantic is not None else None
            related = relevance(literal, cosine, weights)
            if related <= 0 and (not include_important or row["importance"] < ALWAYS_RELEVANT_IMPORTANCE):
                continue
            age_days = max(0.0, now - (row["last_accessed_at"] or row["updated_at"])) / 86400.0
            recency = math.pow(0.5, age_days / RECENCY_HALF_LIFE_DAYS)
            score = (
                related
                + weights.importance * row["importance"] / 5
                + weights.confidence * row["confidence"]
                + weights.recency * recency
                + weights.strength * strength
                + weights.emotion * (row["emotion_intensity"] or 0.0)
            )
            if row["status"] == "disputed":
                score *= 0.9
            row["recall_literal"] = literal
            row["recall_cosine"] = cosine
            scored.append((score, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        chosen, used = [], 0
        for _score, row in scored:
            if len(chosen) >= limit:
                break
            if used + len(row["content"]) > max_chars and chosen:
                continue
            chosen.append(row)
            used += len(row["content"])
        if associate > 0 and chosen:
            for row in self._associations(chosen, everything, associate):
                if used + len(row["content"]) > max_chars:
                    continue
                chosen.append(row)
                used += len(row["content"])
        if touch and chosen:
            self._reinforce(chosen, now)
        return chosen

    def _associations(
        self, chosen: list[dict[str, Any]], everything: Mapping[int, dict[str, Any]], count: int
    ) -> list[dict[str, Any]]:
        """扩散激活：从最相关的几条出发，沿连线找强度高的（模糊了的不算）。"""
        taken = {int(row["id"]) for row in chosen}
        candidates: list[tuple[float, int, int, str]] = []
        for row in chosen[:ASSOCIATE_FROM]:
            for link in self.links_of(int(row["id"])):
                other = link["other"]
                target = everything.get(other)
                if other in taken or target is None or target.get("blurred_at"):
                    continue
                strength = target["recall_strength"]
                if strength < self.blur_below:
                    continue
                candidates.append((link["weight"] * strength, other, int(row["id"]), link["relation"]))
        candidates.sort(key=lambda item: item[0], reverse=True)
        found = []
        for _score, other, origin, relation in candidates:
            if other in taken:
                continue
            taken.add(other)
            row = everything[other]
            row["recall_via"] = (origin, relation)
            row.setdefault("recall_literal", 0.0)
            row.setdefault("recall_cosine", None)
            found.append(row)
            if len(found) >= count:
                break
        return found

    def _reinforce(self, rows: list[dict[str, Any]], now: float) -> None:
        """这几条被想起来了。想起之前已经弱到设定值以下的，先标为模糊（细节忘了，光想起来补不回来）。
        联想带出来的（不是直接想起的）巩固得弱一些。"""
        updates = []
        for row in rows:
            strength = row.get("recall_strength")
            if strength is None:
                strength = retention(row, now)
            if not row.get("blurred_at") and strength < self.blur_below:
                row["blurred_at"] = now
            updates.append(
                (now, reinforced_stability(stability_of(row), strength, ASSOCIATE_GAIN if "recall_via" in row else RECALL_GAIN),
                 now, row.get("blurred_at"), row["id"])
            )
        self.conn.executemany(
            "UPDATE memories SET last_accessed_at = ?, access_count = access_count + 1, stability = ?, "
            "reinforced_at = ?, blurred_at = ? WHERE id = ?",
            updates,
        )

    def update_strengths(self) -> tuple[int, int]:
        """每天「睡觉」时：把弱到设定值以下的记忆标为模糊。返回 (这次变模糊的条数, 现在模糊的总条数)。"""
        now = self._clock()
        newly = []
        total = 0
        for row in self.memories():
            if row["blurred_at"]:
                total += 1
            elif retention(row, now) < self.blur_below:
                newly.append((now, row["id"]))
        if newly:
            self.conn.executemany("UPDATE memories SET blurred_at = ? WHERE id = ?", newly)
        return len(newly), total + len(newly)

    def fading_without_gist(self, limit: int = 20, margin: float = 0.1) -> list[dict[str, Any]]:
        """快要变模糊（或者已经模糊）、却还没有大意的记忆：睡觉时请模型补上大意。"""
        now = self._clock()
        rows = [
            row for row in self.memories()
            if not row["gist"] and (row["blurred_at"] or retention(row, now) < self.blur_below + margin)
        ]
        rows.sort(key=lambda row: retention(row, now))
        return rows[:limit]

    def set_gist(self, memory_id: int, gist: str) -> bool:
        gist = _clean(gist)[:MAX_GIST]
        if len(gist) < MIN_CONTENT:
            return False
        return self.conn.execute("UPDATE memories SET gist = ? WHERE id = ?", (gist, memory_id)).rowcount > 0

    def memories_since(self, since: float, limit: int = 60) -> list[dict[str, Any]]:
        """某个时间以后新记下的记忆（有效和有争议的）。"""
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM memories WHERE created_at > ? AND status IN ('active', 'disputed') ORDER BY id LIMIT ?",
                (since, limit),
            )
        ]

    # ---- 联想：记忆之间的连线 ----

    def add_link(self, a: int, b: int, relation: str, *, weight: float = 0.5, origin: str = "") -> bool:
        """连上两条记忆。两头都要存在；不认识的关系、自己连自己不写。返回是否新连上了。"""
        if relation not in LINK_RELATIONS:
            raise MemoryRejected(f"不认识的关系：{relation}（可以用 {'、'.join(LINK_RELATIONS)}）")
        a, b = int(a), int(b)
        if a == b:
            raise MemoryRejected("不能把一条记忆和它自己连起来")
        for memory_id in (a, b):
            if self.get_memory(memory_id) is None:
                raise MemoryRejected(f"没有编号为 {memory_id} 的记忆")
        if relation in _SYMMETRIC_RELATIONS and a > b:
            a, b = b, a
        weight = min(1.0, max(0.0, float(weight)))
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO memory_links (a, b, relation, weight, origin, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (a, b, relation, weight, origin, self._clock()),
        )
        return cursor.rowcount > 0

    def links_of(self, memory_id: int) -> list[dict[str, Any]]:
        """和这一条连着的：每项有 other（另一头）、relation、weight、direction（out：这一条是 a；in：这一条是 b）。"""
        rows = self.conn.execute(
            "SELECT a, b, relation, weight FROM memory_links WHERE a = ? OR b = ?", (memory_id, memory_id)
        ).fetchall()
        return [
            {
                "other": int(row["b"] if row["a"] == memory_id else row["a"]),
                "relation": row["relation"],
                "weight": float(row["weight"]),
                "direction": "out" if row["a"] == memory_id else "in",
            }
            for row in rows
        ]

    def links_by_memory(self, memory_ids: Iterable[int]) -> dict[int, list[dict[str, Any]]]:
        """很多条记忆的连线一次取出来：编号 → links_of 那样的清单，没有连线的不在里面。"""
        wanted = set(memory_ids)
        found: dict[int, list[dict[str, Any]]] = {}
        for row in self.conn.execute("SELECT a, b, relation, weight FROM memory_links"):
            for own, other, direction in ((row["a"], row["b"], "out"), (row["b"], row["a"], "in")):
                if own in wanted:
                    found.setdefault(int(own), []).append({
                        "other": int(other), "relation": row["relation"], "weight": float(row["weight"]),
                        "direction": direction,
                    })
        return found

    def link_count(self) -> int:
        return int(self.conn.execute("SELECT count(*) FROM memory_links").fetchone()[0])

    # ---- 未完成的事项 ----

    def add_task(self, content: str, *, source_event_id: int, origin: str, due_at: float | None = None) -> AddResult:
        """due_at：这件事定在哪一天（那天 0 点的时间，见 day_start），没有日子时为 None。"""
        content = _clean(content)
        if not MIN_CONTENT <= len(content) <= MAX_TASK:
            raise MemoryRejected(f"事项的长度必须在 {MIN_CONTENT} 到 {MAX_TASK} 个字之间")
        if origin not in ORIGINS:
            raise MemoryRejected(f"不认识的来源：{origin}")
        if not self.event_exists(source_event_id):
            raise MemoryRejected(f"来源事件 {source_event_id} 不存在")
        for task in self.open_tasks():
            if similarity(content, task["content"]) >= DUPLICATE_THRESHOLD:
                if due_at is not None and task["due_at"] is None:
                    # 又提起了一次，这次说了日子
                    self.conn.execute(
                        "UPDATE pending_tasks SET due_at = ?, reminded_at = NULL, updated_at = ? WHERE id = ?",
                        (due_at, self._clock(), task["id"]),
                    )
                return AddResult(int(task["id"]), "duplicate", f"和事项 #{task['id']} 重复，没有新增")
        now = self._clock()
        cursor = self.conn.execute(
            "INSERT INTO pending_tasks (content, source_event_id, origin, created_at, updated_at, due_at) VALUES (?, ?, ?, ?, ?, ?)",
            (content, source_event_id, origin, now, now, due_at),
        )
        return AddResult(int(cursor.lastrowid), "added")

    def due_tasks(self) -> list[dict[str, Any]]:
        """到了日子（今天或者已经过去）、还没叫醒过她的未完成事项，按日子先后。"""
        tomorrow = day_start(self._clock()) + 86400 * 1.5  # 夏令时之类的偏差也算在今天里
        tomorrow = day_start(tomorrow)
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM pending_tasks WHERE status = 'open' AND due_at IS NOT NULL AND reminded_at IS NULL "
                "AND due_at < ? ORDER BY due_at, id",
                (tomorrow,),
            )
        ]

    def mark_reminded(self, task_ids: Iterable[int]) -> None:
        now = self._clock()
        self.conn.executemany("UPDATE pending_tasks SET reminded_at = ? WHERE id = ?", [(now, int(i)) for i in task_ids])

    def finish_task(self, task_id: int, status: str = "done", note: str = "") -> bool:
        if status not in ("done", "dropped", "open"):
            raise MemoryRejected(f"不认识的事项状态：{status}")
        cursor = self.conn.execute(
            "UPDATE pending_tasks SET status = ?, updated_at = ?, note = ? WHERE id = ?",
            (status, self._clock(), note, task_id),
        )
        return cursor.rowcount > 0

    def recall_tasks(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """和 query 有关的未完成事项。"""
        wanted = topic_units(query)
        return [task for task in self.open_tasks() if wanted & grams(task["content"])][:limit]

    def open_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.conn.execute("SELECT * FROM pending_tasks WHERE status = 'open' ORDER BY id LIMIT ?", (limit,))
        ]

    def finished_tasks(self, since: float, limit: int = 200) -> list[dict[str, Any]]:
        """since 以来标成做完了、不做了的事项，最近的在前（「设置」→「记忆」里划掉显示）。"""
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM pending_tasks WHERE status IN ('done', 'dropped') AND updated_at >= ? "
                "ORDER BY updated_at DESC, id DESC LIMIT ?",
                (since, limit),
            )
        ]

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM pending_tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    # ---- 用户的修改：只在「设置」窗口里由用户操作，角色没有对应的动作 ----

    def edit_memory(
        self,
        memory_id: int,
        *,
        content: str,
        category: str,
        kind: str,
        importance: int,
        confidence: float,
        gist: str | None = None,
        emotion: str | None = None,
        emotion_intensity: float | None = None,
    ) -> bool:
        """用户改一条记忆。返回是否找到了这一条。内容不合规定时抛出 MemoryRejected。
        gist、emotion、emotion_intensity 为 None 时不改。用户改过的记忆重新清楚，强度回到 1。"""
        content = _clean(content)
        _check_memory(category=category, kind=kind, content=content, importance=importance, confidence=confidence)
        row = self.get_memory(memory_id)
        if row is None:
            return False
        if emotion is not None:
            emotion = normalize_emotion(emotion)
        new_emotion = row["emotion"] if emotion is None else emotion
        intensity = row["emotion_intensity"] if emotion_intensity is None else clamp_intensity(emotion_intensity)
        if not new_emotion:
            intensity = 0.0
        now = self._clock()
        cursor = self.conn.execute(
            "UPDATE memories SET content = ?, category = ?, kind = ?, importance = ?, confidence = ?, "
            "gist = ?, emotion = ?, emotion_intensity = ?, reinforced_at = ?, blurred_at = NULL, "
            "stability = max(stability, ?), updated_at = ?, note = ? WHERE id = ?",
            (
                content, category, kind, importance, float(confidence),
                row["gist"] if gist is None else _clean(gist)[:MAX_GIST], new_emotion, intensity, now,
                initial_stability(importance, intensity), now, USER_EDITED_NOTE, memory_id,
            ),
        )
        return cursor.rowcount > 0

    def delete_memory(self, memory_id: int) -> bool:
        """用户删除一条记忆（真的从数据库里去掉）。返回是否找到了这一条。

        它参与的矛盾一并去掉（对方只因为这个矛盾而有争议的，恢复有效）；
        被它取代的旧记忆保持「已被取代」，在说明里写明取代它的那条已经删除，需要时可以恢复为有效。"""
        with self._tx():
            if self.get_memory(memory_id) is None:
                return False
            others = self.conflicts_of(memory_id)
            self.conn.execute("DELETE FROM memory_conflicts WHERE memory_id = ? OR other_id = ?", (memory_id, memory_id))
            now = self._clock()
            for other in others:
                if not self.conflicts_of(other):
                    self.conn.execute(
                        "UPDATE memories SET status = 'active', updated_at = ? WHERE id = ? AND status = 'disputed'",
                        (now, other),
                    )
            self.conn.execute(
                "UPDATE memories SET replaced_by = NULL, updated_at = ?, note = ? WHERE replaced_by = ?",
                (now, f"取代它的记忆 #{memory_id} 已被用户删除", memory_id),
            )
            self.conn.execute("DELETE FROM memory_links WHERE a = ? OR b = ?", (memory_id, memory_id))
            self.conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            self.conn.execute("DELETE FROM embeddings WHERE item_type = 'memory' AND item_key = ?", (str(memory_id),))
        return True

    def edit_task(self, task_id: int, content: str, due_at: float | None | object = KEEP) -> bool:
        """用户改一件还没做完的事。due_at：改日子（None 是去掉日子；不传就不改）。改了日子，到了那天会重新叫醒她。
        返回是否找到了这一件。"""
        content = _clean(content)
        if not MIN_CONTENT <= len(content) <= MAX_TASK:
            raise MemoryRejected(f"事项内容的长度必须在 {MIN_CONTENT} 到 {MAX_TASK} 个字之间")
        task = self.get_task(task_id)
        if task is None:
            return False
        if due_at is KEEP or due_at == task["due_at"]:
            due, reminded = task["due_at"], task["reminded_at"]
        else:
            due, reminded = due_at, None
        cursor = self.conn.execute(
            "UPDATE pending_tasks SET content = ?, due_at = ?, reminded_at = ?, updated_at = ?, note = ? WHERE id = ?",
            (content, due, reminded, self._clock(), USER_EDITED_NOTE, task_id),
        )
        return cursor.rowcount > 0

    def delete_task(self, task_id: int) -> bool:
        """用户删除一件事项。返回是否找到了这一件。"""
        cursor = self.conn.execute("DELETE FROM pending_tasks WHERE id = ?", (task_id,))
        return cursor.rowcount > 0

    # ---- 日记（P10）：日记、周记、章节，都是她自己写的 ----

    def add_diary(
        self,
        level: str,
        content: str,
        *,
        period_start: float,
        period_end: float,
        title: str = "",
        emotion: str = "",
        memory_ids: Iterable[int] = (),
    ) -> int:
        if level not in DIARY_LEVELS:
            raise MemoryRejected(f"不认识的日记种类：{level}")
        content = str(content).strip()
        if not MIN_CONTENT <= len(content) <= MAX_DIARY:
            raise MemoryRejected(f"{DIARY_LEVELS[level]}的长度必须在 {MIN_CONTENT} 到 {MAX_DIARY} 个字之间")
        if period_end < period_start:
            raise MemoryRejected("日记的时间段不对：结束早于开始")
        known = [int(i) for i in memory_ids if self.get_memory(int(i)) is not None]
        cursor = self.conn.execute(
            "INSERT INTO diary (level, period_start, period_end, title, content, emotion, memory_ids, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                level, period_start, period_end, _clean(title)[:MAX_DIARY_TITLE], content, normalize_emotion(emotion),
                json.dumps(known), self._clock(),
            ),
        )
        return int(cursor.lastrowid)

    def diary_entries(self, level: str | None = None, *, after: float | None = None, limit: int = 200) -> list[dict[str, Any]]:
        """日记，最新的在前。after：只要时间段结束在这之后的。"""
        sql, args = "SELECT * FROM diary WHERE 1 = 1", []
        if level is not None:
            sql += " AND level = ?"
            args.append(level)
        if after is not None:
            sql += " AND period_end > ?"
            args.append(after)
        sql += " ORDER BY period_end DESC, id DESC LIMIT ?"
        args.append(limit)
        return [dict(row) for row in self.conn.execute(sql, args)]

    def get_diary(self, diary_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM diary WHERE id = ?", (diary_id,)).fetchone()
        return dict(row) if row else None

    def delete_diary(self, diary_id: int) -> bool:
        """用户删除一篇（只在「设置」里）。"""
        with self._tx():
            removed = self.conn.execute("DELETE FROM diary WHERE id = ?", (diary_id,)).rowcount > 0
            self.conn.execute("DELETE FROM embeddings WHERE item_type = 'diary' AND item_key = ?", (str(diary_id),))
        return removed

    def search_diary(
        self,
        query: str,
        *,
        limit: int = 2,
        max_chars: int = 1200,
        semantic: Mapping[int, float] | None = None,
        weights: RecallWeights | None = None,
    ) -> list[dict[str, Any]]:
        """和话题有关的日记、周记、章节。越久远越偏向高的层（章节、周记），近的偏向日记。"""
        weights = weights or RecallWeights()
        query_grams = topic_units(query)
        now = self._clock()
        scored = []
        for row in self.diary_entries(limit=1000):
            literal = coverage(query_grams, row["title"] + row["content"])
            cosine = semantic.get(int(row["id"])) if semantic is not None else None
            related = relevance(literal, cosine, weights) if semantic is not None else literal
            if related <= 0:
                continue
            age_days = max(0.0, now - row["period_end"]) / 86400.0
            level_bonus = {"day": 0.1 if age_days < 14 else 0.0, "week": 0.05, "chapter": 0.1 if age_days > 30 else 0.0}
            row["recall_literal"] = literal
            row["recall_cosine"] = cosine
            scored.append((related + level_bonus[row["level"]], row))
        scored.sort(key=lambda item: item[0], reverse=True)
        chosen, used = [], 0
        for _score, row in scored:
            if len(chosen) >= limit:
                break
            if used + len(row["content"]) > max_chars and chosen:
                continue
            chosen.append(row)
            used += len(row["content"])
        return chosen

    # ---- 向量（按意思想起来，见 ati.memory.semantic） ----

    def load_embeddings(self, model: str) -> list[dict[str, Any]]:
        """某个向量模型算过的全部向量。"""
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT item_type, item_key, text_hash, dim, vector FROM embeddings WHERE model = ?", (model,)
            )
        ]

    def save_embeddings(self, model: str, rows: Iterable[tuple[str, str, str, int, bytes]]) -> None:
        """保存（或替换）向量：每行是 (item_type, item_key, text_hash, dim, vector)。"""
        now = self._clock()
        with self._tx():
            self.conn.executemany(
                "INSERT OR REPLACE INTO embeddings (item_type, item_key, model, text_hash, dim, vector, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(item_type, key, model, text_hash, dim, vector, now) for item_type, key, text_hash, dim, vector in rows],
            )

    def delete_embeddings(self, model: str, item_type: str | None = None, keys: Iterable[str] | None = None) -> int:
        """删掉某个向量模型的向量：可以只删一种、只删其中几条。返回删了几条。"""
        sql, args = "DELETE FROM embeddings WHERE model = ?", [model]
        if item_type is not None:
            sql += " AND item_type = ?"
            args.append(item_type)
        if keys is None:
            return self.conn.execute(sql, args).rowcount
        removed = 0
        with self._tx():
            for key in keys:
                removed += self.conn.execute(sql + " AND item_key = ?", [*args, key]).rowcount
        return removed

    # ---- 上网记录（P12） ----

    def log_web(
        self, kind: str, target: str, *, purpose: str = "", service: str = "", status: str,
        detail: str = "", counted: bool = False, event_id: int | None = None,
    ) -> int:
        """记下一次搜索或读网页（包括被拦下、没发出去的）。返回记录编号。"""
        if event_id is not None and not self.event_exists(event_id):
            event_id = None
        cursor = self.conn.execute(
            "INSERT INTO web_log (at, kind, target, purpose, service, status, detail, counted, event_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._clock(), kind, target[:2000], purpose[:500], service, status, detail[:1000], int(counted), event_id),
        )
        return int(cursor.lastrowid)

    def web_used_today(self, kind: str, service: str | None = None) -> int:
        """今天（本地日期）真的发出去了几次搜索 / 读了几个网页。service：只数这一家的。"""
        now = dt.datetime.fromtimestamp(self._clock())
        start = dt.datetime(now.year, now.month, now.day).timestamp()
        row = self.conn.execute(
            "SELECT count(*) FROM web_log WHERE kind = ? AND counted = 1 AND at >= ? AND (? IS NULL OR service = ?)",
            (kind, start, service, service),
        ).fetchone()
        return int(row[0])

    def web_log_entries(self, limit: int = 200, *, before_id: int | None = None) -> list[dict[str, Any]]:
        """最近的上网记录，新的在前。给「设置」→「上网」用。只读。"""
        sql, args = "SELECT * FROM web_log", []
        if before_id is not None:
            sql += " WHERE id < ?"
            args.append(before_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        return [dict(row) for row in self.conn.execute(sql, args)]

    # ---- 操控电脑（P17） ----

    def log_computer(
        self, kind: str, target: str, *, purpose: str = "", status: str, detail: str = "",
        counted: bool = False, event_id: int | None = None,
    ) -> int:
        """记下一次看文件夹、读文件、锁屏、闹钟、打开网页（包括被拦下、没做成的）。返回记录编号。"""
        if event_id is not None and not self.event_exists(event_id):
            event_id = None
        cursor = self.conn.execute(
            "INSERT INTO computer_log (at, kind, target, purpose, status, detail, counted, event_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (self._clock(), kind, target[:2000], purpose[:500], status, detail[:1000], int(counted), event_id),
        )
        return int(cursor.lastrowid)

    def computer_used_today(self, kind: str) -> int:
        """今天（本地日期）算数的次数。"""
        now = dt.datetime.fromtimestamp(self._clock())
        start = dt.datetime(now.year, now.month, now.day).timestamp()
        row = self.conn.execute(
            "SELECT count(*) FROM computer_log WHERE kind = ? AND counted = 1 AND at >= ?", (kind, start)
        ).fetchone()
        return int(row[0])

    def computer_log_entries(self, limit: int = 200) -> list[dict[str, Any]]:
        """最近的记录，新的在前。给「设置」→「电脑」用。只读。"""
        return [dict(row) for row in self.conn.execute(
            "SELECT * FROM computer_log ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
        )]

    def add_alarm(self, ring_at: float, note: str, *, task_id: int | None, event_id: int | None) -> int:
        if event_id is not None and not self.event_exists(event_id):
            event_id = None
        cursor = self.conn.execute(
            "INSERT INTO alarms (created_at, ring_at, note, task_id, event_id) VALUES (?, ?, ?, ?, ?)",
            (self._clock(), float(ring_at), note, task_id, event_id),
        )
        return int(cursor.lastrowid)

    def pending_alarms(self) -> list[dict[str, Any]]:
        """还没响的闹钟，早的在前。"""
        return [dict(row) for row in self.conn.execute(
            "SELECT * FROM alarms WHERE status = 'pending' ORDER BY ring_at, id"
        )]

    def recent_alarms(self, limit: int = 50) -> list[dict[str, Any]]:
        """最近的闹钟（各种状态），新设的在前。"""
        return [dict(row) for row in self.conn.execute(
            "SELECT * FROM alarms ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
        )]

    def alarm(self, alarm_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM alarms WHERE id = ?", (alarm_id,)).fetchone()
        return dict(row) if row else None

    def end_alarm(self, alarm_id: int, status: str, by: str = "") -> bool:
        """闹钟响了 / 错过了 / 取消了。只改还没响的。"""
        if status not in ("rang", "missed", "cancelled"):
            raise MemoryRejected(f"不认识的闹钟状态：{status}")
        cursor = self.conn.execute(
            "UPDATE alarms SET status = ?, done_at = ?, by = ? WHERE id = ? AND status = 'pending'",
            (status, self._clock(), by, alarm_id),
        )
        return cursor.rowcount > 0

    # ---- 角色状态 ----

    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM agent_state WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_state(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO agent_state (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), self._clock()),
        )

    # ---- 导出 ----

    def export_data(self) -> dict[str, list[dict[str, Any]]]:
        """导出用：全部记忆（各种状态都有）、全部事项、全部交流记录。只读。"""
        rows = lambda sql: [dict(row) for row in self.conn.execute(sql)]  # noqa: E731
        return {
            "memories": rows("SELECT * FROM memories ORDER BY id"),
            "tasks": rows("SELECT * FROM pending_tasks ORDER BY id"),
            "messages": rows("SELECT id, at, role, text, complete FROM messages ORDER BY id"),
            "diary": rows("SELECT * FROM diary ORDER BY period_start, id"),
            "links": rows("SELECT * FROM memory_links ORDER BY a, b"),
            "self_model": rows("SELECT * FROM self_model ORDER BY id"),
            "self_model_evidence": rows("SELECT * FROM self_model_evidence ORDER BY self_id,original_id"),
            "self_model_history": rows("SELECT * FROM self_model_history ORDER BY id"),
            "personality_checkups": [dict(row, responses=json.loads(row["responses"])) for row in
                                    rows("SELECT * FROM personality_checkups ORDER BY id")],
        }

    # ---- 统计 ----

    def counts(self) -> dict[str, int]:
        one = lambda sql: int(self.conn.execute(sql).fetchone()[0])  # noqa: E731
        return {
            "events": one("SELECT count(*) FROM events"),
            "messages": one("SELECT count(*) FROM messages"),
            "memories": one("SELECT count(*) FROM memories WHERE status IN ('active', 'disputed')"),
            "disputed": one("SELECT count(*) FROM memories WHERE status = 'disputed'"),
            "tasks": one("SELECT count(*) FROM pending_tasks WHERE status = 'open'"),
            "blurred": one("SELECT count(*) FROM memories WHERE status IN ('active', 'disputed') AND blurred_at IS NOT NULL"),
            "links": one("SELECT count(*) FROM memory_links"),
            "diary": one("SELECT count(*) FROM diary"),
        }


class _Transaction:
    """with store._tx(): ... —— 中间出错时全部撤销。可以嵌套（内层不另开事务）。"""

    def __init__(self, conn) -> None:
        self._conn = conn
        self._owner = False

    def __enter__(self):
        if not self._conn.in_transaction:
            self._conn.execute("BEGIN")
            self._owner = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._owner:
            return
        self._conn.execute("ROLLBACK" if exc_type else "COMMIT")
