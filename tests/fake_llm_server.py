"""测试用的本机 HTTP 服务：按真实模型服务的接口格式应答，并记录收到的请求。

它不是模型，只是按脚本返回内容，用来检查程序发出的请求是否正确、
能否正确处理各种应答（成功、报错、超时、断开）。只监听 127.0.0.1，测试结束即关闭。
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Reply:
    """一次应答。body 是 dict 时按 JSON 发送，是 str 时原样发送。"""

    status: int = 200
    body: Any = None
    #: 应答前等待的秒数（模拟很慢的模型）
    delay: float = 0.0
    content_type: str = "application/json; charset=utf-8"
    #: 发完响应头和这一部分内容之后再等 delay 秒（模拟流式输出中途卡住）。为空时在响应头之前等。
    first_chunk: str = ""
    #: 额外的响应头（例如跳转用的 Location）
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Received:
    path: str
    headers: dict[str, str]
    body: dict[str, Any]
    method: str = "POST"


@dataclass
class FakeServer:
    replies: list[Reply] = field(default_factory=list)
    #: 脚本用完之后的应答
    default: Reply = field(default_factory=lambda: Reply(500, {"error": "没有准备更多应答"}))
    received: list[Received] = field(default_factory=list)
    #: 监听的端口；0 表示随便挑一个空闲的（模拟服务停了又重新开起来时，用同一个端口）
    port: int = 0

    def __post_init__(self) -> None:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802 - 标准库规定的方法名
                self._answer("POST")

            def do_GET(self) -> None:  # noqa: N802 - 获取模型列表用的是 GET
                self._answer("GET")

            def _answer(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    body = {"_raw": raw.decode("utf-8", errors="replace")}
                with owner._lock:
                    owner.received.append(
                        Received(self.path, {k.lower(): v for k, v in self.headers.items()}, body, method)
                    )
                    reply = owner.replies.pop(0) if owner.replies else owner.default
                if reply.delay and not reply.first_chunk:
                    owner._stop.wait(reply.delay)
                payload = (
                    reply.body.encode("utf-8")
                    if isinstance(reply.body, str)
                    else json.dumps(reply.body, ensure_ascii=False).encode("utf-8")
                )
                try:
                    self.send_response(reply.status)
                    self.send_header("Content-Type", reply.content_type)
                    for name, value in reply.headers.items():
                        self.send_header(name, value)
                    self.send_header("Connection", "close")
                    if reply.first_chunk:
                        # 不写 Content-Length：内容以连接关闭为结束（流式输出就是这样）
                        self.end_headers()
                        self.wfile.write(reply.first_chunk.encode("utf-8"))
                        self.wfile.flush()
                        owner._stop.wait(reply.delay)
                    else:
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                    self.wfile.write(payload)
                    self.wfile.flush()
                    self.close_connection = True
                except OSError:
                    pass  # 客户端已经断开（例如请求被取消）

            def log_message(self, *args: Any) -> None:
                pass

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def add(self, *replies: Reply) -> None:
        with self._lock:
            self.replies.extend(replies)

    def wait_for_requests(self, count: int, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.received) >= count:
                return True
            time.sleep(0.005)
        return len(self.received) >= count

    def close(self) -> None:
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


# ---- 按真实接口格式生成应答 ----


def ollama_reply(content: str, *, done_reason: str = "stop", delay: float = 0.0) -> Reply:
    """Ollama /api/chat 的应答格式。"""
    return Reply(
        200,
        {
            "model": "test-model",
            "message": {"role": "assistant", "content": content},
            "done": True,
            "done_reason": done_reason,
            "prompt_eval_count": 12,
            "eval_count": 7,
        },
        delay,
    )


def openai_reply(content: str | None, *, finish_reason: str = "stop", delay: float = 0.0) -> Reply:
    """OpenAI 兼容接口 /chat/completions 的应答格式。"""
    return Reply(
        200,
        {
            "id": "chatcmpl-test",
            "choices": [
                {"index": 0, "finish_reason": finish_reason, "message": {"role": "assistant", "content": content}}
            ],
            "usage": {"prompt_tokens": 21, "completion_tokens": 9},
        },
        delay,
    )


def openai_tool_reply(arguments: str, name: str = "decision") -> Reply:
    """模型通过 Tool Calling 返回内容时的应答格式。"""
    return Reply(
        200,
        {
            "id": "chatcmpl-test",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": "call_1", "type": "function", "function": {"name": name, "arguments": arguments}}
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 30, "completion_tokens": 11},
        },
    )


# ---- Claude（Anthropic）Messages 接口的流式应答 ----

SSE_CONTENT_TYPE = "text/event-stream; charset=utf-8"


def _sse(event: dict[str, Any]) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


def anthropic_events(
    text: str | None,
    *,
    stop_reason: str = "end_turn",
    thinking: bool = False,
    model: str = "claude-test",
    cache_read: int = 0,
) -> list[str]:
    """一次完整应答的各个事件（已经是 SSE 文本）。text 为 None 表示模型没有写出任何文字。"""
    usage = {
        "input_tokens": 40,
        "output_tokens": 1,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": cache_read,
    }
    events: list[dict[str, Any]] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": usage,
            },
        },
        {"type": "ping"},
    ]
    index = 0
    if thinking:
        events += [
            {
                "type": "content_block_start",
                "index": index,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            },
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "thinking_delta", "thinking": "[测试] 这是思考内容，不应该出现在结果里"},
            },
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "signature_delta", "signature": "c2lnbmF0dXJl"},
            },
            {"type": "content_block_stop", "index": index},
        ]
        index += 1
    if text is not None:
        middle = len(text) // 2
        events.append({"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}})
        events += [
            {"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": part}}
            for part in (text[:middle], text[middle:])
            if part
        ]
        events.append({"type": "content_block_stop", "index": index})
    events += [
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": 17},
        },
        {"type": "message_stop"},
    ]
    return [_sse(event) for event in events]


def anthropic_reply(text: str | None, *, delay: float = 0.0, **options: Any) -> Reply:
    """Claude Messages 接口（POST /v1/messages，流式）的应答。"""
    return Reply(200, "".join(anthropic_events(text, **options)), delay, content_type=SSE_CONTENT_TYPE)


def anthropic_stalled_reply(text: str, *, delay: float) -> Reply:
    """已经开始输出、然后中途卡住 delay 秒的流式应答。"""
    events = anthropic_events(text)
    return Reply(200, "".join(events[2:]), delay, content_type=SSE_CONTENT_TYPE, first_chunk="".join(events[:2]))


def anthropic_error(status: int, error_type: str, message: str) -> Reply:
    """Claude 接口的报错格式。"""
    return Reply(
        status,
        {"type": "error", "error": {"type": error_type, "message": message}, "request_id": "req_test"},
    )


# ---- 模型列表 ----


def openai_models_reply(*names: str) -> Reply:
    """OpenAI 兼容接口 GET /models 的应答格式。"""
    return Reply(200, {"object": "list", "data": [{"id": name, "object": "model"} for name in names]})


def ollama_tags_reply(*names: str) -> Reply:
    """Ollama GET /api/tags 的应答格式。"""
    return Reply(200, {"models": [{"name": name, "model": name, "size": 1} for name in names]})


def anthropic_models_reply(*names: str) -> Reply:
    """Claude GET /v1/models 的应答格式（一页，没有下一页）。"""
    return Reply(
        200,
        {
            "data": [
                {"type": "model", "id": name, "display_name": name, "created_at": "2026-01-01T00:00:00Z"}
                for name in names
            ],
            "has_more": False,
            "first_id": names[0] if names else None,
            "last_id": names[-1] if names else None,
        },
    )


# ---- 向量 ----


def openai_embeddings_reply(*vectors: list[float], tokens: int = 7) -> Reply:
    """OpenAI 兼容接口 POST /embeddings 的应答格式（故意把顺序打乱，程序要按 index 排回来）。"""
    data = [{"object": "embedding", "index": index, "embedding": vector} for index, vector in enumerate(vectors)]
    return Reply(200, {"object": "list", "data": list(reversed(data)), "usage": {"prompt_tokens": tokens, "total_tokens": tokens}})


def ollama_embed_reply(*vectors: list[float]) -> Reply:
    """Ollama POST /api/embed 的应答格式。"""
    return Reply(200, {"model": "m", "embeddings": [list(vector) for vector in vectors], "prompt_eval_count": 5})
