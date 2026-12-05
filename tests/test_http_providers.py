"""Ollama Provider 和在线 API Provider。

用本机的模拟服务按真实接口格式应答，检查程序发出的请求和对各种应答的处理。
这里没有任何真实模型参与。
"""
from __future__ import annotations

import logging
import time

import pytest
from fake_llm_server import Reply, ollama_reply, openai_reply, openai_tool_reply

from ati.llm import (
    APIProvider,
    ApiOptions,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    OllamaOptions,
    OllamaProvider,
    create_provider,
)
from ati.settings import ModelsConfig, ProviderConfig, SettingsManager

SCHEMA = {"type": "object", "properties": {"actions": {"type": "array"}}, "required": ["actions"]}
KEY = "sk-test-0123456789abcdef"
DECISION = '{"actions": []}'


def plain(*contents: str) -> LLMRequest:
    roles = ["system", "user", "assistant"]
    return LLMRequest(messages=[LLMMessage(role=roles[i % 3], content=c) for i, c in enumerate(contents)])


def structured(**extra) -> LLMRequest:
    return LLMRequest(
        messages=[LLMMessage(role="system", content="系统"), LLMMessage(role="user", content="事件")],
        response_schema=SCHEMA,
        **extra,
    )


def secrets(name: str) -> str | None:
    return {"TEST_KEY": KEY}.get(name)


# ---------------------------------------------------------------- Ollama


def ollama(server, **options) -> OllamaProvider:
    return OllamaProvider("test-model", OllamaOptions(base_url=server.url, timeout_seconds=5, **options))


def test_ollama_plain_request_and_response(fake_server):
    fake_server.add(ollama_reply("你好"))

    response = ollama(fake_server).generate(plain("系统提示", "用户消息"))

    received = fake_server.received[0]
    assert received.path == "/api/chat"
    assert received.body == {
        "model": "test-model",
        "messages": [{"role": "system", "content": "系统提示"}, {"role": "user", "content": "用户消息"}],
        "stream": False,
    }
    assert "authorization" not in received.headers  # 本地模型不需要密钥
    assert (response.text, response.provider, response.model) == ("你好", "ollama", "test-model")
    assert (response.usage.prompt_tokens, response.usage.completion_tokens) == (12, 7)
    assert response.structured_mode is None and response.truncated is False


def test_ollama_structured_output_uses_json_schema_by_default(fake_server):
    fake_server.add(ollama_reply(DECISION))

    response = ollama(fake_server).generate(structured())

    assert fake_server.received[0].body["format"] == SCHEMA
    assert response.text == DECISION and response.structured_mode == "json_schema"


@pytest.mark.parametrize(("mode", "expected"), [("json_object", "json"), ("none", None)])
def test_ollama_other_structured_modes(fake_server, mode, expected):
    fake_server.add(ollama_reply(DECISION))

    ollama(fake_server, structured_output=mode).generate(structured())

    assert fake_server.received[0].body.get("format") == expected


def test_ollama_options_are_sent(fake_server):
    fake_server.add(ollama_reply("x"))
    provider = ollama(fake_server, temperature=0.4, max_tokens=300, num_ctx=8192, think=False, keep_alive="10m")

    provider.generate(plain("s", "u"))

    body = fake_server.received[0].body
    assert body["options"] == {"temperature": 0.4, "num_predict": 300, "num_ctx": 8192}
    assert body["think"] is False and body["keep_alive"] == "10m"


def test_request_values_override_backend_defaults(fake_server):
    fake_server.add(ollama_reply("x"))
    request = LLMRequest(messages=[LLMMessage(role="user", content="u")], temperature=1.2, max_tokens=50)

    ollama(fake_server, temperature=0.4, max_tokens=300).generate(request)

    assert fake_server.received[0].body["options"] == {"temperature": 1.2, "num_predict": 50}


def test_ollama_reports_truncated_output(fake_server):
    fake_server.add(ollama_reply('{"actions": [', done_reason="length"))
    assert ollama(fake_server).generate(structured()).truncated is True


