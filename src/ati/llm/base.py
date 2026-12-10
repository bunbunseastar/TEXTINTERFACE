"""统一的模型后端接口。

所有后端（Mock、Ollama、在线 API、Claude）都实现 LLMProvider。Agent 只依赖本接口，
切换后端不需要修改角色资料、对话记录或界面代码。

`generate` 是同步调用。真实后端会产生网络等待，调用方不得在 GUI 主线程中
直接调用它（由 core.model_runner 放到工作线程执行）。
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: 失败的种类。Agent 根据它决定要不要重试，以及给用户看什么提示。
ErrorKind = Literal[
    "config",  # 配置不对（缺少密钥、地址写错、选项不认识）
    "auth",  # 密钥无效或没有权限
    "connection",  # 连不上（服务没有启动、断网、地址错误）
    "timeout",  # 等待超时
    "rate_limit",  # 服务端限流
    "billing",  # 账户余额不足或欠费
    "http",  # 服务端返回了其他错误
    "invalid_response",  # 服务端返回的内容看不懂
    "refused",  # 模型（或服务商的安全审核）拒绝回应这次请求
    "cancelled",  # 调用方取消了请求
]

#: 结构化输出的方式
StructuredMode = Literal["json_schema", "json_object", "tool", "none"]


class LLMProviderError(Exception):
    """模型后端创建或调用失败。"""

    def __init__(
        self,
        message: str,
        *,
        kind: ErrorKind = "config",
        retryable: bool = False,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        #: 原样再试一次是否可能成功
        self.retryable = retryable
        #: HTTP 状态码（如果有）
        self.status = status


class CancelToken:
    """取消一次正在进行的模型请求。可以在任意线程调用 cancel()。"""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            try:
                callback()
            except Exception:  # noqa: BLE001 - 取消时的清理失败不应影响调用方
                pass

    def on_cancel(self, callback: Callable[[], None]) -> None:
        """登记取消时要做的事（例如关闭网络连接）。已经取消时立即执行。"""
        with self._lock:
            if not self._event.is_set():
                self._callbacks.append(callback)
                return
        callback()

    def wait(self, seconds: float) -> bool:
        """等待一段时间，期间被取消就提前返回。返回是否已取消。"""
        return self._event.wait(max(0.0, seconds))

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise LLMProviderError("请求已取消", kind="cancelled")


class LLMImage(BaseModel):
    """消息里附带的一张图片（P17「看图」）。只有用户消息可以带图片。"""

    model_config = ConfigDict(frozen=True)

    #: image/jpeg、image/png 等
    media_type: Literal["image/jpeg", "image/png", "image/gif", "image/webp"]
    #: base64 编码的图片内容
    data: str = Field(min_length=1)

    @property
    def data_url(self) -> str:
        return f"data:{self.media_type};base64,{self.data}"


class LLMAudio(BaseModel):
    """消息里附带的一段声音（1.22.0「听歌」）。只有用户消息可以带声音。"""

    model_config = ConfigDict(frozen=True)

    format: Literal["wav"] = "wav"
    #: base64 编码的声音文件内容
    data: str = Field(min_length=1)


#: 后端听不了声音时的说法
NO_AUDIO = "这个模型后端听不了声音：请在「模型配置」里给「听歌」选一个能听声音的模型（比如 Gemini）"


class LLMMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str
    #: 附带的图片（只用于「看图」；要选能看图的模型）
    images: tuple[LLMImage, ...] = ()
    #: 附带的声音（只用于「听歌」；要选能听声音的模型，现在只有 OpenAI 兼容的接口能带）
    audios: tuple[LLMAudio, ...] = ()


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    messages: list[LLMMessage] = Field(min_length=1)
    #: 不填时使用后端配置中的值
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    #: 要求模型返回符合这个 JSON Schema 的 JSON 对象。为空表示普通文字。
    response_schema: dict[str, Any] | None = None
    #: 同一个结构的「严格」写法：每个对象都列出全部字段，并且不允许多余的字段。
    #: 有些后端的结构化输出只接受这种写法（例如 Claude）。没有提供时，这些后端只靠提示词约束输出。
    strict_schema: dict[str, Any] | None = None
    #: 结构的名称（Tool Calling 和 json_schema 方式需要一个名字）
    schema_name: str = "decision"
    #: 只用于日志和测试后端的附加信息，不会发送给真实模型
    trace: dict[str, str] = Field(default_factory=dict)


class TokenUsage(BaseModel):
    model_config = ConfigDict(frozen=True)

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    #: 输入里命中服务商缓存的部分（已经算在 prompt_tokens 里；服务商没有说时为 0）。
    #: 命中的部分通常便宜很多（DeepSeek 约为十分之一）。
    cached_tokens: int = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    #: 模型输出。请求了 response_schema 时这里应当是一个 JSON 对象的文本。
    text: str
    provider: str
    model: str
    usage: TokenUsage | None = None
    #: 这次实际使用的结构化输出方式（没有请求结构化输出时为空）
    structured_mode: StructuredMode | None = None
    #: 输出是否因为达到长度上限而被截断
    truncated: bool = False
    raw: dict[str, Any] | None = None


class LLMProvider(ABC):
    """模型后端的统一接口。"""

    #: 后端类型名，对应 config/models.toml 中的 type
    type_name: str = ""

    def __init__(self, model: str = "") -> None:
        self.model = model

    @abstractmethod
    def generate(self, request: LLMRequest, cancel: CancelToken | None = None) -> LLMResponse:
        """发送一次请求并返回完整结果。失败时抛出 LLMProviderError。

        cancel 被触发后应当尽快放弃并抛出 kind="cancelled" 的 LLMProviderError。
        """

    def prepare(self) -> None:
        """提前完成耗时的准备工作（例如载入体积很大的组件），让第一次请求不必再等。

        由调用方放在后台线程里执行；不调用也可以，第一次 generate 时会自动完成。
        不联网，不发送任何请求。准备失败时不在这里报错，留给 generate 报告。
        """

    def list_models(self, cancel: CancelToken | None = None) -> list[str]:
        """向服务端询问现在可以使用哪些模型，返回模型名称。失败时抛出 LLMProviderError。

        返回的是服务端给出的全部名称，其中可能有不适合对话的（例如向量模型、绘图模型）。
        """
        raise LLMProviderError(f"{self.type_name} 后端不能获取模型列表", kind="config")

    @property
    def requires_network(self) -> bool:
        """该后端是否需要网络或外部服务。"""
        return True

    def describe(self) -> str:
        """给日志和界面看的一句话说明。不得包含密钥。"""
        return f"{self.type_name} / {self.model}"
