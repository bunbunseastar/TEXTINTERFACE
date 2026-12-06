"""互动：她给用户出选项、画小像素画（可以设成能点），用户点了以后她收到一条用户消息。

- 小图的格子检查和绘制；
- 文字窗口里的选项和图：显示、真的用鼠标点、点完变灰、新的取代旧的、清空窗口；
- 三个动作的参数和上限；
- 整个程序：她放选项 → 用户点 → 她收到「点了哪一项」；用户不点直接打字时她知道选项还开着；暂停时点了不算；
- 「能力」页的「允许新动作」：把程序新增的动作写进 permissions.toml（先备份，只加没提到的）。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import pathlib
import tomllib

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtTest import QTest

from agent_rig import ScriptedProvider, act, decision, say
from ati.actions.interaction import DRAW_PICTURE, INTERACTION_ACTIONS, OFFER_CHOICES, WITHDRAW_CHOICES
from ati.actions.schemas import CODE_INVALID_PARAMS, CODE_OUT_OF_RANGE, OfferChoicesParams
from ati.body.base import CHOICES, PICTURE
from ati.actions.schemas import DrawPictureParams
from ati.body.picture import (
    MAX_PICTURE_PIXELS,
    PictureError,
    dimmed,
    fitted_cell,
    normalize_rows,
    picture_size,
    render_picture,
)
from ati.body.terminal.display import parse_choice_href
from ati.body.terminal.interaction import PICTURE_ECHO
from ati.core.agent import CHOICE_MESSAGE, PAUSED_CHOICE_NOTICE
from ati.core.capabilities import ALL_CAPABILITIES, NON_ACTION_CAPABILITIES, capabilities_up_to
from ati.settings import PermissionsConfig
from ati.settings.permissions_file import add_action_lines, allow_actions, missing_actions
from test_app_smoke import ALLOW_ALL, display_text, make_settings, send, settled

WITH_INTERACTION = PermissionsConfig(actions={**ALLOW_ALL.actions, **{name: True for name in INTERACTION_ACTIONS}})

HEART = ["1.1", "111", ".1"]


@pytest.fixture
def make_app(qapp):
    from ati.app import AtiApplication

    created: list[AtiApplication] = []

    def _make(settings, **kwargs) -> AtiApplication:
        app = AtiApplication(settings, qapp, use_tray=False, **kwargs)
        created.append(app)
        app.start()
        qapp.processEvents()
        return app

    yield _make
    for app in created:
        app.shutdown()
    qapp.processEvents()


def anchors(display) -> list[tuple[int, int, str]]:
    """显示区里还能点的东西：(位置, 长度, 链接)。"""
    found = []
    block = display.document().begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            iterator += 1
            fmt = fragment.charFormat()
            if fmt.isAnchor() and parse_choice_href(fmt.anchorHref()) is not None:
                found.append((fragment.position(), fragment.length(), fmt.anchorHref()))
        block = block.next()
    return found


def click_anchor(display, position: int) -> None:
    """用鼠标真的点一下这个位置的字。"""
    cursor = QTextCursor(display.document())
    cursor.setPosition(position + 1)
    rect = display.cursorRect(cursor)
    QTest.mouseClick(display.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(rect.center().x() + 2, rect.center().y()))


# ---- 小图 ----


def test_rows_are_padded_and_checked():
    assert normalize_rows(HEART, 1) == ("1.1", "111", ".1.")
    assert picture_size(normalize_rows(HEART, 1)) == (3, 3)
    with pytest.raises(PictureError, match="不认识的格子「2」"):
        normalize_rows(["12"], 1)
    with pytest.raises(PictureError, match="至少要涂一格"):
        normalize_rows(["...", ".."], 2)
    with pytest.raises(PictureError):
        normalize_rows(["", ""], 1)
    with pytest.raises(PictureError):
        normalize_rows(["1a"], 2)


def test_picture_is_drawn_cell_by_cell(qapp):
    image = render_picture(("1.", ".2"), ("#ff0000", "#00ff00"), 4)
    assert (image.width(), image.height()) == (8, 8)
    assert image.pixelColor(1, 1) == QColor("#ff0000")
    assert image.pixelColor(5, 5) == QColor("#00ff00")
    assert image.pixelColor(5, 1).alpha() == 0  # 空格子透明
    assert dimmed(image).pixelColor(1, 1).alpha() < 255


def test_canvas_is_64_by_64_and_big_pictures_fit_the_window():
    from ati.settings.manager import LimitsSection

    assert LimitsSection().max_picture_size == 64
    with open(pathlib.Path(__file__).parents[1] / "config" / "permissions.toml", "rb") as file:
        assert tomllib.load(file)["limits"]["max_picture_size"] == 64
    full = ["1" * 64] * 64
    assert len(DrawPictureParams(rows=full, colors=["#000000"]).rows) == 64
    with pytest.raises(ValueError):
        DrawPictureParams(rows=["1" * 65], colors=["#000000"])
    with pytest.raises(ValueError):
        DrawPictureParams(rows=["1"] * 65, colors=["#000000"])
    rows = normalize_rows(full, 1)
    # 小图照字号的格子画，大图缩小格子，最长边不超过上限
    assert fitted_cell(15, normalize_rows(["11"], 1)) == 15
    assert fitted_cell(15, rows) * 64 <= MAX_PICTURE_PIXELS
    assert fitted_cell(15, rows, 40) == 1
    image = render_picture(rows, ("#123456",), fitted_cell(15, rows))
    assert image.width() == image.height() <= MAX_PICTURE_PIXELS
    assert image.pixelColor(image.width() - 1, image.height() - 1) == QColor("#123456")


# ---- 文字窗口里的选项和图 ----


@pytest.fixture
def body(qapp, project_paths):
    from ati.body.terminal import TerminalBody
    from ati.settings import AppConfig

    created = TerminalBody(AppConfig(paths=project_paths))
    created.window.show()
    qapp.processEvents()
    yield created
    created.window.close()


def test_choices_show_as_clickable_brackets_and_a_real_click_picks_one(body, qapp):
    display = body.window.display
    clicks: list[tuple[int, int]] = []
    body.signals.choice_clicked.connect(lambda *args: clicks.append(args))

    choice_id, replaced = body.interaction.offer_choices(["[测试] 火锅", "[测试] 面条"])
    qapp.processEvents()

    assert replaced == 0
    assert "[ [测试] 火锅 ]   [ [测试] 面条 ]" in display.plain_text()
    found = anchors(display)
    assert [parse_choice_href(href) for _, _, href in found] == [(choice_id, 0), (choice_id, 1)]
    assert body.interaction.current.kind == CHOICES

    click_anchor(display, found[1][0])
    qapp.processEvents()
    assert clicks == [(choice_id, 1)]

    chosen = body.interaction.resolve(choice_id, 1)
    assert chosen is not None and chosen.options == ("[测试] 面条",)
    assert body.interaction.current is None
    assert anchors(display) == []  # 点过之后都不能再点
    assert display.plain_text().rstrip().endswith("> [测试] 面条")
    # 已经结束的互动再点不算
    assert body.interaction.resolve(choice_id, 0) is None


def test_new_choices_replace_old_ones_and_withdraw_greys_them(body):
    first, _ = body.interaction.offer_choices(["[测试] 一"])
    second, replaced = body.interaction.offer_choices(["[测试] 二", "[测试] 三"])
    assert replaced == 1 and second != first
    assert {parse_choice_href(href)[0] for _, _, href in anchors(body.window.display)} == {second}
    assert body.interaction.resolve(first, 0) is None

    assert body.interaction.withdraw() == 1
    assert body.interaction.withdraw() == 0
    assert anchors(body.window.display) == []


def test_a_64_cell_picture_fits_in_the_window(body, qapp):
    display = body.window.display
    body.interaction.show_picture(normalize_rows(["12" * 32] * 64, 2), ("#ff0000", "#0000ff"), clickable=True)
    qapp.processEvents()
    image = display.document().resource(3, "ati-picture-1")
    assert image is not None and image.width() == image.height()
    assert image.width() <= min(MAX_PICTURE_PIXELS, display.viewport().width())
    body.interaction.withdraw()  # 变暗也要能画


def test_pictures_clickable_or_not(body, qapp):
    display = body.window.display
    shown_id, replaced, clickable = body.interaction.show_picture(normalize_rows(HEART, 1), ("#ff5577",), clickable=False)
    assert clickable is False and body.interaction.current is None and anchors(display) == []

    choice_id, _ = body.interaction.offer_choices(["[测试] 好"])
    picture_id, replaced, clickable = body.interaction.show_picture(
        normalize_rows(HEART, 1), ("#ff5577",), clickable=True, label="[测试] 心"
    )
    assert clickable and replaced == 1  # 可以点的图也算一个互动，取代了那组选项
    assert body.interaction.current.kind == PICTURE
    found = anchors(display)
    assert [parse_choice_href(href) for _, _, href in found] == [(picture_id, 0)]

    chosen = body.interaction.resolve(picture_id, 0)
    assert chosen.kind == PICTURE and chosen.label == "[测试] 心"
    assert display.plain_text().rstrip().endswith("> " + PICTURE_ECHO)
    assert anchors(display) == []


def test_clearing_the_window_forgets_open_choices(body):
    choice_id, _ = body.interaction.offer_choices(["[测试] 一"])
    body.clear_text()
    assert body.interaction.current is None
    assert body.interaction.resolve(choice_id, 0) is None


# ---- 动作 ----


def test_options_must_be_single_distinct_lines():
    assert OfferChoicesParams(options=[" [测试] 一 "]).options == ["[测试] 一"]
    for bad in ([], ["[测试]\n两行"], ["[测试] 一", "[测试] 一"], ["   "]):
        with pytest.raises(ValueError):
            OfferChoicesParams(options=bad)


def test_actions_respect_the_limits(make_app, tmp_path, wait_until):
    limited = PermissionsConfig(
        actions=WITH_INTERACTION.actions,
        limits={"max_choice_options": 2, "max_choice_length": 4, "max_picture_size": 4},
    )
    app = make_app(make_settings(tmp_path, permissions=limited))
    results = []
    app.executor.action_finished.connect(lambda result: results.append(result))

    app.executor.submit(
        [
            act(OFFER_CHOICES, options=["一", "二", "三"]),
            act(OFFER_CHOICES, options=["太长的选项"]),
            act(DRAW_PICTURE, rows=["11111"], colors=["#ffffff"]),
            act(DRAW_PICTURE, rows=["12"], colors=["#ffffff"]),
            act(DRAW_PICTURE, rows=["1"], colors=["#ffffff"], clickable=True, label="点"),
            act(WITHDRAW_CHOICES),
        ]
    )
    assert wait_until(lambda: len(results) == 6)
    codes = [result.code for result in results]
    assert codes[:4] == [CODE_OUT_OF_RANGE, CODE_OUT_OF_RANGE, CODE_OUT_OF_RANGE, CODE_INVALID_PARAMS]
    assert results[4].ok and results[4].data["clickable"] is True and results[4].data["width"] == 1
    assert results[5].ok and results[5].data == {"withdrawn": 1}


# ---- 整个程序 ----


def test_she_offers_choices_and_the_click_comes_back_as_a_message(make_app, tmp_path, wait_until):
    provider = ScriptedProvider(
        decision(say("[测试] 晚上吃什么"), act(OFFER_CHOICES, options=["[测试] 火锅", "[测试] 面条"])),
        decision(say("[测试] 好")),
    )
    app = make_app(make_settings(tmp_path, permissions=WITH_INTERACTION))
    app.runner.set_provider(provider)

    send(app, "[测试] 饿了")
    assert wait_until(lambda: settled(app) and app.body.interaction.current is not None)
    assert "offer_choices" in provider.requests[0].messages[0].content  # 动作协议里有它
    choice_id = app.body.interaction.current.id

    app.body.window.display.choice_clicked.emit(choice_id, 0)
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    current = provider.requests[1].messages[-1].content
    assert CHOICE_MESSAGE.format(option="[测试] 火锅") in current
    assert "开着的选项" not in current  # 点过了，不再开着
    assert "> [测试] 火锅" in display_text(app)
    # 交流记录里也记成了用户说的一句
    assert app.conversation.finished_turns()[-1].texts == (CHOICE_MESSAGE.format(option="[测试] 火锅"),)


def test_typing_instead_of_clicking_tells_her_the_choices_are_still_open(make_app, tmp_path, wait_until):
    provider = ScriptedProvider(
        decision(act(OFFER_CHOICES, options=["[测试] 是", "[测试] 否"])),
        decision(),
    )
    app = make_app(make_settings(tmp_path, permissions=WITH_INTERACTION))
    app.runner.set_provider(provider)
    send(app, "[测试] 问你个事")
    assert wait_until(lambda: settled(app) and app.body.interaction.current is not None)

    send(app, "[测试] 算了不选了")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    current = provider.requests[1].messages[-1].content
    assert "开着的选项" in current and "「[测试] 是」「[测试] 否」" in current
    assert app.body.interaction.current is not None  # 打字不会收回选项


def test_clicking_while_paused_does_nothing_and_keeps_the_choices(make_app, tmp_path, wait_until):
    provider = ScriptedProvider(decision(act(OFFER_CHOICES, options=["[测试] 一"])))
    app = make_app(make_settings(tmp_path, permissions=WITH_INTERACTION))
    app.runner.set_provider(provider)
    send(app, "[测试] 出个选项")
    assert wait_until(lambda: settled(app) and app.body.interaction.current is not None)
    choice_id = app.body.interaction.current.id

    app.body.set_paused(True)
    app.body.window.display.choice_clicked.emit(choice_id, 0)
    assert wait_until(lambda: PAUSED_CHOICE_NOTICE in display_text(app))
    assert len(provider.requests) == 1
    assert app.body.interaction.current is not None and app.body.interaction.current.id == choice_id


def test_interaction_is_level_five(make_app, tmp_path):
    assert set(capabilities_up_to("L5")) - set(capabilities_up_to("L4")) == set(INTERACTION_ACTIONS) | {"want"}


# ---- permissions.toml：允许新动作 ----


SAMPLE = "# 说明\n\n[actions]\ntype_text = true\nwait = false   # 用户关掉的\n\n# 数值\n[limits]\nmax_wait_seconds = 60\n"


def test_new_lines_go_to_the_end_of_the_actions_table():
    updated = add_action_lines(SAMPLE, ["offer_choices = true"])
    assert updated == SAMPLE.replace("wait = false   # 用户关掉的\n", "wait = false   # 用户关掉的\noffer_choices = true\n")
    parsed = tomllib.loads(updated)
    assert parsed["actions"]["offer_choices"] is True and parsed["limits"]["max_wait_seconds"] == 60
    # Windows 换行原样保留
    crlf = SAMPLE.replace("\n", "\r\n")
    assert add_action_lines(crlf, ["x = true"]).count("\r\n") == crlf.count("\r\n") + 1
    # 没有 [actions] 这一节：在最后新建
    assert tomllib.loads(add_action_lines("[limits]\nmax_wait_seconds = 1", ["x = true"]))["actions"] == {"x": True}


def test_allow_actions_backs_up_and_only_adds_what_is_missing(tmp_path):
    path = tmp_path / "permissions.toml"
    path.write_bytes(SAMPLE.encode("utf-8"))
    assert missing_actions(tomllib.loads(SAMPLE)["actions"], ["type_text", "wait", "offer_choices"]) == ["offer_choices"]

    backup = allow_actions(path, ["wait", "offer_choices"], backup_dir=tmp_path / "backups", comments={"offer_choices": "给选项"})
    assert backup.read_bytes() == SAMPLE.encode("utf-8")
    actions = tomllib.loads(path.read_text(encoding="utf-8"))["actions"]
    assert actions == {"type_text": True, "wait": False, "offer_choices": True}  # 用户写过 false 的不动
    assert "offer_choices = true  # 给选项" in path.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        allow_actions(path, ["offer_choices"], backup_dir=tmp_path / "backups")


def test_capability_page_allows_new_actions_after_asking(make_app, tmp_path):
    (tmp_path / "config").mkdir()
    before = {name: True for name in ALL_CAPABILITIES if name not in INTERACTION_ACTIONS and name not in NON_ACTION_CAPABILITIES}
    old_file = "[actions]\n" + "".join(f"{name} = true\n" for name in before) + "\n[limits]\nmax_wait_seconds = 60\n"
    (tmp_path / "config" / "permissions.toml").write_text(old_file, encoding="utf-8")
    app = make_app(make_settings(tmp_path, permissions=PermissionsConfig(actions=before)))
    app.open_settings()
    page = app.capability_page
    asked: list[str] = []

    assert app.actions_missing_from_permissions() == list(INTERACTION_ACTIONS)
    assert not page.allow_button.isHidden()
    assert not app.capability_available(OFFER_CHOICES)

    page._confirm = lambda text: asked.append(text) or False
    page.allow_new_actions()
    assert asked and (tmp_path / "config" / "permissions.toml").read_text(encoding="utf-8") == old_file

    page._confirm = lambda text: True
    page.allow_new_actions()
    written = tomllib.loads((tmp_path / "config" / "permissions.toml").read_text(encoding="utf-8"))["actions"]
    assert all(written[name] is True for name in INTERACTION_ACTIONS)
    assert app.capability_available(OFFER_CHOICES)  # 这一次运行立刻生效
    assert app.actions_missing_from_permissions() == []
    assert page.allow_button.isHidden()
    assert page.missing_label.text().startswith("已经写进 permissions.toml")
    assert list((tmp_path / "data" / "backups" / "config").glob("permissions-*.toml"))
