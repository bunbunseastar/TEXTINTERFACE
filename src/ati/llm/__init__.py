"""模型后端。"""
from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from ati.llm.anthropic_provider import AnthropicOptions, AnthropicProvider
from ati.llm.api_provider import ApiOptions, APIProvider
from ati.llm.base import (
    CancelToken,
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
    TokenUsage,
)
from ati.llm.mock_provider import MockProvider
from ati.llm.ollama_provider import OllamaOptions, OllamaProvider
from ati.settings.manager import ModelsConfig, ProviderConfig

__all__ = [
    "APIProvider",
    "AnthropicOptions",
    "AnthropicProvider",
    "ApiOptions",
    "CancelToken",
    "LLMMessage",
    "LLMProvider",
    "LLMProviderError",
    "LLMRequest",
    "LLMResponse",
    "MockProvider",
    "OllamaOptions",
    "OllamaProvider",
    "PROVIDER_TYPES",
    "TokenUsage",
    "base_url_of",
    "create_provider",
    "key_variable",
    "list_models",
]

#: 已实现的后端类型
PROVIDER_TYPES = ("mock", "ollama", "api", "anthropic")

#: 容易被误写进配置文件的键：密钥只能通过环境变量提供
_KEY_LIKE_OPTIONS = frozenset({"api_key", "apikey", "key", "token", "secret", "authorization"})


def _parse_options[T: BaseModel](config: ProviderConfig, model: type[T]) -> T:
    options = config.options()
    if _KEY_LIKE_OPTIONS & {name.lower() for name in options}:
        # 不引用具体内容：那很可能就是密钥
        raise LLMProviderError(
            "不要把密钥写在 models.toml 里。请改用 api_key_env 填写环境变量的名字，"
            "并把密钥放进数据文件夹（默认是「文档」里的 Augustine 文件夹）中的 .env 文件"
        )
    try:
        return model.model_validate(options)
    except ValidationError as exc:
        details = []
        for error in exc.errors(include_input=False):
            where = ".".join(str(part) for part in error["loc"]) or "（选项）"
            if error["type"] == "extra_forbidden":
                details.append(f"{where}：{config.type} 后端没有这个选项")
            elif error["type"] == "missing":
                details.append(f"{where}：必须填写")
            else:
                details.append(f"{where}：{error['msg'].removeprefix('Value error, ')}")
        raise LLMProviderError(f"{config.type} 后端的配置不正确 —— {'; '.join(details)}") from None


def _build(config: ProviderConfig, secrets: Callable[[str], str | None] | None) -> LLMProvider:
    if config.type == "mock":
        options = config.options()
        unknown = set(options) - {"responses", "latency_ms"}
        if unknown:
            raise LLMProviderError(f"mock 后端不支持这些选项：{', '.join(sorted(unknown))}")
        return MockProvider(
            model=config.model,
            responses=options.get("responses"),
            latency_ms=options.get("latency_ms", 0),
        )
    if config.type == "ollama":
        return OllamaProvider(config.model, _parse_options(config, OllamaOptions))
    if config.type == "api":
        return APIProvider(config.model, _parse_options(config, ApiOptions), secrets)
    if config.type == "anthropic":
        return AnthropicProvider(config.model, _parse_options(config, AnthropicOptions), secrets)
    raise LLMProviderError(
        f"未知的模型后端类型：{config.type!r}（可以使用的类型：{', '.join(PROVIDER_TYPES)}）"
    )


def key_variable(config: ProviderConfig) -> str:
    """这个后端的密钥保存在哪个变量里（.env 里等号左边的名字）。不需要密钥时返回空字符串。"""
    if config.type == "api":
        return str(config.options().get("api_key_env") or "")
    if config.type == "anthropic":
        return str(config.options().get("api_key_env") or AnthropicOptions.model_fields["api_key_env"].default)
    return ""


def base_url_of(config: ProviderConfig) -> str:
    """这个后端的接口地址。没有地址的后端（mock）返回空字符串。"""
    options = config.options()
    if config.type == "api":
        return str(options.get("base_url") or "")
    if config.type == "ollama":
        return str(options.get("base_url") or OllamaOptions.model_fields["base_url"].default)
    if config.type == "anthropic":
        return str(options.get("base_url") or AnthropicOptions.model_fields["base_url"].default)
    return ""


def create_provider(
    models: ModelsConfig,
    name: str | None = None,
    *,
    secrets: Callable[[str], str | None] | None = None,
    model: str | None = None,
    role: str = "chat",
) -> LLMProvider:
    """按模型配置创建后端。name 为空时使用这项用途（默认是对话）选定的后端。

    model 不为空时使用这个模型名称，否则使用这项用途选定的模型（没有单独选就用后端自己的 model）。
    secrets 是按名字查找密钥的函数（见 ati.settings.secrets.SecretStore）。
    """
    key = name or models.role_provider(role) or models.active
    if key not in models.providers:
        raise LLMProviderError(f"models.toml 中没有名为 {key!r} 的后端")
    config = models.resolved(key, role)
    if model:
        config = config.model_copy(update={"model": model})
    return _build(config, secrets)


def list_models(
    models: ModelsConfig,
    name: str,
    *,
    secrets: Callable[[str], str | None] | None = None,
    cancel: CancelToken | None = None,
) -> list[str]:
    """向名为 name 的后端询问现在可以使用哪些模型。这个后端还没有填 model 也可以问。"""
    if name not in models.providers:
        raise LLMProviderError(f"models.toml 中没有名为 {name!r} 的后端")
    config = models.providers[name]
    if not config.model:
        config = config.model_copy(update={"model": "-"})  # 只是为了能创建后端；询问列表用不到它
    return _build(config, secrets).list_models(cancel)
