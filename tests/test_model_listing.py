"""向服务端询问「现在可以使用哪些模型」，以及用指定的模型名称做连接测试。

对面是本机模拟的服务（fake_llm_server.py），它按各家接口的格式应答；不连接任何真实服务。
"""
from __future__ import annotations

import threading
import time

import pytest
from fake_llm_server import (
    Reply,
    anthropic_error,
    anthropic_models_reply,
    anthropic_reply,
    ollama_tags_reply,
    openai_models_reply,
    openai_reply,
)

from ati.dev.check_model import EXIT_CHECK_FAILED, EXIT_OK, check_models_config
from ati.llm import CancelToken, LLMProviderError, MockProvider, list_models
from ati.llm.http import get_json
from ati.settings import ModelsConfig, ProviderConfig

KEY = "sk-test-0123456789abcdef"
DECISION = '{"actions": []}'


def secrets(name: str) -> str | None:
    return {"TEST_KEY": KEY}.get(name)


def models(url: str, **providers: ProviderConfig) -> ModelsConfig:
    defaults = {
        "online": ProviderConfig(type="api", model="default-model", base_url=f"{url}/v1", api_key_env="TEST_KEY"),
        "claude": ProviderConfig(type="anthropic", model="claude-test", base_url=url, api_key_env="TEST_KEY"),
        "local": ProviderConfig(type="ollama", model="local-model", base_url=url),
        "mock": ProviderConfig(type="mock", model="mock-echo"),
    }
    defaults.update(providers)
    return ModelsConfig(active="mock", providers=defaults)


# ---- GET ----


def test_get_json_sends_a_get_without_a_body(fake_server):
    fake_server.add(Reply(200, {"ok": True}))
    assert get_json(f"{fake_server.url}/v1/models?limit=5", headers={"X-Test": "1"}) == {"ok": True}
    request = fake_server.received[0]
    assert request.method == "GET" and request.path == "/v1/models?limit=5"
    assert request.headers["x-test"] == "1" and "content-type" not in request.headers
    assert request.body == {}


def test_get_json_reports_errors_like_post(fake_server):
    fake_server.add(Reply(401, {"error": {"message": f"bad key {KEY}"}}))
    with pytest.raises(LLMProviderError) as caught:
        get_json(f"{fake_server.url}/models", secrets=(KEY,))
    assert caught.value.kind == "auth" and KEY not in str(caught.value)


def test_get_json_can_be_cancelled(fake_server):
    fake_server.add(Reply(200, {"ok": True}, delay=5))
    cancel = CancelToken()
    threading.Timer(0.2, cancel.cancel).start()
    started = time.monotonic()
    with pytest.raises(LLMProviderError) as caught:
        get_json(f"{fake_server.url}/models", cancel=cancel, timeout=10)
    assert caught.value.kind == "cancelled" and time.monotonic() - started < 3


# ---- 各种后端的模型列表 ----


def test_online_service_model_list(fake_server):
    fake_server.add(openai_models_reply("model-b", "model-a", "model-b", "embed-1"))
    names = list_models(models(fake_server.url), "online", secrets=secrets)
    assert names == ["model-b", "model-a", "embed-1"]  # 保持服务端的顺序，去掉重复的
    request = fake_server.received[0]
    assert request.method == "GET" and request.path == "/v1/models"
    assert request.headers["authorization"] == f"Bearer {KEY}"


def test_model_list_does_not_need_a_configured_model(fake_server):
    """还没有选模型的服务也能询问列表（给向量模型选名字时正是这种情况）。"""
    fake_server.add(openai_models_reply("only-one"))
    config = ProviderConfig(type="api", base_url=f"{fake_server.url}/v1")
    assert list_models(models(fake_server.url, blank=config), "blank") == ["only-one"]
    assert "authorization" not in fake_server.received[0].headers  # 没有配置密钥变量：不发送授权头


def test_local_model_list(fake_server):
    fake_server.add(ollama_tags_reply("qwen3:8b", "bge-m3:latest"))
    assert list_models(models(fake_server.url), "local") == ["qwen3:8b", "bge-m3:latest"]
    assert fake_server.received[0].method == "GET" and fake_server.received[0].path == "/api/tags"


