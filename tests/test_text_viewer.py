"""「设置」窗口不超出屏幕；有文字记录的地方能在弹窗里看全文。

用户反馈：设置窗口的标题栏有时跑到屏幕外面，点不到最小化、关闭；记忆点不开看具体内容；看日记的地方太小。
"""
from __future__ import annotations

from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QScrollArea, QWidget

from ati.dev.memory_page import MemoryPage
from ati.dev.settings_window import SettingsWindow
from ati.dev.text_viewer import VIEW_BUTTON_TEXT, TextViewer, keep_on_screen, open_viewer, view_button
from ati.memory.database import MemoryDatabase
from ati.memory.store import MemoryStore


def screen_area() -> QRect:
    return QGuiApplication.primaryScreen().availableGeometry()


def inside(window: QWidget, area: QRect) -> bool:
    frame = window.frameGeometry()
    return (
        frame.top() >= area.top() and frame.left() >= area.left()
        and frame.bottom() <= area.bottom() and frame.right() <= area.right()
    )


def viewers(parent: QWidget) -> list[TextViewer]:
    return [child for child in parent.findChildren(TextViewer) if child.isVisible()]


def test_keep_on_screen_brings_the_title_bar_back(qapp):
    area = screen_area()
    window = QWidget()
    window.resize(area.width() + 400, area.height() + 400)
    window.move(area.left() - 300, area.top() - 250)
    window.show()
    keep_on_screen(window)
    assert inside(window, area)
    window.close()


def test_settings_window_never_taller_than_the_screen(qapp):
    """内容很多的页不会把窗口撑大：每一页都放在能上下滚动的区域里。"""
    area = screen_area()
    window = SettingsWindow("ATI")
    tall = QWidget()
    tall.setMinimumHeight(area.height() * 3)
    small = QWidget()
    window.add_page("很长的一页", tall)
    window.add_page("短的一页", small)
    assert isinstance(window.tabs.widget(0), QScrollArea)
    assert window.has_page(tall) and window.pages() == [tall, small]

    window.show_page(tall)
    for _ in range(3):
        qapp.processEvents()
    assert window.current_page() is tall
    assert inside(window, area)

    # 被挪到屏幕上面去了（比如屏幕分辨率变了）：再拿出来时放回屏幕里
    window.hide()
    window.move(area.left(), area.top() - 500)
    window.show_page(small)
    for _ in range(3):
        qapp.processEvents()
    assert window.current_page() is small and inside(window, area)
    window.force_close()


def test_settings_window_is_wide_enough_for_the_widest_page(qapp):
    """以前：窗口 680 宽，切到「提示词」页（最少 794 宽）时被撑宽，右边超出屏幕，关闭按钮点不到。"""
    area = screen_area()
    window = SettingsWindow("ATI")
    wide = QWidget()
    wide.setMinimumWidth(min(700, area.width() - 100))
    window.add_page("窄的", QWidget())
    window.add_page("宽的", wide)
    window.bring_to_front()
    for _ in range(3):
        qapp.processEvents()
    assert window.width() >= wide.minimumWidth() and inside(window, area)
    window.show_page(wide)
    qapp.processEvents()
    viewport = window.tabs.widget(1).viewport()
    assert viewport.width() >= wide.minimumWidth()  # 不用左右滚动
    window.force_close()


def test_text_viewer_shows_and_copies_everything(qapp):
    parent = QWidget()
    long_text = "\n".join(f"第 {n} 行：她写的很长的一段话" for n in range(400))
    viewer = open_viewer(parent, "看全文", long_text)
    qapp.processEvents()
    assert viewer.isVisible() and not viewer.isModal()
    assert viewer.text.isReadOnly() and viewer.text.toPlainText() == long_text
    assert inside(viewer, screen_area())
    viewer.copy_all()
    assert QApplication.clipboard().text() == long_text
    viewer.close()


