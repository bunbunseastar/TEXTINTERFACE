"""ContextBuilder：给模型的上下文里有什么、没有什么。"""
from __future__ import annotations

import json
from pathlib import Path

from agent_rig import DECISION_PROMPT, SYSTEM_PROMPT, act, decision, say

from ati.actions import ACTION_NAMES, ActionResult, PermissionManager, build_default_registry, build_observation
from ati.core.character import CharacterLoader
from ati.core.context import (
    CARRIER_FACTS,
    HISTORY_TRUNCATED_NOTE,
    PROTOCOL_TEXT,
    WAKE_LINE,
    ContextBuilder,
    render_results,
)
from ati.core.conversation import Conversation, Turn
from ati.core.protocol import parse_model_output
from ati.settings import AgentSection


def result(action: str, status: str = "ok", code: str = "ok", message: str = "", data=None) -> ActionResult:
    return ActionResult(batch_id=1, index=0, action=action, status=status, code=code, message=message, data=data)


def finished(conversation: Conversation, text: str, output: str | None, results=(), failure=None) -> Turn:
    turn = conversation.begin("user_message", (text,))
    turn.decision = parse_model_output(output) if output is not None else None
    turn.results = list(results)
    turn.failure = failure
    turn.finished = True
    return turn


def roles(request) -> list[str]:
    return [message.role for message in request.messages]


# ---- 系统消息 ----


def test_system_message_is_assembled_from_known_parts_only(rig):
    """系统消息 = 用户的提示词 + 用户的角色资料 + 程序生成的事实说明，除此之外没有别的文字。"""
    r = rig()
    system = r.builder.build_system()

    assert system.startswith(SYSTEM_PROMPT)
    positions = [
        system.index(marker)
        for marker in (
            SYSTEM_PROMPT,
            "角色资料（正式设定）",
            "----- 核心人格（identity.md）-----\n# [测试] 核心人格",
            "----- 角色经历（biography.md）-----\n# [测试] 经历",
            "----- 关系（relationships.md）-----\n# [测试] 关系",
            "----- 世界观（world.md）-----\n# [测试] 世界观",
            "动作协议",
            "目前可以使用的动作：",
            "当前载体的实际情况",
            CARRIER_FACTS,
        )
    ]
    assert positions == sorted(positions)
    for name in ACTION_NAMES:
        assert f"\n- {name}：" in system


def test_missing_character_files_simply_do_not_appear(qapp, make_character, make_permissions):
    characters = make_character(files={"identity.md": "[测试] 只有人格"})
    registry = build_default_registry()
    builder = ContextBuilder(
        system_prompt=SYSTEM_PROMPT,
        decision_prompt=DECISION_PROMPT,
        character=CharacterLoader(characters).load("tester"),
        registry=registry,
        permissions=PermissionManager(make_permissions()),
    )

    system = builder.build_system()

    assert "[测试] 只有人格" in system
    for absent in ("biography.md", "relationships.md", "world.md", "角色经历", "世界观"):
        assert absent not in system


def test_only_enabled_actions_are_offered(rig):
    r = rig(deny=("hide_window", "minimize"))

    request = r.builder.build(Conversation().begin("user_message", ("x",)), [], build_observation(r.body, r.permissions))

    system = request.messages[0].content
    assert "- hide_window：" not in system and "- minimize：" not in system and "- type_text：" in system
    offered = request.response_schema["properties"]["actions"]["items"]["properties"]["action"]["enum"]
    assert "hide_window" not in offered and "type_text" in offered and len(offered) == 12
    # 严格写法的结构（给 Claude 的结构化输出用）也只包含允许的动作
    strict = [v["properties"]["action"]["enum"][0] for v in request.strict_schema["properties"]["actions"]["items"]["anyOf"]]
    assert strict == offered

    # 运行中在开发者面板里关掉一个动作，下一次请求立刻反映出来
    r.permissions.set_enabled("type_text", False)
    assert "- type_text：" not in r.builder.build_system()


def test_program_written_text_states_facts_and_contains_no_character_lines(project_root: Path):
    """程序自己写进提示词的文字只描述格式和现状，不能出现角色的名字、称呼或预设台词。"""
    for text in (PROTOCOL_TEXT, CARRIER_FACTS):
        for forbidden in ("阿岚", "Augustine", "妈妈", "阿禾", "你好", ":)"):
            assert forbidden not in text
    # 整个程序代码里都不应该出现角色设定中的称呼
    for path in (project_root / "src").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for forbidden in ("阿岚", "妈妈", "阿禾"):
            assert forbidden not in source, f"{path} 中出现了 {forbidden}"


