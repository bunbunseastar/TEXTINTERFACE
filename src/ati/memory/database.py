"""记忆数据库：data/memory.sqlite3 的打开、版本迁移、损坏处理、备份与恢复。

这里只管「文件和表结构」，不管记忆的含义（见 store.py）。

保护用户数据的原则：

- 任何情况下都不删除数据库文件。损坏的文件改名留在原处（memory.corrupt-时间.sqlite3），
  然后从最近一次备份恢复；没有备份时才新建一个空的数据库。发生了什么写进 problem，由界面告诉用户。
- 升级表结构之前先做一次备份。迁移在一个事务里完成，失败时数据库保持原样。
- 数据库版本比程序认识的还新（例如用新版本程序打开过）时不做任何修改，只读也不行：直接报错，
  避免旧程序把新数据写坏。
- 只在 GUI 主线程里使用同一个连接。
"""
from __future__ import annotations

import datetime as dt
import logging
import shutil
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("ati.memory")

FILENAME = "memory.sqlite3"
BACKUP_DIR = "backups"
BACKUP_PREFIX = "memory-"
#: 自动备份最多保留几份（手动备份不计入，也不会被自动删除）
KEEP_AUTO_BACKUPS = 10


class DatabaseError(Exception):
    """数据库无法使用，并且程序不能自行处理（例如版本比程序新）。"""


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    apply: Callable[[sqlite3.Connection], None]


def run_script(conn: sqlite3.Connection, script: str) -> None:
    """逐条执行一段 SQL。不用 executescript：它会先提交当前的事务，迁移就不在事务里了。"""
    statement = ""
    for line in script.splitlines(keepends=True):
        if not statement and (not line.strip() or line.lstrip().startswith("--")):
            continue
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError(f"SQL 没有写完：{statement[:80]}")


def _v1(conn: sqlite3.Connection) -> None:
    run_script(
        conn,
        """
        -- 所有运行事件：用户消息、自主唤醒、程序启动、窗口事件、动作完成、程序退出……
        CREATE TABLE events (
            id INTEGER PRIMARY KEY,
            at REAL NOT NULL,
            type TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '[]',   -- JSON 数组：程序写的事实说明
            session_id INTEGER,
            turn INTEGER                          -- 本次运行中的第几轮（没有对应的一轮时为空）
        );
        CREATE INDEX events_at ON events(at);

        -- 用户和角色之间实际出现在窗口里的文字
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY,
            at REAL NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('user', 'character')),
            text TEXT NOT NULL,
            event_id INTEGER REFERENCES events(id),
            complete INTEGER NOT NULL DEFAULT 1   -- 角色的话没输出完就被取消时为 0
        );
        CREATE INDEX messages_at ON messages(at);
        CREATE VIRTUAL TABLE messages_fts USING fts5(text, content='messages', content_rowid='id', tokenize='trigram');
        CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
        END;

        -- 每个动作的执行结果
        CREATE TABLE action_history (
            id INTEGER PRIMARY KEY,
            at REAL NOT NULL,
            event_id INTEGER REFERENCES events(id),
            action TEXT NOT NULL,
            params TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            code TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX action_history_at ON action_history(at);

        -- 长期记忆。category：episodic 情景 / semantic 语义 / procedural 程序性 / relational 关系。
        -- kind：user_stated 用户明确告知 / observed 实际发生 / inferred 角色推测 / experience 自己形成的经验。
        -- status：active 有效 / disputed 与其他记忆矛盾，待确认 / superseded 被更新的记忆取代 / invalid 已失效。
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY,
            category TEXT NOT NULL,
            kind TEXT NOT NULL,
            content TEXT NOT NULL,
            source_event_id INTEGER REFERENCES events(id),
            origin TEXT NOT NULL,                 -- extraction / reflection / remember / user
            importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
            confidence REAL NOT NULL DEFAULT 0.7 CHECK (confidence BETWEEN 0 AND 1),
            status TEXT NOT NULL DEFAULT 'active',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            last_accessed_at REAL,
            access_count INTEGER NOT NULL DEFAULT 0,
            seen_count INTEGER NOT NULL DEFAULT 1,  -- 同样的内容又被提出过几次（去重时累加）
            replaced_by INTEGER REFERENCES memories(id),
            note TEXT NOT NULL DEFAULT ''         -- 程序记下的说明，例如为什么失效、和哪条矛盾
        );
        CREATE INDEX memories_status ON memories(status);

        -- 互相矛盾的记忆
        CREATE TABLE memory_conflicts (
            memory_id INTEGER NOT NULL REFERENCES memories(id),
            other_id INTEGER NOT NULL REFERENCES memories(id),
            at REAL NOT NULL,
            resolved INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (memory_id, other_id)
        );

        -- 尚未完成的事项
        CREATE TABLE pending_tasks (
            id INTEGER PRIMARY KEY,
            content TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dropped')),
            source_event_id INTEGER REFERENCES events(id),
            origin TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            note TEXT NOT NULL DEFAULT ''
        );

        -- 角色状态（键值）。例如上一次运行的开始和结束时间、记忆整理进行到哪一条事件。
        CREATE TABLE agent_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at REAL NOT NULL
        );

        -- 每一次程序运行
        CREATE TABLE sessions (
            id INTEGER PRIMARY KEY,
            started_at REAL NOT NULL,
            ended_at REAL,
            provider TEXT NOT NULL DEFAULT ''
        );
        """
    )


