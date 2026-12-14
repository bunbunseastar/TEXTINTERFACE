"""屏幕分享（P23，1.25.0）。截图、窗口、看图模型、屏幕上的标记都用假的：不截用户的屏幕。

看图模型由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import json
import os
import sys

import pytest
from PySide6.QtCore import QObject, QRect, Qt, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest

from agent_rig import ScriptedProvider, decision
from ati.computer.service import LOOK_NOTICE
from ati.core.events import (
    MAX_LOOKS_PER_TURN,
    QUIET_OBSERVED_EVENTS,
    SCREEN_SEEN,
    SCREEN_SHARE_ENDED,
    WINDOW_RESIZED,
    Event,
    only_recent_looks,
)
from ati.dev.screen_page import ScreenPage
from ati.llm.base import LLMProviderError
from ati.screen import service as screen_service
from ati.screen.capture import WindowInfo, difference, fingerprint
from ati.screen.service import NO_VISION, ScreenShare, Target
from ati.settings.manager import ScreenSection
from ati.settings.web_store import ScreenStore
from test_app_smoke import make_app  # noqa: F401 - fixture
from test_will import settings_for

LOOK = json.dumps({"description": "[测试] 一个写着字的编辑器", "text": "[测试] hello", "warning": ""},
                  ensure_ascii=False)
RECT = QRect(100, 100, 400, 300)
WINDOW = WindowInfo(4242, "[测试] 记事本", "notepad.exe")


def picture(color: str, size=(400, 300)) -> QImage:
    image = QImage(size[0], size[1], QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return image


class FakeMarker(QObject):
    stop_clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.placed: list[QRect | None] = []
        self.text = ""
        self.closed = False

    def show_at(self, rect):
        self.placed.append(rect)

    def set_text(self, text):
        self.text = text

    def close_all(self):
        self.closed = True


class FakeGrabber:
    def __init__(self) -> None:
        self.image = picture("#336699")
        self.is_alive = True
        self.is_minimized = False
        self.grabs = 0

    def alive(self, hwnd):
        return self.is_alive

    def minimized(self, hwnd):
        return self.is_minimized

    def bounds(self, hwnd):
        return (150, 150, 750, 600)

    def grab(self, hwnd):
        self.grabs += 1
        return self.image


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def share(qapp, tmp_path, monkeypatch):
    state = {
        "settings": ScreenSection(interval_seconds=60, max_looks_per_day=5, max_minutes=30),
        "vision": ScriptedProvider(*[LOOK] * 10),
        "not_now": None, "events": [], "notes": [], "markers": [], "screen": picture("#336699"),
    }
    clock = Clock()
    grabber = FakeGrabber()

    def marker():
        made = FakeMarker()
        state["markers"].append(made)
        return made

    monkeypatch.setattr(screen_service, "grab_region", lambda rect: state["screen"])
    service = ScreenShare(
        lambda: state["settings"], publish=state["events"].append, not_now=lambda: state["not_now"],
        vision_provider=lambda: state["vision"], notify=state["notes"].append, grabber=grabber,
        marker_factory=marker, usage_path=tmp_path / "screen_looks.json", clock=clock, today=lambda: "2026-12-10",
    )
    service.state, service.clock, service.grabber = state, clock, grabber
    yield service
    service.shutdown()


def seen(share):
    return [event for event in share.state["events"] if event.type == SCREEN_SEEN]


def ended(share):
    return [event for event in share.state["events"] if event.type == SCREEN_SHARE_ENDED]


def later(share, wait_until, seconds: float) -> None:
    """时间往后走 seconds 秒，看一下要不要看一眼，等看图回来。"""
    share.clock.now += seconds
    share._tick()  # noqa: SLF001
    wait_until(lambda: not share.busy, 3000)


def test_pictures_are_compared_small(qapp):
    blue, also_blue, red = fingerprint(picture("#336699")), fingerprint(picture("#336699")), fingerprint(picture("#ffffff"))
    assert len(blue) == 32 * 18
    assert difference(blue, also_blue) == 0.0
    assert difference(blue, red) > 0.1
    assert difference(None, blue) == 1.0


def test_she_needs_a_vision_model_and_cannot_go_past_the_daily_limit(share):
    share.state["vision"] = None
    assert share.start(Target(rect=RECT)) == NO_VISION and not share.sharing
    share.state["vision"] = ScriptedProvider(LOOK)
    for _ in range(5):
        share.looks.add()
    assert "上限" in share.start(Target(rect=RECT)) and not share.sharing


def test_the_first_look_is_at_once_and_she_only_gets_a_description(share, wait_until):
    assert share.start(Target(rect=RECT)) is None
    assert wait_until(lambda: seen(share), 3000)
    [event] = seen(share)
    assert "第一眼" in event.details[0] and "一块区域" in event.details[0]
    assert LOOK_NOTICE in event.details
    assert "画面：[测试] 一个写着字的编辑器" in event.details and "画面上的字：[测试] hello" in event.details
    [request] = share.state["vision"].requests
    assert "没有任何动作可用" in request.messages[0].content  # 看图的那一次没有任何动作可用
    assert request.messages[-1].images and "屏幕的截图" in request.messages[0].content
    # 屏幕上有框和那一条，框在用户圈的地方
    [marker] = share.state["markers"]
    assert marker.placed[-1] == RECT and "她在看一块区域" in marker.text
    assert "用户正在给你看" in share.describe_for_model() and share.looks.value() == 1


def test_an_unchanged_screen_is_skipped_and_costs_nothing(share, wait_until):
    share.start(Target(rect=RECT))
    assert wait_until(lambda: seen(share), 3000)
    later(share, wait_until, 30)
    assert len(seen(share)) == 1  # 还没到 60 秒
    later(share, wait_until, 31)
    assert len(seen(share)) == 1 and len(share.state["vision"].requests) == 1  # 画面没变：没看
    assert "没变" in share.last_note
    share.state["screen"] = picture("#cc3322")
    later(share, wait_until, 61)
    assert wait_until(lambda: len(seen(share)) == 2, 3000)
    assert "第 2 眼" in seen(share)[1].details[0] and "变了大约" in seen(share)[1].details[-1]
    # 关掉「跳过没变的」：没变也看
    share.state["settings"] = share.state["settings"].model_copy(update={"skip_unchanged": False})
    later(share, wait_until, 61)
    assert wait_until(lambda: len(seen(share)) == 3, 3000)


def test_no_looking_while_she_is_paused_asleep_or_disturbed(share, wait_until):
    share.state["not_now"] = "你睡着了"
    share.start(Target(rect=RECT))
    wait_until(lambda: False, 200)
    assert seen(share) == [] and share.state["vision"].requests == [] and share.looks.value() == 0
    assert "现在不看：你睡着了" in share.status_text()
    share.state["not_now"] = None
    later(share, wait_until, 61)
    assert wait_until(lambda: seen(share), 3000)


def test_it_stops_by_itself_after_the_time_limit_and_tells_both(share, wait_until):
    share.start(Target(rect=RECT))
    assert wait_until(lambda: seen(share), 3000)
    later(share, wait_until, 30 * 60)
    assert not share.sharing
    [end] = ended(share)
    assert "到时间了" in end.details[0] and "1 眼" in end.details[0]
    assert share.state["notes"] and "到时间了" in share.state["notes"][0]
    assert share.state["markers"][0].closed and share.describe_for_model() == ""
    assert SCREEN_SHARE_ENDED in QUIET_OBSERVED_EVENTS  # 停了不单独叫醒她


def test_it_stops_at_the_daily_limit(share, wait_until):
    share.state["settings"] = share.state["settings"].model_copy(update={"max_looks_per_day": 2, "skip_unchanged": False})
    share.start(Target(rect=RECT))
    assert wait_until(lambda: seen(share), 3000)
    later(share, wait_until, 61)
    assert wait_until(lambda: len(seen(share)) == 2, 3000)
    later(share, wait_until, 61)
    assert not share.sharing and "上限" in ended(share)[0].details[0]
    assert len(share.state["vision"].requests) == 2


def test_the_user_stops_it_with_the_button(share, wait_until):
    share.start(Target(rect=RECT))
    assert wait_until(lambda: seen(share), 3000)
    share.state["markers"][0].stop_clicked.emit()
    assert not share.sharing and share.state["markers"][0].closed
    assert "用户停了" in ended(share)[0].details[0]
    assert share.state["notes"] == []  # 用户自己停的，不用再提示他
    share.stop()  # 再停一次没事
    assert len(ended(share)) == 1


def test_a_window_is_grabbed_by_itself_in_the_background(share, wait_until):
    share.start(Target(window=WINDOW))
    assert wait_until(lambda: seen(share), 3000)
    assert share.grabber.grabs == 1 and "「[测试] 记事本」" in seen(share)[0].details[0]
    assert share.state["markers"][0].placed[-1] is not None  # 框跟着窗口
    # 最小化了：不看，框收起来
    share.grabber.is_minimized = True
    share.grabber.image = picture("#cc3322")
    later(share, wait_until, 61)
    assert len(seen(share)) == 1 and "最小化" in share.last_note
    assert share.state["markers"][0].placed[-1] is None
    # 窗口关掉了：停
    share.grabber.is_alive = False
    later(share, wait_until, 1)
    assert not share.sharing and "窗口关掉了" in ended(share)[0].details[0]


def test_it_stops_after_the_vision_model_fails_a_few_times(share, wait_until):
    share.state["vision"] = ScriptedProvider(LLMProviderError("[测试] 连不上"), "不是 JSON", LLMProviderError("[测试] 连不上"))
    share.state["settings"] = share.state["settings"].model_copy(update={"skip_unchanged": False})
    share.start(Target(rect=RECT))
    assert wait_until(lambda: not share.busy and share.looks.value() == 1, 3000)
    assert "没看成" in share.last_note and seen(share) == []
    later(share, wait_until, 61)
    later(share, wait_until, 61)
    assert not share.sharing and "连着 3 眼" in ended(share)[0].details[0]


def test_the_daily_count_survives_a_restart(share, tmp_path, qapp):
    share.looks.add()
    share.looks.add()
    again = ScreenShare(lambda: ScreenSection(), publish=lambda e: None, not_now=lambda: None,
                        vision_provider=lambda: None, usage_path=tmp_path / "screen_looks.json", today=lambda: "2026-12-10")
    assert again.looks.value() == 2
    tomorrow = ScreenShare(lambda: ScreenSection(), publish=lambda e: None, not_now=lambda: None,
                           vision_provider=lambda: None, usage_path=tmp_path / "screen_looks.json",
                           today=lambda: "2026-12-11")
    assert tomorrow.looks.value() == 0


def test_the_settings_have_safe_limits():
    section = ScreenSection()
    assert (section.interval_seconds, section.skip_unchanged, section.max_looks_per_day, section.max_minutes) == (
        60.0, True, 200, 60.0)
    for allowed in (0.1, 0.5, 5, 60):
        assert ScreenSection(interval_seconds=allowed).interval_seconds == allowed
    for wrong in (0, 0.05, -1):
        with pytest.raises(ValueError):
            ScreenSection(interval_seconds=wrong)


def test_an_old_long_interval_becomes_60_and_the_rest_is_kept(tmp_path):
    """1.31.0 以前能存到 1800 秒：升级以后按 60 秒，同一份里别的设置不能丢。"""
    store = ScreenStore(tmp_path)
    store.path.write_text(json.dumps({"settings": {"interval_seconds": 120.0, "max_looks_per_day": 33}}), encoding="utf-8")
    section = store.apply(ScreenSection())
    assert (section.interval_seconds, section.max_looks_per_day, store.problem) == (60.0, 33, "")


def test_a_short_interval_looks_again_as_soon_as_the_last_look_is_done(share, wait_until):
    share.state["settings"] = ScreenSection(interval_seconds=0.5, skip_unchanged=False, max_looks_per_day=50)
    share.start(Target(rect=RECT))
    assert wait_until(lambda: seen(share), 3000)
    assert "每 0.5 秒左右" in share.describe_for_model()
    later(share, wait_until, 0.3)
    assert len(share.state["vision"].requests) == 1  # 还没到 0.5 秒
    later(share, wait_until, 0.3)
    assert wait_until(lambda: len(seen(share)) == 2, 3000)
    # 上一眼还没看完：到点了也不叠着看，看完马上看下一眼
    share._pending_look = 999  # noqa: SLF001
    share.clock.now += 5
    share._tick()  # noqa: SLF001
    assert len(share.state["vision"].requests) == 2
    share._pending_look = None  # noqa: SLF001
    later(share, wait_until, 0)
    assert wait_until(lambda: len(seen(share)) == 3, 3000)


def test_only_the_last_few_looks_are_given_in_one_turn():
    looks = [Event(SCREEN_SEEN, (f"第 {n} 眼",), at=n) for n in range(1, 9)]
    moved = Event(WINDOW_RESIZED, ("大小变了",), at=2.5)
    kept = only_recent_looks([*looks[:2], moved, *looks[2:]])
    assert [event.details[-1] for event in kept] == ["大小变了", "第 6 眼", "第 7 眼", "第 8 眼"]
    assert "还看了 5 眼" in kept[1].details[0] and len(kept[2].details) == 1
    few = looks[:MAX_LOOKS_PER_TURN]
    assert only_recent_looks(few) == few


def test_she_gets_only_the_last_few_looks(rig, wait_until):
    """不管是自己醒来，还是用户说话时一并告诉她，都一样。"""
    looks = tuple(Event(SCREEN_SEEN, (f"第 {n} 眼",)) for n in range(1, 8))
    for start in ("wake", "user"):
        agent_rig = rig(decision())
        if start == "wake":
            agent_rig.agent.wake(looks)
        else:
            for look in looks:
                agent_rig.agent.carry(look)
            agent_rig.send("[测试] 你好")
        assert wait_until(lambda: agent_rig.provider.requests and agent_rig.settled(), 5000)
        sent = agent_rig.last_user_message()
        assert "第 7 眼" in sent and "第 5 眼" in sent and "第 4 眼" not in sent and "还看了 4 眼" in sent


def test_the_user_types_the_interval(share):
    saved = []
    page = ScreenPage(share, settings=lambda: share.state["settings"], defaults=ScreenSection(),
                      save=lambda section: saved.append(section), pick_region=lambda: None, pick_window=lambda: None)

    def typed(text: str) -> float:
        page.interval_box.selectAll()
        page.interval_box.lineEdit().clear()
        QTest.keyClicks(page.interval_box.lineEdit(), text)
        page.save()
        return saved[-1].interval_seconds

    assert typed("7") == 7.0
    assert typed("2.5") == 2.5
    assert typed("60") == 60.0
    assert typed("0") == 0.1  # 0 就是最短的
    page.interval_box.lineEdit().clear()
    page.interval_box.lineEdit().insert("3。5")  # 中文输入法的句号
    page.save()
    assert saved[-1].interval_seconds == 3.5


@pytest.mark.skipif(sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen",
                    reason="只在 Windows 上、窗口真的显示出来时截得到（平时测试不弹窗口；实际试时另外跑）")
def test_a_real_window_of_our_own_can_be_grabbed(qapp, wait_until):
    from PySide6.QtWidgets import QLabel

    from ati.screen.capture import WindowGrabber

    label = QLabel("[测试]")
    label.setStyleSheet("background:#3030c0")
    label.resize(300, 200)
    label.show()
    wait_until(lambda: False, 300)
    grabber = WindowGrabber()
    image = grabber.grab(int(label.winId()))
    assert image is not None and image.width() >= 300
    middle = image.pixelColor(image.width() // 2, image.height() * 2 // 3)
    assert (middle.red(), middle.green(), middle.blue()) == (48, 48, 192)
    assert all(info.hwnd != int(label.winId()) for info in grabber.windows())  # 自己的窗口不在列表里
    label.close()


def test_the_app_wires_it_in(make_app, tmp_path, wait_until, monkeypatch):
    app = make_app(settings_for(tmp_path))
    assert not app.screen.sharing and app.screen.describe_for_model() == ""
    events: list[Event] = []
    app.events.published.connect(lambda event: events.append(event) if event.type == SCREEN_SEEN else None)
    monkeypatch.setattr(screen_service, "grab_region", lambda rect: picture("#336699"))
    vision = ScriptedProvider(LOOK)
    app.screen._vision_provider = lambda: vision  # noqa: SLF001
    app.screen._marker_factory = FakeMarker  # noqa: SLF001 - 不在屏幕上画框
    assert app.screen.start(Target(rect=RECT)) is None
    wait_until(lambda: False, 200)
    assert events == [] and "自主活动关着" in app.screen.status_text()  # 自主活动关着时不看（测试里默认关着）
    app.set_autonomy_enabled(True)
    app.screen._next_at = 0  # noqa: SLF001 - 不等 60 秒
    app.screen._tick()  # noqa: SLF001
    assert wait_until(lambda: events, 5000), app.screen.status_text()
    sections = dict(app.context_builder._extra_sections())  # noqa: SLF001
    assert "用户正在给你看" in sections["屏幕分享"]
    app.screen.stop()
    assert not app.screen.sharing
    app.save_screen_settings(app.screen_settings.model_copy(update={"interval_seconds": 7.5}))
    assert app.screen_settings.interval_seconds == 7.5
    assert app.screen_store.apply(app.settings.app.screen).interval_seconds == 7.5  # 记下来了


def test_the_window_list_never_locks_her_window(make_app, tmp_path, wait_until):
    """1.25.1：用户从托盘开「选一个窗口…」，列表藏在别的窗口后面，又点了一次；分享开了以后第一个列表还挡着，
    她的窗口打不了字、那一条上的「停」点不动，停了也不行。现在列表不挡别的窗口，同时只开一个。"""
    from PySide6.QtWidgets import QApplication

    from ati.screen.ui import WindowChooser

    class Grabber(FakeGrabber):
        def windows(self):
            return [WINDOW]

    app = make_app(settings_for(tmp_path))
    app.screen._vision_provider = lambda: ScriptedProvider(LOOK)  # noqa: SLF001
    app.screen._grabber = Grabber()  # noqa: SLF001
    app.screen._marker_factory = FakeMarker  # noqa: SLF001
    app.pick_screen_window()
    app.pick_screen_window()  # 又点了一次：不开第二个
    choosers = [w for w in QApplication.topLevelWidgets() if isinstance(w, WindowChooser) and w.isVisible()]
    assert len(choosers) == 1
    assert QApplication.activeModalWidget() is None  # 什么都没挡着
    assert choosers[0].windowFlags() & Qt.WindowType.WindowStaysOnTopHint  # 浮在最前面，不会藏在后面
    choosers[0].accept()
    assert app.screen.sharing
    assert wait_until(lambda: not any(isinstance(w, WindowChooser) and w.isVisible()
                                      for w in QApplication.topLevelWidgets()), 2000)
    assert app._screen_chooser is None  # noqa: SLF001
    app.screen.stop()
    # 没选「看图」模型时的提示也不挡别的窗口
    app.screen._vision_provider = lambda: None  # noqa: SLF001
    app.pick_screen_window()
    assert QApplication.activeModalWidget() is None
