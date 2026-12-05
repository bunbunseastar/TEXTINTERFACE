"""网络层：超时、连接失败、服务端报错、取消、密钥不外泄。"""
from __future__ import annotations

import socket
import threading
import time
import urllib.parse

import pytest
from fake_llm_server import Reply

from ati.llm.base import CancelToken, LLMProviderError
from ati.llm.http import find_system_proxy, is_loopback, post_json, redact

SECRET = "sk-test-0123456789abcdef"


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_post_json_roundtrip(fake_server):
    fake_server.add(Reply(200, {"answer": "中文 ok"}))

    data = post_json(fake_server.url + "/api/x?y=1", {"问题": "你好"}, headers={"X-Test": "1"}, timeout=5)

    assert data == {"answer": "中文 ok"}
    received = fake_server.received[0]
    assert received.path == "/api/x?y=1"
    assert received.body == {"问题": "你好"}  # 中文按 UTF-8 原样发送
    assert received.headers["x-test"] == "1"
    assert received.headers["content-type"].startswith("application/json")


@pytest.mark.parametrize(
    ("status", "kind", "retryable"),
    [
        (401, "auth", False),
        (402, "billing", False),
        (403, "auth", False),
        (404, "http", False),
        (400, "http", False),
        (429, "rate_limit", True),
        (500, "http", True),
        (503, "http", True),
    ],
)
def test_status_errors_are_classified(fake_server, status, kind, retryable):
    fake_server.add(Reply(status, {"error": {"message": "服务端的说明"}}))

    with pytest.raises(LLMProviderError) as caught:
        post_json(fake_server.url, {}, timeout=5)

    error = caught.value
    assert (error.kind, error.retryable, error.status) == (kind, retryable, status)
    assert f"HTTP {status}" in str(error) and "服务端的说明" in str(error)


def test_error_message_never_contains_the_key(fake_server):
    """服务端把密钥原样写在报错里时，报错信息里也不能出现密钥。"""
    fake_server.add(Reply(401, {"error": {"message": f"Incorrect API key provided: {SECRET}"}}))

    with pytest.raises(LLMProviderError) as caught:
        post_json(fake_server.url, {}, timeout=5, secrets=(SECRET,))

    assert SECRET not in str(caught.value) and "***" in str(caught.value)


def test_long_error_body_is_shortened(fake_server):
    fake_server.add(Reply(500, "x" * 5000))

    with pytest.raises(LLMProviderError) as caught:
        post_json(fake_server.url, {}, timeout=5)

    assert len(str(caught.value)) < 500


@pytest.mark.parametrize("body", ["这不是 JSON", "[1, 2, 3]", ""])
def test_non_json_success_is_invalid_response(fake_server, body):
    fake_server.add(Reply(200, body))

    with pytest.raises(LLMProviderError) as caught:
        post_json(fake_server.url, {}, timeout=5)

    assert caught.value.kind == "invalid_response"


def test_timeout(fake_server):
    fake_server.add(Reply(200, {"late": True}, delay=3))

    started = time.monotonic()
    with pytest.raises(LLMProviderError) as caught:
        post_json(fake_server.url, {}, timeout=0.3)

    assert (caught.value.kind, caught.value.retryable) == ("timeout", True)
    assert time.monotonic() - started < 2
    assert "超时" in str(caught.value)


def test_connection_refused():
    with pytest.raises(LLMProviderError) as caught:
        post_json(f"http://127.0.0.1:{unused_port()}/x", {}, timeout=3)

    assert (caught.value.kind, caught.value.retryable) == ("connection", True)
    assert "无法连接" in str(caught.value)


@pytest.mark.parametrize("url", ["ftp://example.com/x", "example.com/x", "http:///x", ""])
def test_bad_url_is_a_config_error(url):
    with pytest.raises(LLMProviderError) as caught:
        post_json(url, {}, timeout=1)
    assert caught.value.kind == "config"


def test_cancel_while_waiting_ends_the_request_immediately(fake_server):
    fake_server.add(Reply(200, {"late": True}, delay=5))
    token = CancelToken()
    outcome: list[object] = []

    def run() -> None:
        try:
            outcome.append(post_json(fake_server.url, {}, timeout=30, cancel=token))
        except LLMProviderError as exc:
            outcome.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert fake_server.wait_for_requests(1)
    started = time.monotonic()
    token.cancel()
    worker.join(timeout=3)

    assert not worker.is_alive(), "取消之后请求应当立刻结束"
    assert time.monotonic() - started < 2
    assert isinstance(outcome[0], LLMProviderError) and outcome[0].kind == "cancelled"


