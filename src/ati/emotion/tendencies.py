"""情绪倾向（P16）：什么状态下附上 tendencies.md 的哪一段。

PLAN_V3：「情绪影响她想做什么：不规定她必须做什么，只把倾向告诉她……这些倾向写在内置提示词里，用户可以改。」
段里写什么由提示词决定（内置的 src/ati/builtin_prompts/tendencies.md，用户可以在数据文件夹 prompts/ 里覆盖）；
这里只决定哪一段在什么时候附上。
"""
from __future__ import annotations

import re
from collections.abc import Callable

from ati.emotion.model import EmotionState

#: 一直附上的那一段
ALWAYS = "平时"

#: 段名 → 什么时候附上。顺序就是附上的顺序。
CONDITIONS: dict[str, Callable[[EmotionState], bool]] = {
    ALWAYS: lambda state: True,
    "无聊": lambda state: state.boredom >= 50,
    "开心": lambda state: state.dim("happy") >= 50 or state.mood >= 25,
    "好奇": lambda state: state.dim("curious") >= 50,
    "难过": lambda state: state.dim("sad") >= 35 or state.mood <= -25,
    "生气": lambda state: state.dim("angry") >= 35,
    "困了": lambda state: state.energy <= 25,
}

#: 她自己说的心情词 → 哪一段（她刚说过自己开心，就算数还没到「开心」的门槛，也附上那一段）
WORD_SECTIONS: dict[str, str] = {
    "开心": "开心", "轻快": "开心", "兴奋": "开心",
    "好奇": "好奇",
    "无聊": "无聊",
    "低落": "难过", "委屈": "难过", "难过": "难过",
    "生气": "生气", "烦": "生气",
    "累": "困了",
}
#: 她说过的心情多久之内算数（秒）
SAID_SECONDS = 30 * 60

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def parse(text: str) -> dict[str, str]:
    """「## 段名」下面的字，按段名分开。注释（<!-- -->）和第一段之前的字不要。"""
    sections: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []
    for line in _COMMENT.sub("", text).splitlines():
        if line.startswith("## "):
            if current is not None:
                sections[current] = "\n".join(lines).strip()
            current, lines = line[3:].strip(), []
        elif current is not None:
            lines.append(line)
    if current is not None:
        sections[current] = "\n".join(lines).strip()
    return {name: body for name, body in sections.items() if body}


def select(state: EmotionState, sections: dict[str, str], said: str | None = None) -> list[tuple[str, str]]:
    """现在该附上的几段：(段名, 字)。认不出的段名不附。

    said：她最近自己说的心情词（SAID_SECONDS 之内）。数是程序算的，她自己说的也算：说了开心就附「开心」。"""
    from_word = WORD_SECTIONS.get(said or "")
    return [
        (name, sections[name]) for name, holds in CONDITIONS.items()
        if name in sections and (holds(state) or name == from_word)
    ]
