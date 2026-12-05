"""「检查模型」：连接测试的各种结果都要用大白话说清楚，并且不泄露密钥。"""
from __future__ import annotations

from pathlib import Path

from fake_llm_server import Reply, anthropic_error, anthropic_reply, ollama_reply, openai_reply

from ati.dev.check_model import ADVICE, EXIT_CHECK_FAILED, EXIT_OK, check_model
from ati.settings import AppConfig, ModelsConfig, ProviderConfig, Settings

TEST_KEY = "sk-test-0123456789abcdefghij"


def secrets(name: str) -> str | None:
    return TEST_KEY if name == "ATI_TEST_KEY" else None


def run(tmp_path: Path, config: ProviderConfig, name: str | None = None) -> tuple[int, str]:
    settings = Settings(
        root=tmp_path,
        app=AppConfig(),
        models=ModelsConfig(active="target", providers={"target": config}),
    )
    lines: list[str] = []
    code = check_model(settings, secrets, name, out=lines.append)
    return code, "\n".join(lines)


def ollama(url: str) -> ProviderConfig:
    return ProviderConfig(type="ollama", model="test-model", base_url=url, timeout_seconds=5)


def online(url: str) -> ProviderConfig:
    return ProviderConfig(
        type="api",
        model="test-model",
        base_url=url + "/v1",
        api_key_env="ATI_TEST_KEY",
        timeout_seconds=5,
        use_system_proxy=False,
    )


def claude(url: str) -> ProviderConfig:
    return ProviderConfig(
        type="anthropic", model="claude-test", base_url=url, api_key_env="ATI_TEST_KEY", timeout_seconds=5
    )


def test_working_claude_backend(tmp_path, fake_server):
    fake_server.add(anthropic_reply('{"actions": []}', thinking=True))

    code, text = run(tmp_path, claude(fake_server.url))

    assert code == EXIT_OK
    assert "anthropic / claude-test" in text and "这个后端可以使用" in text
    assert "结构化输出方式：json_schema" in text
    body = fake_server.received[0].body
    variants = body["output_config"]["format"]["schema"]["properties"]["actions"]["items"]["anyOf"]
    assert len(variants) == 19  # 14 个身体动作、2 个感知动作和 3 个记忆动作都以严格写法列出


def test_claude_out_of_credit_is_explained(tmp_path, fake_server):
    fake_server.add(anthropic_error(402, "billing_error", "Your credit balance is too low"))

    code, text = run(tmp_path, claude(fake_server.url))

    assert code == EXIT_CHECK_FAILED
    assert "余额不足" in text and ADVICE["billing"] in text
    assert TEST_KEY not in text


def test_mock_backend_is_clearly_labelled(tmp_path):
    code, text = run(tmp_path, ProviderConfig(type="mock"))

    assert code == EXIT_OK
    assert "模型后端：target" in text
    assert "这是测试后端，不是真实模型" in text and "这个后端可以使用" in text


def test_working_ollama_backend(tmp_path, fake_server):
    fake_server.add(ollama_reply('{"actions": []}'))

    code, text = run(tmp_path, ollama(fake_server.url))

    assert code == EXIT_OK
    assert "[成功] 已连上" in text and "结构化输出方式：json_schema" in text
    assert "用量：输入 12 / 输出 7 tokens" in text
    assert "模型按动作协议返回了 JSON（0 个动作）" in text


def test_the_test_request_contains_no_character_material(tmp_path, fake_server, project_root):
    """连接测试不是角色对话：角色资料不会被发出去。"""
    fake_server.add(openai_reply('{"actions": []}'))

    code, _text = run(tmp_path, online(fake_server.url))

    assert code == EXIT_OK
    sent = "\n".join(message["content"] for message in fake_server.received[0].body["messages"])
    assert "连接测试" in sent
    for path in (project_root / "characters" / "example" / "identity.md", project_root / "src" / "ati" / "builtin_prompts" / "system.md"):
        material = path.read_text(encoding="utf-8")
        assert material.strip()[:40] not in sent
    assert len(sent) < 300


def test_wrong_key_is_explained_without_showing_the_key(tmp_path, fake_server):
    fake_server.add(Reply(401, {"error": {"message": f"Incorrect API key provided: {TEST_KEY}"}}))

    code, text = run(tmp_path, online(fake_server.url))

    assert code == EXIT_CHECK_FAILED
    assert "[失败]" in text and ADVICE["auth"] in text
    assert TEST_KEY not in text
    assert len(fake_server.received) == 1  # 只测试一次，不重试


def test_missing_key_is_reported_before_any_request(tmp_path, fake_server):
    config = online(fake_server.url).model_copy(update={"api_key_env": "ATI_NOT_SET"})

    code, text = run(tmp_path, config)

    assert code == EXIT_CHECK_FAILED
    assert "无法创建这个后端" in text and "没有找到密钥" in text
    assert fake_server.received == []


def test_wrong_model_name(tmp_path, fake_server):
    fake_server.add(Reply(404, {"error": "model 'test-model' not found"}))

    code, text = run(tmp_path, ollama(fake_server.url))

    assert code == EXIT_CHECK_FAILED
    assert "ollama pull test-model" in text and ADVICE["http"] in text


def test_service_not_running(tmp_path, fake_server):
    url = fake_server.url
    fake_server.close()  # 这个端口上已经没有服务

    config = ProviderConfig(type="ollama", model="test-model", base_url=url, timeout_seconds=1)
    code, text = run(tmp_path, config)

    assert code == EXIT_CHECK_FAILED
    assert "无法连接" in text and ADVICE["connection"] in text


def test_model_that_ignores_the_protocol_is_flagged(tmp_path, fake_server):
    fake_server.default = ollama_reply("好的！这是你要的 JSON。")  # 每一种结构化方式下都不听话

    code, text = run(tmp_path, ollama(fake_server.url))

    assert code == EXIT_CHECK_FAILED
    assert "[成功] 已连上" in text  # 连接本身是通的
    assert "[注意] 模型返回的内容不符合动作协议" in text and "连接本身没有问题" in text


def test_unknown_backend_name(tmp_path):
    code, text = run(tmp_path, ProviderConfig(type="mock"), name="没有这个后端")

    assert code == EXIT_CHECK_FAILED
    assert "模型后端：没有这个后端" in text and "无法创建这个后端" in text
