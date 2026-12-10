"""各项用途的模型选择：校验、保存、叠加到 models.toml 之上，以及把密钥写进 .env。"""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from ati.llm import LLMProviderError, MockProvider, base_url_of, create_provider, key_variable
from ati.settings import ConfigError, ModelsConfig, ProviderConfig, SettingsManager
from ati.settings.manager import MODEL_ROLE_KEYS, MODEL_ROLES, RoleChoice, model_role
from ati.settings.model_choices import (
    FILENAME,
    ModelChoices,
    ModelChoiceStore,
    apply_choices,
    dump_toml,
    parse_choices,
)
from ati.settings.secrets import (
    SecretError,
    SecretStore,
    check_secret_value,
    mask_secret,
    set_env_value,
)

KEY = "sk-test-0123456789abcdef"


def base_models() -> ModelsConfig:
    return ModelsConfig(
        active="mock",
        providers={
            "mock": ProviderConfig(type="mock", model="mock-echo"),
            "one": ProviderConfig(
                type="api", model="one-default", base_url="https://one.example/v1", api_key_env="ONE_KEY"
            ),
            "two": ProviderConfig(type="api", model="two-default", base_url="https://two.example/v1"),
            "claude": ProviderConfig(type="anthropic", model="claude-test"),
            "local": ProviderConfig(type="ollama", model="local-model"),
        },
    )


# ---- 用途 ----


def test_roles_are_described_honestly():
    assert MODEL_ROLE_KEYS == ("chat", "memory", "reflection", "embedding", "web", "learning", "vision", "listening")
    in_use = {role.key for role in MODEL_ROLES if role.in_use}
    assert in_use == {"chat", "memory", "reflection", "embedding", "web", "learning", "vision", "listening"}  # P9 向量；P12 网页摘录；P13 自主学习；P17 看图；1.22.0 听歌
    assert "不会被调用" not in model_role("embedding").note and "按意思" in model_role("embedding").note
    for role in MODEL_ROLES:
        if not role.in_use:
            assert "不会被调用" in role.note or "还没有开发" in role.note


def test_chat_falls_back_to_active_when_nothing_is_chosen():
    models = base_models()
    assert models.chat_provider == "mock" and models.role_provider("chat") == "mock"
    assert models.role_provider("embedding") is None and models.role_model("embedding") == ""
    assert models.role_model("chat") == "mock-echo"


def test_each_role_can_use_its_own_service_and_model():
    models = base_models().model_copy(
        update={
            "roles": {
                "chat": RoleChoice(provider="one", model="one-big"),
                "memory": RoleChoice(provider="two"),
                "embedding": RoleChoice(provider="one", model="one-embed"),
            }
        }
    )
    models = ModelsConfig.model_validate(models.model_dump())
    assert models.chat_provider == "one" and models.role_model("chat") == "one-big"
    assert models.role_model("memory") == "two-default"  # 没有单独选模型：用这个服务自己的
    assert models.role_model("embedding") == "one-embed"
    assert models.role_provider("reflection") is None
    # 对话单独选的模型只影响对话，不影响别的用途和这个服务本身的默认值
    assert models.resolved("one").model == "one-big"
    assert models.resolved("one", "memory").model == "one-default"
    assert models.providers["one"].model == "one-default"


@pytest.mark.parametrize(
    ("roles", "expected"),
    [
        ({"chat": {"provider": "nobody"}}, "不在 providers 中"),
        ({"painting": {"provider": "one"}}, "不认识的用途"),
        ({"embedding": {"provider": "claude", "model": "x"}}, "不能提供向量模型"),
        ({"embedding": {"provider": "mock", "model": "x"}}, "不能提供向量模型"),
        ({"chat": {"provider": "one", "colour": "red"}}, "Extra inputs"),
    ],
)
def test_bad_role_choices_are_rejected(roles, expected):
    data = base_models().model_dump()
    data["roles"] = roles
    with pytest.raises(ValueError, match=expected):
        ModelsConfig.model_validate(data)


