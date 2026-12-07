"""情绪倾向（P16）：什么状态下附上 tendencies.md 的哪一段。

PLAN_V3：「情绪影响她想做什么：不规定她必须做什么，只把倾向告诉她……这些倾向写在内置提示词里，用户可以改。」
段里写什么由提示词决定（内置的 src/ati/builtin_prompts/tendencies.md，用户可以在数据文件夹 prompts/ 里覆盖）；
这里只决定哪一段在什么时候附上。
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from ati.emotion.model import EmotionState

#: 一直附上的那一段
ALWAYS = "平时"

#: 段名 → 什么时候附上。顺序就是附上的顺序。
CONDITIONS: dict[str, Callable[[EmotionState], bool]] = {
    ALWAYS: lambda state: True,
    "无聊": lambda state: state.boredom >= 50,
    "开心": lambda state: state.dim("happy") >= 50 or state.mood >= 25,
    "很开心": lambda state: state.dim("happy") >= 75 or state.mood >= 50,
    "好奇": lambda state: state.dim("curious") >= 50,
    "难过": lambda state: state.dim("sad") >= 35 or state.mood <= -25,
    "很难过": lambda state: state.dim("sad") >= 60 or state.mood <= -45,
    "生气": lambda state: state.dim("angry") >= 35,
    "很生气": lambda state: state.dim("angry") >= 60,
    "被冷落": lambda state: state.dim("lonely") >= 40,
    "担心": lambda state: state.dim("worry") >= 45,
    "吃醋": lambda state: state.dim("sour") >= 25,
    "困了": lambda state: state.energy <= 25 or state.dim("drowsy") >= 75,
    # 下面几段不看数，由程序按发生的事附上（select 的 extra）：程序关了很久才打开、刚睡醒、没睡够被弄醒
    "好久不见": lambda state: False,
    "刚睡醒": lambda state: False,
    "被吵醒": lambda state: False,
}
#: 「很难过」附上了，就不再附「难过」（1.15.0）
STRONGER: dict[str, str] = {"开心": "很开心", "难过": "很难过", "生气": "很生气"}

#: 她自己说的心情词 → 哪一段（她刚说过自己开心，就算数还没到「开心」的门槛，也附上那一段）
WORD_SECTIONS: dict[str, str] = {
    "开心": "开心", "轻快": "开心", "兴奋": "开心",
    "好奇": "好奇",
    "无聊": "无聊",
    "低落": "难过", "委屈": "难过", "难过": "难过",
    "生气": "生气", "烦": "生气",
    "累": "困了", "困": "困了",
    "孤单": "被冷落", "想念": "被冷落",
    "担心": "担心", "不安": "担心",
    "吃醋": "吃醋",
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


def select(
    state: EmotionState, sections: dict[str, str], said: str | None = None, extra: Iterable[str] = ()
) -> list[tuple[str, str]]:
    """现在该附上的几段：(段名, 字)。认不出的段名不附。

    said：她最近自己说的心情词（SAID_SECONDS 之内）。数是程序算的，她自己说的也算：说了开心就附「开心」。
    extra：程序按发生的事另外要附的段名（好久不见、刚睡醒、被吵醒）。"""
    wanted = {WORD_SECTIONS.get(said or ""), *extra}
    names = [name for name, holds in CONDITIONS.items() if name in sections and (holds(state) or name in wanted)]
    return [(name, sections[name]) for name in names if STRONGER.get(name) not in names]
