"""后台模型调用：不阻塞界面、顺序执行、结果回到 GUI 主线程。"""
from __future__ import annotations

import threading
import time

import pytest
from PySide6.QtCore import QTimer

from ati.core import ModelRunner
from ati.llm import LLMMessage, LLMProvider, LLMProviderError, LLMRequest, LLMResponse, MockProvider


def request(text: str) -> LLMRequest:
    return LLMRequest(messages=[LLMMessage(role="user", content=text)])


class Collector:
    def __init__(self, runner: ModelRunner) -> None:
        self.ok: list[tuple[int, str]] = []
        self.errors: list[tuple[int, str]] = []
        self.raw_errors: list[LLMProviderError] = []
        self.threads: set[int] = set()
        runner.succeeded.connect(self._on_ok)
        runner.failed.connect(self._on_error)

    def _on_ok(self, request_id: int, response: LLMResponse) -> None:
        self.threads.add(threading.get_ident())
        self.ok.append((request_id, response.text))

    def _on_error(self, request_id: int, error: LLMProviderError) -> None:
        self.threads.add(threading.get_ident())
        assert isinstance(error, LLMProviderError)
        self.raw_errors.append(error)
        self.errors.append((request_id, str(error)))

    @property
    def done(self) -> int:
        return len(self.ok) + len(self.errors)


class RecordingProvider(LLMProvider):
    """记录自己是在哪个线程里被调用的。"""

    type_name = "recording"

    def __init__(self) -> None:
        super().__init__("recording")
        self.threads: list[int] = []

    def generate(self, request: LLMRequest, cancel=None) -> LLMResponse:
        self.threads.append(threading.get_ident())
        return LLMResponse(text="ok", provider=self.type_name, model=self.model)


class FailingProvider(LLMProvider):
    type_name = "failing"

    def __init__(self, error: Exception) -> None:
        super().__init__("failing")
        self._error = error

    def generate(self, request: LLMRequest, cancel=None) -> LLMResponse:
        raise self._error


@pytest.fixture
def make_runner(qapp):
    runners: list[ModelRunner] = []

    def _make(provider: LLMProvider) -> ModelRunner:
        runner = ModelRunner(provider)
        runners.append(runner)
        return runner

    yield _make
    for runner in runners:
        runner.shutdown()


def test_provider_runs_off_the_gui_thread_and_result_returns_to_it(make_runner, wait_until):
    provider = RecordingProvider()
    runner = make_runner(provider)
    collector = Collector(runner)
    gui_thread = threading.get_ident()

    request_id = runner.submit(request("hi"))

    assert collector.done == 0  # submit 立即返回，结果稍后送达
    assert wait_until(lambda: collector.done == 1)
    assert collector.ok == [(request_id, "ok")]
    assert provider.threads and provider.threads[0] != gui_thread  # 模型调用不在界面线程
    assert collector.threads == {gui_thread}  # 结果在界面线程中处理


def test_requests_complete_in_submission_order(make_runner, wait_until):
    runner = make_runner(MockProvider())
    collector = Collector(runner)

    ids = [runner.submit(request(f"消息 {index}")) for index in range(40)]

    assert wait_until(lambda: collector.done == 40)
    assert [request_id for request_id, _ in collector.ok] == ids
    assert [text.split("回显：")[1] for _, text in collector.ok] == [f"消息 {index}" for index in range(40)]


def test_gui_stays_responsive_while_model_is_slow(make_runner, wait_until, qapp):
    """模型要等很久时，界面的事件循环不能停。"""
    runner = make_runner(MockProvider(latency_ms=600))
    collector = Collector(runner)
    gaps: list[float] = []
    last = [time.monotonic()]

    def beat() -> None:
        now = time.monotonic()
        gaps.append(now - last[0])
        last[0] = now

    heartbeat = QTimer()
    heartbeat.setInterval(5)
    heartbeat.timeout.connect(beat)
    heartbeat.start()

    started = time.monotonic()
    runner.submit(request("慢"))
    submit_cost = time.monotonic() - started

    assert wait_until(lambda: collector.done == 1, timeout_ms=5000)
    heartbeat.stop()

    assert submit_cost < 0.1  # 提交请求本身不等待模型
    assert time.monotonic() - started >= 0.55
    assert len(gaps) > 40 and max(gaps) < 0.2, f"界面最长停顿 {max(gaps):.3f} 秒"


def test_provider_error_is_reported(make_runner, wait_until):
    runner = make_runner(FailingProvider(LLMProviderError("连接失败", kind="connection", retryable=True)))
    collector = Collector(runner)

    request_id = runner.submit(request("x"))

    assert wait_until(lambda: collector.done == 1)
    assert collector.errors == [(request_id, "连接失败")]
    assert collector.ok == []
    # 错误的种类和「能不能重试」原样送到，由 Agent 决定怎么处理
    assert (collector.raw_errors[0].kind, collector.raw_errors[0].retryable) == ("connection", True)


