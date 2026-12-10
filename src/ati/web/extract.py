"""从网页 HTML 里取出正文：去掉脚本、样式、菜单、页眉页脚、表单和隐藏的内容，保留标题和段落。

只用标准库 html.parser。效果不求完美：取出的文字之后还要交给「网页摘录」那一步，
由一个没有任何动作可用的模型挑出和她的目的有关的部分。

页面里有 <article> 或 <main> 并且里面的字够多时，只用这一部分（通常就是正文）。

取出的字太少时（1.20.2，用户说「后台抓网页的时候全是空白」）：
- 先不按 class/id 猜「菜单、分享、广告」再取一遍：有的网站把整篇正文包在一个名字里带 share 之类字样的元素里；
- 还是太少，就附上网页自己带的简介（<meta name="description"> 这一类，论文网站大多有摘要）。
另外 looks_like_challenge() 认出「先验证你是不是真人」的页面：程序不去绕过这些验证，只如实说读不了。
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

#: 这些标签里的东西整段不要
_SKIP_TAGS = frozenset({
    "script", "style", "noscript", "template", "svg", "math", "iframe", "object", "embed", "canvas",
    "nav", "header", "footer", "aside", "form", "button", "select", "option", "textarea", "label",
    "dialog", "menu", "head",
})
#: 没有结束标签的元素
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr",
})
#: 这些标签前后换行
_BLOCK_TAGS = frozenset({
    "p", "div", "section", "article", "main", "br", "hr", "li", "ul", "ol", "dl", "dt", "dd", "table", "tr",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "figure", "figcaption", "td", "th", "caption",
    "address", "details", "summary",
})
_SKIP_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary", "search", "menu", "menubar", "dialog"})
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)
_NOISE_CLASS = re.compile(
    r"(^|[\s_-])(nav|navbar|menu|sidebar|footer|header|breadcrumb|cookie|advert|ads?|share|social|comment|popup|modal)"
    r"([\s_-]|$)",
    re.IGNORECASE,
)
#: <article>/<main> 里至少有这么多字才只用这一部分
MIN_MAIN_CHARS = 200
#: 网页自己带的简介：按这个顺序找第一个有的
_DESCRIPTION_KEYS = (
    "citation_abstract", "dc.description", "description", "og:description", "twitter:description",
)
#: 人机验证页面的标题（小写，去掉首尾空白）
_CHALLENGE_TITLES = frozenset({
    "client challenge", "just a moment...", "just a moment…", "attention required! | cloudflare",
    "verifying you are human", "please wait...", "ddos-guard", "access denied", "are you a robot?",
    "安全验证", "人机验证", "请稍候…", "请稍候...",
})
#: 人机验证页面正文里常见的话（小写）
_CHALLENGE_PHRASES = (
    "enable javascript and cookies to continue", "checking your browser", "verify you are human",
    "verifying you are human", "a required part of this site couldn", "please complete the security check",
    "cf-browser-verification", "challenge-platform",
)


class _TextParser(HTMLParser):
    def __init__(self, *, guess_noise: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        #: 按 class/id 里的字样猜「菜单、分享、广告……」并跳过
        self.guess_noise = guess_noise
        #: 网页自己带的简介（<meta> 里的），键是 name/property 的小写
        self.descriptions: dict[str, str] = {}
        self.title = ""
        self._in_title = False
        #: 打开着的元素：(标签名, 是否被跳过, 是不是 article/main)
        self._stack: list[tuple[str, bool, bool]] = []
        self._skip_depth = 0
        self._main_depth = 0
        self.parts: list[str] = []
        self.main_parts: list[str] = []

    def _skipped(self, tag: str, attrs: dict[str, str | None]) -> bool:
        if tag in _SKIP_TAGS:
            return True
        if "hidden" in attrs or (attrs.get("aria-hidden") or "").lower() == "true":
            return True
        if (attrs.get("role") or "").lower() in _SKIP_ROLES:
            return True
        if _HIDDEN_STYLE.search(attrs.get("style") or ""):
            return True
        if not self.guess_noise:
            return False
        marker = f"{attrs.get('class') or ''} {attrs.get('id') or ''}"
        return tag in ("div", "section", "ul", "span", "aside") and bool(_NOISE_CLASS.search(marker))

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "title" and not self.title:
            self._in_title = True
        if tag in _VOID_TAGS:
            if tag in ("br", "hr"):
                self._emit("\n")
            elif tag == "meta":
                self._meta(attrs_list)
            return
        attrs = {key.lower(): value for key, value in attrs_list}
        skipped = self._skip_depth > 0 or self._skipped(tag, attrs)
        is_main = tag in ("article", "main") or (attrs.get("role") or "").lower() == "main"
        self._stack.append((tag, skipped and self._skip_depth == 0, is_main))
        if skipped and self._skip_depth == 0:
            self._skip_depth = 1
        elif self._skip_depth > 0:
            self._skip_depth += 1
        if is_main and self._skip_depth == 0:
            self._main_depth += 1
        if tag in _BLOCK_TAGS:
            self._emit("\n")
        if tag in ("h1", "h2", "h3") and self._skip_depth == 0:
            self._emit("## " if tag != "h1" else "# ")
        elif tag == "li" and self._skip_depth == 0:
            self._emit("- ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in ("br", "hr"):
            self._emit("\n")
        elif tag.lower() == "meta":
            self._meta(attrs)

    def _meta(self, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {key.lower(): value or "" for key, value in attrs_list}
        key = (attrs.get("name") or attrs.get("property") or "").strip().lower()
        content = attrs.get("content", "").strip()
        if key in _DESCRIPTION_KEYS and content and key not in self.descriptions:
            self.descriptions[key] = content

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        if tag in _VOID_TAGS:
            return
        # 找到最近的同名元素（容忍没有正确闭合的 HTML）
        for position in range(len(self._stack) - 1, -1, -1):
            if self._stack[position][0] == tag:
                break
        else:
            return
        for name, _started_skip, is_main in reversed(self._stack[position:]):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            elif is_main:
                self._main_depth = max(0, self._main_depth - 1)
            if name in _BLOCK_TAGS and self._skip_depth == 0:
                self._emit("\n")
        del self._stack[position:]

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_depth > 0:
            return
        self._emit(data)

    def _emit(self, text: str) -> None:
        if self._skip_depth > 0:
            return
        self.parts.append(text)
        if self._main_depth > 0:
            self.main_parts.append(text)


def tidy(text: str) -> str:
    """合并多余的空白：每行内的空白变成一个空格，连续的空行最多留一个。"""
    lines = []
    for line in text.replace("\r", "\n").split("\n"):
        line = re.sub(r"[ \t\f\v 　]+", " ", line).strip()
        if line in ("-", "#", "##", "- ", "## "):
            line = ""
        lines.append(line)
    joined = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", joined).strip()


def _parse(markup: str, *, guess_noise: bool) -> tuple[_TextParser, str]:
    parser = _TextParser(guess_noise=guess_noise)
    try:
        parser.feed(markup)
        parser.close()
    except (AssertionError, ValueError):
        pass  # 极端损坏的 HTML：用已经取到的部分
    body = tidy("".join(parser.parts))
    main = tidy("".join(parser.main_parts))
    if len(main) >= MIN_MAIN_CHARS:
        body = main
    return parser, body


def extract_text(markup: str) -> tuple[str, str]:
    """返回（标题, 正文）。"""
    parser, body = _parse(markup, guess_noise=True)
    if len(body) < MIN_MAIN_CHARS:
        # 太少：可能是把包着正文的元素当成「分享按钮」之类跳过了，不猜再取一遍
        _, plain = _parse(markup, guess_noise=False)
        if len(plain) > len(body):
            body = plain
    if len(body) < MIN_MAIN_CHARS:
        description = next((parser.descriptions[key] for key in _DESCRIPTION_KEYS if key in parser.descriptions), "")
        description = tidy(html.unescape(description))
        if len(description) >= 10 and description not in body:
            body = (body + "\n\n" if body else "") + "（网页自己带的简介）\n" + description
    title = tidy(html.unescape(parser.title))[:200]
    return title, body


def looks_like_challenge(title: str, body: str) -> bool:
    """是不是「先验证你是不是真人」的页面（Cloudflare 一类）。只看字少的页面，免得把讲这些东西的文章当成验证页。"""
    if title.strip().lower() in _CHALLENGE_TITLES:
        return True
    if len(body) > 1500:
        return False
    lowered = body.lower()
    return any(phrase in lowered for phrase in _CHALLENGE_PHRASES)


def clip(text: str, limit: int) -> tuple[str, bool]:
    """截到 limit 个字以内（尽量在换行处截）。返回（文字, 是否截掉了）。"""
    if len(text) <= limit:
        return text, False
    cut = text[:limit]
    newline = cut.rfind("\n")
    if newline > limit * 0.8:
        cut = cut[:newline]
    return cut.rstrip(), True