def test_ollama_downgrades_when_schema_format_is_not_supported(fake_server, caplog):
    """服务端不接受 JSON Schema 时，自动换成更简单的方式，并且之后一直使用它。"""
    fake_server.add(Reply(400, {"error": "invalid format"}), ollama_reply(DECISION), ollama_reply(DECISION))
    provider = ollama(fake_server)

    with caplog.at_level(logging.WARNING, logger="ati.llm"):
        first = provider.generate(structured())
    second = provider.generate(structured())

    formats = [received.body.get("format") for received in fake_server.received]
    assert formats == [SCHEMA, "json", "json"]
    assert first.structured_mode == second.structured_mode == provider.structured_mode == "json_object"
    assert "已改用 json_object" in caplog.text


def test_downgrade_goes_all_the_way_to_prompt_only(fake_server):
    fake_server.add(Reply(400, {"error": "a"}), Reply(400, {"error": "b"}), ollama_reply(DECISION))
    provider = ollama(fake_server)

    response = provider.generate(structured())

    assert [r.body.get("format") for r in fake_server.received] == [SCHEMA, "json", None]
    assert response.structured_mode == provider.structured_mode == "none"


def test_downgrade_is_not_remembered_when_it_does_not_help(fake_server):
    """换了方式还是 400，说明问题不在结构化输出：报告最初的错误，不改变之后的方式。"""
    fake_server.add(Reply(400, {"error": "上下文太长"}), Reply(400, {"error": "b"}), Reply(400, {"error": "c"}))
    provider = ollama(fake_server)

    with pytest.raises(LLMProviderError, match="上下文太长"):
        provider.generate(structured())

    assert provider.structured_mode == "json_schema"
    assert len(fake_server.received) == 3  # 试完所有方式就停，不会无限重试


def test_no_downgrade_for_other_errors(fake_server):
    fake_server.add(Reply(500, {"error": "崩了"}))
    provider = ollama(fake_server)

    with pytest.raises(LLMProviderError) as caught:
        provider.generate(structured())

    assert caught.value.status == 500 and len(fake_server.received) == 1


def test_ollama_missing_model_gives_a_hint(fake_server):
    fake_server.add(Reply(404, {"error": "model 'test-model' not found"}))

    with pytest.raises(LLMProviderError, match="ollama pull test-model"):
        ollama(fake_server).generate(plain("s", "u"))


def test_ollama_not_running_gives_a_hint():
    provider = OllamaProvider("m", OllamaOptions(base_url="http://127.0.0.1:9", timeout_seconds=2))

    with pytest.raises(LLMProviderError, match="Ollama 是否已经启动") as caught:
        provider.generate(plain("s", "u"))

    assert caught.value.kind == "connection" and caught.value.retryable is True


@pytest.mark.parametrize("body", [{}, {"message": {}}, {"message": {"content": 5}}, {"message": "x"}])
def test_ollama_unexpected_response_shape(fake_server, body):
    fake_server.add(Reply(200, body))

    with pytest.raises(LLMProviderError) as caught:
        ollama(fake_server).generate(plain("s", "u"))

    assert caught.value.kind == "invalid_response"


def test_ollama_requires_a_model_name():
    with pytest.raises(LLMProviderError, match="model"):
        OllamaProvider("")


# ---------------------------------------------------------------- 在线 API


def api(server, **options) -> APIProvider:
    options.setdefault("api_key_env", "TEST_KEY")
    return APIProvider(
        "online-model",
        ApiOptions(base_url=server.url + "/v1/", timeout_seconds=5, use_system_proxy=False, **options),
        secrets,
    )


def test_api_plain_request_and_response(fake_server):
    fake_server.add(openai_reply("你好"))

    response = api(fake_server).generate(plain("系统提示", "用户消息"))

    received = fake_server.received[0]
    assert received.path == "/v1/chat/completions"
    assert received.headers["authorization"] == f"Bearer {KEY}"
    assert received.body == {
        "model": "online-model",
        "messages": [{"role": "system", "content": "系统提示"}, {"role": "user", "content": "用户消息"}],
        "stream": False,
    }
    assert (response.text, response.provider, response.model) == ("你好", "api", "online-model")
    assert (response.usage.prompt_tokens, response.usage.completion_tokens) == (21, 9)


