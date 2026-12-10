"""查网易云上这首歌的歌词、热评（1.23.0，陪听歌加强第三步）。

用户 2026-12-09 定的：用网易云公开的网页接口，**不登录、不用加密的私有接口**。用到三个（都是不登录也能用的 GET）：
- 搜索 /api/search/get：按「歌名 歌手」找这首歌的编号。**歌手要对得上**才算找到（网易云上没有版权的歌，
  搜出来排在前面的常常是别人翻唱的，不能拿翻唱冒充）；
- 歌词 /api/song/lyric：原文和中文翻译（有的话），去掉时间标签；
- 评论 /api/v1/resource/comments/R_SO_4_<编号>：热评，只留内容和点赞数，**不留评论人的名字**。

User-Agent 如实写是 ATI 的程序，不装成浏览器。网站回 429、403、5xx 时一分钟里不再去问。查过的在内存里记着（同一首不再问）。
歌词、评论是外面来的东西：只当资料告诉她，去掉控制字符、截短。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger("ati.music.netease")

BASE = "https://music.163.com"
USER_AGENT = "ATI-music/1.23 (Augustine Text Interface; reads public song info, no login)"
TIMEOUT_SECONDS = 10.0
MAX_RESPONSE_BYTES = 2_000_000
#: 网站不让问（429、403、5xx）以后多久不再去问
COOLDOWN_SECONDS = 60.0
#: 给她看多少
MAX_LYRIC_CHARS = 1500
MAX_COMMENTS = 6
MAX_COMMENT_CHARS = 160
#: 内存里记几首
CACHE_SIZE = 50

_TIME_TAG = re.compile(r"\[[^\]]*\]")
#: 歌词开头的「作词 : xxx」「作曲 : xxx」这些不算歌词
_CREDIT = re.compile(r"^\s*(作词|作曲|编曲|制作人|混音|母带|和声|吉他|贝斯|鼓|键盘|录音|监制|出品|OP|SP|Lyrics?|Composer|Producer|Arranger)\s*[:：]", re.IGNORECASE)


class LookupError_(Exception):
    """查不到、网站出错。message 是给她看的话。"""


@dataclass(frozen=True)
class SongInfo:
    song_id: int
    name: str
    artists: tuple[str, ...]
    #: 歌词（原文；有翻译时一行原文一行翻译），去掉了时间标签；纯音乐、没有歌词时为空
    lyrics: str = ""
    has_translation: bool = False
    instrumental: bool = False
    #: 热评：(内容, 点赞数)
    comments: tuple[tuple[str, int], ...] = ()
    total_comments: int = 0
    #: 歌词截短了没有
    lyrics_cut: bool = False
    fetched_at: float = field(default=0.0, compare=False)


def clean(text: str, limit: int) -> str:
    """外面来的字：去掉控制字符、并成一行、截短。"""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in str(text)).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _key(text: str) -> str:
    """比较歌名、歌手用：全角半角一样、大小写一样、去掉空白和标点。"""
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in text if ch.isalnum())


def _base_title(text: str) -> str:
    """歌名去掉括号里的（翻译、版本说明）。"""
    return re.sub(r"[\(（\[【].*?[\)）\]】]", "", text).strip() or text


def match_song(songs: list[dict], title: str, artist: str) -> dict | None:
    """搜索结果里挑这一首：歌手要对得上（任何一个歌手名互相包含），歌名要对得上（去掉括号后相等或互相包含）。"""
    want_title = _key(_base_title(title))
    want_artists = [_key(part) for part in re.split(r"[/、,，&]| feat\. | ft\. ", artist) if _key(part)]
    if not want_title or not want_artists:
        return None
    best = None
    for song in songs:
        if not isinstance(song, dict):
            continue
        names = [str(song.get("name", ""))] + [str(alias) for alias in (song.get("alias") or []) + (song.get("transNames") or [])]
        artists = [_key(str(a.get("name", ""))) for a in song.get("artists") or [] if isinstance(a, dict)]
        title_ok = any(
            (got := _key(_base_title(name))) and (got == want_title or want_title in got or got in want_title)
            for name in names
        )
        artist_ok = any(a and (a in want or want in a) for a in artists for want in want_artists)
        if title_ok and artist_ok:
            exact = _key(_base_title(names[0])) == want_title
            if exact:
                return song
            best = best or song
    return best


def lyric_text(lrc: str, translation: str = "") -> str:
    """LRC 歌词 → 一行一句（去掉时间标签、作词作曲那些）。有翻译时同一时间的翻译跟在原文后面。"""
    def parse(text: str) -> list[tuple[str, str]]:
        lines = []
        for raw in text.splitlines():
            tags = _TIME_TAG.findall(raw)
            words = _TIME_TAG.sub("", raw).strip()
            if not words or _CREDIT.match(words):
                continue
            lines.append((tags[0] if tags else "", words))
        return lines

    original = parse(lrc)
    translated = {tag: words for tag, words in parse(translation) if tag}
    out = []
    for tag, words in original:
        out.append(words)
        extra = translated.get(tag)
        if extra and extra != words:
            out.append(f"（{extra}）")
    return "\n".join(out)


class NeteaseClient:
    """在后台线程里用。opener 换掉就能在测试里不联网。"""

    def __init__(self, opener: Callable[[urllib.request.Request, float], bytes] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._opener = opener or _open
        self._clock = clock
        self._lock = threading.Lock()
        self._cool_until = 0.0
        self._cache: OrderedDict[tuple[str, str], SongInfo | str] = OrderedDict()

    def cached(self, title: str, artist: str) -> SongInfo | None:
        with self._lock:
            value = self._cache.get((_key(title), _key(artist)))
        return value if isinstance(value, SongInfo) else None

    def look_up(self, title: str, artist: str) -> SongInfo:
        """找到这首、取歌词和热评。找不到、网站出错时抛 LookupError_（message 给她看）。"""
        key = (_key(title), _key(artist))
        with self._lock:
            known = self._cache.get(key)
        if isinstance(known, SongInfo):
            return known
        if isinstance(known, str):
            raise LookupError_(known)
        query = urllib.parse.urlencode({"s": f"{_base_title(title)} {artist}".strip(), "type": 1, "limit": 20})
        found = self._get(f"/api/search/get?{query}")
        songs = (found.get("result") or {}).get("songs") or []
        song = match_song(songs, title, artist)
        if song is None:
            message = "网易云上没找到确定是这一首的歌（歌名、歌手对得上的；可能网易云没有这首的版权，搜出来的是别人翻唱的）"
            self._remember(key, message)
            raise LookupError_(message)
        song_id = int(song["id"])
        lyric = self._get(f"/api/song/lyric?id={song_id}&lv=-1&tv=-1")
        lrc = str((lyric.get("lrc") or {}).get("lyric") or "")
        translation = str((lyric.get("tlyric") or {}).get("lyric") or "")
        instrumental = bool(lyric.get("pureMusic") or lyric.get("nolyric"))
        text = "" if instrumental else lyric_text(lrc, translation)
        cut = len(text) > MAX_LYRIC_CHARS
        if cut:
            text = text[:MAX_LYRIC_CHARS].rsplit("\n", 1)[0]
        text = "\n".join(clean(line, 200) for line in text.splitlines())
        comments_data = self._get(f"/api/v1/resource/comments/R_SO_4_{song_id}?limit={MAX_COMMENTS}")
        comments = []
        for item in (comments_data.get("hotComments") or [])[:MAX_COMMENTS]:
            if isinstance(item, dict) and str(item.get("content", "")).strip():
                comments.append((clean(item["content"], MAX_COMMENT_CHARS), int(item.get("likedCount") or 0)))
        info = SongInfo(
            song_id=song_id, name=clean(song.get("name", ""), 80),
            artists=tuple(clean(a.get("name", ""), 40) for a in song.get("artists") or [] if isinstance(a, dict))[:4],
            lyrics=text, has_translation=bool(translation.strip()), instrumental=instrumental or not text,
            comments=tuple(comments), total_comments=int(comments_data.get("total") or 0), lyrics_cut=cut,
            fetched_at=time.time(),
        )
        self._remember(key, info)
        log.info("查网易云：找到了（歌词 %d 字，热评 %d 条）", len(info.lyrics), len(info.comments))
        return info

    def _remember(self, key: tuple[str, str], value: SongInfo | str) -> None:
        with self._lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)

    def _get(self, path: str) -> dict:
        now = self._clock()
        with self._lock:
            if now < self._cool_until:
                raise LookupError_("网易云的网站刚才不让查，过一分钟再试")
        request = urllib.request.Request(BASE + path, headers={"User-Agent": USER_AGENT, "Referer": BASE + "/"})
        try:
            raw = self._opener(request, TIMEOUT_SECONDS)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429) or exc.code >= 500:
                with self._lock:
                    self._cool_until = self._clock() + COOLDOWN_SECONDS
            log.warning("查网易云：网站回了 HTTP %d", exc.code)
            raise LookupError_(f"网易云的网站回了错误（HTTP {exc.code}），这次没查成") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.warning("查网易云：连不上（%s）", type(exc).__name__)
            raise LookupError_("连不上网易云的网站（网络不通或者太慢），这次没查成") from None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise LookupError_("网易云的网站回的东西看不懂，这次没查成") from None
        if not isinstance(data, dict):
            raise LookupError_("网易云的网站回的东西看不懂，这次没查成")
        code = data.get("code")
        if code not in (None, 200):
            if code in (-460, -462, 405, 429, 403):  # 网站说「太频繁」「要验证」
                with self._lock:
                    self._cool_until = self._clock() + COOLDOWN_SECONDS
            raise LookupError_(f"网易云的网站说这次不行（代码 {code}），这次没查成")
        return data


def _open(request: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310（地址是写死的 https）
        data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise OSError("回的东西太大")
    return data
