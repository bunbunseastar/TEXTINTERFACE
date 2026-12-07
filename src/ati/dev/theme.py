"""「设置」、菜单这些窗口（附加包自己的窗口也跟着）的颜色（1.16.1）：深色（原来的），或者亮色（白底橙色）。

她自己的窗口不归这里管：那是 config/app.toml 的 [appearance]，背景和字的颜色都是单独定的。

做法：明暗交给 Qt（6.8 起能让程序自己选深色或亮色，系统标题栏、菜单、滚动条一起跟着变）；
亮色时再把强调色（选中的标签、勾、滑条）定成橙色，这样在哪台电脑上都是白底橙色，不看系统的强调色。
深色时不动强调色，和以前一样用系统的。
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLabel, QWidget

DARK = "dark"
LIGHT = "light"
#: 下拉框里的名字
THEME_NAMES = {DARK: "深色", LIGHT: "亮色（白底橙色）"}

#: 亮色时的强调色，和按下去、链接用的深一点的橙色
ORANGE = "#e19d00"
DEEP_ORANGE = "#9b5d00"

PICKER_NOTE = "管「设置」、菜单这些窗口；她自己的窗口不变。"


def light_overrides() -> QPalette:
    """亮色时在系统的亮色之上改掉的几样（没提到的照系统的）。"""
    palette = QPalette()
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        palette.setColor(group, QPalette.ColorRole.Highlight, QColor(ORANGE))
        palette.setColor(group, QPalette.ColorRole.Accent, QColor(ORANGE))
        palette.setColor(group, QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        palette.setColor(group, QPalette.ColorRole.Link, QColor(DEEP_ORANGE))
    return palette


def apply_theme(qt_app: QApplication, theme: str) -> None:
    """让程序的窗口用深色或亮色。马上生效，已经开着的窗口也跟着变。"""
    hints = qt_app.styleHints()
    light = theme == LIGHT
    if hasattr(hints, "setColorScheme"):
        hints.setColorScheme(Qt.ColorScheme.Light if light else Qt.ColorScheme.Dark)
    # 空的调色板 = 不改任何颜色，全照系统的（深色时这样，和以前一样）
    qt_app.setPalette(light_overrides() if light else QPalette())
    refresh_style_sheets(qt_app)
    # 系统通知明暗变了可能晚一拍到：再来一次
    QTimer.singleShot(0, lambda: refresh_style_sheets(qt_app))


def refresh_style_sheets(qt_app: QApplication) -> None:
    """已经开着的窗口里，写了样式表的控件（标签、表格……）记着换颜色之前的颜色：让它们重新取一次。"""
    for widget in qt_app.allWidgets():
        sheet = widget.styleSheet()
        if sheet:
            widget.setStyleSheet("")
            widget.setStyleSheet(sheet)


class ThemePicker(QWidget):
    """「设置」窗口最下面的一行：界面颜色。选了马上生效。"""

    def __init__(self, current: str, choose: Callable[[str], str | None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._choose = choose
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 0)
        row.addWidget(QLabel("界面颜色"))
        self.box = QComboBox()
        for key, name in THEME_NAMES.items():
            self.box.addItem(name, key)
        self.box.setCurrentIndex(max(0, self.box.findData(current)))
        self.box.currentIndexChanged.connect(self._on_changed)
        row.addWidget(self.box)
        self.note = QLabel(PICKER_NOTE)
        self.note.setStyleSheet("color: gray")
        row.addWidget(self.note, 1)

    def _on_changed(self, _index: int) -> None:
        problem = self._choose(self.box.currentData())
        self.note.setText(problem or PICKER_NOTE)
