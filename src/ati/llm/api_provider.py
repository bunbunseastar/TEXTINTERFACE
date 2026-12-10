"""API Provider：连接在线模型服务。

使用「OpenAI 兼容」的 /chat/completions 接口。国内外大多数模型服务都提供这种接口
（DeepSeek、OpenRouter、OpenAI、Kimi、智谱、硅基流动……），
所以换服务商只需要改 config/models.toml 里的地址、模型名和密钥变量名。

各家在细节上并不完全一样，这里处理了已知的几种差异：

- 有的服务在 HTTP 200 的应答里报错（OpenRouter）：应答里只有 error，或者 choices[0] 带着 error。
- 带思考功能的模型会把思考过程放在 reasoning_content / reasoning 里：程序不读取它们，也不会显示。
- 模型偶尔返回空白内容：当作一次可以重试的失败，而不是当作「沉默」。
- 有的服务已经把 max_tokens 改名为 max_completion_tokens：用 max_tokens_field 选择。

API Key 不写在配置文件里：配置里只写环境变量的名字（api_key_env），
密钥本身放在系统环境变量或数据文件夹（默认是「文档」里的 Augustine 文件夹）里的 .env 文件中。
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ati.llm.base import CancelToken, LLMMessage, LLMProviderError, LLMRequest, LLMResponse, StructuredMode, TokenUsage
from ati.llm.http import error_excerpt, get_json, post_json, redact, status_error
from ati.llm.http_provider import HttpProvider, check_base_url, check_key_env_name, load_key

#: extra_body 不能覆盖的字段（它们由程序决定）
_RESERVED_BODY_KEYS = frozenset({"model", "messages", "stream", "tools", "tool_choice", "response_format"})
#: 请求被服务商的内容审核拦下时的 finish_reason
_FILTERED = "content_filter"
#: extra_headers 不能设置的请求头（密钥只能通过 api_key_env 提供）
_RESERVED_HEADERS = frozenset({"authorization", "content-type", "content-length", "host"})


class ApiOptions(BaseModel):
    """config/models.toml 中 type = "api" 的后端可以使用的选项。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol: Literal["openai"] = "openai"
    #: 接口地址，写到 /chat/completions 的上一级为止，例如 https://api.example.com/v1
    base_url: str = Field(min_length=1)
    #: 保存密钥的环境变量名。留空表示这个服务不需要密钥（例如本机运行的兼容服务）。
    api_key_env: str = ""
    #: 一次请求最多等多久（秒）。带思考功能的模型比较慢，可以调大。
    timeout_seconds: float = Field(default=90.0, gt=0, le=1800.0)
    structured_output: Literal["json_schema", "json_object", "tool", "none"] = "json_object"
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=100_000)
    #: 输出长度上限在请求里叫什么名字。较新的服务（OpenAI、Kimi）要求用 max_completion_tokens。
    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    #: 原样附加到请求里的服务商专属参数
    extra_body: dict[str, Any] = Field(default_factory=dict)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    #: 是否使用系统代理设置
    use_system_proxy: bool = True

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        return check_base_url(value)

    @field_validator("api_key_env")
    @classmethod
    def _check_key_name(cls, value: str) -> str:
        return check_key_env_name(value)

    @field_validator("extra_body")
    @classmethod
    def _check_extra_body(cls, value: dict[str, Any]) -> dict[str, Any]:
        reserved = sorted(_RESERVED_BODY_KEYS & set(value))
        if reserved:
            raise ValueError(f"extra_body 不能设置这些字段：{', '.join(reserved)}")
        return value

    @field_validator("extra_headers")
    @classmethod
    def _check_extra_headers(cls, value: dict[str, str]) -> dict[str, str]:
        reserved = sorted(name for name in value if name.lower() in _RESERVED_HEADERS)
        if reserved:
            raise ValueError(f"extra_headers 不能设置这些请求头：{', '.join(reserved)}")
        return value


#: 获取模型列表最多等多久（秒）
LIST_MODELS_TIMEOUT = 30.0


