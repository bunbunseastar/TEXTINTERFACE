"""两个角色一起听歌、一起看屏幕（P27，1.29.0）。

用户 2026-12-10 定的：听歌、看屏幕只看一次，两人同一份描述；同一个拍子各晃各的；贴在一起时一起晃。
读歌名、录音用假的（FakeSource、FakeTap，不碰这台电脑上的播放器和声卡），「听歌」「看图」模型是 ScriptedProvider
（按脚本回，不是模型），截屏换成一张画好的图。人设是临时目录里的两个测试人设，文字都带 [测试]。
"""
from __future__ import annotations

import time

from agent_rig import ScriptedProvider, act
from ati.core.events import MUSIC_PLAYING, SCREEN_SEEN, SCREEN_SHARE_ENDED
from ati.music.service import CODE_SWAYING_TOGETHER
from ati.screen import service as screen_service
from ati.screen.service import Target
from ati.window_touch import STICK_TO_WINDOW
from test_companion import make_main, two_settings  # noqa: F401 - pytest 的 fixture
from test_music import HEARD, SONG, FakeSource, FakeTap
from test_screen import LOOK, RECT, FakeMarker, picture
from test_will import run
from test_window_touch import WITH_TOUCH, _place, _two

#: 测试里 permissions.toml 允许跟着歌晃（和碰窗口）
WITH_SWAY = WITH_TOUCH.model_copy(update={"actions": {**WITH_TOUCH.actions, "sway_to_music": True, "stop_swaying": True}})


def _listening(main, beta, provider=None):
    """主角色那边换成假的播放器、录音、「听歌」模型；打开陪听歌。返回 (source, tap, 两人收到的「在放的歌」)。"""
    source, tap = FakeSource(), FakeTap()
    main.music.source = source
    main.music.tap = tap
    if provider is not None:
        main.music.listener._provider = lambda: provider
    for app in (main, beta):
        app.music.stage.glide_seconds = 0
    told = {"main": [], "beta": []}
    main.events.published.connect(lambda e: told["main"].append(e) if e.type == MUSIC_PLAYING else None)
    beta.events.published.connect(lambda e: told["beta"].append(e) if e.type == MUSIC_PLAYING else None)
    options = {"enabled": True, "settle_seconds": 0.0, "hear": provider is not None, "listen_seconds": 5.0,
               "listens_per_song": 1}
    main.save_music_settings(main.music_settings.model_copy(update=options))
    return source, tap, told


def _poll(main, beta):
    main.music.poll()
    beta.music.poll()


def test_they_hear_one_song_once(make_main, two_settings, wait_until):  # noqa: F811
    main, beta = _two(make_main, two_settings())
    provider = ScriptedProvider(HEARD)
    source, tap, told = _listening(main, beta, provider)
    # 她跟着主角色那一份：播放器、录音、听歌模型是同一个，开关也跟着
    assert beta.music.source is source and beta.music.tap is tap and beta.music.leader is main.music
    assert beta.music.enabled and beta.music._timer.isActive()
    source.song = SONG
    _poll(main, beta)
    assert told == {"main": [], "beta": []}  # 开头一段还没听，先不说
    main.music._since -= 9
    _poll(main, beta)
    assert wait_until(lambda: told["main"], 3000)
    beta.music.poll()
    assert told["beta"]
    for key in ("main", "beta"):
        details = " ".join(told[key][0].details)
        assert "《晴天》— 周杰伦" in details and "你听到的（第 1 段）：[测试] 钢琴前奏，很安静" in details
    assert len(provider.requests) == 1  # 只听了一次
    assert "你听到的第 1 段：[测试] 钢琴前奏" in beta.music.describe_for_model()
    _poll(main, beta)
    assert len(told["main"]) == 1 and len(told["beta"]) == 1  # 一首各说一次
    # 主角色关掉陪听歌，她那一份也停；她走了不碰主角色那边
    main.save_music_settings(main.music_settings.model_copy(update={"enabled": False}))
    assert not beta.music._timer.isActive() and not source.started
    main.save_music_settings(main.music_settings.model_copy(update={"enabled": True}))
    main.companions.send_back()
    assert source.started and main.music.followers == []


def test_asleep_one_is_told_when_she_can_hear(make_main, two_settings, wait_until):  # noqa: F811
    main, beta = _two(make_main, two_settings())
    source, _tap, told = _listening(main, beta)
    beta.body.set_paused(True)
    source.song = SONG
    _poll(main, beta)
    assert len(told["main"]) == 1 and told["beta"] == []  # 她暂停着，先不说
    beta.body.set_paused(False)
    _poll(main, beta)
    assert len(told["beta"]) == 1


def _sway_frames(seconds: float, wait_until) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        wait_until(lambda: False, 30)


