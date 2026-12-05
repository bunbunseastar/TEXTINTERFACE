"""带超时和取消的 JSON HTTP 请求。只用标准库，不引入额外依赖。

- 超时：连接和等待响应都受 timeout 限制。还可以给整个请求设一个总时限（deadline）：
  有些服务在模型思考期间会不断发送空行保持连接，单靠「多久没有收到数据」发现不了它已经拖了很久。
- 取消：CancelToken 被触发时直接关闭网络连接，正在等待的请求立刻结束。
  对本地模型来说，连接断开后服务端也会停止生成。
- 代理：需要时使用系统代理设置（环境变量或 Windows 的代理设置）。访问本机地址从不走代理。
- 密钥：错误信息在返回前会把密钥替换成 ***，保证不会进入日志。
"""
from __future__ import annotations

import base64
import http.client
import json
import socket
import ssl
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ati.llm.base import CancelToken, LLMProviderError

#: 响应体的大小上限，防止异常的服务端把内存占满
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
#: 错误信息中最多引用多少服务端原文
ERROR_EXCERPT_CHARS = 300

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_RETRYABLE_STATUS = frozenset({408, 409, 425, 500, 502, 503, 504, 529})


class Deadline:
    """整个请求的总时限：到时间就调用 abort（通常是关闭连接），并记下「已经超时」。"""

    def __init__(self, seconds: float | None, abort: Callable[[], None]) -> None:
        self.seconds = seconds
        self.expired = False
        self._abort = abort
        self._timer: threading.Timer | None = None
        if seconds is not None and seconds > 0:
            self._timer = threading.Timer(seconds, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def _fire(self) -> None:
        self.expired = True
        try:
            self._abort()
        except Exception:  # noqa: BLE001 - 关闭连接失败不应该让计时线程报错
            pass

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()


def redact(text: str, secrets: Iterable[str]) -> str:
    """把文字中出现的密钥替换掉。"""
    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "***")
    return text


def is_loopback(host: str | None) -> bool:
    return (host or "").lower() in _LOOPBACK_HOSTS


def find_system_proxy(parts: urllib.parse.SplitResult) -> urllib.parse.SplitResult | None:
    """按系统设置找出访问这个地址应该使用的 HTTP 代理。没有或不适用时返回 None。"""
    host = parts.hostname or ""
    if is_loopback(host):
        return None
    try:
        if urllib.request.proxy_bypass(host):
            return None
        proxy = urllib.request.getproxies().get(parts.scheme)
    except Exception:  # noqa: BLE001 - 读取系统代理设置失败时当作没有代理
        return None
    if not proxy:
        return None
    proxy_parts = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    if proxy_parts.scheme != "http" or not proxy_parts.hostname:
        return None  # 只支持最常见的 HTTP 代理
    return proxy_parts


def _proxy_headers(proxy: urllib.parse.SplitResult) -> dict[str, str]:
    if not proxy.username:
        return {}
    credentials = f"{urllib.parse.unquote(proxy.username)}:{urllib.parse.unquote(proxy.password or '')}"
    return {"Proxy-Authorization": "Basic " + base64.b64encode(credentials.encode("utf-8")).decode("ascii")}


def _abort(connection: http.client.HTTPConnection, sock: socket.socket | None = None) -> None:
    """立刻掐断一个请求。sock 是连接建立时记下的那个套接字。

    必须单独记下它：服务端声明「发完就关闭连接」时，标准库在收到响应头之后就会把
    connection.sock 清空，而此时响应内容可能还没有读完（例如对方在慢慢发送保持连接的空行）。
    """
    sock = sock or connection.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            # 正在等待响应的线程还持有这条连接的读取对象，普通的 close() 并不会真正关闭它，
            # 在 Windows 上 shutdown() 也不足以让等待立刻结束。所以直接关闭系统层面的连接。
            socket.close(sock.detach())
        except (OSError, ValueError):
            pass
    try:
        connection.close()
    except OSError:
        pass


def error_excerpt(body: str) -> str:
    """从服务端的错误响应里取出最有用的一小段。"""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        error = data.get("error", data.get("message"))
        if isinstance(error, dict):
            error = error.get("message") or error.get("code") or error.get("type")
        if isinstance(error, str) and error.strip():
            body = error
    body = " ".join(body.split())
    return body[:ERROR_EXCERPT_CHARS] + ("…" if len(body) > ERROR_EXCERPT_CHARS else "")


def status_error(status: int, body: str, secrets: Iterable[str]) -> LLMProviderError:
    """把服务端的报错（状态码 + 响应内容）转换成带种类的错误。"""
    excerpt = redact(error_excerpt(body), secrets)
    detail = f"：{excerpt}" if excerpt else ""
    if status in (401, 403):
        return LLMProviderError(f"服务端拒绝了密钥（HTTP {status}）{detail}", kind="auth", status=status)
    if status == 402:
        return LLMProviderError(f"账户余额不足或欠费（HTTP 402）{detail}", kind="billing", status=status)
    if status == 429:
        return LLMProviderError(
            f"请求太频繁或额度不足（HTTP 429）{detail}", kind="rate_limit", retryable=True, status=status
        )
    if status == 404:
        return LLMProviderError(
            f"服务端找不到这个地址或模型（HTTP 404）{detail}", kind="http", status=status
        )
    return LLMProviderError(
        f"服务端返回错误（HTTP {status}）{detail}",
        kind="http",
        retryable=status in _RETRYABLE_STATUS,
        status=status,
    )


