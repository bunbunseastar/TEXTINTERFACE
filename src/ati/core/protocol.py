"""模型输出协议：模型的输出怎样变成可以执行的动作。

模型每次必须返回一个 JSON 对象：

    {"actions": [{"action": "动作名称", "params": {...}}, ...]}

- actions 可以是空列表，代表保持沉默。
- 可以带 next_wake_seconds：希望多久之后再自主醒来。
- 可以带 feeling（P15）：她自己说现在是什么心情，{"mood": 心情词, "intensity": 1–3, "why": 一句话}。
- 最外层不允许出现其他键。

这里只负责把文字解析成结构并检查格式。真正的权限检查、数值限制和执行都在动作系统里
（ati.actions），模型的输出在那里和任何其他来源的指令受到完全相同的约束。

JSON 之外的内容（例如模型写在前后的说明、思考过程）一律丢弃，不会显示在角色窗口里。
"""
from __future__ import annotations

import functools
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ati.actions.registry import ActionRegistry
from ati.actions.schemas import ActionRequest, describe_validation_error
from ati.emotion.model import FEELING_NAMES

#: 一次决定里动作数量的硬性上限（配置里的上限不能超过它）
HARD_MAX_ACTIONS_PER_DECISION = 100
#: 模型建议的下次唤醒时间的上限（秒）
MAX_NEXT_WAKE_SECONDS = 7 * 24 * 3600.0
#: 超过这个长度的模型输出直接视为无效
MAX_OUTPUT_CHARS = 200_000

_THINK_BLOCK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.DOTALL)


class ModelOutputError(Exception):
    """模型的输出不符合协议。说明文字会反馈给模型，让它改正。"""


#: feeling 里「为什么」最长多少字
MAX_FEELING_WHY = 100

FeelingName = Literal[FEELING_NAMES]  # type: ignore[valid-type]


class Feeling(BaseModel):
    """她自己说的心情（P15）。程序把情绪往这个方向拉一大步，不直接覆盖。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mood: FeelingName
    intensity: int = Field(default=2, ge=1, le=3)
    why: str = Field(default="", max_length=MAX_FEELING_WHY)


class BondChange(BaseModel):
    """一次直接相处带来的主观变化。对象由程序绑定，不能指定人设 ID。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, str_strip_whitespace=True)
    target: Literal["user", "other"]
    closeness: int = Field(ge=-3, le=3)
    trust: int = Field(ge=-3, le=3)
    why: str = Field(min_length=1, max_length=100)


