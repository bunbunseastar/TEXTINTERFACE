"""Ollama Provider：连接本机（或局域网内）运行的 Ollama。

使用 Ollama 的 /api/chat 接口，不需要 API Key。模型需要先用 `ollama pull <模型名>` 下载。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ati.llm.base import NO_AUDIO, CancelToken, LLMProviderError, LLMRequest, LLMResponse, StructuredMode, TokenUsage
from ati.llm.http import get_json, post_json
from ati.llm.http_provider import HttpProvider

DEFAULT_BASE_URL = "http://127.0.0.1:11434"


class OllamaOptions(BaseModel):
    """config/models.toml 中 type = "ollama" 的后端可以使用的选项。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(default=DEFAULT_BASE_URL, min_length=1)
    #: 本地模型第一次加载可能很慢，所以默认等得久一些
    timeout_seconds: float = Field(default=180.0, gt=0, le=1800.0)
    structured_output: Literal["json_schema", "json_object", "none"] = "json_schema"
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    #: 单次回复最多生成多少 token
    max_tokens: int | None = Field(default=None, ge=1, le=100_000)
    #: 上下文窗口大小。Ollama 的默认值偏小，角色资料较长时需要调大，否则开头的设定会被截掉。
    num_ctx: int | None = Field(default=None, ge=512, le=1_000_000)
    #: 是否让支持「思考」的模型先思考。不填时由 Ollama 决定。
    think: bool | None = None
    #: 模型在内存中保留多久，例如 "10m"。不填时由 Ollama 决定。
    keep_alive: str | None = None
    use_system_proxy: bool = False


class OllamaProvider(HttpProvider):
    type_name = "ollama"

    def __init__(self, model: str, options: OllamaOptions | None = None) -> None:
        if not model:
            raise LLMProviderError("ollama 后端必须填写 model（例如 ollama list 中显示的名字）")
        self.options = options or OllamaOptions()
        super().__init__(model=model, structured_mode=self.options.structured_output)
        self._url = self.options.base_url.rstrip("/") + "/api/chat"

    def describe(self) -> str:
        return f"ollama / {self.model} @ {self.options.base_url}"

    def list_models(self, cancel: CancelToken | None = None) -> list[str]:
        """已经下载到本机的模型：GET <base_url>/api/tags。"""
        try:
            data = get_json(
                self.options.base_url.rstrip("/") + "/api/tags",
                timeout=10.0,
                cancel=cancel,
                use_system_proxy=self.options.use_system_proxy,
                deadline=30.0,
            )
        except LLMProviderError as exc:
            raise self._with_hint(exc) from exc
        items = data.get("models")
        if not isinstance(items, list):
            raise LLMProviderError("Ollama 返回的内容里没有模型列表", kind="invalid_response")
        names: list[str] = []
        for item in items:
            name = item.get("name") if isinstance(item, dict) else None
            if isinstance(name, str) and name.strip() and name not in names:
                names.append(name.strip())
        return names

    def _call(self, request: LLMRequest, mode: StructuredMode, cancel: CancelToken | None) -> LLMResponse:
        if any(m.audios for m in request.messages):
            raise LLMProviderError(NO_AUDIO)
        body: dict[str, Any] = {
            "model": self.model,
            # Ollama 的图片写在消息的 images 里（base64，不带 data: 前缀）
            "messages": [
                {"role": m.role, "content": m.content, **({"images": [i.data for i in m.images]} if m.images else {})}
                for m in request.messages
            ],
            "stream": False,
        }
        model_options: dict[str, Any] = {}
        temperature = request.temperature if request.temperature is not None else self.options.temperature
        if temperature is not None:
            model_options["temperature"] = temperature
        max_tokens = request.max_tokens or self.options.max_tokens
        if max_tokens is not None:
            model_options["num_predict"] = max_tokens
        if self.options.num_ctx is not None:
            model_options["num_ctx"] = self.options.num_ctx
        if model_options:
            body["options"] = model_options
        if self.options.think is not None:
            body["think"] = self.options.think
        if self.options.keep_alive is not None:
            body["keep_alive"] = self.options.keep_alive
        if request.response_schema is not None:
            if mode == "json_schema":
                body["format"] = request.response_schema
            elif mode == "json_object":
                body["format"] = "json"

        try:
            data = post_json(
                self._url,
                body,
                timeout=self.options.timeout_seconds,
                cancel=cancel,
                use_system_proxy=self.options.use_system_proxy,
            )
        except LLMProviderError as exc:
            raise self._with_hint(exc) from exc

        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMProviderError(
                "Ollama 返回的内容里没有模型输出", kind="invalid_response", retryable=True
            )
        return LLMResponse(
            text=content,
            provider=self.type_name,
            model=self.model,
            usage=TokenUsage(
                prompt_tokens=_count(data.get("prompt_eval_count")),
                completion_tokens=_count(data.get("eval_count")),
            ),
            structured_mode=mode if request.response_schema is not None else None,
            truncated=data.get("done_reason") == "length",
            raw={"done_reason": data.get("done_reason"), "total_duration": data.get("total_duration")},
        )

    def _with_hint(self, exc: LLMProviderError) -> LLMProviderError:
        """给最常见的两种失败加上处理办法。"""
        hint = ""
        if exc.kind == "connection":
            hint = "（Ollama 是否已经启动？）"
        elif exc.status == 404:
            hint = f"（模型是否已经下载？可以运行：ollama pull {self.model}）"
        if not hint:
            return exc
        return LLMProviderError(f"{exc}{hint}", kind=exc.kind, retryable=exc.retryable, status=exc.status)


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