def test_api_structured_output_defaults_to_json_object(fake_server):
    fake_server.add(openai_reply(DECISION))

    response = api(fake_server).generate(structured())

    assert fake_server.received[0].body["response_format"] == {"type": "json_object"}
    assert response.structured_mode == "json_object"


def test_api_json_schema_mode(fake_server):
    fake_server.add(openai_reply(DECISION))

    api(fake_server, structured_output="json_schema").generate(structured(schema_name="decision"))

    assert fake_server.received[0].body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "decision", "schema": SCHEMA},
    }


def test_api_tool_calling_mode(fake_server):
    fake_server.add(openai_tool_reply(DECISION))

    response = api(fake_server, structured_output="tool").generate(structured())

    body = fake_server.received[0].body
    assert body["tools"][0]["function"]["name"] == "decision"
    assert body["tools"][0]["function"]["parameters"] == SCHEMA
    assert body["tool_choice"] == {"type": "function", "function": {"name": "decision"}}
    assert "response_format" not in body
    assert response.text == DECISION and response.structured_mode == "tool"


def test_api_tool_mode_falls_back_to_content_when_model_did_not_call_the_tool(fake_server):
    fake_server.add(openai_reply(DECISION))
    assert api(fake_server, structured_output="tool").generate(structured()).text == DECISION


def test_api_downgrades_tool_mode_when_not_supported(fake_server):
    fake_server.add(Reply(400, {"error": {"message": "tools is not supported"}}), openai_reply(DECISION))
    provider = api(fake_server, structured_output="tool")

    response = provider.generate(structured())

    assert "tools" not in fake_server.received[1].body
    assert response.structured_mode == provider.structured_mode == "none"


def test_api_extra_body_headers_and_sampling(fake_server):
    fake_server.add(openai_reply("x"))
    provider = api(
        fake_server,
        temperature=0.7,
        max_tokens=256,
        extra_body={"enable_thinking": False},
        extra_headers={"X-Title": "ATI"},
    )

    provider.generate(plain("s", "u"))

    received = fake_server.received[0]
    assert received.body["enable_thinking"] is False
    assert (received.body["temperature"], received.body["max_tokens"]) == (0.7, 256)
    assert received.headers["x-title"] == "ATI"


def test_api_without_key_sends_no_authorization(fake_server):
    fake_server.add(openai_reply("x"))

    api(fake_server, api_key_env="").generate(plain("s", "u"))

    assert "authorization" not in fake_server.received[0].headers


def test_api_content_in_parts_and_truncation(fake_server):
    fake_server.add(
        Reply(
            200,
            {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": [{"type": "text", "text": "前半"}, {"type": "text", "text": "后半"}]},
                    }
                ]
            },
        )
    )

    response = api(fake_server).generate(plain("s", "u"))

    assert response.text == "前半后半" and response.truncated is True


@pytest.mark.parametrize(
    "body",
    [{}, {"choices": []}, {"choices": [{}]}, {"choices": [{"message": {"content": None}}]}, {"choices": "x"}],
)
def test_api_unexpected_response_shape(fake_server, body):
    fake_server.add(Reply(200, body))

    with pytest.raises(LLMProviderError) as caught:
        api(fake_server).generate(plain("s", "u"))

    assert caught.value.kind == "invalid_response"


def test_api_auth_error_does_not_leak_the_key(fake_server):
    fake_server.add(Reply(401, {"error": {"message": f"Incorrect API key provided: {KEY}"}}))

    with pytest.raises(LLMProviderError) as caught:
        api(fake_server).generate(plain("s", "u"))

    assert caught.value.kind == "auth" and KEY not in str(caught.value)


def test_api_describe_never_contains_the_key(fake_server):
    provider = api(fake_server)
    assert KEY not in provider.describe() and KEY not in repr(provider.options)


