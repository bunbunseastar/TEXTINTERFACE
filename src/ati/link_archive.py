"""双向档案：各自拥有原件，只根据来源的变更序号更新另一端的检索表。"""
from __future__ import annotations

import re
import secrets

PAGE = 128
META = "link_archive_v2"
SOURCES = {"m": ("messages", "at,role,text,complete,event_id"),
           "f": ("memories", "content,status,created_at"),
           "d": ("diary", "title,content,created_at")}
ROLE = {"m": ("user", "character"), "f": ("memory",), "d": ("diary",)}


def keywords(topic):
    matches = re.finditer(r"(?=([一-鿿]{2}))|([a-zA-Z0-9_-]{3,})", topic[:180])
    return list(dict.fromkeys(m.group(1) or m.group(2) for m in matches))[:16]


def cursor(value):
    if not (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
            and (not value[0] or re.fullmatch("[a-f0-9]{32}", value[0]))
            and type(value[1]) is int and 0 <= value[1] < 2**63):
        raise ValueError("无效进度")
    return value


def validate_page(page):
    if page is None:
        return
    if not isinstance(page, dict) or set(page) != {"after", "end", "rows", "more"}:
        raise ValueError("无效分批记录")
    epoch, start = cursor(page["after"])
    rows = page["rows"]
    if not (epoch and type(page["end"]) is int and start <= page["end"] < 2**63
            and isinstance(rows, list) and len(rows) <= PAGE and type(page["more"]) is bool
            and (page["end"] > start) == bool(rows) and (rows or not page["more"])):
        raise ValueError("无效批次")
    for row in rows:
        if not isinstance(row, list) or len(row) != 5:
            raise ValueError("无效记录")
        kind, ident, at, role, text = row
        if not (kind in ("m", "f") and type(ident) is int and 0 < ident < 2**63 and type(at) is int
                and 0 <= at < 4102444800000 and (role == "gone" or role in ROLE[kind]) and isinstance(text, str)):
            raise ValueError("无效来源")
        text.encode("utf-8")


