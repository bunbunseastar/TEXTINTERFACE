"""想起来的时候怎么打分：意思相近（向量）、字面相同（共有的字词）、重要程度、可信度、新近、记忆强度、情绪强度。

    分数 = 意思 × 意思的权重 + 字面 × 字面的权重 + 重要 × … + 可信 × … + 新近 × … + 强度 × … + 情绪 × …

- 记忆强度见 ati.memory.dynamics：常想起的、常提起的强，很久没碰的弱。情绪强的事更容易想起来。

- 意思：两段文字向量的余弦相似度。向量模型给毫不相干的两句话也会算出不小的数，
  所以低于「下限」的当作 0，「下限」到「上限」之间按比例算成 0 到 1。下限和上限按实际模型的分布定（可以用 tools/memory_eval.py 量）。
- 没有配向量模型、或者这一条还没算出向量时，意思那一份的权重并给字面（等于以前只按字面找的做法）。
- 权重放在 config/app.toml 的 [memory] 里，有默认值。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RecallWeights:
    semantic: float = 0.45
    literal: float = 0.2
    importance: float = 0.15
    confidence: float = 0.1
    recency: float = 0.1
    #: 记忆强度（P10）
    strength: float = 0.1
    #: 情绪强度（P10）
    emotion: float = 0.05
    #: 余弦相似度低于这个当作不相关，高于 ceiling 当作完全相关
    floor: float = 0.5
    ceiling: float = 0.8


#: 没有向量时的打分（前五项和 P5 起一直用的一样，P10 加上强度和情绪）
LITERAL_ONLY = RecallWeights(semantic=0.0, literal=0.55, importance=0.2, confidence=0.15, recency=0.1)


def semantic_strength(cosine: float | None, weights: RecallWeights) -> float:
    """余弦相似度换算成 0 到 1 的「意思相近」。"""
    if cosine is None:
        return 0.0
    span = max(1e-6, weights.ceiling - weights.floor)
    return min(1.0, max(0.0, (cosine - weights.floor) / span))


def relevance(literal: float, cosine: float | None, weights: RecallWeights) -> float:
    """和话题有多相关（0 到 意思权重 + 字面权重）。这一条没有向量时，意思那一份并给字面。"""
    if cosine is None:
        return (weights.semantic + weights.literal) * literal
    return weights.semantic * semantic_strength(cosine, weights) + weights.literal * literal


def describe_reason(literal: float, cosine: float | None) -> str:
    """日志里写「为什么想起这一条」。"""
    parts = []
    if cosine is not None:
        parts.append(f"意思 {cosine:.2f}")
    if literal:
        parts.append(f"字面 {literal:.2f}")
    return "、".join(parts) or "重要"