class ModelDecision(BaseModel):
    """模型的一次决定。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: 动作指令。每一条的具体内容由动作系统校验。
    actions: list[Any] = Field(max_length=HARD_MAX_ACTIONS_PER_DECISION)
    next_wake_seconds: float | None = Field(default=None, ge=0.0, le=MAX_NEXT_WAKE_SECONDS)
    feeling: Feeling | None = None
    bond: BondChange | None = None

    @property
    def is_silent(self) -> bool:
        return not self.actions

    def to_json(self) -> str:
        # 给对话历史重放用。关系只看已接纳、可被用户纠正的记录，不重放模型原来的提议。
        data: dict[str, Any] = {"actions": self.actions}
        if self.next_wake_seconds is not None:
            data["next_wake_seconds"] = self.next_wake_seconds
        if self.feeling is not None:
            data["feeling"] = self.feeling.model_dump()
        return json.dumps(data, ensure_ascii=False)


def extract_json_object(text: str) -> dict[str, Any]:
    """从模型输出中取出 JSON 对象。

    容忍三种常见的多余内容：思考标签、代码块围栏、JSON 前后的说明文字。
    这些内容全部丢弃。找不到 JSON 对象时抛出 ModelOutputError。
    """
    if len(text) > MAX_OUTPUT_CHARS:
        raise ModelOutputError("输出过长")
    cleaned = _THINK_BLOCK.sub("", text).strip().lstrip("﻿")
    if not cleaned:
        raise ModelOutputError("输出是空的。请返回一个 JSON 对象；不想做任何事时返回 {\"actions\": []}")

    candidates = [cleaned]
    candidates += [match.strip() for match in _CODE_FENCE.findall(cleaned)]
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
        raise ModelOutputError("输出必须是一个 JSON 对象（以 { 开头），不能是数组或其他类型")

    # 前后夹着说明文字：从第一个 { 开始尝试解析
    decoder = json.JSONDecoder()
    start = cleaned.find("{")
    while start != -1:
        try:
            data, _end = decoder.raw_decode(cleaned, start)
        except ValueError:
            start = cleaned.find("{", start + 1)
            continue
        if isinstance(data, dict):
            return data
        start = cleaned.find("{", start + 1)
    raise ModelOutputError("输出里没有合法的 JSON 对象")


def parse_model_output(text: str, *, max_actions: int = HARD_MAX_ACTIONS_PER_DECISION) -> ModelDecision:
    """把模型输出解析为一次决定。格式不对时抛出 ModelOutputError。"""
    data = extract_json_object(text)
    if "actions" not in data:
        raise ModelOutputError('JSON 对象里必须有 "actions" 列表；不想做任何事时写 "actions": []')
    try:
        decision = ModelDecision.model_validate(data)
    except ValidationError as exc:
        raise ModelOutputError(f"输出的结构不对：{describe_validation_error(exc)}") from exc
    if len(decision.actions) > max_actions:
        raise ModelOutputError(f"一次最多返回 {max_actions} 个动作，这次有 {len(decision.actions)} 个")
    return decision


def validate_actions(registry: ActionRegistry, actions: list[Any]) -> list[str]:
    """执行前先检查每条动作的格式、名称和参数。返回发现的问题（空列表表示都没问题）。

    这只是提前发现模型写错的地方，好让它在任何动作执行之前改正。
    权限、数值范围和频率仍然由动作执行器在执行时检查。
    """
    problems: list[str] = []
    for position, item in enumerate(actions, start=1):
        try:
            request = item if isinstance(item, ActionRequest) else ActionRequest.model_validate(item)
        except ValidationError as exc:
            problems.append(f"第 {position} 个动作的格式不对：{describe_validation_error(exc)}")
            continue
        spec = registry.get(request.action)
        if spec is None:
            problems.append(f"第 {position} 个动作：没有名为 {request.action} 的动作")
            continue
        try:
            spec.params_model.model_validate(request.params)
        except ValidationError as exc:
            problems.append(
                f"第 {position} 个动作（{request.action}）的参数不合法：{describe_validation_error(exc)}"
            )
    return problems


def _feeling_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "mood": {"type": "string", "enum": list(FEELING_NAMES)},
            "intensity": {"type": "integer"},
            "why": {"type": "string"},
        },
        "required": ["mood", "intensity", "why"],
        "additionalProperties": False,
    }


def _bond_property(enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {}
    return {"bond": {"anyOf": [_strict_node(BondChange.model_json_schema()), {"type": "null"}]}}


def decision_schema(action_names: list[str], *, feeling: bool = False, bond: bool = False) -> dict[str, Any]:
    """模型输出的 JSON Schema，交给支持结构化输出的后端使用。

    只约束外层结构和动作名称；每个动作的参数由程序在收到之后校验。
    feeling：开放了「感受自己的情绪」时，多一个可选的 feeling。
    """
    action: dict[str, Any] = {"type": "string"}
    if action_names:
        action["enum"] = list(action_names)
    return {
        "type": "object",
        "properties": {
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"action": action, "params": {"type": "object"}},
                    "required": ["action"],
                },
            },
            "next_wake_seconds": {"type": ["number", "null"]},
            **({"feeling": {"anyOf": [_feeling_schema(), {"type": "null"}]}} if feeling else {}),
            **_bond_property(bond),
        },
        "required": ["actions"],
    }


#: 严格结构里保留的关键字。数值范围、文字长度、格式这些约束不放进去（严格模式大多不接受它们）：
#: 它们已经写在给模型看的动作说明里，程序收到输出之后也照常校验。
_STRICT_KEYWORDS = ("type", "enum", "const")


def _strict_node(schema: Any) -> dict[str, Any]:
    """把一段 JSON Schema 改写成严格写法。遇到表达不了的结构时抛出 ValueError。"""
    if not isinstance(schema, dict) or "$ref" in schema:
        raise ValueError("无法改写成严格结构")
    variants = schema.get("anyOf")
    if isinstance(variants, list) and variants:
        return {"anyOf": [_strict_node(variant) for variant in variants]}
    kind = schema.get("type")
    if not isinstance(kind, str):
        raise ValueError("无法改写成严格结构")
    node: dict[str, Any] = {key: schema[key] for key in _STRICT_KEYWORDS if key in schema}
    if kind == "object":
        properties = schema.get("properties") or {}
        if not isinstance(properties, dict):
            raise ValueError("无法改写成严格结构")
        node["properties"] = {name: _strict_node(sub) for name, sub in properties.items()}
        node["required"] = [name for name in schema.get("required", []) if name in properties]
        node["additionalProperties"] = False
    elif kind == "array":
        node["items"] = _strict_node(schema.get("items"))
    return node


def strict_decision_schema(
    registry: ActionRegistry, action_names: list[str], *, feeling: bool = False, bond: bool = False
) -> dict[str, Any] | None:
    """decision_schema 的「严格」写法，交给只接受这种写法的后端（例如 Claude 的结构化输出）。

    和 decision_schema 的区别：每一种动作单独列出，连同它的参数有哪些、各是什么类型；
    每个对象都不允许出现没有列出的字段；params 必须写出来（没有参数的动作写成 {}）。
    数值范围和文字长度不在这里约束，仍然由程序在收到输出之后校验。

    没有可用的动作，或者某个动作的参数无法用严格写法表达时返回 None，
    这时后端应当退回到只靠提示词约束输出的方式。
    """
    variants: list[dict[str, Any]] = []
    try:
        for name in action_names:
            spec = registry.get(name)
            if spec is None:
                continue
            variants.append(
                {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": [name]},
                        "params": _strict_node(spec.params_model.model_json_schema()),
                    },
                    "required": ["action", "params"],
                    "additionalProperties": False,
                }
            )
    except ValueError:
        return None
    if not variants:
        return None
    return {
        "type": "object",
        "properties": {
            "actions": {"type": "array", "items": {"anyOf": variants}},
            "next_wake_seconds": {"anyOf": [{"type": "number"}, {"type": "null"}]},
            **({"feeling": {"anyOf": [_feeling_schema(), {"type": "null"}]}} if feeling else {}),
            **_bond_property(bond),
        },
        "required": ["actions"],
        "additionalProperties": False,
    }


# ---- 给模型看的动作说明 ----

_TYPE_NAMES = {"string": "文字", "integer": "整数", "number": "数字", "boolean": "true/false"}


def _describe_param(name: str, schema: dict[str, Any], required: bool) -> str:
    variants = schema.get("anyOf")
    if isinstance(variants, list):
        concrete = [v for v in variants if isinstance(v, dict) and v.get("type") != "null"]
        schema = concrete[0] if concrete else {}
    if schema.get("type") == "array":
        items = schema.get("items") if isinstance(schema.get("items"), dict) else {}
        item_name = _TYPE_NAMES.get(items.get("type", ""), "任意")
        parts = [f"{item_name}列表", "必填" if required else "可不填"]
        min_items, max_items = schema.get("minItems"), schema.get("maxItems")
        if max_items is not None:
            parts.append(f"{min_items or 0} 到 {max_items} 项")
        if items.get("maxLength") is not None:
            parts.append(f"每项最多 {items['maxLength']} 个字符")
        if items.get("pattern") == "^#[0-9a-fA-F]{6}$":
            parts.append("每项形如 #rrggbb")
        return f"{name}（{'，'.join(parts)}）"
    parts = [_TYPE_NAMES.get(schema.get("type", ""), "任意"), "必填" if required else "可不填"]
    low, high = schema.get("minimum"), schema.get("maximum")
    if low is not None and high is not None:
        parts.append(f"{low:g} 到 {high:g}")
    min_length, max_length = schema.get("minLength"), schema.get("maxLength")
    if max_length is not None:
        parts.append(f"{min_length or 0} 到 {max_length} 个字符")
    if schema.get("pattern") == "^#[0-9a-fA-F]{6}$":
        parts.append("形如 #rrggbb")
    return f"{name}（{'，'.join(parts)}）"


@functools.cache
def _describe_params(model: type[BaseModel]) -> str:
    """一种动作的参数说明。参数模型是写死在代码里的，算一次就够（1.32.0：以前每次请求都把所有动作重算一遍）。"""
    schema = model.model_json_schema()
    required = set(schema.get("required", []))
    return "；".join(_describe_param(name, prop, name in required) for name, prop in schema.get("properties", {}).items())


def describe_actions(registry: ActionRegistry, enabled: list[str]) -> str:
    """把当前允许使用的动作整理成一段给模型看的说明（每个动作一行）。"""
    allowed = set(enabled)
    lines = []
    for spec in registry:
        if spec.name not in allowed:
            continue
        lines.append(f"- {spec.name}：{spec.description} 参数：{_describe_params(spec.params_model) or '无'}")
    return "\n".join(lines)
