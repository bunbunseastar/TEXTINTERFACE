"""Anthropic Provider：通过 Anthropic 官方 SDK 连接 Claude（Messages 接口）。

和通用的 api 后端（OpenAI 兼容接口）的区别：

- 系统提示词单独放在 system 里，并打上缓存标记：角色资料和动作说明每一轮都相同，
  缓存之后重复的部分按很低的价格计费。
- 结构化输出使用 output_config.format（JSON Schema）。Claude 只接受「严格」写法的结构
  （LLMRequest.strict_schema）；服务端不接受时自动退回到只靠提示词约束输出。
- 当前的 Claude 模型不接受 temperature 这类采样参数，也不能强制指定工具，所以这里都不发送。
- 思考（thinking）由模型自己决定用多少，可以用 effort 调整。思考内容不会进入对话，也不会显示。
- 使用流式接收：模型思考较久时连接不会因为长时间没有数据而被中间设备断开。
  程序仍然等完整的结果出来之后才交给上层，不会把半截内容显示出来。

密钥只从环境变量或 .env 读取（配置里只写变量名 api_key_env），并且总是显式传给 SDK，
所以 SDK 不会自己去读别的环境变量里的密钥或接口地址。

官方 SDK 体积很大，载入它要好几秒。所以创建后端时只确认它已经安装，真正的载入放在后台线程
（prepare，或者第一次请求时），不占用界面线程。
"""
from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ati.llm.base import (
    NO_AUDIO,
    CancelToken,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
    StructuredMode,
    TokenUsage,
)
from ati.llm.http import Deadline, is_loopback, redact, status_error
from ati.llm.http_provider import HttpProvider, check_base_url, check_key_env_name, load_key

DEFAULT_BASE_URL = "https://api.anthropic.com"

#: 报错出现在流式输出中途时（HTTP 状态码已经是 200），按错误类型对应到状态码
_STREAM_ERROR_STATUS = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
}


