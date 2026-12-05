"""记忆相关的动作：remember（主动记住）、recall（回想）、finish_task（了结一件事）。

和其他动作一样经过动作执行器：要在 config/permissions.toml 里允许才能使用，参数严格校验。
执行函数只通过 MemoryService 接触记忆库，不碰窗口，也不碰数据库连接以外的任何东西。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from ati.actions.executor import ActionContext, ActionRejected, Completion
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import CODE_HANDLER_ERROR, ActionData, ActionParams
from ati.memory.dynamics import normalize_emotion
from ati.memory.store import MAX_CONTENT, MemoryRejected

MemoryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=MAX_CONTENT)]


class RememberParams(ActionParams):
    #: 要记住的内容，一句准确的话
    content: MemoryText
    #: episodic 发生过的事 / semantic 事实 / procedural 怎么用工具 / relational 关系 / task 还没做完的事
    category: Literal["episodic", "semantic", "procedural", "relational", "task"]
    #: user_stated 用户明确告诉你的 / observed 实际发生的 / inferred 你的推测 / experience 你形成的经验
    kind: Literal["user_stated", "observed", "inferred", "experience"] = "observed"
    #: 重要程度 1 到 5
    importance: int = Field(default=3, ge=1, le=5)
    #: 可信度 0 到 1
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    #: 和哪几条记忆矛盾（记忆编号）
    conflicts_with: list[int] = Field(default_factory=list, max_length=10)
    #: 要取代哪几条记忆（记忆编号）
    replaces: list[int] = Field(default_factory=list, max_length=10)
    #: 这件事带着的情绪：joy 高兴 / warmth 温暖 / calm 平静 / surprise 惊讶 / sadness 难过 / anger 生气 / fear 害怕 / disgust 反感；没有就不写
    emotion: Literal["", "joy", "warmth", "calm", "surprise", "sadness", "anger", "fear", "disgust"] = ""
    #: 情绪有多强，0 到 1
    emotion_intensity: float = Field(default=0.0, ge=0.0, le=1.0)
    #: 大意：过了很久以后还会记得的轮廓，一句很短的话
    gist: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    #: category 为 task 时：这件事定在哪一天（YYYY-MM-DD），到了那天程序会叫醒你一次
    due: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")] | None = None

    @field_validator("emotion", mode="before")
    @classmethod
    def _known_emotion(cls, value: object) -> object:
        """中文名或常见的近义说法（「害怕」「紧张」「nervous」）换成程序的写法；真不认识的照样不合法。"""
        return normalize_emotion(value) or value


class RememberData(ActionData):
    #: 记忆或事项的编号
    id: int
    #: memory 长期记忆 / task 还没做完的事
    saved_as: str
    #: added 新记下 / duplicate 和已有的重复，没有新增
    outcome: str
    note: str = ""


class RecallParams(ActionParams):
    #: 想回想什么（关键词或一句话）
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    #: 最多几条
    limit: int = Field(default=8, ge=1, le=20)


class RecalledMemory(ActionData):
    id: int
    category: str
    kind: str
    #: 记得的内容。模糊了的只有大意
    content: str
    status: str
    confidence: float
    date: str
    #: 记不太清了，只记得大概
    blurred: bool = False
    #: 这件事带着的情绪
    emotion: str = ""
    #: 由哪一条联想到的（例如「#3·同一个人」），直接查到的为空
    via: str = ""


class RecalledMessage(ActionData):
    time: str
    #: user 用户 / character 你自己
    role: str
    text: str


class RecalledTask(ActionData):
    id: int
    content: str
    date: str
    #: 定在哪一天（没有日子时为空）
    due: str = ""


class RecalledDiary(ActionData):
    #: 日记 / 周记 / 章节
    level: str
    #: 写的是哪段时间
    period: str
    title: str = ""
    content: str


class RecallData(ActionData):
    memories: list[RecalledMemory]
    messages: list[RecalledMessage]
    tasks: list[RecalledTask]
    #: 你写过的日记、周记、章节里相关的
    diary: list[RecalledDiary] = Field(default_factory=list)


class FinishTaskParams(ActionParams):
    task_id: int = Field(ge=1)
    #: done 做完了 / dropped 不做了
    status: Literal["done", "dropped"] = "done"
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class FinishTaskData(ActionData):
    task_id: int
    status: str


def remember_naming(user_name: str, self_name: str) -> str:
    """remember 的说明里加的一句：记下的内容怎么称呼（称呼由用户在 config/app.toml 里设定）。"""
    return f"content 从你自己的角度写：你自己写成「{self_name}」，用户写成「{user_name}」。"


def register_memory_actions(
    registry: ActionRegistry,
    service,
    *,
    naming: str = "",
    semantic=None,
    weights: Callable[[], object] | None = None,
) -> None:
    """把记忆动作登记进注册表。service 是 ati.memory.service.MemoryService。
    naming：remember 的说明后面加的一句，说明记下的内容怎么称呼（见 remember_naming）。
    semantic：ati.memory.semantic.SemanticMemory，有向量模型时 recall 也按意思找；weights 给出打分权重。"""

    def remember(params: RememberParams, ctx: ActionContext, completion: Completion) -> None:
        try:
            data = service.remember(params)
        except MemoryRejected as exc:
            raise ActionRejected("memory_rejected", str(exc)) from exc
        completion.succeed(data)

    def recall(params: RecallParams, ctx: ActionContext, completion: Completion) -> None:
        chosen = weights() if weights is not None else None
        if semantic is None or not semantic.available:
            completion.succeed(service.recall(params.query, params.limit, weights=chosen))
            return
        completion.on_cancel(lambda: None)

        def found(similarities) -> None:
            # 向量算好了（或者算不了，similarities 为 None）：在 GUI 主线程里接着查
            if completion.resolved:
                return
            try:
                data = service.recall(
                    params.query,
                    params.limit,
                    similarities.memory if similarities is not None else None,
                    chosen,
                    diary_semantic=similarities.diary if similarities is not None else None,
                )
            except Exception as exc:  # noqa: BLE001 - 这里已经不在执行器的保护之内
                completion.fail(CODE_HANDLER_ERROR, f"查找记忆时出错：{exc}")
                return
            completion.succeed(data)

        semantic.lookup(params.query, found)

    def finish_task(params: FinishTaskParams, ctx: ActionContext, completion: Completion) -> None:
        if not service.finish_task(params.task_id, params.status, params.note):
            raise ActionRejected("no_such_task", f"没有编号为 {params.task_id} 的事项")
        completion.succeed(FinishTaskData(task_id=params.task_id, status=params.status))

    for name, description, params_model, result_model, handler in MEMORY_ACTIONS(remember, recall, finish_task):
        if name == "remember" and naming:
            description = f"{description}{naming}"
        registry.register(ActionSpec(name, description, params_model, result_model, handler))


def MEMORY_ACTIONS(remember, recall, finish_task):  # noqa: N802 - 和 PHASE2_ACTIONS 的写法保持一致
    return (
        (
            "remember",
            "把一件事记进长期记忆（category 为 task 时记成还没做完的事）。来源自动记为当前这次事件。"
            "kind 为 user_stated 只能用在回应用户消息的时候。",
            RememberParams,
            RememberData,
            remember,
        ),
        (
            "recall",
            "在长期记忆、你写过的日记、过去的交流记录和还没做完的事里查找。"
            "很久以前的事可能只记得大概（blurred），原话可以在交流记录里找。"
            "结果在下一次事件里告诉你（自主活动开着时，几秒后就会再醒来一次）。",
            RecallParams,
            RecallData,
            recall,
        ),
        ("finish_task", "把一件还没做完的事标记为做完了（done）或不做了（dropped）。", FinishTaskParams, FinishTaskData, finish_task),
    )


MEMORY_ACTION_NAMES = ("remember", "recall", "finish_task")
#: 结果要尽快告诉角色的动作：执行之后很快再醒来一次
FOLLOW_UP_ACTIONS = frozenset({"recall"})