def test_cancel_works_after_the_headers_have_arrived(fake_server):
    """对方已经回了响应头、正在慢慢发内容（例如保持连接的空行）时，取消同样要立刻生效。"""
    fake_server.add(Reply(200, {"late": True}, delay=5, first_chunk=" "))
    token = CancelToken()
    threading.Timer(0.3, token.cancel).start()
    started = time.monotonic()

    with pytest.raises(LLMProviderError) as caught:
        post_json(fake_server.url, {}, timeout=30, cancel=token)

    assert caught.value.kind == "cancelled"
    assert time.monotonic() - started < 2


def test_cancelled_before_start_sends_nothing(fake_server):
    token = CancelToken()
    token.cancel()

    with pytest.raises(LLMProviderError) as caught:
        post_json(fake_server.url, {}, timeout=5, cancel=token)

    assert caught.value.kind == "cancelled"
    assert fake_server.received == []


def test_cancel_token_runs_callbacks_once_and_late_ones_immediately():
    token = CancelToken()
    calls: list[str] = []
    token.on_cancel(lambda: calls.append("early"))

    assert token.cancelled is False and token.wait(0.01) is False
    token.cancel()
    token.cancel()
    token.on_cancel(lambda: calls.append("late"))

    assert calls == ["early", "late"]
    assert token.cancelled is True and token.wait(5) is True  # 已取消时不再等待
    with pytest.raises(LLMProviderError):
        token.raise_if_cancelled()


def test_redact():
    assert redact(f"key={SECRET}&again={SECRET}", [SECRET]) == "key=***&again=***"
    assert redact("没有密钥", ["", "ab"]) == "没有密钥"  # 空的和过短的不处理


def test_loopback_never_uses_a_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:8080")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    monkeypatch.delenv("NO_PROXY", raising=False)

    assert is_loopback("LOCALHOST") and is_loopback("127.0.0.1") and not is_loopback("example.com")
    assert find_system_proxy(urllib.parse.urlsplit("http://127.0.0.1:11434/api/chat")) is None
    assert find_system_proxy(urllib.parse.urlsplit("http://localhost:11434/api/chat")) is None


def test_system_proxy_is_found_from_environment(monkeypatch):
    monkeypatch.setattr("urllib.request.proxy_bypass", lambda host: False)
    monkeypatch.setattr(
        "urllib.request.getproxies", lambda: {"https": "http://user:pw@proxy.example:3128", "http": "socks5://x:1"}
    )

    proxy = find_system_proxy(urllib.parse.urlsplit("https://api.example.com/v1"))
    assert proxy is not None and (proxy.hostname, proxy.port, proxy.username) == ("proxy.example", 3128, "user")
    # 不支持的代理类型当作没有代理，而不是报错
    assert find_system_proxy(urllib.parse.urlsplit("http://api.example.com/v1")) is None


# ---- 整个请求的总时限 ----


def test_deadline_ends_a_response_that_keeps_trickling(fake_server):
    """服务端不断发来保持连接的空行（每次都没超过 timeout），但迟迟不给结果：总时限到了就结束。"""
    fake_server.add(Reply(200, {"ok": True}, delay=5, first_chunk=" "))
    started = time.monotonic()

    with pytest.raises(LLMProviderError, match="0.4 秒内") as caught:
        post_json(fake_server.url, {}, timeout=30, deadline=0.4)

    assert caught.value.kind == "timeout" and caught.value.retryable is True
    assert time.monotonic() - started < 3


def test_deadline_does_not_disturb_a_fast_response(fake_server):
    fake_server.add(Reply(200, {"ok": True}))

    assert post_json(fake_server.url, {}, timeout=5, deadline=5) == {"ok": True}


def test_keep_alive_blank_lines_before_the_json_are_tolerated(fake_server):
    """DeepSeek 在模型思考期间会先发空行保持连接，最后才是 JSON。"""
    fake_server.add(Reply(200, {"ok": True}, delay=0.2, first_chunk="\n\n \n"))

    assert post_json(fake_server.url, {}, timeout=5, deadline=5) == {"ok": True}
