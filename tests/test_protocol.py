"""模型输出协议：解析、格式检查、动作预检和给模型看的动作说明。"""
from __future__ import annotations

import json

import pytest

from ati.actions import ACTION_NAMES, ActionRequest, build_default_registry
from ati.core.protocol import (
    HARD_MAX_ACTIONS_PER_DECISION,
    MAX_OUTPUT_CHARS,
    ModelOutputError,
    decision_schema,
    describe_actions,
    extract_json_object,
    parse_model_output,
    strict_decision_schema,
    validate_actions,
)

TYPE = {"action": "type_text", "params": {"text": "[测试] 文字"}}
RESIZE = {"action": "resize_window", "params": {"width": 600, "height": 400}}


def envelope(*actions, **extra) -> str:
    return json.dumps({"actions": list(actions), **extra}, ensure_ascii=False)


# ---- 解析 ----


def test_plain_json_object():
    decision = parse_model_output(envelope(TYPE, RESIZE))
    assert decision.actions == [TYPE, RESIZE]
    assert decision.next_wake_seconds is None and decision.is_silent is False


def test_empty_action_list_means_silence():
    decision = parse_model_output('{"actions": []}')
    assert decision.actions == [] and decision.is_silent is True


def test_next_wake_seconds_is_accepted_and_kept():
    assert parse_model_output(envelope(TYPE, next_wake_seconds=120)).next_wake_seconds == 120
    assert parse_model_output('{"actions": [], "next_wake_seconds": null}').next_wake_seconds is None


@pytest.mark.parametrize(
    "wrapper",
    [
        "```json\n{}\n```",
        "```\n{}\n```",
        "<think>我在想该怎么回应……</think>\n{}",
        "<thinking>内部推理</thinking>{}",
        "好的，这是我的决定：\n{}\n以上。",
        "﻿  {}  \n",
        "<think>先想想 {\"actions\": [{\"action\": \"hide_window\"}]}</think>{}",
    ],
)
def test_surrounding_noise_is_discarded(wrapper):
    """思考标签、代码块、前后的说明文字都会被丢弃，只取 JSON 对象。"""
    text = wrapper.replace("{}", envelope(TYPE))
    assert parse_model_output(text).actions == [TYPE]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "空的"),
        ("   \n", "空的"),
        ("<think>只有思考</think>", "空的"),
        ("你好呀，今天过得怎么样？", "没有合法的 JSON 对象"),
        ('{"actions": [', "没有合法的 JSON 对象"),
        ("[]", "必须是一个 JSON 对象"),
        ('"只是一段文字"', "必须是一个 JSON 对象"),
        ("{}", '必须有 "actions"'),
        ('{"action": "type_text", "params": {"text": "x"}}', '必须有 "actions"'),
        ('{"actions": "type_text"}', "结构不对"),
        ('{"actions": {"action": "wait"}}', "结构不对"),
        ('{"actions": [], "thought": "内部想法"}', "结构不对"),
        ('{"actions": [], "next_wake_seconds": -5}', "结构不对"),
        ('{"actions": [], "next_wake_seconds": "soon"}', "结构不对"),
    ],
)
def test_invalid_output_is_rejected_with_a_reason(text, expected):
    with pytest.raises(ModelOutputError, match=expected):
        parse_model_output(text)


def test_too_many_actions():
    with pytest.raises(ModelOutputError, match="最多返回 3 个动作"):
        parse_model_output(envelope(TYPE, TYPE, TYPE, TYPE), max_actions=3)
    with pytest.raises(ModelOutputError):
        parse_model_output(envelope(*[TYPE] * (HARD_MAX_ACTIONS_PER_DECISION + 1)))


def test_oversized_output_is_rejected():
    with pytest.raises(ModelOutputError, match="过长"):
        extract_json_object("x" * (MAX_OUTPUT_CHARS + 1))


def test_decision_serializes_back_to_the_same_protocol():
    decision = parse_model_output(envelope(TYPE, next_wake_seconds=30))
    assert json.loads(decision.to_json()) == {"actions": [TYPE], "next_wake_seconds": 30}
    assert json.loads(parse_model_output('{"actions": []}').to_json()) == {"actions": []}
    assert "\\u" not in decision.to_json()  # 中文原样保留


# ---- 动作预检 ----


def test_valid_actions_pass():
    registry = build_default_registry()
    every = [{"action": name} for name in ("clear_text", "minimize", "restore", "observe_body")]
    assert validate_actions(registry, [TYPE, RESIZE, *every, ActionRequest(action="wait", params={"seconds": 1})]) == []
    assert validate_actions(registry, []) == []


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"action": "run_shell", "params": {"cmd": "dir"}}, "没有名为 run_shell 的动作"),
        ({"action": "resize_window", "params": {"width": "600", "height": 400}}, "参数不合法"),
        ({"action": "resize_window", "params": {"width": 600}}, "参数不合法"),
        ({"action": "type_text", "params": {"text": "x", "voice": "loud"}}, "参数不合法"),
        ({"action": "set_text_color", "params": {"color": "red"}}, "参数不合法"),
        ({"name": "type_text"}, "格式不对"),
        ("type_text", "格式不对"),
        ({"action": "type_text", "params": {"text": "x"}, "then": "rm -rf"}, "格式不对"),
    ],
)
def test_problems_are_found_and_located(item, expected):
    problems = validate_actions(build_default_registry(), [TYPE, item])
    assert len(problems) == 1
    assert problems[0].startswith("第 2 个动作") and expected in problems[0]


