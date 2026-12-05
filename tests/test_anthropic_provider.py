"""Anthropic Provider（Claude 原生接口，使用 Anthropic 官方 SDK）。

用本机的模拟服务按 Claude Messages 接口的格式应答（流式），由真正的官方 SDK 发出请求、解析应答。
这里没有任何真实模型参与，也不会连接 Anthropic 的服务器。
"""
from __future__ import annotations

import sys
import threading
import time

import pytest
from fake_llm_server import (
    SSE_CONTENT_TYPE,
    Reply,
    anthropic_error,
    anthropic_events,
    anthropic_reply,
    anthropic_stalled_reply,
)

from ati.actions import ACTION_NAMES, build_default_registry
from ati.core.protocol import strict_decision_schema
from ati.llm import (
    AnthropicOptions,
    AnthropicProvider,
    CancelToken,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    create_provider,
)
from ati.llm.anthropic_provider import split_messages
from ati.settings import ModelsConfig, ProviderConfig

KEY = "sk-ant-test-0123456789abcdef"
DECISION = '{"actions": []}'
SCHEMA = {"type": "object", "properties": {"actions": {"type": "array"}}, "required": ["actions"]}
STRICT = {
    "type": "object",
    "properties": {"actions": {"type": "array", "items": {"type": "string"}}},
    "required": ["actions"],
    "additionalProperties": False,
}


def secrets(name: str) -> str | None:
    return {"TEST_KEY": KEY}.get(name)


def claude(server_or_url, **options) -> AnthropicProvider:
    url = server_or_url if isinstance(server_or_url, str) else server_or_url.url
    options.setdefault("timeout_seconds", 5)
    return AnthropicProvider(
        "claude-test", AnthropicOptions(base_url=url, api_key_env="TEST_KEY", **options), secrets
    )


def plain(**extra) -> LLMRequest:
    return LLMRequest(
        messages=[LLMMessage(role="system", content="系统提示"), LLMMessage(role="user", content="用户消息")],
        **extra,
    )


def structured(**extra) -> LLMRequest:
    extra.setdefault("strict_schema", STRICT)
    return plain(response_schema=SCHEMA, **extra)


def message(role: str, content: str) -> LLMMessage:
    return LLMMessage(role=role, content=content)


# ---------------------------------------------------------------- 请求和应答


def test_plain_request_and_response(fake_server):
    fake_server.add(anthropic_reply("你好", cache_read=30))

    response = claude(fake_server).generate(plain())

    received = fake_server.received[0]
    assert received.path == "/v1/messages"
    assert received.body == {
        "model": "claude-test",
        "max_tokens": 8192,
        "system": [{"type": "text", "text": "系统提示", "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": "用户消息"}],
        "stream": True,
    }
    assert received.headers["x-api-key"] == KEY
    assert "authorization" not in received.headers
    assert (response.text, response.provider, response.model) == ("你好", "anthropic", "claude-test")
    # 输入总量 = 没有命中缓存的 40 + 从缓存读取的 30
    assert (response.usage.prompt_tokens, response.usage.completion_tokens) == (70, 17)
    assert response.structured_mode is None and response.truncated is False
    assert response.raw["stop_reason"] == "end_turn" and response.raw["cache_read_input_tokens"] == 30


def test_structured_output_uses_the_strict_schema(fake_server):
    fake_server.add(anthropic_reply(DECISION))

    response = claude(fake_server).generate(structured())

    assert fake_server.received[0].body["output_config"] == {"format": {"type": "json_schema", "schema": STRICT}}
    assert response.text == DECISION and response.structured_mode == "json_schema"


def test_without_a_strict_schema_only_the_prompt_constrains_the_output(fake_server):
    """普通写法的结构 Claude 不接受：没有严格写法时不发送 output_config，而不是发一个会被拒绝的。"""
    fake_server.add(anthropic_reply(DECISION))

    response = claude(fake_server).generate(structured(strict_schema=None))

    assert "output_config" not in fake_server.received[0].body
    assert response.structured_mode == "none"


