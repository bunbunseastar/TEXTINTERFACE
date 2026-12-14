"""每次做决定之前，角色「想起来」的东西：资料库里相关的条目、相关的长期记忆、还没做完的事、相关的日记。

ContextBuilder 通过 recall 回调调用这里，结果放在事件前面。

有向量模型时还要「按意思想起来」：话题的向量要联网算，不能在组装请求时等着。所以 Agent 开始一轮之前先调用
prepare()，在后台算好（最多等 [memory] semantic_wait_seconds 秒，超过就这一次只按字面），再组装请求。
"""
from __future__ import annotations

import logging
import sqlite3
from collections import OrderedDict
from collections.abc import Callable

from PySide6.QtCore import QTimer

from ati.core.conversation import Turn
from ati.core.events import USER_MESSAGE
from ati.core.lore import Lore, render_recalled

log = logging.getLogger("ati.memory")

LORE_TITLE = "你想起来的事（资料库，正式设定）"
_TEXT_ACTIONS = ("type_text", "append_text", "talk_to")
#: 记住最近几个话题的相似度
FOUND_CACHE = 8
#: 没有设置时最多等话题的向量多少秒
DEFAULT_WAIT_SECONDS = 4.0


def spoken_texts(turn: Turn) -> list[str]:
    """这一轮角色真的打在窗口里的文字。"""
    if turn.decision is None:
        return []
    texts = []
    for position, result in enumerate(turn.results):
        if result.action not in _TEXT_ACTIONS or not result.ok or position >= len(turn.decision.actions):
            continue
        request = turn.decision.actions[position]
        params = request.get("params") if isinstance(request, dict) else None
        text = params.get("text") if isinstance(params, dict) else None
        if isinstance(text, str) and text.strip():
            texts.append(text)
    return texts


def topic_of(current: Turn, history: list[Turn], *, look_back: int = 2) -> str:
    """现在在聊什么：用户这次发来的文字。没有的话（自主醒来），用最近几轮双方说过的话。"""
    return topic_from(current.texts if current.event == USER_MESSAGE else (), history, look_back=look_back)


def topic_from(texts: tuple[str, ...] | list[str], history: list[Turn], *, look_back: int = 2) -> str:
    """同 topic_of，用在这一轮还没开始的时候：texts 是用户这次发来的文字（自主醒来时为空）。"""
    if texts:
        return "\n".join(texts)
    parts: list[str] = []
    for turn in history[-look_back:]:
        parts += list(turn.texts)
        parts += spoken_texts(turn)
    return "\n".join(parts)


class Recollection:
    def __init__(
        self,
        lore: Lore | None = None,
        *,
        memory=None,
        self_model=None,
        phone=None,
        lore_limit: int = 6,
        lore_chars: int = 1200,
        semantic=None,
        weights: Callable[[], object] | None = None,
        wait_seconds: Callable[[], float] | None = None,
        extra: Callable[[], list[tuple[str, str]]] | None = None,
    ) -> None:
        """memory：ati.memory.service.MemoryService；没有接入长期记忆时为 None。
        semantic：ati.memory.semantic.SemanticMemory；没有时只按字面想起来。
        weights、wait_seconds：打分权重、最多等多久，每次用的时候再读（用户改了设置就用新的）。"""
        self.lore = lore or Lore()
        self.memory = memory
        self.self_model = self_model
        self.phone = phone
        self.lore_limit = lore_limit
        self.lore_chars = lore_chars
        self.semantic = semantic
        self._weights = weights
        self._wait_seconds = wait_seconds
        #: 别的部分每次要附上的内容（例如 P13「想了解的事」）
        self.extra = extra
        #: 话题 → 相似度（ati.memory.semantic.Similarities；算不了时为 None）
        self._found: OrderedDict[str, object] = OrderedDict()

    @property
    def semantic_ready(self) -> bool:
        return self.semantic is not None and self.semantic.available

    def prepare(self, texts: tuple[str, ...], history: list[Turn], done: Callable[[], None]) -> None:
        """开始一轮之前：把话题和每一条的相似度算好。done 一定会被调用一次（可能马上就调用）。"""
        topic = topic_from(texts, history)
        if not self.semantic_ready or not topic.strip() or topic in self._found:
            done()
            return
        finished = False

        def complete() -> None:
            nonlocal finished
            if not finished:
                finished = True
                done()

        def found(similarities) -> None:
            self._found[topic] = similarities
            self._found.move_to_end(topic)
            while len(self._found) > FOUND_CACHE:
                self._found.popitem(last=False)
            complete()

        wait = self._wait_seconds() if self._wait_seconds is not None else DEFAULT_WAIT_SECONDS
        self.semantic.lookup(topic, found)
        if finished:
            return
        if wait <= 0:
            complete()  # 不等：算好的结果留给以后
            return

        def too_slow() -> None:
            if not finished:
                log.info("话题的向量 %.1f 秒还没算好，这一次先只按字面想", wait)
                complete()

        QTimer.singleShot(int(wait * 1000), too_slow)

    def self_summary(self, current: Turn, history: list[Turn]) -> str:
        if self.self_model is None:
            return ""
        topic = topic_of(current, history)
        found = self._found.get(topic) if self.semantic_ready else None
        try:
            return self.self_model.summary(topic, found.growth if found is not None else None)
        except sqlite3.Error:
            log.exception("本轮读不到自我认识")
            return ""

    def __call__(self, current: Turn, history: list[Turn]) -> list[tuple[str, str]]:
        topic = topic_of(current, history)
        found = self._found.get(topic) if self.semantic_ready else None
        weights = self._weights() if self._weights is not None else None
        sections: list[tuple[str, str]] = []
        if self.memory is not None:
            sections += self.memory.context_sections(
                topic,
                history,
                semantic=found.memory if found is not None else None,
                weights=weights,
                diary_semantic=found.diary if found is not None else None,
            )
        recalled = self.lore.recall(
            topic,
            limit=self.lore_limit,
            max_chars=self.lore_chars,
            semantic=found.lore if found is not None else None,
            weights=weights,
        )
        if recalled:
            sections.append((LORE_TITLE, render_recalled(recalled)))
        if self.extra is not None:
            try:
                sections += self.extra()
            except Exception:  # noqa: BLE001 - 附加的内容读不出来也要能继续做决定
                log.exception("本轮附加内容读取失败")
        if self.phone is not None and self.phone.peer:
            sections += self.phone.context(topic[:300])
        return sections
