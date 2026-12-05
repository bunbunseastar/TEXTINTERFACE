"""资料库（characters/<角色>/lore.md）：按当前的话题想起其中相关的几条。

资料库由用户维护，是正式设定的一部分，只读。它比其他设定文件长得多，
所以不像其他角色资料那样每次全文放进请求，而是每次只挑和当前话题相关的几条，
放在「你想起来的事」里。

格式：

    ## 我和某某            ← 一块的标题
    - 一条                 ← 每条单独拿出来也看得懂

相关程度用文字重合度来算（和记忆检索同一套方法，见 ati.memory.text）。
标题是「我和某某」的那一块，话题里提到这个名字时，这一块的条目优先。
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from ati.memory.retrieval import RecallWeights, relevance
from ati.memory.text import STOP_UNITS, grams

#: 「我和某某」形式的标题
_PERSON_SECTION = re.compile(r"^我和(.+)$")
#: 相关程度（共有字词的分数之和）低于「只出现在一条里的词」分数的这个倍数，就不算想起
MIN_SCORE_RATIO = 0.6
#: 标题里的人被提到时加的分（同样按「只出现在一条里的词」的分数算）
PERSON_BONUS_RATIO = 0.35


@dataclass(frozen=True)
class LoreEntry:
    section: str
    text: str


def parse_lore(text: str | None) -> tuple[LoreEntry, ...]:
    """把 lore.md 拆成一条一条。标题之前的说明文字不算条目。"""
    if not text:
        return ()
    entries: list[LoreEntry] = []
    section = ""
    current: list[str] | None = None

    def flush() -> None:
        if current:
            content = " ".join(part.strip() for part in current).strip()
            if content and section:
                entries.append(LoreEntry(section, content))

    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            flush()
            current = None
            section = line[3:].strip()
        elif line.startswith("- ") and section:
            flush()
            current = [line[2:]]
        elif current is not None and line.strip():
            # 一条写成了好几行
            current.append(line)
        else:
            flush()
            current = None
    flush()
    return tuple(entries)


class Lore:
    def __init__(self, entries: tuple[LoreEntry, ...] = ()) -> None:
        self.entries = entries
        self._grams = [grams(entry.text) for entry in entries]
        # 每个字词在多少条里出现过：越少见，越能说明话题（「火锅」比「今天」「怎么」更说明问题）
        frequency: Counter[str] = Counter()
        for units in self._grams:
            frequency.update(units)
        total = len(entries) + 1
        self._weight = {unit: math.log(total / (count + 1)) + 0.1 for unit, count in frequency.items()}
        #: 只出现在一条里的词的分数
        self._rare = math.log(total / 2) + 0.1

    def __len__(self) -> int:
        return len(self.entries)

    def relevance(self, topic: str) -> list[tuple[float, int]]:
        """每条和话题的相关程度（只列出有关的），从高到低。"""
        topic_units = {unit for unit in grams(topic) if unit in self._weight and unit not in STOP_UNITS}
        lowered = topic.lower()
        scored = []
        for index, entry in enumerate(self.entries):
            shared = topic_units & self._grams[index]
            score = sum(self._weight[unit] for unit in shared)
            person = _PERSON_SECTION.match(entry.section)
            if person and person.group(1).strip().lower() in lowered:
                score += PERSON_BONUS_RATIO * self._rare
            if score >= MIN_SCORE_RATIO * self._rare:
                scored.append((score, index))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored

    def ranked(
        self, topic: str, semantic: Mapping[str, float] | None, weights: RecallWeights | None = None
    ) -> list[tuple[float, int]]:
        """按字面和意思一起排：semantic 是每条（按 lore_key）和话题的余弦相似度，没有的条目只按字面。"""
        weights = weights or RecallWeights()
        literal = dict((index, score) for score, index in self.relevance(topic))
        scored = []
        for index, entry in enumerate(self.entries):
            words = min(1.0, literal[index] / (2 * self._rare)) if index in literal else 0.0
            score = relevance(words, semantic.get(lore_key(entry)), weights)
            if score > 0:
                scored.append((score, index))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored

    def recall(
        self,
        topic: str,
        *,
        limit: int = 6,
        max_chars: int = 1200,
        semantic: Mapping[str, float] | None = None,
        weights: RecallWeights | None = None,
    ) -> list[LoreEntry]:
        """和 topic 最相关的几条，总长度不超过 max_chars。没有相关的就返回空列表。
        semantic 为 None 时（没有配向量模型）只按字面。"""
        if not topic.strip() or not self.entries:
            return []
        chosen: list[int] = []
        used = 0
        ranked = self.relevance(topic) if semantic is None else self.ranked(topic, semantic, weights)
        for _score, index in ranked:
            if len(chosen) >= limit:
                break
            size = len(self.entries[index].text)
            if used + size > max_chars:
                continue
            chosen.append(index)
            used += size
        # 按资料库里原来的顺序给出，读起来更连贯
        return [self.entries[index] for index in sorted(chosen)]


def lore_key(entry: LoreEntry) -> str:
    """一条资料的「身份」：标题和内容的摘要值。改了文字就是新的一条（要重新算向量）。"""
    return hashlib.sha1(f"{entry.section}\n{entry.text}".encode("utf-8")).hexdigest()[:20]


def lore_text(entry: LoreEntry) -> str:
    """算向量时送出去的文字：带上标题，意思更完整。"""
    return f"{entry.section}：{entry.text}"


def render_recalled(entries: list[LoreEntry]) -> str:
    return "\n".join(f"- {entry.text}" for entry in entries)
