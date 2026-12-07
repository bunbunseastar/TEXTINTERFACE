"""活动记录：每一轮（一次事件和角色对它的反应）写一行 JSON，方便事后查看角色自主做了什么、花了多少次调用。

文件：<日志目录>/activity.jsonl。每行一个对象，例如

    {"time": "2026-12-04T15:02:11", "turn": 7, "trigger": "scheduled_wake",
     "details": ["15:02:11 到了自主唤醒的时间。…"], "provider": "deepseek/deepseek-v4-pro",
     "attempts": 1, "prompt_tokens": 5210, "completion_tokens": 96,
     "actions": [{"action": "type_text", "status": "ok"}], "next_wake_seconds": 900, "failure": null}

不记录用户输入的原文（用户消息那一轮只记字数），也不记录角色打出的文字内容——
它们已经显示在窗口里，日志只回答「什么时候、因为什么、做了哪些动作、结果如何」。
文件超过上限时改名为 activity.jsonl.1（只保留一份旧文件）。写入失败不影响程序运行。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path
from typing import Any

from ati.core.conversation import Turn
from ati.core.events import USER_MESSAGE

FILENAME = "activity.jsonl"
MAX_BYTES = 5 * 1024 * 1024

log = logging.getLogger("ati.activity")


def turn_record(turn: Turn) -> dict[str, Any]:
    decision = turn.decision
    record: dict[str, Any] = {
        "time": dt.datetime.fromtimestamp(turn.at).isoformat(timespec="seconds"),
        "turn": turn.number,
        "trigger": turn.event,
    }
    if turn.event == USER_MESSAGE:
        record["user_messages"] = len(turn.texts)
        record["user_chars"] = sum(len(text) for text in turn.texts)
    record["details"] = list(turn.details)
    record["provider"] = turn.provider
    record["attempts"] = turn.attempts
    record["prompt_tokens"] = turn.prompt_tokens
    record["cached_tokens"] = getattr(turn, "cached_tokens", 0)
    if getattr(turn, "plain_talk", None):
        record["plain_talk"] = turn.plain_talk
    record["completion_tokens"] = turn.completion_tokens
    actions = []
    if decision is not None:
        for position, item in enumerate(decision.actions):
            name = item.get("action") if isinstance(item, dict) else getattr(item, "action", None)
            entry: dict[str, Any] = {"action": name if isinstance(name, str) else "?"}
            if position < len(turn.results):
                result = turn.results[position]
                entry["status"] = result.status
                if result.code:
                    entry["code"] = result.code
            actions.append(entry)
    record["actions"] = actions
    record["next_wake_seconds"] = decision.next_wake_seconds if decision is not None else None
    record["failure"] = turn.failure
    return record


class ActivityLog:
    def __init__(self, directory: Path | str, max_bytes: int = MAX_BYTES) -> None:
        self.path = Path(directory) / FILENAME
        self._max_bytes = max_bytes
        self._warned = False

    def record(self, turn: Turn) -> None:
        line = json.dumps(turn_record(turn), ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_file() and self.path.stat().st_size + len(line.encode("utf-8")) > self._max_bytes:
                os.replace(self.path, self.path.with_name(FILENAME + ".1"))
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line)
        except OSError as exc:
            if not self._warned:
                log.warning("无法写入活动记录 %s：%s（之后不再提示）", self.path, exc)
                self._warned = True

    def read_recent(self, count: int = 50) -> list[dict[str, Any]]:
        """读取最近的若干条记录（给界面显示）。"""
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return []
        records = []
        for line in lines[-count:]:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                records.append(value)
        return records