def test_structured_output_can_be_turned_off(fake_server):
    fake_server.add(anthropic_reply(DECISION))

    response = claude(fake_server, structured_output="none").generate(structured())

    assert "output_config" not in fake_server.received[0].body
    assert response.structured_mode == "none"


def test_effort_and_other_options(fake_server):
    fake_server.add(anthropic_reply(DECISION), anthropic_reply("x"))
    provider = claude(fake_server, effort="low", max_tokens=2048, prompt_cache=False)

    provider.generate(structured())
    provider.generate(plain(max_tokens=512))

    first, second = (received.body for received in fake_server.received)
    assert first["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": STRICT}}
    assert first["max_tokens"] == 2048
    assert first["system"] == [{"type": "text", "text": "系统提示"}]  # 没有缓存标记
    assert second["output_config"] == {"effort": "low"}
    assert second["max_tokens"] == 512  # 请求里的值优先


def test_parameters_current_claude_models_reject_are_never_sent(fake_server):
    fake_server.add(anthropic_reply(DECISION))

    claude(fake_server).generate(structured(temperature=0.3))

    body = fake_server.received[0].body
    for name in ("temperature", "top_p", "top_k", "thinking", "tools", "tool_choice"):
        assert name not in body


def test_thinking_is_never_part_of_the_result(fake_server):
    fake_server.add(anthropic_reply(DECISION, thinking=True))

    response = claude(fake_server).generate(structured())

    assert response.text == DECISION
    assert "思考" not in response.model_dump_json()


def test_real_decision_schema_is_sent_unchanged(fake_server):
    """程序真正使用的严格结构：原样进入请求。"""
    strict = strict_decision_schema(build_default_registry(), list(ACTION_NAMES))
    fake_server.add(anthropic_reply(DECISION))

    claude(fake_server).generate(structured(strict_schema=strict))

    assert fake_server.received[0].body["output_config"]["format"]["schema"] == strict


# ---------------------------------------------------------------- 消息的整理


def test_messages_are_split_into_system_and_alternating_turns():
    system, turns = split_messages(
        [
            message("system", "设定"),
            message("user", "第一条"),
            message("user", "紧接着的第二条"),
            message("assistant", "回应"),
            message("system", "补充设定"),
            message("user", "   "),
            message("user", "最后一条"),
        ]
    )

    assert system == "设定\n\n补充设定"
    assert turns == [
        {"role": "user", "content": "第一条\n\n紧接着的第二条"},
        {"role": "assistant", "content": "回应"},
        {"role": "user", "content": "最后一条"},
    ]


@pytest.mark.parametrize(
    "roles",
    [("system",), ("assistant", "user"), ("user", "assistant")],
)
def test_conversation_must_start_and_end_with_the_user(roles):
    with pytest.raises(LLMProviderError, match="用户消息"):
        split_messages([message(role, "内容") for role in roles])


def test_request_without_system_prompt(fake_server):
    fake_server.add(anthropic_reply("x"))

    claude(fake_server).generate(LLMRequest(messages=[message("user", "只有用户消息")]))

    assert "system" not in fake_server.received[0].body


# ---------------------------------------------------------------- 不完整或被拒绝的应答


def test_truncated_output_is_reported(fake_server):
    fake_server.add(anthropic_reply('{"actions": [', stop_reason="max_tokens"))

    response = claude(fake_server).generate(structured())

    assert response.truncated is True and response.text == '{"actions": ['


def test_length_limit_reached_before_any_text(fake_server):
    """思考用光了输出长度：再试也一样，要告诉用户调大 max_tokens。"""
    fake_server.add(anthropic_reply(None, stop_reason="max_tokens", thinking=True))

    with pytest.raises(LLMProviderError, match="max_tokens") as caught:
        claude(fake_server).generate(structured())

    assert caught.value.kind == "invalid_response" and caught.value.retryable is False


def test_refusal_is_not_treated_as_an_answer(fake_server):
    fake_server.add(anthropic_reply("我不能", stop_reason="refusal"))

    with pytest.raises(LLMProviderError, match="拒绝") as caught:
        claude(fake_server).generate(structured())

    assert caught.value.kind == "refused" and caught.value.retryable is False


