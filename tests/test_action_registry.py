"""动作注册表、权限管理和权限配置文件。"""
from __future__ import annotations

from ati.actions.body_language import BODY_LANGUAGE_ACTIONS
from ati.wishes.actions import WANT

from pathlib import Path

import pytest

from ati.actions import (
    ACTION_NAMES,
    ActionRegistry,
    ActionSpec,
    PermissionManager,
    build_default_registry,
)
from ati.actions.schemas import NoData, NoParams
from ati.settings import ConfigError, LimitsSection, PermissionsConfig, Settings, SettingsManager
from ati.memory.actions import MEMORY_ACTION_NAMES
from ati.core.environment import ENVIRONMENT_ACTION_NAMES
from ati.actions.interaction import INTERACTION_ACTIONS
from ati.learning.actions import LEARNING_ACTION_NAMES
from ati.web.actions import WEB_ACTION_NAMES
from ati.computer.actions import COMPUTER_ACTION_NAMES
from ati.music.service import MUSIC_ACTIONS

PHASE2_ACTIONS = [
    "type_text",
    "append_text",
    "clear_text",
    "resize_window",
    "move_window",
    "set_font_size",
    "set_text_color",
    "set_opacity",
    "minimize",
    "restore",
    "show_window",
    "hide_window",
    "wait",
    "observe_body",
]


def noop(params, ctx, completion):
    completion.succeed(NoData())


def spec(name: str = "noop", **overrides) -> ActionSpec:
    fields = dict(name=name, description="测试动作", params_model=NoParams, result_model=NoData, handler=noop)
    fields.update(overrides)
    return ActionSpec(**fields)


# ---- 注册表 ----


def test_default_registry_has_exactly_the_phase2_actions():
    registry = build_default_registry()
    assert registry.names() == PHASE2_ACTIONS
    assert list(ACTION_NAMES) == PHASE2_ACTIONS
    assert len(registry) == 14


def test_every_action_is_fully_described():
    for item in build_default_registry().describe():
        assert item["description"].strip()
        assert item["params"]["type"] == "object"
        assert item["params"].get("additionalProperties") is False, item["name"]
        assert item["result"]["type"] == "object"


def test_described_ranges_come_from_the_schema():
    registry = build_default_registry()
    opacity = registry.get("set_opacity").describe()["params"]["properties"]["opacity"]
    assert (opacity["minimum"], opacity["maximum"]) == (0.0, 1.0)
    speed = registry.get("type_text").describe()["params"]["properties"]["speed"]
    assert speed["default"] is None


def test_unregistered_names_do_not_exist():
    registry = build_default_registry()
    for name in ("run_shell", "eval", "exec", "__class__", "TYPE_TEXT", "type_text ", ""):
        assert registry.get(name) is None
        assert name not in registry


def test_no_registered_action_can_run_code_or_touch_files():
    """Phase 2 的动作只涉及自己的窗口：没有任何动作带有命令、路径或代码类的参数。"""
    forbidden = ("command", "code", "path", "file", "script", "url", "shell")
    for item in build_default_registry().describe():
        for parameter in item["params"].get("properties", {}):
            assert not any(word in parameter.lower() for word in forbidden), (item["name"], parameter)


def test_register_and_lookup():
    registry = ActionRegistry()
    registry.register(spec("blink"))
    assert registry.get("blink").name == "blink"
    assert "blink" in registry and [item.name for item in registry] == ["blink"]


def test_duplicate_registration_is_refused():
    registry = ActionRegistry()
    registry.register(spec("blink"))
    with pytest.raises(ValueError):
        registry.register(spec("blink"))


@pytest.mark.parametrize("name", ["", "Blink", "blink-fast", "1blink", "blink!", "眨眼", "a" * 65, "os.system"])
def test_bad_names_are_refused(name):
    with pytest.raises(ValueError):
        ActionRegistry().register(spec(name))


def test_wrong_definitions_are_refused():
    registry = ActionRegistry()
    with pytest.raises(TypeError):
        registry.register(spec(params_model=dict))
    with pytest.raises(TypeError):
        registry.register(spec(result_model=NoParams))
    with pytest.raises(TypeError):
        registry.register(spec(handler="print('hi')"))


# ---- 权限管理 ----


def test_default_is_deny_everything():
    manager = PermissionManager(PermissionsConfig())
    for name in PHASE2_ACTIONS:
        assert manager.is_enabled(name) is False
    assert manager.enabled_actions() == []


def test_only_listed_true_actions_are_enabled():
    manager = PermissionManager(PermissionsConfig(actions={"type_text": True, "hide_window": False}))
    assert manager.is_enabled("type_text") is True
    assert manager.is_enabled("hide_window") is False
    assert manager.is_enabled("wait") is False  # 没有列出
    assert manager.enabled_actions() == ["type_text"]


