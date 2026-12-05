"""Mock Provider：不联网、不需要 API Key、不需要下载模型的测试后端。

只用于开发和测试。默认把用户发来的文字原样回显，并加上 [mock] 标记，
用来检验从输入到输出的整条线路是否正确。结果完全确定，
**不是角色台词，也不代表任何模型的自主决策**。

请求了结构化输出（response_schema）时，回显会被包成一条 type_text 动作，
格式和真实模型应当返回的一样，这样测试后端走的是和真实模型完全相同的执行路径。
"""
from __future__ import annotations

import json
from collections.abc import Sequence

from ati.llm.base import CancelToken, LLMProvider, LLMProviderError, LLMRequest, LLMResponse, TokenUsage

MOCK_TAG = "[mock]"
MAX_LATENCY_MS = 60_000


class MockProvider(LLMProvider):
    type_name = "mock"

    def __init__(
        self,
        model: str = "mock-echo",
        responses: Sequence[str] | None = None,
        latency_ms: int = 0,
    ) -> None:
        super().__init__(model=model or "mock-echo")
        if responses is not None:
            if isinstance(responses, str) or not all(isinstance(r, str) for r in responses):
                raise LLMProviderError("mock 的 responses 必须是字符串列表")
            if len(responses) == 0:
                raise LLMProviderError("mock 的 responses 不能为空列表")
        if isinstance(latency_ms, bool) or not isinstance(latency_ms, int) or not 0 <= latency_ms <= MAX_LATENCY_MS:
            raise LLMProviderError(f"mock 的 latency_ms 必须是 0 到 {MAX_LATENCY_MS} 之间的整数")
        self._responses: tuple[str, ...] | None = tuple(responses) if responses is not None else None
        self._latency_ms = latency_ms
        self._call_count = 0

    @property
    def requires_network(self) -> bool:
        return False

    @property
    def call_count(self) -> int:
        return self._call_count

    def describe(self) -> str:
        return f"mock / {self.model}（测试后端，不是真实模型）"

    def list_models(self, cancel: CancelToken | None = None) -> list[str]:
        return [self.model]

    def generate(self, request: LLMRequest, cancel: CancelToken | None = None) -> LLMResponse:
        index = self._call_count
        self._call_count += 1
        cancel = cancel or CancelToken()

        if self._latency_ms:
            # 模拟真实模型的等待时间，用来测试界面在等待期间不会卡住
            cancel.wait(self._latency_ms / 1000.0)
        cancel.raise_if_cancelled()

        if self._responses is not None:
            text = self._responses[index % len(self._responses)]
        else:
            # 结构化请求的最后一条消息是程序组装的整段上下文，用户原话在 trace 里。
            # 自主唤醒没有用户原话，就回显事件类型，用来确认调度器确实唤醒了一次。
            event = request.trace.get("event")
            if event and event != "user_message":
                source = f"（没有用户消息，事件：{event}）"
            else:
                source = request.trace.get("user_text", request.messages[-1].content)
            text = f"{MOCK_TAG} #{self._call_count} 回显：{source}"

        structured = request.response_schema is not None
        if structured and not text.lstrip().startswith("{"):
            # 以 { 开头的自定义测试数据视为「模型的原始输出」，原样返回；其余包成一条打字动作
            text = json.dumps(
                {"actions": [{"action": "type_text", "params": {"text": text}}]}, ensure_ascii=False
            )

        return LLMResponse(
            text=text,
            provider=self.type_name,
            model=self.model,
            structured_mode="none" if structured else None,
            usage=TokenUsage(
                prompt_tokens=sum(len(m.content) for m in request.messages),
                completion_tokens=len(text),
            ),
            raw={"mock": True, "call_index": index},
        )