def test_real_prompts_and_character_are_used_verbatim(qapp, project_root: Path, make_permissions):
    """用项目自带的示例人设和内置提示词组装：内容逐字出现，文件本身不被改动。"""
    from ati.core import prompts as prompt_files

    directory = project_root / "characters" / "example"
    watched = [directory / "identity.md", directory / "persona.toml", directory / "lore.md"]
    before = [path.read_bytes() for path in watched]
    character = CharacterLoader(project_root / "characters").load("example")
    naming = character.naming()
    rules = prompt_files.load(project_root / "prompts", prompt_files.SYSTEM, naming)
    builder = ContextBuilder(
        system_prompt=prompt_files.compose_system(character.identity, rules),
        decision_prompt=prompt_files.load(project_root / "prompts", prompt_files.DECISION, naming),
        character=character,
        registry=build_default_registry(),
        permissions=PermissionManager(make_permissions()),
    )

    system = builder.build_system()

    assert system.startswith(watched[0].read_text(encoding="utf-8").strip())
    assert rules.strip() in system and "阿青" in rules and "{user_name}" not in rules
    assert [path.read_bytes() for path in watched] == before


# ---- 当前事件 ----


def test_current_event_message(rig):
    r = rig()
    observation = build_observation(r.body, r.permissions)
    conversation = Conversation()

    request = r.builder.build(conversation.begin("user_message", ("[测试] 用户说的话",)), [], observation)

    assert roles(request) == ["system", "user"]
    current = request.messages[-1].content
    assert '类型：user_message' in current and '"""\n[测试] 用户说的话\n"""' in current
    assert current.endswith(DECISION_PROMPT)
    state_json = current.split("身体状态 " + "=" * 20 + "\n")[1].split("\n\n")[0]
    assert json.loads(state_json) == observation.model_dump(mode="json")
    assert request.trace == {"event": "user_message", "user_text": "[测试] 用户说的话"}
    assert request.response_schema["required"] == ["actions"]


def test_several_messages_in_one_event(rig):
    r = rig()
    turn = Conversation().begin("user_message", ("第一条", "第二条", "第三条"))

    current = r.builder.build(turn, [], build_observation(r.body, r.permissions)).messages[-1].content

    assert "用户连续发送了 3 条" in current
    assert current.index("第 1 条") < current.index("第一条") < current.index("第 3 条") < current.index("第三条")


# ---- 近期对话 ----


def test_history_shows_events_decisions_and_real_results(rig):
    r = rig()
    conversation = Conversation()
    first_output = decision(say("[测试] 回应"), act("resize_window", width=9000, height=400))
    finished(
        conversation,
        "更早的消息",
        first_output,
        [
            result("type_text", data={"characters": 7}),
            result("resize_window", data={"width": 1600, "height": 400, "clamped": True}),
        ],
    )
    current = conversation.begin("user_message", ("现在的消息",))

    request = r.builder.build(current, conversation.finished_turns(), build_observation(r.body, r.permissions))

    assert roles(request)[1:] == ["user", "assistant", "user"]
    assert "更早的消息" in request.messages[1].content
    assert DECISION_PROMPT not in request.messages[1].content  # 决策提示词只跟在当前事件后面
    assert json.loads(request.messages[2].content) == json.loads(first_output)
    last = request.messages[3].content
    assert last.index("你上一次动作的执行结果") < last.index("现在的消息")
    assert "1. type_text：成功" in last
    assert '2. resize_window：成功 返回：{"width":1600,"height":400,"clamped":true}' in last


def test_unanswered_events_are_explained_and_roles_stay_alternating(rig):
    r = rig()
    conversation = Conversation()
    finished(conversation, "没有得到回应的消息", None, failure="模型后端调用失败")
    finished(conversation, "被暂停打断的消息", None, failure="用户暂停了程序")
    finished(conversation, "得到沉默的消息", '{"actions": []}')
    current = conversation.begin("user_message", ("现在的消息",))

    request = r.builder.build(current, conversation.finished_turns(), build_observation(r.body, r.permissions))

    assert roles(request) == ["system", "user", "assistant", "user"]  # 没有连续两条同一角色的消息
    merged = request.messages[1].content
    assert merged.index("没有得到回应的消息") < merged.index("上一次事件没有得到你的回应：模型后端调用失败")
    assert merged.index("被暂停打断的消息") < merged.index("上一次事件没有得到你的回应：用户暂停了程序")
    assert request.messages[2].content == '{"actions": []}'
    assert "执行结果" not in request.messages[3].content  # 沉默没有动作，也就没有结果


