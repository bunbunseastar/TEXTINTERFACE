"""用户输入框：Enter 发送，Shift+Enter 换行。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPalette
from PySide6.QtWidgets import QFrame, QPlainTextEdit, QWidget

from ati.body.terminal.display import build_font
from ati.settings.manager import AppearanceSection


class InputWidget(QPlainTextEdit):
    #: 用户发送了一条消息
    submitted = Signal(str)

    #: 输入框最多自动增高到这么多行，再多就出现滚动
    MAX_VISIBLE_LINES = 4

    def __init__(self, appearance: AppearanceSection, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFont(build_font(appearance))
        self.document().setDocumentMargin(8)
        self.setPlaceholderText("输入文字...")

        palette = self.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(appearance.notice_color))
        self.setPalette(palette)

        self.document().documentLayout().documentSizeChanged.connect(self._update_height)
        self._update_height()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if modifiers == Qt.KeyboardModifier.ShiftModifier:
                self.insertPlainText("\n")
                return
            if modifiers == Qt.KeyboardModifier.NoModifier:
                self.submit()
                return
        super().keyPressEvent(event)

    def submit(self) -> None:
        """发送当前输入的内容。只有空白时不发送。"""
        text = self.toPlainText().rstrip().lstrip("\n")
        if not text.strip():
            return
        self.clear()
        self.submitted.emit(text)

    def _update_height(self, *_args) -> None:
        # QPlainTextEdit 的文档高度以「行」为单位
        lines = int(self.document().size().height())
        lines = max(1, min(self.MAX_VISIBLE_LINES, lines))
        margin = self.document().documentMargin()
        height = lines * self.fontMetrics().lineSpacing() + int(2 * margin) + 2
        if height != self.height():
            self.setFixedHeight(height)
