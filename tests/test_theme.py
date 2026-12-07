"""界面颜色（1.16.1）：「设置」、菜单这些窗口可以选深色或亮色（白底橙色）。她自己的窗口不变。"""
from __future__ import annotations

import json

import pytest
from PySide6.QtGui import QColor, QPalette

from test_app_smoke import make_app, make_settings  # noqa: F401

from ati.app import configure_qt_application
from ati.dev.emotion_page import EmotionCurve
from ati.dev.theme import DARK, LIGHT, ORANGE, THEME_NAMES, ThemePicker, apply_theme
from ati.settings.manager import InterfaceSection


@pytest.fixture
def plain_look(qapp):
    """测试完把程序的颜色放回没选过的样子，不影响别的测试。"""
    yield qapp
    qapp.setPalette(QPalette())
    hints = qapp.styleHints()
    if hasattr(hints, "unsetColorScheme"):
        hints.unsetColorScheme()


def accent(qapp) -> str:
    return qapp.palette().color(QPalette.ColorRole.Highlight).name()


def test_light_is_white_with_orange_and_dark_leaves_the_system_colours(plain_look):
    qapp = plain_look
    before = accent(qapp)
    assert before != ORANGE  # 测试环境里系统的强调色不是这个橙色，下面才看得出区别
    apply_theme(qapp, LIGHT)
    assert accent(qapp) == ORANGE
    assert qapp.palette().color(QPalette.ColorRole.Accent).name() == ORANGE
    assert qapp.palette().color(QPalette.ColorRole.HighlightedText).name() == "#ffffff"
    apply_theme(qapp, DARK)
    assert accent(qapp) == before  # 深色不动强调色，和以前一样
    # 明暗本身（白底还是黑底）是 Qt 按系统换的，测试用的不显示窗口的环境里换不了：
    # 那一半是在真实的 Windows 界面上把每一页画出来看的（见 DEVELOPMENT_LOG 1.16.1）


def test_default_is_dark_and_only_two_choices():
    assert InterfaceSection().theme == DARK and set(THEME_NAMES) == {DARK, LIGHT}
    with pytest.raises(ValueError):
        InterfaceSection(theme="pink")


def test_choosing_in_the_settings_window_applies_and_is_remembered(make_app, tmp_path, plain_look):
    qapp = plain_look
    app = make_app(make_settings(tmp_path))
    app.open_settings()
    picker = app.settings_window.footer
    assert isinstance(picker, ThemePicker) and picker.box.currentData() == DARK
    her_window_before = app.body.window.palette().color(QPalette.ColorRole.Base).name()
    display_style = app.body.window.display.styleSheet()

    picker.box.setCurrentIndex(picker.box.findData(LIGHT))
    assert app.interface_settings.theme == LIGHT and accent(qapp) == ORANGE
    saved = json.loads((app.settings.data_dir / "interface.json").read_text(encoding="utf-8"))
    assert saved["settings"] == {"theme": "light"}
    # 她的窗口自己的颜色没有动
    assert app.body.window.display.styleSheet() == display_style
    assert app.body.window.palette().color(QPalette.ColorRole.Base).name() == her_window_before

    # 下次启动：按保存的来
    apply_theme(qapp, DARK)
    configure_qt_application(qapp, app.settings)
    assert accent(qapp) == ORANGE

    picker.box.setCurrentIndex(picker.box.findData(DARK))
    assert app.interface_settings.theme == DARK and accent(qapp) != ORANGE
    saved = json.loads((app.settings.data_dir / "interface.json").read_text(encoding="utf-8"))
    assert saved["settings"] == {}


def test_widgets_with_style_sheets_pick_up_the_new_colours(make_app, tmp_path, plain_look):
    qapp = plain_look
    app = make_app(make_settings(tmp_path))
    app.open_settings()
    tabs = app.settings_window.tabs
    tabs.setCurrentIndex(1)
    apply_theme(qapp, LIGHT)
    qapp.processEvents()
    chosen = tabs.tab_button(1)
    assert chosen.palette().color(QPalette.ColorRole.Highlight).name() == ORANGE
    assert tabs.tab_row_widget().styleSheet()  # 样式表还在（重新取了一次颜色，不是被清掉了）


def test_the_mood_chart_follows_light_and_dark(qapp):
    def corner(window_colour: str) -> str:
        chart = EmotionCurve()
        palette = chart.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(window_colour))
        chart.setPalette(palette)
        chart.resize(300, 200)
        return chart.grab().toImage().pixelColor(1, 1).name()

    assert corner("#f3f3f3") == "#ffffff"
    assert corner("#1e1e1e") == "#1e1e1e"