def post_json(
    url: str,
    payload: Mapping[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 60.0,
    cancel: CancelToken | None = None,
    secrets: Iterable[str] = (),
    use_system_proxy: bool = False,
    deadline: float | None = None,
) -> dict[str, Any]:
    """发送 JSON，返回解析后的 JSON 对象。任何失败都以 LLMProviderError 抛出。

    timeout 是「多久没有收到任何数据」的上限；deadline 是整个请求从开始到读完的总时限（秒），不填表示不限。
    """
    return _request_json(
        "POST",
        url,
        payload,
        headers=headers,
        timeout=timeout,
        cancel=cancel,
        secrets=secrets,
        use_system_proxy=use_system_proxy,
        deadline=deadline,
    )


def get_json(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
    cancel: CancelToken | None = None,
    secrets: Iterable[str] = (),
    use_system_proxy: bool = False,
    deadline: float | None = None,
) -> dict[str, Any]:
    """用 GET 读取一个 JSON 对象（例如服务端的模型列表）。超时、取消、代理和报错的规则与 post_json 相同。"""
    return _request_json(
        "GET",
        url,
        None,
        headers=headers,
        timeout=timeout,
        cancel=cancel,
        secrets=secrets,
        use_system_proxy=use_system_proxy,
        deadline=deadline,
    )


def _request_json(
    method: str,
    url: str,
    payload: Mapping[str, Any] | None,
    *,
    headers: Mapping[str, str] | None,
    timeout: float,
    cancel: CancelToken | None,
    secrets: Iterable[str],
    use_system_proxy: bool,
    deadline: float | None,
) -> dict[str, Any]:
    secrets = tuple(secrets)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LLMProviderError(f"地址不合法：{redact(url, secrets)}（必须以 http:// 或 https:// 开头）")
    is_https = parts.scheme == "https"
    port = parts.port or (443 if is_https else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

    request_headers = {"Accept": "application/json"}
    body: bytes | None = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json; charset=utf-8"
    request_headers.update(headers or {})

    proxy = find_system_proxy(parts) if use_system_proxy else None
    connection: http.client.HTTPConnection
    if proxy is None:
        factory = http.client.HTTPSConnection if is_https else http.client.HTTPConnection
        connection = factory(parts.hostname, port, timeout=timeout)
        target = path
    elif is_https:
        connection = http.client.HTTPSConnection(proxy.hostname, proxy.port or 8080, timeout=timeout)
        connection.set_tunnel(parts.hostname, port, headers=_proxy_headers(proxy))
        target = path
    else:
        connection = http.client.HTTPConnection(proxy.hostname, proxy.port or 8080, timeout=timeout)
        request_headers.update(_proxy_headers(proxy))
        target = url

    sockets: list[socket.socket] = []

    def abort() -> None:
        _abort(connection, sockets[0] if sockets else None)

    if cancel is not None:
        cancel.on_cancel(abort)

    where = f"{parts.scheme}://{parts.hostname}:{port}"
    connected = False
    watchdog = Deadline(deadline, abort)
    try:
        if cancel is not None:
            cancel.raise_if_cancelled()
        connection.connect()
        connected = True
        if connection.sock is not None:
            sockets.append(connection.sock)
        if cancel is not None:
            cancel.raise_if_cancelled()
        if watchdog.expired:
            raise TimeoutError("deadline")
        connection.request(method, target, body=body, headers=request_headers)
        response = connection.getresponse()
        status = response.status
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    except LLMProviderError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转换成带种类的错误
        if cancel is not None and cancel.cancelled:
            raise LLMProviderError("请求已取消", kind="cancelled") from exc
        if watchdog.expired:
            raise LLMProviderError(
                f"{where} 没有在 {deadline:g} 秒内给出完整的回应", kind="timeout", retryable=True
            ) from exc
        if isinstance(exc, TimeoutError) and not connected:
            # 连都没连上就超时：对方没有在监听（Windows 上连接被拒绝常常表现为这种超时）
            raise LLMProviderError(f"无法连接 {where}：连接超时", kind="connection", retryable=True) from exc
        if isinstance(exc, TimeoutError):
            raise LLMProviderError(
                f"等待 {where} 响应超时（超过 {timeout:g} 秒）", kind="timeout", retryable=True
            ) from exc
        if isinstance(exc, ssl.SSLError):
            raise LLMProviderError(
                f"与 {where} 建立加密连接失败：{redact(str(exc), secrets)}", kind="connection"
            ) from exc
        if isinstance(exc, (OSError, http.client.HTTPException)):
            reason = redact(str(exc) or type(exc).__name__, secrets)
            raise LLMProviderError(f"无法连接 {where}：{reason}", kind="connection", retryable=True) from exc
        raise LLMProviderError(
            f"请求 {where} 时出错：{type(exc).__name__}: {redact(str(exc), secrets)}", kind="connection"
        ) from exc
    finally:
        watchdog.stop()
        try:
            connection.close()
        except OSError:
            pass

    if cancel is not None:
        cancel.raise_if_cancelled()
    if len(raw) > MAX_RESPONSE_BYTES:
        raise LLMProviderError(f"{where} 返回的内容过大，已放弃读取", kind="invalid_response")
    text = raw.decode("utf-8", errors="replace")
    if not 200 <= status < 300:
        raise status_error(status, text, secrets)
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise LLMProviderError(
            f"{where} 返回的不是 JSON：{redact(error_excerpt(text), secrets)}",
            kind="invalid_response",
            retryable=True,
        ) from exc
    if not isinstance(data, dict):
        raise LLMProviderError(f"{where} 返回的 JSON 不是对象", kind="invalid_response", retryable=True)
    return data
