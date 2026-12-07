"""文字显示区：黑底、等宽字体、可滚动的历史文字，末尾有闪烁光标。

没有头像、气泡或卡片。三种文字只用颜色区分：角色文字、用户输入、程序提示。
角色给的选项是一行 [ 选项 ] 形式的字，她画的小图直接嵌在文字里；开着的时候可以点。
"""
from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager

from PySide6.QtCore import QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QPainter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextImageFormat,
    QTextOption,
)
from PySide6.QtWidgets import QFrame, QTextEdit, QWidget

from ati.body.picture import dimmed
from ati.settings.manager import AppearanceSection

#: 角色输出的文字
CHARACTER = "character"
#: 用户输入的文字
USER = "user"
#: 程序提示（例如测试后端说明、错误提示），不是角色说的话
NOTICE = "notice"

#: 可以点的选项、图的链接地址：ati-choice:<互动编号>:<第几项>
CHOICE_SCHEME = "ati-choice"
#: 选项之间的空隙
CHOICE_GAP = "   "


def choice_href(interaction_id: int, index: int) -> str:
    return f"{CHOICE_SCHEME}:{interaction_id}:{index}"


def parse_choice_href(href: str) -> tuple[int, int] | None:
    parts = href.split(":")
    if len(parts) != 3 or parts[0] != CHOICE_SCHEME:
        return None
    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
        return None


def format_choice(option: str) -> str:
    return f"[ {option} ]"


def build_font(appearance: AppearanceSection) -> QFont:
    font = QFont()
    font.setFamilies(list(appearance.font_families))
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSize(appearance.font_size)
    return font