def test_api_missing_key_is_a_clear_config_error(fake_server):
    with pytest.raises(LLMProviderError, match="TEST_MISSING") as caught:
        APIProvider("m", ApiOptions(base_url=fake_server.url, api_key_env="TEST_MISSING"), secrets)

    assert caught.value.kind == "config" and ".env" in str(caught.value)


# ---------------------------------------------------------------- 配置


def models(**provider) -> ModelsConfig:
    return ModelsConfig(active="x", providers={"x": ProviderConfig(**provider)})


def test_create_ollama_from_config():
    provider = create_provider(models(type="ollama", model="m", base_url="http://127.0.0.1:1234", num_ctx=4096))

    assert isinstance(provider, OllamaProvider)
    assert provider.options.num_ctx == 4096 and "127.0.0.1:1234" in provider.describe()


def test_create_api_from_config():
    provider = create_provider(
        models(type="api", model="m", base_url="https://api.example.com/v1", api_key_env="TEST_KEY"),
        secrets=secrets,
    )

    assert isinstance(provider, APIProvider) and provider.requires_network is True


def test_key_written_into_the_config_file_is_refused_without_echoing_it():
    """用户误把密钥写进 models.toml 时，报错里不能出现这个密钥。"""
    for option in ("api_key", "API_KEY", "token"):
        config = models(type="api", model="m", base_url="https://api.example.com/v1", **{option: KEY})
        with pytest.raises(LLMProviderError) as caught:
            create_provider(config, secrets=secrets)
        assert KEY not in str(caught.value) and "api_key_env" in str(caught.value)


def test_key_pasted_into_api_key_env_is_refused_without_echoing_it():
    config = models(type="api", model="m", base_url="https://api.example.com/v1", api_key_env=KEY)

    with pytest.raises(LLMProviderError) as caught:
        create_provider(config, secrets=secrets)

    assert KEY not in str(caught.value) and "环境变量的名字" in str(caught.value)


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"type": "ollama", "model": "m", "num_ctxx": 1}, "num_ctxx"),
        ({"type": "ollama", "model": "m", "timeout_seconds": -1}, "timeout_seconds"),
        ({"type": "ollama", "model": "m", "structured_output": "tool"}, "structured_output"),
        ({"type": "api", "model": "m"}, "base_url"),
        ({"type": "api", "model": "m", "base_url": "api.example.com"}, "http"),
        ({"type": "api", "model": "m", "base_url": "https://x/v1", "extra_body": {"model": "other"}}, "extra_body"),
        (
            {"type": "api", "model": "m", "base_url": "https://x/v1", "extra_headers": {"Authorization": "x"}},
            "extra_headers",
        ),
        ({"type": "api", "model": "m", "base_url": "https://x/v1", "protocol": "telepathy"}, "protocol"),
        ({"type": "api", "model": "", "base_url": "https://x/v1"}, "model"),
    ],
)
def test_bad_backend_options_are_rejected(options, expected):
    with pytest.raises(LLMProviderError, match=expected):
        create_provider(models(**options), secrets=secrets)


def test_shipped_config_lists_every_backend_type(project_root):
    """随项目提供的 models.toml：默认是测试后端，其余都是等待用户填写密钥的现成配置。"""
    settings = SettingsManager(project_root).load(user_choices=False)
    providers = settings.models.providers

    assert settings.models.active == "mock"
    assert {config.type for config in providers.values()} == {"mock", "ollama", "api", "anthropic"}
    assert {"claude", "deepseek", "openrouter", "online"} <= set(providers)
    assert providers["claude"].type == "anthropic"
    assert isinstance(create_provider(settings.models, "ollama"), OllamaProvider)
    # 示例里的在线后端没有密钥时不能悄悄创建成功
    with pytest.raises(LLMProviderError, match="ATI_API_KEY"):
        create_provider(settings.models, "online", secrets=lambda name: None)


def shipped_online_backends(project_root) -> dict[str, ProviderConfig]:
    providers = SettingsManager(project_root).load(user_choices=False).models.providers
    return {name: config for name, config in providers.items() if config.type in ("api", "anthropic")}


