"""密钥读取（.env）和角色资料加载（CharacterLoader）。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ati.core.character import MAX_FILE_CHARS, CharacterError, CharacterLoader
from ati.settings.secrets import SecretStore, read_env_file

# ---------------------------------------------------------------- 密钥


def write_env(root: Path, text: str) -> Path:
    path = root / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_env_file_formats(tmp_path):
    path = write_env(
        tmp_path,
        "﻿# 注释\n"
        "\n"
        "PLAIN=abc123\n"
        "  SPACED  =  spaced value  \n"
        'DOUBLE="quoted # not a comment"\n'
        "SINGLE='single'\n"
        "export EXPORTED=exp\n"
        "TRAILING=value # 注释\n"
        "EMPTY=\n"
        "没有等号的一行\n"
        "bad name=x\n"
        "WITH_EQUALS=a=b=c\n",
    )

    assert read_env_file(path) == {
        "PLAIN": "abc123",
        "SPACED": "spaced value",
        "DOUBLE": "quoted # not a comment",
        "SINGLE": "single",
        "EXPORTED": "exp",
        "TRAILING": "value",
        "EMPTY": "",
        "WITH_EQUALS": "a=b=c",
    }


def test_missing_env_file_is_empty(tmp_path):
    assert read_env_file(tmp_path / ".env") == {}
    assert SecretStore(tmp_path, environ={}).get("ANYTHING") is None


def test_environment_variable_wins_over_env_file(tmp_path):
    write_env(tmp_path, "MY_KEY=from-file\nONLY_FILE=file-only\n")
    store = SecretStore(tmp_path, environ={"MY_KEY": "from-environment", "BLANK": "   "})

    assert store.get("MY_KEY") == "from-environment"
    assert store("ONLY_FILE") == "file-only"
    assert store.get("BLANK") is None  # 空白视为没有设置
    assert store.get("NOT_SET") is None
    assert store.get("bad name") is None and store.get("") is None


def test_env_file_is_reread_so_edits_apply_without_restart(tmp_path):
    store = SecretStore(tmp_path, environ={})
    assert store.get("LATER") is None

    write_env(tmp_path, "LATER=now-set\n")

    assert store.get("LATER") == "now-set"


def test_env_file_is_ignored_by_git(project_root):
    """真实密钥文件不能进入版本库；示例文件可以，但里面不能有密钥。"""
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", ".env"], cwd=project_root, capture_output=True
    ).returncode
    assert ignored == 0, ".env 必须被 .gitignore 忽略"

    example = read_env_file(project_root / ".env.example")
    assert example and all(value == "" for value in example.values())


# ---------------------------------------------------------------- 角色资料


def test_real_character_loads_and_is_untouched(project_root):
    """项目自带的示例人设可以加载；加载内容与文件逐字一致；没有提供的文件如实记为没有。"""
    directory = project_root / "characters" / "example"
    before = {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}

    profile = CharacterLoader(project_root / "characters").load("example")

    assert profile.character_id == "example"
    assert profile.identity is not None and profile.identity.startswith("# 你是小满")
    assert profile.persona is not None and profile.persona.user_name == "阿青"
    for filename, attr in (("biography.md", "biography"), ("relationships.md", "relationships"), ("world.md", "world")):
        if (directory / filename).exists():
            assert getattr(profile, attr) is not None
        else:
            assert getattr(profile, attr) is None and filename in profile.missing
    assert "lore.md" in profile.provided
    # 加载只读取，不创建、不修改任何文件
    assert {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()} == before


def test_all_files_are_loaded_verbatim(make_character):
    files = {
        "identity.md": "﻿  # 人格\r\n第二行\r\n\r\n",
        "biography.md": "经历 (｡･ω･｡)",
        "relationships.md": "关系",
        "world.md": "世界观",
    }
    profile = CharacterLoader(make_character(files=files)).load("tester")

    assert profile.identity == "# 人格\n第二行"  # 只去掉 BOM、统一换行、去掉首尾空白
    assert (profile.biography, profile.relationships, profile.world) == ("经历 (｡･ω･｡)", "关系", "世界观")
    assert profile.missing == ("persona.toml", "lore.md", "initial_state.json")
    assert profile.provided == ("identity.md", "biography.md", "relationships.md", "world.md")


def test_optional_files_may_be_missing_or_blank(make_character):
    characters = make_character(files={"identity.md": "人格", "world.md": "   \n\n"})

    profile = CharacterLoader(characters).load("tester")

    assert (profile.biography, profile.relationships, profile.world) == (None, None, None)
    assert profile.missing == (
        "persona.toml", "biography.md", "relationships.md", "world.md", "lore.md", "initial_state.json"
    )


@pytest.mark.parametrize("files", [{}, {"identity.md": "  \n "}, {"biography.md": "只有经历"}])
def test_identity_is_optional(make_character, files):
    """旧格式里核心人格写在 prompts/agent_system.md：没有 identity.md（或是空的）也能加载，如实记为没有提供。
    （新格式里缺了 identity.md 由拼系统提示词的地方报错，见 test_persona.py）"""
    profile = CharacterLoader(make_character(files=files)).load("tester")
    assert profile.identity is None and "identity.md" in profile.missing and "identity.md" not in profile.provided


def test_missing_character_directory(tmp_path):
    with pytest.raises(CharacterError, match="找不到角色资料目录"):
        CharacterLoader(tmp_path / "characters").load("nobody")


@pytest.mark.parametrize("bad", ["../secret", "..", "a/b", "A", "", "名字", "x" * 65, "-x"])
def test_character_id_cannot_escape_the_characters_directory(make_character, bad):
    with pytest.raises(CharacterError, match="角色名不合法"):
        CharacterLoader(make_character()).load(bad)


def test_oversized_file_is_refused_not_truncated(make_character):
    characters = make_character(files={"identity.md": "x" * (MAX_FILE_CHARS + 1)})
    with pytest.raises(CharacterError, match="过长"):
        CharacterLoader(characters).load("tester")


def test_non_utf8_file_is_refused(make_character):
    characters = make_character(files={"identity.md": "人格"})
    (characters / "tester" / "biography.md").write_bytes("经历".encode("gbk"))
    with pytest.raises(CharacterError, match="UTF-8"):
        CharacterLoader(characters).load("tester")


def test_initial_state_is_validated(make_character):
    characters = make_character(files={"identity.md": "人格"})
    state_file = characters / "tester" / "initial_state.json"
    state = {
        "character_id": "tester",
        "active_body": "terminal",
        "current_activity": None,
        "current_focus": [],
        "pending_intentions": [],
        "recent_experiences": [],
        "known_capabilities": ["type_text", "wait"],
        "last_interaction_at": None,
        "next_wake_at": None,
        "self_notes": [],
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")

    profile = CharacterLoader(characters).load("tester")

    assert profile.initial_state.known_capabilities == ("type_text", "wait")
    assert "initial_state.json" in profile.provided


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("{不是 json", "不是合法的 JSON"),
        ("[]", "内容不合法"),
        ('{"character_id": "tester", "permissions": "all"}', "permissions"),  # 不认识的字段
        ('{"character_id": "someone_else"}', "不一致"),
        ('{"active_body": "terminal"}', "character_id"),
    ],
)
def test_bad_initial_state_is_an_error_not_ignored(make_character, content, expected):
    characters = make_character(files={"identity.md": "人格"})
    (characters / "tester" / "initial_state.json").write_text(content, encoding="utf-8")

    with pytest.raises(CharacterError, match=expected):
        CharacterLoader(characters).load("tester")


def test_loader_never_writes(make_character):
    characters = make_character()
    before = sorted(path.name for path in (characters / "tester").iterdir())

    CharacterLoader(characters).load("tester")

    assert sorted(path.name for path in (characters / "tester").iterdir()) == before