def _v2(conn: sqlite3.Connection) -> None:
    run_script(
        conn,
        """
        -- 向量（P9）：每条长期记忆、资料库的每一条，用某个向量模型算出来的一串数字，用来按意思想起来。
        -- item_type：memory 长期记忆（item_key 是记忆编号）/ lore 资料库（item_key 是这一条文字的摘要值）。
        -- model：哪个向量模型算的（换了模型就要重新算）。text_hash：算的时候文字是什么样（改过就要重新算）。
        -- vector：float32 小端序，已经归一化。
        CREATE TABLE embeddings (
            item_type TEXT NOT NULL,
            item_key TEXT NOT NULL,
            model TEXT NOT NULL,
            text_hash TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vector BLOB NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY (item_type, item_key, model)
        );
        CREATE INDEX embeddings_model ON embeddings(model);
        """,
    )


def _v3(conn: sqlite3.Connection) -> None:
    run_script(
        conn,
        """
        -- 拟人记忆（P10）。
        -- stability：稳定度（天）。强度 = exp(-距离上次巩固的天数 / 稳定度)；0 表示还没定，按重要程度和情绪算初始值。
        -- reinforced_at：上一次被想起、被再次提起的时间（强度从这里开始往下掉）。为空时用 last_accessed_at 或 created_at。
        -- emotion、emotion_intensity：这件事带着的情绪和强度（整理记忆时由模型标出）。
        -- gist：大意。强度低于设定值时，想起来只有大意，原文还在。
        -- blurred_at：从什么时候起变模糊了（为空表示清楚）。只有再次被提起、或者用户改过，才重新清楚。
        ALTER TABLE memories ADD COLUMN stability REAL NOT NULL DEFAULT 0;
        ALTER TABLE memories ADD COLUMN reinforced_at REAL;
        ALTER TABLE memories ADD COLUMN emotion TEXT NOT NULL DEFAULT '';
        ALTER TABLE memories ADD COLUMN emotion_intensity REAL NOT NULL DEFAULT 0;
        ALTER TABLE memories ADD COLUMN gist TEXT NOT NULL DEFAULT '';
        ALTER TABLE memories ADD COLUMN blurred_at REAL;

        -- 两条记忆之间的关系：same_person 同一个人 / same_event 同一件事 / cause 前因后果（a 导致 b）/
        -- same_topic 同一个话题 / later_known 后来知道（a 是旧的，b 是后来知道的新版本）。
        CREATE TABLE memory_links (
            a INTEGER NOT NULL REFERENCES memories(id),
            b INTEGER NOT NULL REFERENCES memories(id),
            relation TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 0.5,
            origin TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            PRIMARY KEY (a, b, relation)
        );
        CREATE INDEX memory_links_b ON memory_links(b);

        -- 日记：day 日记 / week 周记 / chapter 章节。她自己写的，第一人称。
        -- memory_ids：这一段连着的关键记忆（JSON 数组）。
        CREATE TABLE diary (
            id INTEGER PRIMARY KEY,
            level TEXT NOT NULL CHECK (level IN ('day', 'week', 'chapter')),
            period_start REAL NOT NULL,
            period_end REAL NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            emotion TEXT NOT NULL DEFAULT '',
            memory_ids TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL
        );
        CREATE INDEX diary_level ON diary(level, period_end);

        -- 事项的日子：due_at 是那一天 0 点的时间；reminded_at 是程序到了日子叫醒她的时间（只叫一次）。
        ALTER TABLE pending_tasks ADD COLUMN due_at REAL;
        ALTER TABLE pending_tasks ADD COLUMN reminded_at REAL;
        """,
    )