def test_provider_labels_and_suggestions_are_not_backend_options():
    config = ProviderConfig(type="api", model="m", label="某服务", models=["m", "n"], base_url="https://x.example/v1")
    assert config.options() == {"base_url": "https://x.example/v1"}
    provider = create_provider(ModelsConfig(active="x", providers={"x": config}))
    assert provider.model == "m"


def test_create_provider_uses_the_role_choice():
    data = base_models().model_dump()
    data["roles"] = {"chat": {"provider": "two", "model": "two-big"}, "memory": {"provider": "two"}}
    models = ModelsConfig.model_validate(data)
    assert create_provider(models).model == "two-big"  # 不指定名称：对话选定的后端和模型
    assert create_provider(models, "two").model == "two-big"
    assert create_provider(models, role="memory").model == "two-default"
    assert create_provider(models, "two", model="two-other").model == "two-other"
    assert isinstance(create_provider(models, "mock"), MockProvider)
    with pytest.raises(LLMProviderError, match="没有名为"):
        create_provider(models, "nobody")


def test_key_variable_and_address_of_each_backend_type():
    models = base_models()
    assert key_variable(models.providers["one"]) == "ONE_KEY"
    assert key_variable(models.providers["two"]) == ""  # 没有配置密钥变量的在线服务不需要密钥
    assert key_variable(models.providers["claude"]) == "ANTHROPIC_API_KEY"
    assert key_variable(models.providers["local"]) == "" and key_variable(models.providers["mock"]) == ""
    assert base_url_of(models.providers["one"]) == "https://one.example/v1"
    assert base_url_of(models.providers["claude"]) == "https://api.anthropic.com"
    assert base_url_of(models.providers["local"]) == "http://127.0.0.1:11434"
    assert base_url_of(models.providers["mock"]) == ""


# ---- 保存的选择 ----


def test_choices_round_trip_through_the_file(tmp_path: Path):
    store = ModelChoiceStore(tmp_path / "data")
    assert store.read() == ModelChoices()  # 文件不存在：没有任何选择
    choices = (
        ModelChoices()
        .with_role("chat", "one", " one-big ")
        .with_role("embedding", "one", "embed/模型 \"v2\"")
        .with_role("memory", "two")
        .with_provider_option("one", "base_url", "https://proxy.example/v1")
    )
    store.write(choices)

    assert store.path == tmp_path / "data" / FILENAME
    text = store.path.read_text(encoding="utf-8")
    assert text.startswith("# ") and "密钥不在这里" in text
    assert store.read() == choices
    assert store.read().roles["chat"].model == "one-big"  # 首尾空白去掉了
    data = tomllib.loads(text)
    assert data["roles"]["memory"] == {"provider": "two"}  # 没有单独选模型时不写 model
    assert not (tmp_path / "data" / (FILENAME + ".tmp")).exists()


def test_choices_can_be_removed_again(tmp_path: Path):
    choices = ModelChoices().with_role("memory", "two").with_provider_option("one", "base_url", "https://p.example")
    choices = choices.without_role("memory").without_provider_option("one", "base_url")
    assert choices == ModelChoices() and choices.to_dict() == {}
    store = ModelChoiceStore(tmp_path)
    store.write(choices)
    assert store.read() == ModelChoices()


def test_applying_choices_overrides_the_base_config():
    base = base_models()
    choices = (
        ModelChoices()
        .with_role("chat", "one", "one-big")
        .with_provider_option("one", "base_url", "https://proxy.example/v1")
    )
    models = apply_choices(base, choices)
    assert models.chat_provider == "one" and models.role_model("chat") == "one-big"
    assert base_url_of(models.providers["one"]) == "https://proxy.example/v1"
    assert key_variable(models.providers["one"]) == "ONE_KEY"  # 没有改写的选项保持原样
    assert base.chat_provider == "mock"  # 原来的配置对象没有被改动
    assert apply_choices(base, ModelChoices()) is base


