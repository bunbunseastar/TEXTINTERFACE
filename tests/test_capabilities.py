"""能力管理：等级、逐项开放收回、保存、读不出来时的处理，以及和动作权限的关系。"""
from __future__ import annotations

import json

import pytest

from ati.actions import ACTION_NAMES, PermissionManager
from ati.actions.schemas import CODE_NOT_GRANTED, CODE_PERMISSION_DENIED
from ati.core.capabilities import (
    ALL_CAPABILITIES,
    CAPABILITY_NAMES,
    FILENAME,
    LEVELS,
    FEEL_EMOTION,
    SCHEDULE_WAKE,
    CapabilityManager,
    capabilities_up_to,
    describe_level,
    level_of,
)
from ati.actions.body_language import BODY_LANGUAGE_ACTIONS
from ati.actions.interaction import INTERACTION_ACTIONS
from ati.wishes.actions import WANT
from ati.core.environment import ENVIRONMENT_ACTION_NAMES
from ati.memory.actions import MEMORY_ACTION_NAMES
from ati.settings import PermissionsConfig
from ati.learning.actions import LEARNING_ACTION_NAMES
from ati.web.actions import WEB_ACTION_NAMES
from ati.computer.actions import COMPUTER_ACTION_NAMES
from ati.emotion.slumber import GO_TO_SLEEP
from ati.music.service import MUSIC_ACTIONS
from ati.housemate import TALK_TO
from ati.visits import COMPANION_WINDOW
from ati.window_touch import DRAG_OTHER_WINDOW, TOUCH_ACTIONS


def test_levels_cover_every_action_exactly_once():
    every_action = (
        set(ACTION_NAMES) | set(ENVIRONMENT_ACTION_NAMES) | set(MEMORY_ACTION_NAMES) | set(INTERACTION_ACTIONS)
        | set(WEB_ACTION_NAMES) | set(LEARNING_ACTION_NAMES) | set(BODY_LANGUAGE_ACTIONS) | {WANT}
        | set(COMPUTER_ACTION_NAMES) | set(MUSIC_ACTIONS) | {TALK_TO, COMPANION_WINDOW} | set(TOUCH_ACTIONS)
    )
    assert len(ALL_CAPABILITIES) == len(set(ALL_CAPABILITIES))
    assert set(ALL_CAPABILITIES) == every_action | {SCHEDULE_WAKE, FEEL_EMOTION, GO_TO_SLEEP}
    assert set(CAPABILITY_NAMES) == set(ALL_CAPABILITIES)
    assert [level.key for level in LEVELS] == ["L0", "L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8"]


def test_upgrading_allows_visits_but_not_dragging_and_honours_revocation(tmp_path):
    old = [name for name in capabilities_up_to("L5") if name != COMPANION_WINDOW]
    (tmp_path / FILENAME).write_text(json.dumps({"granted": old, "seen": old}), encoding="utf-8")
    manager = CapabilityManager(tmp_path)
    assert manager.is_granted(COMPANION_WINDOW) and not manager.is_granted(DRAG_OTHER_WINDOW)
    manager.set_granted(COMPANION_WINDOW, False)
    assert not CapabilityManager(tmp_path).is_granted(COMPANION_WINDOW)


def test_levels_follow_the_users_order():
    # 1.9.2 用户要求：她在设定上是真人，本来就会记事、会等，所以自主经验和等待放在 L1；上网和自主学习合成 L6「学习」
    assert capabilities_up_to("L0") == ("type_text", "append_text", "talk_to")
    assert set(capabilities_up_to("L1")) == {
        "type_text", "append_text", "talk_to", "wait", "remember", "recall", "finish_task", SCHEDULE_WAKE, FEEL_EMOTION,
        GO_TO_SLEEP,  # 1.15.0：她在设定上是真人，本来就会睡觉
    }
    assert "set_font_size" in capabilities_up_to("L2") and "set_font_size" not in capabilities_up_to("L1")
    assert "move_window" in capabilities_up_to("L3") and "move_window" not in capabilities_up_to("L2")
    assert {"observe_body", "get_time", "get_idle_state"} <= set(capabilities_up_to("L4"))
    assert "get_time" not in capabilities_up_to("L3")
    assert capabilities_up_to("L8") == ALL_CAPABILITIES
    # P26：拉拽对方的窗口单独一级 L8，调到 L7 也不开放（默认只能控制自己的窗口）
    assert DRAG_OTHER_WINDOW not in capabilities_up_to("L7") and level_of(DRAG_OTHER_WINDOW) == "L8"
    assert all(level_of(name) == "L3" for name in TOUCH_ACTIONS if name != DRAG_OTHER_WINDOW)
    assert set(capabilities_up_to("L7")) == set(ALL_CAPABILITIES) - {DRAG_OTHER_WINDOW}
    assert set(capabilities_up_to("L6")) == set(ALL_CAPABILITIES) - set(COMPUTER_ACTION_NAMES) - {DRAG_OTHER_WINDOW}
    assert set(capabilities_up_to("L5")) == (
        set(ALL_CAPABILITIES) - set(WEB_ACTION_NAMES) - set(LEARNING_ACTION_NAMES) - set(COMPUTER_ACTION_NAMES)
        - {DRAG_OTHER_WINDOW}
    )
    assert set(capabilities_up_to("L4")) == (
        set(ALL_CAPABILITIES) - set(INTERACTION_ACTIONS) - {WANT} - set(WEB_ACTION_NAMES) - set(LEARNING_ACTION_NAMES)
        - set(COMPUTER_ACTION_NAMES) - {DRAG_OTHER_WINDOW}
    )
    # P16：喊一句在 L2，抖一下和弹出来在 L3，向用户要东西在 L5
    assert level_of("shout") == "L2" and level_of("wiggle") == "L3" and level_of("pop_out") == "L3"
    assert level_of(WANT) == "L5"
    assert level_of("get_time") == "L4" and level_of(SCHEDULE_WAKE) == "L1" and level_of("wait") == "L1"
    assert level_of("web_read") == level_of("start_learning") == "L6" and level_of("nope") is None
    # P17：电脑是新的一级 L7，默认的初始等级（L5）不含它
    assert all(level_of(name) == "L7" for name in COMPUTER_ACTION_NAMES)
    with pytest.raises(ValueError):
        capabilities_up_to("L9")


