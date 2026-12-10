"""陪听歌加强第四步（1.24.0）：用户叫她时替用户切网易云的歌、暂停。按键用假的，不真按。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent_rig import act
from ati.music import service as music_service
from ati.music.control import MusicControl, parse_combo
from ati.music.windows_media import NowPlaying
from ati.settings.manager import MusicSection
from test_app_smoke import make_app  # noqa: F401 - fixture
from test_music import FakeTap, music_app
from test_will import run

SONG = NowPlaying("网易云音乐", "Главный герой", "Сова", True, state_known=False)
NEXT = NowPlaying("网易云音乐", "Amour Ex Machina", "L'Impératrice", True, state_known=False)


class FakePresser:
    def __init__(self) -> None:
        self.registered = True
        self.held = False
        self.pressed: list[str] = []
        self.after_press = lambda combo: None

    def registered_by_someone(self, combo) -> bool:
        return self.registered

    def modifiers_held(self) -> bool:
        return self.held

    def press(self, combo) -> bool:
        self.pressed.append(combo.text)
        self.after_press(combo)
        return True


def test_combos_are_read_and_checked():
    assert parse_combo("ctrl + alt + →").text == "Ctrl+Alt+Right"
    assert parse_combo("Alt+Ctrl+p").text == "Ctrl+Alt+P"
    assert parse_combo("Ctrl+Alt+F5").vk == 0x74
    for bad in ("Right", "Shift+Right", "Ctrl+Alt+NoSuchKey", "Hyper+Right"):
        with pytest.raises(ValueError):
            parse_combo(bad)
    assert MusicSection(netease_next_key="ctrl+alt+right").netease_next_key == "Ctrl+Alt+Right"
    with pytest.raises(ValidationError):
        MusicSection(netease_play_pause_key="P")


def control_app(make_app, tmp_path, monkeypatch, **music):
    options = {"control": True, **music}
    app, source, published = music_app(make_app, tmp_path, **options)
    presser = FakePresser()
    app.music.control = MusicControl(presser)
    app.music.asking_turn = lambda: 7  # 这一轮在回用户的话
    monkeypatch.setattr(music_service, "find_player_process", lambda player: 420)
    source.song = SONG
    app.music.poll()
    return app, source, published, presser


def test_she_switches_only_when_the_user_asked(make_app, tmp_path, monkeypatch, wait_until):
    app, source, published, presser = control_app(make_app, tmp_path, monkeypatch)
    assert "control_music" in " ".join(published[0].details)

    def switched(combo):
        source.song = NEXT

    presser.after_press = switched
    [result] = run(app, wait_until, act("control_music", command="next"))
    assert result.ok, result.message
    assert result.data["pressed"] and result.data["key"] == "Ctrl+Alt+Right" and result.data["confirmed"] is True
    assert presser.pressed == ["Ctrl+Alt+Right"]
    # 不是在回用户的话：不按
    app.music.asking_turn = lambda: None
    [refused] = run(app, wait_until, act("control_music", command="previous"))
    assert not refused.ok and refused.code == "not_asked" and presser.pressed == ["Ctrl+Alt+Right"]


def test_one_message_allows_only_a_few_presses(make_app, tmp_path, monkeypatch, wait_until):
    app, source, _published, presser = control_app(make_app, tmp_path, monkeypatch, max_controls_per_message=2)
    songs = iter([NEXT, SONG, NEXT, SONG])
    presser.after_press = lambda combo: setattr(source, "song", next(songs))
    first, second, third = run(app, wait_until, *[act("control_music", command="next")] * 3)
    assert first.ok and second.ok
    assert not third.ok and third.code == "control_budget"
    app.music.asking_turn = lambda: 8  # 用户又说了一句
    [again] = run(app, wait_until, act("control_music", command="next"))
    assert again.ok and len(presser.pressed) == 3


def test_it_is_off_by_default_and_only_for_netease(make_app, tmp_path, monkeypatch, wait_until):
    app, source, _published, presser = control_app(make_app, tmp_path, monkeypatch, control=False)
    [refused] = run(app, wait_until, act("control_music", command="next"))
    assert not refused.ok and refused.code == "control_off"
    app.save_music_settings(app.music_settings.model_copy(update={"control": True}))
    source.song = NowPlaying("QQ音乐", "[测试] 一首歌", "[测试] 歌手", True)
    app.music.poll()
    [other] = run(app, wait_until, act("control_music", command="next"))
    assert not other.ok and other.code == "not_netease"
    assert presser.pressed == []


def test_no_press_when_the_key_is_not_netease_s_or_the_user_holds_keys(make_app, tmp_path, monkeypatch, wait_until):
    app, _source, _published, presser = control_app(make_app, tmp_path, monkeypatch)
    presser.registered = False  # 没人登记这个键：按下去会落到别的程序里
    [refused] = run(app, wait_until, act("control_music", command="next"))
    assert not refused.ok and refused.code == "unsafe_key" and "启用全局快捷键" in refused.message
    presser.registered = True
    presser.held = True
    [held] = run(app, wait_until, act("control_music", command="next"))
    assert not held.ok and held.code == "unsafe_key" and "正按着" in held.message
    monkeypatch.setattr(music_service, "find_player_process", lambda player: None)
    presser.held = False
    [gone] = run(app, wait_until, act("control_music", command="next"))
    assert not gone.ok and gone.code == "player_gone"
    assert presser.pressed == []


def test_pause_and_resume_listen_for_the_result(make_app, tmp_path, monkeypatch, wait_until):
    app, _source, _published, presser = control_app(make_app, tmp_path, monkeypatch, hear=True, listens_per_song=0)
    tap = app.music.tap
    assert isinstance(tap, FakeTap)  # music_app 一开始就换成了假的，没录真的播放器
    # 已经停着：不按
    tap.silent = 6.0
    [already] = run(app, wait_until, act("control_music", command="pause"))
    assert already.ok and not already.data["pressed"] and presser.pressed == []
    # 在出声：按「播放/暂停」，声音停了才算停了
    tap.silent = 0.2
    presser.after_press = lambda combo: setattr(tap, "silent", 3.0)
    [paused] = run(app, wait_until, act("control_music", command="pause"))
    assert paused.ok and paused.data["pressed"] and paused.data["confirmed"] is True and paused.data["key"] == "Ctrl+Alt+P"
    # 没录声音：按了，但说看不出来
    app.save_music_settings(app.music_settings.model_copy(update={"hear": False}))
    app.music.poll()
    [unknown] = run(app, wait_until, act("control_music", command="resume"))
    assert unknown.ok and unknown.data["pressed"] and unknown.data["confirmed"] is None
