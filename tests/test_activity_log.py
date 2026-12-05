"""活动记录：每一轮写一行 JSON，不含用户原文和角色打出的文字。"""
from __future__ import annotations

import json

from agent_rig import act, decision, say

from ati.actions import ActionResult
from ati.core.activity_log import FILENAME, ActivityLog, turn_record
from ati.core.conversation import Conversation
from ati.core.protocol import parse_model_output


def make_turn(event="scheduled_wake", texts=(), output=None, results=(), failure=None):
    turn = Conversation().begin(event, texts, ("[测试] 说明",))
    turn.decision = parse_model_output(output) if output is not None else None
    turn.results = list(results)
    turn.failure = failure
    turn.provider = "scripted/scripted-model"
    turn.attempts = 1
    turn.prompt_tokens, turn.completion_tokens = 100, 10
    turn.finished = True
    return turn


def test_record_contains_what_happened_but_no_texts():
    output = decision(say("[测试] 角色打出的字"), act("set_font_size", size=18), next_wake_seconds=600)
    results = [
        ActionResult(batch_id=1, index=0, action="type_text", status="ok", code="ok"),
        ActionResult(batch_id=1, index=1, action="set_font_size", status="denied", code="permission_denied"),
    ]
    record = turn_record(make_turn(output=output, results=results))
    assert record["trigger"] == "scheduled_wake"
    assert record["actions"] == [
        {"action": "type_text", "status": "ok", "code": "ok"},
        {"action": "set_font_size", "status": "denied", "code": "permission_denied"},
    ]
    assert record["next_wake_seconds"] == 600
    assert (record["attempts"], record["prompt_tokens"], record["completion_tokens"]) == (1, 100, 10)
    assert "[测试] 角色打出的字" not in json.dumps(record, ensure_ascii=False)

    user = turn_record(make_turn("user_message", ("[测试] 用户的秘密",), output='{"actions": []}'))
    assert user["user_messages"] == 1 and user["user_chars"] == len("[测试] 用户的秘密")
    assert "秘密" not in json.dumps(user, ensure_ascii=False)


def test_failed_turn_is_recorded():
    record = turn_record(make_turn(failure="模型后端调用失败"))
    assert record["failure"] == "模型后端调用失败" and record["actions"] == []
    assert record["next_wake_seconds"] is None


def test_log_appends_lines_and_rotates(tmp_path):
    log = ActivityLog(tmp_path, max_bytes=600)
    for _ in range(6):
        log.record(make_turn(output='{"actions": []}'))
    assert (tmp_path / FILENAME).is_file() and (tmp_path / (FILENAME + ".1")).is_file()
    recent = log.read_recent(10)
    assert recent and all(record["trigger"] == "scheduled_wake" for record in recent)


def test_unwritable_log_does_not_raise(tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    ActivityLog(blocker).record(make_turn(output='{"actions": []}'))  # 不抛出异常
    assert ActivityLog(blocker).read_recent() == []