class TerminalDisplay(QTextEdit):
    #: 用户点了一个开着的选项或图：(互动编号, 第几项)
    choice_clicked = Signal(int, int)

    def __init__(self, appearance: AppearanceSection, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFont(build_font(appearance))
        self.document().setDocumentMargin(12)
        self.document().setMaximumBlockCount(appearance.history_max_lines)

        self._formats: dict[str, QTextCharFormat] = {}
        for kind, color in (
            (CHARACTER, appearance.text_color),
            (USER, appearance.user_text_color),
            (NOTICE, appearance.notice_color),
        ):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            self._formats[kind] = fmt
        self._last_kind: str | None = None
        #: 计时用的时钟（测试可以替换）；上一次有文字出现的时间
        self.clock = time.monotonic
        self._last_text_at: float | None = None
        self._blank_line_after = appearance.blank_line_after_seconds
        self._default_font_size = appearance.font_size
        self._default_color = appearance.text_color.lower()
        self._character_font_size = appearance.font_size
        self._character_color = appearance.text_color.lower()

        self._cursor_color = QColor(appearance.text_color)
        self._cursor_enabled = True
        self._cursor_on = True
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(appearance.cursor_blink_ms)
        self._blink_timer.timeout.connect(self._toggle_cursor)
        #: 她画的图：互动编号 → (原图, 资源名)
        self._pictures: dict[int, tuple[QImage, str]] = {}
        #: 按下鼠标时指着的选项（松开时还指着同一个才算点了）
        self._pressed_href = ""
        self.viewport().setMouseTracking(True)
        #: 是不是停在最底下（窗口大小变了以后还停在最底下；用户往上翻了就不动）
        self._following = True
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(self._remember_position)
        bar.rangeChanged.connect(self._keep_following)

    # ---- 文字 ----

    def append_text(self, text: str, kind: str = CHARACTER) -> None:
        """在末尾追加文字。文字种类发生变化时自动另起一行。"""
        if not text:
            return
        stick_to_bottom = kind == USER or self._is_at_bottom()
        if self._last_kind is not None and kind != self._last_kind:
            self.begin_entry()
        self._last_kind = kind
        self._insert(text, self._formats[kind])
        if stick_to_bottom:
            self.scroll_to_bottom()
        self._show_cursor_now()

    def append_entry(self, text: str, kind: str) -> None:
        """追加完整的一条内容（例如一条用户消息）：总是从新的一行开始。"""
        if not text:
            return
        if kind == USER:
            self.scroll_to_bottom()  # 用户自己发消息时回到最新位置
        self.begin_entry()
        self.append_text(text, kind)

    def begin_entry(self) -> None:
        """让接下来的文字从新的一行开始。已经在行首时不做任何事。

        和上一段文字隔了一段时间（blank_line_after_seconds）时，中间再空一行，
        这样隔了很久才出现的话不会和之前的话连在一起。
        """
        if self.document().isEmpty():
            return
        breaks = 0 if self._at_line_start() else 1
        if self._after_pause() and not self._ends_with_blank_line():
            breaks += 1
        if not breaks:
            return
        stick_to_bottom = self._is_at_bottom()
        self._insert("\n" * breaks, self._formats[self._last_kind or CHARACTER])
        if stick_to_bottom:
            self.scroll_to_bottom()

    def append_note(self, text: str) -> None:
        """在当前这一行末尾接一小段程序的说明（提示的颜色），不另起一行。"""
        if text:
            self._insert(text, self._formats[NOTICE])

    @property
    def blank_line_after_seconds(self) -> float:
        return self._blank_line_after

    def add_blank_line(self) -> None:
        """在末尾空出一行（已经空着、或者什么都还没有时不做）。"""
        if self.document().isEmpty() or self._ends_with_blank_line():
            return
        self._insert("\n" if self._at_line_start() else "\n\n", self._formats[self._last_kind or CHARACTER])

    def plain_text(self) -> str:
        return self.toPlainText()

    # ---- 选项和图 ----

    def append_choices(self, interaction_id: int, options: list[str]) -> None:
        """另起一行放一组选项：[ 选项一 ]   [ 选项二 ]。用角色现在的字号和颜色。"""
        stick_to_bottom = self._is_at_bottom()
        self._begin_character_entry()
        base = QTextCharFormat(self._formats[CHARACTER])
        for index, option in enumerate(options):
            if index:
                self._insert(CHOICE_GAP, base)
            fmt = QTextCharFormat(base)
            fmt.setAnchor(True)
            fmt.setAnchorHref(choice_href(interaction_id, index))
            fmt.setFontUnderline(True)
            self._insert(format_choice(option), fmt)
        self._after_insert(stick_to_bottom)

    def append_picture(self, interaction_id: int, image: QImage, *, clickable: bool, label: str = "") -> None:
        """另起一行放一张图。可以点的图带链接。"""
        stick_to_bottom = self._is_at_bottom()
        self._begin_character_entry()
        name = f"ati-picture-{interaction_id}"
        self.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
        self._pictures[interaction_id] = (image, name)
        fmt = QTextImageFormat()
        fmt.setName(name)
        fmt.setWidth(image.width())
        fmt.setHeight(image.height())
        if label:
            fmt.setToolTip(label)
        if clickable:
            fmt.setAnchor(True)
            fmt.setAnchorHref(choice_href(interaction_id, 0))
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertImage(fmt)
        self._last_text_at = self.clock()
        self._after_insert(stick_to_bottom)

    def close_interaction(self, interaction_id: int, chosen: int | None = None) -> None:
        """让一个互动不能再点：选中的那项换成用户文字的颜色，其余的变灰；图变暗。"""
        dim = self._formats[NOTICE].foreground()
        picked = self._formats[USER].foreground()
        block = self.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                iterator += 1
                if not fragment.isValid():
                    continue
                fmt = fragment.charFormat()
                target = parse_choice_href(fmt.anchorHref()) if fmt.isAnchor() else None
                if target is None or target[0] != interaction_id:
                    continue
                cursor = QTextCursor(self.document())
                cursor.setPosition(fragment.position())
                cursor.setPosition(fragment.position() + fragment.length(), QTextCursor.MoveMode.KeepAnchor)
                if fmt.isImageFormat():
                    image_format = fmt.toImageFormat()
                    image_format.setAnchor(False)
                    image_format.setAnchorHref("")
                    self._dim_picture(interaction_id, image_format)
                    cursor.setCharFormat(image_format)
                else:
                    fmt.setAnchor(False)
                    fmt.setAnchorHref("")
                    fmt.setFontUnderline(False)
                    fmt.setForeground(picked if target[1] == chosen else dim)
                    cursor.setCharFormat(fmt)
            block = block.next()
        self.viewport().update()

    def append_closed_choices(self, options: list[str], chosen: int | None = None) -> None:
        """另起一行放一组已经不能点的选项（放回以前的记录时用）。和点过以后的样子一样：
        点了的那项是用户文字的颜色，其余的灰；字号是她现在的（as_before 里是当时的）。"""
        stick_to_bottom = self._is_at_bottom()
        self._begin_character_entry()
        dim = self._formats[NOTICE].foreground()
        picked = self._formats[USER].foreground()
        for index, option in enumerate(options):
            if index:
                self._insert(CHOICE_GAP, self._formats[CHARACTER])
            fmt = QTextCharFormat(self._formats[CHARACTER])
            fmt.setForeground(picked if index == chosen else dim)
            self._insert(format_choice(option), fmt)
        self._after_insert(stick_to_bottom)

    def _dim_picture(self, interaction_id: int, image_format: QTextImageFormat) -> None:
        stored = self._pictures.pop(interaction_id, None)
        if stored is None:
            return
        image, name = stored
        dim_name = name + "-closed"
        self.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(dim_name), dimmed(image))
        image_format.setName(dim_name)

    def _begin_character_entry(self) -> None:
        if self._last_kind is not None and self._last_kind != CHARACTER:
            self.begin_entry()
        self._last_kind = CHARACTER
        self.begin_entry()

    def _after_insert(self, stick_to_bottom: bool) -> None:
        # 放完之后另起一行，接下来的文字不会和选项挤在同一行
        self._insert("\n", self._formats[CHARACTER])
        if stick_to_bottom:
            self.scroll_to_bottom()
        self._show_cursor_now()

    def _open_href_at(self, pos) -> str:
        href = self.anchorAt(pos)
        return href if parse_choice_href(href) is not None else ""

    def is_choice_at(self, pos) -> bool:
        """这个位置（显示区里的坐标）上是不是她给的选项或可以点的图。"""
        return bool(self._open_href_at(pos))

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed_href = self._open_href_at(event.position().toPoint())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        if event.button() != Qt.MouseButton.LeftButton:
            return
        href = self._open_href_at(event.position().toPoint())
        pressed, self._pressed_href = self._pressed_href, ""
        if href and href == pressed and not self.textCursor().hasSelection():
            target = parse_choice_href(href)
            if target is not None:
                self.choice_clicked.emit(*target)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        super().mouseMoveEvent(event)
        over_choice = bool(self._open_href_at(event.position().toPoint()))
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if over_choice else Qt.CursorShape.IBeamCursor)

    def clear_all(self) -> None:
        """清空显示区的全部文字。字号和颜色的设置保持不变。"""
        self.clear()
        self._pictures.clear()
        self._last_kind = None
        self._last_text_at = None
        self.viewport().update()

    # ---- 角色文字的字号与颜色（只影响之后输出的文字） ----

    @property
    def character_font_size(self) -> int:
        return self._character_font_size

    def set_character_font_size(self, size: int) -> None:
        self._character_font_size = int(size)
        self._formats[CHARACTER].setFontPointSize(float(size))
        self.viewport().update()

    @property
    def character_color(self) -> str:
        return self._character_color

    def set_character_color(self, color: str) -> None:
        self._character_color = color.lower()
        self._formats[CHARACTER].setForeground(QColor(color))
        self._cursor_color = QColor(color)
        self.viewport().update()

    @contextmanager
    def as_before(self, font_size: object = None, color: object = None) -> Iterator[None]:
        """放回以前的记录时用：这一段里她的字用当时的字号和颜色，没记下来的用设置里默认的（不是她现在的）。
        出来以后，她现在的字号和颜色和进来之前一样。"""
        current = self._formats[CHARACTER]
        past = QTextCharFormat()
        shade = QColor(color) if isinstance(color, str) and color else QColor()
        past.setForeground(shade if shade.isValid() else QColor(self._default_color))
        sized = isinstance(font_size, (int, float)) and not isinstance(font_size, bool) and font_size > 0
        past.setFontPointSize(float(font_size if sized else self._default_font_size))
        self._formats[CHARACTER] = past
        try:
            yield
        finally:
            self._formats[CHARACTER] = current

    def default_font_size(self) -> int:
        return self._default_font_size

    def scroll_to_bottom(self) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    # ---- 光标 ----

    @property
    def cursor_visible_now(self) -> bool:
        """光标此刻是否处于「亮」的状态。"""
        return self._cursor_enabled and self._cursor_on

    def set_cursor_enabled(self, enabled: bool) -> None:
        self._cursor_enabled = enabled
        self.viewport().update()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._cursor_on = True
        self._blink_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._blink_timer.stop()  # 窗口不可见时不需要定时刷新

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self.cursor_visible_now:
            return
        end = QTextCursor(self.document())
        end.movePosition(QTextCursor.MoveOperation.End)
        rect = self.cursorRect(end)
        # 光标宽度跟随角色当前的字号
        scale = self._character_font_size / max(1, self._default_font_size)
        width = max(4.0, float(self.fontMetrics().horizontalAdvance("0")) * scale)
        height = max(2.0, round(rect.height() * 0.12))
        painter = QPainter(self.viewport())
        painter.fillRect(
            QRectF(rect.left() + 1.0, rect.bottom() - height + 1.0, width, height),
            self._cursor_color,
        )
        painter.end()

    # ---- 内部 ----

    def _insert(self, text: str, fmt: QTextCharFormat) -> None:
        # 使用独立的文本光标，不干扰用户正在进行的文字选择
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text, fmt)
        if text.strip("\n"):
            self._last_text_at = self.clock()

    def _after_pause(self) -> bool:
        if self._blank_line_after <= 0 or self._last_text_at is None:
            return False
        return self.clock() - self._last_text_at >= self._blank_line_after

    def _ends_with_blank_line(self) -> bool:
        """末尾已经有一个空行：最后一行是空的，它前面那一行也是空的。"""
        last = self.document().lastBlock()
        if last.length() > 1:
            return False
        previous = last.previous()
        return previous.isValid() and previous.length() <= 1
    def _at_line_start(self) -> bool:
        return self.document().lastBlock().length() <= 1

    def _remember_position(self, _value: int = 0) -> None:
        self._following = self._is_at_bottom()

    def _keep_following(self, _minimum: int = 0, _maximum: int = 0) -> None:
        """可滚动的范围变了（窗口变大变小、字号变了）：原来停在最底下的，仍旧停在最底下。"""
        if self._following:
            self.scroll_to_bottom()

    def _is_at_bottom(self) -> bool:
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum() - 4

    def _toggle_cursor(self) -> None:
        self._cursor_on = not self._cursor_on
        self.viewport().update()

    def _show_cursor_now(self) -> None:
        """有新文字时让光标保持亮起，输出过程中不闪烁。"""
        self._cursor_on = True
        if self._blink_timer.isActive():
            self._blink_timer.start()
        self.viewport().update()
