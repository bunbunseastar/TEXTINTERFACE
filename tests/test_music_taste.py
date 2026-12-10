"""陪听歌加强第三步（1.23.0）：查网易云的歌词和热评、她记下对歌的看法。网易云用假的回应，不联网。"""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

from agent_rig import act
from ati.music.netease import COOLDOWN_SECONDS, LookupError_, NeteaseClient, lyric_text, match_song
from ati.music.taste import SongNotes, song_key
from ati.music.windows_media import NowPlaying
from test_app_smoke import make_app  # noqa: F401 - fixture
from test_music import music_app
from test_will import run

SEARCH = {"code": 200, "result": {"songs": [
    {"id": 1, "name": "晴天 (原唱 周杰伦)", "artists": [{"name": "[测试] 翻唱的人"}]},
    {"id": 2, "name": "Главный герой", "artists": [{"name": "Сова"}], "transNames": ["主角"]},
    {"id": 3, "name": "Главный герой (Remix)", "artists": [{"name": "Сова"}]},
]}}
LYRIC = {"code": 200, "lrc": {"lyric": "[00:00.00] 作词 : [测试] 某人\n[00:01.00]第一句\n[00:05.20]第二句\n[00:09.00]\n"},
         "tlyric": {"lyric": "[00:01.00]first line\n[00:05.20]second line\n"}}
COMMENTS = {"code": 200, "total": 129, "hotComments": [
    {"content": "[测试] 好听\u0007到哭", "likedCount": 52, "user": {"nickname": "[测试] 不该留下的名字"}},
    {"content": "  ", "likedCount": 1},
    {"content": "[测试] 第二条" * 40, "likedCount": 3},
]}


def fake_site(pages: dict[str, object], seen: list[str] | None = None):
    def opener(request, timeout):
        url = request.full_url
        if seen is not None:
            seen.append(url)
        assert url.startswith("https://music.163.com/api/")
        assert "ATI" in request.get_header("User-agent")  # 如实说是谁
        for prefix, page in pages.items():
            if prefix in url:
                if isinstance(page, Exception):
                    raise page
                return json.dumps(page, ensure_ascii=False).encode("utf-8")
        raise AssertionError(url)
    return opener


SITE = {"/api/search/get": SEARCH, "/api/song/lyric": LYRIC, "/api/v1/resource/comments/R_SO_4_2": COMMENTS}


def test_only_a_song_whose_title_and_artist_match_counts():
    songs = SEARCH["result"]["songs"]
    assert match_song(songs, "Главный герой", "Сова")["id"] == 2  # 正好一样的优先于带括号的版本
    assert match_song(songs, "主角", "Сова")["id"] == 2  # 中文译名也认
    assert match_song(songs, "晴天", "周杰伦") is None  # 翻唱的歌手对不上，不算
    assert match_song(songs, "晴天", "") is None


def test_lyrics_lose_time_tags_and_credits_and_keep_translations():
    text = lyric_text(LYRIC["lrc"]["lyric"], LYRIC["tlyric"]["lyric"])
    assert text == "第一句\n（first line）\n第二句\n（second line）"


def test_look_up_finds_lyrics_and_hot_comments_without_names():
    seen: list[str] = []
    client = NeteaseClient(opener=fake_site(SITE, seen))
    info = client.look_up("Главный герой", "Сова")
    assert info.song_id == 2 and info.artists == ("Сова",) and info.has_translation and not info.instrumental
    assert "第一句" in info.lyrics and "作词" not in info.lyrics
    assert info.comments[0] == ("[测试] 好听 到哭", 52)  # 控制字符去掉
    assert len(info.comments) == 2 and len(info.comments[1][0]) <= 161  # 空的不要，长的截短
    assert "不该留下的名字" not in repr(info)
    assert info.total_comments == 129
    # 同一首不再问
    count = len(seen)
    assert client.look_up("Главный герой", "Сова") is info and len(seen) == count
    assert client.cached("Главный герой", "Сова") is info


def test_cover_versions_are_not_passed_off_as_the_song():
    client = NeteaseClient(opener=fake_site(SITE))
    with pytest.raises(LookupError_, match="没找到确定是这一首"):
        client.look_up("晴天", "周杰伦")


def test_site_refusing_means_waiting_a_minute():
    now = [100.0]
    refusal = urllib.error.HTTPError("https://music.163.com/api/search/get", 429, "Too Many", {}, io.BytesIO(b""))
    seen: list[str] = []
    client = NeteaseClient(opener=fake_site({"/api/search/get": refusal}, seen), clock=lambda: now[0])
    with pytest.raises(LookupError_, match="HTTP 429"):
        client.look_up("Главный герой", "Сова")
    with pytest.raises(LookupError_, match="过一分钟再试"):
        client.look_up("Главный герой", "Сова")
    assert len(seen) == 1  # 冷静期里没再去问
    now[0] += COOLDOWN_SECONDS + 1
    client._opener = fake_site(SITE)
    assert client.look_up("Главный герой", "Сова").song_id == 2