def test_level_l7_is_the_computer_and_not_on_by_default():
    from ati.settings.manager import CapabilitiesSection

    # 1.9.0 的 L7（自主学习）在 1.9.2 并进了 L6；1.12.0 起 L7 是「电脑」
    assert CapabilitiesSection(initial_level="L7").initial_level == "L7"
    assert CapabilitiesSection().initial_level == "L5"


def test_describe_level():
    assert describe_level(capabilities_up_to("L2")) == "L2"
    assert describe_level(capabilities_up_to("L2") + ("get_time",)) == "自定义"
    assert describe_level(()) == "自定义"


def test_initial_level_when_nothing_is_saved(tmp_path):
    manager = CapabilityManager(tmp_path, initial_level="L1")
    assert manager.level == "L1" and manager.granted == capabilities_up_to("L1")
    assert manager.is_granted("remember") and not manager.is_granted("set_font_size")
    assert not manager.is_granted("something_unknown")
    # 没有改动过，不写文件
    assert not (tmp_path / FILENAME).exists()


def test_grant_and_revoke_are_saved_and_signalled(tmp_path, qapp):
    clock = iter([1000.0, 2000.0, 3000.0])
    manager = CapabilityManager(tmp_path, initial_level="L0", clock=lambda: next(clock))
    seen = []
    manager.changed.connect(lambda added, removed: seen.append((added, removed)))

    assert manager.set_granted("move_window", True) is True
    assert manager.set_granted("move_window", True) is False  # 没有变化
    assert manager.set_level("L1") is True  # 开放 L1 的六项，收回 move_window
    assert seen == [
        (("move_window",), ()),
        (("wait", "remember", "recall", "finish_task", SCHEDULE_WAKE, FEEL_EMOTION, GO_TO_SLEEP), ("move_window",)),
    ]
    assert manager.level == "L1"
    with pytest.raises(ValueError):
        manager.set_granted("run_shell", True)

    saved = json.loads((tmp_path / FILENAME).read_text(encoding="utf-8"))
    assert saved["granted"] == list(capabilities_up_to("L1"))
    assert [item["at"] for item in saved["history"]] == [1000.0, 2000.0]

    # 重新启动：以保存的为准，不看初始等级
    again = CapabilityManager(tmp_path, initial_level="L4")
    assert again.granted == capabilities_up_to("L1") and len(again.history) == 2


@pytest.mark.parametrize("content", ["{坏了", '{"granted": "type_text"}', "[]", '{"other": 1}'])
def test_unreadable_file_falls_back_and_is_left_alone(tmp_path, content):
    path = tmp_path / FILENAME
    path.write_text(content, encoding="utf-8")
    manager = CapabilityManager(tmp_path, initial_level="L2")
    assert manager.granted == capabilities_up_to("L2")
    assert path.read_text(encoding="utf-8") == content


def test_unknown_names_in_the_file_are_ignored(tmp_path):
    (tmp_path / FILENAME).write_text(json.dumps({"granted": ["type_text", "run_shell"]}), encoding="utf-8")
    manager = CapabilityManager(tmp_path)
    assert manager.granted == ("type_text",)


def test_without_data_dir_nothing_is_written(tmp_path):
    manager = CapabilityManager(None, initial_level="L0")
    manager.set_granted("wait", False)
    assert manager.granted == ("type_text", "append_text", "talk_to") and manager.path is None


# ---- 和动作权限的关系 ----


def test_permission_needs_both_config_and_grant():
    manager = CapabilityManager(None, initial_level="L1")
    config = PermissionsConfig(actions={"type_text": True, "move_window": True, "wait": False})
    permissions = PermissionManager(config, granted=manager.is_granted)
    assert permissions.is_enabled("type_text")
    # 配置允许，但没有开放
    assert permissions.is_configured("move_window") and not permissions.is_enabled("move_window")
    # 开放了，但配置不允许
    assert manager.is_granted("wait") and not permissions.is_enabled("wait")
    assert permissions.enabled_actions() == ["type_text"]
    manager.set_granted("move_window", True)
    assert permissions.is_enabled("move_window")
    # 没有接上能力管理时，配置允许就能用
    assert PermissionManager(config).is_enabled("move_window")


def test_executor_refuses_capabilities_that_are_not_granted(rig, wait_until):
    from agent_rig import act, decision

    r = rig(decision(act("move_window", x=10, y=10), act("wait", seconds=0)))
    manager = CapabilityManager(None, initial_level="L0")
    r.executor.permissions.set_granted_check(manager.is_granted)
    r.executor.permissions.set_enabled("wait", False)
    results = []
    r.executor.action_finished.connect(results.append)
    r.executor.submit([act("move_window", x=10, y=10), act("wait", seconds=0)])
    assert wait_until(lambda: len(results) == 2)
    assert results[0].status == "denied" and results[0].code == CODE_NOT_GRANTED
    assert "没有开放给你" in results[0].message
    # permissions.toml 这一层不允许的，仍然是原来的「没有权限」
    assert results[1].code == CODE_PERMISSION_DENIED