def _v4(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        CREATE TABLE self_model (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, content TEXT NOT NULL, reason TEXT NOT NULL,
            origin TEXT NOT NULL CHECK(origin IN ('sleep','user')),
            status TEXT NOT NULL CHECK(status IN ('review','pending','active','retired','rejected')),
            verdict TEXT NOT NULL DEFAULT '', review_reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE(kind,content)
        );
        CREATE TABLE self_model_evidence (
            self_id INTEGER NOT NULL REFERENCES self_model(id), original_id INTEGER NOT NULL,
            memory_id INTEGER REFERENCES memories(id) ON DELETE SET NULL,
            PRIMARY KEY(self_id, original_id)
        );
        CREATE INDEX self_evidence_memory ON self_model_evidence(memory_id);
        CREATE TRIGGER self_evidence_edited AFTER UPDATE OF content ON memories
        WHEN old.content != new.content BEGIN
            UPDATE self_model_evidence SET memory_id=NULL WHERE memory_id=old.id;
        END;
        CREATE TABLE self_model_history (
            id INTEGER PRIMARY KEY, self_id INTEGER NOT NULL REFERENCES self_model(id),
            status TEXT NOT NULL, event TEXT NOT NULL, reason TEXT NOT NULL, at REAL NOT NULL
        );
        CREATE INDEX self_history_item ON self_model_history(self_id,at,id);
        CREATE TABLE personality_checkups (
            id INTEGER PRIMARY KEY, at REAL NOT NULL, model TEXT NOT NULL, responses TEXT NOT NULL
        );
    """)


def _v5(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 上网记录（P12）：每一次搜索、每一个打开的网页，包括被拦下没发出去的。
        -- kind：search 搜索 / read 读网页；status：ok 成功 / blocked 规则或隐私检查拦下 / declined 用户没同意 /
        -- failed 发出去了但没成 / budget 今天的次数用完了。counted：算不算今天用掉的次数（真的发出去了才算）。
        CREATE TABLE web_log (
            id INTEGER PRIMARY KEY, at REAL NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('search','read')),
            target TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT '', service TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK(status IN ('ok','blocked','declined','failed','budget')),
            detail TEXT NOT NULL DEFAULT '', counted INTEGER NOT NULL DEFAULT 0,
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL
        );
        CREATE INDEX web_log_at ON web_log(at);
    """)


