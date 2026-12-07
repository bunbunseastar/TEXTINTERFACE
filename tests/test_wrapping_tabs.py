"""「设置」窗口的标签：一行放不下就自动分成几行，窗口多窄都能看到全部标签（1.15.1）。"""
from __future__ import annotations

from PySide6.QtWidgets import QLabel

from ati.dev.settings_window import SettingsWindow
from ati.dev.wrapping_tabs import WrappingTabs
from test_app_smoke import make_settings
from test_memory_app import make_app  # noqa: F401 - 夹具

TITLES = ["模型配置", "自主活动", "人设", "提示词", "记忆", "聊天记录", "她的变化", "上网", "她在学什么", "她的情绪",
          "运动感知", "她想要的", "电脑", "能力", "运行状态", "对话长度", "启动与退出"]


def all_tabs_visible(tabs: WrappingTabs) -> bool:
    """每个标签按钮都完整地在标签那一块里面，互相不重叠。"""
    row = tabs.tab_row_widget().rect()
    boxes = [tabs.tab_button(index).geometry() for index in range(tabs.count())]
    inside = all(row.contains(box) and tabs.tab_button(index).isVisible() for index, box in enumerate(boxes))
    apart = all(not a.intersects(b) for number, a in enumerate(boxes) for b in boxes[number + 1:])
    return inside and apart


def make_window(qapp) -> SettingsWindow:
    window = SettingsWindow("ATI")
    for title in TITLES:
        window.add_page(title, QLabel(title))
    window.show()
    qapp.processEvents()
    return window


def test_tabs_wrap_into_rows_so_every_tab_is_visible(qapp):
    # 单独的一个标签栏（「设置」窗口会被放回屏幕里，测试用的假屏幕不够宽，试不了「一行放得下」）
    window = WrappingTabs()
    for title in TITLES:
        window.addTab(QLabel(title), title)
    window.show()
    qapp.processEvents()
    try:
        tabs = window
        rows_by_width = {}
        for width in (2400, 680, 420, 260):
            window.resize(width, 700)
            qapp.processEvents()
            qapp.processEvents()
            assert all_tabs_visible(tabs), width
            rows_by_width[width] = tabs.tab_rows()
            # 标签那一块的高度刚好放下这几行，下面那一页紧跟在后面
            assert tabs.tab_row_widget().height() == tabs.tab_row_widget().flow.heightForWidth(tabs.tab_row_widget().width())
            assert tabs.currentWidget().geometry().top() >= 0 and tabs.currentWidget().isVisible()
        assert rows_by_width[2400] == 1
        assert rows_by_width[2400] < rows_by_width[680] < rows_by_width[420] < rows_by_width[260]
    finally:
        window.close()
        window.deleteLater()


def test_clicking_a_tab_shows_its_page(qapp):
    window = make_window(qapp)
    try:
        tabs = window.tabs
        changed = []
        tabs.currentChanged.connect(changed.append)
        assert tabs.currentIndex() == 0 and tabs.tab_button(0).isChecked()
        tabs.tab_button(5).click()
        assert tabs.currentIndex() == 5 and changed == [5]
        assert window.current_page().text() == "聊天记录"
        assert [tabs.tab_button(index).isChecked() for index in range(tabs.count())].count(True) == 1
        tabs.tab_button(5).click()  # 再点一次已经选中的：还是选中，不会变成一个都没选
        assert tabs.tab_button(5).isChecked() and tabs.currentIndex() == 5 and changed == [5]
    finally:
        window.force_close()
        window.deleteLater()


def test_inserting_and_removing_tabs_keeps_the_current_page(qapp):
    window = make_window(qapp)
    try:
        tabs = window.tabs
        window.show_page(window.pages()[3])
        current = tabs.currentWidget()
        assert window.add_page("动作测试", QLabel("动作测试"), index=0) == 0
        assert window.page_titles() == ["动作测试", *TITLES]
        assert tabs.currentWidget() is current and tabs.currentIndex() == 4 and tabs.tab_button(4).isChecked()
        tabs.removeTab(0)
        assert window.page_titles() == TITLES and tabs.currentWidget() is current and tabs.tab_button(3).isChecked()
        tabs.setTabText(3, "提示词（改过）")
        assert tabs.tabText(3) == "提示词（改过）"
        qapp.processEvents()
        assert all_tabs_visible(tabs)
    finally:
        window.force_close()
        window.deleteLater()


def test_the_real_settings_window_shows_every_tab_when_narrow(make_app, tmp_path, qapp):  # noqa: F811
    app = make_app(make_settings(tmp_path))
    app.open_settings()
    window = app.settings_window
    window.resize(400, 600)
    qapp.processEvents()
    qapp.processEvents()
    assert window.tabs.count() >= 17 and window.tabs.tab_rows() > 1
    assert all_tabs_visible(window.tabs)