@pytest.mark.parametrize("text", [None, "  \n "])
def test_empty_answer_is_a_retryable_failure_not_silence(fake_server, text):
    fake_server.add(anthropic_reply(text))

    with pytest.raises(LLMProviderError, match="没有返回任何内容") as caught:
        claude(fake_server).generate(structured())

    assert caught.value.kind == "invalid_response" and caught.value.retryable is True


def test_stream_cut_off_before_the_end(fake_server):
    fake_server.add(Reply(200, "".join(anthropic_events(DECISION)[:4]), content_type=SSE_CONTENT_TYPE))

    with pytest.raises(LLMProviderError, match="断开") as caught:
        claude(fake_server).generate(structured())

    assert caught.value.kind == "connection" and caught.value.retryable is True


def test_endpoint_that_is_not_a_claude_api(fake_server):
    fake_server.add(Reply(200, {"hello": "world"}))

    with pytest.raises(LLMProviderError, match="不是 Claude 接口的格式") as caught:
        claude(fake_server).generate(plain())

    assert caught.value.kind == "invalid_response"


# ---------------------------------------------------------------- 报错


@pytest.mark.parametrize(
    ("status", "error_type", "kind", "retryable"),
    [
        (400, "invalid_request_error", "http", False),
        (401, "authentication_error", "auth", False),
        (402, "billing_error", "billing", False),
        (403, "permission_error", "auth", False),
        (404, "not_found_error", "http", False),
        (413, "request_too_large", "http", False),
        (429, "rate_limit_error", "rate_limit", True),
        (500, "api_error", "http", True),
        (529, "overloaded_error", "http", True),
    ],
)
def test_status_errors_are_classified(fake_server, status, error_type, kind, retryable):
    fake_server.add(anthropic_error(status, error_type, "服务端的说明"))

    with pytest.raises(LLMProviderError) as caught:
        claude(fake_server).generate(plain())

    error = caught.value
    assert (error.kind, error.retryable, error.status) == (kind, retryable, status)
    assert f"HTTP {status}" in str(error) and "服务端的说明" in str(error)
    assert len(fake_server.received) == 1  # SDK 自己不重试，重试由 Agent 统一负责


def test_error_in_the_middle_of_a_stream(fake_server):
    """已经开始输出之后才报错：HTTP 状态码是 200，要按错误类型来判断。"""
    events = anthropic_events(DECISION)[:3]
    events.append(
        'event: error\ndata: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}\n\n'
    )
    fake_server.add(Reply(200, "".join(events), content_type=SSE_CONTENT_TYPE))

    with pytest.raises(LLMProviderError, match="Overloaded") as caught:
        claude(fake_server).generate(plain())

    assert (caught.value.kind, caught.value.retryable, caught.value.status) == ("http", True, 529)


def test_non_json_error_page(fake_server):
    fake_server.add(Reply(502, "<html>bad gateway</html>"))

    with pytest.raises(LLMProviderError, match="HTTP 502") as caught:
        claude(fake_server).generate(plain())

    assert caught.value.retryable is True


def test_errors_never_contain_the_key(fake_server):
    fake_server.add(anthropic_error(401, "authentication_error", f"invalid x-api-key: {KEY}"))
    provider = claude(fake_server)

    with pytest.raises(LLMProviderError) as caught:
        provider.generate(plain())

    assert KEY not in str(caught.value) and "***" in str(caught.value)
    assert KEY not in provider.describe() and KEY not in repr(provider.options)


def test_service_not_reachable():
    provider = claude("http://127.0.0.1:9", timeout_seconds=3)

    with pytest.raises(LLMProviderError, match="无法连接") as caught:
        provider.generate(plain())

    assert caught.value.kind == "connection" and caught.value.retryable is True


# ---------------------------------------------------------------- 结构化输出不被接受时