def _v6(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 自主学习（P13）。
        -- learning_goals：她想了解的事。origin：self 她自己加的 / sleep 睡觉时从当天的经历里想到的 / user 用户替她加的。
        -- status：open 还想了解 / done 学明白了 / dropped 不学了（她自己或用户删掉的）。
        CREATE TABLE learning_goals (
            id INTEGER PRIMARY KEY, question TEXT NOT NULL, why TEXT NOT NULL DEFAULT '',
            origin TEXT NOT NULL CHECK(origin IN ('self','sleep','user')),
            priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 1 AND 5),
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','done','dropped')),
            source_event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
            sessions INTEGER NOT NULL DEFAULT 0, last_learned_at REAL, note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE INDEX learning_goals_status ON learning_goals(status, priority);
        -- 学习一次：搜了什么、读了哪些、写了什么（steps 是 JSON 数组），用了几次模型调用。
        -- status：running 正在学 / done 学完了 / failed 没学成 / cancelled 取消了。
        CREATE TABLE learning_sessions (
            id INTEGER PRIMARY KEY,
            goal_id INTEGER REFERENCES learning_goals(id) ON DELETE SET NULL,
            question TEXT NOT NULL,
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
            status TEXT NOT NULL CHECK(status IN ('running','done','failed','cancelled')),
            started_at REAL NOT NULL, ended_at REAL,
            calls INTEGER NOT NULL DEFAULT 0, searches INTEGER NOT NULL DEFAULT 0, reads INTEGER NOT NULL DEFAULT 0,
            steps TEXT NOT NULL DEFAULT '[]', summary TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX learning_sessions_started ON learning_sessions(started_at);
        -- 读书笔记：学到的东西（content，带出处 sources：JSON 数组 [{url, title, site}]）、她的看法（opinion）。
        -- memory_id / opinion_memory_id：写进长期记忆的那两条（以后能想起来）。
        CREATE TABLE learning_notes (
            id INTEGER PRIMARY KEY,
            session_id INTEGER REFERENCES learning_sessions(id) ON DELETE CASCADE,
            goal_id INTEGER REFERENCES learning_goals(id) ON DELETE SET NULL,
            content TEXT NOT NULL, opinion TEXT NOT NULL DEFAULT '', sources TEXT NOT NULL DEFAULT '[]',
            confidence REAL NOT NULL DEFAULT 0.5 CHECK(confidence BETWEEN 0 AND 1),
            memory_id INTEGER REFERENCES memories(id) ON DELETE SET NULL,
            opinion_memory_id INTEGER REFERENCES memories(id) ON DELETE SET NULL,
            created_at REAL NOT NULL
        );
        CREATE INDEX learning_notes_goal ON learning_notes(goal_id);
    """)


def _v7(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 情绪（P15）：每一次变化一行。kind：event 发生了一件事 / time 随时间 / feeling 她自己说的 / user 用户在设置里让她回到平静。
        -- cause：给人看（也给她看）的原因；*_before 是变化之前的数（第一行没有）；feeling、intensity、why 是她自己说的心情。
        CREATE TABLE emotion_log (
            id INTEGER PRIMARY KEY, at REAL NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('event','time','feeling','user')),
            cause TEXT NOT NULL,
            mood_before REAL, energy_before REAL, boredom_before REAL,
            mood REAL NOT NULL, energy REAL NOT NULL, boredom REAL NOT NULL,
            feeling TEXT, intensity INTEGER, why TEXT NOT NULL DEFAULT '',
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL
        );
        CREATE INDEX emotion_log_at ON emotion_log(at);
    """)


def _v8(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 九种情绪（借自 dsh-emotion-state）：变化前后各种情绪的数，JSON 对象 {"happy": 25.0, ...}。
        -- 只存 ati.emotion.model.STORED 里的几种（无聊就是 boredom，疲惫是 100 − energy）。以前的行为空，按基线算。
        ALTER TABLE emotion_log ADD COLUMN feelings_before TEXT;
        ALTER TABLE emotion_log ADD COLUMN feelings TEXT;
    """)


def _v9(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 她想要的东西（P16）。status：open 还在等 / given 用户放进工作区了 / declined 用户说不给。
        -- folder：工作区「收到的」里给这件东西建的文件夹（相对「收到的」）；answer：给了什么（文件名）或者不给的原因；
        -- told：有了回音之后有没有告诉她（叫醒她那一轮交给她了就是 1）。
        CREATE TABLE wishes (
            id INTEGER PRIMARY KEY, at REAL NOT NULL,
            item TEXT NOT NULL, why TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','given','declined')),
            answered_at REAL, answer TEXT NOT NULL DEFAULT '',
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL
        );
        -- 「收到的」文件夹里出现过的文件（相对「收到的」的路径）。程序没开着时放进来的，下次启动时也认得出是新的。
        CREATE TABLE received_files (
            id INTEGER PRIMARY KEY, at REAL NOT NULL,
            path TEXT NOT NULL UNIQUE, size INTEGER NOT NULL,
            wish_id INTEGER REFERENCES wishes(id) ON DELETE SET NULL
        );
    """)


def _v10(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 操控电脑（P17）的每一次：看文件夹、读文件、锁屏、设闹钟、打开网页、下载 ffmpeg（包括被拦下、没做成的）。
        -- kind：list 看文件夹 / read 读文件 / lock 锁屏 / alarm 闹钟（设、响、取消）/ open_url 打开网页 / ffmpeg 下载 ffmpeg。
        -- status：ok 做成了 / blocked 规则拦下 / declined 用户没同意 / failed 没做成 / budget 今天的次数用完了。
        -- counted：算不算今天用掉的次数。
        CREATE TABLE computer_log (
            id INTEGER PRIMARY KEY, at REAL NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('list','read','lock','alarm','open_url','ffmpeg')),
            target TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK(status IN ('ok','blocked','declined','failed','budget')),
            detail TEXT NOT NULL DEFAULT '', counted INTEGER NOT NULL DEFAULT 0,
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL
        );
        CREATE INDEX computer_log_at ON computer_log(at);
        -- 她设的闹钟。status：pending 还没到 / rang 响过了 / missed 到的时候程序没开着 / cancelled 取消了。
        -- task_id：同时记进她的事项（pending_tasks）的那一条。
        CREATE TABLE alarms (
            id INTEGER PRIMARY KEY, created_at REAL NOT NULL, ring_at REAL NOT NULL,
            note TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','rang','missed','cancelled')),
            done_at REAL, by TEXT NOT NULL DEFAULT '',
            task_id INTEGER REFERENCES pending_tasks(id) ON DELETE SET NULL,
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL
        );
        CREATE INDEX alarms_pending ON alarms(status, ring_at);
    """)


def _v11(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 按事件取它的消息和动作（记忆整理、写日记、聊天记录页、情绪的详情都这样取）。
        -- 以前没有这两个索引，每取一件事都要把整张表翻一遍：记录多了以后整理和打开「设置」都很慢（1.19.3）。
        CREATE INDEX IF NOT EXISTS messages_event ON messages(event_id, id);
        CREATE INDEX IF NOT EXISTS action_history_event ON action_history(event_id, id);
    """)


