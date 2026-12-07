"""会自动换行的标签栏（1.15.1）。

Qt 自带的 QTabWidget 标签多了、窗口窄了只会出两个小箭头，一次看不到所有标签。
这里的标签是一排按钮：一行放不下就排到下一行，窗口多窄都能看到全部标签。
对外的用法照 QTabWidget 里用到的那几样（addTab、insertTab、widget、count、currentIndex……）。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

TAB_STYLE = """
QToolButton {
    padding: 4px 10px;
    border: 1px solid palette(mid);
    border-radius: 3px;
    background: palette(button);
    color: palette(button-text);
}
QToolButton:hover { border-color: palette(highlight); }
QToolButton:checked {
    background: palette(highlight);
    color: palette(highlighted-text);
    border-color: palette(highlight);
}
"""


class FlowLayout(QLayout):
    """从左到右排，一行放不下就换到下一行。高度跟着宽度变。"""

    def __init__(self, parent: QWidget | None = None, spacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._gap = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802 - Qt 的名字
        self._items.append(item)

    def insert_widget(self, index: int, widget: QWidget) -> None:
        self.addChildWidget(widget)
        self._items.insert(max(0, min(index, len(self._items))), QWidgetItem(widget))
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def rows(self, width: int) -> int:
        """这么宽的时候排成几行。"""
        return self._arrange(QRect(0, 0, width, 0), move=False, count_rows=True)

    def _arrange(self, rect: QRect, *, move: bool, count_rows: bool = False) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line_height, rows = area.x(), area.y(), 0, 0
        for item in self._items:
            hint = item.sizeHint()
            if x > area.x() and x + hint.width() > area.right() + 1:
                x, y, line_height = area.x(), y + line_height + self._gap, 0
            if x == area.x():
                rows += 1
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._gap
            line_height = max(line_height, hint.height())
        if count_rows:
            return rows
        return y + line_height - rect.y() + margins.bottom()


class _TabRow(QWidget):
    """放标签按钮的那一块：宽度变了就把自己的高度定成刚好放下所有行。"""

    def __init__(self) -> None:
        super().__init__()
        self.flow = FlowLayout(self)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self.flow.heightForWidth(width)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.fit()

    def fit(self) -> None:
        height = self.flow.heightForWidth(self.width()) if self.flow.count() else 0
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)


class WrappingTabs(QWidget):
    """一排会换行的标签按钮，下面是当前那一页。"""

    #: 换到了第几页
    currentChanged = Signal(int)  # noqa: N815 - 和 QTabWidget 的名字一样

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._row = _TabRow()
        self._row.setStyleSheet(TAB_STYLE)
        self._stack = QStackedWidget()
        self._buttons: list[QToolButton] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self._row)
        layout.addWidget(self._stack, 1)
        self._stack.currentChanged.connect(self._on_page_changed)

    # ---- 和 QTabWidget 一样的用法 ----

    def addTab(self, widget: QWidget, title: str) -> int:  # noqa: N802
        return self.insertTab(self.count(), widget, title)

    def insertTab(self, index: int, widget: QWidget, title: str) -> int:  # noqa: N802
        index = max(0, min(index, self.count()))
        button = QToolButton()
        button.setText(title)
        button.setCheckable(True)
        button.setAutoRaise(False)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(lambda _checked=False, target=button: self.setCurrentIndex(self._buttons.index(target)))
        self._buttons.insert(index, button)
        self._row.flow.insert_widget(index, button)
        button.show()
        self._stack.insertWidget(index, widget)
        self._mark_current()
        self._row.fit()
        return index

    def removeTab(self, index: int) -> None:  # noqa: N802
        if not 0 <= index < self.count():
            return
        button = self._buttons.pop(index)
        self._row.flow.removeWidget(button)
        button.deleteLater()
        self._stack.removeWidget(self._stack.widget(index))
        self._mark_current()
        self._row.fit()

    def count(self) -> int:
        return self._stack.count()

    def widget(self, index: int) -> QWidget | None:
        return self._stack.widget(index)

    def indexOf(self, widget: QWidget | None) -> int:  # noqa: N802
        return self._stack.indexOf(widget) if widget is not None else -1

    def currentIndex(self) -> int:  # noqa: N802
        return self._stack.currentIndex()

    def currentWidget(self) -> QWidget | None:  # noqa: N802
        return self._stack.currentWidget()

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if 0 <= index < self.count():
            self._stack.setCurrentIndex(index)
        self._mark_current()  # 点了已经选中的那个：按钮不能变成没选中

    def setCurrentWidget(self, widget: QWidget) -> None:  # noqa: N802
        self.setCurrentIndex(self.indexOf(widget))

    def tabText(self, index: int) -> str:  # noqa: N802
        return self._buttons[index].text() if 0 <= index < len(self._buttons) else ""

    def setTabText(self, index: int, text: str) -> None:  # noqa: N802
        if 0 <= index < len(self._buttons):
            self._buttons[index].setText(text)
            self._row.flow.invalidate()
            self._row.fit()

    # ---- 这里自己的 ----

    def tab_button(self, index: int) -> QToolButton:
        return self._buttons[index]

    def tab_rows(self) -> int:
        """标签现在排成了几行。"""
        return self._row.flow.rows(self._row.width())

    def tab_row_widget(self) -> QWidget:
        return self._row

    def _on_page_changed(self, index: int) -> None:
        self._mark_current()
        self.currentChanged.emit(index)

    def _mark_current(self) -> None:
        current = self._stack.currentIndex()
        for index, button in enumerate(self._buttons):
            button.setChecked(index == current)
