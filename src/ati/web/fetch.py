"""打开一个网页：只发 GET，不带 Cookie，不登录、不提交表单、不下载文件、不执行脚本。

- 每一次跳转都重新检查网址（见 urls.check_url），最多跳 MAX_REDIRECTS 次；
- 只收网页和纯文本（text/html、application/xhtml+xml、text/plain），别的（PDF、图片、压缩包……）不读；
- 大小和时间都有上限；超过大小只用前面的部分；
- 系统设置了代理时走代理（和模型请求一样）。

在后台线程里调用。本模块不依赖 Qt。
"""
from __future__ import annotations

import codecs
import gzip
import re
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass

from ati.llm.base import CancelToken
from ati.web.urls import Resolver, SiteRules, UrlBlocked, check_url, system_resolver

MAX_REDIRECTS = 5
USER_AGENT = "Mozilla/5.0 (compatible; ATI-reader/1.0; read-only)"
_TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
_CHUNK = 64 * 1024
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.IGNORECASE)


class WebError(Exception):
    """网页没有读成。kind：blocked（规则不允许）、http（网站回了错误）、type（不是网页）、
    network（连不上、超时）、cancelled。message 可以直接给她和用户看。"""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class FetchedPage:
    url: str
    #: 跳转之后实际读到的网址
    final_url: str
    content_type: str
    #: 解码后的原文（HTML 或纯文本）
    text: str
    #: 超过大小上限，只读了前面一部分
    truncated: bool


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """跳转前先检查新网址；跳转次数有上限；跳转后仍然只用 GET。"""

    max_redirections = MAX_REDIRECTS

    def __init__(self, check: Callable[[str], str]) -> None:
        super().__init__()
        self._check = check

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 - 标准库的签名
        try:
            newurl = self._check(newurl)
        except UrlBlocked as exc:
            raise WebError("blocked", f"网页跳转到了不能去的地址：{exc}") from exc
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and new.get_method() != "GET":
            raise WebError("blocked", "网页要求用别的方式提交，只读网页时不这样做")
        return new


def _decode_body(raw: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").strip().lower()
    if encoding in ("", "identity"):
        return raw
    if encoding in ("gzip", "x-gzip"):
        return gzip.decompress(raw)
    if encoding == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    raise WebError("type", f"网站用了读不懂的压缩方式（{encoding}）")


def decode_text(raw: bytes, header_charset: str | None) -> str:
    """按响应头、页面里的 <meta charset>、UTF-8、GB18030 的顺序尝试解码。
    末尾不完整的字（网页超过大小上限、从一个字的中间截断）直接丢掉，不算解码失败。"""
    candidates = []
    if header_charset:
        candidates.append(header_charset)
    match = _META_CHARSET.search(raw[:4096])
    if match:
        candidates.append(match.group(1).decode("ascii", "ignore"))
    candidates += ["utf-8", "gb18030"]
    for name in candidates:
        name = name.strip().lower()
        if name in ("gb2312", "gbk"):
            name = "gb18030"  # 超集，按它解码不会出错
        try:
            return codecs.getincrementaldecoder(name)().decode(raw, final=False)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def fetch_page(
    url: str,
    *,
    rules: SiteRules = SiteRules(),
    timeout: float = 20.0,
    max_bytes: int = 2_000_000,
    cancel: CancelToken | None = None,
    resolve: Resolver | None = system_resolver,
    opener_factory: Callable[..., urllib.request.OpenerDirector] = urllib.request.build_opener,
) -> FetchedPage:
    """打开网页，返回解码后的原文。出问题时报 WebError。"""
    started = time.monotonic()

    def check(target: str) -> str:
        return check_url(target, rules, resolve=resolve)

    try:
        url = check(url)
    except UrlBlocked as exc:
        raise WebError("blocked", str(exc)) from exc
    opener = opener_factory(_CheckedRedirect(check))
    # build_opener 默认不带 Cookie 处理器：不收、也不发 Cookie
    request = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
        },
    )
    if cancel is not None and cancel.cancelled:
        raise WebError("cancelled", "已取消")
    try:
        response = opener.open(request, timeout=timeout)
    except WebError:
        raise
    except urllib.error.HTTPError as exc:
        headers = exc.headers or {}
        if exc.code in (401, 403, 429, 503) and (
            (headers.get("cf-mitigated") or "").lower() == "challenge"
            or (exc.code == 403 and "cloudflare" in (headers.get("Server") or "").lower())
        ):
            raise WebError("http", f"网站开着人机验证，不让程序读（HTTP {exc.code}）") from exc
        if exc.code == 403:
            raise WebError("http", "网站不让程序读（HTTP 403，多半是防机器人的设置）") from exc
        raise WebError("http", f"网站回应了错误（HTTP {exc.code}）") from exc
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, WebError):
            raise reason from exc
        if isinstance(reason, TimeoutError) or "timed out" in str(reason):
            raise WebError("network", f"网站在 {timeout:g} 秒内没有回应") from exc
        raise WebError("network", f"连不上这个网站（{reason}）") from exc
    except (TimeoutError, OSError) as exc:
        raise WebError("network", f"连不上这个网站（{exc}）") from exc
    with response:
        final_url = response.geturl() or url
        content_type = (response.headers.get_content_type() or "").lower()
        if content_type not in _TEXT_TYPES:
            raise WebError("type", f"这个网址不是网页（{content_type or '不知道是什么'}），读不了")
        chunks: list[bytes] = []
        size = 0
        truncated = False
        try:
            while True:
                if cancel is not None and cancel.cancelled:
                    raise WebError("cancelled", "已取消")
                if time.monotonic() - started > timeout * 2:
                    raise WebError("network", "网页太慢了，没有读完")
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > max_bytes:
                    truncated = True
                    break
        except (TimeoutError, OSError) as exc:
            raise WebError("network", f"读网页的时候断了（{exc}）") from exc
        raw = b"".join(chunks)
        encoding = response.headers.get("Content-Encoding", "")
        charset = response.headers.get_content_charset()
    try:
        body = _decode_body(raw, encoding)
    except (OSError, EOFError, zlib.error) as exc:
        if not truncated:
            raise WebError("type", f"网页的压缩内容解不开（{exc}）") from exc
        # 截断的压缩数据：尽量解出前面能解的部分
        try:
            body = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw)
        except zlib.error as inner:
            raise WebError("type", "网页太大，压缩内容只读了一部分，解不开") from inner
    if len(body) > max_bytes:
        body, truncated = body[:max_bytes], True
    return FetchedPage(url, final_url, content_type, decode_text(body, charset), truncated)
