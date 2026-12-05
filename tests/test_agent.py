"""Agent：从事件到模型、从模型输出到动作，以及各种失败情况。

「模型」由按脚本返回内容的假后端扮演（见 agent_rig.py），所以这里检查的是程序对
各种模型行为的处理是否正确，不是模型本身的表现。
"""
from __future__ import annotations

import json
import time

import pytest
from agent_rig import SILENCE, ScriptedProvider, act, decision, say

from ati.core.agent import (
    CALL_LIMIT_NOTICE,
    ERROR_NOTICES,
    INVALID_OUTPUT_NOTICE,
    MODEL_ERROR_NOTICE,
    PAUSE_CANCELLED_NOTICE,
    PAUSED_NOTICE,
    PENDING_CANCELLED_NOTICE,
)
from ati.llm.base import LLMProviderError, LLMResponse

CONNECTION_ERROR = LLMProviderError("[测试] 连不上，内部细节-XYZ", kind="connection", retryable=True)
AUTH_ERROR = LLMProviderError("[测试] 密钥无效", kind="auth")


# ---- 正常流程 ----


def test_model_decides_text_and_window_actions(rig, wait_until):
    """模型返回文字和两种窗口动作：按顺序执行，窗口里只出现模型要说的话。"""
    r = rig(
        decision(
            say("[测试] 模型输出的文字"),
            act("resize_window", width=520, height=320),
            act("set_font_size", size=20),
            say("[测试] 第二句"),
        )
    )
    finished = []
    r.executor.action_finished.connect(finished.append)

    r.send("[测试] 用户消息")

    assert r.agent.state == "thinking"
    assert wait_until(r.settled)
    assert [(result.action, result.status) for result in finished] == [
        ("type_text", "ok"),
        ("resize_window", "ok"),
        ("set_font_size", "ok"),
        ("type_text", "ok"),
    ]
    assert r.shown() == "[测试] 模型输出的文字\n[测试] 第二句"
    state = r.body.observe()
    assert (state.window.width, state.window.height, state.font_size) == (520, 320, 20)
    assert r.states == ["thinking", "acting", "idle"]
    assert r.notices == []

    turn = r.agent.conversation.turns[0]
    assert turn.finished and turn.texts == ("[测试] 用户消息",) and turn.provider == "scripted/scripted-model"
    assert len(turn.decision.actions) == 4 and [result.ok for result in turn.results] == [True] * 4


def test_empty_action_list_is_silence(rig, wait_until):
    r = rig(SILENCE)

    r.send("[测试] 不需要回应的消息")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    assert r.shown() == "" and r.notices == []
    assert r.states == ["thinking", "idle"]  # 没有进入执行动作的状态
    turn = r.agent.conversation.turns[0]
    assert turn.decision is not None and turn.decision.is_silent and turn.results == []


def test_internal_reasoning_never_reaches_the_window(rig, wait_until):
    """模型写在 JSON 之外的内容（思考、说明）不会显示出来。"""
    output = "<think>机密推理-AAA</think>\n我决定这样做-BBB：\n```json\n" + decision(say("[测试] 可见的文字")) + "\n```\n备注-CCC"
    r = rig(output)

    r.send("x")

    assert wait_until(r.settled)
    assert r.shown() == "[测试] 可见的文字"


def test_next_wake_seconds_is_recorded_but_schedules_nothing(rig, wait_until):
    r = rig(decision(say("[测试] 文字"), next_wake_seconds=1))

    r.send("x")
    assert wait_until(r.settled)
    wait_until(lambda: False, timeout_ms=1300)

    assert r.agent.conversation.turns[0].decision.next_wake_seconds == 1
    assert len(r.provider.requests) == 1  # 本阶段没有自主唤醒：到了时间也不会再调用模型


