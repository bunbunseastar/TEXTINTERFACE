"""文字相似度：用于记忆去重和检索时的相关性。

中文没有空格分词，所以用「相邻两个字」（二元组）来比较：两段话共有的二元组越多，越相似。
英文和数字按单词处理。不需要分词库，也不需要向量模型（路线图第一版不要求）。
"""
from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"[a-z0-9]+")

#: 聊天里到处都是、不说明话题的词，不参与比较
STOP_UNITS = frozenset(
    """怎么 么样 什么 今天 明天 昨天 你在 在干 干嘛 我们 你们 她们 一下 这个 那个 这样 那样 是不 不是 没有
    可以 知道 觉得 现在 时候 一个 一点 有点 还是 就是 但是 因为 所以 如果 然后 已经 自己 真的 好像 感觉
    你的 我的 她的 了吗 的事 是什 么呢 吗你 你还 我还 还有 有没 没事 一直 东西 喜欢 起来 出来 一起""".split()
)


def topic_units(text: str) -> set[str]:
    """用来比较话题的字词：去掉聊天里到处都是的那些。"""
    return {unit for unit in grams(text) if unit not in STOP_UNITS}


def normalize(text: str) -> str:
    """去掉空白和标点，统一大小写和全角半角。"""
    text = unicodedata.normalize("NFKC", text).lower()
    return "".join(ch for ch in text if ch.isalnum())


def grams(text: str) -> set[str]:
    """一段文字的比较单位：汉字等的相邻二元组，加上英文单词和数字。"""
    text = unicodedata.normalize("NFKC", text).lower()
    words = set(_WORD.findall(text))
    other = "".join(ch if ch.isalnum() and not ch.isascii() else " " for ch in text)
    units: set[str] = set(words)
    for chunk in other.split():
        if len(chunk) == 1:
            units.add(chunk)
        units.update(chunk[i : i + 2] for i in range(len(chunk) - 1))
    return units


def similarity(a: str, b: str) -> float:
    """0 到 1：两段话有多像（Dice 系数）。"""
    if normalize(a) == normalize(b):
        return 1.0
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return 2 * len(ga & gb) / (len(ga) + len(gb))


def coverage(query_grams: set[str], text: str) -> float:
    """0 到 1：text 里有多大比例的内容和查询相关。"""
    units = grams(text)
    if not units or not query_grams:
        return 0.0
    return len(units & query_grams) / len(units)