def test_several_viewers_do_not_pile_up(qapp):
    """同时开好几个弹窗时依次错开，不会完全叠在一起（真实桌面上发现过）。"""
    parent = QWidget()
    parent.resize(500, 400)
    parent.show()
    first = open_viewer(parent, "一", "第一个")
    second = open_viewer(parent, "二", "第二个")
    qapp.processEvents()
    assert first.pos() != second.pos()
    area = screen_area()
    assert inside(first, area) and inside(second, area)
    for window in (first, second, parent):
        window.close()


def test_view_button_opens_what_is_in_the_box(qapp):
    parent = QWidget()
    box = QPlainTextEdit()
    box.setReadOnly(True)
    box.setPlainText("12:00 她醒了\n12:01 她打了字")
    button = view_button(parent, box, "最近的活动")
    assert button.text() == VIEW_BUTTON_TEXT
    button.click()
    [viewer] = viewers(parent)
    assert viewer.windowTitle() == "最近的活动" and viewer.text.toPlainText() == box.toPlainText()
    viewer.close()


def test_memory_page_opens_memories_tasks_and_diary(qapp, tmp_path):
    database = MemoryDatabase(tmp_path)
    store = MemoryStore(database)
    store.start_session("test")
    event = store.record_event("user_message")
    long_content = "[测试] 阿禾说她 12 月 9 日要去拔智齿，" + "特别怕疼，" * 60
    first = store.add_memory(
        category="episodic", kind="user_stated", content=long_content, source_event_id=event, origin="extraction",
        emotion="fear", emotion_intensity=0.6, gist="[测试] 阿禾 12 月 9 日拔智齿",
    ).memory_id
    second = store.add_memory(
        category="semantic", kind="user_stated", content="[测试] 阿禾怕疼", source_event_id=event, origin="extraction",
    ).memory_id
    store.add_link(first, second, "same_event")
    store.add_task("[测试] 陪阿禾拔智齿", source_event_id=event, origin="extraction", due_at=store._clock() + 86400)
    diary_text = "[测试] 今天的日记。" + "写了很多。" * 200
    store.add_diary("day", diary_text, period_start=store._clock() - 60, period_end=store._clock(), title="[测试] 题目")
    page = MemoryPage(store, database, None, restore=lambda path: "")
    try:
        # 没选中时，「查看…」按钮是灰的，也打不开
        assert not page.view_button.isEnabled() and page.view_selected_memory() is None

        # 记忆：全文、大意、情绪、强度、和别的记忆的关系
        row = next(r for r in range(page.memory_table.rowCount()) if page.memory_table.item(r, 0).text() == str(first))
        page.memory_table.selectRow(row)
        assert page.view_button.isEnabled()
        viewer = page.view_selected_memory()
        text = viewer.text.toPlainText()
        assert long_content in text and "大意：[测试] 阿禾 12 月 9 日拔智齿" in text
        assert "情绪：害怕 0.6" in text and "强度：1.00" in text
        assert f"同一件事：#{second} [测试] 阿禾怕疼" in text
        assert viewer.windowTitle() == f"记忆 #{first}"
        viewer.close()

        # 双击也能打开
        page.memory_table.itemDoubleClicked.emit(page.memory_table.item(row, 1))
        assert any(long_content in v.text.toPlainText() for v in viewers(page))

        # 事项：内容和日子
        page.task_table.selectRow(0)
        viewer = page.view_selected_task()
        assert "[测试] 陪阿禾拔智齿" in viewer.text.toPlainText() and "定在哪天：" in viewer.text.toPlainText()

        # 日记：全文
        page.diary_list.setCurrentRow(0)
        assert page.diary_view_button.isEnabled()
        page.diary_view_button.click()
        assert any(diary_text in v.text.toPlainText() and "「[测试] 题目」" in v.text.toPlainText() for v in viewers(page))
        page.diary_list.itemDoubleClicked.emit(page.diary_list.item(0))
        assert sum(diary_text in v.text.toPlainText() for v in viewers(page)) == 2
    finally:
        for viewer in viewers(page):
            viewer.close()
        page.close()
        database.close()
