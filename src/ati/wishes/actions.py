"""want：她向用户要一样东西（P16，能力等级 L5「互动」）。

只是记进「她想要的」清单、在工作区「收到的」里建一个文件夹；不会替她说话，想让用户知道就自己说。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from pydantic import StringConstraints

from ati.actions.executor import ActionContext, ActionDenied, Completion
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import ActionData, ActionParams
from ati.memory.store import MemoryRejected
from ati.wishes.service import MAX_ITEM, MAX_OPEN, MAX_WHY, RECEIVED, WishService

WANT = "want"


class WantParams(ActionParams):
    #: 要什么（一句话）
    item: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ITEM)]
    #: 为什么想要
    why: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_WHY)] = ""


class WantData(ActionData):
    wish_id: int
    #: added 新记下 / duplicate 和一件还在等的一样，没有新增
    outcome: str
    #: 用户要把东西放进哪个文件夹（相对工作区）
    folder: str
    #: 现在还在等的有几件
    open_wishes: int


WANT_DESCRIPTION = (
    f"向用户要一样东西：item 写要什么（最多 {MAX_ITEM} 个字），why 写为什么想要。记进「她想要的」清单，"
    f"程序在工作区「{RECEIVED}」文件夹里给它建一个文件夹；用户把东西（文件）放进去就算给了你，那时会叫醒你告诉你收到了什么；"
    f"用户也可能说不给。同时最多 {MAX_OPEN} 件还在等的；和还在等的一样的不会重复记。"
    "这个动作不会替你说话，想让用户知道就自己说。"
)


def register_wish_actions(
    registry: ActionRegistry, wishes: WishService, *, current_event: Callable[[], int | None]
) -> None:
    def want(params: WantParams, ctx: ActionContext, completion: Completion) -> None:
        try:
            result = wishes.want(params.item, params.why, event_id=current_event())
        except MemoryRejected as exc:
            raise ActionDenied("wishes_full", str(exc)) from exc
        completion.succeed(WantData(
            wish_id=result.wish_id, outcome=result.outcome, folder=result.folder, open_wishes=result.open_count,
        ))

    registry.register(ActionSpec(WANT, WANT_DESCRIPTION, WantParams, WantData, want))