def _v12(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 她对听过的歌的看法（陪听歌第三步，1.23.0）：她用 note_song 自己写的，用她自己的话。
        -- feeling：love 爱听 / fine 还行 / dislike 听不下去 / unsure 说不准。words：她写的话。
        -- player、title、artist：记的时候在放的那一首（播放器报的，只是资料）；netease_id：查到过网易云上的编号就记下。
        CREATE TABLE song_notes (
            id INTEGER PRIMARY KEY, at REAL NOT NULL,
            player TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, artist TEXT NOT NULL DEFAULT '',
            song_key TEXT NOT NULL,
            feeling TEXT NOT NULL CHECK(feeling IN ('love','fine','dislike','unsure')),
            words TEXT NOT NULL DEFAULT '',
            netease_id INTEGER,
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL
        );
        CREATE INDEX song_notes_song ON song_notes(song_key, at);
    """)


def _v13(conn: sqlite3.Connection) -> None:
    run_script(conn, """
        -- 只存这份记忆的主人对别人的感受。每次相处留一行，纠正也不覆盖当时的记录。
        CREATE TABLE bond_history (
            id INTEGER PRIMARY KEY, target TEXT NOT NULL, at REAL NOT NULL,
            contacts INTEGER NOT NULL, closeness INTEGER NOT NULL CHECK(closeness BETWEEN -100 AND 100),
            trust INTEGER NOT NULL CHECK(trust BETWEEN -100 AND 100),
            source TEXT NOT NULL, reason TEXT NOT NULL
        );
        CREATE INDEX bond_latest ON bond_history(target, id);
        CREATE INDEX bond_changes ON bond_history(target, id) WHERE reason <> '';
        CREATE INDEX bond_corrections ON bond_history(target, at) WHERE source = 'owner';
    """)


#: 全部迁移，按版本从小到大。只能在末尾追加，不能修改已经发布的迁移。
MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "第一版：事件、消息、动作、记忆、事项、状态", _v1),
    Migration(2, "向量：按意思想起来", _v2),
    Migration(3, "拟人记忆：强度、情绪、大意、联想、日记、事项的日子", _v3),
    Migration(4, "自我认识、证据、变更历史和人格体检", _v4),
    Migration(5, "上网记录", _v5),
    Migration(6, "自主学习：想了解的事、学习过程、读书笔记", _v6),
    Migration(7, "情绪：心情、精力、无聊的每一次变化", _v7),
    Migration(8, "情绪：九种情绪的每一次变化", _v8),
    Migration(9, "她想要的东西和收到的文件", _v9),
    Migration(10, "操控电脑的记录和闹钟", _v10),
    Migration(11, "按事件取消息和动作的索引", _v11),
    Migration(12, "她对听过的歌的看法", _v12),
    Migration(13, "关系网：各自的相处经历、亲近和信任", _v13),
)


def latest_version(migrations: Sequence[Migration] = MIGRATIONS) -> int:
    return migrations[-1].version if migrations else 0


def _timestamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


class MemoryDatabase:
    def __init__(
        self,
        data_dir: Path | str,
        *,
        migrations: Sequence[Migration] = MIGRATIONS,
        filename: str = FILENAME,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / filename
        self.backup_dir = self.data_dir / BACKUP_DIR
        self._migrations = tuple(migrations)
        self.conn: sqlite3.Connection | None = None
        #: 打开时发生、需要告诉用户的事（没有时为空）
        self.problem = ""

    # ---- 打开 ----

    def open(self) -> sqlite3.Connection:
        """打开数据库，必要时迁移。损坏时隔离并恢复。版本太新时抛出 DatabaseError。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.problem = ""
        existed = self.path.exists()
        conn = self._try_connect() if existed else None
        if existed and conn is None:
            conn = self._recover_from_corruption()
        if conn is None:
            conn = self._connect(self.path)
        self.conn = conn
        self._migrate()
        return conn

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None

    def _connect(self, path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(str(path), isolation_level=None)  # 自己管理事务
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _try_connect(self) -> sqlite3.Connection | None:
        """打开已有的文件并检查完整性。文件损坏时返回 None。"""
        conn = None
        try:
            conn = self._connect(self.path)
            result = conn.execute("PRAGMA quick_check").fetchone()[0]
            if result != "ok":
                raise sqlite3.DatabaseError(result)
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return conn
        except sqlite3.DatabaseError as exc:
            log.error("记忆数据库 %s 已损坏：%s", self.path, exc)
            if conn is not None:
                conn.close()
            return None

    def _recover_from_corruption(self) -> sqlite3.Connection | None:
        """把损坏的文件改名保留，再从最近一次可用的备份恢复。没有可用备份时返回 None（之后新建）。"""
        quarantine = self.path.with_name(f"memory.corrupt-{_timestamp()}.sqlite3")
        shutil.move(str(self.path), str(quarantine))
        for extra in ("-journal", "-wal", "-shm"):
            leftover = Path(str(self.path) + extra)
            if leftover.exists():
                shutil.move(str(leftover), str(quarantine) + extra)
        for backup in self.list_backups():
            try:
                shutil.copy2(backup, self.path)
            except OSError as exc:
                log.error("无法从备份 %s 恢复：%s", backup, exc)
                continue
            conn = self._try_connect()
            if conn is not None:
                self.problem = (
                    f"记忆数据库损坏了。损坏的文件已改名保留为 {quarantine.name}，"
                    f"已经从备份 {backup.name} 恢复。备份之后的记忆没有了。"
                )
                log.warning("%s", self.problem)
                return conn
            self.path.unlink(missing_ok=True)
        self.problem = (
            f"记忆数据库损坏了，也没有可用的备份。损坏的文件已改名保留为 {quarantine.name}，"
            "这一次从空的记忆开始。"
        )
        log.warning("%s", self.problem)
        return None

    # ---- 版本迁移 ----

    def version(self) -> int:
        assert self.conn is not None
        row = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        ).fetchone()
        if row is None:
            return 0
        value = self.conn.execute("SELECT max(version) FROM schema_version").fetchone()[0]
        return int(value or 0)

    def _migrate(self) -> None:
        assert self.conn is not None
        current = self.version()
        target = latest_version(self._migrations)
        if current > target:
            self.close()
            raise DatabaseError(
                f"记忆数据库的版本（{current}）比这个程序认识的（{target}）还新。"
                "可能用更新版本的程序打开过。为了不把数据写坏，这一次不使用它。"
            )
        pending = [m for m in self._migrations if m.version > current]
        if not pending:
            return
        if current > 0:
            backup = self.backup(reason=f"before-v{pending[-1].version}")
            log.info("升级记忆数据库之前做了备份：%s", backup.name)
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at REAL NOT NULL, description TEXT NOT NULL)"
            )
            for migration in pending:
                migration.apply(conn)
                conn.execute(
                    "INSERT INTO schema_version (version, applied_at, description) VALUES (?, ?, ?)",
                    (migration.version, dt.datetime.now().timestamp(), migration.description),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            log.exception("记忆数据库升级失败，保持原样")
            raise
        log.info("记忆数据库：版本 %d → %d", current, target)

    # ---- 备份与恢复 ----

    def list_backups(self) -> list[Path]:
        """全部备份，最新的在前。"""
        if not self.backup_dir.is_dir():
            return []
        files = [p for p in self.backup_dir.glob(f"{BACKUP_PREFIX}*.sqlite3") if p.is_file()]
        return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)

    def backup(self, *, reason: str = "auto") -> Path:
        """用 SQLite 的在线备份做一份完整的副本。reason 只是文件名的一部分。"""
        assert self.conn is not None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        target = self.backup_dir / f"{BACKUP_PREFIX}{_timestamp()}-{reason}.sqlite3"
        counter = 1
        while target.exists():
            counter += 1
            target = self.backup_dir / f"{BACKUP_PREFIX}{_timestamp()}-{counter}-{reason}.sqlite3"
        destination = sqlite3.connect(str(target))
        try:
            self.conn.backup(destination)
        finally:
            destination.close()
        if reason == "auto":
            self._prune_auto_backups()
        return target

    def _prune_auto_backups(self) -> None:
        autos = [p for p in self.list_backups() if p.stem.endswith("-auto")]
        for old in autos[KEEP_AUTO_BACKUPS:]:
            try:
                old.unlink()
            except OSError as exc:
                log.warning("无法删除旧的自动备份 %s：%s", old, exc)

    def restore(self, backup: Path) -> Path:
        """用一份备份替换当前的数据库。替换之前先把当前的数据库也备份一份，返回那份备份的路径。"""
        backup = Path(backup)
        check = sqlite3.connect(str(backup))
        try:
            if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise DatabaseError(f"备份 {backup.name} 已损坏，不能用来恢复")
            has_version = check.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
            ).fetchone()
            version = check.execute("SELECT max(version) FROM schema_version").fetchone()[0] if has_version else 0
            if (version or 0) > latest_version(self._migrations):
                raise DatabaseError(f"备份 {backup.name} 的版本（{version}）比这个程序认识的还新，不能用来恢复")
        except sqlite3.DatabaseError as exc:
            raise DatabaseError(f"备份 {backup.name} 无法读取：{exc}") from exc
        finally:
            check.close()
        safety = self.backup(reason="before-restore")
        assert self.conn is not None
        source = sqlite3.connect(str(backup))
        try:
            source.backup(self.conn)
        finally:
            source.close()
        self._migrate()
        log.info("记忆数据库已从 %s 恢复（恢复之前的数据备份为 %s）", backup.name, safety.name)
        return safety
