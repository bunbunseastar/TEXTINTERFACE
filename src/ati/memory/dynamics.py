"""记忆强度（P10）：像人一样遗忘和巩固。

    强度 R = exp(-Δt / S)

- Δt：距离上一次「巩固」过了多少天。巩固 = 被想起来（附在事件前面、用 recall 查到）、被再次提起（整理时又出现了一次）。
- S：稳定度（天）。新记忆的 S 由重要程度和情绪强度决定：重要程度每高一级翻一倍，情绪越强越大。
- 每次巩固：S ← S × (1 + k × (1 − R))。刚想起过又想起，几乎不变；快忘了的时候再想起，涨得最多（间隔重复）。
  被再次提起的 k 比只是想起来的大。
- R 低于设定值（[memory] blur_below，默认 0.3）时变「模糊」：想起来只有大意（gist），原文还在库里。
  模糊之后光是想起来不会变回清楚（细节已经忘了）；要再次被提起、或者用户在「设置」里改过，才重新清楚。

这里只有计算，没有数据库，也没有 Qt。
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

DAY = 86400.0
#: 重要程度 3、没有情绪的新记忆的稳定度（天）
BASE_STABILITY_DAYS = 7.0
#: 情绪强度 1 时稳定度乘以 (1 + 这个数)
EMOTION_BOOST = 1.0
#: 被想起来时的 k
RECALL_GAIN = 1.0
#: 被联想带出来时的 k（不是直接想起的，巩固得弱一些）
ASSOCIATE_GAIN = 0.5
#: 被再次提起时的 k
MENTION_GAIN = 2.0
MIN_STABILITY_DAYS = 0.5
MAX_STABILITY_DAYS = 3650.0
DEFAULT_BLUR_BELOW = 0.3

#: 情绪：程序里的写法 → 中文
EMOTIONS: dict[str, str] = {
    "joy": "高兴",
    "warmth": "温暖",
    "calm": "平静",
    "surprise": "惊讶",
    "sadness": "难过",
    "anger": "生气",
    "fear": "害怕",
    "disgust": "反感",
}

#: 模型常写的近义说法（英文或中文）→ 程序的写法。真实运行里模型会写「紧张」「nervous」这样的词
EMOTION_SYNONYMS: dict[str, str] = {
    **dict.fromkeys(("happy", "happiness", "excited", "excitement", "开心", "快乐", "兴奋", "喜悦"), "joy"),
    **dict.fromkeys(("love", "affection", "gratitude", "touched", "感动", "温馨", "感激"), "warmth"),
    **dict.fromkeys(("peaceful", "relaxed", "relief", "放松", "安心"), "calm"),
    **dict.fromkeys(("surprised", "惊喜", "意外"), "surprise"),
    **dict.fromkeys(("sad", "sorrow", "grief", "伤心", "失落", "委屈"), "sadness"),
    **dict.fromkeys(("angry", "annoyed", "frustration", "愤怒", "恼火", "烦躁"), "anger"),
    **dict.fromkeys((
        "afraid", "scared", "nervous", "anxious", "anxiety", "worry", "worried", "tension",
        "紧张", "焦虑", "担心", "怕", "恐惧",
    ), "fear"),
    **dict.fromkeys(("disgusted", "厌恶", "讨厌"), "disgust"),
}


def normalize_emotion(value: Any) -> str:
    """模型写的情绪：认识的（英文或中文）换成程序的写法，不认识的当作没有。"""
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    if text in EMOTIONS:
        return text
    for key, name in EMOTIONS.items():
        if text == name:
            return key
    return EMOTION_SYNONYMS.get(text, "")


def clamp_intensity(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(number):
        return 0.0
    return min(1.0, max(0.0, number))


def initial_stability(importance: int, emotion_intensity: float = 0.0) -> float:
    """新记忆的稳定度（天）：重要程度 1–5 → 1.75、3.5、7、14、28 天；情绪越强越久。"""
    level = min(5, max(1, int(importance)))
    days = BASE_STABILITY_DAYS * 2.0 ** (level - 3) * (1.0 + EMOTION_BOOST * clamp_intensity(emotion_intensity))
    return min(MAX_STABILITY_DAYS, max(MIN_STABILITY_DAYS, days))


def stability_of(row: Mapping[str, Any]) -> float:
    """一条记忆现在的稳定度（天）。旧记忆（升级前的）还没有存稳定度，按重要程度和情绪算。"""
    stored = row.get("stability") or 0.0
    if stored > 0:
        return float(stored)
    return initial_stability(row.get("importance", 3), row.get("emotion_intensity") or 0.0)


def reinforced_time(row: Mapping[str, Any]) -> float:
    """强度从什么时候开始往下掉：上一次巩固的时间。"""
    for key in ("reinforced_at", "last_accessed_at", "created_at"):
        value = row.get(key)
        if value:
            return float(value)
    return 0.0


def retention(row: Mapping[str, Any], now: float) -> float:
    """这条记忆现在的强度（0 到 1）。"""
    days = max(0.0, now - reinforced_time(row)) / DAY
    return math.exp(-days / stability_of(row))


def reinforced_stability(stability: float, strength: float, gain: float) -> float:
    """巩固一次之后的稳定度。"""
    grown = stability * (1.0 + gain * (1.0 - min(1.0, max(0.0, strength))))
    return min(MAX_STABILITY_DAYS, max(MIN_STABILITY_DAYS, grown))


def is_blurred(row: Mapping[str, Any]) -> bool:
    return bool(row.get("blurred_at"))


def describe_strength(strength: float, blurred: bool) -> str:
    """给「设置」→「记忆」页看的。"""
    if blurred:
        return f"模糊（{strength:.2f}）"
    return f"{strength:.2f}"
