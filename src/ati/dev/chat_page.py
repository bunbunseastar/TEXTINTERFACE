"""「设置」窗口里的「聊天记录」页：翻看和她的全部聊天记录。

聊天记录保存在长期记忆的数据库里（<数据目录>/memory.sqlite3 的 messages 表），每个人设是自己的那一份。
这里只读，不改、不删任何东西。
- 左边是有聊天的每一天（最近的在前）和那天的条数，点一天在右边看那天的全部对话，
  连同她给的选项（灰色的，不能再点；你点过的那个标出来）和她画的图（动作记录里留着画法，照着重新画出来）；
- 上面的搜索框在全部聊天记录里找原样包含这段文字的话；
- 「放大看…」在一个可以拉大的窗口里看右边的内容。
"""
from __future__ import annotations

import html
import logging
import time
from collections.abc import Callable

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ati.body.picture import history_picture
from ati.core.agent import CHOICE_MESSAGE, PICTURE_MESSAGE
from ati.dev.text_viewer import VIEW_BUTTON_TEXT, TextViewer, open_viewer, show_rich
from ati.memory.store import MemoryStore

log = logging.getLogger("ati.dev")

#: 搜索最多显示多少条
SEARCH_LIMIT = 300
WEEKDAYS = "一二三四五六日"
#: 她的话没说完就被打断（比如你发了新消息、暂停）时，后面加的标记
UNFINISHED = "（没说完）"
_GRAY = "#888888"
_CHOICE = "background-color:#e3e6e4; color:#555555;"
_CHOSEN = "background-color:#5b7d63; color:#ffffff; font-weight:bold;"
#: 她的话照她窗口里的样子显示（1.12.8）：她的字色是配深色底的，所以底色也照窗口的
_HER_BACKGROUND = "#101411"
#: 记录里字最大显示多大（喊的那句可能有一百多 pt）
MAX_SHOWN_PT = 48
_POP_MODES = {"center": "屏幕中间", "full": "铺满屏幕"}


def describe_window_action(action: str, params: dict) -> str:
    """她动了窗口：写成一句灰色的说明（不带名字，前面由调用的地方加）。"""
    result = params.get("result") or {}
    if action == "resize_window":
        width, height = result.get("width", params.get("width")), result.get("height", params.get("height"))
        return f"把窗口调成 {width}×{height}"
    if action == "move_window":
        return f"把窗口挪到 ({result.get('x', params.get('x'))}, {result.get('y', params.get('y'))})"
    if action == "set_opacity":
        return f"把窗口透明度调到 {result.get('opacity', params.get('opacity'))}"
    if action == "wiggle":
        kind = result.get("kind", params.get("kind", "shake"))
        times = result.get("times", params.get("times", 2))
        return f"把窗口{'上下跳' if kind == 'jump' else '左右晃'}了 {times} 下"
    if action == "pop_out":
        mode = _POP_MODES.get(result.get("mode", params.get("mode", "center")), "屏幕中间")
        seconds = result.get("seconds", params.get("seconds"))
        return f"弹出来挡住屏幕（{mode}" + (f"，{seconds:g} 秒）" if isinstance(seconds, (int, float)) else "，一直挡着）")
    if action == "pop_back":
        return "从弹出来的样子回去了" if result.get("went_back", True) else ""
    if action == "go_to_sleep":
        if result.get("already_asleep"):
            return ""
        until = result.get("until")
        return f"去睡了（打算睡到 {until}）" if isinstance(until, str) and until else "去睡了"
    if action == "sway_to_music":
        from ati.music.sway import OLD_STYLE_NAMES, STYLE_NAMES

        names = {**OLD_STYLE_NAMES, **STYLE_NAMES}
        style = result.get("style", params.get("style"))
        return f"跟着歌晃（{names.get(style, style)}）" if isinstance(style, str) else "跟着歌晃"
    if action == "stop_swaying":
        return "不跟着歌晃了" if result.get("was_swaying") else ""
    if action == "pin_window":
        if result.get("changed") is False:
            return ""
        return "把窗口置顶" if result.get("on", params.get("on")) else "取消了窗口置顶"
    if result.get("changed") is False:
        return ""
    return {"minimize": "把窗口最小化了", "restore": "把窗口从最小化恢复了", "hide_window": "把窗口藏起来了",
            "show_window": "把窗口显示出来了"}.get(action, "")


def her_style(item: dict) -> str:
    """她的话的样子：字号、颜色（记录里有的才加）。"""
    parts = []
    size = item.get("font_size")
    if isinstance(size, (int, float)) and size > 0:
        parts.append(f"font-size:{min(float(size), MAX_SHOWN_PT):g}pt;")
    color = item.get("color")
    if isinstance(color, str) and color.startswith("#"):
        parts.append(f"color:{html.escape(color)}; background-color:{_HER_BACKGROUND};")
    if item.get("shout"):
        parts.append("font-weight:bold;")
    return " ".join(parts)