def test_window_stays_responsive_while_the_model_is_slow(rig, wait_until, qapp):
    from PySide6.QtCore import QTimer

    r = rig(decision(say("[测试] 迟到的文字")), delay=0.6)
    gaps, last = [], [time.monotonic()]

    def beat() -> None:
        now = time.monotonic()
        gaps.append(now - last[0])
        last[0] = now

    heartbeat = QTimer()
    heartbeat.setInterval(5)
    heartbeat.timeout.connect(beat)
    heartbeat.start()
    r.send("x")
    assert wait_until(r.settled)
    heartbeat.stop()

    assert len(gaps) > 40 and max(gaps) < 0.2, f"界面最长停顿 {max(gaps):.3f} 秒"


# ---- 模型输出不合格 ----


def test_invalid_output_is_corrected_before_anything_runs(rig, wait_until):
    r = rig("你好呀，我不想写 JSON-内部文字", decision(say("[测试] 改正后的文字")))

    r.send("x")

    assert wait_until(r.settled)
    assert r.shown() == "[测试] 改正后的文字"  # 第一次的文字没有被当成台词显示
    assert len(r.provider.requests) == 2
    retry = r.provider.requests[1].messages
    assert retry[:-2] == r.provider.requests[0].messages  # 原来的上下文不变
    assert (retry[-2].role, retry[-2].content) == ("assistant", "你好呀，我不想写 JSON-内部文字")
    assert retry[-1].role == "user"
    assert "没有任何动作被执行" in retry[-1].content and "没有合法的 JSON 对象" in retry[-1].content
    assert r.notices == []


def test_one_bad_action_blocks_the_whole_decision_until_corrected(rig, wait_until):
    """一批动作里有一个写错：整批都不执行，让模型改正，避免只做一半。"""
    r = rig(
        decision(say("[测试] 不应出现的文字"), act("teleport", x=1), act("resize_window", width="宽", height=300)),
        decision(say("[测试] 改正后")),
    )
    started = []
    r.executor.action_started.connect(lambda *args: started.append(args))

    r.send("x")

    assert wait_until(r.settled)
    assert r.shown() == "[测试] 改正后" and len(started) == 1
    correction = r.provider.requests[1].messages[-1].content
    assert "第 2 个动作：没有名为 teleport 的动作" in correction
    assert "第 3 个动作（resize_window）的参数不合法" in correction


def test_retries_are_bounded(rig, wait_until):
    r = rig("乱写一", "乱写二", "乱写三", "乱写四", "乱写五")

    r.send("x")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    wait_until(lambda: False, timeout_ms=200)
    assert len(r.provider.requests) == 3  # 第一次 + 默认最多重试 2 次，绝不无限重试
    assert r.notices == [INVALID_OUTPUT_NOTICE]
    assert r.shown() == INVALID_OUTPUT_NOTICE  # 窗口里只有程序提示，没有模型乱写的内容
    turn = r.agent.conversation.turns[0]
    assert turn.decision is None and turn.failure == "模型的输出不符合动作协议" and turn.results == []


@pytest.mark.parametrize(("max_retries", "expected_calls"), [(0, 1), (1, 2), (5, 6)])
def test_retry_limit_follows_configuration(rig, wait_until, max_retries, expected_calls):
    r = rig(*["不是 JSON"] * 10, max_retries=max_retries)

    r.send("x")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    assert len(r.provider.requests) == expected_calls


def test_too_many_actions_in_one_decision(rig, wait_until):
    r = rig(decision(*[act("observe_body")] * 4), SILENCE, max_actions_per_decision=3)

    r.send("x")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    assert "一次最多返回 3 个动作" in r.provider.requests[1].messages[-1].content


def test_empty_output_is_corrected_without_sending_an_empty_message(rig, wait_until):
    r = rig("   ", decision(say("[测试] 文字")))

    r.send("x")

    assert wait_until(r.settled)
    retry = r.provider.requests[1].messages
    assert len(retry) == len(r.provider.requests[0].messages)  # 没有插入空的 assistant 消息
    assert "输出是空的" in retry[-1].content


def test_truncated_output_gets_a_hint(rig, wait_until):
    truncated = LLMResponse(text='{"actions": [{"action": "type_text", "params": {"text": "被截', provider="s", model="m", truncated=True)
    r = rig(truncated, SILENCE)

    r.send("x")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    assert "长度上限被截断" in r.provider.requests[1].messages[-1].content