def test_stale_or_invalid_choices_are_reported_clearly(tmp_path: Path):
    base = base_models()
    with pytest.raises(ConfigError, match="models.toml 里没有它"):
        apply_choices(base, ModelChoices().with_provider_option("gone", "base_url", "https://x.example"))
    with pytest.raises(ConfigError, match="合不到一起.*不在 providers 中"):
        apply_choices(base, ModelChoices().with_role("chat", "gone"))
    with pytest.raises(ConfigError, match="不认识这些用途"):
        parse_choices({"roles": {"painting": {"provider": "one"}}})
    with pytest.raises(ConfigError, match="内容不合法"):
        parse_choices({"active": "one"})

    store = ModelChoiceStore(tmp_path)
    store.path.write_text("roles = [不是合法的 TOML", encoding="utf-8")
    with pytest.raises(ConfigError, match="无法读取.*可以删除这个文件"):
        store.read()


def test_a_key_pasted_into_the_choices_file_is_refused_without_echoing_it():
    with pytest.raises(ConfigError) as caught:
        parse_choices({"providers": {"one": {"api_key": KEY}}})
    assert "只能写 base_url" in str(caught.value) and KEY not in str(caught.value)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"a": 1, "b": 2.5, "c": True, "d": "文字 \"引号\" \\ 反斜杠\n换行"},
        {"top": "x", "table": {"inner": {"deep": "v"}, "list": ["a", "b"]}},
        {"quoted key": {"a.b": "c"}, "empty": {}},
    ],
)
def test_written_toml_reads_back_identically(data):
    assert tomllib.loads(dump_toml(data)) == data


