"""打开「设置」要快、不闪窗口（1.32.0）。

原来打开设置慢，是因为一打开就搭好全部十九页；
闪是因为几个控件还没放进页面就先 setVisible(True)，Windows 给它们各弹了一个小窗口。
这里不量时间（测试机器快慢不一样），只管「没用到的不做、同样的不做两遍」。
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QLabel, QWidget

from ati.core import protocol
from ati.dev.chat_page import ChatHistoryPage
from ati.dev.settings_window import SettingsWindow
from ati.memory.store import MemoryStore
from test_app_smoke import make_settings
from test_chat_history import at, make_store, say
from test_companion import WITH_MEMORY, make_main, two_settings  # noqa: F401 - pytest 的 fixture
from test_memory_app import make_app  # noqa: F401 - 测试工具


class ShownWindows(QObject):
    """记下显示出来的每一个独立窗口。"""

    def __init__(self, qapp) -> None:
        super().__init__()
        self.names: list[str] = []
        self._qapp = qapp
        qapp.installEventFilter(self)

    def eventFilter(self, target, event) -> bool:  # noqa: N802 - Qt 的名字
        if event.type() == QEvent.Type.Show and isinstance(target, QWidget) and target.isWindow():
            self.names.append(type(target).__name__)
        return False

    def stop(self) -> list[str]:
        self._qapp.removeEventFilter(self)
        return self.names


def built(app) -> set[str]:
    """已经搭好的页（只看，不会为了看而去搭）。"""
    return {name for name, page in app.__dict__["_settings_pages"].items() if page is not None}


def test_no_page_flashes_a_window_of_its_own(make_main, two_settings, qapp, wait_until):  # noqa: F811
    """两个角色都在的时候把每一页都搭一遍：显示出来的窗口只有「设置」自己。"""
    main = make_main(two_settings(permissions=WITH_MEMORY))
    main.companions.call("beta")
    assert wait_until(lambda: main.companions.companion is not None, 5000)
    watch = ShownWindows(qapp)
    try:
        main.open_settings()
        tabs = main.settings_window.tabs
        for index in range(tabs.count()):
            tabs.setCurrentIndex(index)
            qapp.processEvents()
        assert main.persona_page.housemate_box is not None and main.persona_page.housemate_box.isVisibleTo(main.persona_page)
    finally:
        names = watch.stop()
    assert names == ["SettingsWindow"]


def test_only_the_page_being_looked_at_is_built(make_app, tmp_path, qapp):  # noqa: F811
    app = make_app(make_settings(tmp_path))
    assert app.autonomy_page is None and app.model_page is None  # 没打开过「设置」
    app.open_settings()
    window = app.settings_window
    assert built(app) == {"model_page"}
    assert app.model_page is window.current_page() and window.isVisible()
    title = window.page_titles().index("自主活动")
    window.tabs.setCurrentIndex(title)
    assert built(app) == {"model_page", "autonomy_page"}
    page = app.autonomy_page
    assert page.isVisible() and window.current_page() is page
    assert app.autonomy_page is page and len(built(app)) == 2  # 不会再搭第二个
    # 程序自己要用某一页时也会搭，不用先点过去
    assert app.status_page is not None and window.has_page(app.status_page)


def test_a_page_that_cannot_be_built_says_so_and_can_be_tried_again(qapp):
    window = SettingsWindow("[测试]")
    tries = []

    def make() -> QWidget:
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("[测试] 搭不出来")
        return QLabel("[测试] 好了")

    try:
        window.add_page("好的", QLabel("[测试] 好的"))
        scroll = window.add_lazy_page("坏的", make)
        window.bring_to_front()
        assert tries == []
        window.tabs.setCurrentIndex(1)
        assert "打不开" in scroll.widget().text() and "RuntimeError" in scroll.widget().text()
        window.tabs.setCurrentIndex(0)
        window.tabs.setCurrentIndex(1)
        assert scroll.widget().text() == "[测试] 好了" and len(tries) == 2
    finally:
        window.force_close()


def test_the_window_is_prepared_in_advance_but_stays_hidden(make_app, tmp_path, qapp, wait_until, monkeypatch):  # noqa: F811
    monkeypatch.setattr("ati.app.PREPARE_SETTINGS_MS", 0)
    app = make_app(make_settings(tmp_path))
    watch = ShownWindows(qapp)
    app.prepare_settings_soon()
    assert wait_until(lambda: built(app) == {"model_page"}, 5000)
    wait_until(lambda: False, 200)
    assert watch.stop() == [] and not app.settings_window.isVisible()
    prepared = app.settings_window
    app.open_settings()
    assert app.settings_window is prepared and prepared.isVisible()


def test_preparing_after_shutdown_does_nothing(make_app, tmp_path):  # noqa: F811
    app = make_app(make_settings(tmp_path))
    app.shutdown()
    app._prepare_settings()  # noqa: SLF001
    assert app.settings_window is None


def test_the_chat_page_reads_a_day_once(qapp, tmp_path, monkeypatch):
    database, store = make_store(tmp_path)
    reads = []
    real = MemoryStore.chat_on
    monkeypatch.setattr(MemoryStore, "chat_on", lambda self, day, **kw: reads.append(day) or real(self, day, **kw))
    page = ChatHistoryPage(store)
    try:
        page.show()
        assert reads == ["2026-12-05"]  # 以前是三遍：选中变了一遍、接着一遍、显示出来又一遍
        page.hide()
        page.show()
        assert len(reads) == 2  # 再切过来要读最新的
        page.day_list.setCurrentRow(1)
        assert reads[-1] == "2026-12-03" and len(reads) == 3
    finally:
        page.close()
        database.close()


def test_a_day_is_from_midnight_to_midnight(tmp_path):
    """按时间范围查和按日期查是一样的：0 点整算当天，24 点整算下一天。"""
    database, store = make_store(tmp_path)
    try:
        midnight = at(4, 0)
        say(store, midnight, "user", "[测试] 零点整")
        say(store, midnight - 0.001, "user", "[测试] 差一点零点")
        assert [row["text"] for row in store.messages_on("2026-12-04")] == ["[测试] 零点整"]
        assert store.messages_on("2026-12-03")[-1]["text"] == "[测试] 差一点零点"
        for day, count in store.message_days():
            assert len(store.messages_on(day)) == len(store.chat_on(day)) == count
        assert store.messages_on("不是日子") == []
    finally:
        database.close()


def test_links_of_many_memories_are_the_same_as_one_by_one(tmp_path):
    database, store = make_store(tmp_path)
    try:
        event = store.record_event("user_message", at=at(5, 3))
        ids = [store.add_memory(content=f"[测试] {word * 4}", category="episodic", kind="observed",
                                source_event_id=event, origin="extraction").memory_id
               for n, word in enumerate(("红薯", "拔牙", "下雨", "钢琴"))]
        store.add_link(ids[0], ids[1], "cause")
        store.add_link(ids[2], ids[0], "same_topic")
        many = store.links_by_memory(ids)
        for memory_id in ids:
            key = lambda link: (link["other"], link["relation"], link["direction"])  # noqa: E731
            assert sorted(many.get(memory_id, []), key=key) == sorted(store.links_of(memory_id), key=key)
        assert ids[3] not in many
    finally:
        database.close()


def test_the_action_list_is_worked_out_once(make_app, tmp_path, monkeypatch):  # noqa: F811
    app = make_app(make_settings(tmp_path))
    enabled = [spec.name for spec in app.registry]
    protocol._describe_params.cache_clear()  # noqa: SLF001
    first = protocol.describe_actions(app.registry, enabled)
    misses = protocol._describe_params.cache_info().misses  # noqa: SLF001
    assert protocol.describe_actions(app.registry, enabled) == first
    assert protocol._describe_params.cache_info().misses == misses  # noqa: SLF001
    assert "type_text" in first and "必填" in first


@pytest.mark.parametrize("page_name", ["screen_page", "motion_page", "context_page"])
def test_hidden_pages_do_not_keep_refreshing(make_app, tmp_path, qapp, page_name):  # noqa: F811
    app = make_app(make_settings(tmp_path))
    app.open_settings()
    page = getattr(app, page_name)
    assert not page._timer.isActive()  # noqa: SLF001 - 搭好了但没切过去
    app.settings_window.show_page(page)
    assert page._timer.isActive()  # noqa: SLF001
    app.settings_window.hide()
    assert not page._timer.isActive()  # noqa: SLF001


def test_a_hidden_page_is_up_to_date_when_it_comes_back(make_app, tmp_path, qapp):  # noqa: F811
    """藏着时不重填，切回来那一下要补上：不能让用户看到旧的。"""
    app = make_app(make_settings(tmp_path))
    app.open_settings()
    window = app.settings_window
    emotion, learning = app.emotion_page, app.learning_page
    rows = emotion.table.rowCount()
    app.emotion.on_user_message("[测试] 你好")
    app.learning_book.add_goal("[测试] 想知道的事", origin="self")
    app.learning.changed.emit()
    assert emotion.table.rowCount() == rows and learning.goals_table.rowCount() == 0
    window.show_page(emotion)
    assert emotion.table.rowCount() == rows + 1
    window.show_page(learning)
    assert learning.goals_table.rowCount() == 1
    app.emotion.on_feeling("好奇", 2, "[测试] 想知道")
    written = len(app.emotion.rows(emotion.selected_day()))
    assert written > rows + 1 == emotion.table.rowCount()
    window.show_page(emotion)
    assert emotion.table.rowCount() == written and "好奇" in emotion.status_label.text()
