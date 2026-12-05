"""搜索词和网址的隐私检查：发出去之前看看里面有没有用户的个人信息，有就不发。

检查两样：
- 用户自己加的词：名字、小名、地址、单位、学校……（在「设置」→「上网」里填，保存在数据文件夹里，不进版本库）。
  人设里用户的称呼（例如「阿青」）是对她说的称呼，不是真名，不算在里面；
- 规则：手机号、座机号、邮箱、身份证号、银行卡号这类一看就是个人信息的格式。

网址（读网页时）另有一套更宽的检查（find_private_in_url）：网址里常有很长的数字编号（文章、帖子、商品的 id），
按搜索词的规则查会把它们当成银行卡号、电话号码拦下。所以网址里：
- 用户加的词、邮箱：照查；
- 身份证号：要日期和校验位都对才算；
- 手机号：只查网址参数里单独的一个值（例如 ?tel=13812345678），路径里的数字编号不查；
- 银行卡号、座机号：不查（和编号分不开）。

检查不出来的（例如没有加进名单的真名）照样会发出去，所以「设置」→「上网记录」里能看到每一次发了什么。
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from urllib.parse import parse_qsl, unquote, urlsplit

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("邮箱地址", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("身份证号", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("银行卡号", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    ("手机号", re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}(?!\d)")),
    ("电话号码", re.compile(r"(?<!\d)0\d{2,3}[- ]?\d{7,8}(?!\d)")),
)

#: 个人信息名单里的词最短几个字（一个字太容易误伤）
MIN_WORD_LENGTH = 2


def clean_words(words: Iterable[str]) -> tuple[str, ...]:
    """整理用户填的词：去掉空白、太短的和重复的。"""
    seen: list[str] = []
    for word in words:
        word = (word or "").strip()
        if len(word) >= MIN_WORD_LENGTH and word.casefold() not in (item.casefold() for item in seen):
            seen.append(word)
    return tuple(seen)


def find_private(text: str, words: Iterable[str] = ()) -> str | None:
    """text 里有个人信息时返回是哪一种（给她和用户看的说明，不重复那段信息本身）；没有时返回 None。"""
    text = text or ""
    folded = text.casefold()
    for word in clean_words(words):
        if word.casefold() in folded:
            return "用户设定的个人信息"
    compact = re.sub(r"(?<=\d)[ -](?=\d)", "", text)
    for label, pattern in _RULES:
        if pattern.search(text) or pattern.search(compact):
            return label
    return None


_EMAIL = _RULES[0][1]
_ID_CARD = re.compile(r"(?<![0-9A-Za-z])(\d{17}[\dXx])(?![0-9A-Za-z])")
#: 这些参数名的值是编号（文章、帖子、页码……），不当成电话
_ID_KEY = re.compile(r"(?i)(?:[a-z]*_?id|ids|p|page|post|article|item|no|num|sn|v|tid|fid|cid)")
_PHONE_VALUE = re.compile(r"(?:\+?86)?1[3-9]\d{9}")
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"


def valid_id_card(number: str) -> bool:
    """18 位身份证号：出生日期是真的日期，校验位也对。随便一串数字的编号几乎不会同时满足。"""
    if len(number) != 18 or not number[:17].isdigit():
        return False
    try:
        born = dt.date(int(number[6:10]), int(number[10:12]), int(number[12:14]))
    except ValueError:
        return False
    if not 1900 <= born.year <= dt.date.today().year:
        return False
    total = sum(int(digit) * weight for digit, weight in zip(number[:17], _ID_WEIGHTS))
    return _ID_CHECK[total % 11] == number[17].upper()


def find_private_in_url(url: str, words: Iterable[str] = ()) -> str | None:
    """网址里有个人信息时返回是哪一种；没有时返回 None。比 find_private 宽：网址里的数字编号不当成卡号、电话。"""
    url = url or ""
    decoded = unquote(url)
    folded = decoded.casefold()
    for word in clean_words(words):
        if word.casefold() in folded:
            return "用户设定的个人信息"
    if _EMAIL.search(decoded):
        return "邮箱地址"
    if any(valid_id_card(match.group(1)) for match in _ID_CARD.finditer(decoded)):
        return "身份证号"
    parts = urlsplit(url)
    values = [value for key, value in parse_qsl(parts.query, keep_blank_values=False) if not _ID_KEY.fullmatch(key)]
    values.append(unquote(parts.fragment))
    for value in values:
        compact = re.sub(r"[ \-()]", "", value.strip())
        if _PHONE_VALUE.fullmatch(compact):
            return "手机号"
    return None