# ---- 模型调用失败 ----


def test_temporary_failure_is_retried_with_the_same_request(rig, wait_until):
    r = rig(CONNECTION_ERROR, decision(say("[测试] 第二次成功")))

    r.send("x")

    assert wait_until(r.settled)
    assert r.shown() == "[测试] 第二次成功" and r.notices == []
    assert len(r.provider.requests) == 2 and r.provider.requests[0] == r.provider.requests[1]


def test_persistent_failure_stops_after_the_limit_and_tells_the_user(rig, wait_until):
    r = rig(*[CONNECTION_ERROR] * 10)

    r.send("x")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    wait_until(lambda: False, timeout_ms=200)
    assert len(r.provider.requests) == 3
    assert r.notices == [ERROR_NOTICES["connection"]]
    assert "内部细节-XYZ" not in r.shown()  # 技术细节只进日志，不进窗口
    assert r.agent.conversation.turns[0].failure == "模型后端调用失败"
    assert r.agent.state == "idle"


def test_retry_waits_with_growing_backoff(rig, wait_until):
    r = rig(CONNECTION_ERROR, CONNECTION_ERROR, SILENCE, retry_backoff_seconds=0.15)

    started = time.monotonic()
    r.send("x")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)

    assert len(r.provider.requests) == 3
    assert time.monotonic() - started >= 0.15 + 0.30 - 0.05  # 第一次等 0.15 秒，第二次翻倍


@pytest.mark.parametrize(
    ("error", "notice"),
    [
        (AUTH_ERROR, ERROR_NOTICES["auth"]),
        (LLMProviderError("x", kind="config"), ERROR_NOTICES["config"]),
        (LLMProviderError("x", kind="billing", status=402), ERROR_NOTICES["billing"]),
        (LLMProviderError("x", kind="refused"), ERROR_NOTICES["refused"]),
        (LLMProviderError("x", kind="http", status=404), MODEL_ERROR_NOTICE),
        (ZeroDivisionError("后端代码出错"), MODEL_ERROR_NOTICE),
    ],
)
def test_permanent_failures_are_not_retried(rig, wait_until, error, notice):
    r = rig(error, decision(say("[测试] 不应出现")))

    r.send("x")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    assert len(r.provider.requests) == 1 and r.notices == [notice]
    assert "[测试] 不应出现" not in r.shown()


def test_timeout_notice(rig, wait_until):
    r = rig(*[LLMProviderError("x", kind="timeout", retryable=True)] * 3)
    r.send("x")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    assert r.notices == [ERROR_NOTICES["timeout"]]


def test_failure_is_told_to_the_model_next_time(rig, wait_until):
    r = rig(AUTH_ERROR, SILENCE)
    r.send("[测试] 第一条")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)

    r.send("[测试] 第二条")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2)

    last = r.last_user_message()
    assert "[测试] 第一条" in last and "[测试] 第二条" in last  # 用户说过的话没有丢
    assert "上一次事件没有得到你的回应：模型后端调用失败" in last


def test_model_call_rate_limit(rig, wait_until):
    now = [1000.0]
    r = rig(SILENCE, SILENCE, SILENCE, max_model_calls_per_minute=2, clock=lambda: now[0])

    for index in range(3):
        r.send(f"第 {index} 条")
        assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == index + 1)

    assert len(r.provider.requests) == 2  # 第三次没有调用模型
    assert r.notices == [CALL_LIMIT_NOTICE]
    assert r.agent.conversation.turns[2].failure == "模型调用过于频繁"

    now[0] += 61  # 一分钟之后恢复
    r.send("第 3 条")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 4)
    assert len(r.provider.requests) == 3


def test_retries_count_towards_the_rate_limit(rig, wait_until):
    r = rig(*["不是 JSON"] * 10, max_retries=5, max_model_calls_per_minute=2)

    r.send("x")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 1)
    assert len(r.provider.requests) == 2
    assert r.notices == [CALL_LIMIT_NOTICE]


# ---- 暂停 ----


