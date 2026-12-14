"""近期对话记录：本次运行期间发生过的事件、模型的决定和动作的执行结果。

只保存在内存里。它不属于任何一个模型后端，所以切换后端不会丢失对话。
程序退出后不保留——跨越重启的长期记忆是 Phase 5 的内容。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from ati.actions.schemas import ActionResult
from ati.core.protocol import ModelDecision

#: 内存中最多保留多少轮（给模型看的轮数另由配置限制）
MAX_STORED_TURNS = 500


@dataclass
class Turn:
    """一轮：一次事件，以及模型对它的决定和决定的执行结果。"""

    number: int
    #: 事件类型（见 ati.core.events）。几个事件合并成一轮时，是其中最主要的那一个。
    event: str
    #: 用户发来的文字（等待期间连发的多条会合并成一轮）。其他事件没有。
    texts: tuple[str, ...]
    #: 程序写的事实说明：这一轮还包括哪些事件、为什么在这个时间醒来。不含用户的原话。
    details: tuple[str, ...] = ()
    #: 她听到的话（P25，见 Event.heard）。不进日志
    heard: tuple[str, ...] = ()
    #: 这一轮开始的时间（time.time()）
    at: float = field(default_factory=time.time)
    #: 模型的决定。没有得到有效决定时为 None。
    decision: ModelDecision | None = None
    #: 每条动作的执行结果，与 decision.actions 一一对应
    results: list[ActionResult] = field(default_factory=list)
    #: 没有得到有效决定的原因（给模型和日志看的一句话）
    failure: str | None = None
    #: 做出这次决定的后端
    provider: str = ""
    #: 这一轮一共向模型发了几次请求（包括重试和改正）
    attempts: int = 0
    #: 开始执行动作时她的字号和文字颜色（聊天记录照着显示，1.12.8）。不给模型看
    style: tuple[int, str] | None = None
    #: 去 AI 腔查出来的（1.13.0）：score、findings、redone，重说过的还有 score_after、used
    plain_talk: dict | None = None
    #: 这一轮各次请求合计的 token 用量（后端没有提供时为 0）
    prompt_tokens: int = 0
    completion_tokens: int = 0
    #: 其中命中服务商缓存的输入 token（1.12.5）
    cached_tokens: int = 0
    #: 这一轮是否已经结束（动作执行完，或者已经确定失败）
    finished: bool = False
    #: 同住角色直接发给她的互动，合并事件时取最后一位。不从模型或名字推断。
    peer_id: str | None = None


class Conversation:
    def __init__(self, max_turns: int = MAX_STORED_TURNS) -> None:
        self._turns: list[Turn] = []
        self._max_turns = max(1, max_turns)
        self._next_number = 1

    def begin(
        self, event: str, texts: tuple[str, ...] = (), details: tuple[str, ...] = (), heard: tuple[str, ...] = ()
    ) -> Turn:
        """开始新的一轮并记录下来。"""
        turn = Turn(
            number=self._next_number, event=event, texts=tuple(texts), details=tuple(details), heard=tuple(heard)
        )
        self._next_number += 1
        self._turns.append(turn)
        del self._turns[: max(0, len(self._turns) - self._max_turns)]
        return turn

    def discard(self, turn: Turn) -> None:
        """这一轮作废了（她还没开口，用户又发来了消息，要合在一起重新想）：从记录里拿掉，不当作发生过。"""
        if turn in self._turns:
            self._turns.remove(turn)

    @property
    def turns(self) -> list[Turn]:
        return list(self._turns)

    def finished_turns(self) -> list[Turn]:
        return [turn for turn in self._turns if turn.finished]

    def last_user_turn(self) -> Turn | None:
        for turn in reversed(self._turns):
            if turn.event == "user_message":
                return turn
        return None

    def __len__(self) -> int:
        return len(self._turns)
