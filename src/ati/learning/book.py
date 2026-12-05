"""想了解的事、每一次学习、读书笔记：读写记忆库里的 learning_goals、learning_sessions、learning_notes。

只在 GUI 主线程里用（和 MemoryStore 同一个数据库连接）。
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from ati.memory.store import MemoryRejected, MemoryStore, day_start
from ati.memory.text import similarity

GOAL_ORIGINS = {"self": "她自己想到的", "sleep": "睡觉时想到的", "user": "用户替她加的"}
GOAL_STATUSES = {"open": "还想了解", "done": "学明白了", "dropped": "不学了"}
SESSION_STATUSES = {"running": "正在学", "done": "学完了", "failed": "没学成", "cancelled": "取消了"}

MIN_QUESTION = 2
MAX_QUESTION = 200
MAX_WHY = 300
MAX_NOTE = 400
MAX_OPINION = 400
#: 和一条还想了解的事这么像，就算同一件
DUPLICATE_GOAL = 0.8


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


class LearningBook:
    def __init__(self, memory: MemoryStore) -> None:
        self.memory = memory

    @property
    def conn(self):
        return self.memory.conn

    def _now(self) -> float:
        return self.memory._clock()  # noqa: SLF001 - 和记忆库用同一个时钟（测试里可以换）

    # ---- 想了解的事 ----

    def add_goal(
        self,
        question: str,
        why: str = "",
        *,
        origin: str,
        source_event_id: int | None = None,
        priority: int = 3,
        max_open: int = 1000,
    ) -> tuple[int, str]:
        """记下一件想了解的事。返回 (编号, added / duplicate)。和还想了解的某一件差不多时不新增。"""
        question, why = _clean(question), _clean(why)
        if origin not in GOAL_ORIGINS:
            raise MemoryRejected(f"不认识的来源：{origin}")
        if not MIN_QUESTION <= len(question) <= MAX_QUESTION:
            raise MemoryRejected(f"想了解的事要在 {MIN_QUESTION} 到 {MAX_QUESTION} 个字之间")
        if len(why) > MAX_WHY:
            why = why[:MAX_WHY]
        if not isinstance(priority, int) or not 1 <= priority <= 5:
            raise MemoryRejected("优先级必须是 1 到 5 的整数")
        open_goals = self.goals("open")
        for row in open_goals:
            if similarity(row["question"], question) >= DUPLICATE_GOAL:
                if priority > row["priority"]:
                    self.conn.execute("UPDATE learning_goals SET priority=?, updated_at=? WHERE id=?",
                                      (priority, self._now(), row["id"]))
                return row["id"], "duplicate"
        if len(open_goals) >= max_open:
            raise MemoryRejected(f"还没学的事已经有 {len(open_goals)} 件了（上限 {max_open}），先学几件或者放下几件")
        if source_event_id is not None and not self.memory.event_exists(source_event_id):
            source_event_id = None
        now = self._now()
        cursor = self.conn.execute(
            "INSERT INTO learning_goals (question, why, origin, priority, source_event_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (question, why, origin, priority, source_event_id, now, now),
        )
        return int(cursor.lastrowid), "added"

    def get_goal(self, goal_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM learning_goals WHERE id=?", (goal_id,)).fetchone()
        return dict(row) if row else None

    def goals(self, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        """还想了解的按优先级（高的在前）、再按时间（早的在前）；其余按更新时间，新的在前。"""
        if status == "open":
            rows = self.conn.execute(
                "SELECT * FROM learning_goals WHERE status='open' ORDER BY priority DESC, created_at, id LIMIT ?",
                (limit,),
            )
        elif status is not None:
            rows = self.conn.execute(
                "SELECT * FROM learning_goals WHERE status=? ORDER BY updated_at DESC, id DESC LIMIT ?", (status, limit)
            )
        else:
            rows = self.conn.execute(
                "SELECT * FROM learning_goals ORDER BY status='open' DESC, updated_at DESC, id DESC LIMIT ?", (limit,)
            )
        return [dict(row) for row in rows]

    def set_goal_status(self, goal_id: int, status: str, note: str = "") -> bool:
        if status not in GOAL_STATUSES:
            raise MemoryRejected(f"不认识的状态：{status}")
        cursor = self.conn.execute(
            "UPDATE learning_goals SET status=?, note=?, updated_at=? WHERE id=?",
            (status, _clean(note)[:200], self._now(), goal_id),
        )
        return cursor.rowcount > 0

    def delete_goal(self, goal_id: int) -> bool:
        """用户在「她在学什么」里删掉一件。学过的笔记和过程留着（不再连着这件事）。"""
        with self.memory.transaction():
            self.conn.execute("UPDATE learning_sessions SET goal_id=NULL WHERE goal_id=?", (goal_id,))
            self.conn.execute("UPDATE learning_notes SET goal_id=NULL WHERE goal_id=?", (goal_id,))
            cursor = self.conn.execute("DELETE FROM learning_goals WHERE id=?", (goal_id,))
        return cursor.rowcount > 0

    def learned(self, goal_id: int, answered: bool) -> None:
        """学了一次：次数加一；学明白了就标为 done。"""
        now = self._now()
        self.conn.execute(
            "UPDATE learning_goals SET sessions=sessions+1, last_learned_at=?, updated_at=?, "
            "status=CASE WHEN ? THEN 'done' ELSE status END WHERE id=?",
            (now, now, 1 if answered else 0, goal_id),
        )

    # ---- 每一次学习 ----

    def start_session(self, goal_id: int | None, question: str, event_id: int | None) -> int:
        cursor = self.conn.execute(
            "INSERT INTO learning_sessions (goal_id, question, event_id, status, started_at) VALUES (?, ?, ?, 'running', ?)",
            (goal_id, question, event_id, self._now()),
        )
        return int(cursor.lastrowid)

    def update_session(self, session_id: int, *, steps: list[dict[str, Any]] | None = None, **fields: Any) -> None:
        allowed = {"status", "calls", "searches", "reads", "summary", "ended_at"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"不能改这些：{unknown}")
        if steps is not None:
            fields["steps"] = json.dumps(steps, ensure_ascii=False)
        if not fields:
            return
        names = ", ".join(f"{key}=?" for key in fields)
        self.conn.execute(f"UPDATE learning_sessions SET {names} WHERE id=?", (*fields.values(), session_id))

    def get_session(self, session_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM learning_sessions WHERE id=?", (session_id,)).fetchone()
        return self._session(row) if row else None

    def sessions(self, limit: int = 200, *, goal_id: int | None = None) -> list[dict[str, Any]]:
        if goal_id is None:
            rows = self.conn.execute("SELECT * FROM learning_sessions ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self.conn.execute(
                "SELECT * FROM learning_sessions WHERE goal_id=? ORDER BY id DESC LIMIT ?", (goal_id, limit)
            )
        return [self._session(row) for row in rows]

    @staticmethod
    def _session(row) -> dict[str, Any]:
        data = dict(row)
        try:
            data["steps"] = json.loads(data.get("steps") or "[]")
        except ValueError:
            data["steps"] = []
        return data

    def sessions_today(self) -> int:
        """今天开始了几次学习（按本地日期；没学成的也算，因为调用已经花了）。"""
        since = day_start(self._now())
        return int(self.conn.execute(
            "SELECT count(*) FROM learning_sessions WHERE started_at >= ?", (since,)
        ).fetchone()[0])

    def calls_today(self) -> int:
        since = day_start(self._now())
        return int(self.conn.execute(
            "SELECT coalesce(sum(calls), 0) FROM learning_sessions WHERE started_at >= ?", (since,)
        ).fetchone()[0])

    def close_leftovers(self) -> int:
        """上一次程序退出时还没学完的：标为没学成。"""
        cursor = self.conn.execute(
            "UPDATE learning_sessions SET status='failed', ended_at=coalesce(ended_at, started_at), "
            "summary=CASE WHEN summary='' THEN '程序退出时还没学完' ELSE summary END WHERE status='running'"
        )
        return cursor.rowcount

    # ---- 读书笔记 ----

    def add_note(
        self,
        *,
        session_id: int,
        goal_id: int | None,
        content: str,
        opinion: str = "",
        sources: Iterable[dict[str, str]] = (),
        confidence: float = 0.5,
        memory_id: int | None = None,
        opinion_memory_id: int | None = None,
    ) -> int:
        cursor = self.conn.execute(
            "INSERT INTO learning_notes (session_id, goal_id, content, opinion, sources, confidence, memory_id, "
            "opinion_memory_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id, goal_id, _clean(content)[:MAX_NOTE], _clean(opinion)[:MAX_OPINION],
                json.dumps(list(sources), ensure_ascii=False), max(0.0, min(1.0, float(confidence))),
                memory_id, opinion_memory_id, self._now(),
            ),
        )
        return int(cursor.lastrowid)

    def notes(self, *, session_id: int | None = None, goal_id: int | None = None, limit: int = 500) -> list[dict[str, Any]]:
        where, args = [], []
        if session_id is not None:
            where.append("session_id=?")
            args.append(session_id)
        if goal_id is not None:
            where.append("goal_id=?")
            args.append(goal_id)
        sql = "SELECT * FROM learning_notes" + (" WHERE " + " AND ".join(where) if where else "")
        rows = self.conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))
        result = []
        for row in rows:
            data = dict(row)
            try:
                data["sources"] = json.loads(data["sources"] or "[]")
            except ValueError:
                data["sources"] = []
            result.append(data)
        return result

    def counts(self) -> dict[str, int]:
        one = lambda sql: int(self.conn.execute(sql).fetchone()[0])  # noqa: E731
        return {
            "open": one("SELECT count(*) FROM learning_goals WHERE status='open'"),
            "done": one("SELECT count(*) FROM learning_goals WHERE status='done'"),
            "sessions": one("SELECT count(*) FROM learning_sessions"),
            "notes": one("SELECT count(*) FROM learning_notes"),
        }