def test_message_while_paused_never_reaches_the_model(rig, wait_until):
    r = rig(decision(say("[测试] 不应出现")))
    r.body.set_paused(True)

    r.send("[测试] 暂停时发送")
    wait_until(lambda: False, timeout_ms=150)

    assert r.provider.requests == [] and r.notices == [PAUSED_NOTICE]
    assert len(r.agent.conversation) == 0


def test_pause_cancels_the_model_request_in_flight(rig, wait_until):
    r = rig(decision(say("[测试] 迟到的文字")), decision(say("[测试] 恢复后的回应")), delay=1.5)
    r.send("[测试] 暂停前发送")
    assert wait_until(lambda: len(r.provider.requests) == 1)

    started = time.monotonic()
    r.body.set_paused(True)

    assert r.agent.state == "idle" and r.notices == [PENDING_CANCELLED_NOTICE]
    assert wait_until(lambda: r.provider.cancelled == 1, timeout_ms=1000)  # 后端的等待被立刻打断
    assert time.monotonic() - started < 1.0
    wait_until(lambda: False, timeout_ms=1700)
    assert "[测试] 迟到的文字" not in r.shown()  # 即使之后有结果也不会被执行
    assert r.agent.conversation.turns[0].failure == "用户暂停了程序"

    r.provider.delay = 0
    r.body.set_paused(False)
    r.send("[测试] 恢复后发送")
    assert wait_until(r.settled)
    assert "[测试] 恢复后的回应" in r.shown()
    assert "上一次事件没有得到你的回应：用户暂停了程序" in r.last_user_message()


def test_pause_cancels_actions_and_reports_it(rig, wait_until):
    r = rig(decision(say("[测试] " + "很长的文字" * 40), act("set_font_size", size=30)), SILENCE, chars_per_second=20)
    r.send("x")
    assert wait_until(lambda: r.body.observe().typing)

    r.body.set_paused(True)

    assert r.agent.state == "idle" and r.notices == [PAUSE_CANCELLED_NOTICE]
    turn = r.agent.conversation.turns[0]
    assert [result.code for result in turn.results] == ["cancelled_by_pause"] * 2
    assert r.body.observe().font_size != 30

    r.body.set_paused(False)
    r.send("y")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2)
    assert "1. type_text：已取消（用户暂停，动作已取消）" in r.last_user_message()


def test_pause_drops_messages_still_waiting(rig, wait_until):
    r = rig(decision(say("[测试] 文字")), delay=0.5)
    r.send("第一条")
    r.send("排队的第二条")
    assert r.agent.pending_messages == 1
    # 等第一条的请求确实到了后端再暂停：否则「暂停抢在请求开始之前」时请求数是 0，测试结果取决于线程谁先跑
    assert wait_until(lambda: len(r.provider.requests) == 1)
    assert r.agent.pending_messages == 1

    r.body.set_paused(True)
    wait_until(lambda: False, timeout_ms=700)

    assert r.agent.pending_messages == 0 and len(r.provider.requests) == 1
    assert r.notices == [PENDING_CANCELLED_NOTICE]  # 只提示一次
    assert [turn.failure for turn in r.agent.conversation.turns] == ["用户暂停了程序"] * 2
    assert r.agent.conversation.turns[1].texts == ("排队的第二条",)  # 用户的话仍然记在对话里


def test_pause_during_retry_backoff_stops_the_retry(rig, wait_until):
    r = rig(CONNECTION_ERROR, decision(say("[测试] 不应出现")), retry_backoff_seconds=0.3)
    r.send("x")
    assert wait_until(lambda: len(r.provider.requests) == 1 and r.runner.pending_count == 0)

    r.body.set_paused(True)
    wait_until(lambda: False, timeout_ms=600)

    assert len(r.provider.requests) == 1 and "[测试] 不应出现" not in r.shown()


# ---- 多条消息与打断 ----