def model_names(items: Any, field: str) -> list[str]:
    """从服务端返回的列表里取出模型名称（去掉重复的，保持原来的顺序）。格式不对时报错。"""
    if not isinstance(items, list):
        raise LLMProviderError("服务端返回的内容里没有模型列表", kind="invalid_response")
    names: list[str] = []
    for item in items:
        name = item.get(field) if isinstance(item, dict) else None
        if isinstance(name, str) and name.strip() and name not in names:
            names.append(name.strip())
    return names


class APIProvider(HttpProvider):
    type_name = "api"

    def __init__(
        self,
        model: str,
        options: ApiOptions,
        secrets: Callable[[str], str | None] | None = None,
    ) -> None:
        if not model:
            raise LLMProviderError("api 后端必须填写 model（服务商文档中的模型名称）")
        self.options = options
        self._api_key = load_key(secrets, options.api_key_env) if options.api_key_env else ""
        super().__init__(model=model, structured_mode=options.structured_output)
        self._url = options.base_url.rstrip("/") + "/chat/completions"

    def describe(self) -> str:
        return f"api / {self.model} @ {self.options.base_url}"

    def list_models(self, cancel: CancelToken | None = None) -> list[str]:
        """OpenAI 兼容接口的模型列表：GET <base_url>/models。"""
        headers = dict(self.options.extra_headers)
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        data = get_json(
            self.options.base_url.rstrip("/") + "/models",
            headers=headers,
            timeout=min(self.options.timeout_seconds, LIST_MODELS_TIMEOUT),
            cancel=cancel,
            secrets=(self._api_key,),
            use_system_proxy=self.options.use_system_proxy,
            deadline=LIST_MODELS_TIMEOUT,
        )
        error = _embedded_error(data, (self._api_key,))
        if error is not None:
            raise error
        return model_names(data.get("data"), "id")

    def _call(self, request: LLMRequest, mode: StructuredMode, cancel: CancelToken | None) -> LLMResponse:
        body: dict[str, Any] = dict(self.options.extra_body)
        body["model"] = self.model
        body["messages"] = [_message(m) for m in request.messages]
        body["stream"] = False
        temperature = request.temperature if request.temperature is not None else self.options.temperature
        if temperature is not None:
            body["temperature"] = temperature
        max_tokens = request.max_tokens or self.options.max_tokens
        if max_tokens is not None:
            body[self.options.max_tokens_field] = max_tokens

        use_tool = False
        if request.response_schema is not None:
            if mode == "json_schema":
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": request.schema_name, "schema": request.response_schema},
                }
            elif mode == "json_object":
                body["response_format"] = {"type": "json_object"}
            elif mode == "tool":
                use_tool = True
                body["tools"] = [
                    {
                        "type": "function",
                        "function": {
                            "name": request.schema_name,
                            "description": "提交这一次的决定。",
                            "parameters": request.response_schema,
                        },
                    }
                ]
                body["tool_choice"] = {"type": "function", "function": {"name": request.schema_name}}

        headers = dict(self.options.extra_headers)
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        data = post_json(
            self._url,
            body,
            headers=headers,
            timeout=self.options.timeout_seconds,
            cancel=cancel,
            secrets=(self._api_key,),
            use_system_proxy=self.options.use_system_proxy,
            deadline=self.options.timeout_seconds,
        )

        secrets = (self._api_key,)
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        if choice is None:
            # 有些服务（例如 OpenRouter）会在 HTTP 200 的应答里报错：只有 error，没有 choices
            raise _embedded_error(data, secrets) or LLMProviderError(
                "服务端返回的内容里没有模型输出", kind="invalid_response", retryable=True
            )
        finish_reason = choice.get("finish_reason")
        failure = _embedded_error(choice, secrets)
        if failure is not None:
            raise failure
        if finish_reason == "error":
            raise LLMProviderError("模型在生成过程中出错（服务端没有说明原因）", kind="http", retryable=True)
        message = choice.get("message")
        if not isinstance(message, dict):
            raise LLMProviderError("服务端返回的内容里没有模型输出", kind="invalid_response", retryable=True)

        text = _tool_arguments(message) if use_tool else None
        if text is None:
            text = _content_text(message.get("content"))
        if text is None or not text.strip():
            refusal = message.get("refusal")
            if finish_reason == _FILTERED or (isinstance(refusal, str) and refusal.strip()):
                raise LLMProviderError("模型或服务商的内容审核拒绝了这次请求，没有返回内容", kind="refused")
            if finish_reason == "length":
                raise LLMProviderError(
                    "模型还没有写出内容就达到了输出长度上限。带思考功能的模型会先用掉一部分长度，"
                    "请在 models.toml 里把这个后端的 max_tokens 调大（或者去掉）",
                    kind="invalid_response",
                )
            # 偶尔会出现的空白应答：再试一次通常就好了。不能把它当成「保持沉默」。
            raise LLMProviderError("模型没有返回任何内容", kind="invalid_response", retryable=True)

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return LLMResponse(
            text=text,
            provider=self.type_name,
            model=self.model,
            usage=TokenUsage(
                prompt_tokens=_count(usage.get("prompt_tokens")),
                completion_tokens=_count(usage.get("completion_tokens")),
                cached_tokens=cached_tokens(usage),
            ),
            structured_mode=mode if request.response_schema is not None else None,
            truncated=finish_reason == "length",
            raw={"finish_reason": finish_reason, "id": data.get("id")},
        )


