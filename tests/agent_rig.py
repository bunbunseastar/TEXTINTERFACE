"""Agent 测试的公共部件：按脚本返回内容的假模型后端，以及把各部分装在一起的测试台。

ScriptedProvider 不是模型：它按测试写好的顺序返回文字或抛出错误，
用来检查 Agent 对各种模型行为（正常、沉默、乱写、出错、很慢）的处理。
测试里出现的文字都带 [测试] 标记，不是角色台词。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from ati.actions import ActionExecutor, PermissionManager, build_default_registry
from ati.body.terminal import TerminalBody
from ati.core.agent import Agent
from ati.core.character import CharacterLoader
from ati.core.context import ContextBuilder
from ati.core.events import Event, EventBus
from ati.core.model_runner import ModelRunner
from ati.core.scheduler import Scheduler
from ati.llm.base import CancelToken, LLMProvider, LLMRequest, LLMResponse, TokenUsage
from ati.settings import AgentSection, AppConfig, AutonomySection, TypingSection

SYSTEM_PROMPT = "[测试] 系统提示词"
DECISION_PROMPT = "[测试] 决策提示词"
SILENCE = '{"actions": []}'


def decision(*actions: dict[str, Any], **extra: Any) -> str:
    return json.dumps({"actions": list(actions), **extra}, ensure_ascii=False)


def say(text: str, **params: Any) -> dict[str, Any]:
    return {"action": "type_text", "params": {"text": text, **params}}


def act(name: str, **params: Any) -> dict[str, Any]:
    return {"action": name, "params": params} if params else {"action": name}


class ScriptedProvider(LLMProvider):
    type_name = "scripted"

    def __init__(self, *steps: Any, delay: float = 0.0, model: str = "scripted-model") -> None:
        super().__init__(model)
        #: 每一步可以是：文字（模型的原始输出）、LLMResponse、异常（调用失败）、函数（根据请求生成文字）
        self.steps = list(steps)
        self.delay = delay
        self.requests: list[LLMRequest] = []
        self.cancelled = 0

    @property
    def requires_network(self) -> bool:
        return False

    def generate(self, request: LLMRequest, cancel: CancelToken | None = None) -> LLMResponse:
        cancel = cancel or CancelToken()
        self.requests.append(request)
        step = self.steps.pop(0) if self.steps else SILENCE
        if self.delay and cancel.wait(self.delay):
            self.cancelled += 1
        cancel.raise_if_cancelled()
        if isinstance(step, Exception):
            raise step
        if callable(step):
            step = step(request)
        if isinstance(step, LLMResponse):
            return step
        return LLMResponse(
            text=step, provider=self.type_name, model=self.model, usage=TokenUsage(prompt_tokens=1, completion_tokens=1)
        )


class Rig(SimpleNamespace):
    def send(self, text: str) -> None:
        """模拟用户在窗口里发送一条文字。"""
        self.body.signals.user_message.emit(text)

    def shown(self) -> str:
        """窗口里现在显示的全部文字。"""
        return self.body.window.display.plain_text()

    def settled(self) -> bool:
        return self.agent.state == "idle" and self.agent.pending_messages == 0 and not self.executor.is_busy

    def last_user_message(self, index: int = -1) -> str:
        """第 index 次模型请求里的最后一条消息（当前事件所在的那条）。"""
        return self.provider.requests[index].messages[-1].content

    def close(self) -> None:
        if self.scheduler is not None:
            self.scheduler.stop()
        self.agent.shutdown()
        self.executor.shutdown()
        self.runner.shutdown()
        self.body.window.force_close()
        self.body.window.deleteLater()


def build_rig(
    characters_dir,
    permissions_config,
    *steps: Any,
    provider: LLMProvider | None = None,
    delay: float = 0.0,
    chars_per_second: float = 2000,
    clock=None,
    autonomy: AutonomySection | None = None,
    store=None,
    wall_clock=None,
    today=None,
    prepare=None,
    plain_talk=None,
    reminder=None,
    extra_system=None,
    **agent_options: Any,
) -> Rig:
    """autonomy：给出时同时装上事件总线和调度器（和程序里的接法一样）。
    wall_clock / today：调度器用的时钟和日期，测试里可以手动推进。"""
    agent_options.setdefault("retry_backoff_seconds", 0.0)
    # 大多数测试不关心「等用户发完再回」：默认收到就回（专门的测试会自己设）
    agent_options.setdefault("reply_delay_seconds", 0.0)
    config = AgentSection(**agent_options)
    body = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=chars_per_second)))
    body.window_controller.show()
    registry = build_default_registry()
    permissions = PermissionManager(permissions_config)
    executor = ActionExecutor(registry, permissions, body, window_recoverable=lambda: True)
    provider = provider or ScriptedProvider(*steps, delay=delay)
    runner = ModelRunner(provider)
    bus = scheduler = None
    if autonomy is not None:
        bus = EventBus()
        options = {}
        if wall_clock is not None:
            options["clock"] = wall_clock
        if today is not None:
            options["today"] = today
        scheduler = Scheduler(bus, body, autonomy, store, **options)
    builder = ContextBuilder(
        system_prompt=SYSTEM_PROMPT,
        decision_prompt=DECISION_PROMPT,
        character=CharacterLoader(characters_dir).load("tester"),
        registry=registry,
        permissions=permissions,
        config=config,
        autonomy_status=scheduler.describe_for_model if scheduler is not None else None,
        prefer_window_expression=(lambda: scheduler.settings.prefer_window_expression) if scheduler else None,
        extra_system=extra_system,
    )
    kwargs: dict[str, Any] = {"clock": clock} if clock is not None else {}
    if plain_talk is not None:
        kwargs["plain_talk"] = plain_talk
    if reminder is not None:
        kwargs["reminder"] = reminder
    if scheduler is not None:
        kwargs["autonomy_gate"] = scheduler.blocked_reason
        kwargs["observations"] = scheduler.take_pending
    agent = Agent(body, executor, runner, builder, config=config, prepare=prepare, **kwargs)
    if scheduler is not None:
        agent.request_sent.connect(scheduler.record_call)
        agent.turn_finished.connect(scheduler.on_turn_finished)
        scheduler.wake.connect(agent.wake)
        body.signals.window_event.connect(lambda kind, details: bus.publish(Event(kind, tuple(details))))
    notices: list[str] = []
    states: list[str] = []
    agent.notice.connect(notices.append)
    agent.notice.connect(body.show_notice)
    agent.state_changed.connect(states.append)
    return Rig(
        body=body,
        registry=registry,
        permissions=permissions,
        executor=executor,
        provider=provider,
        runner=runner,
        builder=builder,
        agent=agent,
        notices=notices,
        states=states,
        bus=bus,
        scheduler=scheduler,
    )