def test_history_is_limited_by_turn_count(rig):
    r = rig(max_history_turns=3)
    conversation = Conversation()
    for index in range(10):
        finished(conversation, f"消息{index}。", '{"actions": []}')
    current = conversation.begin("user_message", ("现在",))

    request = r.builder.build(current, conversation.finished_turns(), build_observation(r.body, r.permissions))

    text = "\n".join(message.content for message in request.messages[1:])
    assert all(f"消息{index}。" in text for index in (7, 8, 9))
    assert all(f"消息{index}。" not in text for index in range(7))
    assert request.messages[1].content.startswith(HISTORY_TRUNCATED_NOTE)


def test_history_is_limited_by_length_and_keeps_the_newest(rig):
    r = rig(max_history_chars=1000)
    conversation = Conversation()
    for index in range(6):
        finished(conversation, f"消息{index}。" + "长" * 400, '{"actions": []}')
    current = conversation.begin("user_message", ("现在",))

    request = r.builder.build(current, conversation.finished_turns(), build_observation(r.body, r.permissions))

    text = "\n".join(message.content for message in request.messages[1:])
    assert "消息5。" in text and "消息0。" not in text
    assert HISTORY_TRUNCATED_NOTE in text
    assert sum(len(message.content) for message in request.messages[1:-1]) < 1600


def test_short_history_has_no_truncation_note(rig):
    r = rig()
    conversation = Conversation()
    finished(conversation, "一条", '{"actions": []}')
    current = conversation.begin("user_message", ("现在",))

    request = r.builder.build(current, conversation.finished_turns(), build_observation(r.body, r.permissions))

    assert HISTORY_TRUNCATED_NOTE not in "\n".join(message.content for message in request.messages)


def test_conversation_keeps_a_bounded_number_of_turns():
    conversation = Conversation(max_turns=5)
    for index in range(12):
        conversation.begin("user_message", (str(index),)).finished = True

    assert len(conversation) == 5
    assert [turn.texts[0] for turn in conversation.turns] == ["7", "8", "9", "10", "11"]
    assert conversation.turns[-1].number == 12  # 编号不因为丢弃旧记录而重复


# ---- 结果的写法 ----


def test_render_results():
    text = render_results(
        [
            result("type_text", data={"characters": 3}),
            result("hide_window", "denied", "no_way_back", "隐藏后用户将找不回窗口"),
            result("wait", "cancelled", "cancelled_by_pause", "用户暂停，动作已取消"),
            result("", "invalid", "invalid_format", "动作指令格式不对"),
            result("move_window", "error", "handler_error", "执行动作时程序出错"),
        ]
    )

    assert text.splitlines() == [
        '1. type_text：成功 返回：{"characters":3}',
        "2. hide_window：被拒绝（隐藏后用户将找不回窗口）",
        "3. wait：已取消（用户暂停，动作已取消）",
        "4. （无名称）：无效，没有执行（动作指令格式不对）",
        "5. move_window：出错（执行动作时程序出错）",
    ]


def test_agent_section_limits():
    import pytest
    from pydantic import ValidationError

    assert AgentSection().max_retries == 2
    for bad in ({"max_retries": 6}, {"max_retries": -1}, {"max_history_turns": 0}, {"max_model_calls_per_minute": 0}):
        with pytest.raises(ValidationError):
            AgentSection(**bad)


# ---- Phase 4：自主唤醒的事件和自主活动现状 ----


def test_autonomous_event_lists_what_happened_with_time():
    from ati.core.context import render_event

    turn = Conversation().begin("scheduled_wake", (), ("10:00:00 到了自主唤醒的时间。[测试] 原因",))
    text = render_event(turn)
    assert "类型：scheduled_wake" in text and "时间：" in text
    assert "发生了什么：\n- 10:00:00 到了自主唤醒的时间。[测试] 原因" in text
    assert "内容" not in text  # 没有用户消息，也就没有「内容」

    bare = render_event(Conversation().begin("app_started"))
    assert "- 程序刚刚启动。" in bare


def test_user_message_mentions_window_events_that_happened_before():
    from ati.core.context import render_event

    turn = Conversation().begin("user_message", ("[测试] 用户消息",), ("10:00:00 用户把窗口最小化了。",))
    text = render_event(turn)
    assert '内容：\n"""\n[测试] 用户消息\n"""' in text
    assert "在这之前还发生了：\n- 10:00:00 用户把窗口最小化了。" in text