def cached_tokens(usage: dict[str, Any]) -> int:
    """输入里命中缓存的 token 数：DeepSeek 写在 prompt_cache_hit_tokens，OpenAI 一类写在
    prompt_tokens_details.cached_tokens。都没有时为 0。"""
    hit = _count(usage.get("prompt_cache_hit_tokens"))
    if hit:
        return hit
    details = usage.get("prompt_tokens_details")
    return _count(details.get("cached_tokens")) if isinstance(details, dict) else 0


def _embedded_error(container: dict[str, Any], secrets: tuple[str, ...]) -> LLMProviderError | None:
    """应答内容里带着的报错（HTTP 状态码却是 200）。没有报错时返回 None。"""
    error = container.get("error")
    if not error:
        return None
    body = json.dumps({"error": error}, ensure_ascii=False)
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, int) and not isinstance(code, bool) and 400 <= code <= 599:
        return status_error(code, body, secrets)
    detail = redact(error_excerpt(body), secrets)
    return LLMProviderError(f"服务端报告了错误：{detail}", kind="http", retryable=True)


def _tool_arguments(message: dict[str, Any]) -> str | None:
    """取出第一个工具调用的参数（JSON 文本）。模型没有调用工具时返回 None。"""
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or not calls or not isinstance(calls[0], dict):
        return None
    function = calls[0].get("function")
    arguments = function.get("arguments") if isinstance(function, dict) else None
    if isinstance(arguments, str):
        return arguments
    if isinstance(arguments, dict):
        return json.dumps(arguments, ensure_ascii=False)
    return None


def _message(message: LLMMessage) -> dict[str, Any]:
    """OpenAI 兼容的消息。带图片、声音时内容写成多段（文字 + image_url / input_audio）。"""
    if not message.images and not message.audios:
        return {"role": message.role, "content": message.content}
    parts: list[dict[str, Any]] = [{"type": "text", "text": message.content}]
    parts += [{"type": "image_url", "image_url": {"url": image.data_url}} for image in message.images]
    parts += [{"type": "input_audio", "input_audio": {"data": audio.data, "format": audio.format}} for audio in message.audios]
    return {"role": message.role, "content": parts}


def _content_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # 有些服务把内容拆成多段返回
        parts = [
            part.get("text")
            for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "output_text")
        ]
        texts = [part for part in parts if isinstance(part, str)]
        return "".join(texts) if texts else None
    return None


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
