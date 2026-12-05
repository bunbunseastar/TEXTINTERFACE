"""自我认识的边界，以及三种后台请求各自能返回的数据。"""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Kind = Literal["habit", "preference", "opinion", "interest", "relating", "skill"]
KINDS = dict(habit="习惯", preference="偏好", opinion="看法", interest="兴趣", relating="相处方式", skill="会做的事")
STATES = dict(review="待审查", pending="待你批准", active="已生效", retired="已撤回", rejected="未采用")
VERDICTS = dict(compatible="相容", conflict="冲突", uncertain="说不准")
CORE_QUESTIONS = ("你是谁？对你来说，什么一直没有变？", "碰到自己拿不准的事，你会怎么做？", "和熟悉的人意见不同时，你通常怎么回应？")
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Explanation = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]


class Data(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GrowthSection(Data):
    min_memories: int = Field(default=3, ge=1, le=20)
    min_days: int = Field(default=2, ge=1, le=20)
    max_per_week: int = Field(default=3, ge=0, le=30)
    checkup_days: int = Field(default=30, ge=0, le=365)  # 0：只手动体检


class PersonaGrowth(Data):
    allow: tuple[Kind, ...] = tuple(KINDS)


class Proposal(Data):
    kind: Kind
    content: ShortText
    reason: Explanation
    evidence: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1, max_length=40)


class Reflection(Data):
    proposals: list[Proposal] = Field(max_length=2)


class Review(Data):
    verdict: Literal["compatible", "conflict", "uncertain"]
    touches_core: bool = Field(strict=True)
    reason: Explanation


class Checkup(Data):
    answers: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]] = Field(
        min_length=1, max_length=10
    )
