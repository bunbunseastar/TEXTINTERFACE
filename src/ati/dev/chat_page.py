"""「设置」窗口里的「聊天记录」页：翻看和她的全部聊天记录。

聊天记录保存在长期记忆的数据库里（<数据目录>/memory.sqlite3 的 messages 表），每个人设是自己的那一份。
这里只读，不改、不删任何东西。
- 左边是有聊天的每一天（最近的在前）和那天的条数，点一天在右边看那天的全部对话，
  连同她给的选项（灰色的，不能再点；你点过的那个标出来）和她画的图（动作记录里留着画法，照着重新画出来）；
- 上面的搜索框在全部聊天记录里找原样包含这段文字的话；
- 「放大看…」在一个可以拉大的窗口里看右边的内容。
- 两个角色时（1.28.2）：她对另一个角色说的话标「→ 对方」，对方对她说的、她在旁边听到的话用灰字插在那一轮前面；
  上面多一个「看谁的」：她的、对方的、两个人合在一起（两份记录按时间排成一条，每句写清谁对谁说）。
"""
from __future__ import annotations

import heapq
import html
import logging
import re
import time
from collections.abc import Callable

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QComboBox,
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
#: 两个人合在一起看时，两人名字的颜色（第一个是这一页的她，第二个是对方）
PAIR_COLORS = ("#4f8fbf", "#c0803a")
#: 「看谁的」：两个人合在一起
BOTH = "both"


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
    if action == "bump_window":
        return f"撞了{result.get('to', '她')}的窗口一下" + (f"，推开 {result['pushed']} 像素" if result.get("pushed") else "")
    if action == "squeeze_window":
        text = f"挤{result.get('to', '她')}的窗口" + (f"，推开 {result['pushed']} 像素" if result.get("pushed") else "")
        return text + (f"，挤小了 {result['shrunk']} 像素" if result.get("shrunk") else "")
    if action == "stick_to_window":
        return f"把窗口贴到{result.get('to', '她')}的窗口上"
    if action == "unstick_window":
        return "和她的窗口分开了" if result.get("was_stuck", True) else ""
    if action == "drag_other_window":
        return f"拉着{result.get('to', '她')}的窗口挪了 {result.get('pushed', 0)} 像素"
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


def parse_heard(line: str, her: str) -> tuple[str, str, str, bool]:
    """她听到的一句（「小满对你说：……」「阿青对小满说：……」「小满说：……」）→ (谁说的, 对谁说的, 话, 是不是旁听到的)。
    对她说的，「你」换成她的名字；不是对谁说的，对谁为空。"""
    found = re.match(r"(.+?)对你说：(.*)", line, re.S)
    if found:
        return found.group(1), her, found.group(2), False
    found = re.match(r"(.+?)对(.+?)说：(.*)", line, re.S)
    if found:
        return found.group(1), found.group(2), found.group(3), True
    found = re.match(r"(.+?)说：(.*)", line, re.S)
    if found:
        return found.group(1), "", found.group(2), True
    return "", "", line, True


def own_view(items: list[dict], other: str) -> list[dict]:
    """她自己的记录：对另一个角色说的话标上对谁说（没记下名字的以前的记录用现在的对方）。"""
    shown = []
    for item in items:
        if item["kind"] == "message" and item.get("action") == "talk_to":
            item = {**item, "addressee": item.get("to") or other or "另一个角色"}
        shown.append(item)
    return shown


def merged_view(mine: list[dict], theirs: list[dict], you: str, her: str, other: str) -> list[dict]:
    """两份记录合成一条，按时间排（同一时间这一页的她在前，各自原来的先后不变）。每句写清谁对谁说，
    名字带颜色，她俩之间的话往里缩一格。她们听到的话不用（原话就在对方那一份里）。"""

    def tag(items: list[dict], me: str, partner: str, color: str, partner_color: str) -> list[dict]:
        tagged = []
        for item in items:
            if item["kind"] == "heard":
                continue
            item = {**item, "speaker": me, "speaker_color": color}
            if item["kind"] == "message":
                if item["role"] == "user":
                    item.update(speaker=you, speaker_color="", addressee=me, addressee_color=color)
                elif item.get("action") == "talk_to":
                    item.update(addressee=partner, addressee_color=partner_color, between=True)
                else:
                    item.update(addressee=you, addressee_color="")
            tagged.append(item)
        return tagged

    first, second = PAIR_COLORS
    return list(heapq.merge(
        tag(mine, her, other, first, second), tag(theirs, other, her, second, first), key=lambda item: item["at"]
    ))