class Archive:
    def __init__(self, store, pair, restored=False):
        self.store = store
        self.db = store.conn
        self.pair = pair
        with store.transaction():
            meta = store.get_state(META) or {}
            if not meta:
                self._install()
            self.db.execute("CREATE INDEX IF NOT EXISTS link_speaker ON link_inbox(role,at,item)")
            if meta.get("pair") != pair:
                self.db.execute("DELETE FROM link_inbox")
                meta = {}
            self.epoch = secrets.token_hex(16) if restored or not meta else meta["epoch"]
            self.want = cursor(meta.get("want", ["", 0]))
            self._save(self.want)

    def _install(self):
        sql = self.db.execute
        sql("CREATE TABLE IF NOT EXISTS link_inbox(kind TEXT, item INTEGER, at INTEGER, role TEXT, text TEXT, "
            "PRIMARY KEY(kind,item))")
        sql("CREATE INDEX IF NOT EXISTS link_time ON link_inbox(at)")
        sql("CREATE TABLE IF NOT EXISTS link_out(seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, item INTEGER, UNIQUE(kind,item))")
        # 只保留每条原件最后一次变动的序号。删除也留下编号，不在待传表复制正文。
        for kind, (table, columns) in SOURCES.items():
            sql(f"INSERT OR IGNORE INTO link_out(kind,item) SELECT '{kind}',id FROM {table} ORDER BY id")
            for event, op in (("i", "INSERT"), ("u", "UPDATE OF " + columns), ("d", "DELETE")):
                owner = "old" if event == "d" else "new"
                sql(f"CREATE TRIGGER IF NOT EXISTS link_{kind}_{event} AFTER {op} ON {table} BEGIN "
                    f"INSERT OR REPLACE INTO link_out(kind,item) VALUES ('{kind}',{owner}.id); END")
        # 同一轮里的角色间交谈晚于文字落库时，也要重新判断这条文字是否应分享。
        sql("CREATE TRIGGER IF NOT EXISTS link_private AFTER INSERT ON action_history WHEN new.action='talk_to' BEGIN "
            "INSERT OR REPLACE INTO link_out(kind,item) SELECT 'm',id FROM messages WHERE event_id=new.event_id; END")

    def _save(self, want):
        self.store.set_state(META, {"pair": self.pair, "epoch": self.epoch, "want": want})

    def page(self, want):
        token, pos = cursor(want)
        if token != self.epoch:
            pos = 0
        records = self.db.execute("""
            SELECT q.seq,q.kind,q.item,coalesce(m.at,f.created_at,d.created_at,0) AS at,
              coalesce(m.role,CASE WHEN f.id IS NOT NULL THEN 'memory' WHEN d.id IS NOT NULL THEN 'diary' ELSE 'gone' END) AS role,
              coalesce(m.text,f.content,d.title||char(10)||d.content,'') AS text
            FROM link_out q
            LEFT JOIN messages m ON q.kind='m' AND m.id=q.item AND m.complete=1 AND NOT EXISTS
                (SELECT 1 FROM action_history a WHERE a.event_id=m.event_id AND a.action='talk_to')
            LEFT JOIN memories f ON q.kind='f' AND f.id=q.item AND f.status='active'
            LEFT JOIN diary d ON q.kind='d' AND d.id=q.item
            WHERE q.seq>? ORDER BY q.seq LIMIT ?""", (pos, PAGE + 1))
        end, size, rows, more = pos, 0, [], False
        for r in records:
            cost = len(r["text"].encode("utf-8"))
            if rows and (len(rows) >= PAGE or size + cost > 240000):
                more = True
                break
            rows.append([r["kind"], r["item"], int(r["at"] * 1000), r["role"], r["text"]])
            size += cost
            end = r["seq"]
        return {"after": [self.epoch, pos], "end": end, "rows": rows, "more": more}

    def accept(self, page):
        if page is None:
            return False
        validate_page(page)
        token, pos = page["after"]
        reset = token != self.want[0]
        if pos != (0 if reset else self.want[1]) or not reset and not page["rows"]:
            return False  # 已提交但回执丢失，直接返回最新断点
        want = [token, page["end"]]
        with self.store.transaction():
            if reset:
                self.db.execute("DELETE FROM link_inbox")
            for row in page["rows"]:
                if row[3] == "gone":
                    self.db.execute("DELETE FROM link_inbox WHERE kind=? AND item=?", row[:2])
                else:
                    self.db.execute("INSERT OR REPLACE INTO link_inbox VALUES (?,?,?,?,?)", row)
            self._save(want)
        self.want = want
        return True

    def clear(self):
        with self.store.transaction():
            self.db.execute("DELETE FROM link_inbox")
            self._save(["", 0])

    def counts(self):
        return dict(self.db.execute("SELECT kind,count(*) FROM link_inbox GROUP BY kind"))

    def find(self, query="", limit=40, group=None):
        where, args = [], []
        if group:
            where.append("kind='m'" if group == "m" else "kind!='m'")
        if query:
            where.append("instr(text,?)>0")
            args.append(query)
        clause = " WHERE " + " AND ".join(where) if where else ""
        return [list(row) for row in self.db.execute(
            "SELECT at,role,text FROM link_inbox" + clause + " ORDER BY at DESC,item DESC LIMIT ?", (*args, limit))]

    def last_contact(self):
        result = {}
        for role in ("user", "character"):
            row = self.db.execute("SELECT at FROM link_inbox WHERE role=? ORDER BY at DESC LIMIT 1", (role,)).fetchone()
            if row:
                result[role] = row[0] / 1000
        return result

    def _conversation(self, turns):
        # 手机可能在用户离开后连说许多句。按用户发言找对话，保留紧随其后的回答。
        anchors = self.db.execute(
            "SELECT item FROM link_inbox WHERE role='user' ORDER BY at DESC,item DESC LIMIT ?", (turns,)
        ).fetchall()
        by_id = {}
        for (item,) in anchors:
            rows = self.db.execute(
                "SELECT item,at,role,text FROM link_inbox WHERE kind='m' AND item>=? ORDER BY item LIMIT 4", (item,)
            )
            for ident, at, role, text in rows:
                if ident != item and role == "user":
                    break
                by_id[ident] = [at, role, text]
        for ident, at, role, text in self.db.execute(
            "SELECT item,at,role,text FROM link_inbox WHERE kind='m' ORDER BY item DESC LIMIT 4"
        ):
            by_id[ident] = [at, role, text]
        return [by_id[i] for i in sorted(by_id)]

    def recall(self, topic):
        recent = self._conversation(8 if "手机" in topic else 4)
        # 用原话中的关键词在整个副本里找，而不是只在预览页里找。
        keys = keywords(topic)
        related = []
        if keys:
            rank = "+".join("(instr(text,?)>0)" for _ in keys)
            for at, role, text, score in self.db.execute(
                    f"SELECT at,role,text,{rank} AS rank FROM link_inbox WHERE rank>0 ORDER BY rank DESC,at DESC LIMIT 14", keys):
                if [at, role, text] not in recent:
                    related.append([at, role, text])
        for row in self.find(limit=4, group="f"):
            if row not in related:
                related.append(row)
        return recent, related[:4]
