"""她对听过的歌的看法（1.23.0，陪听歌加强第三步）。

用户 2026-12-09 定的：「她用自己的话记口味」。她用 note_song 给**正在放的这一首**记一句：爱听 / 还行 / 听不下去 / 说不准，
加上她自己的话。程序不替她评价、不按曲风替她归纳；只把她记过的给她看：
- 放到她记过的歌时，告诉她「你以前记过这首：……」；
- 「在放的歌」里附上她最近记的几首，和各种看法各有几首，让她自己看出口味。
记在记忆库的 song_notes 表里（跟着记忆库一起备份、恢复）。歌名、歌手是播放器报的，只是资料。

只在 GUI 主线程里用（和 MemoryStore 同一个数据库连接）。
"""
from __future__ import annotations

import sqlite3
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

FEELINGS = {"love": "爱听", "fine": "还行", "dislike": "听不下去", "unsure": "说不准"}
MAX_WORDS = 200
#: 「在放的歌」里附上最近记的几首
RECENT_NOTES = 6
#: 放到记过的歌时，给她看这首以前记的几条
SONG_NOTES = 3


def song_key(title: str, artist: str) -> str:
    """认同一首歌：歌名、歌手去掉大小写、全角半角和标点的差别。"""
    def key(text: str) -> str:
        text = unicodedata.normalize("NFKC", text).casefold()
        return "".join(ch for ch in text if ch.isalnum())
    return f"{key(title)}|{key(artist)}"


@dataclass(frozen=True)
class SongNote:
    id: int
    at: float
    title: str
    artist: str
    feeling: str
    words: str

    @property
    def feeling_text(self) -> str:
        return FEELINGS.get(self.feeling, self.feeling)


def _clean(text: str, limit: int) -> str:
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in str(text)).split())
    return text[:limit]


class SongNotes:
    def __init__(self, conn: Callable[[], sqlite3.Connection], clock: Callable[[], float] = time.time) -> None:
        self._conn = conn
        self._clock = clock

    def add(self, *, player: str, title: str, artist: str, feeling: str, words: str,
            netease_id: int | None = None, event_id: int | None = None) -> SongNote:
        if feeling not in FEELINGS:
            raise ValueError(f"看法只能是 {'、'.join(FEELINGS)}")
        title, artist = _clean(title, 120), _clean(artist, 120)
        words = _clean(words, MAX_WORDS)
        at = self._clock()
        conn = self._conn()
        with conn:
            cursor = conn.execute(
                "INSERT INTO song_notes (at, player, title, artist, song_key, feeling, words, netease_id, event_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (at, player, title, artist, song_key(title, artist), feeling, words, netease_id, event_id),
            )
        return SongNote(int(cursor.lastrowid), at, title, artist, feeling, words)

    def for_song(self, title: str, artist: str, limit: int = SONG_NOTES) -> list[SongNote]:
        rows = self._conn().execute(
            "SELECT id, at, title, artist, feeling, words FROM song_notes WHERE song_key = ? ORDER BY at DESC, id DESC LIMIT ?",
            (song_key(title, artist), limit),
        ).fetchall()
        return [SongNote(*row) for row in rows]

    def recent(self, limit: int = RECENT_NOTES) -> list[SongNote]:
        rows = self._conn().execute(
            "SELECT id, at, title, artist, feeling, words FROM song_notes ORDER BY at DESC, id DESC LIMIT ?", (limit,),
        ).fetchall()
        return [SongNote(*row) for row in rows]

    def counts(self) -> dict[str, int]:
        """各种看法各有几首（同一首记过几次，按最后一次算）。"""
        rows = self._conn().execute(
            "SELECT feeling FROM song_notes AS n WHERE id = (SELECT id FROM song_notes WHERE song_key = n.song_key"
            " ORDER BY at DESC, id DESC LIMIT 1)"
        ).fetchall()
        result = {key: 0 for key in FEELINGS}
        for (feeling,) in rows:
            result[feeling] = result.get(feeling, 0) + 1
        return result

    def all(self, limit: int = 500) -> list[SongNote]:
        rows = self._conn().execute(
            "SELECT id, at, title, artist, feeling, words FROM song_notes ORDER BY at DESC, id DESC LIMIT ?", (limit,),
        ).fetchall()
        return [SongNote(*row) for row in rows]


def note_line(note: SongNote, *, with_song: bool = True) -> str:
    when = time.strftime("%m-%d", time.localtime(note.at))
    song = f"《{note.title}》— {note.artist}，" if with_song else ""
    words = f"「{note.words}」" if note.words else ""
    return f"{when} {song}{note.feeling_text}{words}"