def _name(text: str, color: str = "") -> str:
    style = f' style="color:{color}"' if color else ""
    return f"<b{style}>{html.escape(text)}</b>"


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
        partner: Callable[[], tuple[MemoryStore, str] | None] = lambda: None,
        parent: QWidget | None = None,
    ) -> None:
        """names()：(你在聊天记录里叫什么, 她叫什么)，用人设里的称呼。
        partner()：和她住在一起的另一个角色的 (聊天记录, 名字)；没有时为 None（这时没有「看谁的」）。"""
        super().__init__(parent)
        self._store = store
        self._names = names
        self._partner = partner
        self._showing = ""  # 右边现在显示的是什么（日期，或者「搜索：…」）

        layout = QVBoxLayout(self)
        whose = QHBoxLayout()
        self.whose_label = QLabel("看谁的：")
        self.whose = QComboBox()
        self.whose.setToolTip("两个人合在一起：两人的聊天记录按时间排成一条，每句写清谁对谁说")
        self.whose.currentIndexChanged.connect(lambda _index: self._switch_whose())
        whose.addWidget(self.whose_label)
        whose.addWidget(self.whose)
        whose.addStretch(1)
        layout.addLayout(whose)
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
        self._fresh = True  # 刚读过：紧接着显示出来时不用再读一遍（1.32.0）

    # ---- 显示 ----

    @Slot()
    def refresh(self) -> None:
        try:
            self._refresh()
        except Exception as exc:  # noqa: BLE001 - 读不出来时说明原因，不让页面崩掉
            log.exception("「聊天记录」页读取失败")
            self.summary.setText(f"读取聊天记录失败：{exc}")

    # ---- 看谁的（两个角色时）----

    def _fill_whose(self) -> None:
        """「看谁的」的选项：有另一个角色时才显示。原来选着的还选着。"""
        found = self._partner()
        keep = self.whose.currentData()
        self.whose.blockSignals(True)
        self.whose.clear()
        if found is not None:
            her, other = self._names()[1], found[1]
            self.whose.addItem(her, "mine")
            self.whose.addItem(other, "theirs")
            self.whose.addItem("两个人合在一起", BOTH)
            index = self.whose.findData(keep)
            self.whose.setCurrentIndex(index if index >= 0 else 0)
        self.whose.blockSignals(False)
        self.whose_label.setVisible(found is not None)
        self.whose.setVisible(found is not None)

    def whose_view(self) -> str:
        """现在看的是谁的：mine、theirs、both。没有另一个角色时总是 mine。"""
        found = self._partner()
        value = self.whose.currentData()
        return value if found is not None and value in ("theirs", BOTH) else "mine"

    def set_whose(self, value: str) -> None:
        index = self.whose.findData(value)
        if index >= 0:
            self.whose.setCurrentIndex(index)

    def _switch_whose(self) -> None:
        self._showing = "" if self._showing.startswith("搜索") and not self.search_box.text().strip() else self._showing
        if self._showing.startswith("搜索"):
            self.search()
        else:
            self.refresh()

    def _view_parts(self) -> tuple[list[MemoryStore], str, str, str]:
        """(要读的记录, 你的称呼, 这一份是谁的, 对方)。合在一起时两份记录，这一页的她在前。"""
        you, her = self._names()
        found = self._partner()
        view = self.whose_view()
        if found is None:
            return [self._store], you, her, ""
        other_store, other = found
        if view == "theirs":
            return [other_store], you, other, her
        if view == BOTH:
            return [self._store, other_store], you, her, other
        return [self._store], you, her, other

    def _refresh(self) -> None:
        self._fill_whose()
        stores, you, her, other = self._view_parts()
        if len(stores) == 2:
            self._refresh_both(stores, you, her, other)
            return
        store = stores[0]
        counts = store.message_counts()
        if counts["total"]:
            first = time.strftime("%Y-%m-%d %H:%M", time.localtime(counts["first"]))
            last = time.strftime("%Y-%m-%d %H:%M", time.localtime(counts["last"]))
            self.summary.setText(
                f"一共 {counts['total']} 条（{you} {counts['user']} 条，{her} {counts['character']} 条），"
                f"从 {first} 到 {last}。这里只能看，不会改动任何记录。"
            )
        else:
            self.summary.setText("还没有聊天记录。")
        self._fill_days(store.message_days())

    def _refresh_both(self, stores: list[MemoryStore], you: str, her: str, other: str) -> None:
        counts = [store.message_counts() for store in stores]
        total = sum(count["total"] for count in counts)
        self.summary.setText(
            f"两个人的聊天记录合在一起：{her} 这边 {counts[0]['total']} 条，{other} 这边 {counts[1]['total']} 条。"
            "每句写清谁对谁说，她俩之间的话往里缩一格。这里只能看，不会改动任何记录。"
            if total else "还没有聊天记录。"
        )
        days: dict[str, int] = {}
        for store in stores:
            for day, count in store.message_days():
                days[day] = days.get(day, 0) + count
        self._fill_days(sorted(days.items(), reverse=True))

    def _fill_days(self, days: list[tuple[str, int]]) -> None:
        selected = self.selected_day()
        if selected is not None and self.day_list.count() and self.day_list.item(0).data(Qt.ItemDataRole.UserRole) == selected:
            selected = None  # 原来看的就是最近的一天：有了更新的一天就跟着看最新的
        self.day_list.blockSignals(True)
        self.day_list.clear()
        for day, count in days:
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
        self.day_list.blockSignals(True)  # 选上以后下面只显示一次，不让「选中变了」再显示一次
        for index in range(self.day_list.count()):
            if self.day_list.item(index).data(Qt.ItemDataRole.UserRole) == target:
                self.day_list.setCurrentRow(index)
                break
        self.day_list.blockSignals(False)
        self._show_selected_day()

    def selected_day(self) -> str | None:
        items = self.day_list.selectedItems()
        return str(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    @Slot()
    def _show_selected_day(self) -> None:
        day = self.selected_day()
        if day is None:
            return
        stores, you, her, other = self._view_parts()
        if len(stores) == 2:
            items = merged_view(stores[0].chat_on(day), stores[1].chat_on(day), you, her, other)
        else:
            items = own_view(stores[0].chat_on(day, heard=True), other)
        self._showing = day
        self.title.setText(_day_label(day, sum(item["kind"] != "heard" for item in items)))
        self._show(*render_chat(items, (you, her), with_date=False))

    @Slot()
    def search(self) -> None:
        query = self.search_box.text().strip()
        if not query:
            self._showing = ""
            self.refresh()
            return
        stores, you, her, other = self._view_parts()
        found = [
            {**row, "speaker": you if row["role"] == "user" else name,
             "speaker_color": PAIR_COLORS[position] if len(stores) == 2 and row["role"] != "user" else ""}
            for position, (store, name) in enumerate(zip(stores, (her, other)))
            for row in store.find_messages(query, limit=SEARCH_LIMIT)
        ]
        rows = sorted(found, key=lambda row: row["at"], reverse=True)[:SEARCH_LIMIT]
        self._showing = f"搜索：{query}"
        self.day_list.blockSignals(True)
        self.day_list.clearSelection()
        self.day_list.blockSignals(False)
        more = f"（只显示最近的 {SEARCH_LIMIT} 条）" if len(rows) >= SEARCH_LIMIT else ""
        self.title.setText(f"找「{query}」：{len(rows)} 条{more}，最近的在前" if rows else f"找「{query}」：没有找到")
        items = [{"kind": "message", **row, "complete": bool(row["complete"])} for row in rows]
        self._show(*render_chat(items, (you, her), with_date=True, separate=True))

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
        fresh, self._fresh = self._fresh, False
        if not fresh and not self._showing.startswith("搜索"):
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
        who_did = item.get("speaker") or her  # 窗口动作、选项、图是谁的（两个人合在一起看时才不是她）
        indent = gap + (" margin-left:2em;" if item.get("between") else "")
        if item["kind"] == "message":
            who = item.get("speaker") or (you if item["role"] == "user" else her)
            name = _name(who, item.get("speaker_color", ""))
            if item.get("addressee"):
                name += " → " + _name(item["addressee"], item.get("addressee_color", ""))
            text = html.escape(item["text"]).replace("\n", "<br>")
            style = her_style(item) if item["role"] != "user" else ""
            if style:
                text = f'<span style="{style}">{text}</span>'
            tail = "" if item["complete"] else f'<span style="color:{_GRAY}">{UNFINISHED}</span>'
            shout = f'<span style="color:{_GRAY}">（喊）</span>' if item.get("shout") else ""
            parts.append(f'<p style="{indent}">{stamp}{name}{shout}：{text}{tail}</p>')
        elif item["kind"] == "heard":
            speaker, addressee, said, aside = parse_heard(item["line"], her)
            head = html.escape(speaker) + (f" → {html.escape(addressee)}" if addressee else "")
            note = f"{her}在旁边听到的" if aside else f"{her}听到的"
            parts.append(
                f'<p style="{gap}">{stamp}<span style="color:{_GRAY}">{head}{"：" if head else ""}'
                f'{html.escape(said).replace(chr(10), "<br>")}（{html.escape(note)}）</span></p>'
            )
        elif item["kind"] == "window":
            what = describe_window_action(item["action"], item.get("params") or {})
            if what:
                parts.append(f'<p style="{gap}">{stamp}<span style="color:{_GRAY}">（{html.escape(who_did)}{html.escape(what)}）</span></p>')
        elif item["kind"] == "choices":
            clicked = _clicked_after(items, index, {CHOICE_MESSAGE.format(option=option) for option in item["options"]})
            chips = []
            for option in item["options"]:
                chosen = clicked == CHOICE_MESSAGE.format(option=option)
                style = _CHOSEN if chosen else _CHOICE
                chips.append(f'<span style="{style}">&nbsp;[ {html.escape(option)} ]&nbsp;</span>')
            note = f'　<span style="color:{_GRAY}">（{html.escape(who_did)}给的选项{"" if clicked else "，没有点"}）</span>'
            parts.append(f'<p style="{gap}">{stamp}' + "&nbsp;&nbsp;".join(chips) + note + "</p>")
        elif item["kind"] == "picture":
            image = history_picture(item)
            label = f"「{item['label']}」" if item["label"] else ""
            clicked = item["clickable"] and _clicked_after(items, index, {PICTURE_MESSAGE.format(label=label)}) is not None
            caption = f"{html.escape(who_did)}画的图{html.escape(label)}" + ("，你点了它" if clicked else "")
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
