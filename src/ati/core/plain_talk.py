"""去 AI 腔（1.13.0）：有些模型（多是国产模型）说话有一股「AI 腔」，按模型开关。

重点检查重复句式、标点和刻意的对仗。

开着的时候两层：
1. 内置提示词「说话的样子」（builtin_prompts/plain_talk.md，用户可以在「提示词」页改）加进系统提示词。不写台词。
2. 程序检查她这一次要说的话（显示出来之前）：冒号、破折号、「不是…是…」、括号里的动作、排比、对仗、
   书面词和客服腔、AI 爱说的口头禅（2026-12-18）、播报自己在干什么、说得太长。分数到了门槛，就把查出来的毛病告诉她，让她自己重说一次
   （最多多一次调用），两次里取毛病少的那次。不替她改写内容。
   可选：把破折号机械地换成逗号（默认关）。

这里只有纯函数，不依赖 Qt。
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

#: 默认开着的服务（models.toml 里的名字）和模型名里的关键词。用户可以按模型改。
DOMESTIC_PROVIDERS = frozenset({"deepseek", "zhipu", "kimi", "siliconflow", "qwen", "dashscope", "doubao", "volcengine",
                                "minimax", "baichuan", "moonshot", "stepfun", "hunyuan"})
DOMESTIC_MODEL_WORDS = ("deepseek", "glm", "qwen", "kimi", "moonshot", "doubao", "minimax", "abab", "baichuan", "yi-",
                        "step-", "hunyuan", "ernie", "spark", "internlm")


def is_domestic(provider: str, model: str) -> bool:
    """这个模型默认要不要开（国产模型默认开）。"""
    name = (model or "").lower()
    return provider.lower() in DOMESTIC_PROVIDERS or any(word in name for word in DOMESTIC_MODEL_WORDS)


def model_key(provider: str, model: str) -> str:
    return f"{provider}/{model}" if model else provider


@dataclass(frozen=True)
class Finding:
    #: 给她看的说明（写哪里不像真人说话，不写该怎么说）
    text: str
    score: float


#: 书面、文艺、「AI 味」的词：说一次算一点
WRITTEN_WORDS = (
    "仿佛", "宛如", "宛若", "恍若", "似乎在", "某种", "本质上", "底色", "落地", "兜底", "托住", "赋能", "闭环", "维度",
    "层面", "此刻", "这一刻", "那一刻", "空气中", "心底", "灵魂", "星辰", "温柔地", "轻轻地", "静静地", "缓缓", "悄然",
    "嘴角", "眼底", "指尖", "微微一笑", "勾起", "轻笑", "叹了口气", "沉默片刻", "顿了顿", "目光", "氛围感", "仪式感",
    "说白了", "说到底", "归根结底", "某种意义上", "不得不说", "值得一提", "换句话说", "总的来说", "简单来说", "事实上",
)
#: 客服腔
SERVICE_PHRASES = (
    "有什么需要", "随时告诉我", "随时找我", "随时叫我", "希望对你有帮助", "希望能帮到你", "我在这里", "我一直都在", "请问", "您",
    "为你服务", "如果你需要", "如果你愿意的话", "不客气", "很高兴为你", "有任何问题", "我理解你的感受", "你的感受很正常",
)
#: AI 聊天时爱说的口头禅（1.35.3）：只靠提示词挡不住，DeepSeek 照样一开口就说。每种 3 分（门槛默认 3 分，说一个就让她重说）。正常说法（我认识、承认了、到头来、撞到头……）不算
_PET_PHRASES = (
    re.compile(r"我不?认(?![识为得真出可定准错同知输领购养字])"),
    re.compile(r"(?<![承确否公辨招默体指追误相])认了(?!认)"),
    re.compile(r"(?:稳稳)?接住|我不?接(?=[。！，,!？?~～…\s]|$)"),
    re.compile(r"那一下"),
    re.compile(r"(?<![撞碰磕摸打砸敲拍])到头(?!来|发|顶|上|皮)"),
)
_NOT_BUT = re.compile(r"不是[^，。！？!?\n]{1,20}[，,、]?\s*(?:而)?是|这不叫[^。！？\n]{1,15}这叫|与其说[^。！？\n]{1,20}不如说")
#: 圆括号、星号里写动作神态。方括号和【】多是标注，不算
_BRACKET = re.compile(r"[（(][^（()）\n]{1,30}[）)]|\*[^*\n]{1,30}\*")
_COLON = re.compile(r"：|(?<!\d):(?!\d)")
_DASH = re.compile(r"——|—|--")
_NARRATION = re.compile(
    r"(我|正在|偷偷|悄悄)(把|将)?(窗口|字号|字体|字|颜色|透明度)(调|放|缩|挪|移|变|拉|改)"
    r"|正在(打字|输入|思考|酝酿)|窗口(微微|轻轻|悄悄)"
)
_GOLDEN = re.compile(r"才是[^，。！？\n]{1,12}[。！]?$|就是最好的[^，。！？\n]{0,8}[。！]?$")
_CLAUSE = re.compile(r"[，,。！？!?；;\n]+")


def _clauses(text: str) -> list[str]:
    return [part.strip() for part in _CLAUSE.split(text) if part.strip()]


def _parallel(clauses: list[str]) -> bool:
    """排比：连着三句以上开头两个字一样，或者结尾两个字一样。"""
    for i in range(len(clauses) - 2):
        a, b, c = clauses[i:i + 3]
        if min(len(a), len(b), len(c)) < 3:
            continue
        if a[:2] == b[:2] == c[:2] or a[-2:] == b[-2:] == c[-2:]:
            return True
    return False


def _couplet(clauses: list[str]) -> bool:
    """对仗：挨着的两句一样长（五个字以上），而且开头或结尾的字一样，或者有一半以上的位置字一样。"""
    for a, b in zip(clauses, clauses[1:]):
        if len(a) != len(b) or len(a) < 5:
            continue
        same = sum(1 for x, y in zip(a, b) if x == y)
        if a[0] == b[0] or a[-1] == b[-1] or same * 2 >= len(a):
            return True
    return False


def check(texts: list[str], user_text: str = "", extra_words: tuple[str, ...] | list[str] = ()) -> list[Finding]:
    """她这一次要说的几段话里，像 AI 腔的地方。没有就是空的。extra_words：用户在「模型配置」页加的、也要查的说法。"""
    texts = [text for text in texts if text and text.strip()]
    if not texts:
        return []
    found: list[Finding] = []
    joined = "\n".join(texts)
    colons = len(_COLON.findall(joined))
    if colons:
        found.append(Finding(f"用了 {colons} 个冒号（发消息的人很少用冒号引出下文）", 1.0 * colons))
    dashes = len(_DASH.findall(joined))
    if dashes:
        found.append(Finding(f"用了 {dashes} 处破折号", 1.5 * dashes))
    not_but = _NOT_BUT.findall(joined)
    if not_but:
        found.append(Finding(f"用了 {len(not_but)} 次「不是……是……」「这不叫……这叫……」这类句式", 2.0 * len(not_but)))
    brackets = _BRACKET.findall(joined)
    if brackets:
        found.append(Finding(f"有 {len(brackets)} 处括号或星号里写动作、神态（像小说或剧本，不像发消息）", 1.5 * len(brackets)))
    narration = _NARRATION.findall(joined)
    if narration:
        found.append(Finding("在话里播报自己在干什么、窗口怎么了（做了就是做了，不用说出来）", 1.5 * len(narration)))
    written = [word for word in WRITTEN_WORDS if word in joined]
    if written:
        found.append(Finding("用了书面、文艺的词：" + "、".join(f"「{w}」" for w in written[:6]), 1.0 * len(written)))
    service = [phrase for phrase in SERVICE_PHRASES if phrase in joined]
    if service:
        found.append(Finding("有客服腔：" + "、".join(f"「{p}」" for p in service[:4]), 2.0 * len(service)))
    pet: list[str] = []
    for pattern in _PET_PHRASES:
        pet += [m.group(0) for m in pattern.finditer(joined) if m.group(0) not in pet][:1]
    pet += [word for word in extra_words if word and word in joined and word not in pet]
    if pet:
        found.append(Finding("用了 AI 聊天时爱说的口头禅：" + "、".join(f"「{w}」" for w in pet[:6]), 3.0 * len(pet)))
    shaped = 0
    for text in texts:
        clauses = _clauses(text)
        if _parallel(clauses):
            found.append(Finding("有一串排比（连着几句同样的开头或结尾）", 2.0))
            shaped += 1
        if _couplet(clauses):
            found.append(Finding("有对仗、工整的句子（两句一样长、一样的结构）", 1.5))
            shaped += 1
        if _GOLDEN.search(text.strip()):
            found.append(Finding("用一句总结、升华的「金句」收尾", 1.5))
    length = sum(len(text) for text in texts)
    limit = max(120, 4 * len(user_text.strip()))
    if length > limit:
        found.append(Finding(f"一次说了 {length} 个字，比对方说的长很多（解释过头了）", 1.0 if length <= 2 * limit else 2.0))
    return found


def score_of(findings: list[Finding]) -> float:
    return round(sum(item.score for item in findings), 2)


def fix_punctuation(text: str) -> str:
    """机械地改标点（可选，默认关）：破折号换成逗号，不动别的字。"""
    fixed = re.sub(r"\s*(——|—|--)\s*", "，", text)
    fixed = re.sub(r"，([，。！？!?])", r"\1", fixed)
    return re.sub(r"^，", "", fixed)


REDO_TEXT = """（程序说明）你刚才这次回复还没有显示出来。程序看到里面有这些不像真人发消息的地方：
{findings}
意思和要做的事不用变，换成你平时随手打字的说法，按动作协议重新输出一次完整的 JSON。"""


#: 会在窗口里显示文字的动作
_SPOKEN = ("type_text", "append_text", "shout", "talk_to")


def spoken_texts(actions: list[Any]) -> list[str]:
    """一次决定里她要说的话。"""
    texts = []
    for item in actions:
        if isinstance(item, dict) and item.get("action") in _SPOKEN:
            text = (item.get("params") or {}).get("text")
            if isinstance(text, str):
                texts.append(text)
    return texts


class PlainTalkGuard:
    """Agent 用：这一次的话要不要让她重说、显示之前要不要改标点。

    settings 返回 PlainTalkSection；active 返回对话现在用的模型开没开（按模型开关）。"""

    def __init__(self, settings: Callable[[], Any], active: Callable[[], bool]) -> None:
        self._settings = settings
        self._active = active

    def active(self) -> bool:
        try:
            return bool(self._active())
        except Exception:  # noqa: BLE001 - 判断不了就当没开，不影响说话
            return False

    def review(self, actions: list[Any], user_text: str = "") -> tuple[float, list[Finding]] | None:
        """没开时为 None；开着时返回 (分数, 查出来的毛病)。"""
        if not self.active():
            return None
        words = tuple(getattr(self._settings(), "words", ()) or ())
        findings = check(spoken_texts(actions), user_text, words)
        return score_of(findings), findings

    def needs_redo(self, score: float) -> bool:
        settings = self._settings()
        return settings.redo and score >= settings.threshold

    def polish(self, actions: list[Any]) -> list[Any]:
        """开了「改标点」时，把要说的话里的破折号换成逗号。"""
        if not self.active() or not self._settings().fix_punctuation:
            return actions
        polished = []
        for item in actions:
            if isinstance(item, dict) and item.get("action") in _SPOKEN and isinstance((item.get("params") or {}).get("text"), str):
                params = dict(item["params"])
                params["text"] = fix_punctuation(params["text"])
                item = {**item, "params": params}
            polished.append(item)
        return polished