def test_runtime_toggle_does_not_touch_config():
    config = PermissionsConfig(actions={"wait": True})
    manager = PermissionManager(config)
    manager.set_enabled("wait", False)
    manager.set_enabled("observe_body", True)

    assert manager.is_enabled("wait") is False and manager.is_enabled("observe_body") is True
    assert config.actions == {"wait": True}


def test_unknown_action_names_are_reported():
    manager = PermissionManager(PermissionsConfig(actions={"type_text": True, "tpye_text": True, "fly": False}))
    assert manager.unknown_actions(PHASE2_ACTIONS) == ["fly", "tpye_text"]


def test_rate_limit_sliding_window():
    now = [1000.0]
    manager = PermissionManager(
        PermissionsConfig(limits=LimitsSection(max_actions_per_minute=3)), clock=lambda: now[0]
    )

    assert [manager.try_consume_rate() for _ in range(3)] == [True, True, True]
    assert manager.try_consume_rate() is False
    assert manager.recent_action_count() == 3  # 被拒绝的那次不计入

    now[0] += 59.9
    assert manager.try_consume_rate() is False
    now[0] += 0.2  # 最早的三次已经超过一分钟
    assert manager.try_consume_rate() is True
    assert manager.recent_action_count() == 1


# ---- 权限配置文件 ----


def test_real_permissions_file_lists_every_action(project_root: Path):
    permissions = SettingsManager(project_root).load(user_choices=False).permissions

    assert sorted(permissions.actions) == sorted(
        [*PHASE2_ACTIONS, *ENVIRONMENT_ACTION_NAMES, *MEMORY_ACTION_NAMES, *INTERACTION_ACTIONS, *WEB_ACTION_NAMES,
         *LEARNING_ACTION_NAMES, *BODY_LANGUAGE_ACTIONS, WANT, *COMPUTER_ACTION_NAMES, "go_to_sleep",  # 1.15.0 加了睡觉
             *MUSIC_ACTIONS, "talk_to",  # 1.20.0 陪听歌；1.27.0 对同住的另一个角色说话
         "bump_window", "squeeze_window", "stick_to_window", "unstick_window", "drag_other_window",
         "companion_window"]
    )
    assert all(value is True for value in permissions.actions.values())
    limits = permissions.limits
    assert limits.allow_reappear_after_user_close is False
    assert limits.min_opacity == 0.3
    assert (limits.min_font_size, limits.max_font_size) == (8, 72)
    assert limits.max_text_length == 10_000


def test_settings_without_permissions_allow_nothing(tmp_path: Path):
    from ati.settings import AppConfig, ModelsConfig

    settings = Settings(root=tmp_path, app=AppConfig(), models=ModelsConfig())
    assert settings.permissions.actions == {}


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def test_missing_permissions_file_is_an_error(temp_home: Path):
    (temp_home / "config" / "permissions.toml").unlink()
    with pytest.raises(ConfigError, match="permissions.toml"):
        SettingsManager(temp_home).load()


def test_empty_permissions_file_means_deny_all(temp_home: Path):
    write(temp_home / "config" / "permissions.toml", "")
    assert SettingsManager(temp_home).load().permissions.actions == {}


@pytest.mark.parametrize(
    "body",
    [
        '[actions]\ntype_text = "maybe"\n',
        "[actions]\ntype_text = 1\n",
        "[limits]\nmin_opacity = 0.0\n",  # 不允许把窗口设置成完全看不见
        "[limits]\nmin_opacity = 0.05\n",
        "[limits]\nmin_opacity = 1.5\n",
        "[limits]\nmax_window_width = 100\n",
        "[limits]\nmin_font_size = 2\n",
        "[limits]\nmin_font_size = 40\nmax_font_size = 20\n",
        "[limits]\nmax_wait_seconds = 0\n",
        "[limits]\nmax_wait_seconds = 999999\n",
        "[limits]\nmax_actions_per_minute = 0\n",
        "[limits]\nmax_queue_length = 0\n",
        "[limits]\nmax_text_length = 99999999\n",
        '[limits]\nallow_reappear_after_user_close = "yes please"\n',
        "[limits]\nallow_everything = true\n",
        "[shell]\nenabled = true\n",
    ],
)
def test_bad_permissions_file_is_an_error(temp_home: Path, body: str):
    write(temp_home / "config" / "permissions.toml", body)
    with pytest.raises(ConfigError):
        SettingsManager(temp_home).load()


def test_permissions_file_values_are_used(temp_home: Path):
    write(
        temp_home / "config" / "permissions.toml",
        "[actions]\ntype_text = true\nhide_window = false\n\n"
        "[limits]\nmin_opacity = 0.5\nmax_window_width = 900\nallow_reappear_after_user_close = true\n",
    )
    permissions = SettingsManager(temp_home).load().permissions

    assert permissions.actions == {"type_text": True, "hide_window": False}
    assert permissions.limits.min_opacity == 0.5
    assert permissions.limits.max_window_width == 900
    assert permissions.limits.allow_reappear_after_user_close is True
