"""搜索服务：她用 web_search 时，程序替她向用户选的搜索服务发一次请求。

每家服务的写法不同，这里统一成：发出搜索词，拿回几条（标题、网址、摘要、网站、日期）。
密钥和模型一样放在数据文件夹的 .env 里，按变量名找；和对话模型共用同一个变量名的
（DeepSeek、智谱）已经填过密钥就能直接选。

接口取自各家官方文档（2026-12-05 核对）：
- DeepSeek：POST https://api.deepseek.com/v1/tools/search，{"query", "count"}，结果在 results；
  官方价格每千次成功请求 5 元，空结果和出错不计费。
- 智谱：POST https://open.bigmodel.cn/api/paas/v4/web_search，{"search_query"（建议 70 字以内）, "search_engine", "count"}，
  结果在 search_result（title / link / content / media / publish_date）。search_std 官方价格每次 0.01 元。
- 博查：POST {base_url}/v1/web-search，结果在 data.webPages.value（name / url / snippet / siteName / datePublished）。
  官方文档里出现过 api.bocha.cn 和 api.bochaai.com 两个地址，地址可以在「设置」→「上网」里改。
- Tavily：POST https://api.tavily.com/search，{"query", "max_results"}，结果在 results（title / url / content）。
- Brave：GET https://api.search.brave.com/res/v1/web/search?q=…&count=…，密钥放在 X-Subscription-Token，
  结果在 web.results（title / url / description / profile.name / page_age）。
- SearXNG：自己架的服务，GET {base_url}/search?q=…&format=json，不要密钥；要在它的 settings.yml 里打开 json 格式。

本模块不依赖 Qt。在后台线程里调用。
"""
from __future__ import annotations

import html
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ati.llm.base import CancelToken, LLMProviderError
from ati.llm.http import get_json, post_json

#: 搜索词最长多少字（各家上限里最小的是 DeepSeek 的 128；智谱建议 70 以内，发给智谱时再截）
MAX_QUERY_LENGTH = 120
#: 一次最多要几条
MAX_RESULTS = 10
#: 每条摘要最多留多少字
MAX_SNIPPET_CHARS = 300


@dataclass(frozen=True)
class SearchService:
    key: str
    label: str
    #: 密钥的变量名；不需要密钥的（SearXNG）为空
    key_env: str
    #: 默认地址；need_url 为 True 时用户必须自己填
    base_url: str
    need_url: bool = False
    #: 给用户看的一句说明（去哪里申请、大概多少钱）
    note: str = ""


SERVICES: tuple[SearchService, ...] = (
    SearchService(
        "deepseek", "DeepSeek 搜索", "DEEPSEEK_API_KEY", "https://api.deepseek.com",
        note="和 DeepSeek 对话模型共用密钥（platform.deepseek.com）。官方价格：每千次成功的搜索 5 元，没搜到和出错不计费。",
    ),
    SearchService(
        "zhipu", "智谱 联网搜索", "ZHIPU_API_KEY", "https://open.bigmodel.cn/api/paas/v4",
        note="和智谱模型、向量共用密钥（open.bigmodel.cn）。用基础版 search_std，官方价格每次 0.01 元。",
    ),
    SearchService(
        "bocha", "博查 Web Search", "BOCHA_API_KEY", "https://api.bochaai.com",
        note="密钥在 open.bochaai.com 申请。价格见博查官网。",
    ),
    SearchService(
        "tavily", "Tavily", "TAVILY_API_KEY", "https://api.tavily.com",
        note="密钥在 tavily.com 申请（tvly- 开头）。基础搜索每次 1 个额度，价格见 Tavily 官网。",
    ),
    SearchService(
        "brave", "Brave Search", "BRAVE_API_KEY", "https://api.search.brave.com",
        note="密钥在 api-dashboard.search.brave.com 申请。价格见 Brave 官网。",
    ),
    SearchService(
        "searxng", "SearXNG（自己架的）", "", "", need_url=True,
        note="不要密钥，填你自己架的 SearXNG 地址（例如 http://127.0.0.1:8888）；要在它的 settings.yml 里打开 json 格式。",
    ),
)
SERVICE_KEYS = tuple(service.key for service in SERVICES)
_BY_KEY = {service.key: service for service in SERVICES}


def service_named(key: str) -> SearchService | None:
    return _BY_KEY.get(key)


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str
    site: str = ""
    date: str = ""


_TAG = re.compile(r"<[^>]+>")