def test_settings_manager_merges_saved_choices(temp_home: Path):
    manager = SettingsManager(temp_home)
    plain = manager.load()
    assert plain.models.chat_provider == "mock" and plain.base_models == plain.models

    store = ModelChoiceStore(plain.data_dir)
    store.write(ModelChoices().with_role("chat", "ollama", "some-local-model"))
    merged = manager.load()
    assert merged.models.chat_provider == "ollama" and merged.models.role_model("chat") == "some-local-model"
    assert merged.base_models is not None and merged.base_models.chat_provider == "mock"
    assert manager.load(user_choices=False).models.chat_provider == "mock"

    store.path.write_text('[roles.chat]\nprovider = "deleted-backend"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="可以删除这个文件"):
        manager.load()
    assert manager.load(user_choices=False).models.chat_provider == "mock"  # 不看保存的选择时仍然能读


def test_shipped_backends_have_labels_and_valid_suggestions(project_root: Path):
    providers = SettingsManager(project_root).load(user_choices=False).models.providers
    for name, config in providers.items():
        assert config.label, f"{name} 没有 label"
        assert "label" not in config.options() and "models" not in config.options()
        if config.models:
            assert config.model in config.models, f"{name} 的默认模型不在备选名称里"
            assert len(set(config.models)) == len(config.models)


# ---- 把密钥写进 .env ----


def test_secret_is_saved_and_found_again(tmp_path: Path):
    store = SecretStore(tmp_path, environ={})
    assert store.source("ONE_KEY") is None
    store.set("ONE_KEY", f"  {KEY}\n")
    assert store.get("ONE_KEY") == KEY and store.source("ONE_KEY") == "file"
    assert (tmp_path / ".env").read_text(encoding="utf-8") == f"ONE_KEY={KEY}\n"
    assert not (tmp_path / ".env.tmp").exists()


def test_saving_a_secret_leaves_everything_else_untouched(tmp_path: Path):
    original = "# 我的密钥\r\nOTHER=keep-me\r\n\r\nexport ONE_KEY=old-value\r\n# 结尾的注释\r\n"
    (tmp_path / ".env").write_bytes(original.encode("utf-8"))
    store = SecretStore(tmp_path, environ={})
    store.set("ONE_KEY", KEY)
    store.set("NEW_KEY", "new-value-123")

    text = (tmp_path / ".env").read_bytes().decode("utf-8")
    assert text == (
        f"# 我的密钥\r\nOTHER=keep-me\r\n\r\nONE_KEY={KEY}\r\n# 结尾的注释\r\nNEW_KEY=new-value-123\r\n"
    )
    assert store.get("OTHER") == "keep-me" and store.get("ONE_KEY") == KEY and store.get("NEW_KEY") == "new-value-123"


def test_set_env_value_handles_edge_cases():
    assert set_env_value("", "A", "1") == "A=1\n"
    assert set_env_value("B=2", "A", "1") == "B=2\nA=1\n"
    assert set_env_value("A=\nB=2\n", "A", "1") == "A=1\nB=2\n"
    assert set_env_value("A=x\nA=y\n", "A", "1") == "A=1\nA=1\n"  # 重复的行全部改掉，不留下互相矛盾的值
    assert set_env_value("#A=x\nAB=y\n", "A", "1") == "#A=x\nAB=y\nA=1\n"  # 注释和名字相近的行不受影响


def test_removing_a_secret(tmp_path: Path):
    store = SecretStore(tmp_path, environ={})
    store.remove("ONE_KEY")  # 没有 .env：什么都不做，也不创建文件
    assert not (tmp_path / ".env").exists()
    (tmp_path / ".env").write_text(f"OTHER=keep\nONE_KEY={KEY}\n", encoding="utf-8")
    store.remove("ONE_KEY")
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "OTHER=keep\nONE_KEY=\n"
    assert store.get("ONE_KEY") is None and store.source("ONE_KEY") is None and store.get("OTHER") == "keep"


def test_environment_variable_takes_priority_and_is_reported(tmp_path: Path):
    store = SecretStore(tmp_path, environ={"ONE_KEY": "from-environment"})
    store.set("ONE_KEY", KEY)
    assert store.source("ONE_KEY") == "env" and store.get("ONE_KEY") == "from-environment"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", "空的"),
        ("   ", "空的"),
        ("sk-abc def", "空格或换行"),
        ("sk-abc\nSECOND=line", "空格或换行"),
        ("sk-abc\x00def", "空格或换行"),
        ('"sk-abcdef"', "引号"),
        ("x" * 600, "太长"),
    ],
)
def test_malformed_secrets_are_refused_without_echoing_them(tmp_path: Path, value, expected):
    store = SecretStore(tmp_path, environ={})
    with pytest.raises(SecretError, match=expected) as caught:
        store.set("ONE_KEY", value)
    if value.strip():
        assert value.strip() not in str(caught.value)
    assert not (tmp_path / ".env").exists()


def test_bad_variable_names_and_unreadable_files(tmp_path: Path):
    store = SecretStore(tmp_path, environ={})
    with pytest.raises(SecretError, match="变量名不合法"):
        store.set("NOT A NAME", KEY)
    assert store.source("NOT A NAME") is None
    (tmp_path / ".env").write_bytes("ONE_KEY=旧的\n".encode("gbk"))
    with pytest.raises(SecretError, match="不是 UTF-8"):
        store.set("ONE_KEY", KEY)
    assert (tmp_path / ".env").read_bytes() == "ONE_KEY=旧的\n".encode("gbk")  # 读不懂的文件原样留着


def test_secret_checks_and_mask():
    assert check_secret_value(f" {KEY} ") == KEY
    assert check_secret_value("abc==") == "abc=="  # 密钥里可以有等号
    assert mask_secret(KEY) == "····cdef" and KEY[:8] not in mask_secret(KEY)
    assert mask_secret("short") == "····"  # 太短的密钥连最后几位也不显示
