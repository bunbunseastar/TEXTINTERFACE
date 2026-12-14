"""有方向的关系。每个人只读写自己的记忆库；正式人设和「认识的人」永远另算。"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from ati.core.conversation import Turn
from ati.core.events import USER_MESSAGE
from ati.memory.database import latest_version
from ati.memory.store import MemoryStore

log = logging.getLogger("ati.bonds")
USER = "user"


def peer(character_id: str) -> str:
    return "persona:" + character_id


@dataclass(frozen=True)
class Bond:
    contacts: int = 0
    closeness: int = 0
    trust: int = 0

    @property
    def close(self) -> bool:
        return self.closeness >= 6 or self.trust >= 6

    def tendency(self, other: bool) -> str:
        if self.trust <= -4:
            if self.closeness >= 6:
                return "虽然亲近，心里还有戒备。可以坦白犹豫，不急着交底。"
            return "还有戒心。先确认对方的意思，留些余地，不急着交底。"
        if self.closeness <= -4:
            return "现在想保持距离。可以回应分歧或试着和解，不必勉强亲近。"
        if self.close:
            if other:
                return "相处自在。可以主动找她聊、靠近或开玩笑，留意她的反应。"
            return "相处自在。可以主动提起共同经历、分享心事或坦率说出不同意见。"
        if self.closeness < 0 or self.trust < 0:
            return "还有点生疏或不快。先听听对方的想法，别急着亲近。"
        if self.closeness > 0 or self.trust > 0:
            return "渐渐愿意接近。可以主动接一句话，或提起让你改变看法的那件事。"
        if self.contacts >= 5:
            return "相处过不少次了，可以接着之前的事聊；熟悉不等于信任。"
        return "按原有设定和实际相处判断，不预设好恶。"


class BondHistory(QObject):
    """用户可查看和纠正的部分。她不在时只短暂打开已有的同版本记忆库，不启动角色。"""

    changed = Signal()

    def __init__(self, connect, parent: QObject | None = None):
        super().__init__(parent)
        self._connect = connect

    @classmethod
    def absent(cls, path: Path) -> BondHistory | None:
        if not path.is_file():
            return None

        @contextmanager
        def connect():
            uri = path.absolute().as_uri() + "?mode=rw"
            with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=0.2)) as db:
                db.row_factory = sqlite3.Row
                if db.execute("SELECT max(version) FROM schema_version").fetchone()[0] != latest_version():
                    raise sqlite3.DatabaseError("请先叫她来，更新记忆库后再查看")
                yield db

        try:
            with connect() as db:
                db.execute("SELECT id FROM bond_history LIMIT 0")
        except sqlite3.Error:
            return None
        return cls(connect)

    def get(self, target: str) -> Bond:
        with self._connect() as db:
            row = db.execute(
                "SELECT contacts,closeness,trust FROM bond_history WHERE target=? ORDER BY id DESC LIMIT 1", (target,)
            ).fetchone()
        return Bond(**dict(row)) if row else Bond()

    def changes(self, target: str, limit: int = 12, before: int | None = None) -> list[dict]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM bond_history WHERE target=? AND reason<>'' AND id<? ORDER BY id DESC LIMIT ?",
                (target, before if before is not None else 2**63 - 1, limit),
            )
            return [dict(row) for row in rows]

    def _append(self, target: str, bond: Bond, source: str, reason: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO bond_history(target,at,contacts,closeness,trust,source,reason) VALUES(?,?,?,?,?,?,?)",
                (target, time.time(), bond.contacts, bond.closeness, bond.trust, source, reason),
            )

    def correct(self, target: str, closeness: int, trust: int, reason: str) -> None:
        if not all(type(n) is int and -100 <= n <= 100 for n in (closeness, trust)):
            raise ValueError("亲近和信任要在 −100 到 100 之间")
        if len(reason) > 100:
            raise ValueError("原因请写在 100 字以内")
        self._append(target, Bond(self.get(target).contacts, closeness, trust), "owner", reason.strip() or "用户纠正了这段感受")
        self.changed.emit()


class BondBook(BondHistory):
    def __init__(self, store: MemoryStore, parent: QObject | None = None):
        super().__init__(lambda: nullcontext(store.conn), parent)
        self.store = store

    def just_dismissed(self, by: str) -> bool:
        row = self.store.conn.execute(
            "SELECT source FROM bond_history WHERE target=? ORDER BY id DESC LIMIT 1", (peer(by),)
        ).fetchone()
        return bool(row and row["source"] == "dismissed")

    def parting(self, other_id: str, name: str, *, dismissed: bool) -> bool:
        """各记自己经历的事，不互传感受，也不替谁扣分。返回此前是否亲近。"""
        target = peer(other_id)
        if dismissed:
            source, fact = "dismissed", f"{name}没问你的意见，直接关了你的窗口。"
        else:
            source, fact = "sent_away", f"你没问{name}的意见，直接关了她的窗口。这样做很粗鲁。"
        try:
            old = self.get(target)
            self._append(target, Bond(old.contacts + 1, old.closeness, old.trust), source, fact)
        except sqlite3.Error:
            log.exception("没能记下送走同住者的事")
            return False
        self.changed.emit()
        return old.close

    @staticmethod
    def _contacts(turn: Turn) -> dict[str, str]:
        targets = {}
        if turn.event == USER_MESSAGE and turn.texts:
            targets["user"] = USER
        if turn.peer_id:
            targets["other"] = peer(turn.peer_id)
        return targets

    def finish(self, turn: Turn) -> None:
        if not turn.decision or turn.failure or any(r.status == "cancelled" for r in turn.results):
            return
        targets = self._contacts(turn)
        if not targets:
            return
        change = turn.decision.bond
        try:
            with self.store.transaction():
                for kind, target in targets.items():
                    old = self.get(target)
                    c, t = old.closeness, old.trust
                    reason = ""
                    if change and change.target == kind and (change.closeness or change.trust):
                        # 生成回复期间用户刚纠正过，不让基于旧关系的判断盖过去。
                        corrected = self.store.conn.execute(
                            "SELECT 1 FROM bond_history WHERE target=? AND source='owner' AND at>? LIMIT 1",
                            (target, turn.at),
                        ).fetchone()
                        if not corrected:
                            c = max(-100, min(100, c + change.closeness))
                            t = max(-100, min(100, t + change.trust))
                            reason = change.why
                    self._append(target, Bond(old.contacts + 1, c, t), "model" if reason else "contact", reason)
        except sqlite3.Error:
            log.exception("记录相处时出错，本轮关系不变")
            return
        self.changed.emit()

    def describe(self, turn: Turn, user_name: str, other_id: str | None, other_name: str) -> str:
        lines = []
        available = []
        people = [("user", USER, user_name or "用户")]
        if other_id:
            people.append(("other", peer(other_id), other_name))
        contacts = self._contacts(turn)
        try:
            for kind, target, name in people:
                if contacts.get(kind) == target:
                    available.append(kind)
                b = self.get(target)
                recent = self.changes(target, 1)
                if not b.contacts and not recent:
                    continue
                lines.append(f"你对{name}（{kind}）：直接相处 {b.contacts} 次，亲近 {b.closeness:+d}，"
                             f"信任 {b.trust:+d}。{b.tendency(kind == 'other')}")
                if recent:
                    source = {"owner": "用户纠正", "model": "你当时的感受"}.get(recent[0]["source"], "发生过")
                    lines.append(f"{source}：{json.dumps(recent[0]['reason'], ensure_ascii=False)}")
        except sqlite3.Error:
            log.exception("这次读不到关系记录")
            return ""
        if lines:
            lines.append("这些只是你单方面的感受，不能替对方表态；让相处方式自然体现，不用报分数。")
        if available:
            lines.append("这次可选的 bond.target：" + "、".join(available) + "。user 是用户，other 是直接与你互动的同住者。")
        elif lines:
            lines.append("本轮没有直接互动，不更新关系。")
        return "\n".join(lines)