def test_downgrades_to_prompt_only_when_the_schema_is_rejected(fake_server, caplog):
    fake_server.add(
        anthropic_error(400, "invalid_request_error", "output_config.format: schema is not supported"),
        anthropic_reply(DECISION),
        anthropic_reply(DECISION),
    )
    provider = claude(fake_server)

    with caplog.at_level("WARNING"):
        first = provider.generate(structured())
    second = provider.generate(structured())

    bodies = [received.body for received in fake_server.received]
    assert "output_config" in bodies[0] and "output_config" not in bodies[1]
    assert "output_config" not in bodies[2]  # 记住了：之后不再发送被拒绝的写法
    assert first.structured_mode == second.structured_mode == "none"
    assert provider.structured_mode == "none"
    assert "已改用 none" in caplog.text


def test_downgrade_is_not_remembered_when_it_does_not_help(fake_server):
    fake_server.default = anthropic_error(400, "invalid_request_error", "prompt is too long")
    provider = claude(fake_server)

    with pytest.raises(LLMProviderError, match="prompt is too long"):
        provider.generate(structured())

    assert provider.structured_mode == "json_schema"
    assert len(fake_server.received) == 2


# ---------------------------------------------------------------- 超时和取消


def test_timeout_before_any_data(fake_server):
    fake_server.add(anthropic_reply(DECISION, delay=5))
    started = time.monotonic()

    with pytest.raises(LLMProviderError) as caught:
        claude(fake_server, timeout_seconds=0.4).generate(plain())

    assert caught.value.kind == "timeout" and caught.value.retryable is True
    assert time.monotonic() - started < 3


def test_timeout_in_the_middle_of_a_stream(fake_server):
    fake_server.add(anthropic_stalled_reply(DECISION, delay=5))
    started = time.monotonic()

    with pytest.raises(LLMProviderError) as caught:
        claude(fake_server, timeout_seconds=0.4).generate(plain())

    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 3


def test_total_time_limit_applies_even_when_data_keeps_arriving(fake_server, monkeypatch):
    """服务端一直有数据来（保持连接的 ping），但迟迟给不出结果：总时限到了也要结束。"""
    import ati.llm.anthropic_provider as module

    real_deadline = module.Deadline
    monkeypatch.setattr(module, "Deadline", lambda seconds, abort: real_deadline(0.3, abort))
    fake_server.add(anthropic_stalled_reply(DECISION, delay=5))
    started = time.monotonic()

    with pytest.raises(LLMProviderError, match="完整的回应") as caught:
        claude(fake_server, timeout_seconds=30).generate(plain())

    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("reply", [anthropic_reply(DECISION, delay=5), anthropic_stalled_reply(DECISION, delay=5)])
def test_cancel_ends_a_waiting_request_at_once(fake_server, reply):
    fake_server.add(reply)
    token = CancelToken()
    threading.Timer(0.3, token.cancel).start()
    started = time.monotonic()

    with pytest.raises(LLMProviderError) as caught:
        claude(fake_server, timeout_seconds=30).generate(plain(), token)

    assert caught.value.kind == "cancelled"
    assert time.monotonic() - started < 2


def test_cancelled_before_start_sends_nothing(fake_server):
    token = CancelToken()
    token.cancel()

    with pytest.raises(LLMProviderError) as caught:
        claude(fake_server).generate(plain(), token)

    assert caught.value.kind == "cancelled"
    assert fake_server.received == []


# ---------------------------------------------------------------- 密钥和环境


