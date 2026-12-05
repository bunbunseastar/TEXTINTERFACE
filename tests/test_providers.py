"""模型后端：Mock Provider 和按配置创建后端。Ollama / 在线 API 的测试在 test_http_providers.py。"""
from __future__ import annotations

import json
import socket
import time

import pytest
from pydantic import ValidationError

from ati.llm import (
    CancelToken,
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMRequest,
    MockProvider,
    create_provider,
)
from ati.llm.mock_provider import MOCK_TAG
from ati.settings import ModelsConfig, ProviderConfig, SettingsManager


def request(*contents: str) -> LLMRequest:
    return LLMRequest(messages=[LLMMessage(role="user", content=c) for c in contents])


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch):
    """任何建立网络连接的尝试都会让测试失败。"""

    def refuse(*args, **kwargs):
        raise AssertionError("Mock Provider 不应访问网络")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def test_mock_returns_test_data_without_network(no_network):
    provider = MockProvider()

    response = provider.generate(request("你好"))

    assert isinstance(provider, LLMProvider)
    assert provider.requires_network is False
    assert response.text.startswith(MOCK_TAG)
    assert response.provider == "mock"
    assert response.model == "mock-echo"
    assert response.usage is not None and response.usage.total_tokens > 0
    assert response.raw == {"mock": True, "call_index": 0}


def test_mock_echoes_last_message_by_default():
    provider = MockProvider()
    response = provider.generate(request("第一条", "中文 English (｡･ω･｡)\n第二行"))
    assert response.text == f"{MOCK_TAG} #1 回显：中文 English (｡･ω･｡)\n第二行"


def test_mock_latency_simulates_slow_model():
    import time

    provider = MockProvider(latency_ms=120)
    started = time.monotonic()
    provider.generate(request("x"))
    assert time.monotonic() - started >= 0.1


@pytest.mark.parametrize("bad", [-1, 10**9, "100", 1.5, True])
def test_mock_rejects_bad_latency(bad):
    with pytest.raises(LLMProviderError):
        MockProvider(latency_ms=bad)


def test_create_provider_passes_latency():
    models = ModelsConfig(providers={"mock": ProviderConfig(type="mock", latency_ms=5)})
    assert create_provider(models)._latency_ms == 5


def test_mock_is_deterministic():
    first = [MockProvider().generate(request("a", "bc")).text for _ in range(2)]
    assert first[0] == first[1]


def test_mock_counts_calls():
    provider = MockProvider()
    texts = [provider.generate(request("x")).text for _ in range(3)]

    assert provider.call_count == 3
    assert len(set(texts)) == 3  # 每次调用的序号不同


def test_mock_cycles_through_configured_responses():
    provider = MockProvider(responses=["一", "二"])
    texts = [provider.generate(request("x")).text for _ in range(5)]
    assert texts == ["一", "二", "一", "二", "一"]


def test_mock_handles_unicode():
    provider = MockProvider(responses=["中文 English (｡･ω･｡) :)\n第二行"])
    assert provider.generate(request("ಠ_ಠ")).text == "中文 English (｡･ω･｡) :)\n第二行"


@pytest.mark.parametrize("bad", [[], "不是列表", [1, 2]])
def test_mock_rejects_bad_responses(bad):
    with pytest.raises(LLMProviderError):
        MockProvider(responses=bad)


def test_request_requires_messages():
    with pytest.raises(ValidationError):
        LLMRequest(messages=[])


def test_create_provider_from_real_config(project_root, no_network):
    settings = SettingsManager(project_root).load(user_choices=False)

    provider = create_provider(settings.models)

    assert isinstance(provider, MockProvider)
    assert provider.generate(request("ping")).text.startswith(MOCK_TAG)


def test_create_provider_passes_options():
    models = ModelsConfig(
        active="mock",
        providers={"mock": ProviderConfig(type="mock", model="m", responses=["固定测试数据"])},
    )
    provider = create_provider(models)

    assert provider.model == "m"
    assert provider.generate(request("x")).text == "固定测试数据"


def test_create_provider_rejects_unknown_option():
    models = ModelsConfig(providers={"mock": ProviderConfig(type="mock", api_key="x")})
    with pytest.raises(LLMProviderError, match="api_key"):
        create_provider(models)


def test_unknown_backend_type_is_an_error_not_a_fallback():
    models = ModelsConfig(active="x", providers={"x": ProviderConfig(type="telepathy")})
    with pytest.raises(LLMProviderError, match="telepathy"):
        create_provider(models)


def test_mock_wraps_echo_as_type_text_when_structured_output_is_requested():
    """请求结构化输出时，测试后端返回的格式和真实模型应当返回的一样。"""
    provider = MockProvider()
    structured = LLMRequest(
        messages=[LLMMessage(role="user", content="程序组装的整段上下文")],
        response_schema={"type": "object"},
        trace={"user_text": "用户原话"},
    )

    response = provider.generate(structured)

    assert json.loads(response.text) == {
        "actions": [{"action": "type_text", "params": {"text": f"{MOCK_TAG} #1 回显：用户原话"}}]
    }
    assert response.structured_mode == "none"


def test_mock_returns_json_test_data_untouched():
    """以 { 开头的自定义测试数据视为模型的原始输出，用来模拟各种模型行为。"""
    raw = '{"actions": []}'
    provider = MockProvider(responses=[raw, "普通文字"])
    structured = LLMRequest(messages=[LLMMessage(role="user", content="x")], response_schema={"type": "object"})

    assert provider.generate(structured).text == raw
    assert json.loads(provider.generate(structured).text)["actions"][0]["params"]["text"] == "普通文字"


def test_mock_latency_can_be_cancelled():
    provider = MockProvider(latency_ms=5000)
    token = CancelToken()
    token.cancel()

    started = time.monotonic()
    with pytest.raises(LLMProviderError) as caught:
        provider.generate(request("x"), token)

    assert caught.value.kind == "cancelled" and time.monotonic() - started < 1


def test_unknown_provider_name():
    with pytest.raises(LLMProviderError, match="nope"):
        create_provider(ModelsConfig(), name="nope")
