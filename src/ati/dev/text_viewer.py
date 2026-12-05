"""「设置」里放大看文字的弹窗，和让窗口不超出屏幕的小工具。

- TextViewer：一个可以拉大、只读、能复制的窗口，用来看一条记忆、一篇日记、一段日志的全文。
  不挡住「设置」窗口（不是模态的），可以同时开好几个。
- keep_on_screen：窗口（连标题栏）放回屏幕可用的范围里。窗口比屏幕大时先缩小。
  标题栏跑到屏幕外面，就点不到最小化、关闭按钮了。
- view_button：给一个只读的文字框配一个「放大看…」按钮。
"""
from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QFontDatabase, QGuiApplication, QImage, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

VIEW_BUTTON_TEXT = "放大看…"
#: 弹窗占屏幕可用范围的比例（宽、高）
VIEWER_SHARE = (0.55, 0.7)
#: 弹窗最小的大小
VIEWER_MIN = (360, 240)
#: 同时开好几个弹窗时，每个比上一个往右下错开多少
CASCADE = 32


def keep_on_screen(window: QWidget) -> None:
    """把窗口整个（包括标题栏）放回它所在屏幕的可用范围里（不含任务栏）。"""
    screen = window.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        return
    area = screen.availableGeometry()
    frame = window.frameGeometry()
    # 标题栏和边框占的地方（还没显示过的窗口这两个一样大，按 0 算）
    extra_w = max(0, frame.width() - window.width())
    extra_h = max(0, frame.height() - window.height())
    width = min(window.width(), area.width() - extra_w)
    height = min(window.height(), area.height() - extra_h)
    if (width, height) != (window.width(), window.height()):
        window.resize(max(width, window.minimumWidth()), max(height, window.minimumHeight()))
        frame = window.frameGeometry()
    x = min(max(frame.left(), area.left()), area.right() - frame.width() + 1)
    y = min(max(frame.top(), area.top()), area.bottom() - frame.height() + 1)
    # 实在放不下时，宁可下面出去，也要让标题栏（左上角）留在屏幕里
    x = max(x, area.left())
    y = max(y, area.top())
    if (x, y) != (frame.left(), frame.top()):
        window.move(x, y)


class TextViewer(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        text: str,
        *,
        wrap: bool = True,
        mono: bool = False,
        html: str | None = None,
        images: Mapping[str, QImage] | None = None,
    ) -> None:
        """html 不为空时显示带格式的内容（可以有图片：images 是 图片名 → 图片，html 里用 <img src="图片名">）；
        text 是同样内容的纯文字（「复制全部」复制的是显示出来的文字）。"""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setSizeGripEnabled(True)
        # 有最大化按钮，想看得更大可以直接最大化
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        layout = QVBoxLayout(self)
        if html is not None:
            self.text = QTextBrowser()
            self.text.setOpenLinks(False)
            show_rich(self.text, html, images or {})
        else:
            self.text = QPlainTextEdit()
            self.text.setReadOnly(True)
            self.text.setLineWrapMode(
                QPlainTextEdit.LineWrapMode.WidgetWidth if wrap else QPlainTextEdit.LineWrapMode.NoWrap
            )
            self.text.setPlainText(text)
        self.text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        if mono:
            self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self.text, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.copy_button = QPushButton("复制全部")
        self.copy_button.clicked.connect(self.copy_all)
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.close)
        row.addWidget(self.copy_button)
        row.addWidget(self.close_button)
        layout.addLayout(row)
        self._fit_to_screen()

    def copy_all(self) -> None:
        QApplication.clipboard().setText(self.text.toPlainText())

    def _fit_to_screen(self) -> None:
        anchor = self.parentWidget()
        screen = (anchor.screen() if anchor is not None else None) or QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(*VIEWER_MIN)
            return
        area = screen.availableGeometry()
        self.resize(
            max(VIEWER_MIN[0], int(area.width() * VIEWER_SHARE[0])),
            max(VIEWER_MIN[1], int(area.height() * VIEWER_SHARE[1])),
        )

    def place_over(self, anchor: QWidget | None, order: int = 0) -> None:
        """放在 anchor（一般是「设置」窗口）上面居中；第 order 个往右下错开一点，不会叠在一起。"""
        if anchor is not None and anchor.isVisible():
            center = anchor.frameGeometry().center()
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            center = screen.availableGeometry().center()
        offset = CASCADE * (order % 8)
        self.move(center - QPoint(self.width() // 2, self.height() // 2) + QPoint(offset, offset))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        super().showEvent(event)
        # 等窗口真的出现、系统定好标题栏的大小以后，再放回屏幕里
        QTimer.singleShot(0, lambda: keep_on_screen(self) if self.isVisible() else None)


def show_rich(browser: QTextBrowser, html: str, images: Mapping[str, QImage]) -> None:
    """在一个 QTextBrowser 里显示带图片的内容。"""
    document = browser.document()
    for name, image in images.items():
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    browser.setHtml(html)


def open_viewer(
    parent: QWidget | None,
    title: str,
    text: str,
    *,
    wrap: bool = True,
    mono: bool = False,
    html: str | None = None,
    images: Mapping[str, QImage] | None = None,
) -> TextViewer:
    """打开一个看全文的弹窗（不挡住别的窗口），返回它。"""
    anchor = parent.window() if parent is not None else None
    already = [w for w in (anchor.findChildren(TextViewer) if anchor is not None else []) if w.isVisible()]
    viewer = TextViewer(parent, title, text, wrap=wrap, mono=mono, html=html, images=images)
    viewer.place_over(anchor, len(already))
    viewer.show()
    viewer.raise_()
    viewer.activateWindow()
    return viewer


def view_button(parent: QWidget, view: QPlainTextEdit, title: str, *, mono: bool = False) -> QPushButton:
    """「放大看…」按钮：把这个文字框里现在的内容放到弹窗里看。"""
    button = QPushButton(VIEW_BUTTON_TEXT)
    button.setToolTip("在一个可以拉大的窗口里看全部内容")
    # 弹窗里一律自动换行：放大看就是为了不用左右拖
    button.clicked.connect(
        lambda _checked=False: open_viewer(parent, title, view.toPlainText() or "（现在还没有内容）", mono=mono)
    )
    return button
