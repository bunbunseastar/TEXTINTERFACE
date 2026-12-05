"""自主学习的三个动作（能力等级 L6「学习」，和上网同一级）：

- add_learning_goal：记下一件想了解的事；
- start_learning：开始在后台学一件想了解的事（马上返回，学完了以 LEARNING_FINISHED 事件叫醒她）；
- drop_learning_goal：不学某件事了。

和其他动作一样经过动作执行器：要在 config/permissions.toml 里允许、在「能力」页开放才能使用，参数严格校验。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from pydantic import Field, StringConstraints

from ati.actions.executor import ActionContext, ActionDenied, ActionError, ActionRejected, Completion
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import ActionData, ActionParams
from ati.learning.book import MAX_QUESTION, MAX_WHY, LearningBook
from ati.learning.worker import LearningRejected, LearningWorker
from ati.memory.store import MemoryRejected
from ati.settings.manager import LearningSection

LEARNING_ACTION_NAMES = ("add_learning_goal", "start_learning", "drop_learning_goal")
#: 被拒绝时算「不允许」（不是出错）的原因
DENIED_CODES = ("learning_paused", "learning_busy", "learning_budget", "learning_not_ready", "learning_full")


class AddLearningGoalParams(ActionParams):
    #: 想了解什么（一句话的问题）
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=MAX_QUESTION)]
    #: 为什么想知道
    why: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_WHY)] = ""
    #: 有多想知道，1 到 5
    priority: int = Field(default=3, ge=1, le=5)


class AddLearningGoalData(ActionData):
    goal_id: int
    #: added 新记下 / duplicate 和一件还想了解的事差不多，没有新增
    outcome: str


class StartLearningParams(ActionParams):
    #: 学哪一件想了解的事（编号）
    goal_id: int = Field(ge=1)


class StartLearningData(ActionData):
    session_id: int
    goal_id: int
    question: str
    notice: str


class DropLearningGoalParams(ActionParams):
    goal_id: int = Field(ge=1)
    #: 为什么不学了（一句话，可以不写）
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class DropLearningGoalData(ActionData):
    goal_id: int
    status: str


STARTED_NOTICE = "已经在后台开始学了。学完（或者没学成）时会叫醒你，告诉你记下了什么；这期间你照常做别的事。"


def register_learning_actions(
    registry: ActionRegistry,
    book: LearningBook,
    worker: LearningWorker,
    *,
    settings: Callable[[], LearningSection],
    current_event: Callable[[], int | None],
) -> None:
    def rejected(exc: LearningRejected) -> ActionError:
        return (ActionDenied if exc.code in DENIED_CODES else ActionRejected)(exc.code, exc.message)

    def add_learning_goal(params: AddLearningGoalParams, ctx: ActionContext, completion: Completion) -> None:
        try:
            goal_id, outcome = book.add_goal(
                params.question, params.why, origin="self", source_event_id=current_event(),
                priority=params.priority, max_open=settings().max_open_goals,
            )
        except MemoryRejected as exc:
            raise ActionDenied("learning_full", str(exc)) from exc
        completion.succeed(AddLearningGoalData(goal_id=goal_id, outcome=outcome))

    def start_learning(params: StartLearningParams, ctx: ActionContext, completion: Completion) -> None:
        try:
            session_id = worker.start(params.goal_id)
        except LearningRejected as exc:
            raise rejected(exc) from exc
        goal = book.get_goal(params.goal_id) or {"question": ""}
        completion.succeed(StartLearningData(
            session_id=session_id, goal_id=params.goal_id, question=goal["question"], notice=STARTED_NOTICE
        ))

    def drop_learning_goal(params: DropLearningGoalParams, ctx: ActionContext, completion: Completion) -> None:
        goal = book.get_goal(params.goal_id)
        if goal is None:
            raise ActionRejected("no_such_goal", f"没有编号为 {params.goal_id} 的想了解的事")
        current = worker.current
        if current is not None and current["goal_id"] == params.goal_id:
            worker.cancel("她决定不学这件事了")
        book.set_goal_status(params.goal_id, "dropped", params.reason or "她自己决定不学了")
        completion.succeed(DropLearningGoalData(goal_id=params.goal_id, status="dropped"))

    registry.register(ActionSpec(
        "add_learning_goal",
        "记下一件你想了解的事（一句话的问题，可以写为什么想知道、有多想知道）。只是记下来，不会马上去查；"
        "和一件还想了解的事差不多时不会重复记。",
        AddLearningGoalParams, AddLearningGoalData, add_learning_goal,
    ))
    registry.register(ActionSpec(
        "start_learning",
        "开始在后台学一件想了解的事（goal_id 是它的编号）：想好搜什么、搜索、挑一到几个网页读、写读书笔记和你的看法，"
        "笔记记进长期记忆（标明出处和「自己学来的」，看法标为「自己的看法」）。马上返回，学完时会叫醒你。"
        "同一时间只学一件；每天的次数有上限，用户可以暂停学习；搜索和读网页也算进每天上网的次数。",
        StartLearningParams, StartLearningData, start_learning,
    ))
    registry.register(ActionSpec(
        "drop_learning_goal",
        "不学某件想了解的事了（正在学的也会停下）。",
        DropLearningGoalParams, DropLearningGoalData, drop_learning_goal,
    ))