def test_sdk_does_not_pick_up_credentials_or_addresses_from_the_environment(fake_server, monkeypatch):
    """密钥和地址只来自本项目的配置：环境里为别的程序准备的变量不能被悄悄用上。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-someone-elses-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "someone-elses-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    fake_server.add(anthropic_reply("x"))

    claude(fake_server).generate(plain())

    headers = fake_server.received[0].headers
    assert headers["x-api-key"] == KEY
    assert "authorization" not in headers


def test_local_addresses_never_go_through_a_proxy(fake_server, monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    fake_server.add(anthropic_reply("x"))

    assert claude(fake_server, use_system_proxy=True).generate(plain()).text == "x"


def test_missing_key_is_a_clear_config_error(fake_server):
    with pytest.raises(LLMProviderError, match="TEST_KEY") as caught:
        AnthropicProvider("claude-test", AnthropicOptions(base_url=fake_server.url, api_key_env="TEST_KEY"), None)

    assert caught.value.kind == "config"
    assert ".env" in str(caught.value)


def test_missing_sdk_is_explained(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)  # 让 import anthropic 失败

    with pytest.raises(LLMProviderError, match="启动ATI.cmd") as caught:
        AnthropicProvider("claude-test", AnthropicOptions(api_key_env="TEST_KEY"), secrets)

    assert caught.value.kind == "config"


def test_model_name_is_required():
    with pytest.raises(LLMProviderError, match="model"):
        AnthropicProvider("", AnthropicOptions(api_key_env="TEST_KEY"), secrets)


# ---------------------------------------------------------------- 从配置创建


def models(**options) -> ModelsConfig:
    return ModelsConfig(active="x", providers={"x": ProviderConfig(**options)})


def test_create_from_config(fake_server):
    provider = create_provider(
        models(type="anthropic", model="claude-opus-5-5", api_key_env="TEST_KEY", effort="low"),
        secrets=secrets,
    )

    assert isinstance(provider, AnthropicProvider)
    assert provider.options.base_url == "https://api.anthropic.com"
    assert provider.describe() == "anthropic / claude-opus-5-5"
    assert provider.requires_network is True


def test_default_key_variable_name():
    provider = create_provider(
        models(type="anthropic", model="claude-opus-5-5"),
        secrets=lambda name: KEY if name == "ANTHROPIC_API_KEY" else None,
    )

    assert provider.options.api_key_env == "ANTHROPIC_API_KEY"


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"temperature": 0.5}, "temperature：anthropic 后端没有这个选项"),
        ({"effort": "extreme"}, "effort"),
        ({"structured_output": "tool"}, "structured_output"),
        ({"base_url": "api.anthropic.com"}, "base_url 必须以"),
        ({"api_key_env": ""}, "api_key_env"),
        ({"max_tokens": 10}, "max_tokens"),
    ],
)
def test_bad_options_are_rejected(options, expected):
    with pytest.raises(LLMProviderError, match=expected):
        create_provider(models(type="anthropic", model="claude-opus-5-5", **options), secrets=secrets)


def test_key_written_into_the_config_is_refused_without_echoing_it():
    with pytest.raises(LLMProviderError) as caught:
        create_provider(models(type="anthropic", model="claude-opus-5-5", api_key=KEY), secrets=secrets)

    assert KEY not in str(caught.value) and ".env" in str(caught.value)


def test_key_pasted_into_api_key_env_is_refused_without_echoing_it():
    with pytest.raises(LLMProviderError) as caught:
        create_provider(models(type="anthropic", model="claude-opus-5-5", api_key_env=KEY), secrets=secrets)

    assert KEY not in str(caught.value)


# ---------------------------------------------------------------- 载入 SDK 的时机


def test_creating_the_backend_does_not_load_the_sdk(project_root):
    """官方 SDK 载入要好几秒：创建后端（在界面线程里进行）时不能载入它，准备阶段才载入。"""
    import subprocess

    script = """
import sys
from ati.llm import AnthropicOptions, AnthropicProvider
provider = AnthropicProvider('claude-test', AnthropicOptions(api_key_env='K'), lambda name: 'sk-ant-x-123456')
print('created', 'anthropic' in sys.modules)
provider.prepare()
print('prepared', 'anthropic' in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=project_root,
        env={**__import__("os").environ, "PYTHONPATH": str(project_root / "src"), "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["created", "False", "prepared", "True"]


def test_prepare_never_raises_and_sends_nothing(fake_server, monkeypatch):
    provider = claude(fake_server)
    provider.prepare()
    assert fake_server.received == []

    monkeypatch.setattr(provider, "_client", lambda: 1 / 0)
    provider.prepare()  # 准备失败不在这里报错
