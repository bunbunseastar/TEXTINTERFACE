"""P16 自主意愿与肢体表达：弹出来挡屏幕、抖一下跳一下、用很大的字喊一句；她想要的东西；情绪倾向。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import time

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.actions.body_language import CODE_DO_NOT_DISTURB, CODE_POP_OUT_LIMIT
from ati.core.capabilities import ALL_CAPABILITIES, NON_ACTION_CAPABILITIES
from ati.core.events import WISH_ANSWERED
from ati.core.prompts import TENDENCIES, builtin_text
from ati.emotion import model as em
from ati.emotion import tendencies
from ati.emotion.model import EmotionState
from ati.emotion.service import EmotionService
from ati.memory.database import MemoryDatabase
from ati.memory.store import MemoryRejected, MemoryStore
from ati.settings import PermissionsConfig
from ati.settings.manager import CapabilitiesSection
from ati.wishes.service import MAX_OPEN, RECEIVED, WishService, folder_name, kind_of
from test_app_smoke import make_app, make_settings, settled  # noqa: F401 - make_app 是 fixture
from test_web_app import request_text

ALL_ACTIONS = {name: True for name in ALL_CAPABILITIES if name not in NON_ACTION_CAPABILITIES}


def settings_for(tmp_path, **limits):
    permissions = PermissionsConfig(actions=ALL_ACTIONS, limits=limits)
    settings = make_settings(tmp_path, permissions=permissions)
    app = settings.app.model_copy(update={"capabilities": CapabilitiesSection(initial_level="L5")})
    return dataclasses.replace(settings, app=app)


def run(app, wait_until, *actions):
    results = []
    app.executor.action_finished.connect(results.append)
    app.executor.submit(list(actions))
    assert wait_until(lambda: len(results) == len(actions), 8000)
    app.executor.action_finished.disconnect(results.append)
    return results


def geometry(app):
    state = app.body.window_controller.state()
    return state.x, state.y, state.width, state.height


# ---- 弹出来挡屏幕 ----


def test_pop_out_covers_the_screen_and_goes_back(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    before = geometry(app)
    area = app.body.window_controller.work_area()
    [result] = run(app, wait_until, act("pop_out", mode="center", seconds=1))
    assert result.ok, result.message
    assert result.data["width"] > before[2] and result.data["used_this_hour"] == 1 and result.data["per_hour"] == 3
    assert abs(result.data["width"] - area.width * 0.6) < 60
    assert app.pop_out_stage.is_out
    assert wait_until(lambda: geometry(app) == before and not app.pop_out_stage.is_out, 4000)


def test_pop_out_respects_the_limits(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path, max_pop_outs_per_hour=1, max_pop_out_seconds=3))
    [first] = run(app, wait_until, act("pop_out", mode="full", seconds=60))
    assert first.ok and first.data["seconds"] == 3 and first.data["clamped"] is True
    app.pop_out_stage.go_back()
    [second] = run(app, wait_until, act("pop_out"))
    assert second.status == "denied" and second.code == CODE_POP_OUT_LIMIT and "每小时最多 1 次" in second.message

    other = make_app(settings_for(tmp_path / "dnd"))
    other.scheduler.set_do_not_disturb(30)
    [blocked] = run(other, wait_until, act("pop_out"))
    assert blocked.status == "denied" and blocked.code == CODE_DO_NOT_DISTURB

    never = make_app(settings_for(tmp_path / "never", max_pop_outs_per_hour=0))
    [refused] = run(never, wait_until, act("pop_out"))
    assert refused.status == "denied" and "不让你弹出来" in refused.message


def test_the_user_takes_over_while_she_is_out(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    [result] = run(app, wait_until, act("pop_out", seconds=1))
    assert result.ok
    big = geometry(app)
    app.body.signals.window_event.emit("window_moved", ("[测试] 用户拖了一下",))
    assert not app.pop_out_stage.is_out
    time.sleep(1.3)
    wait_until(lambda: False, 200)
    assert geometry(app) == big  # 留在用户手里的样子，不自己回去


def test_pause_sends_her_back(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    before = geometry(app)
    run(app, wait_until, act("pop_out", seconds=30))
    app.body.set_paused(True)
    assert wait_until(lambda: geometry(app) == before, 3000) and not app.pop_out_stage.is_out


def test_minimized_window_does_not_pop_out(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    app.body.window_controller.minimize()
    wait_until(lambda: app.body.window_controller.state().minimized, 1000)
    [result] = run(app, wait_until, act("pop_out"))
    assert not result.ok and result.code == "window_not_shown"


# ---- 抖一下、喊一句 ----


def test_wiggle_ends_where_it_started(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    before = geometry(app)
    shake, jump = run(app, wait_until, act("wiggle", kind="shake", times=2), act("wiggle", kind="jump", times=1))
    assert shake.ok and jump.ok and shake.data == {"kind": "shake", "times": 2}
    assert geometry(app) == before


def test_shout_is_big_and_then_the_font_comes_back(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    normal = app.body.observe().font_size
    loud, huge, bad = run(
        app, wait_until,
        act("shout", text="[测试] 喂！"),
        act("shout", text="[测试] 再喊", size=500),
        act("shout", text="[测试] 两行\n不行"),
    )
    assert loud.ok and loud.data["size"] == 160 and loud.data["font_size_after"] == normal
    assert huge.ok and huge.data["size"] == 160 and huge.data["clamped"] is True
    assert bad.status == "invalid"
    assert app.body.observe().font_size == normal
    assert "[测试] 喂！" in app.body.window.display.toPlainText()


# ---- 她想要的东西 ----


@pytest.fixture
def store(tmp_path):
    db = MemoryDatabase(tmp_path / "db")
    store = MemoryStore(db)
    store.start_session("test")
    yield store
    db.close()


def test_want_makes_a_folder_and_a_file_means_given(store, tmp_path, qapp):
    published = []
    wishes = WishService(store, tmp_path / "workspace", publish=published.append, watch=False)
    first = wishes.want("[测试] 一张猫的照片", "[测试] 想看看")
    assert first.outcome == "added" and first.folder == f"{RECEIVED}/{first.wish_id} [测试] 一张猫的照片"
    folder = wishes.folder_of(first.wish_id)
    assert folder.is_dir()
    assert wishes.want("[测试]一张猫的照片 ").outcome == "duplicate"

    (folder / "cat.jpg").write_bytes(b"x" * 2048)
    (folder / "~$temp.docx").write_bytes(b"x")
    assert wishes.scan() == []  # 第一次看到：等大小稳定
    [event] = wishes.scan()
    assert event.type == WISH_ANSWERED
    assert "你想要的「[测试] 一张猫的照片」（第 1 件），用户放进来了：cat.jpg（图片，2 KB）。" in event.details
    assert any("打不开文件" in line for line in event.details)
    assert wishes.get(first.wish_id)["status"] == "given" and wishes.get(first.wish_id)["answer"] == "cat.jpg"
    assert wishes.scan() == []  # 同一个文件只告诉一次

    (wishes.received_dir / "note.pdf").write_bytes(b"x" * 10)
    wishes.scan()
    [loose] = wishes.scan()
    assert "工作区「收到的」文件夹里多了：note.pdf（PDF，10 字节）" in loose.details[0]


def test_decline_and_limits(store, tmp_path, qapp):
    published = []
    wishes = WishService(store, tmp_path / "workspace", publish=published.append, watch=False)
    answered = []
    wishes.answered.connect(lambda wish_id, kind: answered.append((wish_id, kind)))
    first = wishes.want("[测试] 一本书")
    wishes.decline(first.wish_id, "[测试] 太贵了")
    assert published[-1].details == ("用户说你想要的「[测试] 一本书」（第 1 件）不给：[测试] 太贵了",)
    assert answered == [(first.wish_id, "declined")] and wishes.get(first.wish_id)["status"] == "declined"
    for index in range(MAX_OPEN):
        wishes.want(f"[测试] 东西 {index}")
    with pytest.raises(MemoryRejected):
        wishes.want("[测试] 再来一个")
    text = wishes.describe_for_model()
    assert "第 2 件「[测试] 东西 0」：还在等" in text and "用户说不给（[测试] 太贵了）" in text


def test_files_put_in_while_closed_are_found(store, tmp_path, qapp):
    wishes = WishService(store, tmp_path / "workspace", publish=lambda event: None, watch=False)
    wish = wishes.want("[测试] 一首歌")
    (wishes.folder_of(wish.wish_id) / "song.mp3").write_bytes(b"x" * 5)
    published = []
    again = WishService(store, tmp_path / "workspace", publish=published.append, watch=False)
    again.scan()
    again.scan()
    assert published and "song.mp3（音频，5 字节）" in published[0].details[0]


def test_folder_names_are_safe():
    assert folder_name(3, 'a/b\\c:d*e?"f<g>h|') == "3 abcdefgh"
    assert kind_of("x.EPUB") == "电子书" and kind_of("x.foo") == "FOO 文件" and kind_of("noext") == "文件"


def test_she_can_want_and_hears_when_it_arrives(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    provider = ScriptedProvider(
        decision(act("want", item="[测试] 一张海的照片", why="[测试] 没见过"), say("[测试] 想要张海的照片")),
        decision(say("[测试] 收到了")),
    )
    app.runner.set_provider(provider)
    app.agent.handle_user_message("[测试] 你想要什么吗")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    [wish] = app.wishes.wishes()
    assert wish["item"] == "[测试] 一张海的照片" and wish["event_id"] is not None
    assert (app.wishes.received_dir / wish["folder"]).is_dir()

    (app.wishes.received_dir / wish["folder"] / "sea.png").write_bytes(b"x" * 100)
    app.wishes.scan()
    app.wishes.scan()
    rows = app.emotion.rows(since=0)
    assert rows[-1]["cause"] == "你想要的「[测试] 一张海的照片」，用户给了" and rows[-1]["mood"] > rows[-1]["mood_before"]
    # 有了回音：等着叫醒她（这里的测试配置关着自主活动，就赶上用户的下一条消息一并告诉她）
    assert [event.type for event in app.scheduler._pending] == [WISH_ANSWERED]  # noqa: SLF001
    app.agent.handle_user_message("[测试] 看看文件夹")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    text = request_text(provider, 1)
    assert "sea.png（图片，100 字节）" in text
    assert "你想要的东西" in text and "用户给了（sea.png）" in text


def test_wishes_page(make_app, tmp_path, wait_until):
    app = make_app(settings_for(tmp_path))
    app.wishes.want("[测试] 一个杯子", "[测试] 喝水")
    app.open_settings()
    page = app.wishes_page
    assert page is not None and "她想要的" in app.settings_window.page_titles()
    assert page.table.rowCount() == 1 and page.table.item(0, 2).text() == "[测试] 一个杯子"
    assert not page.decline_button.isEnabled()
    page.table.selectRow(0)
    assert page.decline_button.isEnabled()
    page.decline_selected(reason="[测试] 家里有")
    assert page.table.item(0, 4).text() == "不给" and page.table.item(0, 5).text() == "[测试] 家里有"
    page.grab()


# ---- 情绪倾向 ----


def test_tendency_sections_follow_her_state():
    sections = tendencies.parse("# 标题\n<!-- 说明\n## 无聊\n不算 -->\n## 平时\n随便玩\n## 无聊\n想动一动\n## 不认识\n不附\n")
    assert sections == {"平时": "随便玩", "无聊": "想动一动", "不认识": "不附"}
    calm = EmotionState(energy=70)
    assert [name for name, _ in tendencies.select(calm, sections)] == ["平时"]
    bored = EmotionState(energy=70, boredom=60)
    assert [name for name, _ in tendencies.select(bored, sections)] == ["平时", "无聊"]
    happy = EmotionState(mood=30, energy=70).with_feelings({"curious": 60.0})
    builtin = tendencies.parse(builtin_text(TENDENCIES))
    assert set(builtin) == set(tendencies.CONDITIONS)  # 内置的每一段都认得出
    assert [name for name, _ in tendencies.select(happy, builtin)] == ["平时", "开心", "好奇"]


def test_she_sees_the_tendencies_with_her_state(store, qapp):
    clock = lambda: dt.datetime(2026, 12, 7, 14).timestamp()  # noqa: E731
    service = EmotionService(store, clock=clock, tick=False)
    service.tendencies = {"平时": "[测试] 平时的", "无聊": "[测试] 无聊的", "开心": "[测试] 开心的"}
    text = service.describe_for_model()
    assert "【平时】[测试] 平时的" in text and "无聊的" not in text and "只是倾向" in text
    service._state = dataclasses.replace(service.current(), boredom=70.0)  # noqa: SLF001
    assert "【无聊】[测试] 无聊的" in service.describe_for_model()


def test_user_can_override_the_tendencies(make_app, tmp_path):
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "tendencies.md").write_text("## 平时\n[测试] 用户自己写的\n", encoding="utf-8")
    settings = settings_for(tmp_path)
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"paths": settings.app.paths.model_copy(
        update={"prompts_dir": str(prompts)})}))
    app = make_app(settings)
    assert app.emotion.tendencies == {"平时": "[测试] 用户自己写的"}
    assert any(part.title == "情绪倾向" for part in app.prompt_parts())


def test_wish_rules_move_her_feelings():
    state = EmotionState(energy=70)
    given = em.apply_rule(state, em.RULES["wish_given"])
    assert given.mood > 0 and given.dim("happy") == 40 and given.dim("surprise") == 30
    declined = em.apply_rule(state, em.RULES["wish_declined"])
    assert declined.mood < 0 and declined.dim("sad") == 13


def test_an_answer_wakes_her_when_autonomy_is_on(make_app, tmp_path, wait_until):
    from ati.settings.manager import AutonomySection

    settings = settings_for(tmp_path)
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"autonomy": AutonomySection(
        enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60,
    )}))
    app = make_app(settings)
    wish = app.wishes.want("[测试] 一张画")
    app.wishes.decline(wish.wish_id)
    status = app.scheduler.status()
    assert status.next_wake_reason == "你想要的东西有了回音。" and status.next_wake_at is not None