def test_carrier_facts_describe_autonomy_as_it_really_is():
    assert "尚未接入" not in CARRIER_FACTS.split("\n")[0]
    assert "自主唤醒" in CARRIER_FACTS and "免打扰" in CARRIER_FACTS
    assert "只会被记录" not in PROTOCOL_TEXT
    assert "限制在用户允许的范围内" in WAKE_LINE and "{wake_line}" in PROTOCOL_TEXT
    # 长期记忆仍然没有接入，这一条必须保留
    assert "外部记忆系统尚未接入" in CARRIER_FACTS


def test_protocol_says_each_text_action_is_its_own_message():
    # 窗口里每个 type_text / append_text 都另起一行（见 test_each_output_starts_on_a_new_line），协议照实告诉模型
    assert "从新的一行开始，是单独的一条消息" in PROTOCOL_TEXT


def test_autonomy_status_is_attached_after_body_state(qapp, make_character, make_permissions):
    character = CharacterLoader(make_character()).load("tester")
    registry = build_default_registry()
    permissions = PermissionManager(make_permissions())
    builder = ContextBuilder(
        system_prompt=SYSTEM_PROMPT,
        decision_prompt=DECISION_PROMPT,
        character=character,
        registry=registry,
        permissions=permissions,
        autonomy_status=lambda: "[测试] 自主活动现状",
    )
    from ati.body.terminal import TerminalBody
    from ati.settings import AppConfig

    body = TerminalBody(AppConfig())
    try:
        turn = Conversation().begin("scheduled_wake")
        last = builder.build(turn, [], build_observation(body, permissions)).messages[-1].content
    finally:
        body.window.deleteLater()
    assert last.index("身体状态") < last.index("自主活动 ====") < last.index(DECISION_PROMPT)
    assert "[测试] 自主活动现状" in last


def _quiet_turn(conversation: Conversation, event: str = "scheduled_wake") -> Turn:
    turn = conversation.begin(event)
    turn.decision = parse_model_output('{"actions": []}')
    turn.finished = True
    return turn


def test_consecutive_silent_wakes_are_summarized(rig):
    """连续几次自主醒来什么都没做：历史里合并成一句话，不逐条重复空决定。"""
    r = rig()
    conversation = Conversation()
    first = finished(conversation, "[测试] 第一条", decision(say("[测试] 回答")))
    quiet = [_quiet_turn(conversation) for _ in range(3)] + [_quiet_turn(conversation, "window_minimized")]
    current = conversation.begin("scheduled_wake")
    request = r.builder.build(current, [first, *quiet], build_observation(r.body, r.permissions))

    contents = [message.content for message in request.messages[1:]]
    assert roles(request)[1:] == ["user", "assistant", "user"]
    assert '{"actions":[]}' not in "".join(contents) and '{"actions": []}' not in "".join(contents)
    assert "之间你自主醒来了 4 次（scheduled_wake 3 次、window_minimized 1 次），每次都没有做任何事。" in contents[-1]
    assert HISTORY_TRUNCATED_NOTE not in contents[-1]


def test_a_single_silent_wake_is_one_line_and_actions_break_the_run(rig):
    r = rig()
    conversation = Conversation()
    one = _quiet_turn(conversation)
    acted = conversation.begin("scheduled_wake")
    acted.decision = parse_model_output(decision(say("[测试] 自主")))
    acted.results = [result("type_text")]
    acted.finished = True
    two = _quiet_turn(conversation)
    request = r.builder.build(conversation.begin("scheduled_wake"), [one, acted, two], build_observation(r.body, r.permissions))
    text = "\n".join(message.content for message in request.messages[1:])
    assert text.count("你自主醒来了一次（scheduled_wake），没有做任何事。") == 2
    assert "[测试] 自主" in text


def test_contact_facts_count_from_this_run(rig):
    from ati.core.context import render_contact

    assert "用户还没有发过消息" in render_contact([], 0) and "还没有在窗口里打过字" in render_contact([], 0)

    conversation = Conversation()
    talk = finished(conversation, "[测试] 消息", decision(say("[测试] 回答")), results=[result("type_text")])
    text = render_contact([talk], talk.at + 3 * 3600 + 120)
    assert "用户上一次发来消息" in text and "3 小时 2 分前" in text
    assert "你上一次在窗口里打字" in text

    # 动作没有成功，不算打过字
    failed = finished(conversation, "[测试] 消息", decision(say("[测试] 回答")), results=[result("type_text", "cancelled")])
    assert "还没有在窗口里打过字" in render_contact([failed], failed.at + 60)


def test_current_event_is_followed_by_contact_facts(rig):
    r = rig()
    request = r.builder.build(Conversation().begin("scheduled_wake"), [], build_observation(r.body, r.permissions))
    last = request.messages[-1].content
    assert last.index("类型：scheduled_wake") < last.index("最近的交流") < last.index("身体状态")
