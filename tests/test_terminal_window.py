"""文字窗口的各个部件：显示区、光标、输入框、窗口、窗口控制器。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtTest import QTest

from ati.body.terminal.display import CHARACTER, NOTICE, USER, TerminalDisplay
from ati.body.terminal.input_widget import InputWidget
from ati.body.terminal.window import PAUSED_SUFFIX, TerminalWindow
from ati.body.terminal.window_controller import TerminalWindowController
from ati.settings import AppearanceSection, WindowSection

UNICODE_SAMPLE = "中文 English 123 :) (｡･ω･｡) ಠ_ಠ ¯\\_(ツ)_/¯ ( ͡° ͜ʖ ͡°) 😀 👨‍👩‍👧"


@pytest.fixture
def appearance() -> AppearanceSection:
    return AppearanceSection()


@pytest.fixture
def display(qapp, appearance):
    widget = TerminalDisplay(appearance)
    widget.resize(360, 200)
    widget.show()
    qapp.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()


@pytest.fixture
def window(qapp, appearance):
    win = TerminalWindow(WindowSection(), appearance)
    yield win
    win.force_close()
    win.deleteLater()
    qapp.processEvents()


# ---- 显示区 ----


def test_display_keeps_unicode_intact(display):
    display.append_text(UNICODE_SAMPLE)
    assert display.plain_text() == UNICODE_SAMPLE


def test_display_appends_piece_by_piece(display):
    for piece in ["你", "好", "\n", "world"]:
        display.append_text(piece)
    assert display.plain_text() == "你好\nworld"


def test_display_starts_new_line_when_kind_changes(display):
    display.append_text("角色说到一半", CHARACTER)
    display.append_text("> 用户插话", USER)
    display.append_text("继续说", CHARACTER)
    display.append_text("[提示]", NOTICE)

    assert display.plain_text() == "角色说到一半\n> 用户插话\n继续说\n[提示]"


def test_display_begin_entry(display):
    display.begin_entry()  # 空白时不产生空行
    assert display.plain_text() == ""

    display.append_text("第一段")
    display.begin_entry()
    display.begin_entry()  # 已在行首，不重复换行
    display.append_text("第二段")

    assert display.plain_text() == "第一段\n第二段"


def test_display_append_entry_always_starts_a_new_line(display):
    display.append_entry("> 第一条", USER)
    display.append_entry("> 第二条", USER)  # 同一种文字连续出现也要分行
    display.append_entry("", USER)  # 空内容不产生空行
    display.append_entry("[提示]", NOTICE)

    assert display.plain_text() == "> 第一条\n> 第二条\n[提示]"


def test_display_uses_different_colors(display, appearance):
    display.append_text("角色", CHARACTER)
    display.append_text("> 用户", USER)
    display.append_text("提示", NOTICE)

    def color_at(position: int) -> str:
        cursor = QTextCursor(display.document())
        cursor.setPosition(position)
        cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor)
        return cursor.charFormat().foreground().color().name()

    text = display.plain_text()
    assert color_at(text.index("角")) == appearance.text_color
    assert color_at(text.index("用")) == appearance.user_text_color
    assert color_at(text.index("提")) == appearance.notice_color


def test_display_is_read_only_terminal_style(display, appearance):
    assert display.isReadOnly()
    assert display.frameShape() == display.Shape.NoFrame
    assert display.font().pointSize() == appearance.font_size
    assert display.font().styleHint() == display.font().StyleHint.Monospace


def test_display_follows_new_text_when_at_bottom(display, qapp):
    for index in range(80):
        display.append_text(f"第 {index} 行\n")
    qapp.processEvents()
    bar = display.verticalScrollBar()

    assert bar.maximum() > 0  # 内容超出窗口，可以滚动
    assert bar.value() == bar.maximum()  # 一直跟随最新文字


def test_display_does_not_jump_while_reading_history(display, qapp):
    for index in range(80):
        display.append_text(f"第 {index} 行\n")
    qapp.processEvents()
    bar = display.verticalScrollBar()
    bar.setValue(0)  # 用户滚上去看历史

    display.append_text("角色又输出了新的文字\n" * 5)
    qapp.processEvents()

    assert bar.value() == 0  # 不被新文字拉回底部
    assert "第 0 行" in display.plain_text()

    display.append_text("> 用户发了消息", USER)  # 用户自己发消息时回到底部
    qapp.processEvents()
    assert bar.value() == bar.maximum()


def test_display_stays_at_bottom_when_resized(display, qapp):
    """1.12.1：窗口调整大小之后，原来停在最底下的仍旧停在最底下；往上翻着看的不动。"""
    display.resize(300, 200)
    display.show()
    for index in range(80):
        display.append_text(f"第 {index} 行，写长一点让它换行，换行之后的行数跟着宽度变\n")
    qapp.processEvents()
    bar = display.verticalScrollBar()
    assert bar.value() == bar.maximum() > 0
    for size in ((200, 150), (500, 400), (260, 120)):
        display.resize(*size)
        qapp.processEvents()
        assert bar.value() == bar.maximum(), size

    bar.setValue(10)  # 往上翻着看
    display.resize(220, 160)
    qapp.processEvents()
    assert bar.value() != bar.maximum()


def test_display_limits_history(qapp):
    display = TerminalDisplay(AppearanceSection(history_max_lines=100))
    for index in range(500):
        display.append_text(f"{index}\n")

    assert display.document().blockCount() <= 100
    assert "499" in display.plain_text()
    assert "\n0\n" not in "\n" + display.plain_text()
    display.deleteLater()


def test_cursor_blinks(display, wait_until):
    display._blink_timer.setInterval(20)
    display._blink_timer.start()
    seen = set()

    def both_states_seen() -> bool:
        seen.add(display.cursor_visible_now)
        return seen == {True, False}

    assert wait_until(both_states_seen, timeout_ms=2000)


def test_cursor_is_painted_after_last_character(display, appearance, qapp):
    display.append_text("abc")
    cursor_color = QColor(appearance.text_color).rgb()

    def count_cursor_pixels() -> int:
        end = QTextCursor(display.document())
        end.movePosition(QTextCursor.MoveOperation.End)
        rect = display.cursorRect(end)
        image = display.viewport().grab().toImage()
        ratio = image.devicePixelRatio()
        count = 0
        # 只统计最后一个字符右侧的区域，避免把文字本身算进去
        for x in range(int((rect.left() + 1) * ratio), int((rect.left() + 12) * ratio)):
            for y in range(int(rect.top() * ratio), int((rect.bottom() + 2) * ratio)):
                if 0 <= x < image.width() and 0 <= y < image.height() and image.pixel(x, y) == cursor_color:
                    count += 1
        return count

    display._blink_timer.stop()
    display._cursor_on = True
    assert count_cursor_pixels() > 0

    display._cursor_on = False
    assert count_cursor_pixels() == 0

    display._cursor_on = True
    display.set_cursor_enabled(False)
    assert count_cursor_pixels() == 0


def test_cursor_timer_stops_when_hidden(display, qapp):
    assert display._blink_timer.isActive()
    display.hide()
    qapp.processEvents()
    assert not display._blink_timer.isActive()


# ---- 输入框 ----


@pytest.fixture
def input_widget(qapp, appearance):
    widget = InputWidget(appearance)
    widget.resize(360, 40)
    widget.show()
    qapp.processEvents()
    widget.sent = []
    widget.submitted.connect(widget.sent.append)
    yield widget
    widget.close()
    widget.deleteLater()


def test_enter_sends_and_clears(input_widget):
    QTest.keyClicks(input_widget, "hello")
    QTest.keyClick(input_widget, Qt.Key.Key_Return)

    assert input_widget.sent == ["hello"]
    assert input_widget.toPlainText() == ""


def test_keypad_enter_also_sends(input_widget):
    input_widget.setPlainText("123")
    QTest.keyClick(input_widget, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    assert input_widget.sent == ["123"]


def test_shift_enter_inserts_newline(input_widget):
    QTest.keyClicks(input_widget, "line1")
    QTest.keyClick(input_widget, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClicks(input_widget, "line2")

    assert input_widget.sent == []
    assert input_widget.toPlainText() == "line1\nline2"

    QTest.keyClick(input_widget, Qt.Key.Key_Return)
    assert input_widget.sent == ["line1\nline2"]


@pytest.mark.parametrize("blank", ["", "   ", "\n\n", " \n \t "])
def test_blank_input_is_not_sent(input_widget, blank):
    input_widget.setPlainText(blank)
    QTest.keyClick(input_widget, Qt.Key.Key_Return)
    assert input_widget.sent == []


def test_unicode_input_is_sent_unchanged(input_widget):
    input_widget.setPlainText(UNICODE_SAMPLE)
    QTest.keyClick(input_widget, Qt.Key.Key_Return)
    assert input_widget.sent == [UNICODE_SAMPLE]


def test_input_grows_with_lines_up_to_a_limit(input_widget, qapp):
    one_line = input_widget.height()

    input_widget.setPlainText("a\nb\nc")
    qapp.processEvents()
    three_lines = input_widget.height()

    input_widget.setPlainText("\n".join("x" * 20))
    qapp.processEvents()
    many_lines = input_widget.height()

    input_widget.clear()
    qapp.processEvents()

    assert three_lines > one_line
    assert many_lines > three_lines
    line = input_widget.fontMetrics().lineSpacing()
    assert many_lines <= InputWidget.MAX_VISIBLE_LINES * line + 30
    assert input_widget.height() == one_line


def test_input_has_placeholder(input_widget):
    assert input_widget.placeholderText() == "输入文字..."


# ---- 窗口 ----


def test_window_initial_size_and_title(window):
    assert (window.width(), window.height()) == (360, 240)
    assert window.windowTitle() == "Augustine"
    assert (window.minimumWidth(), window.minimumHeight()) == (240, 140)


def test_window_size_comes_from_config(qapp, appearance):
    win = TerminalWindow(WindowSection(title="测试", width=500, height=300), appearance)
    assert (win.width(), win.height()) == (500, 300)
    assert win.windowTitle() == "测试"
    win.deleteLater()


def test_window_can_be_resized_by_user_but_not_below_minimum(window, qapp):
    window.show()
    window.resize(600, 420)
    qapp.processEvents()
    assert (window.width(), window.height()) == (600, 420)

    window.resize(50, 50)
    qapp.processEvents()
    assert (window.width(), window.height()) == (240, 140)


def test_window_uses_native_frame(window):
    """使用系统标题栏：拖动、缩放、最小化由系统提供。"""
    flags = window.windowFlags()
    assert not flags & Qt.WindowType.FramelessWindowHint
    assert window.isWindow()


def test_hex_to_colorref():
    from ati.body.terminal.native_frame import hex_to_colorref

    assert hex_to_colorref("#000000") == 0x000000
    assert hex_to_colorref("#ff0000") == 0x0000FF  # COLORREF 的字节顺序是 蓝-绿-红
    assert hex_to_colorref("#1b211d") == 0x1D211B


def test_title_bar_styling_never_breaks_the_window(window, qapp):
    """标题栏配色在不支持的环境里（例如测试用的 offscreen 平台）只是不生效，不能出错。"""
    from ati.body.terminal.native_frame import apply_title_bar_colors

    window.show()
    qapp.processEvents()

    assert window.isVisible()
    assert isinstance(window.title_bar_styled, bool)
    assert apply_title_bar_colors(0, "#1b211d", "#d5dfd8") is False  # 无效窗口句柄


def test_window_forwards_submitted_messages(window, qapp):
    received = []
    window.message_submitted.connect(received.append)
    window.show()
    qapp.processEvents()

    window.input.setPlainText("你好")
    QTest.keyClick(window.input, Qt.Key.Key_Return)

    assert received == ["你好"]


def test_always_on_top_toggle(window, qapp):
    changes = []
    window.always_on_top_changed.connect(changes.append)
    window.show()
    qapp.processEvents()
    assert not window.is_always_on_top

    window.set_always_on_top(True)
    qapp.processEvents()
    assert window.is_always_on_top
    assert window.isVisible()  # 切换置顶后窗口仍然显示

    window.set_always_on_top(True)  # 重复设置不产生通知
    window.set_always_on_top(False)
    qapp.processEvents()
    assert not window.is_always_on_top
    assert window.isVisible()
    assert changes == [True, False]


def test_always_on_top_from_config(qapp, appearance):
    win = TerminalWindow(WindowSection(always_on_top=True), appearance)
    assert win.is_always_on_top
    win.deleteLater()


def test_close_hides_to_tray_when_enabled(window, qapp):
    hidden, closed = [], []
    window.hidden_to_tray.connect(lambda: hidden.append(1))
    window.closed.connect(lambda: closed.append(1))
    window.close_to_tray = True
    window.show()
    qapp.processEvents()

    assert window.close() is False  # 关闭请求被改为隐藏

    assert not window.isVisible()
    assert window.hidden_by_user is True
    assert hidden == [1] and closed == []


def test_close_really_closes_without_tray(window, qapp):
    closed = []
    window.closed.connect(lambda: closed.append(1))
    window.show()
    qapp.processEvents()

    assert window.close() is True
    assert closed == [1]
    assert window.hidden_by_user is False


def test_force_close_ignores_close_to_tray(window, qapp):
    closed = []
    window.closed.connect(lambda: closed.append(1))
    window.close_to_tray = True
    window.show()
    qapp.processEvents()

    window.force_close()

    assert not window.isVisible()
    assert closed == [1]


def test_paused_indicator_in_title(window):
    window.set_paused_indicator(True)
    assert window.windowTitle() == "Augustine" + PAUSED_SUFFIX
    window.set_paused_indicator(False)
    assert window.windowTitle() == "Augustine"


def test_context_menu_actions(window, qapp, wait_until):
    requests = []
    window.pause_requested.connect(requests.append)
    window.show()
    window.display.append_text("可以复制的文字")
    qapp.processEvents()

    menu = window.build_context_menu()
    actions = {action.text(): action for action in menu.actions() if action.text()}
    assert list(actions) == ["复制", "全选", "窗口置顶", "暂停"]
    assert not actions["复制"].isEnabled()  # 没有选中文字

    actions["全选"].trigger()
    menu = window.build_context_menu()
    actions = {action.text(): action for action in menu.actions() if action.text()}
    assert actions["复制"].isEnabled()
    actions["复制"].trigger()
    assert qapp.clipboard().text() == "可以复制的文字"

    actions["窗口置顶"].trigger()
    assert wait_until(lambda: window.is_always_on_top)
    assert window.user_pin_choice is not None and window.user_pin_choice[0] is True  # 右键菜单里改的算用户的

    actions["暂停"].trigger()
    assert requests == [True]


# ---- 窗口控制器 ----


@pytest.fixture
def controller(window):
    return TerminalWindowController(window)


def test_controller_show_and_hide(controller, window, qapp):
    controller.show()
    qapp.processEvents()
    assert controller.state().visible is True

    controller.hide()
    qapp.processEvents()
    assert controller.state().visible is False


def test_controller_minimize_and_restore(controller, window, qapp):
    controller.show()
    qapp.processEvents()

    controller.minimize()
    qapp.processEvents()
    assert controller.state().minimized is True

    controller.restore()
    qapp.processEvents()
    state = controller.state()
    assert state.minimized is False and state.visible is True


def test_controller_show_restores_minimized_window(controller, qapp):
    controller.show()
    controller.minimize()
    qapp.processEvents()

    controller.show()
    qapp.processEvents()

    assert controller.state().minimized is False


def test_controller_show_clears_hidden_by_user(controller, window, qapp):
    window.close_to_tray = True
    controller.show()
    qapp.processEvents()
    window.close()
    assert controller.state().hidden_by_user is True
    assert controller.state().visible is False

    controller.show()  # 用户从托盘重新打开
    qapp.processEvents()

    state = controller.state()
    assert state.visible is True and state.hidden_by_user is False


def test_controller_state_reports_real_geometry(controller, window, qapp):
    controller.show()
    window.resize(480, 320)
    window.move(120, 90)
    qapp.processEvents()

    state = controller.state()

    assert (state.width, state.height) == (480, 320)
    # x、y 是整个窗口（含标题栏）左上角的位置，与 move() 使用同一个坐标
    assert (state.x, state.y) == (window.frameGeometry().x(), window.frameGeometry().y())
    assert (state.x, state.y) == (window.pos().x(), window.pos().y())
    assert state.frame_width >= state.width and state.frame_height >= state.height
    assert state.opacity == 1.0 and state.maximized is False
    assert state.always_on_top is False


def test_controller_always_on_top(controller, qapp):
    controller.show()
    controller.set_always_on_top(True)
    qapp.processEvents()
    assert controller.state().always_on_top is True
    assert controller.state().visible is True


# ---- 显示区：清空、字号、颜色（Phase 2） ----


def test_display_clear_all(display):
    display.append_text("角色文字", CHARACTER)
    display.append_entry("> 用户", USER)

    display.clear_all()

    assert display.plain_text() == ""
    display.append_text("新的开始", CHARACTER)
    assert display.plain_text() == "新的开始"  # 清空后不会多出空行


def test_display_font_size_only_affects_later_character_text(display):
    display.append_text("小", CHARACTER)
    display.set_character_font_size(28)
    display.append_text("大", CHARACTER)
    display.append_entry("> 用户", USER)

    def size_at(position: int) -> float:
        cursor = QTextCursor(display.document())
        cursor.setPosition(position)
        return cursor.charFormat().fontPointSize()

    text = display.plain_text()
    assert size_at(text.index("小") + 1) in (0.0, 11.0)
    assert size_at(text.index("大") + 1) == 28.0
    assert size_at(text.index("用户") + 1) in (0.0, 11.0)
    assert display.character_font_size == 28


def test_display_color_only_affects_later_character_text(display):
    display.append_text("旧", CHARACTER)
    display.set_character_color("#FF8800")
    display.append_text("新", CHARACTER)

    def color_at(position: int) -> QColor:
        cursor = QTextCursor(display.document())
        cursor.setPosition(position)
        return cursor.charFormat().foreground().color()

    assert color_at(1) == QColor("#b8e6bd")
    assert color_at(2) == QColor("#ff8800")
    assert display.character_color == "#ff8800"


# ---- 窗口控制器：大小、位置、透明度（Phase 2） ----


def test_controller_resize_and_move(controller, qapp):
    controller.show()
    controller.resize(500, 320)
    controller.move(40, 60)
    qapp.processEvents()

    state = controller.state()
    assert (state.width, state.height) == (500, 320)
    assert (state.x, state.y) == (40, 60)


def test_controller_resize_leaves_maximized_state(controller, window, qapp):
    controller.show()
    window.showMaximized()
    qapp.processEvents()
    assert controller.state().maximized is True

    controller.resize(400, 300)
    qapp.processEvents()

    state = controller.state()
    assert state.maximized is False and (state.width, state.height) == (400, 300)


def test_controller_opacity_never_rounds_below_request(controller, window):
    for requested in (0.3, 0.31, 0.5, 0.77, 1.0):
        controller.set_opacity(requested)
        assert window.windowOpacity() >= requested - 1e-9
        assert controller.state().opacity == pytest.approx(requested, abs=0.005)


def test_controller_minimum_size_and_work_area(controller, window):
    assert controller.minimum_size() == (240, 140)
    area = controller.work_area()
    assert area.width > 0 and area.height > 0
    assert controller.work_area(10, 10) == area
    assert controller.work_area(10**6, 10**6) == area  # 不在任何屏幕上：回到窗口所在的屏幕


def test_controller_show_passive_shows_without_changing_minimized(controller, window, qapp):
    window.close_to_tray = True
    controller.show()
    window.close()
    qapp.processEvents()
    assert controller.state().hidden_by_user is True

    controller.show_passive()

    state = controller.state()
    assert state.visible is True and state.hidden_by_user is False
    assert window.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is False  # 只在显示的那一刻生效


def test_controller_restore_passive(controller, qapp):
    controller.show()
    controller.minimize()
    qapp.processEvents()
    assert controller.state().minimized is True

    controller.restore_passive()
    qapp.processEvents()

    assert controller.state().minimized is False and controller.state().visible is True
    controller.restore_passive()  # 没有最小化时什么都不做
    assert controller.state().minimized is False


# ---- 隔了一段时间的文字之间空一行 ----


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_text_after_a_pause_starts_after_a_blank_line(qapp, appearance):
    display = TerminalDisplay(appearance.model_copy(update={"blank_line_after_seconds": 60}))
    clock = _Clock()
    display.clock = clock

    display.append_entry("[测试] 第一段", CHARACTER)
    clock.now += 5
    display.append_entry("> [测试] 用户马上回复", USER)
    clock.now += 5
    display.begin_entry()
    display.append_text("[测试] 角色马上回答", CHARACTER)
    assert display.plain_text() == "[测试] 第一段\n> [测试] 用户马上回复\n[测试] 角色马上回答"

    clock.now += 3600  # 一小时后角色自己说了一句
    display.begin_entry()
    display.append_text("[测试] 隔了很久的一句", CHARACTER)
    assert display.plain_text().endswith("[测试] 角色马上回答\n\n[测试] 隔了很久的一句")

    clock.now += 120  # 用户隔了两分钟才回：也空一行，并且不会空两行
    display.append_entry("> [测试] 用户", USER)
    assert display.plain_text().endswith("[测试] 隔了很久的一句\n\n> [测试] 用户")
    # 紧接着的回答只换行；重复调用也不会多出空行
    display.begin_entry()
    display.begin_entry()
    display.append_text("[测试] 回答", CHARACTER)
    assert display.plain_text().endswith("\n\n> [测试] 用户\n[测试] 回答")
    display.deleteLater()


def test_blank_line_can_be_turned_off(qapp, appearance):
    display = TerminalDisplay(appearance.model_copy(update={"blank_line_after_seconds": 0}))
    clock = _Clock()
    display.clock = clock
    display.append_entry("[测试] 一", CHARACTER)
    clock.now += 99999
    display.append_entry("[测试] 二", CHARACTER)
    assert display.plain_text() == "[测试] 一\n[测试] 二"
    display.deleteLater()