def test_every_problem_is_reported():
    problems = validate_actions(build_default_registry(), [{"action": "a"}, TYPE, {"action": "b"}])
    assert [problem[:8] for problem in problems] == ["第 1 个动作：", "第 3 个动作："]


# ---- 结构定义与说明 ----


def test_decision_schema():
    schema = decision_schema(["type_text", "wait"])
    item = schema["properties"]["actions"]["items"]
    assert schema["required"] == ["actions"]
    assert item["properties"]["action"]["enum"] == ["type_text", "wait"]
    assert item["required"] == ["action"]
    assert "enum" not in decision_schema([])["properties"]["actions"]["items"]["properties"]["action"]
    json.dumps(schema)  # 可以原样交给后端


def test_describe_actions_lists_only_enabled_actions():
    registry = build_default_registry()

    text = describe_actions(registry, ["type_text", "set_text_color", "observe_body"])

    lines = text.splitlines()
    assert [line.split("：")[0] for line in lines] == ["- type_text", "- set_text_color", "- observe_body"]
    assert "text（文字，必填，1 到 20000 个字符）" in lines[0]
    assert "speed（数字，可不填，1 到 2000）" in lines[0]
    assert "color（文字，必填，形如 #rrggbb）" in lines[1]
    assert lines[2].endswith("参数：无")
    assert "hide_window" not in text


def test_describe_actions_covers_every_registered_action():
    text = describe_actions(build_default_registry(), list(ACTION_NAMES))
    assert len(text.splitlines()) == len(ACTION_NAMES) == 14
    assert "width（整数，必填，1 到 10000）" in text and "opacity（数字，必填，0 到 1）" in text
    assert describe_actions(build_default_registry(), []) == ""


# ---- 严格写法的结构（给 Claude 的结构化输出使用） ----

#: 严格模式不接受的约束：它们仍然由程序在收到输出之后校验
UNSUPPORTED_KEYWORDS = {
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "pattern", "title", "default", "description", "$ref", "$defs",
}


def walk(node):
    """依次给出结构里的每一个节点。"""
    if isinstance(node, dict):
        yield node
        for key, value in node.items():
            if key == "properties":
                for sub in value.values():
                    yield from walk(sub)
            elif isinstance(value, (dict, list)):
                yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def test_strict_schema_lists_every_action_with_its_parameters():
    registry = build_default_registry()

    schema = strict_decision_schema(registry, list(ACTION_NAMES))

    variants = schema["properties"]["actions"]["items"]["anyOf"]
    assert [variant["properties"]["action"]["enum"] for variant in variants] == [[name] for name in ACTION_NAMES]
    by_name = {variant["properties"]["action"]["enum"][0]: variant["properties"]["params"] for variant in variants}
    assert by_name["resize_window"] == {
        "type": "object",
        "properties": {"width": {"type": "integer"}, "height": {"type": "integer"}},
        "required": ["width", "height"],
        "additionalProperties": False,
    }
    assert by_name["type_text"]["required"] == ["text"]
    assert by_name["type_text"]["properties"]["speed"] == {"anyOf": [{"type": "number"}, {"type": "null"}]}
    assert by_name["clear_text"] == {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    assert schema["required"] == ["actions"]
    assert schema["properties"]["next_wake_seconds"] == {"anyOf": [{"type": "number"}, {"type": "null"}]}


def test_strict_schema_closes_every_object_and_uses_only_supported_keywords():
    schema = strict_decision_schema(build_default_registry(), list(ACTION_NAMES))

    nodes = list(walk(schema))
    objects = [node for node in nodes if node.get("type") == "object"]
    assert len(objects) == 1 + 2 * len(ACTION_NAMES)  # 最外层 + 每个动作本身和它的参数
    for node in objects:
        assert node["additionalProperties"] is False
        assert set(node["required"]) <= set(node["properties"])
    for node in nodes:
        assert not UNSUPPORTED_KEYWORDS & set(node), node


def test_strict_schema_only_offers_the_given_actions():
    schema = strict_decision_schema(build_default_registry(), ["type_text", "wait", "no_such_action"])

    variants = schema["properties"]["actions"]["items"]["anyOf"]
    assert [variant["properties"]["action"]["enum"][0] for variant in variants] == ["type_text", "wait"]


def test_strict_schema_is_absent_when_nothing_can_be_expressed():
    registry = build_default_registry()

    assert strict_decision_schema(registry, []) is None
    assert strict_decision_schema(registry, ["no_such_action"]) is None


def test_output_following_the_strict_schema_is_accepted_by_the_parser():
    """严格结构要求写出 params（没有参数时是 {}）、可以带 null 的可选参数：解析和预检都要接受。"""
    registry = build_default_registry()
    text = json.dumps(
        {
            "actions": [
                {"action": "clear_text", "params": {}},
                {"action": "type_text", "params": {"text": "[测试] 文字", "speed": None}},
            ],
            "next_wake_seconds": None,
        },
        ensure_ascii=False,
    )

    decision = parse_model_output(text)

    assert [action["action"] for action in decision.actions] == ["clear_text", "type_text"]
    assert validate_actions(registry, decision.actions) == []