class AnthropicOptions(BaseModel):
    """config/models.toml 中 type = "anthropic" 的后端可以使用的选项。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: 接口地址。一般不用改；通过自己的网关或代理服务访问 Claude 时才需要。
    base_url: str = DEFAULT_BASE_URL
    #: 保存密钥的环境变量名
    api_key_env: str = Field(default="ANTHROPIC_API_KEY", min_length=1)
    #: 一次请求最多等多久（秒），包括模型思考的时间
    timeout_seconds: float = Field(default=180.0, gt=0, le=1800.0)
    structured_output: Literal["json_schema", "none"] = "json_schema"
    #: 输出长度上限。模型的思考也算在里面，所以不要设得太小。
    max_tokens: int = Field(default=8192, ge=256, le=128_000)
    #: 思考的投入程度。留空表示使用模型自己的默认值。越低越快、越省钱。
    effort: Literal["", "low", "medium", "high", "xhigh", "max"] = ""
    #: 是否缓存系统提示词（角色资料和动作说明）
    prompt_cache: bool = True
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


SDK_MISSING = (
    "还没有安装 Claude 的官方组件（anthropic）。请关闭程序后重新双击「启动ATI.cmd」，"
    "它会自动补装；也可以手动运行 .venv\\Scripts\\python.exe -m pip install -e ."
)


def _sdk_installed() -> bool:
    """只确认组件在不在，不载入它（载入很慢）。"""
    try:
        return importlib.util.find_spec("anthropic") is not None
    except (ImportError, ValueError):
        return False


def _load_sdk() -> Any:
    try:
        import anthropic
    except ImportError:
        raise LLMProviderError(SDK_MISSING) from None
    return anthropic


def split_messages(messages: list[LLMMessage]) -> tuple[str, list[dict[str, Any]]]:
    """把统一格式的消息拆成 Claude 接口需要的 system 文字和 user / assistant 交替的对话。
    带图片的消息写成内容块（先图片，后文字）。"""
    system_parts: list[str] = []
    turns: list[dict[str, Any]] = []
    images: list[list[Any]] = []
    if any(message.audios for message in messages):
        raise LLMProviderError(NO_AUDIO)
    for message in messages:
        if not message.content.strip() and not message.images:
            continue
        if message.role == "system":
            system_parts.append(message.content)
        elif turns and turns[-1]["role"] == message.role:
            # Claude 要求 user 和 assistant 严格交替：相邻的同一方消息合并成一条
            turns[-1]["content"] += "\n\n" + message.content
            images[-1] += message.images
        else:
            turns.append({"role": message.role, "content": message.content})
            images.append(list(message.images))
    if not turns or turns[0]["role"] != "user" or turns[-1]["role"] != "user":
        raise LLMProviderError("发给 Claude 的对话必须以用户消息开头，并以用户消息结尾")
    for turn, pictures in zip(turns, images):
        if pictures:
            turn["content"] = [
                {"type": "image", "source": {"type": "base64", "media_type": p.media_type, "data": p.data}}
                for p in pictures
            ] + [{"type": "text", "text": turn["content"] or "（见图）"}]
    return "\n\n".join(system_parts), turns


#: 获取模型列表最多等多久（秒）、最多取多少个
LIST_MODELS_TIMEOUT = 30.0
LIST_MODELS_LIMIT = 500


class AnthropicProvider(HttpProvider):
    type_name = "anthropic"
    downgrade = {"json_schema": "none"}

    def __init__(
        self,
        model: str,
        options: AnthropicOptions,
        secrets: Callable[[str], str | None] | None = None,
    ) -> None:
        if not model:
            raise LLMProviderError("anthropic 后端必须填写 model（例如 claude-opus-5-5）")
        self.options = options
        self._api_key = load_key(secrets, options.api_key_env)
        if not _sdk_installed():
            raise LLMProviderError(SDK_MISSING)
        self._sdk_module: Any = None
        self._sdk_lock = threading.Lock()
        super().__init__(model=model, structured_mode=options.structured_output)

    @property
    def _sdk(self) -> Any:
        """Anthropic 官方 SDK。第一次用到时才载入（要好几秒，所以不能在界面线程里做）。"""
        with self._sdk_lock:
            if self._sdk_module is None:
                self._sdk_module = _load_sdk()
            return self._sdk_module

    def prepare(self) -> None:
        try:
            self._client().close()  # 载入 SDK，并让它把第一次建立连接要用的部分也准备好
        except Exception:  # noqa: BLE001 - 准备失败留给 generate 去报告
            pass

    def describe(self) -> str:
        where = "" if self.options.base_url.rstrip("/") == DEFAULT_BASE_URL else f" @ {self.options.base_url}"
        return f"anthropic / {self.model}{where}"

    def list_models(self, cancel: CancelToken | None = None) -> list[str]:
        """Claude 现在可以使用的模型（SDK 的 models.list，会自动翻页）。"""
        if cancel is not None:
            cancel.raise_if_cancelled()
        client = self._client()
        if cancel is not None:
            cancel.on_cancel(client.close)
        watchdog = Deadline(LIST_MODELS_TIMEOUT, client.close)
        try:
            names: list[str] = []
            for model in client.models.list():
                name = getattr(model, "id", None)
                if isinstance(name, str) and name and name not in names:
                    names.append(name)
                if len(names) >= LIST_MODELS_LIMIT:
                    break
            return names
        except Exception as exc:  # noqa: BLE001 - 统一转换成带种类的错误
            raise self._convert(exc, cancel, watchdog) from exc
        finally:
            watchdog.stop()
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    # ---- 请求 ----

    def _params(self, request: LLMRequest, mode: StructuredMode) -> tuple[dict[str, Any], bool]:
        system, turns = split_messages(request.messages)
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens or self.options.max_tokens,
            "messages": turns,
        }
        if system:
            block: dict[str, Any] = {"type": "text", "text": system}
            if self.options.prompt_cache:
                block["cache_control"] = {"type": "ephemeral"}
            params["system"] = [block]

        output_config: dict[str, Any] = {}
        if self.options.effort:
            output_config["effort"] = self.options.effort
        structured = (
            mode == "json_schema" and request.response_schema is not None and request.strict_schema is not None
        )
        if structured:
            output_config["format"] = {"type": "json_schema", "schema": request.strict_schema}
        if output_config:
            params["output_config"] = output_config
        return params, structured

    def _client(self) -> Any:
        sdk = self._sdk
        options = self.options
        kwargs: dict[str, Any] = {}
        if not options.use_system_proxy or is_loopback(_host(options.base_url)):
            # 不使用系统和环境变量里的代理设置。访问本机地址从不走代理。
            # （SDK 默认会按环境里的代理设置为各种地址挂上代理；这里把它们逐个改回直连。）
            kwargs["http_client"] = sdk.DefaultHttpxClient(
                trust_env=False, mounts={"all://": None, "http://": None, "https://": None}
            )
        return sdk.Anthropic(
            api_key=self._api_key,
            base_url=options.base_url,
            # 连接阶段不需要等那么久；其余阶段指「多久没有收到任何数据」
            timeout=sdk.Timeout(options.timeout_seconds, connect=min(options.timeout_seconds, 20.0)),
            # 重试由 Agent 统一负责（有次数上限和频率限制），SDK 自己不再重试
            max_retries=0,
            **kwargs,
        )

    def _call(self, request: LLMRequest, mode: StructuredMode, cancel: CancelToken | None) -> LLMResponse:
        params, structured = self._params(request, mode)
        if cancel is not None:
            cancel.raise_if_cancelled()
        client = self._client()
        # 取消和总时限都通过关闭连接实现：正在等待的请求会立刻结束
        if cancel is not None:
            cancel.on_cancel(client.close)
        watchdog = Deadline(self.options.timeout_seconds, client.close)
        try:
            with client.messages.stream(**params) as stream:
                message = stream.get_final_message()
        except Exception as exc:  # noqa: BLE001 - 统一转换成带种类的错误
            raise self._convert(exc, cancel, watchdog) from exc
        finally:
            watchdog.stop()
            client.close()
        if cancel is not None:
            cancel.raise_if_cancelled()
        return self._response(message, request, structured)

    # ---- 应答 ----

    def _response(self, message: Any, request: LLMRequest, structured: bool) -> LLMResponse:
        stop_reason = getattr(message, "stop_reason", None)
        if stop_reason is None:
            raise LLMProviderError("连接在模型输出完之前断开了", kind="connection", retryable=True)
        if stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None)
            reason = f"（类别：{category}）" if isinstance(category, str) and category else ""
            raise LLMProviderError(f"Claude 的安全机制拒绝了这次请求{reason}", kind="refused")

        # 只取文字部分。思考内容（thinking）不读取、不保存、不显示。
        text = "".join(
            block.text
            for block in getattr(message, "content", None) or []
            if getattr(block, "type", None) == "text" and isinstance(getattr(block, "text", None), str)
        )
        if not text.strip():
            if stop_reason == "max_tokens":
                raise LLMProviderError(
                    "模型还没有写出内容就达到了输出长度上限（思考也算在长度里）。"
                    "请在 models.toml 里把这个后端的 max_tokens 调大",
                    kind="invalid_response",
                )
            raise LLMProviderError("模型没有返回任何内容", kind="invalid_response", retryable=True)

        usage = getattr(message, "usage", None)
        cache_read = _count(getattr(usage, "cache_read_input_tokens", None))
        cache_written = _count(getattr(usage, "cache_creation_input_tokens", None))
        return LLMResponse(
            text=text,
            provider=self.type_name,
            model=self.model,
            usage=TokenUsage(
                # input_tokens 只是没有命中缓存的部分；三项相加才是这次输入的总量
                prompt_tokens=_count(getattr(usage, "input_tokens", None)) + cache_read + cache_written,
                completion_tokens=_count(getattr(usage, "output_tokens", None)),
                cached_tokens=cache_read,
            ),
            structured_mode=("json_schema" if structured else "none") if request.response_schema is not None else None,
            truncated=stop_reason == "max_tokens",
            raw={
                "stop_reason": stop_reason,
                "id": getattr(message, "id", None),
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_written,
            },
        )

    # ---- 错误 ----

    def _convert(self, exc: Exception, cancel: CancelToken | None, watchdog: Deadline) -> LLMProviderError:
        if isinstance(exc, LLMProviderError):
            return exc
        if cancel is not None and cancel.cancelled:
            return LLMProviderError("请求已取消", kind="cancelled")
        sdk = self._sdk
        secrets = (self._api_key,)
        seconds = self.options.timeout_seconds
        where = self.options.base_url
        if watchdog.expired:
            return LLMProviderError(f"Claude 没有在 {seconds:g} 秒内给出完整的回应", kind="timeout", retryable=True)

        if isinstance(exc, sdk.APIStatusError):
            body = getattr(exc, "body", None)
            status = exc.status_code
            if status == 200:
                error = body.get("error") if isinstance(body, dict) else None
                error_type = error.get("type") if isinstance(error, dict) else None
                status = _STREAM_ERROR_STATUS.get(error_type, 500)
            text = json.dumps(body, ensure_ascii=False) if isinstance(body, (dict, list)) else str(body or "")
            return status_error(status, text, secrets)
        if isinstance(exc, sdk.APITimeoutError) or _is_named(exc, "TimeoutException"):
            return LLMProviderError(
                f"等待 Claude 响应超时（超过 {seconds:g} 秒没有收到数据）", kind="timeout", retryable=True
            )
        if isinstance(exc, sdk.APIConnectionError) or _from_module(exc, "httpx2", "httpcore2"):
            cause = exc.__cause__ if isinstance(exc, sdk.APIConnectionError) and exc.__cause__ else exc
            reason = redact(str(cause) or type(cause).__name__, secrets)
            return LLMProviderError(f"无法连接 {where}：{reason}", kind="connection", retryable=True)
        # 其余情况：对方返回的不是 Claude 接口的格式（多半是 base_url 填错了）
        return LLMProviderError(
            f"{where} 返回的内容不是 Claude 接口的格式：{type(exc).__name__} {redact(str(exc), secrets)}".rstrip(),
            kind="invalid_response",
        )


def _host(url: str) -> str | None:
    from urllib.parse import urlsplit

    return urlsplit(url).hostname


def _is_named(exc: BaseException, name: str) -> bool:
    return any(cls.__name__ == name for cls in type(exc).__mro__)


def _from_module(exc: BaseException, *modules: str) -> bool:
    return type(exc).__module__.split(".")[0] in modules


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