def test_messages_sent_while_busy_are_handled_together_afterwards(rig, wait_until):
    r = rig(decision(say("[测试] 回应一")), decision(say("[测试] 回应二")), delay=0.3)

    r.send("第一条")
    r.send("第二条")
    r.send("第三条")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2 and r.settled())
    assert len(r.provider.requests) == 2  # 同一时间只有一个模型请求；等待中的消息合并成一次
    turns = r.agent.conversation.turns
    assert turns[0].texts == ("第一条",) and turns[1].texts == ("第二条", "第三条")
    assert "用户连续发送了 2 条" in r.last_user_message()
    assert r.shown() == "[测试] 回应一\n[测试] 回应二"


def test_waits_until_the_user_has_finished_sending(rig, wait_until):
    """用户连着发几条：等发完了再一起看、一起回，而不是来一条回一条。"""
    r = rig(decision(say("[测试] 一起回")), reply_delay_seconds=0.4)

    r.send("第一条")
    wait_until(lambda: False, timeout_ms=200)
    r.send("第二条")
    wait_until(lambda: False, timeout_ms=200)
    r.send("第三条")
    wait_until(lambda: False, timeout_ms=200)
    assert r.provider.requests == [] and r.agent.waiting_for_more  # 每来一条都重新等

    assert wait_until(lambda: r.settled() and len(r.provider.requests) == 1)
    assert r.agent.conversation.turns[0].texts == ("第一条", "第二条", "第三条")
    assert "用户连续发送了 3 条" in r.last_user_message()
    wait_until(lambda: False, timeout_ms=300)
    assert len(r.provider.requests) == 1


def test_typing_in_the_input_box_keeps_her_waiting(rig, wait_until):
    r = rig(decision(say("[测试] 一起回")), reply_delay_seconds=0.3, max_reply_delay_seconds=10)
    box = r.body.window.input

    r.send("第一条")
    for _ in range(8):  # 用户还在打下一条：一直等
        box.insertPlainText("字")
        wait_until(lambda: False, timeout_ms=100)
    assert r.provider.requests == []

    box.submit()
    assert wait_until(lambda: r.settled() and len(r.provider.requests) == 1)
    assert r.agent.conversation.turns[0].texts == ("第一条", "字字字字字字字字")


def test_waiting_for_more_has_an_upper_limit(rig, wait_until):
    r = rig(decision(say("[测试] 不等了")), reply_delay_seconds=0.3, max_reply_delay_seconds=0.6)
    box = r.body.window.input

    r.send("第一条")
    started = time.monotonic()
    while not r.provider.requests and time.monotonic() - started < 3:
        box.insertPlainText("字")  # 一直在打字也不会让她无限等下去
        wait_until(lambda: False, timeout_ms=50)
    assert r.provider.requests and time.monotonic() - started < 1.5
    assert r.agent.conversation.turns[0].texts == ("第一条",)


def test_new_message_while_she_is_still_thinking_is_read_together(rig, wait_until):
    """她还在想、还没开口，用户又发了一条：放下这次的请求，两条合在一起重新想，只回一次。"""
    r = rig(
        decision(say("[测试] 只看到第一条的回应")),
        decision(say("[测试] 两条一起回")),
        delay=0.8, reply_delay_seconds=0.2, max_reply_delay_seconds=10,
    )
    discarded = []
    r.agent.turn_discarded.connect(discarded.append)
    finished = []
    r.agent.turn_finished.connect(finished.append)

    r.send("第一条")
    assert wait_until(lambda: len(r.provider.requests) == 1 and r.agent.state == "thinking")
    r.send("第二条")
    assert r.agent.state == "idle" and r.agent.waiting_for_more

    assert wait_until(lambda: len(r.provider.requests) == 2 and r.settled(), timeout_ms=5000)
    assert len(discarded) == 1 and discarded[0].texts == ("第一条",)
    assert r.provider.cancelled == 1
    turns = r.agent.conversation.turns
    assert len(turns) == 1 and turns[0].texts == ("第一条", "第二条")  # 作废的那一轮不留在记录里
    assert [turn.texts for turn in finished] == [("第一条", "第二条")]  # 记忆和活动记录只记一次
    assert "用户连续发送了 2 条" in r.last_user_message()
    assert r.shown() == "[测试] 两条一起回"


