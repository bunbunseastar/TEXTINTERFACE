"""同住者的来去。只让主角色控制同一个同住席位，不让模型指定文件、人设或其他窗口。"""
from __future__ import annotations

import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict

from ati.actions.executor import ActionRejected
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import ActionData, ActionParams
from ati.core.character import CharacterError, is_valid_id, list_characters, read_persona
from ati.settings.personas import EXAMPLE_PERSONA

COMPANION_WINDOW = "companion_window"
log = logging.getLogger("ati.visits")


class VisitState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    target: str = ""
    # 用户叫来后为 free；用户关掉后只能再叫回来一次。用过后直到用户手动叫来都不再重置。
    reopen: Literal["free", "once", "spent"] = "free"


class Visits:
    def __init__(self, path: Path, characters: Path, owner: str, save: Callable, clock=time.monotonic):
        self.path, self.characters, self.owner = path, characters, owner
        self._save = save
        self._clock = clock
        self._recent = deque()
        self.revision = 0
        self._turn = None
        self.save_failed = False
        try:
            self.state = VisitState.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            self.state = VisitState()
        except (OSError, ValueError):
            log.warning("读不到同住记录，等用户手动叫来同住者")
            self.state = VisitState(reopen="spent")

    def target(self) -> str:
        target = self.state.target
        if target:
            return target if target != self.owner and is_valid_id(target) and (self.characters / target).is_dir() else ""
        try:
            # 用户可以手动选示例人设，但不要把程序附带的模板当成她想见的人。
            others = [k for k in list_characters(self.characters) if k not in (self.owner, EXAMPLE_PERSONA)]
            return others[0] if len(others) == 1 else ""
        except OSError:
            return ""

    def name(self, target: str) -> str:
        try:
            info = read_persona(self.characters / target / "persona.toml")
            return info.name if info and info.name else target
        except CharacterError:
            return target

    def update(self, target: str, reopen: str) -> None:
        self.revision += 1
        self.state = VisitState(target=target, reopen=reopen)
        try:
            self._save(self.path, self.state.model_dump())
            self.save_failed = False
        except OSError:
            self.save_failed = True
            log.exception("无法保存同住者状态，本次不再自动叫人")

    def user_closed(self, target: str) -> None:
        self.update(target, "once" if self.state.reopen == "free" else "spent")

    def may_open(self) -> bool:
        return not self.save_failed and self.state.reopen != "spent" and bool(self.target())

    def begin_turn(self, number: int) -> None:
        self._turn = (number, self.revision, self.target())

    def check(self, number: int | None) -> None:
        if number is None or self._turn != (number, self.revision, self.target()):
            raise ActionRejected("visit_changed", "同住情况已经变了，等下一轮再决定")
        now = self._clock()
        while self._recent and now - self._recent[0] >= 60:
            self._recent.popleft()
        if len(self._recent) >= 2:
            raise ActionRejected("visit_limit", "这一分钟已经变动两次了，先让彼此歇一下")

    def used(self) -> None:
        self._turn = None
        self._recent.append(self._clock())


class VisitParams(ActionParams):
    operation: Literal["open", "close"]


class VisitData(ActionData):
    name: str
    note: str


def register_visits(registry: ActionRegistry, host_of: Callable) -> None:
    def visit(params, ctx, completion):
        host = host_of()
        if host is None:
            raise ActionRejected("not_host", "不能控制主角色或其他程序的窗口")
        completion.succeed(host.visit(params.operation))

    registry.register(ActionSpec(
        COMPANION_WINDOW,
        "自主决定同住者的来去。operation=open 叫她来，close 直接送她走。"
        "没问就关掉她的窗口很粗鲁，她会记得，也会生气或难过。一次只能做一件，一分钟最多两次。",
        VisitParams, VisitData, visit,
    ))