def _day_label(day: str, count: int) -> str:
    try:
        weekday = WEEKDAYS[time.strptime(day, "%Y-%m-%d").tm_wday]
    except ValueError:
        weekday = ""
    return f"{day}（星期{weekday}）　{count} 条" if weekday else f"{day}　{count} 条"


class ChatHistoryPage(QWidget):
    def __init__(
        self,
        store: MemoryStore,
        *,
        names: Callable[[], tuple[str, str]] = lambda: ("你", "她"),
        parent: QWidget | None = None,
    ) -> None:
        """names()：(你在聊天记录里叫什么, 她叫什么)，用人设里的称呼。"""
        super().__init__(parent)
        self._store = store
        self._names = names
        self._showing = ""  # 右边现在显示的是什么（日期，或者「搜索：…」）

        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.summary)

        row = QHBoxLayout()
        row.addWidget(QLabel("找："))
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("在全部聊天记录里找一句话或几个字，按回车")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.returnPressed.connect(self.search)
        row.addWidget(self.search_box, 1)
        self.search_button = QPushButton("找")
        self.search_button.clicked.connect(lambda _checked=False: self.search())
        row.addWidget(self.search_button)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setToolTip("读一遍最新的聊天记录")
        self.refresh_button.clicked.connect(lambda _checked=False: self.refresh())
        row.addWidget(self.refresh_button)
        layout.addLayout(row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.day_list = QListWidget()
        self.day_list.itemSelectionChanged.connect(self._show_selected_day)
        splitter.addWidget(self.day_list)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel()
        right_layout.addWidget(self.title)
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)
        right_layout.addWidget(self.text, 1)
        self._html = ""
        self._images: dict[str, QImage] = {}
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.view_button = QPushButton(VIEW_BUTTON_TEXT)
        self.view_button.setToolTip("在一个可以拉大的窗口里看右边的内容")
        self.view_button.clicked.connect(lambda _checked=False: self.view_in_window())
        buttons.addWidget(self.view_button)
        right_layout.addLayout(buttons)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        layout.addWidget(splitter, 1)
        self.refresh()

    # ---- 显示 ----

    @Slot()
    def refresh(self) -> None:
        try:
            self._refresh()
        except Exception as exc:  # noqa: BLE001 - 读不出来时说明原因，不让页面崩掉
            log.exception("「聊天记录」页读取失败")
            self.summary.setText(f"读取聊天记录失败：{exc}")

    def _refresh(self) -> None:
        counts = self._store.message_counts()
        you, her = self._names()
        if counts["total"]:
            first = time.strftime("%Y-%m-%d %H:%M", time.localtime(counts["first"]))
            last = time.strftime("%Y-%m-%d %H:%M", time.localtime(counts["last"]))
            self.summary.setText(
                f"一共 {counts['total']} 条（{you} {counts['user']} 条，{her} {counts['character']} 条），"
                f"从 {first} 到 {last}。这里只能看，不会改动任何记录。"
            )
        else:
            self.summary.setText("还没有聊天记录。")
        selected = self.selected_day()
        if selected is not None and self.day_list.count() and self.day_list.item(0).data(Qt.ItemDataRole.UserRole) == selected:
            selected = None  # 原来看的就是最近的一天：有了更新的一天就跟着看最新的
        self.day_list.blockSignals(True)
        self.day_list.clear()
        for day, count in self._store.message_days():
            item = QListWidgetItem(_day_label(day, count))
            item.setData(Qt.ItemDataRole.UserRole, day)
            self.day_list.addItem(item)
        self.day_list.blockSignals(False)
        if self._showing.startswith("搜索"):
            return
        # 默认看最近的一天；刷新前选着哪一天就还看那一天
        target = selected if selected is not None else (self.day_list.item(0).data(Qt.ItemDataRole.UserRole) if self.day_list.count() else None)
        if target is None:
            self.title.setText("")
            self._show("", {})
            self._showing = ""
            return
        for index in range(self.day_list.count()):
            if self.day_list.item(index).data(Qt.ItemDataRole.UserRole) == target:
                self.day_list.setCurrentRow(index)
                break
        self._show_selected_day()

    def selected_day(self) -> str | None:
        items = self.day_list.selectedItems()
        return str(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    @Slot()
    def _show_selected_day(self) -> None:
        day = self.selected_day()
        if day is None:
            return
        items = self._store.chat_on(day)
        self._showing = day
        self.title.setText(_day_label(day, len(items)))
        self._show(*render_chat(items, self._names(), with_date=False))

    @Slot()
    def search(self) -> None:
        query = self.search_box.text().strip()
        if not query:
            self._showing = ""
            self.refresh()
            return
        rows = self._store.find_messages(query, limit=SEARCH_LIMIT)
        self._showing = f"搜索：{query}"
        self.day_list.blockSignals(True)
        self.day_list.clearSelection()
        self.day_list.blockSignals(False)
        more = f"（只显示最近的 {SEARCH_LIMIT} 条）" if len(rows) >= SEARCH_LIMIT else ""
        self.title.setText(f"找「{query}」：{len(rows)} 条{more}，最近的在前" if rows else f"找「{query}」：没有找到")
        items = [{"kind": "message", **row, "complete": bool(row["complete"])} for row in rows]
        self._show(*render_chat(items, self._names(), with_date=True, separate=True))

    def _show(self, html_text: str, images: dict[str, QImage]) -> None:
        self._html, self._images = html_text, images
        show_rich(self.text, html_text, images)
        self.text.moveCursor(self.text.textCursor().MoveOperation.Start)

    def view_in_window(self) -> TextViewer:
        """「放大看…」：右边的内容（连同图）放到可以拉大的窗口里，标题写上是哪一天、找的什么。"""
        title = f"聊天记录 · {self._showing}" if self._showing else "聊天记录"
        if not self._html:
            return open_viewer(self, title, "（现在还没有内容）")
        return open_viewer(self, title, self.text.toPlainText(), html=self._html, images=self._images)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        """切到这一页时读一遍最新的。"""
        super().showEvent(event)
        if not self._showing.startswith("搜索"):
            self.refresh()


# ---- 画成带格式的文字 ----


def _clicked_after(items: list[dict], start: int, expected: set[str]) -> str | None:
    """这一组选项（或这张图）后面、下一组选项或下一张图之前，用户点了哪个：
    点了之后程序替用户发的那条消息（expected 里的一条）；没点为 None。"""
    for item in items[start + 1:]:
        if item["kind"] != "message":
            return None
        if item["role"] == "user" and item["text"] in expected:
            return item["text"]
    return None


def render_chat(
    items: list[dict], names: tuple[str, str], *, with_date: bool, separate: bool = False
) -> tuple[str, dict[str, QImage]]:
    """聊天记录 → (HTML, 图片)。每句一行：时间　谁：话。选项画成一排灰色的 [ 选项 ]，点过的那个深色；图照原样画出来。"""
    you, her = names
    parts: list[str] = []
    images: dict[str, QImage] = {}
    # pre-wrap：全角空格、连续的空格照原样留着（不然 HTML 会把它们并成一个半角空格）
    gap = ("margin:0 0 10px 0;" if separate else "margin:0;") + " white-space:pre-wrap;"
    for index, item in enumerate(items):
        when = time.strftime("%Y-%m-%d %H:%M" if with_date else "%H:%M", time.localtime(item["at"]))
        stamp = f'<span style="color:{_GRAY}">{when}</span>　'
        if item["kind"] == "message":
            who = you if item["role"] == "user" else her
            text = html.escape(item["text"]).replace("\n", "<br>")
            style = her_style(item) if item["role"] != "user" else ""
            if style:
                text = f'<span style="{style}">{text}</span>'
            tail = "" if item["complete"] else f'<span style="color:{_GRAY}">{UNFINISHED}</span>'
            shout = f'<span style="color:{_GRAY}">（喊）</span>' if item.get("shout") else ""
            parts.append(f'<p style="{gap}">{stamp}<b>{html.escape(who)}</b>{shout}：{text}{tail}</p>')
        elif item["kind"] == "window":
            what = describe_window_action(item["action"], item.get("params") or {})
            if what:
                parts.append(f'<p style="{gap}">{stamp}<span style="color:{_GRAY}">（{html.escape(her)}{html.escape(what)}）</span></p>')
        elif item["kind"] == "choices":
            clicked = _clicked_after(items, index, {CHOICE_MESSAGE.format(option=option) for option in item["options"]})
            chips = []
            for option in item["options"]:
                chosen = clicked == CHOICE_MESSAGE.format(option=option)
                style = _CHOSEN if chosen else _CHOICE
                chips.append(f'<span style="{style}">&nbsp;[ {html.escape(option)} ]&nbsp;</span>')
            note = f'　<span style="color:{_GRAY}">（{html.escape(her)}给的选项{"" if clicked else "，没有点"}）</span>'
            parts.append(f'<p style="{gap}">{stamp}' + "&nbsp;&nbsp;".join(chips) + note + "</p>")
        elif item["kind"] == "picture":
            image = history_picture(item)
            label = f"「{item['label']}」" if item["label"] else ""
            clicked = item["clickable"] and _clicked_after(items, index, {PICTURE_MESSAGE.format(label=label)}) is not None
            caption = f"{html.escape(her)}画的图{html.escape(label)}" + ("，你点了它" if clicked else "")
            if image is None:
                parts.append(f'<p style="{gap}">{stamp}<span style="color:{_GRAY}">（{caption}，画法读不出来）</span></p>')
                continue
            name = f"chatpic:{len(images)}"
            images[name] = image
            parts.append(
                f'<p style="{gap}">{stamp}<span style="color:{_GRAY}">（{caption}）</span><br>'
                f'<img src="{name}" width="{image.width()}" height="{image.height()}"></p>'
            )
    return "".join(parts), images