def _plain(value: Any, limit: int) -> str:
    """接口返回的文字：去掉 HTML 标记（Brave 会加 <strong>）和多余空白，截到 limit 个字。"""
    if not isinstance(value, str):
        return ""
    text = re.sub(r"\s+", " ", html.unescape(_TAG.sub("", value))).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _hits(items: Any, fields: Callable[[dict], tuple[Any, Any, Any, Any, Any]], limit: int) -> list[SearchHit]:
    if not isinstance(items, list):
        raise LLMProviderError("搜索服务返回的内容看不懂（没有结果列表）", kind="http")
    hits: list[SearchHit] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title, url, snippet, site, date = fields(item)
        url = url.strip() if isinstance(url, str) else ""
        if not url.lower().startswith(("http://", "https://")):
            continue
        hits.append(SearchHit(
            _plain(title, 200) or url, url, _plain(snippet, MAX_SNIPPET_CHARS), _plain(site, 80), _plain(date, 40)
        ))
        if len(hits) >= limit:
            break
    return hits


def _dig(data: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def search(
    service: SearchService,
    query: str,
    *,
    key: str | None,
    count: int = 5,
    base_url: str = "",
    timeout: float = 20.0,
    cancel: CancelToken | None = None,
    use_system_proxy: bool = True,
) -> list[SearchHit]:
    """搜一次。出错时报 LLMProviderError（错误信息里不含密钥）。"""
    count = max(1, min(int(count), MAX_RESULTS))
    query = query.strip()[:MAX_QUERY_LENGTH]
    base = (base_url or service.base_url).rstrip("/")
    if not base:
        raise LLMProviderError(f"「{service.label}」还没有填地址", kind="config")
    if service.key_env and not key:
        raise LLMProviderError(f"「{service.label}」还没有填密钥（{service.key_env}）", kind="config")
    secrets = (key,) if key else ()
    common = {"timeout": timeout, "cancel": cancel, "secrets": secrets, "use_system_proxy": use_system_proxy,
              "deadline": timeout * 2}
    bearer = {"Authorization": f"Bearer {key}"} if key else {}

    if service.key == "deepseek":
        data = post_json(f"{base}/v1/tools/search", {"query": query, "count": count}, headers=bearer, **common)
        return _hits(data.get("results"), lambda r: (
            r.get("title"), r.get("url"), r.get("snippet") or r.get("summary"), r.get("site_name"), r.get("date")
        ), count)
    if service.key == "zhipu":
        payload = {"search_query": query[:70], "search_engine": "search_std", "search_intent": False, "count": count}
        data = post_json(f"{base}/web_search", payload, headers=bearer, **common)
        if isinstance(data.get("error"), dict):
            raise LLMProviderError(f"智谱搜索报错：{_plain(data['error'].get('message'), 200)}", kind="http")
        return _hits(data.get("search_result"), lambda r: (
            r.get("title"), r.get("link"), r.get("content"), r.get("media"), r.get("publish_date")
        ), count)
    if service.key == "bocha":
        data = post_json(f"{base}/v1/web-search", {"query": query, "count": count, "summary": False},
                         headers=bearer, **common)
        code = data.get("code")
        if code not in (None, 200, "200"):
            raise LLMProviderError(f"博查搜索报错（{code}）：{_plain(data.get('msg') or data.get('message'), 200)}",
                                   kind="http")
        return _hits(_dig(data, "data", "webPages", "value") or [], lambda r: (
            r.get("name"), r.get("url"), r.get("snippet") or r.get("summary"), r.get("siteName"), r.get("datePublished")
        ), count)
    if service.key == "tavily":
        data = post_json(f"{base}/search", {"query": query, "max_results": count, "search_depth": "basic"},
                         headers=bearer, **common)
        return _hits(data.get("results"), lambda r: (
            r.get("title"), r.get("url"), r.get("content"), "", r.get("published_date")
        ), count)
    if service.key == "brave":
        params = urllib.parse.urlencode({"q": query, "count": count, "text_decorations": "false"})
        data = get_json(f"{base}/res/v1/web/search?{params}",
                        headers={"X-Subscription-Token": key or "", "Accept": "application/json"}, **common)
        return _hits(_dig(data, "web", "results") or [], lambda r: (
            r.get("title"), r.get("url"), r.get("description"), _dig(r, "profile", "name"), r.get("page_age")
        ), count)
    if service.key == "searxng":
        params = urllib.parse.urlencode({"q": query, "format": "json"})
        data = get_json(f"{base}/search?{params}", headers=bearer, **common)
        return _hits(data.get("results"), lambda r: (
            r.get("title"), r.get("url"), r.get("content"), r.get("engine"), r.get("publishedDate")
        ), count)
    raise LLMProviderError(f"程序不认识这个搜索服务：{service.key}", kind="config")