def test_every_shipped_online_backend_is_valid_and_needs_its_own_key(project_root):
    """每一个现成的在线配置：选项都写对了；没有密钥时明确报出缺的是哪个变量；有密钥就能创建。"""
    settings = SettingsManager(project_root).load(user_choices=False)
    backends = shipped_online_backends(project_root)
    assert len(backends) >= 9

    key_names = set()
    for name, config in backends.items():
        key_name = config.options()["api_key_env"]
        key_names.add(key_name)
        with pytest.raises(LLMProviderError, match=f"没有找到密钥：环境变量 {key_name} "):
            create_provider(settings.models, name, secrets=lambda _name: None)

        provider = create_provider(settings.models, name, secrets=lambda _name: KEY)
        assert provider.options.base_url.startswith("https://"), name
        assert KEY not in provider.describe()
    assert len(key_names) == len(backends)  # 每家用自己的变量，不会把一家的密钥发给另一家


def test_env_example_has_a_line_for_every_shipped_backend(project_root):
    example = (project_root / ".env.example").read_text(encoding="utf-8").splitlines()

    for name, config in shipped_online_backends(project_root).items():
        assert f"{config.options()['api_key_env']}=" in example, name


def test_shipped_backends_send_requests_in_the_documented_shape(project_root, fake_server):
    """把现成配置的地址换成本机模拟服务，检查各家专属的写法确实进入了请求。"""
    providers = SettingsManager(project_root).load(user_choices=False).models.providers

    def rerouted(name: str) -> ModelsConfig:
        config = providers[name].model_copy(update={"base_url": fake_server.url + "/v1", "use_system_proxy": False})
        return ModelsConfig(active=name, providers={name: config})

    fake_server.add(openai_reply(DECISION), openai_reply(DECISION), openai_reply(DECISION))
    for name in ("deepseek", "openrouter", "openai"):
        create_provider(rerouted(name), secrets=lambda _name: KEY).generate(structured(max_tokens=64))

    deepseek, openrouter, openai = fake_server.received
    assert deepseek.path == "/v1/chat/completions"
    assert deepseek.body["model"] == "deepseek-flash"
    assert deepseek.body["response_format"] == {"type": "json_object"}  # DeepSeek 不支持 json_schema
    assert deepseek.body["max_tokens"] == 64
    assert deepseek.headers["authorization"] == f"Bearer {KEY}"
    assert openrouter.body["response_format"] == {"type": "json_object"}
    # 不向 OpenRouter 发送任何用来标识本程序或用户的附加请求头
    assert not {"http-referer", "x-title", "x-openrouter-title"} & set(openrouter.headers)
    assert openai.body["response_format"]["type"] == "json_schema"
    assert openai.body["max_completion_tokens"] == 64 and "max_tokens" not in openai.body


# ---------------------------------------------------------------- 各家服务的差异


def test_error_delivered_with_http_200_and_no_choices(fake_server):
    """OpenRouter 会在 HTTP 200 的应答里报错：按里面的错误码分类。"""
    fake_server.add(Reply(200, {"error": {"code": 402, "message": "Insufficient credits", "metadata": {}}}))

    with pytest.raises(LLMProviderError, match="Insufficient credits") as caught:
        api(fake_server).generate(plain("s", "u"))

    assert (caught.value.kind, caught.value.retryable, caught.value.status) == ("billing", False, 402)


@pytest.mark.parametrize(
    ("code", "kind", "retryable"),
    [(429, "rate_limit", True), (401, "auth", False), (502, "http", True), ("upstream_failed", "http", True)],
)
def test_error_inside_the_first_choice(fake_server, code, kind, retryable):
    choice = {"index": 0, "finish_reason": "error", "error": {"code": code, "message": "上游报错"}, "message": {"content": ""}}
    fake_server.add(Reply(200, {"choices": [choice]}))

    with pytest.raises(LLMProviderError, match="上游报错") as caught:
        api(fake_server).generate(plain("s", "u"))

    assert (caught.value.kind, caught.value.retryable) == (kind, retryable)


