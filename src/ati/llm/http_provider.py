"""联网的模型后端的公共部分：结构化输出方式的选择与自动降级，以及配置项的共同检查。

「优先使用模型支持的结构化输出或 Tool Calling；不支持时使用严格的 JSON 输出协议。」
具体做法：按配置的方式请求；如果服务端明确表示不接受（HTTP 400 / 422），
自动换成更简单的方式再试一次，成功后本次运行期间都使用这个方式。

    json_schema → json_object → none        tool → none

（Claude 后端只有 json_schema → none 这一级。）

none 表示不使用任何接口层面的约束，只靠提示词里的 JSON 输出协议。
无论哪种方式，模型的输出都还要经过程序自己的解析和校验。
"""
from __future__ import annotations

import logging
from abc import abstractmethod
from collections.abc import Callable, Mapping

from ati.llm.base import CancelToken, LLMProvider, LLMProviderError, LLMRequest, LLMResponse, StructuredMode
from ati.settings.secrets import is_valid_name

log = logging.getLogger("ati.llm")

_DOWNGRADE: dict[StructuredMode, StructuredMode] = {
    "json_schema": "json_object",
    "json_object": "none",
    "tool": "none",
}
_UNSUPPORTED_STATUS = frozenset({400, 422})


def check_base_url(value: str) -> str:
    """配置项 base_url 的检查（给各后端的选项模型使用）。"""
    if not value.startswith(("http://", "https://")):
        raise ValueError("base_url 必须以 http:// 或 https:// 开头")
    return value


def check_key_env_name(value: str) -> str:
    """配置项 api_key_env 的检查。报错不能包含 value 本身——用户很可能误把密钥填在了这里。"""
    if value and (not is_valid_name(value) or len(value) > 64 or value.lower().startswith("sk-")):
        raise ValueError(
            "api_key_env 应填写环境变量的名字（例如 MY_API_KEY），不是密钥本身。密钥请放进 .env 文件"
        )
    return value


def load_key(secrets: Callable[[str], str | None] | None, name: str) -> str:
    """按变量名取出密钥。找不到时报错（报错里只有变量名）。"""
    key = secrets(name) if secrets is not None else None
    if not key:
        raise LLMProviderError(
            f"没有找到密钥：环境变量 {name} 没有设置。"
            f"请在数据文件夹（默认是「文档」里的 Augustine 文件夹）里的 .env 文件中加一行 {name}=你的密钥"
        )
    return key


class HttpProvider(LLMProvider):
    #: 服务端不接受某种结构化输出方式时，换成哪一种
    downgrade: Mapping[StructuredMode, StructuredMode] = _DOWNGRADE

    def __init__(self, model: str, structured_mode: StructuredMode) -> None:
        super().__init__(model=model)
        self._structured_mode: StructuredMode = structured_mode

    @property
    def structured_mode(self) -> StructuredMode:
        """当前使用的结构化输出方式（可能已经从配置的方式降级）。"""
        return self._structured_mode

    @abstractmethod
    def _call(self, request: LLMRequest, mode: StructuredMode, cancel: CancelToken | None) -> LLMResponse:
        """用指定的结构化输出方式发送一次请求。"""

    def generate(self, request: LLMRequest, cancel: CancelToken | None = None) -> LLMResponse:
        if request.response_schema is None:
            return self._call(request, "none", cancel)

        mode = self._structured_mode
        try:
            return self._call(request, mode, cancel)
        except LLMProviderError as first:
            if first.status not in _UNSUPPORTED_STATUS or mode not in self.downgrade:
                raise
            original = first

        # 服务端可能不支持这种结构化输出方式：逐级换成更简单的方式。
        # 只有换了之后真的成功才记住；否则说明问题不在这里，报告最初的错误。
        while mode in self.downgrade:
            mode = self.downgrade[mode]
            try:
                response = self._call(request, mode, cancel)
            except LLMProviderError as exc:
                if exc.kind == "cancelled":
                    raise
                if exc.status in _UNSUPPORTED_STATUS:
                    continue
                raise original from exc
            log.warning(
                "模型后端 %s 不接受结构化输出方式 %s，已改用 %s（%s）",
                self.describe(),
                self._structured_mode,
                mode,
                original,
            )
            self._structured_mode = mode
            return response
        raise original