def test_claude_model_list(fake_server):
    fake_server.add(anthropic_models_reply("claude-big", "claude-small"))
    assert list_models(models(fake_server.url), "claude", secrets=secrets) == ["claude-big", "claude-small"]
    request = fake_server.received[0]
    assert request.method == "GET" and request.path.startswith("/v1/models")
    assert request.headers["x-api-key"] == KEY and "authorization" not in request.headers


def test_mock_lists_only_itself():
    assert list_models(models("http://127.0.0.1:9"), "mock") == ["mock-echo"]
    assert MockProvider().list_models() == ["mock-echo"]


@pytest.mark.parametrize(
    ("backend", "reply", "kind"),
    [
        ("online", Reply(401, {"error": {"message": f"invalid key {KEY}"}}), "auth"),
        ("online", Reply(404, {"error": "no such route"}), "http"),
        ("online", Reply(200, {"error": {"message": f"denied {KEY}", "code": 403}}), "auth"),
        ("online", Reply(200, {"unexpected": []}), "invalid_response"),
        ("online", Reply(200, "<html>登录页</html>", content_type="text/html"), "invalid_response"),
        ("local", Reply(200, {"models": "不是列表"}), "invalid_response"),
        ("claude", anthropic_error(401, "authentication_error", f"invalid x-api-key {KEY}"), "auth"),
    ],
)
def test_model_list_failures_are_classified_and_never_leak_the_key(fake_server, backend, reply, kind):
    fake_server.add(reply)
    with pytest.raises(LLMProviderError) as caught:
        list_models(models(fake_server.url), backend, secrets=secrets)
    assert caught.value.kind == kind
    assert KEY not in str(caught.value)


def test_model_list_without_key_or_service():
    config = models("http://127.0.0.1:9")
    with pytest.raises(LLMProviderError, match="没有找到密钥"):
        list_models(config, "online", secrets=lambda name: None)
    with pytest.raises(LLMProviderError, match="没有名为"):
        list_models(config, "nobody")
    with pytest.raises(LLMProviderError) as caught:
        list_models(config, "local")
    assert caught.value.kind == "connection" and "Ollama 是否已经启动" in str(caught.value)


@pytest.mark.parametrize("backend", ["online", "claude"])
def test_model_list_can_be_cancelled(fake_server, backend):
    fake_server.add(Reply(200, {"data": []}, delay=5))
    cancel = CancelToken()
    threading.Timer(0.3, cancel.cancel).start()
    started = time.monotonic()
    with pytest.raises(LLMProviderError) as caught:
        list_models(models(fake_server.url), backend, secrets=secrets, cancel=cancel)
    assert caught.value.kind == "cancelled" and time.monotonic() - started < 4


# ---- 用指定的模型名称做连接测试 ----


def test_check_uses_the_given_model_name(fake_server):
    fake_server.add(openai_reply(DECISION))
    lines: list[str] = []
    code = check_models_config(models(fake_server.url), secrets, "online", lines.append, model="picked-model")
    assert code == EXIT_OK and "这个后端可以使用。" in lines
    assert fake_server.received[0].body["model"] == "picked-model"
    assert any("picked-model" in line for line in lines)


def test_check_uses_the_chat_choice_by_default(fake_server):
    fake_server.add(anthropic_reply(DECISION))
    data = models(fake_server.url).model_dump()
    data["roles"] = {"chat": {"provider": "claude", "model": "claude-chosen"}}
    lines: list[str] = []
    assert check_models_config(ModelsConfig.model_validate(data), secrets, out=lines.append) == EXIT_OK
    assert lines[0] == "模型后端：claude"
    assert fake_server.received[0].body["model"] == "claude-chosen"


def test_check_can_be_cancelled(fake_server):
    fake_server.add(openai_reply(DECISION, delay=5))
    cancel = CancelToken()
    threading.Timer(0.3, cancel.cancel).start()
    lines: list[str] = []
    started = time.monotonic()
    code = check_models_config(models(fake_server.url), secrets, "online", lines.append, cancel=cancel)
    assert code == EXIT_CHECK_FAILED and lines[-1] == "测试已取消。"
    assert time.monotonic() - started < 4
