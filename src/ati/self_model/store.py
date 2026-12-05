"""自我认识的账本：不可改写的提议 + 追加的状态历史。只操作当前人设的记忆库。"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from ati.memory.store import MemoryRejected, MemoryStore, date_start
from ati.memory.text import topic_units
from ati.self_model.schema import CORE_QUESTIONS, KINDS, GrowthSection, Proposal, Review
from ati.settings.growth_mode import GrowthMode

DAY = 86400
SUMMARY_CHARS = 900
# 只拦明确的核心身份声明；例如「我喜欢听家人讲故事」不是在改家人关系。
# 其余语义冲突由独立审查判断，不按出现某个角色的名字来判断。
_CORE_CLAIM = re.compile(
    r"我(?:的(?:真名|本名|身份|出生地|生父|生母|亲生父母)(?:其实)?是|(?:原本|现在|其实)?(?:名叫|改名为|出生于|来自)|不再是.{0,12}的(?:女儿|儿子))"
    r"|(?:世界观|核心设定)(?:改成|改为|是)|\bmy (?:real name|birthplace|birth mother|biological father) is\b", re.I
)


class SelfModel:
    def __init__(self, memory: MemoryStore, settings: GrowthSection, *, clock: Callable[[], float] = time.time):
        self.memory = memory
        self._mode = GrowthMode(memory.db.data_dir)
        self.settings = settings
        self.clock = clock
        self.allowed = tuple(KINDS)
        self.core = ""
        self.core_version = ""

    @property
    def db(self):
        return self.memory.conn

    def configure(self, core: str, allowed, *, lore_text: str | None = None) -> None:
        """审查只对当时的人设有效。跨重启识别人设修订，不把正式人设复制进记忆库。"""
        if not core.strip():
            raise ValueError("审查需要当前角色的正式设定")
        version = hashlib.blake2s((core + "\0" + (lore_text or "")).encode("utf-8")).hexdigest()
        with self.memory.transaction():
            previous = self.memory.get_state("growth_core_version")
            if previous != version:
                for row in self.db.execute("SELECT id,status FROM self_model WHERE verdict!=''").fetchall():
                    if row["status"] == "rejected":
                        continue
                    self.db.execute("UPDATE self_model SET verdict='',review_reason='' WHERE id=?", (row["id"],))
                    status = "review" if row["status"] in ("pending", "active") else row["status"]
                    self._change(row["id"], status, "core_changed", "正式设定已更新，原审查不再适用")
                self.memory.set_state("growth_core_version", version)
        self.core, self.core_version, self.allowed = core, version, tuple(allowed)

    @property
    def automatic(self) -> bool:
        return self._mode.automatic

    def set_automatic(self, enabled: bool) -> None:
        self._mode.save(enabled)

    def material(self) -> list[dict]:
        """最近的有效经历；日期取来源事件，而非集中整理成记忆的那一天。"""
        return [dict(r) for r in self.db.execute(
            "WITH numbered AS (SELECT m.id,m.content,m.source_event_id,e.at, row_number() OVER "
            "(PARTITION BY date(e.at,'unixepoch','localtime') ORDER BY m.id DESC) AS per_day "
            "FROM memories m JOIN events e ON e.id=m.source_event_id WHERE m.status='active') "
            "SELECT id,content,source_event_id,at FROM numbered ORDER BY per_day,id DESC LIMIT 40"
        )]

    def enough(self, rows) -> bool:
        return (len(rows) >= self.settings.min_memories and
                len({dt.date.fromtimestamp(r["at"]) for r in rows}) >= self.settings.min_days)

    def _change(self, item: int, status: str, event: str, note: str) -> None:
        now = self.clock()
        self.db.execute("UPDATE self_model SET status=?,updated_at=? WHERE id=?", (status, now, item))
        self.db.execute("INSERT INTO self_model_history(self_id,status,event,reason,at) VALUES(?,?,?,?,?)",
                        (item, status, event, note, now))

    def _insert(self, kind, content, reason, origin) -> tuple[int, bool]:
        if kind not in self.allowed:
            raise MemoryRejected("这个种类不在人设允许的成长范围里")
        if not 1 <= len(content) <= 300 or not content.strip():
            raise MemoryRejected("请写 1 到 300 字的自我认识")
        content = content.strip()
        row = self.db.execute("SELECT id FROM self_model WHERE kind=? AND content=?", (kind, content)).fetchone()
        if row:
            return row[0], False
        now = self.clock()
        item = self.db.execute(
            "INSERT INTO self_model(kind,content,reason,origin,status,created_at,updated_at) "
            "VALUES(?,?,?,?,'review',?,?)", (kind, content, reason, origin, now, now)
        ).lastrowid
        self._change(item, "review", "submit", reason)
        if _CORE_CLAIM.search(content):
            self._review(item, "conflict", "这句话直接改动了身份、来历、家人关系或世界观")
        return item, True

    def from_user(self, kind: str, content: str, user_name: str) -> int:
        with self.memory.transaction():
            item, new = self._insert(kind, content, f"{user_name}告诉我的", "user")
            if not new:
                raise MemoryRejected("已经有相同的记录，请查看原提议")
            return item

    def from_sleep(self, proposal: Proposal, shown: Mapping[int, dict]) -> int:
        ids = set(proposal.evidence)
        if not ids <= shown.keys():
            raise MemoryRejected("引用了本次整理没见过的记忆")
        rows = [shown[i] for i in ids]
        if not self.enough(rows):
            raise MemoryRejected(f"证据至少要有 {self.settings.min_memories} 条，来自 {self.settings.min_days} 个不同的日子")
        with self.memory.transaction():
            for r in rows:
                live = self.memory.get_memory(r["id"])
                if (not live or live["status"] != "active" or live["content"] != r["content"]
                        or live["source_event_id"] != r["source_event_id"]):
                    raise MemoryRejected("整理期间证据已改变")
            item, new = self._insert(proposal.kind, proposal.content, proposal.reason, "sleep")
            row = self.get(item)
            if not new and (row["origin"] != "sleep" or row["status"] in ("rejected", "retired")):
                return item  # 不复活被否决的认识，也不改用户亲写的来源
            before = self.db.total_changes
            self.db.executemany(
                "INSERT OR IGNORE INTO self_model_evidence(self_id,original_id,memory_id) VALUES(?,?,?)",
                [(item, i, i) for i in sorted(ids)]
            )
            if not new and self.db.total_changes != before:
                self._change(item, row["status"], "evidence", "又有了支持这条认识的经历")
            return item

    def get(self, item: int) -> dict:
        row = self.db.execute("SELECT * FROM self_model WHERE id=?", (item,)).fetchone()
        if row is None:
            raise MemoryRejected("这条记录已经不存在，请刷新")
        return dict(row)

    def items(self, status: str | None = None) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM self_model " + ("WHERE status=? " if status else "") +
            "ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'review' THEN 1 WHEN 'active' THEN 2 ELSE 3 END, id DESC",
            (status,) if status else ())]

    def evidence(self, item: int) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT x.original_id AS id,m.content,m.status,e.at FROM self_model_evidence x "
            "LEFT JOIN memories m ON m.id=x.memory_id LEFT JOIN events e ON e.id=m.source_event_id "
            "WHERE x.self_id=? ORDER BY e.at,x.original_id", (item,))]

    def history(self, item: int) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM self_model_history WHERE self_id=? ORDER BY id DESC", (item,))]

    def _supported(self, row: dict) -> bool:
        return row["origin"] == "user" or self.enough([r for r in self.evidence(row["id"]) if r["status"] == "active"])

    def _review(self, item: int, verdict: str, reason: str) -> None:
        self.db.execute("UPDATE self_model SET verdict=?,review_reason=? WHERE id=?", (verdict, reason, item))
        self._change(item, "rejected" if verdict == "conflict" else "pending", "review", reason)

    def reviewed(self, item: int, review: Review, version: str) -> None:
        with self.memory.transaction():
            row = self.get(item)
            if row["status"] != "review" or version != self.core_version:
                raise MemoryRejected("提议或人设已变，这次审查不采用")
            verdict = "conflict" if review.touches_core else review.verdict
            self._review(item, verdict, review.reason)
            if self.automatic and verdict == "compatible" and self._supported(row) and row["kind"] in self.allowed:
                if self.week_left():
                    self.approve(item, automatic=True)
                else:
                    self._change(item, "pending", "auto_wait", "审查相容，等最近七天的生效名额")

    def release_waiting(self) -> None:
        """只续办明确在自动模式下排过队的记录；切换模式不会批掉原来留给用户的提议。"""
        if not self.automatic:
            return
        for row in reversed(self.items("pending")):
            if not self.week_left():
                break
            if (row["verdict"] == "compatible" and row["kind"] in self.allowed and self._supported(row)
                    and self.db.execute(
                        "SELECT event FROM self_model_history WHERE self_id=? AND event!='evidence' ORDER BY id DESC LIMIT 1",
                        (row["id"],)).fetchone()[0] == "auto_wait"):
                self.approve(row["id"], automatic=True)

    def week_left(self) -> int:
        n = self.db.execute("SELECT count(*) FROM self_model_history WHERE event='activate' AND at>?",
                            (self.clock() - 7 * DAY,)).fetchone()[0]
        return max(0, self.settings.max_per_week - n)

    def approve(self, item: int, *, automatic: bool = False) -> None:
        with self.memory.transaction():
            row = self.get(item)
            if row["status"] != "pending" or row["verdict"] not in ("compatible", "uncertain"):
                raise MemoryRejected("只能批准独立审查后留下的待批提议")
            if automatic and (not self.automatic or row["verdict"] != "compatible"):
                raise MemoryRejected("这一条需要你亲自批准")
            if row["kind"] not in self.allowed or not self._supported(row):
                raise MemoryRejected("当前允许的种类或有效证据不满足门槛")
            if not self.week_left():
                raise MemoryRejected("最近七天的生效名额已用完，提议会保留")
            self._change(item, "active", "activate", "审查相容，按用户设置自动生效" if automatic else "用户逐条批准")

    def withdraw(self, item: int) -> None:
        with self.memory.transaction():
            status = self.get(item)["status"]
            if status not in ("active", "pending", "review"):
                raise MemoryRejected("这条认识已不在使用")
            self._change(item, "retired" if status == "active" else "rejected", "withdraw",
                         "用户撤回" if status == "active" else "用户不采用")

    def effective(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT s.*,count(e.id) AS proofs,count(DISTINCT date(e.at,'unixepoch','localtime')) AS days "
            "FROM self_model s LEFT JOIN self_model_evidence x ON x.self_id=s.id "
            "LEFT JOIN memories m ON m.id=x.memory_id AND m.status='active' "
            "LEFT JOIN events e ON e.id=m.source_event_id WHERE s.status='active' GROUP BY s.id")
        result = []
        for r in rows:
            if r["kind"] not in self.allowed or (r["origin"] != "user" and
                    (r["proofs"] < self.settings.min_memories or r["days"] < self.settings.min_days)):
                continue
            age = max(0, (self.clock() - r["created_at"]) / DAY)
            strength = min(1.0, 0.3 + 0.08 * r["proofs"] + min(0.35, age / 365))
            result.append(dict(r, strength=strength))
        return result

    def summary(self, topic: str = "", semantic: Mapping[int, float] | None = None) -> str:
        units = topic_units(topic)
        def score(r):
            relevant = len(units & topic_units(r["content"])) / max(1, len(units))
            return (max(relevant, (semantic or {}).get(r["id"], 0)), r["strength"], r["id"])
        lines = []
        for r in sorted(self.effective(), key=score, reverse=True):
            line = f"- {KINDS[r['kind']]}：{r['content']}"
            if sum(map(len, lines)) + len(lines) + len(line) <= SUMMARY_CHARS:
                lines.append(line)
        return "\n".join(lines)

    def rollback(self, day: dt.date) -> int:
        """恢复所选本地日期结束时已生效的集合。留新历史，不抹旧历史或恢复旧版核心。"""
        if day > dt.date.fromtimestamp(self.clock()):
            raise MemoryRejected("不能回到未来")
        end = date_start(day + dt.timedelta(days=1))
        with self.memory.transaction():
            targets = {r["self_id"]: r["status"] for r in self.db.execute(
                "SELECT self_id,status FROM self_model_history WHERE at<? ORDER BY at,id", (end,))}
            n = 0
            for row in self.items():
                wanted = targets.get(row["id"]) == "active"
                if wanted == (row["status"] == "active"):
                    continue
                approved = self.db.execute(
                    "SELECT 1 FROM self_model_history WHERE self_id=? AND event='activate' AND id>"
                    "(SELECT coalesce(max(id),0) FROM self_model_history WHERE self_id=? AND event='core_changed')",
                    (row["id"], row["id"])).fetchone() if wanted else None
                if wanted and (not approved or row["verdict"] not in ("compatible", "uncertain")
                               or row["kind"] not in self.allowed or not self._supported(row)):
                    raise MemoryRejected(f"#{row['id']} 的现有设定或证据已变，不能恢复；本次未作改动")
                self._change(row["id"], "active" if wanted else "retired", "rollback", f"用户恢复到 {day.isoformat()} 日末")
                n += 1
            return n

    def questions(self) -> list[str]:
        return list(CORE_QUESTIONS) + self.memory.get_state("growth_questions", [])

    def add_question(self, question: str) -> None:
        q = question.strip()
        existing = self.questions()
        if not 1 <= len(q) <= 160 or q in existing or len(existing) >= 10:
            raise MemoryRejected("问题须为 1–160 字、不重复，题目总数最多 10 道")
        self.memory.set_state("growth_questions", existing[len(CORE_QUESTIONS):] + [q])

    def save_checkup(self, questions: list[str], answers: list[str], model: str) -> None:
        if len(answers) != len(questions):
            raise MemoryRejected("体检回答没有与问题一一对应，本次不归档")
        responses = dict(zip(questions, answers, strict=True))
        self.db.execute("INSERT INTO personality_checkups(at,model,responses) VALUES(?,?,?)",
                        (self.clock(), model, json.dumps(responses, ensure_ascii=False)))

    def checkups(self) -> list[dict[str, Any]]:
        return [dict(r, responses=json.loads(r["responses"])) for r in self.db.execute(
            "SELECT * FROM personality_checkups ORDER BY id")]
