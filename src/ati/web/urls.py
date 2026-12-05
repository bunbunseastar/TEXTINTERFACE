"""网址规则：她能打开哪些网址。

- 只允许 http 和 https；网址里不能带用户名和密码；
- 不能去本机和局域网：主机名是 IP 时直接看，是域名时先解析，解析出的任何一个地址
  落在本机、局域网、链路本地、组播、保留地址里都不去（每次跳转都重新检查）；
- 常见的局域网专用后缀（.local、.lan、.internal、.home.arpa 等）和没有点的主机名一律不去；
- 用户的名单：「永远不去这些网站」优先；「只允许这些网站」不为空时，名单之外的都不去。
  名单里写域名（example.com），包括它的子域名（news.example.com）。

本模块不依赖 Qt，不联网（解析域名除外）。
"""
from __future__ import annotations

import ipaddress
import socket
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass

#: 网址最长多少个字符
MAX_URL_LENGTH = 2000

_PRIVATE_SUFFIXES = (
    ".local", ".lan", ".internal", ".intranet", ".home", ".corp", ".localdomain", ".home.arpa", ".localhost",
)

Resolver = Callable[[str, int], list[str]]


class UrlBlocked(ValueError):
    """这个网址不能去。说明文字可以直接给用户和她看。"""


@dataclass(frozen=True)
class SiteRules:
    """用户的网站名单（都已经整理成小写域名）。"""

    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()

    @classmethod
    def from_lists(cls, allow: Iterable[str] = (), deny: Iterable[str] = ()) -> "SiteRules":
        return cls(tuple(filter(None, map(normalize_site, allow))), tuple(filter(None, map(normalize_site, deny))))


def normalize_site(text: str) -> str:
    """名单里的一行：去掉协议、路径、端口和开头的「*.」「www.」，变成小写域名。看不懂时返回空字符串。"""
    text = (text or "").strip().lower()
    if not text or text.startswith("#"):
        return ""
    if "://" in text:
        text = urllib.parse.urlsplit(text).hostname or ""
    text = text.split("/", 1)[0].split(":", 1)[0].strip(".")
    for prefix in ("*.", "www."):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text if "." in text or _is_ip(text) else ""


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _matches(host: str, site: str) -> bool:
    return host == site or host.endswith("." + site)


def site_of(url: str) -> str:
    """网址的主机名（小写，去掉 www.）。给人看的「哪个网站」。"""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_public_address(address: str) -> bool:
    """这个 IP 地址是不是公网地址（不是本机、局域网、链路本地、组播、保留……）。"""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def check_url(url: str, rules: SiteRules = SiteRules(), *, resolve: Resolver | None = system_resolver) -> str:
    """检查一个网址能不能去。能去时返回整理过的网址；不能去时报 UrlBlocked。

    resolve 为 None 时不解析域名（只做文字上的检查，例如在发请求之前先告诉她网址写得不对）。"""
    url = (url or "").strip()
    if not url:
        raise UrlBlocked("网址是空的")
    if len(url) > MAX_URL_LENGTH:
        raise UrlBlocked(f"网址太长了（超过 {MAX_URL_LENGTH} 个字符）")
    if any(char.isspace() or not char.isprintable() for char in url):
        raise UrlBlocked("网址里不能有空格或换行")
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise UrlBlocked(f"网址写得不对：{exc}") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise UrlBlocked("只能打开 http 或 https 开头的网址")
    if parts.username is not None or parts.password is not None:
        raise UrlBlocked("网址里不能带用户名和密码")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise UrlBlocked("网址里没有网站的名字")
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES):
        raise UrlBlocked("不能打开本机或局域网里的地址")
    literal = _is_ip(host)
    if literal:
        if not is_public_address(host):
            raise UrlBlocked("不能打开本机或局域网里的地址")
    elif "." not in host:
        raise UrlBlocked("不能打开本机或局域网里的地址（主机名里没有点）")
    for site in rules.deny:
        if _matches(host, site):
            raise UrlBlocked(f"用户设定了不去 {site}")
    if rules.allow and not any(_matches(host, site) for site in rules.allow):
        raise UrlBlocked("用户设定了只去名单里的网站，这个网站不在名单里")
    if resolve is not None and not literal:
        try:
            addresses = resolve(host, port or (443 if parts.scheme.lower() == "https" else 80))
        except (OSError, UnicodeError) as exc:
            raise UrlBlocked(f"找不到这个网站（{host}）") from exc
        if not addresses:
            raise UrlBlocked(f"找不到这个网站（{host}）")
        if not all(is_public_address(address) for address in addresses):
            raise UrlBlocked("这个网址指向本机或局域网里的地址，不能打开")
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc, parts.path or "/", parts.query, ""))
