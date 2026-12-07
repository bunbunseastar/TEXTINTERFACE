"""「设置」窗口：用户管理程序的地方（模型、自主活动、提示词、记忆、能力、运行状态、启动与退出）。

它和角色窗口是分开的：角色窗口只是一个干净的文字终端，所有管理功能都在这里。
「动作测试」页只在开发者模式（命令行参数 --dev-panel）里加进来。
关闭这个窗口只是把它藏起来，不影响角色窗口，也不退出程序。

最上面的标签一行放不下时自动分成几行（1.15.1），不用点箭头翻。
每一页都放在能上下滚动的区域里：内容多的页（比如「记忆」）不会把窗口撑得比屏幕还高。
窗口每次显示、改变大小时都放回屏幕里，标题栏（最小化、关闭按钮）不会跑到屏幕外面。
"""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import QFrame, QScrollArea, QStyle, QVBoxLayout, QWidget

from ati.dev.text_viewer import keep_on_screen
from ati.dev.wrapping_tabs import WrappingTabs

SETTINGS_TITLE = "设置"


class SettingsWindow(QWidget):
    def __init__(self, app_name: str = "", icon: QIcon | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"{app_name} · {SETTINGS_TITLE}" if app_name else SETTINGS_TITLE)
        if icon is not None:
            self.setWindowIcon(icon)
        self.resize(680, 740)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        # 标签一行放不下就自动排到下一行，窗口多窄都能看到全部标签（1.15.1；以前是出两个小箭头）
        self.tabs = WrappingTabs()
        outer.addWidget(self.tabs, 1)
        #: 最下面的一行（界面颜色，1.16.1）。没有的时候是 None
        self.footer: QWidget | None = None
        #: 每一页外面包的滚动区域 → 这一页
        self._pages: dict[QScrollArea, QWidget] = {}
        self._placing = False

    def add_page(self, title: str, page: QWidget, index: int | None = None) -> int:
        """增加一页（放进能上下滚动的区域里），返回它的序号。index 为空时加在最后。"""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        self._pages[scroll] = page
        if index is None:
            return self.tabs.addTab(scroll, title)
        return self.tabs.insertTab(index, scroll, title)

    def _wrapper(self, page: QWidget | None) -> QScrollArea | None:
        for scroll, inner in self._pages.items():
            if inner is page:
                return scroll
        return None

    def has_page(self, page: QWidget | None) -> bool:
        wrapper = self._wrapper(page)
        return wrapper is not None and self.tabs.indexOf(wrapper) >= 0

    def set_footer(self, widget: QWidget) -> None:
        """在所有页的下面放一行（不跟着页面滚动）。"""
        if self.footer is not None:
            self.layout().removeWidget(self.footer)
            self.footer.deleteLater()
        self.footer = widget
        self.layout().addWidget(widget)

    def current_page(self) -> QWidget | None:
        """现在显示的是哪一页。"""
        return self._pages.get(self.tabs.currentWidget())

    def pages(self) -> list[QWidget]:
        return [self._pages[self.tabs.widget(index)] for index in range(self.tabs.count())]

    def page_titles(self) -> list[str]:
        return [self.tabs.tabText(index) for index in range(self.tabs.count())]

    def show_page(self, page: QWidget) -> None:
        """切换到某一页，并把窗口带到前面。"""
        wrapper = self._wrapper(page)
        if wrapper is not None:
            self.tabs.setCurrentWidget(wrapper)
        self.bring_to_front()

    def bring_to_front(self) -> None:
        if not self.isVisible():
            self._place_beside_screen_edge()
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        keep_on_screen(self)
        self.raise_()
        self.activateWindow()

    def force_close(self) -> None:
        """程序退出时调用：停掉各页的定时刷新，关闭窗口。"""
        for page in self.pages():
            stop = getattr(page, "stop", None)
            if callable(stop):
                stop()
        self.close()

    def _place_beside_screen_edge(self) -> None:
        """第一次显示时放到屏幕右侧，尽量不挡住角色窗口。"""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        # 宽度够放下最宽的那一页（以前窗口在切到「提示词」「记忆」页时被撑宽，右边的关闭按钮跑到屏幕外面）
        width = min(max(self.width(), self._widest_page()), area.width() - 40)
        height = min(self.height(), area.height() - 80)
        self.resize(max(400, width), max(400, height))
        self.move(area.right() - self.width() - 40, area.top() + 40)
        keep_on_screen(self)

    def _widest_page(self) -> int:
        """放下最宽的一页（不用左右滚动）需要窗口多宽。"""
        widest = max((max(page.minimumSizeHint().width(), page.minimumWidth()) for page in self.pages()), default=0)
        scrollbar = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        margins = self.layout().contentsMargins()
        # 页边距、标签页的边框（两边各几个像素）、竖着的滚动条
        return widest + margins.left() + margins.right() + 8 + scrollbar

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        super().showEvent(event)
        self._place_later()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_later()

    def _place_later(self) -> None:
        """等这次显示、改变大小处理完了，再把窗口放回屏幕里（不在 Qt 处理事件的中途移动窗口）。"""
        if self._placing or not self.isVisible() or self.isMaximized() or self.isFullScreen():
            return
        self._placing = True

        def place() -> None:
            self._placing = False
            if self.isVisible() and not self.isMaximized() and not self.isFullScreen():
                keep_on_screen(self)

        QTimer.singleShot(0, place)
