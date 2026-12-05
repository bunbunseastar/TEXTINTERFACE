"""配置读取。"""
from __future__ import annotations

from pathlib import Path

import pytest

from ati.settings import ConfigError, SettingsManager, find_project_root


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_real_config_loads(project_root: Path):
    settings = SettingsManager(project_root).load(user_choices=False)

    assert settings.root == project_root
    assert settings.app.app.character == "example"
    assert (settings.app.window.width, settings.app.window.height) == (360, 240)
    assert settings.models.active == "mock"
    assert settings.models.active_provider.type == "mock"
    assert settings.log_dir == project_root / "data" / "logs"
    assert settings.characters_dir == project_root / "characters"
    assert settings.prompts_dir == project_root / "prompts"


def test_real_config_has_phase1_sections(project_root: Path):
    config = SettingsManager(project_root).load(user_choices=False).app

    assert (config.window.min_width, config.window.min_height) == (240, 140)
    assert config.window.always_on_top is False and config.window.close_to_tray is True
    assert config.appearance.background == "#101411"
    assert config.appearance.text_color == "#b8e6bd"
    assert config.appearance.font_families[0] == "Cascadia Mono"
    assert config.appearance.font_size == 11
    assert config.typing.chars_per_second == 12
    assert config.window.animation_ms == 400


def test_appearance_and_typing_are_configurable(temp_home: Path):
    write(
        temp_home / "config" / "app.toml",
        '[appearance]\ntext_color = "#FFFFFF"\nfont_families = ["Consolas"]\nfont_size = 14\n\n'
        "[typing]\nchars_per_second = 80\n",
    )
    config = SettingsManager(temp_home).load().app

    assert config.appearance.text_color == "#FFFFFF"
    assert config.appearance.font_families == ("Consolas",)
    assert config.appearance.font_size == 14
    assert config.typing.chars_per_second == 80


@pytest.mark.parametrize(
    "body",
    [
        '[appearance]\ntext_color = "green"\n',          # 不是 #rrggbb
        '[appearance]\nbackground = "#12345"\n',         # 位数不对
        "[appearance]\nfont_families = []\n",            # 至少要有一个字体
        "[appearance]\nfont_size = 500\n",
        "[typing]\nchars_per_second = 0\n",
        "[window]\nwidth = 220\nmin_width = 240\n",      # 初始尺寸小于最小尺寸
        '[window]\nclose_to_tray = "maybe"\n',
    ],
)
def test_invalid_phase1_values_are_rejected(temp_home: Path, body: str):
    write(temp_home / "config" / "app.toml", body)
    with pytest.raises(ConfigError, match="内容不合法"):
        SettingsManager(temp_home).load()


def test_values_are_read_from_file(temp_home: Path):
    write(
        temp_home / "config" / "app.toml",
        '[window]\ntitle = "测试 ✓"\nwidth = 640\nheight = 480\n\n[logging]\nlevel = "DEBUG"\n',
    )
    settings = SettingsManager(temp_home).load()

    assert settings.app.window.title == "测试 ✓"
    assert (settings.app.window.width, settings.app.window.height) == (640, 480)
    assert settings.app.logging.level == "DEBUG"
    # 未写出的部分使用默认值
    assert settings.app.app.character == "example"


def test_missing_config_file(tmp_path: Path):
    with pytest.raises(ConfigError, match="找不到配置文件"):
        SettingsManager(tmp_path).load()


def test_invalid_toml(temp_home: Path):
    write(temp_home / "config" / "app.toml", "[window\nwidth = ")
    with pytest.raises(ConfigError, match="不是合法的 TOML"):
        SettingsManager(temp_home).load()


@pytest.mark.parametrize(
    "body",
    [
        "[window]\nwidth = 10\n",            # 低于下限
        '[window]\nwidth = "wide"\n',        # 类型错误
        "[window]\nwidht = 400\n",           # 键名拼写错误
        '[logging]\nlevel = "LOUD"\n',       # 不存在的日志级别
    ],
)
def test_invalid_values_are_rejected(temp_home: Path, body: str):
    write(temp_home / "config" / "app.toml", body)
    with pytest.raises(ConfigError, match="内容不合法"):
        SettingsManager(temp_home).load()


def test_active_provider_must_be_defined(temp_home: Path):
    write(temp_home / "config" / "models.toml", 'active = "ghost"\n\n[providers.mock]\ntype = "mock"\n')
    with pytest.raises(ConfigError, match="ghost"):
        SettingsManager(temp_home).load()


def test_ati_home_env_overrides_discovery(temp_home: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ATI_HOME", str(temp_home))
    assert find_project_root() == temp_home.resolve()
    assert SettingsManager().load().root == temp_home.resolve()


def test_discovery_finds_project_root(project_root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ATI_HOME", raising=False)
    assert find_project_root() == project_root
