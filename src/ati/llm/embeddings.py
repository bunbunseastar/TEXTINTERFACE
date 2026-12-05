"""向量模型：把一段文字变成一串数字（向量），意思相近的文字，向量也相近。

长期记忆用它「按意思想起来」（见 ati.memory.semantic）。在「模型配置」里给「记忆库向量」选了服务和模型才会用到；
没选时程序照旧只按字面查找，什么都不会坏。

支持两种接口：

- type = "api"：OpenAI 兼容的 POST <base_url>/embeddings（智谱、硅基流动、OpenAI 等）。
- type = "ollama"：本机 Ollama 的 POST <base_url>/api/embed。

网络请求沿用 ati.llm.http（标准库），只在后台线程里调用。密钥的规矩和对话模型一样：只从 .env 按变量名读取，
报错里不会出现密钥。
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ati.llm.api_provider import ApiOptions, _embedded_error
from ati.llm.base import CancelToken, LLMProviderError
from ati.llm.http import post_json
from ati.llm.http_provider import load_key
from ati.llm.ollama_provider import OllamaOptions
from ati.settings.manager import ModelsConfig, ProviderConfig

ROLE = "embedding"
#: 一次请求最多送几段文字（各家上限不同，这个数对常见的服务都安全）
BATCH_SIZE = 16
#: 一段文字最多送多少个字（记忆和资料库的条目都远短于这个）
MAX_INPUT_CHARS = 2000
#: 一次请求最多等多久（秒）
EMBED_TIMEOUT = 60.0


@dataclass(frozen=True)
class EmbeddingResult:
    #: 每段文字一个向量，已经归一化（长度为 1），所以两个向量的点积就是余弦相似度
    vectors: list[list[float]]
    #: 服务端报告的用量（没有报告时是 0）
    tokens: int = 0


def normalize(vector: Sequence[float]) -> list[float]:
    length = math.sqrt(math.sumprod(vector, vector))
    if not length or not math.isfinite(length):
        raise LLMProviderError("向量模型返回了全是 0 或者不是数字的向量", kind="invalid_response")
    return [float(value) / length for value in vector]


def _clip(texts: Sequence[str]) -> list[str]:
    clipped = [text.strip()[:MAX_INPUT_CHARS] for text in texts]
    if not clipped or any(not text for text in clipped):
        raise LLMProviderError("不能给空白的文字算向量", kind="invalid_response")
    return clipped


def _check_vectors(raw: Any, count: int) -> list[list[float]]:
    if not isinstance(raw, list) or len(raw) != count:
        raise LLMProviderError(
            f"向量模型返回的向量个数不对（送了 {count} 段，收到 {len(raw) if isinstance(raw, list) else 0} 个）",
            kind="invalid_response",
        )
    vectors = []
    dim = None
    for item in raw:
        if not isinstance(item, list) or not item or not all(isinstance(v, (int, float)) for v in item):
            raise LLMProviderError("向量模型返回的内容不是一串数字", kind="invalid_response")
        if dim is not None and len(item) != dim:
            raise LLMProviderError("向量模型返回的向量长短不一", kind="invalid_response")
        dim = len(item)
        vectors.append(normalize(item))
    return vectors


class EmbeddingClient(ABC):
    def __init__(self, provider_name: str, model: str, dimensions: int = 0) -> None:
        if not model:
            raise LLMProviderError("「记忆库向量」还没有填模型名称")
        self.provider_name = provider_name
        self.model = model
        #: 要求的维数；0 表示用模型自己的默认值
        self.dimensions = dimensions

    @property
    def signature(self) -> str:
        """这个向量模型的「身份」：存进数据库的每个向量都记着它。换了模型（或维数）就要重新算。"""
        base = f"{self.provider_name}/{self.model}"
        return f"{base}@{self.dimensions}" if self.dimensions else base

    def describe(self) -> str:
        return self.signature

    @abstractmethod
    def embed(self, texts: Sequence[str], cancel: CancelToken | None = None) -> EmbeddingResult:
        """在后台线程里调用。失败时抛出 LLMProviderError。"""


class OpenAIEmbeddings(EmbeddingClient):
    """OpenAI 兼容的 /embeddings 接口。"""

    def __init__(
        self,
        provider_name: str,
        model: str,
        options: ApiOptions,
        secrets: Callable[[str], str | None] | None,
        dimensions: int = 0,
    ) -> None:
        super().__init__(provider_name, model, dimensions)
        self.options = options
        self._api_key = load_key(secrets, options.api_key_env) if options.api_key_env else ""
        self._url = options.base_url.rstrip("/") + "/embeddings"

    def embed(self, texts: Sequence[str], cancel: CancelToken | None = None) -> EmbeddingResult:
        inputs = _clip(texts)
        body: dict[str, Any] = {"model": self.model, "input": inputs}
        if self.dimensions:
            body["dimensions"] = self.dimensions
        headers = dict(self.options.extra_headers)
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        timeout = min(self.options.timeout_seconds, EMBED_TIMEOUT)
        data = post_json(
            self._url,
            body,
            headers=headers,
            timeout=timeout,
            cancel=cancel,
            secrets=(self._api_key,),
            use_system_proxy=self.options.use_system_proxy,
            deadline=timeout,
        )
        error = _embedded_error(data, (self._api_key,))
        if error is not None:
            raise error
        items = data.get("data")
        if not isinstance(items, list):
            raise LLMProviderError("向量模型返回的内容里没有 data", kind="invalid_response")
        try:
            ordered = sorted(items, key=lambda item: int(item.get("index", 0)))
            raw = [item.get("embedding") for item in ordered]
        except (AttributeError, TypeError, ValueError):
            raise LLMProviderError("向量模型返回的 data 格式不对", kind="invalid_response") from None
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tokens = usage.get("total_tokens") or usage.get("prompt_tokens") or 0
        return EmbeddingResult(_check_vectors(raw, len(inputs)), int(tokens) if isinstance(tokens, int) else 0)


class OllamaEmbeddings(EmbeddingClient):
    """本机 Ollama 的 /api/embed 接口。"""

    def __init__(self, provider_name: str, model: str, options: OllamaOptions, dimensions: int = 0) -> None:
        super().__init__(provider_name, model, dimensions)
        self.options = options
        self._url = options.base_url.rstrip("/") + "/api/embed"

    def embed(self, texts: Sequence[str], cancel: CancelToken | None = None) -> EmbeddingResult:
        inputs = _clip(texts)
        body: dict[str, Any] = {"model": self.model, "input": inputs}
        if self.dimensions:
            body["dimensions"] = self.dimensions
        if self.options.keep_alive:
            body["keep_alive"] = self.options.keep_alive
        timeout = self.options.timeout_seconds
        data = post_json(
            self._url,
            body,
            timeout=timeout,
            cancel=cancel,
            use_system_proxy=self.options.use_system_proxy,
            deadline=timeout,
        )
        if isinstance(data.get("error"), str):
            raise LLMProviderError(f"Ollama 报错：{data['error'][:300]}", kind="http")
        tokens = data.get("prompt_eval_count")
        return EmbeddingResult(_check_vectors(data.get("embeddings"), len(inputs)), tokens if isinstance(tokens, int) else 0)


def create_embedding_client(
    models: ModelsConfig,
    *,
    secrets: Callable[[str], str | None] | None = None,
    dimensions: int = 0,
) -> EmbeddingClient | None:
    """按「模型配置」里「记忆库向量」的选择创建。没有选时返回 None；选了但配置不对时抛出 LLMProviderError。"""
    from ati.llm import _parse_options  # 避免循环导入

    name = models.role_provider(ROLE)
    if name is None:
        return None
    model = models.role_model(ROLE)
    config: ProviderConfig = models.providers[name]
    if not model:
        raise LLMProviderError(f"「记忆库向量」选了 {config.label or name}，但还没有填模型名称")
    if config.type == "api":
        return OpenAIEmbeddings(name, model, _parse_options(config, ApiOptions), secrets, dimensions)
    if config.type == "ollama":
        return OllamaEmbeddings(name, model, _parse_options(config, OllamaOptions), dimensions)
    raise LLMProviderError(f"{config.type} 类型的后端不能提供向量模型")


__all__ = [
    "BATCH_SIZE",
    "EmbeddingClient",
    "EmbeddingResult",
    "OllamaEmbeddings",
    "OpenAIEmbeddings",
    "create_embedding_client",
    "normalize",
]
