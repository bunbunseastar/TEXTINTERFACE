"""人设和内置提示词分开（P8）：内置提示词、用户覆盖、称呼变量、人设卡、换人设、每个人设自己的记忆。

测试里出现的人设文字都带 [测试] 标记，不是角色设定。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ati.app import AtiApplication, read_prompts
from ati.core import prompts as prompt_files
from ati.core.character import CharacterError, CharacterLoader, PersonaInfo, list_characters, read_persona
from ati.core.prompts import BUILTIN_NAMES, DECISION, SYSTEM, Naming, PromptError, fill
from ati.dev.persona_page import PersonaPage
from ati.dev.prompts_page import PromptPart, PromptsPage, read_part, restore_builtin, save_part
from ati.settings import SettingsManager
from ati.settings.manager import AgentSection, AppConfig, PathsSection
from ati.settings.personas import (
    CHOICE_FILE,
    OWNER_FILE,
    PersonaChoiceStore,
    active_character,
    create_persona,
    memory_dir,
    render_persona,
    save_persona,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
NAMING = Naming(name="[测试]小A", user_name="[测试]阿B", pronoun="他", self_name="咱")


# ---- 内置提示词 ----


def test_builtin_prompts_exist_and_name_nobody():
    for name in BUILTIN_NAMES:
        text = prompt_files.builtin_text(name)
        assert text.strip()
        # 通用的规则里不写具体的角色和称呼：用变量
        for forbidden in ("阿岚", "阿禾", "Augustine", "小满"):
            assert forbidden not in text, (name, forbidden)
    assert "{user_name}" in prompt_files.builtin_text(SYSTEM)
    assert "{name}" in prompt_files.builtin_text("memory_extraction.md")


def test_builtin_system_keeps_the_rules():
    text = prompt_files.builtin_text(SYSTEM)
    for heading in ("## 像真人发消息", "## 这个窗口", "## 人格连续性", "## 怎么行动", "## 输出"):
        assert heading in text
    assert "分条发" in text and "没有能动的肉身" in text


def test_fill_replaces_only_known_variables():
    text = fill("{name}和{user_name}，{pronoun}自称{self_name}。{其他}{ name }", NAMING)
    assert text == "[测试]小A和[测试]阿B，他自称咱。{其他}{ name }"


def test_override_wins_and_empty_override_is_an_error(tmp_path):
    assert prompt_files.load(tmp_path, DECISION, NAMING) == fill(prompt_files.builtin_text(DECISION), NAMING)
    (tmp_path / DECISION).write_text("[测试] 我自己的决策提示词，叫{user_name}", encoding="utf-8")
    assert prompt_files.load(tmp_path, DECISION, NAMING) == "[测试] 我自己的决策提示词，叫[测试]阿B"
    (tmp_path / DECISION).write_text("  \n", encoding="utf-8")
    with pytest.raises(PromptError, match="空的"):
        prompt_files.load(tmp_path, DECISION, NAMING)


def test_compose_system_puts_identity_first_and_requires_it():
    assert prompt_files.compose_system("[测试] 核心人格\n", "规则") == "[测试] 核心人格\n\n规则"
    with pytest.raises(PromptError, match="identity.md"):
        prompt_files.compose_system(None, "规则")


# ---- 人设卡 ----


def test_persona_toml_is_read_and_naming_falls_back(make_character):
    characters = make_character("tester", {"identity.md": "[测试] 核心人格", "persona.toml": 'name = "[测试]小A"\n'})
    profile = CharacterLoader(characters).load("tester")
    assert profile.persona == PersonaInfo(name="[测试]小A")
    assert "persona.toml" in profile.provided
    naming = profile.naming(user_name="[测试]老板", self_name="俺")
    assert naming == Naming(name="[测试]小A", user_name="[测试]老板", pronoun="她", self_name="俺")
    # 没有 persona.toml：名字用文件夹名
    characters = make_character("other", {"identity.md": "[测试] 核心人格"})
    assert CharacterLoader(characters).load("other").naming().name == "other"


@pytest.mark.parametrize(
    "text",
    ['name = "a"\nunknown = 1\n', 'name = \n', 'user_name = "你"\n', 'name = ""\n'],
)
def test_bad_persona_toml_is_reported(make_character, text):
    characters = make_character("tester", {"identity.md": "[测试]", "persona.toml": text})
    with pytest.raises(CharacterError, match="persona.toml"):
        CharacterLoader(characters).load("tester")


def test_render_and_save_persona_round_trip(tmp_path):
    directory = tmp_path / "characters" / "tester"
    directory.mkdir(parents=True)
    info = PersonaInfo(name='[测试]"引号"', pronoun="他", user_name="[测试]阿B")
    assert save_persona(directory, info, backup_dir=tmp_path / "bk") is None
    assert read_persona(directory / "persona.toml") == info
    backup = save_persona(directory, PersonaInfo(name="[测试]新名字"), backup_dir=tmp_path / "bk")
    assert backup is not None and read_persona(backup) == info
    assert read_persona(directory / "persona.toml") == PersonaInfo(name="[测试]新名字")
    assert "self_name =" not in render_persona(PersonaInfo(name="x"))


def test_create_persona_from_template(tmp_path):
    characters = tmp_path / "characters"
    directory = create_persona(characters, "atan", "[测试]阿檀")
    assert (directory / "identity.md").read_text(encoding="utf-8").startswith("# 你是[测试]阿檀")
    assert "{name}" not in (directory / "lore.md").read_text(encoding="utf-8")
    profile = CharacterLoader(characters).load("atan")
    assert profile.naming().name == "[测试]阿檀" and profile.naming().user_name == "朋友"
    assert list_characters(characters) == ["atan"]
    for bad_id, name in (("Bad Name", "x"), ("atan", "重复"), ("ok", "  ")):
        with pytest.raises(ValueError):
            create_persona(characters, bad_id, name)


# ---- 换人设、每个人设的记忆 ----


def test_active_character_uses_the_choice_when_it_exists(tmp_path):
    data, characters = tmp_path / "data", tmp_path / "characters"
    (characters / "a").mkdir(parents=True)
    (characters / "b").mkdir()
    assert active_character(data, characters, "a") == "a"
    PersonaChoiceStore(data).save("b")
    assert active_character(data, characters, "a") == "b"
    shutil.rmtree(characters / "b")  # 选过的人设被删了：回到 app.toml 的
    assert active_character(data, characters, "a") == "a"
    (data / CHOICE_FILE).write_text("{坏了", encoding="utf-8")
    assert PersonaChoiceStore(data).load() is None


def test_each_persona_has_its_own_memory_folder(tmp_path):
    data = tmp_path / "data"
    assert memory_dir(data, "augustine", "augustine") == data  # 第一个人设：和以前一样
    assert (data / OWNER_FILE).read_text(encoding="utf-8").strip() == "augustine"
    assert memory_dir(data, "example", "augustine") == data / "personas" / "example"
    # 以后 app.toml 改成了别的人设，也不会把第一个人设的记忆认成自己的
    assert memory_dir(data, "example", "example") == data / "personas" / "example"
    assert memory_dir(data, "augustine", "example") == data


# ---- 拼出来的系统提示词 ----


def _settings(tmp_path: Path, character: str = "example"):
    home = tmp_path / "home"
    shutil.copytree(PROJECT_ROOT / "config", home / "config")
    shutil.copytree(PROJECT_ROOT / "characters", home / "characters")
    shutil.copytree(PROJECT_ROOT / "prompts", home / "prompts")
    settings = SettingsManager(home).load()
    return home, settings


def test_new_format_starts_with_identity_and_fills_the_names(tmp_path):
    home, settings = _settings(tmp_path)
    profile = CharacterLoader(settings.characters_dir).load("example")
    system, decision, legacy = read_prompts(settings, profile)
    assert not legacy
    assert system.startswith("# 你是小满")
    assert "## 像真人发消息" in system and "阿青说累" in system and "{user_name}" not in system
    assert "陪阿青去哪儿" in decision


def test_legacy_agent_system_is_used_whole(tmp_path):
    home, settings = _settings(tmp_path)
    (home / "prompts" / "agent_system.md").write_text("[测试] 旧格式的整份系统提示词", encoding="utf-8")
    profile = CharacterLoader(settings.characters_dir).load("example")
    system, _decision, legacy = read_prompts(settings, profile)
    assert legacy and system == "[测试] 旧格式的整份系统提示词"


def test_app_with_the_example_persona(tmp_path, qapp):
    home, settings = _settings(tmp_path)
    from dataclasses import replace

    settings = replace(settings, app=settings.app.model_copy(update={
        "agent": AgentSection(reply_delay_seconds=0.0),
        "autonomy": settings.app.autonomy.model_copy(update={"enabled": False, "wake_on_start": False}),
    }))
    app = AtiApplication(settings, qapp, use_tray=False, provider_name="mock", first_run=True)
    try:
        app.start()
        qapp.processEvents()
        assert app.character_id == "example" and app.naming.user_name == "阿青"
        system = app.context_builder.build_system()
        assert system.startswith("# 你是小满")
        assert system.count("# 你是小满") == 1  # 新格式不再把核心人格附进角色资料
        assert "第一次使用" in app.body.window.display.plain_text()
        assert app.settings_window is not None and app.settings_window.isVisible()
        # 记忆整理用人设里的称呼
        assert app.memory_settings.user_name == "阿青"
        assert app.memory_db is not None and app.memory_db.path.parent == settings.data_dir
    finally:
        app.shutdown()
        qapp.processEvents()


def test_first_run_with_another_persona_says_nothing_about_the_example(tmp_path, qapp):
    """第一次用这个数据文件夹，但人设不是自带的示例（比如从旧项目复制来的）：不提示「示例」，也不弹「人设」页。"""
    home, settings = _settings(tmp_path)
    from dataclasses import replace

    create_persona(home / "characters", "mine", "[测试]阿木")
    settings = replace(settings, app=settings.app.model_copy(update={
        "app": settings.app.app.model_copy(update={"character": "mine"}),
        "agent": AgentSection(reply_delay_seconds=0.0),
        "autonomy": settings.app.autonomy.model_copy(update={"enabled": False, "wake_on_start": False}),
    }))
    app = AtiApplication(settings, qapp, use_tray=False, provider_name="mock", first_run=True)
    try:
        app.start()
        qapp.processEvents()
        assert app.character_id == "mine"
        assert "第一次使用" not in app.body.window.display.plain_text()
        assert app.settings_window is None or not app.settings_window.isVisible()
    finally:
        app.shutdown()
        qapp.processEvents()


# ---- 「提示词」页：内置、改过、恢复内置 ----


def test_builtin_part_override_and_restore(tmp_path, qapp):
    path = tmp_path / "prompts" / DECISION
    part = PromptPart("决策提示词", "", path=path, label="prompts/decision.md", builtin="[测试] 内置的原文")
    assert read_part(part) == "[测试] 内置的原文" and not part.overridden and part.location == "内置（没改过）"
    with pytest.raises(ValueError, match="恢复内置"):
        save_part(part, " ", tmp_path / "bk")
    save_part(part, "[测试] 我改过的", tmp_path / "bk")
    assert part.overridden and part.location == "已改：prompts/decision.md" and read_part(part).strip() == "[测试] 我改过的"
    backup = restore_builtin(part, tmp_path / "bk")
    assert backup is not None and backup.read_text(encoding="utf-8").startswith("[测试] 我改过的")
    assert not path.exists() and read_part(part) == "[测试] 内置的原文"


def test_prompts_page_restore_button(tmp_path, qapp):
    path = tmp_path / "prompts" / DECISION
    reloads = []
    part = PromptPart("决策提示词", "", path=path, label="prompts/decision.md", builtin="[测试] 内置")
    page = PromptsPage([part], backup_dir=tmp_path / "bk", on_saved=lambda: reloads.append(1))
    assert page.restore_button.isVisibleTo(page) and not page.restore_button.isEnabled()
    page.editor.setPlainText("[测试] 改过")
    page.save_current()
    assert path.is_file() and page.restore_button.isEnabled()
    page.restore_current()
    assert not path.exists() and page.editor.toPlainText() == "[测试] 内置" and len(reloads) == 2


def test_app_prompt_parts_show_builtin_parts(tmp_path, qapp):
    home, settings = _settings(tmp_path)
    from dataclasses import replace

    settings = replace(settings, app=settings.app.model_copy(update={
        "autonomy": settings.app.autonomy.model_copy(update={"enabled": False, "wake_on_start": False}),
    }))
    app = AtiApplication(settings, qapp, use_tray=False, provider_name="mock")
    try:
        titles = [part.title for part in app.prompt_parts()]
        assert titles[:2] == ["核心人格", "说话和行动的规则"]
        rules = app.prompt_parts()[1]
        assert rules.builtin is not None and not rules.overridden
        # 改了规则：保存之后马上用
        save_part(rules, "[测试] 我自己的规则，叫{user_name}", settings.data_dir / "bk")
        assert app.reload_prompts() is None
        assert "[测试] 我自己的规则，叫阿青" in app.context_builder.build_system()
    finally:
        app.shutdown()
        qapp.processEvents()


# ---- 「人设」页 ----


def test_persona_page_saves_naming_switches_and_creates(tmp_path, qapp):
    home, settings = _settings(tmp_path)
    reloads = []
    page = PersonaPage(
        characters_dir=settings.characters_dir,
        data_dir=settings.data_dir,
        current="example",
        backup_dir=settings.data_dir / "backups" / "characters",
        on_saved=lambda: reloads.append(1) or None,
        open_folder=lambda _path: None,
    )
    assert page.name_edit.text() == "小满" and page.user_name_edit.text() == "阿青"

    page.user_name_edit.setText("你")
    page.save_naming()
    assert "没有保存" in page.status.text() and not reloads

    page.user_name_edit.setText("[测试]阿B")
    page.save_naming()
    assert reloads == [1]
    assert read_persona(settings.characters_dir / "example" / "persona.toml").user_name == "[测试]阿B"
    assert list((settings.data_dir / "backups" / "characters").iterdir())

    page.new_name.setText("[测试]阿檀")
    page.new_id.setText("atan")
    page.create_new()
    assert (settings.characters_dir / "atan" / "identity.md").is_file()
    assert page.use_button.isEnabled()
    page.use_selected()
    assert json.loads((settings.data_dir / CHOICE_FILE).read_text(encoding="utf-8")) == {"character": "atan"}
    assert "重新启动后换成「atan」" in page.current_label.text()


def test_switching_persona_keeps_memories_apart(tmp_path, qapp):
    home, settings = _settings(tmp_path)
    from dataclasses import replace

    settings = replace(settings, app=settings.app.model_copy(update={
        "autonomy": settings.app.autonomy.model_copy(update={"enabled": False, "wake_on_start": False}),
    }))
    create_persona(settings.characters_dir, "atan", "[测试]阿檀")

    def start() -> AtiApplication:
        app = AtiApplication(settings, qapp, use_tray=False, provider_name="mock")
        app.start()
        qapp.processEvents()
        return app

    first = start()
    first_db = first.memory_db.path
    first.shutdown()
    PersonaChoiceStore(settings.data_dir).save("atan")
    second = start()
    try:
        assert second.character_id == "atan"
        assert second.memory_db.path != first_db
        assert second.memory_db.path == settings.data_dir / "personas" / "atan" / "memory.sqlite3"
        assert second.context_builder.build_system().startswith("# 你是[测试]阿檀")
    finally:
        second.shutdown()
        qapp.processEvents()