def test_unexpected_exception_does_not_kill_the_worker(make_runner, wait_until):
    runner = make_runner(FailingProvider(ZeroDivisionError("boom")))
    collector = Collector(runner)

    runner.submit(request("x"))
    runner.submit(request("y"))

    assert wait_until(lambda: collector.done == 2)
    assert all("ZeroDivisionError" in error for _, error in collector.errors)
    assert all(not error.retryable for error in collector.raw_errors)  # 程序自身的错误不重试


def test_shutdown_drops_pending_requests_and_refuses_new_ones(make_runner, wait_until):
    runner = make_runner(MockProvider(latency_ms=150))
    collector = Collector(runner)
    for index in range(5):
        runner.submit(request(str(index)))

    runner.shutdown()
    runner.shutdown()  # 重复关闭不出错
    wait_until(lambda: False, timeout_ms=400)

    assert collector.done == 0  # 关闭后不再送出任何结果
    with pytest.raises(RuntimeError):
        runner.submit(request("太晚了"))


# ---- 取消与切换后端 ----


class SlowProvider(LLMProvider):
    """等待很久的后端，等待可以被取消。"""

    type_name = "slow"

    def __init__(self, seconds: float, text: str = "slow") -> None:
        super().__init__("slow")
        self.seconds = seconds
        self.text = text
        self.started = threading.Event()
        self.interrupted = threading.Event()

    def generate(self, request: LLMRequest, cancel=None) -> LLMResponse:
        self.started.set()
        if cancel.wait(self.seconds):
            self.interrupted.set()
        cancel.raise_if_cancelled()
        return LLMResponse(text=self.text, provider=self.type_name, model=self.model)


def test_cancel_stops_the_request_and_delivers_nothing(make_runner, wait_until):
    provider = SlowProvider(5.0)
    runner = make_runner(provider)
    collector = Collector(runner)
    request_id = runner.submit(request("x"))
    assert provider.started.wait(2) and runner.pending_count == 1

    started = time.monotonic()
    assert runner.cancel(request_id) is True
    assert runner.cancel(request_id) is False  # 已经取消过

    assert provider.interrupted.wait(1)  # 后端的等待被立刻打断，而不是等满 5 秒
    assert time.monotonic() - started < 1
    wait_until(lambda: False, timeout_ms=200)
    assert collector.done == 0 and runner.pending_count == 0


def test_cancel_all(make_runner, wait_until):
    runner = make_runner(SlowProvider(0.3))
    collector = Collector(runner)
    for index in range(3):
        runner.submit(request(str(index)))

    assert runner.cancel_all() == 3
    wait_until(lambda: False, timeout_ms=500)

    assert collector.done == 0
    # 取消之后仍然可以继续使用
    request_id = runner.submit(request("之后的请求"))
    assert wait_until(lambda: collector.ok == [(request_id, "slow")], timeout_ms=3000)


def test_cancelled_request_does_not_block_the_next_one(make_runner, wait_until):
    runner = make_runner(SlowProvider(5.0))
    collector = Collector(runner)
    first = runner.submit(request("被取消的"))
    runner.set_provider(MockProvider())
    second = runner.submit(request("后面的"))

    runner.cancel(first)

    assert wait_until(lambda: collector.done == 1, timeout_ms=2000)
    assert collector.ok[0][0] == second


def test_set_provider_affects_only_later_requests(make_runner, wait_until):
    old, new = SlowProvider(0.15, "旧后端"), SlowProvider(0.0, "新后端")
    runner = make_runner(old)
    collector = Collector(runner)

    first = runner.submit(request("a"))
    runner.set_provider(new)
    second = runner.submit(request("b"))

    assert runner.provider is new
    assert wait_until(lambda: collector.done == 2)
    assert collector.ok == [(first, "旧后端"), (second, "新后端")]


def test_backend_is_prepared_in_the_background_thread(qapp, wait_until):
    """耗时的准备工作（例如载入体积很大的组件）不能占用界面线程。"""
    import threading

    class SlowToPrepare(MockProvider):
        def __init__(self) -> None:
            super().__init__()
            self.prepared_in: list[str] = []

        def prepare(self) -> None:
            self.prepared_in.append(threading.current_thread().name)

    first, second = SlowToPrepare(), SlowToPrepare()
    runner = ModelRunner(first)
    try:
        assert wait_until(lambda: bool(first.prepared_in))
        runner.set_provider(second)
        assert wait_until(lambda: bool(second.prepared_in))
    finally:
        runner.shutdown()

    main = threading.current_thread().name
    assert first.prepared_in[0] != main and second.prepared_in[0] != main
    assert first.prepared_in[0].startswith("ati-model")


def test_failing_preparation_does_not_break_the_runner(qapp, wait_until):
    class BrokenPrepare(MockProvider):
        def prepare(self) -> None:
            raise RuntimeError("[测试] 准备失败")

    runner = ModelRunner(BrokenPrepare())
    results: list[object] = []
    runner.succeeded.connect(lambda _id, response: results.append(response))
    try:
        runner.submit(LLMRequest(messages=[LLMMessage(role="user", content="x")]))
        assert wait_until(lambda: bool(results))
    finally:
        runner.shutdown()