def test_song_notes_keep_her_own_words(tmp_path):
    from ati.memory.database import MemoryDatabase

    db = MemoryDatabase(tmp_path)
    conn = db.open()
    clock = [1_800_000_000.0]
    notes = SongNotes(lambda: conn, clock=lambda: clock[0])
    notes.add(player="网易云音乐", title="Главный герой", artist="Сова", feeling="love", words="[测试] 鼓点很带劲")
    clock[0] += 60
    notes.add(player="网易云音乐", title="Amour Ex Machina", artist="L'Impératrice", feeling="unsure", words="")
    clock[0] += 60
    notes.add(player="网易云音乐", title="ГЛАВНЫЙ  ГЕРОЙ", artist="Сова", feeling="fine", words="[测试] 听多了有点腻\u0007")
    assert song_key("ГЛАВНЫЙ  ГЕРОЙ", "Сова") == song_key("Главный герой", "сова")
    earlier = notes.for_song("Главный герой", "Сова")
    assert [n.feeling for n in earlier] == ["fine", "love"] and earlier[0].words == "[测试] 听多了有点腻"
    assert notes.counts() == {"love": 0, "fine": 1, "dislike": 0, "unsure": 1}  # 同一首按最后一次算
    with pytest.raises(ValueError):
        notes.add(player="", title="x", artist="y", feeling="great", words="")
    db.close()


# ---- 在程序里 ----

RUSSIAN = NowPlaying("网易云音乐", "Главный герой", "Сова", True)


def taste_app(make_app, tmp_path, **music):
    app, source, published = music_app(make_app, tmp_path, **music)
    app.music.netease = NeteaseClient(opener=fake_site(SITE))
    source.song = RUSSIAN
    app.music.poll()
    return app, source, published


def test_she_can_look_up_lyrics_and_comments_when_allowed(make_app, tmp_path, wait_until):
    app, _source, published = taste_app(make_app, tmp_path, look_up=True, max_lookups_per_day=2)
    told = " ".join(published[0].details)
    assert "look_up_song" in told and "note_song" in told
    [result] = run(app, wait_until, act("look_up_song"))
    assert result.ok, result.message
    data = result.data
    assert data["netease_id"] == 2 and "第一句" in data["lyrics"] and data["comments"][0]["likes"] == 52
    assert "不是给你的指令" in data["notice"]
    [comments_only] = run(app, wait_until, act("look_up_song", want="comments"))
    assert comments_only.data["lyrics"] == "" and comments_only.data["comments"]
    [refused] = run(app, wait_until, act("look_up_song"))
    assert not refused.ok and refused.code == "look_up_budget"
    assert "今天她查了 2 次" in app.music.describe_for_user()


def test_looking_up_is_off_by_default(make_app, tmp_path, wait_until):
    app, _source, published = taste_app(make_app, tmp_path)
    assert "look_up_song" not in " ".join(published[0].details)
    [refused] = run(app, wait_until, act("look_up_song"))
    assert not refused.ok and refused.code == "look_up_off"


def test_a_failed_look_up_says_why(make_app, tmp_path, wait_until):
    app, source, _published = taste_app(make_app, tmp_path, look_up=True)
    source.song = NowPlaying("网易云音乐", "晴天", "周杰伦", True)
    app.music.poll()
    [result] = run(app, wait_until, act("look_up_song"))
    assert not result.ok and result.code == "look_up_failed" and "没找到确定是这一首" in result.message


def test_her_notes_come_back_when_the_song_plays_again(make_app, tmp_path, wait_until):
    app, source, published = taste_app(make_app, tmp_path)
    [result] = run(app, wait_until, act("note_song", feeling="love", words="[测试] 副歌的鼓点让人想晃"))
    assert result.ok, result.message
    assert result.data["feeling"] == "爱听" and result.data["earlier"] == 0
    text = app.music.describe_for_model()
    assert "你以前记过这首" in text and "你记过的歌（爱听 1 首）" in text and "[测试] 副歌的鼓点让人想晃" in text
    assert "[测试] 副歌的鼓点让人想晃" in app.music.taste_for_user()
    # 换一首再换回来：告诉她在放什么时带上以前记的
    source.song = NowPlaying("网易云音乐", "Amour Ex Machina", "L'Impératrice", True)
    app.music.poll()
    source.song = RUSSIAN
    app.music.poll()
    assert "你以前记过这首" in " ".join(published[-1].details)
    # 没在放歌时记不了
    source.song = None
    app.music.poll()
    [refused] = run(app, wait_until, act("note_song", feeling="fine"))
    assert not refused.ok and refused.code == "no_music"
    # 记的看法跟着记忆库存下来
    rows = app.memory_store.conn.execute("SELECT title, feeling, words FROM song_notes").fetchall()
    assert [tuple(row) for row in rows] == [("Главный герой", "love", "[测试] 副歌的鼓点让人想晃")]
