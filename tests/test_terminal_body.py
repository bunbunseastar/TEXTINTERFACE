"""TerminalBody（身体接口）和系统托盘。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QSystemTrayIcon

from ati.body import Body, BodyState, WindowController
from ati.body.terminal import TerminalBody, TrayController, make_app_icon
from ati.body.terminal.terminal_body import format_user_echo
from ati.settings import AppConfig, TypingSection


@pytest.fixture
def body(qapp, fast_config):
    instance = TerminalBody(fast_config)
    instance.window_controller.show()
    qapp.processEvents()
    yield instance
    instance.cancel_output()
    instance.window.force_close()
    instance.window.deleteLater()
    qapp.processEvents()


def send(body: TerminalBody, text: str) -> None:
    """像用户一样：在输入框里填入文字并按 Enter。"""
    body.window.input.setPlainText(text)
    QTest.keyClick(body.window.input, Qt.Key.Key_Return)


# ---- 接口 ----


def test_terminal_body_implements_the_body_interface(body):
    assert isinstance(body, Body)
    assert isinstance(body.window_controller, WindowController)
    assert body.body_type == "terminal"


def test_type_text_returns_immediately_and_types_gradually(qapp, wait_until):
    body = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=200)))
    body.window_controller.show()
    finished = []
    body.signals.output_finished.connect(finished.append)
    text = "你能看到我打的字吗\nCan you read this? (｡･ω･｡)"

    job = body.type_text(text)

    assert body.window.display.plain_text() == ""  # 调用立即返回，文字还没出现
    assert body.observe().typing is True
    lengths = set()
    assert wait_until(lambda: lengths.add(len(body.window.display.plain_text())) or finished == [job])
    assert body.window.display.plain_text() == text
    assert len(lengths) > 3  # 文字是逐步出现的
    assert body.observe().typing is False
    body.window.force_close()


def test_type_text_speed_can_be_given_per_call(body, wait_until):
    body.type_text("x" * 40, chars_per_second=2000)
    assert wait_until(lambda: body.window.display.plain_text() == "x" * 40, timeout_ms=1000)


def test_append_text_shows_whole_text_at_once(body, wait_until):
    finished = []
    body.signals.output_finished.connect(finished.append)

    job = body.append_text("整段出现的文字")

    assert wait_until(lambda: finished == [job])
    assert body.window.display.plain_text() == "整段出现的文字"


def test_each_output_starts_on_a_new_line(body, wait_until):
    body.type_text("第一段")
    body.append_text("第二段")
    last = body.type_text("第三段")
    finished = []
    body.signals.output_finished.connect(finished.append)

    assert wait_until(lambda: last in finished)
    assert body.window.display.plain_text() == "第一段\n第二段\n第三段"


def test_user_message_is_echoed_and_forwarded(body):
    received = []
    body.signals.user_message.connect(received.append)

    send(body, "你好")

    assert received == ["你好"]
    assert body.window.display.plain_text() == "> 你好"


def test_multiline_user_message_echo():
    assert format_user_echo("一行") == "> 一行"
    assert format_user_echo("第一行\n第二行\n\n第四行") == "> 第一行\n  第二行\n  \n  第四行"


def test_user_echo_is_not_delayed_by_character_output(qapp, wait_until):
    """角色正在逐字输出时，用户的输入也要立刻显示出来。"""
    body = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=20)))
    body.window_controller.show()
    body.type_text("角色正在慢慢地输出一段比较长的文字")
    assert wait_until(lambda: len(body.window.display.plain_text()) >= 3)

    send(body, "插一句")

    text = body.window.display.plain_text()
    assert text.endswith("\n> 插一句")
    assert body.observe().typing is True  # 角色的输出没有被打断

    body.cancel_output()
    body.window.force_close()


def test_show_notice_is_immediate_and_separate(body):
    body.show_notice("[提示] 这是程序提示")
    send(body, "hi")
    assert body.window.display.plain_text() == "[提示] 这是程序提示\n> hi"


def test_cancel_output_keeps_shown_text(qapp, wait_until):
    body = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=20)))
    body.window_controller.show()
    cancelled = []
    body.signals.output_cancelled.connect(cancelled.append)
    first = body.type_text("这段文字不会输出完")
    second = body.type_text("这段根本不会开始")
    assert wait_until(lambda: len(body.window.display.plain_text()) >= 2)

    result = body.cancel_output()
    shown = body.window.display.plain_text()
    wait_until(lambda: False, timeout_ms=200)

    assert result == [first, second] and cancelled == [first, second]
    assert body.window.display.plain_text() == shown  # 取消后不再有新文字
    assert shown and shown != "这段文字不会输出完"
    assert body.observe().pending_outputs == 0
    body.window.force_close()


# ---- 暂停 ----


def test_pause_stops_typing_and_resume_continues(qapp, wait_until):
    body = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=100)))
    body.window_controller.show()
    changes = []
    body.signals.paused_changed.connect(changes.append)
    text = "暂停测试" * 10
    body.type_text(text)
    assert wait_until(lambda: len(body.window.display.plain_text()) >= 4)

    body.set_paused(True)
    frozen = body.window.display.plain_text()
    wait_until(lambda: False, timeout_ms=250)

    assert body.is_paused
    assert body.window.display.plain_text() == frozen  # 暂停期间没有新文字
    assert len(frozen) < len(text)
    assert "已暂停" in body.window.windowTitle()
    state = body.observe()
    assert state.paused is True and state.typing is False and state.pending_outputs == 1

    body.set_paused(True)  # 重复设置不产生通知
    body.set_paused(False)

    assert wait_until(lambda: body.window.display.plain_text() == text)
    assert "已暂停" not in body.window.windowTitle()
    assert changes == [True, False]
    body.window.force_close()


def test_user_can_still_type_while_paused(body):
    received = []
    body.signals.user_message.connect(received.append)
    body.set_paused(True)

    send(body, "暂停时的输入")

    assert received == ["暂停时的输入"]
    assert "> 暂停时的输入" in body.window.display.plain_text()


def test_pause_from_window_context_menu(body):
    body.window.pause_requested.emit(True)
    assert body.is_paused
    body.window.pause_requested.emit(False)
    assert not body.is_paused


# ---- 状态 ----


def test_observe_reports_real_state(body, qapp):
    body.window.resize(420, 300)
    qapp.processEvents()

    state = body.observe()

    assert isinstance(state, BodyState)
    assert state.body_type == "terminal"
    assert (state.window.width, state.window.height) == (420, 300)
    assert state.window.visible is True and state.window.minimized is False
    assert state.paused is False and state.typing is False and state.pending_outputs == 0

    body.window_controller.minimize()
    qapp.processEvents()
    assert body.observe().window.minimized is True


# ---- 大量输入与长文本 ----


def test_rapid_messages_are_all_echoed_in_order(body, qapp):
    received = []
    body.signals.user_message.connect(received.append)
    messages = [f"第 {index} 条 msg (｡･ω･｡)" for index in range(60)]

    for message in messages:
        send(body, message)

    assert received == messages
    assert body.window.display.plain_text() == "\n".join("> " + m for m in messages)


def test_long_text_is_typed_completely_without_freezing(body, wait_until):
    import time

    from PySide6.QtCore import QTimer

    text = "很长的一段文字，用来检查长文本输出。Long text check. (｡･ω･｡)\n" * 120  # 约 5000 个字符
    finished = []
    body.signals.output_finished.connect(finished.append)
    gaps: list[float] = []
    last = [time.monotonic()]

    def beat() -> None:
        now = time.monotonic()
        gaps.append(now - last[0])
        last[0] = now

    heartbeat = QTimer()
    heartbeat.setInterval(5)
    heartbeat.timeout.connect(beat)
    heartbeat.start()

    job = body.type_text(text)
    assert wait_until(lambda: finished == [job], timeout_ms=20000)
    heartbeat.stop()

    assert body.window.display.plain_text() == text.rstrip("\n") or body.window.display.plain_text() == text
    assert max(gaps) < 0.3, f"界面最长停顿 {max(gaps):.3f} 秒"
    bar = body.window.display.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == bar.maximum()  # 可以滚动，且停在最新位置


def test_huge_instant_text_does_not_break(body, wait_until):
    text = "一行文字\n" * 20000  # 超过历史上限，较早的行会被丢弃
    finished = []
    body.signals.output_finished.connect(finished.append)

    job = body.append_text(text)

    assert wait_until(lambda: finished == [job], timeout_ms=20000)
    assert body.window.display.document().blockCount() <= 5000


# ---- 托盘 ----


@pytest.fixture
def tray(body):
    controller = TrayController(body, "Augustine — Text Interface", make_app_icon())
    yield controller
    controller.hide()
    controller.deleteLater()


def test_icon_is_drawn(qapp):
    icon = make_app_icon()
    assert not icon.isNull()
    assert {size.width() for size in icon.availableSizes()} >= {16, 32, 64}


def test_tray_menu_has_show_pause_quit(tray):
    labels = [action.text() for action in tray.menu.actions() if not action.isSeparator()]
    assert labels == ["显示窗口", "暂停", "窗口置顶", "重启", "退出"]  # 1.12.2：「重启」紧挨在「退出」上面
    assert tray.pause_action.isCheckable() and tray.pin_action.isCheckable()


def test_tray_show_brings_window_back(tray, body, qapp):
    body.window.close_to_tray = True
    body.window.close()  # 用户点了关闭按钮
    assert not body.window.isVisible()

    tray.show_action.trigger()
    qapp.processEvents()

    assert body.window.isVisible()
    assert body.observe().window.hidden_by_user is False


def test_tray_click_shows_window(tray, body, qapp):
    body.window_controller.hide()
    tray.tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    qapp.processEvents()
    assert body.window.isVisible()


def test_tray_pause_toggles_body(tray, body):
    tray.pause_action.trigger()
    assert body.is_paused
    assert "已暂停" in tray.tray.toolTip()

    tray.pause_action.trigger()
    assert not body.is_paused
    assert "已暂停" not in tray.tray.toolTip()


def test_tray_follows_pause_from_elsewhere(tray, body):
    body.set_paused(True)  # 例如从窗口右键菜单暂停
    assert tray.pause_action.isChecked()
    body.set_paused(False)
    assert not tray.pause_action.isChecked()


def test_tray_pin_toggles_window(tray, body, qapp):
    tray.pin_action.trigger()
    qapp.processEvents()
    assert body.window.is_always_on_top and body.window.isVisible()

    body.window.set_always_on_top(False)  # 从别处取消置顶，托盘菜单要跟着更新
    assert not tray.pin_action.isChecked()


def test_tray_pin_is_the_users_choice(tray, body, qapp):
    """1.12.3：托盘里点「窗口置顶」是用户亲手改的：记下来（她要隔一段时间才能改回去），也告诉她。"""
    events = []
    body.signals.window_event.connect(lambda kind, details: events.append((kind, details)))
    tray.pin_action.trigger()
    qapp.processEvents()
    assert body.window_controller.last_user_pin()[0] is True
    tray.pin_action.trigger()
    qapp.processEvents()
    assert body.window_controller.last_user_pin()[0] is False
    assert events == [("window_pinned", ("用户把窗口设成了置顶。",)), ("window_pinned", ("用户取消了窗口置顶。",))]
    body.window_controller.set_always_on_top(True)  # 程序或她改的不算用户的
    assert body.window_controller.last_user_pin()[0] is False and len(events) == 2


def test_tray_quit_emits_request(tray):
    requests = []
    tray.quit_requested.connect(lambda: requests.append(1))
    tray.quit_action.trigger()
    assert requests == [1]


def test_tray_restart_emits_request(tray):
    requests = []
    tray.restart_requested.connect(lambda: requests.append(1))
    tray.restart_action.trigger()
    assert requests == [1]
    actions = tray.menu.actions()
    assert actions.index(tray.restart_action) + 1 == actions.index(tray.quit_action)
    tray.add_action("[测试] 别的", lambda: None)  # 别处加的菜单项放在分隔线上面，不夹在重启和退出之间
    actions = tray.menu.actions()
    assert actions.index(tray.restart_action) + 1 == actions.index(tray.quit_action)


def test_tray_hint_is_shown_only_once(tray, body, monkeypatch):
    shown = []
    monkeypatch.setattr(tray.tray, "showMessage", lambda *args: shown.append(args))
    body.window.close_to_tray = True

    body.window.close()
    body.window_controller.show()
    body.window.close()

    assert len(shown) == 1
    assert "程序仍在运行" in shown[0][1]


# ---- 清空、字号、颜色、按编号取消（Phase 2） ----


def test_clear_text_removes_everything(body, wait_until):
    body.type_text("将被清空")
    body.show_notice("提示也会被清空")
    assert wait_until(lambda: not body.observe().typing)

    body.clear_text()

    assert body.window.display.plain_text() == ""
    body.type_text("清空之后")
    assert wait_until(lambda: body.window.display.plain_text() == "清空之后")


def test_font_size_and_color_are_reported(body):
    state = body.observe()
    assert (state.font_size, state.text_color) == (11, "#b8e6bd")

    body.set_font_size(20)
    body.set_text_color("#E6C07B")

    state = body.observe()
    assert (state.font_size, state.text_color) == (20, "#e6c07b")


def test_cancel_one_output_by_id(qapp, wait_until):
    from ati.settings import AppConfig, TypingSection

    slow = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=5)))
    cancelled = []
    slow.signals.output_cancelled.connect(cancelled.append)
    first = slow.type_text("第一段，输出得很慢")
    second = slow.type_text("第二段")

    assert slow.cancel_output(second) == [second]
    assert slow.cancel_output(second) == []  # 已经取消过了
    assert slow.cancel_output(9999) == []

    assert cancelled == [second] and slow.observe().pending_outputs == 1
    assert slow.cancel_output() == [first]
    slow.window.force_close()
    slow.window.deleteLater()


def test_observe_reports_opacity_and_frame(body):
    window = body.observe().window
    assert window.opacity == 1.0 and window.maximized is False
    assert window.frame_width >= window.width and window.frame_height >= window.height