def test_message_while_she_is_typing_is_answered_next(rig, wait_until):
    """她已经开口在打字了，用户又发了一条：让她说完，这条下一轮再回（和真人一样）。"""
    r = rig(
        decision(say("[测试] 正在说的这句话比较长一些")),
        decision(say("[测试] 回第二条")),
        reply_delay_seconds=0.1, max_reply_delay_seconds=10, chars_per_second=20,
    )
    r.send("第一条")
    assert wait_until(lambda: r.agent.state == "acting")
    r.send("第二条")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2 and r.settled(), timeout_ms=8000)
    assert [turn.texts for turn in r.agent.conversation.turns] == [("第一条",), ("第二条",)]
    assert r.shown() == "[测试] 正在说的这句话比较长一些\n[测试] 回第二条"


def test_rethinking_stops_after_the_upper_limit(rig, wait_until):
    """从第一条算起超过上限就不再重来（不能一直重新调用模型）：先回完这几条，后来的下一轮回。"""
    r = rig(
        decision(say("[测试] 回第一条")),
        decision(say("[测试] 回第二条")),
        delay=0.8, reply_delay_seconds=0.1, max_reply_delay_seconds=0.3,
    )
    r.send("第一条")
    assert wait_until(lambda: len(r.provider.requests) == 1)
    wait_until(lambda: False, timeout_ms=350)  # 超过上限了，还在想
    assert r.agent.state == "thinking"
    r.send("第二条")
    assert r.agent.state == "thinking"
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2 and r.settled(), timeout_ms=5000)
    assert [turn.texts for turn in r.agent.conversation.turns] == [("第一条",), ("第二条",)]
    assert r.provider.cancelled == 0


def test_typing_without_sending_does_not_wake_her(rig, wait_until):
    r = rig(decision(say("[测试] 不应出现")), reply_delay_seconds=0.2)
    r.body.window.input.insertPlainText("还没发")
    wait_until(lambda: False, timeout_ms=400)
    assert r.provider.requests == [] and not r.agent.waiting_for_more


def test_pausing_while_waiting_for_more_drops_the_messages(rig, wait_until):
    r = rig(decision(say("[测试] 不应出现")), reply_delay_seconds=0.4)
    r.send("第一条")
    r.body.set_paused(True)
    wait_until(lambda: False, timeout_ms=700)
    assert r.provider.requests == [] and not r.agent.waiting_for_more
    assert PENDING_CANCELLED_NOTICE in r.notices


def test_new_message_ends_a_wait_but_not_the_typing(rig, wait_until):
    """角色在「等待」时用户发来消息：结束等待，后面的动作取消并如实告诉模型。"""
    r = rig(
        decision(say("[测试] 等待之前"), act("wait", seconds=60), say("[测试] 等待之后")),
        decision(say("[测试] 对新消息的回应")),
    )
    r.send("第一条")
    assert wait_until(lambda: r.executor.current_action == "wait")

    started = time.monotonic()
    r.send("等待期间发来的消息")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2 and r.settled())
    assert time.monotonic() - started < 3
    assert r.shown() == "[测试] 等待之前\n[测试] 对新消息的回应"
    assert [result.code for result in r.agent.conversation.turns[0].results] == [
        "ok",
        "cancelled_by_new_event",
        "cancelled_by_new_event",
    ]
    last = r.last_user_message()
    assert "2. wait：已取消（等待期间收到了新的事件，等待和它之后的动作没有执行）" in last
    assert r.notices == []


def test_new_message_does_not_cut_off_text_being_typed(rig, wait_until):
    text = "[测试] " + "正在输出的文字" * 12
    r = rig(decision(say(text), act("wait", seconds=60), say("[测试] 等待之后")), SILENCE, chars_per_second=150)
    r.send("第一条")
    assert wait_until(lambda: r.body.observe().typing)

    r.send("输出期间发来的消息")

    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2 and r.settled(), timeout_ms=8000)
    assert r.shown() == text  # 正在输出的话完整输出；之后的等待一开始就被结束
    assert [result.status for result in r.agent.conversation.turns[0].results] == ["ok", "cancelled", "cancelled"]


