"""两个角色住在一起（P25，1.27.0）：同一个房间听得见、悄悄话、她俩互相说话到上限停、被对方吵醒。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。人设是临时目录里的两个测试人设。
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.core.capabilities import CapabilityManager
from ati.core.events import HOUSEMATE_SPOKE, OVERHEARD, SCHEDULED_WAKE, Event
from ati.housemate import (
    HOUSEMATE_FILE,
    TALK_TO,
    HousemateSettings,
    HousemateStore,
    Resident,
    Room,
    knows_path,
    read_knows,
    save_knows,
)
from ati.settings import AutonomySection
from test_app_smoke import send, settled
from test_companion import WITH_MEMORY, make_main, two_settings  # noqa: F401 - pytest 的 fixture

#: 测试里 permissions.toml 允许 talk_to（和程序自带的 config/permissions.toml 一样）
WITH_TALK = WITH_MEMORY.model_copy(update={"actions": {**WITH_MEMORY.actions, "talk_to": True}})

# ---- 不用程序的部分：房间 ----


class FakeResident:
    """测试用的「一个角色」：记下房间递给她的事。"""

    def __init__(self, name: str, user_name: str = "测试员") -> None:
        self.name = name
        self.user_name = user_name
        self.delivered: list[tuple[Event, bool]] = []
        self.is_asleep = False
        self.block: str | None = None
        self.woken: list[str] = []

    def resident(self) -> Resident:
        def wake_up(cause: str) -> None:
            self.woken.append(cause)
            self.is_asleep = False

        return Resident(
            name=lambda: self.name,
            user_name=lambda: self.user_name,
            deliver=lambda event, wake: self.delivered.append((event, wake)),
            asleep=lambda: self.is_asleep,
            wake_block=lambda: self.block,
            wake_up=wake_up,
        )


@pytest.fixture
def room(tmp_path):
    def _room(**settings) -> tuple[Room, FakeResident, FakeResident]:
        store = HousemateStore(tmp_path)
        if settings:
            store.save(HousemateSettings(**settings))
        made = Room(store)
        a, b = FakeResident("甲甲"), FakeResident("乙乙")
        made.join("alpha", a.resident())
        made.join("beta", b.resident())
        return made, a, b

    return _room


def test_settings_store_round_trip_and_bad_file(tmp_path):
    store = HousemateStore(tmp_path)
    assert store.load() == HousemateSettings()
    assert (HousemateSettings().rounds_per_chat, HousemateSettings().rounds_per_day) == (6, 40)
    assert HousemateSettings().wakes_per_night == 3 and HousemateSettings().overhear_wake
    store.save(HousemateSettings(rounds_per_chat=2, overhear_wake=False))
    store.save_usage({"date": "2026-12-10", "utterances": 3, "wakes": {}})
    assert store.load().rounds_per_chat == 2 and not store.load().overhear_wake
    assert store.load_usage()["utterances"] == 3  # 用量和设置在同一个文件里，互不覆盖
    (tmp_path / HOUSEMATE_FILE).write_text(json.dumps({"settings": {"rounds_per_chat": -5}}), encoding="utf-8")
    assert store.load() == HousemateSettings()
    (tmp_path / HOUSEMATE_FILE).write_text("坏了", encoding="utf-8")
    assert store.load() == HousemateSettings()


def test_chat_stops_at_the_segment_cap_until_a_new_segment(room):
    made, a, b = room(rounds_per_chat=2)
    notes = []
    for position in range(4):  # 两个来回：甲、乙、甲、乙
        speaker = "alpha" if position % 2 == 0 else "beta"
        notes.append(made.talk(speaker, f"[测试] 第 {position + 1} 句"))
    assert all(note == "她听到了" for note in notes)
    assert [wake for _event, wake in b.delivered] == [True, True]
    assert made.segment_rounds == 2
    # 第五句：话照样递过去（她听到了），但不叫醒她
    note = made.talk("alpha", "[测试] 第 5 句")
    assert "不会马上回" in note and b.delivered[-1][1] is False
    event = b.delivered[-1][0]
    assert event.type == HOUSEMATE_SPOKE and event.heard == ("甲甲对你说：[测试] 第 5 句",)
    assert "[测试]" not in " ".join(event.details)  # 说明里不带原话（日志只记说明）
    # 用户说话了（或者她们自己醒来）：新的一段
    made.new_segment("用户说话了")
    assert made.talk("beta", "[测试] 又开始") == "她听到了" and a.delivered[-1][1] is True


def test_several_lines_in_one_turn_count_once_and_arrive_together(room):
    made, a, b = room(rounds_per_chat=1)
    first = made.talk("alpha", "[测试] 第一句", turn=7)
    second = made.talk("alpha", "[测试] 第二句", turn=7)
    assert first == second and "说完她才听到" in first
    assert not b.delivered  # 她这一轮还没说完
    assert made._segment == 1  # 两句算说了一次
    made.finish_turn("alpha", 7)
    assert len(b.delivered) == 1
    event, wake = b.delivered[0]
    assert wake and event.heard == ("甲甲对你说：[测试] 第一句", "甲甲对你说：[测试] 第二句")
    made.finish_turn("alpha", 7)
    assert len(b.delivered) == 1  # 不会递两次
    # 乙回一轮（也是两句）：一个来回，到了上限
    made.talk("beta", "[测试] 回一", turn=3)
    made.talk("beta", "[测试] 回二", turn=3)
    made.finish_turn("beta", 3)
    assert made.segment_rounds == 1 and a.delivered[-1][1] is True
    assert "不会马上回" in made.talk("alpha", "[测试] 第三次", turn=8)
    # 没等到 finish_turn 就换了别人说话：先把前面那一次递过去
    made.new_segment("用户说话了")
    made.talk("beta", "[测试] 插一句", turn=4)
    assert b.delivered[-1][0].heard == ("甲甲对你说：[测试] 第三次",)


def test_chat_stops_at_the_daily_cap(room):
    made, _a, b = room(rounds_per_chat=50, rounds_per_day=1)
    made.talk("alpha", "[测试] 一")
    made.talk("beta", "[测试] 二")
    assert made.rounds_today == 1
    assert "今天" in made.talk("alpha", "[测试] 三") and b.delivered[-1][1] is False
    made.new_segment("用户说话了")
    assert "今天" in made.talk("alpha", "[测试] 四")  # 每天的上限不随新的一段重来


def test_usage_survives_a_restart(tmp_path, room):
    made, _a, _b = room()
    made.talk("alpha", "[测试] 一")
    made.talk("beta", "[测试] 二")
    again = Room(HousemateStore(tmp_path))
    assert again.rounds_today == 1


def test_waking_her_up_is_limited_per_night_and_never_beats_pause(room):
    made, _a, b = room(wakes_per_night=1)
    b.is_asleep = True
    assert made.talk("alpha", "[测试] 醒醒") == "她本来睡着了，被你吵醒了"
    assert b.woken == ["甲甲对你说话，把你吵醒了。"] and b.delivered[-1][1] is True
    assert made.wakes_tonight("beta") == 1
    b.is_asleep = True
    note = made.talk("alpha", "[测试] 再醒醒")
    assert "没吵醒" in note and len(b.woken) == 1
    assert b.delivered[-1][1] is False  # 话留着，醒来会知道
    # 用户按的暂停、免打扰：吵不醒，也不算次数
    made2, _c, d = room(wakes_per_night=5)
    d.is_asleep, d.block = True, "用户按了暂停"
    assert "用户按了暂停" in made2.talk("alpha", "[测试] 醒醒") and not d.woken


def test_overhearing_the_user(room):
    made, _a, b = room()
    b.user_name = "阿青"
    made.overheard_user("alpha", ["[测试] 你好"], ["[测试] 你也好"])
    event, wake = b.delivered[-1]
    assert event.type == OVERHEARD and wake is True
    assert event.heard == ("阿青对甲甲说：[测试] 你好", "甲甲说：[测试] 你也好")
    # 关了「旁听时醒来」：只是听到
    made.apply(HousemateSettings(overhear_wake=False))
    made.overheard_user("alpha", ["[测试] 再说一句"], [])
    assert b.delivered[-1][1] is False
    # 她睡着了：没听到
    b.is_asleep = True
    before = len(b.delivered)
    made.overheard_user("alpha", ["[测试] 睡着了吗"], [])
    made.overheard_alone("alpha", ["[测试] 自言自语"])
    assert len(b.delivered) == before


def test_knows_files(tmp_path):
    characters, backups = tmp_path / "characters", tmp_path / "backups"
    assert read_knows(characters, "alpha", "beta") == ""
    assert save_knows(characters, "alpha", "beta", "[测试] 她是我妹妹", backup_dir=backups) is None
    assert read_knows(characters, "alpha", "beta") == "[测试] 她是我妹妹"
    assert read_knows(characters, "beta", "alpha") == ""  # 两边分开写
    backup = save_knows(characters, "alpha", "beta", "", backup_dir=backups)
    assert backup is not None and backup.read_text(encoding="utf-8").strip() == "[测试] 她是我妹妹"
    assert not knows_path(characters, "alpha", "beta").exists()
    with pytest.raises(ValueError):
        save_knows(characters, "alpha", "beta", "长" * 5000, backup_dir=backups)


def test_talk_to_is_granted_with_level_zero_for_old_saved_files(tmp_path):
    # 1.27.0 以前保存的能力文件里没有 talk_to：L0 开着就一起开放
    (tmp_path / "capabilities.json").write_text(
        json.dumps({"granted": ["type_text", "append_text", "wait"]}), encoding="utf-8"
    )
    assert CapabilityManager(tmp_path).is_granted(TALK_TO)
    # 用户收回 L0 的打字：不自动开放
    (tmp_path / "capabilities.json").write_text(json.dumps({"granted": ["append_text"]}), encoding="utf-8")
    assert not CapabilityManager(tmp_path).is_granted(TALK_TO)
    # 新版本保存过、用户收回了 talk_to：不再自动开放
    manager = CapabilityManager(tmp_path, initial_level="L1")
    manager.set_granted(TALK_TO, True)
    manager.set_granted(TALK_TO, False)
    assert not CapabilityManager(tmp_path).is_granted(TALK_TO)


# ---- 程序里 ----


def _talk(text: str) -> dict:
    return act("talk_to", text=text)


def test_single_character_sees_no_housemate(make_main, two_settings, tmp_path, wait_until):  # noqa: F811
    main = make_main(two_settings(permissions=WITH_TALK))
    provider = ScriptedProvider(decision(say("[测试] 好")))
    main.runner.set_provider(provider)
    assert main.room is None and main.body.window.whisper.isHidden()
    assert TALK_TO not in main.context_builder.enabled_actions()
    send(main, "[测试] 你好")
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 1 and settled(main))
    text = "\n".join(message.content for message in provider.requests[0].messages)
    assert "talk_to" not in text and "和你住在一起的" not in text
    assert not (tmp_path / "data" / HOUSEMATE_FILE).exists()


def test_same_room_overhearing_and_memory(make_main, two_settings, tmp_path, wait_until):  # noqa: F811
    main = make_main(two_settings(permissions=WITH_TALK))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    assert main.room is beta.room is main.companions.room
    assert not main.body.window.whisper.isHidden() and not beta.body.window.whisper.isHidden()
    assert TALK_TO in main.context_builder.enabled_actions() and TALK_TO in beta.context_builder.enabled_actions()
    save_knows(tmp_path / "characters", "beta", "alpha", "[测试] 甲甲是她的老同学", backup_dir=tmp_path / "b")

    main_provider = ScriptedProvider(decision(say("[测试] 甲甲回你")))
    beta_provider = ScriptedProvider(decision(say("[测试] 乙乙也在")))
    main.runner.set_provider(main_provider)
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 大家好")
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 1 and settled(main))
    main_text = "\n".join(message.content for message in main_provider.requests[0].messages)
    assert "乙乙也住在这里" in main_text and "talk_to" in main_text

    # 自主活动关着：乙乙只是听到，等用户对她说话时一并知道
    assert not beta_provider.requests
    send(beta, "[测试] 乙乙你听到了吗")
    assert wait_until(lambda: len(beta.conversation.finished_turns()) == 1 and settled(beta))
    beta_text = "\n".join(message.content for message in beta_provider.requests[0].messages)
    assert "测试员对甲甲说：[测试] 大家好" in beta_text and "甲甲说：[测试] 甲甲回你" in beta_text
    assert "你眼中的甲甲（用户写的设定）" in beta_text and "老同学" in beta_text
    # 她听到的进了她自己的记忆（事件说明里）；没进日志
    rows = [row[0] for row in beta.memory_store.conn.execute("SELECT details FROM events")]
    assert any("听到：测试员对甲甲说：[测试] 大家好" in row for row in rows)
    log_dir = tmp_path / "logs"
    logged = "".join(path.read_text(encoding="utf-8") for path in log_dir.rglob("*") if path.is_file())
    assert "[测试] 大家好" not in logged and "[测试] 甲甲回你" not in logged


def test_whisper_is_only_heard_by_one(make_main, two_settings, wait_until):  # noqa: F811
    main = make_main(two_settings(permissions=WITH_TALK))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    main_provider = ScriptedProvider(decision(say("[测试] 我不说出去")))
    beta_provider = ScriptedProvider(decision(say("[测试] 嗯？")))
    main.runner.set_provider(main_provider)
    beta.runner.set_provider(beta_provider)
    main.body.window.whisper.setChecked(True)
    assert main.body.window.whispering and not beta.body.window.whispering
    send(main, "[测试] 只告诉你的秘密")
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 1 and settled(main))
    main_text = "\n".join(message.content for message in main_provider.requests[0].messages)
    assert "悄悄话" in main_text
    send(beta, "[测试] 乙乙在吗")
    assert wait_until(lambda: len(beta.conversation.finished_turns()) == 1 and settled(beta))
    beta_text = "\n".join(message.content for message in beta_provider.requests[0].messages)
    assert "秘密" not in beta_text and "我不说出去" not in beta_text
    remembered = json.dumps([list(row) for row in beta.memory_store.conn.execute("SELECT * FROM events")], ensure_ascii=False)
    remembered += json.dumps([list(row) for row in beta.memory_store.conn.execute("SELECT * FROM messages")], ensure_ascii=False)
    assert "秘密" not in remembered and "我不说出去" not in remembered
    # 关掉悄悄话之后又能听到
    main.body.window.whisper.setChecked(False)
    main.runner.set_provider(ScriptedProvider(decision(say("[测试] 这句大家听"))))
    send(main, "[测试] 公开的话")
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 2 and settled(main))
    assert any(event.type == OVERHEARD for event in beta.scheduler._pending)


def test_whisper_covers_her_own_turns_while_it_is_on(make_main, two_settings, wait_until):  # noqa: F811
    """1.29.3：悄悄话开着时，她自己醒来接着在窗口里说的话，另一个也听不到；关掉以后又听得到。"""
    main = make_main(two_settings(permissions=WITH_TALK))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    provider = ScriptedProvider(decision(say("[测试] 好，我不说")), decision(say("[测试] 我还在想你说的那件事")))
    main.runner.set_provider(provider)
    main.scheduler.set_enabled(True)  # 她自己醒来要自主活动开着
    main.body.window.whisper.setChecked(True)
    send(main, "[测试] 只告诉你的秘密")
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 1 and settled(main))
    main.agent.wake([Event(SCHEDULED_WAKE, ("[测试] 自己醒了",))])
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 2 and settled(main))
    assert main.conversation.finished_turns()[-1].event == SCHEDULED_WAKE
    woke_text = "\n".join(message.content for message in provider.requests[1].messages)
    assert "开着悄悄话" in woke_text and "乙乙听不到" in woke_text
    assert not any(event.type == OVERHEARD for event in beta.scheduler._pending)
    # 关掉悄悄话以后，她自己醒来说的话乙乙又听得到
    main.body.window.whisper.setChecked(False)
    main.runner.set_provider(ScriptedProvider(decision(say("[测试] 这句大家听"))))
    main.agent.wake([Event(SCHEDULED_WAKE, ("[测试] 又醒了",))])
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 3 and settled(main))
    heard = [event for event in beta.scheduler._pending if event.type == OVERHEARD]
    assert heard and all("我还在想" not in line for event in heard for line in event.heard)
    assert any("这句大家听" in line for event in heard for line in event.heard)


def test_whisper_turned_off_before_she_answers_still_private(make_main, two_settings, wait_until):  # noqa: F811
    """1.29.3：悄悄说完马上关掉「悄」，她这一轮回的话还是只有你们两个知道。"""
    main = make_main(two_settings(permissions=WITH_TALK))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    main.runner.set_provider(ScriptedProvider(decision(say("[测试] 收到"))))
    main.body.window.whisper.setChecked(True)
    send(main, "[测试] 秘密")
    main.body.window.whisper.setChecked(False)
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 1 and settled(main))
    assert not any(event.type == OVERHEARD for event in beta.scheduler._pending)


def _fast_autonomy() -> AutonomySection:
    # 测试里不等：两次醒来之间不留最短间隔（正常设置最少 10 秒）
    return AutonomySection.model_construct(
        enabled=True, wake_on_start=False, prefer_window_expression=False, min_wake_seconds=0,
        max_wake_seconds=3600, default_wake_seconds=3000, daily_call_budget=150, window_event_delay_seconds=0.0,
    )


def _fast(settings):
    return dataclasses.replace(settings, app=settings.app.model_copy(update={"autonomy": _fast_autonomy()}))


def test_they_chat_until_the_cap(make_main, two_settings, wait_until, qapp):  # noqa: F811
    settings = _fast(two_settings(permissions=WITH_TALK))
    main = make_main(settings)
    main.companions.room.apply(HousemateSettings(rounds_per_chat=2, overhear_wake=False))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    assert beta.scheduler.settings.enabled and beta.scheduler.settings.min_wake_seconds == 0
    main_provider = ScriptedProvider(*(decision(_talk(f"[测试] 甲甲第 {n} 句")) for n in range(1, 10)))
    beta_provider = ScriptedProvider(*(decision(_talk(f"[测试] 乙乙第 {n} 句")) for n in range(1, 10)))
    main.runner.set_provider(main_provider)
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 你们聊聊")
    # 甲 1、乙 1、甲 2、乙 2（两个来回），甲 3 说出来了但乙不会再为它醒来
    assert wait_until(lambda: len(main_provider.requests) == 3 and settled(main) and settled(beta), timeout_ms=20000)
    for _ in range(30):
        qapp.processEvents()
    assert len(beta_provider.requests) == 2
    assert main.room.segment_rounds == 2
    # 乙乙醒来时看到的是甲甲对她说的话
    beta_text = "\n".join(message.content for message in beta_provider.requests[0].messages)
    assert "甲甲对你说：[测试] 甲甲第 1 句" in beta_text
    # 话打在各自的窗口里
    from test_app_smoke import display_text

    assert "[测试] 甲甲第 3 句" in display_text(main) and "[测试] 乙乙第 2 句" in display_text(beta)
    # 第三句留着：她下次醒来（或者用户对她说话）时知道
    assert any(event.type == HOUSEMATE_SPOKE for event in beta.scheduler._pending)


def test_housemate_wakes_her_up(make_main, two_settings, wait_until):  # noqa: F811
    settings = _fast(two_settings(permissions=WITH_TALK))
    main = make_main(settings)
    main.companions.room.apply(HousemateSettings(wakes_per_night=1, overhear_wake=False))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    assert beta.slumber is not None
    beta.slumber.fall_asleep(120)
    assert beta.slumber.asleep
    main.runner.set_provider(ScriptedProvider(decision(_talk("[测试] 醒醒")), decision(_talk("[测试] 再醒醒"))))
    beta_provider = ScriptedProvider(decision(act("go_to_sleep", minutes=60)), decision(say("[测试] 嗯")))
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 叫她")
    assert wait_until(lambda: not beta.slumber.asleep or beta_provider.requests, timeout_ms=10000)
    assert wait_until(lambda: len(beta_provider.requests) == 1 and settled(beta), timeout_ms=10000)
    woke_text = "\n".join(message.content for message in beta_provider.requests[0].messages)
    assert "甲甲对你说：[测试] 醒醒" in woke_text and "吵醒" in woke_text
    assert main.room.wakes_tonight("beta") == 1


def test_pause_keeps_her_asleep(make_main, two_settings, wait_until):  # noqa: F811
    settings = _fast(two_settings(permissions=WITH_TALK))
    main = make_main(settings)
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    beta.slumber.fall_asleep(120)
    beta.body.set_paused(True)
    main.runner.set_provider(ScriptedProvider(decision(_talk("[测试] 醒醒"))))
    send(main, "[测试] 叫她")
    assert wait_until(lambda: len(main.conversation.finished_turns()) == 1 and settled(main))
    assert beta.slumber.asleep and main.room.wakes_tonight("beta") == 0


def test_sending_her_back_leaves_the_room(make_main, two_settings):  # noqa: F811
    main = make_main(two_settings(permissions=WITH_TALK))
    assert main.companions.call("beta") is None
    main.companions.send_back()
    assert main.room is None and main.body.window.whisper.isHidden()
    assert TALK_TO not in main.context_builder.enabled_actions()
    assert main.describe_housemate() == ""


def test_persona_page_housemate_box(make_main, two_settings, tmp_path, qapp):  # noqa: F811
    main = make_main(two_settings(permissions=WITH_TALK))
    main.open_settings()
    page = main.persona_page
    box = page.housemate_box
    assert box is not None and box.isHidden()  # 只有一个角色：不显示
    assert main.companions.call("beta") is None
    qapp.processEvents()
    assert not box.isHidden()
    assert box.first_label.text() == "甲甲眼中的乙乙" and box.second_label.text() == "乙乙眼中的甲甲"
    box.first_knows.setPlainText("[测试] 乙乙是邻居")
    box.knows_button.click()
    assert read_knows(tmp_path / "characters", "alpha", "beta") == "[测试] 乙乙是邻居"
    assert read_knows(tmp_path / "characters", "beta", "alpha") == ""
    box.rounds_per_chat.setValue(3)
    box.overhear_wake.setChecked(False)
    box.save_button.click()
    saved = HousemateStore(tmp_path / "data").load()
    assert saved.rounds_per_chat == 3 and not saved.overhear_wake
    assert main.room.settings.rounds_per_chat == 3
    main.companions.send_back()
    qapp.processEvents()
    assert box.isHidden()
    # 她自己的「设置」里没有这一块
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    beta.open_settings()
    assert beta.persona_page.housemate_box is None


def test_allowing_new_actions_reaches_both(make_main, two_settings, tmp_path):  # noqa: F811
    # 用户的 permissions.toml 是旧的，没有 talk_to：在一个人的「能力」页点「允许新动作」，两人这次运行都能用
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "permissions.toml").write_text("[actions]\ntype_text = true\n", encoding="utf-8")
    main = make_main(two_settings())
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    assert TALK_TO in main.actions_missing_from_permissions()
    assert TALK_TO not in main.context_builder.enabled_actions() and TALK_TO not in beta.context_builder.enabled_actions()
    assert "talk_to" in main.allow_missing_actions()
    assert TALK_TO in main.context_builder.enabled_actions() and TALK_TO in beta.context_builder.enabled_actions()
    assert "talk_to = true" in (tmp_path / "config" / "permissions.toml").read_text(encoding="utf-8")


def test_two_lines_in_one_turn_wake_her_once(make_main, two_settings, wait_until, qapp):  # noqa: F811
    main = make_main(_fast(two_settings(permissions=WITH_TALK)))
    main.companions.room.apply(HousemateSettings(overhear_wake=False))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    main.runner.set_provider(ScriptedProvider(decision(_talk("[测试] 你好"), _talk("[测试] 我是甲甲"))))
    beta_provider = ScriptedProvider(decision(say("[测试] 嗯")), decision(say("[测试] 又醒了")))
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 去打个招呼")
    assert wait_until(lambda: len(beta_provider.requests) == 1 and settled(beta) and settled(main), timeout_ms=10000)
    for _ in range(50):
        qapp.processEvents()
    assert len(beta_provider.requests) == 1  # 只为这一次醒来
    text = "\n".join(message.content for message in beta_provider.requests[0].messages)
    assert "甲甲对你说：[测试] 你好" in text and "甲甲对你说：[测试] 我是甲甲" in text
    assert main.room._segment == 1


def test_chat_keeps_going_without_waiting_for_the_min_interval(make_main, two_settings, wait_until):  # noqa: F811
    # P25 用户反馈：正常设置（两次自主醒来最短隔 60 秒）下，她俩聊天也要接得上
    settings = two_settings(permissions=WITH_TALK)
    normal = AutonomySection(enabled=True, wake_on_start=False, min_wake_seconds=60, window_event_delay_seconds=3.0)
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"autonomy": normal}))
    main = make_main(settings)
    main.companions.room.apply(HousemateSettings(rounds_per_chat=2, overhear_wake=False))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    main_provider = ScriptedProvider(*(decision(_talk(f"[测试] 甲甲第 {n} 句")) for n in range(1, 10)))
    beta_provider = ScriptedProvider(*(decision(_talk(f"[测试] 乙乙第 {n} 句")) for n in range(1, 10)))
    main.runner.set_provider(main_provider)
    beta.runner.set_provider(beta_provider)
    send(main, "[测试] 你们聊聊")
    # 甲 1、乙 1、甲 2、乙 2、甲 3：每次约 1 秒接上，十几秒内聊完（不用等 60 秒）
    assert wait_until(lambda: len(main_provider.requests) == 3 and settled(main) and settled(beta), timeout_ms=15000)
    assert len(beta_provider.requests) == 2