def test_same_beat_each_her_own_way(make_main, two_settings, wait_until):  # noqa: F811
    main, beta = _two(make_main, two_settings(permissions=WITH_SWAY))
    _place(main, 100, 200)
    _place(beta, 600, 200)
    source, _tap, _told = _listening(main, beta)
    source.song = SONG
    _poll(main, beta)
    assert beta.music.beat is main.music.beat  # 同一个拍子
    [one] = run(main, wait_until, act("sway_to_music", style="sway", amplitude=20))
    [two] = run(beta, wait_until, act("sway_to_music", style="swing", amplitude=20))
    assert one.ok and two.ok, (one.message, two.message)
    assert main.music.stage.style == "sway" and beta.music.stage.style == "swing"  # 晃法各选各的
    assert source.metering and main.music.beat.in_use
    seen_main, seen_beta = set(), set()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        wait_until(lambda: False, 30)
        seen_main.add(main.body.window_controller.state().x)
        state = beta.body.window_controller.state()
        seen_beta.add((state.x, state.y))
    assert max(seen_main) - min(seen_main) >= 8 and len(seen_beta) > 3  # 两个都在动
    [stop] = run(main, wait_until, act("stop_swaying"))
    assert stop.ok and source.metering  # 她还在晃：音量表还开着
    [stop] = run(beta, wait_until, act("stop_swaying"))
    assert stop.ok and not source.metering and not main.music.beat.in_use


def test_stuck_together_they_sway_together(make_main, two_settings, wait_until):  # noqa: F811
    main, beta = _two(make_main, two_settings(permissions=WITH_SWAY))
    _place(main, 100, 200)
    _place(beta, 700, 200)
    source, _tap, _told = _listening(main, beta)
    source.song = SONG
    _poll(main, beta)
    [stick] = run(main, wait_until, act(STICK_TO_WINDOW))
    assert stick.ok and main.room.is_stuck("alpha"), stick.message
    [sway] = run(beta, wait_until, act("sway_to_music", style="sway", amplitude=20))
    assert sway.ok, sway.message
    # 主角色想自己晃：告诉她已经跟着一起晃了
    [refused] = run(main, wait_until, act("sway_to_music", style="figure8"))
    assert refused.status == "invalid" and refused.code == CODE_SWAYING_TOGETHER
    assert "乙乙" in refused.message and "unstick_window" in refused.message
    assert "你和乙乙贴在一起，她正跟着歌晃" in main.music.describe_for_model()
    # 她晃，主角色的窗口跟着动，保持贴着
    gaps, xs = set(), set()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        wait_until(lambda: False, 30)
        a, b = main.body.window_controller.state(), beta.body.window_controller.state()
        xs.add(a.x)
        gaps.add(b.x - (a.x + a.frame_width))
    assert max(xs) - min(xs) >= 8, xs
    # 一直贴着：跟着的慢一两帧，缝在几像素里来回（一帧最多挪 4 像素；实际运行时 -4 到 5）。
    # 不跟着的话 20 像素幅度会拉开到 40 像素
    assert max(abs(gap) for gap in gaps) <= 12, gaps
    assert beta.music.stage.is_swaying and main.room.is_stuck("alpha")


def test_one_look_for_both(make_main, two_settings, wait_until, monkeypatch):  # noqa: F811
    main, beta = _two(make_main, two_settings())
    seen = {"main": [], "beta": []}
    ended = {"main": [], "beta": []}
    for key, app in (("main", main), ("beta", beta)):
        app.events.published.connect(lambda e, k=key: seen[k].append(e) if e.type == SCREEN_SEEN else None)
        app.events.published.connect(lambda e, k=key: ended[k].append(e) if e.type == SCREEN_SHARE_ENDED else None)
        app.set_autonomy_enabled(True)
    screen = {"now": picture("#336699")}
    monkeypatch.setattr(screen_service, "grab_region", lambda rect: screen["now"])
    vision = ScriptedProvider(LOOK, LOOK)
    main.screen._vision_provider = lambda: vision  # noqa: SLF001
    main.screen._marker_factory = FakeMarker  # noqa: SLF001
    assert main.screen.start(Target(rect=RECT)) is None
    main.screen._next_at = 0  # noqa: SLF001 - 不等 60 秒
    main.screen._tick()  # noqa: SLF001
    assert wait_until(lambda: seen["main"] and seen["beta"], 5000), (main.screen.status_text(), seen, vision.requests)
    assert len(vision.requests) == 1  # 一眼只问了一次看图模型
    assert seen["main"][0].details == seen["beta"][0].details
    assert "用户正在给你看" in dict(beta.context_builder._extra_sections())["屏幕分享"]  # noqa: SLF001
    # 主角色暂停了：照样看，只给她（画面换了，不然一样的画面不看）
    main.body.set_paused(True)
    screen["now"] = picture("#cc8833")
    main.screen._next_at = 0  # noqa: SLF001
    main.screen._tick()  # noqa: SLF001
    assert wait_until(lambda: len(seen["beta"]) == 2, 5000)
    assert len(seen["main"]) == 1 and len(vision.requests) == 2
    # 两个都不能看：不看（不花钱）
    beta.body.set_paused(True)
    screen["now"] = picture("#22aa44")
    main.screen._next_at = 0  # noqa: SLF001
    main.screen._tick()  # noqa: SLF001
    wait_until(lambda: False, 200)
    assert len(vision.requests) == 2 and "暂停" in main.screen.status_text()
    main.screen.stop("测试停了")
    assert ended["main"] and ended["beta"]


def test_single_character_listens_and_looks_as_before(make_main, two_settings, wait_until):  # noqa: F811
    main = make_main(two_settings())
    source = FakeSource()
    main.music.source = source
    main.music.tap = FakeTap()
    main.save_music_settings(main.music_settings.model_copy(update={"enabled": True, "settle_seconds": 0.0}))
    assert main.music.followers == [] and main.music.leader is None
    source.song = SONG
    main.music.poll()
    assert "《晴天》" in main.music.describe_for_model()
    assert main._screen_audience() == [main]  # noqa: SLF001