def test_embedded_error_never_contains_the_key(fake_server):
    fake_server.add(Reply(200, {"error": {"code": 401, "message": f"bad key {KEY}"}}))

    with pytest.raises(LLMProviderError) as caught:
        api(fake_server).generate(plain("s", "u"))

    assert KEY not in str(caught.value) and "***" in str(caught.value)


def test_embedded_schema_rejection_triggers_the_downgrade(fake_server):
    """上游模型不接受 response_format，而错误是装在 HTTP 200 里送回来的：一样要自动降级。"""
    fake_server.add(
        Reply(200, {"error": {"code": 400, "message": "response_format is not supported"}}),
        openai_reply(DECISION),
    )
    provider = api(fake_server)

    assert provider.generate(structured()).text == DECISION
    assert provider.structured_mode == "none"
    assert "response_format" not in fake_server.received[1].body


def test_finish_reason_error_without_details(fake_server):
    fake_server.add(openai_reply("半截", finish_reason="error"))

    with pytest.raises(LLMProviderError, match="生成过程中出错") as caught:
        api(fake_server).generate(plain("s", "u"))

    assert caught.value.retryable is True


@pytest.mark.parametrize("content", ["", "   \n ", None])
def test_blank_answer_is_a_retryable_failure_not_silence(fake_server, content):
    """DeepSeek 等服务偶尔会返回空白内容：不能把它当成角色选择了沉默。"""
    fake_server.add(openai_reply(content))

    with pytest.raises(LLMProviderError, match="没有返回任何内容") as caught:
        api(fake_server).generate(structured())

    assert caught.value.kind == "invalid_response" and caught.value.retryable is True


def test_length_limit_reached_while_still_thinking(fake_server):
    body = openai_reply("", finish_reason="length").body
    body["choices"][0]["message"]["reasoning_content"] = "[测试] 很长的思考"
    fake_server.add(Reply(200, body))

    with pytest.raises(LLMProviderError, match="max_tokens") as caught:
        api(fake_server).generate(structured())

    assert caught.value.retryable is False


@pytest.mark.parametrize("extra", [{"finish_reason": "content_filter"}, {"refusal": "I cannot help with that"}])
def test_filtered_or_refused_answer(fake_server, extra):
    body = openai_reply(None, finish_reason=extra.get("finish_reason", "stop")).body
    if "refusal" in extra:
        body["choices"][0]["message"]["refusal"] = extra["refusal"]
    fake_server.add(Reply(200, body))

    with pytest.raises(LLMProviderError, match="拒绝") as caught:
        api(fake_server).generate(structured())

    assert caught.value.kind == "refused" and caught.value.retryable is False


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning", "reasoning_details"])
def test_reasoning_fields_are_never_part_of_the_result(fake_server, field):
    """带思考功能的模型把思考过程放在单独的字段里：程序只取正文。"""
    body = openai_reply(DECISION).body
    body["choices"][0]["message"][field] = "[测试] 不给用户看的思考"
    fake_server.add(Reply(200, body))

    response = api(fake_server).generate(structured())

    assert response.text == DECISION
    assert "思考" not in response.model_dump_json()


def test_max_tokens_field_name_is_configurable(fake_server):
    fake_server.add(openai_reply("x"), openai_reply("x"))

    api(fake_server, max_tokens=300).generate(plain("s", "u"))
    api(fake_server, max_tokens=300, max_tokens_field="max_completion_tokens").generate(plain("s", "u"))

    first, second = (received.body for received in fake_server.received)
    assert first["max_tokens"] == 300 and "max_completion_tokens" not in first
    assert second["max_completion_tokens"] == 300 and "max_tokens" not in second


def test_timeout_is_also_a_limit_on_the_whole_request(fake_server):
    """服务端不断发空行保持连接时，「多久没有数据」永远不会超时：timeout_seconds 同时是总时限。"""
    fake_server.add(Reply(200, openai_reply("x").body, delay=5, first_chunk=" "))
    provider = APIProvider(
        "m", ApiOptions(base_url=fake_server.url, timeout_seconds=0.4, use_system_proxy=False), secrets
    )
    started = time.monotonic()

    with pytest.raises(LLMProviderError) as caught:
        provider.generate(plain("s", "u"))

    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 3