# ---- 动作结果的反馈 ----


def test_denied_and_adjusted_actions_are_reported_back(rig, wait_until):
    r = rig(
        decision(act("hide_window"), act("set_opacity", opacity=0.05), say("[测试] 文字")),
        SILENCE,
        deny=("hide_window",),
    )
    r.send("第一条")
    assert wait_until(r.settled)

    assert r.body.observe().window.visible is True  # 被禁止的动作没有执行
    assert r.notices == ["[未执行] 动作 hide_window 没有被允许"]
    assert r.body.observe().window.opacity == 0.3  # 超出范围的值被调整到允许的最低值

    r.send("第二条")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2)
    last = r.last_user_message()
    assert "1. hide_window：被拒绝（动作 hide_window 没有被允许）" in last
    assert '"opacity":0.3' in last and '"clamped":true' in last
    assert "3. type_text：成功" in last


def test_history_carries_earlier_turns(rig, wait_until):
    first = decision(say("[测试] 第一次的回应"))
    r = rig(first, SILENCE)
    r.send("[测试] 第一条")
    assert wait_until(r.settled)

    r.send("[测试] 第二条")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2)

    messages = r.provider.requests[1].messages
    assert [message.role for message in messages] == ["system", "user", "assistant", "user"]
    assert "[测试] 第一条" in messages[1].content
    assert json.loads(messages[2].content) == json.loads(first)
    assert "[测试] 第二条" in messages[3].content


def test_body_state_in_context_is_the_real_current_state(rig, wait_until):
    r = rig(decision(act("resize_window", width=480, height=300), act("set_font_size", size=18)), SILENCE)
    r.send("第一条")
    assert wait_until(r.settled)

    r.send("第二条")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2)

    state_json = r.last_user_message().split("身体状态 " + "=" * 20 + "\n")[1].split("\n\n")[0]
    state = json.loads(state_json)
    assert (state["body"]["window"]["width"], state["body"]["window"]["height"]) == (480, 300)
    assert state["body"]["font_size"] == 18 and state["limits"]["max_font_size"] == 72


# ---- 切换后端与退出 ----


def test_switching_backend_keeps_the_conversation(rig, wait_until):
    r = rig(decision(say("[测试] 旧后端的回应")))
    r.send("[测试] 给旧后端的消息")
    assert wait_until(r.settled)

    replacement = ScriptedProvider(decision(say("[测试] 新后端的回应")), model="another-model")
    r.runner.set_provider(replacement)
    r.send("[测试] 给新后端的消息")
    assert wait_until(lambda: len(r.agent.conversation.finished_turns()) == 2 and r.settled())

    assert len(r.provider.requests) == 1 and len(replacement.requests) == 1
    context = "\n".join(message.content for message in replacement.requests[0].messages)
    assert "[测试] 给旧后端的消息" in context and "[测试] 旧后端的回应" in context
    assert [turn.provider for turn in r.agent.conversation.turns] == ["scripted/scripted-model", "scripted/another-model"]
    assert r.shown() == "[测试] 旧后端的回应\n[测试] 新后端的回应"


def test_shutdown_while_waiting_for_the_model(rig, wait_until):
    r = rig(decision(say("[测试] 不应出现")), delay=0.4)
    r.send("x")
    assert wait_until(lambda: len(r.provider.requests) == 1)

    r.agent.shutdown()
    r.agent.shutdown()
    r.send("退出之后的消息")
    wait_until(lambda: False, timeout_ms=600)

    assert r.shown() == "" and r.notices == [] and len(r.provider.requests) == 1


def test_stale_results_from_the_runner_are_ignored(rig, wait_until):
    r = rig(SILENCE)

    r.runner.succeeded.emit(999, LLMResponse(text=decision(say("[测试] 不知从哪来的")), provider="x", model="y"))
    r.runner.failed.emit(998, LLMProviderError("x"))
    wait_until(lambda: False, timeout_ms=100)

    assert r.shown() == "" and r.notices == [] and r.agent.state == "idle"
