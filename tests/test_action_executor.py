"""动作执行器：顺序执行、结果反馈、权限、取消、暂停、退出和错误处理。

这里用一个假身体代替真实窗口，可以精确控制「文字什么时候输出完」，
从而检查动作的先后顺序。真实窗口上的效果见 test_action_handlers.py。
"""
from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QTimer

from ati.actions import (
    ActionDenied,
    ActionExecutor,
    ActionRegistry,
    ActionRequest,
    ActionSpec,
    PermissionManager,
    build_default_registry,
)
from ati.actions.executor import MAX_SYNC_ACTIONS_PER_PUMP
from ati.actions.schemas import NoData, NoParams, WaitData
from ati.body.base import Body, BodySignals, BodyState, ScreenArea, WindowController, WindowState
from ati.settings import PermissionsConfig


class FakeController(WindowController):
    def __init__(self, calls: list) -> None:
        self.calls = calls
        self.x, self.y, self.width, self.height = 100, 100, 360, 240
        self.visible, self.minimized, self.opacity = True, False, 1.0
        self.hidden_by_user = False

    def show(self):
        self.calls.append(("show",))
        self.visible, self.hidden_by_user = True, False

    def show_passive(self):
        self.calls.append(("show_passive",))
        self.visible, self.hidden_by_user = True, False

    def hide(self):
        self.calls.append(("hide",))
        self.visible = False

    def minimize(self):
        self.calls.append(("minimize",))
        self.minimized = True

    def restore(self):
        self.calls.append(("restore",))
        self.minimized = False

    def restore_passive(self):
        self.calls.append(("restore_passive",))
        self.minimized = False

    def set_always_on_top(self, enabled):
        self.calls.append(("set_always_on_top", enabled))

    def resize(self, width, height):
        self.calls.append(("resize", width, height))
        self.width, self.height = width, height

    def move(self, x, y):
        self.calls.append(("move", x, y))
        self.x, self.y = x, y

    def set_opacity(self, opacity):
        self.calls.append(("set_opacity", opacity))
        self.opacity = opacity

    def minimum_size(self):
        return 240, 140

    def work_area(self, x=None, y=None):
        return ScreenArea(x=0, y=0, width=1920, height=1040)

    def state(self):
        return WindowState(
            x=self.x, y=self.y, width=self.width, height=self.height,
            frame_width=self.width + 16, frame_height=self.height + 39,
            visible=self.visible, minimized=self.minimized, maximized=False,
            always_on_top=False, opacity=self.opacity, hidden_by_user=self.hidden_by_user,
        )


class FakeBody(Body):
    """记录每一次调用的假身体。文字输出由测试手动「完成」。"""

    body_type = "fake"

    def __init__(self) -> None:
        self.signals = BodySignals()
        self.calls: list[tuple] = []
        self.controller = FakeController(self.calls)
        self.outputs: dict[int, str] = {}
        self._next_id = 1
        self._paused = False
        self.font_size, self.text_color = 11, "#b8e6bd"

    @property
    def window_controller(self):
        return self.controller

    def _output(self, kind, text, *extra):
        output_id = self._next_id
        self._next_id += 1
        self.outputs[output_id] = text
        self.calls.append((kind, text, *extra))
        return output_id

    def type_text(self, text, chars_per_second=None):
        return self._output("type_text", text, chars_per_second)

    def append_text(self, text):
        return self._output("append_text", text)

    def finish_output(self, output_id=None):
        """模拟一段文字输出完成。"""
        output_id = output_id if output_id is not None else next(iter(self.outputs))
        del self.outputs[output_id]
        self.signals.output_finished.emit(output_id)

    def cancel_output(self, output_id=None):
        ids = list(self.outputs) if output_id is None else [i for i in [output_id] if i in self.outputs]
        for cancelled in ids:
            del self.outputs[cancelled]
            self.calls.append(("cancel_output", cancelled))
        for cancelled in ids:
            self.signals.output_cancelled.emit(cancelled)
        return ids

    def clear_text(self):
        self.calls.append(("clear_text",))

    def set_font_size(self, size):
        self.calls.append(("set_font_size", size))
        self.font_size = size

    def set_text_color(self, color):
        self.calls.append(("set_text_color", color))
        self.text_color = color

    def set_paused(self, paused):
        if paused != self._paused:
            self._paused = paused
            self.signals.paused_changed.emit(paused)

    @property
    def is_paused(self):
        return self._paused

    def observe(self):
        return BodyState(
            body_type=self.body_type, window=self.controller.state(), paused=self._paused,
            typing=bool(self.outputs), pending_outputs=len(self.outputs),
            font_size=self.font_size, text_color=self.text_color,
        )

    def names(self) -> list[str]:
        return [call[0] for call in self.calls]


class Harness:
    def __init__(self, permissions: PermissionsConfig, registry: ActionRegistry | None = None, **kwargs) -> None:
        self.body = FakeBody()
        self.permissions = PermissionManager(permissions, **kwargs.pop("manager", {}))
        self.executor = ActionExecutor(
            registry or build_default_registry(), self.permissions, self.body, **kwargs
        )
        self.results = []
        self.started = []
        self.batches = []
        self.idle_count = 0
        self.executor.action_finished.connect(self.results.append)
        self.executor.action_started.connect(lambda b, i, n: self.started.append((b, i, n)))
        self.executor.batch_finished.connect(lambda b, r: self.batches.append((b, list(r))))
        self.executor.idle.connect(self._on_idle)

    def _on_idle(self):
        self.idle_count += 1

    def summary(self) -> list[tuple[str, str, str]]:
        return [(result.action, result.status, result.code) for result in self.results]


@pytest.fixture
def harness(qapp, make_permissions):
    return Harness(make_permissions())


def act(name: str, **params) -> dict:
    return {"action": name, "params": params}


# ---- 合法动作 ----


def test_submit_returns_before_anything_runs(harness, wait_until):
    batch_id = harness.executor.submit([act("clear_text")])

    assert batch_id == 1
    assert harness.results == [] and harness.body.calls == []  # 执行是异步的
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.summary() == [("clear_text", "ok", "ok")]
    assert harness.body.calls == [("clear_text",)]


def test_result_carries_batch_index_and_data(harness, wait_until):
    harness.executor.submit([act("set_font_size", size=20), act("set_text_color", color="#E6C07B")])
    assert wait_until(lambda: len(harness.batches) == 1)

    first, second = harness.results
    assert (first.batch_id, first.index, second.index) == (1, 0, 1)
    assert first.data == {"size": 20, "requested_size": 20, "clamped": False}
    assert second.data == {"color": "#e6c07b"}
    assert first.duration_ms >= 0
    batch_id, results = harness.batches[0]
    assert batch_id == 1 and results == harness.results


def test_accepts_validated_requests_too(harness, wait_until):
    harness.executor.submit([ActionRequest(action="observe_body")])
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.summary() == [("observe_body", "ok", "ok")]
    assert harness.results[0].data["body"]["body_type"] == "fake"


def test_every_default_action_can_run(qapp, make_permissions, wait_until):
    harness = Harness(make_permissions(), window_recoverable=lambda: True)
    harness.executor.submit([
        act("type_text", text="a", speed=50), act("append_text", text="b"), act("clear_text"),
        act("resize_window", width=400, height=300), act("move_window", x=10, y=20),
        act("set_font_size", size=14), act("set_text_color", color="#ffffff"),
        act("set_opacity", opacity=0.8), act("minimize"), act("restore"),
        act("hide_window"), act("show_window"), act("wait", seconds=0), act("observe_body"),
    ])
    for _ in range(2):  # 两段文字依次输出完成
        assert wait_until(lambda: bool(harness.body.outputs))
        harness.body.finish_output()

    assert wait_until(lambda: harness.idle_count == 1)
    assert [result.status for result in harness.results] == ["ok"] * 14
    assert harness.body.names() == [
        "type_text", "append_text", "clear_text", "resize", "move", "set_font_size",
        "set_text_color", "set_opacity", "minimize", "restore_passive", "hide", "show_passive",
    ]


def test_empty_batch_finishes_immediately(harness, wait_until):
    """空的动作列表代表「什么都不做」，同样要有结束通知。"""
    batch_id = harness.executor.submit([])
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.batches == [(batch_id, [])] and harness.results == []


# ---- 连续动作 ----


def test_actions_run_strictly_in_order(harness, wait_until):
    harness.executor.submit([
        act("type_text", text="第一段"),
        act("set_font_size", size=24),
        act("type_text", text="第二段", speed=60),
        act("resize_window", width=600, height=400),
    ])
    assert wait_until(lambda: harness.body.names() == ["type_text"])
    for _ in range(20):
        QTimer.singleShot(0, lambda: None)
        wait_until(lambda: False, timeout_ms=5)
    # 第一段文字没输出完之前，后面的动作一条都不会开始
    assert harness.body.names() == ["type_text"]
    assert harness.results == [] and harness.executor.current_action == "type_text"

    harness.body.finish_output()
    assert wait_until(lambda: harness.body.names() == ["type_text", "set_font_size", "type_text"])
    # 角色要求每秒 60 个字，超过了上限（默认 20），按上限输出
    assert harness.body.calls[2] == ("type_text", "第二段", 20.0)
    assert harness.executor.pending_count == 2

    harness.body.finish_output()
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.body.names() == ["type_text", "set_font_size", "type_text", "resize"]
    assert [result.index for result in harness.results] == [0, 1, 2, 3]
    assert harness.started == [(1, 0, "type_text"), (1, 1, "set_font_size"), (1, 2, "type_text"), (1, 3, "resize_window")]


def test_batches_run_one_after_another(harness, wait_until):
    first = harness.executor.submit([act("type_text", text="A"), act("clear_text")])
    second = harness.executor.submit([act("set_font_size", size=30)])
    assert (first, second) == (1, 2)

    assert wait_until(lambda: harness.body.names() == ["type_text"])
    harness.body.finish_output()
    assert wait_until(lambda: harness.idle_count == 1)

    assert harness.body.names() == ["type_text", "clear_text", "set_font_size"]
    assert [batch_id for batch_id, _ in harness.batches] == [1, 2]


def test_many_quick_actions_all_run_in_order(qapp, make_permissions, wait_until):
    count = MAX_SYNC_ACTIONS_PER_PUMP * 3 + 5
    harness = Harness(make_permissions(max_queue_length=200))
    harness.executor.submit([act("set_font_size", size=10 + index % 20) for index in range(count)])

    assert wait_until(lambda: harness.idle_count == 1)
    assert [result.index for result in harness.results] == list(range(count))
    assert all(result.ok for result in harness.results)
    assert harness.idle_count == 1


def test_submitting_from_a_result_handler(harness, wait_until):
    def follow_up(result):
        if result.batch_id == 1:
            harness.executor.submit([act("clear_text")])

    harness.executor.action_finished.connect(follow_up)
    harness.executor.submit([act("set_font_size", size=12)])

    assert wait_until(lambda: len(harness.batches) == 2)
    assert harness.body.names() == ["set_font_size", "clear_text"]


# ---- 非法参数、未知动作、格式错误 ----


def test_invalid_params_are_rejected_and_rest_continues(harness, wait_until):
    harness.executor.submit([
        act("resize_window", width="很宽", height=200),
        act("set_opacity", opacity=7),
        act("type_text", text="a", volume=11),
        act("clear_text"),
    ])
    assert wait_until(lambda: harness.idle_count == 1)

    assert harness.summary() == [
        ("resize_window", "invalid", "invalid_params"),
        ("set_opacity", "invalid", "invalid_params"),
        ("type_text", "invalid", "invalid_params"),
        ("clear_text", "ok", "ok"),
    ]
    assert "width：必须是整数" in harness.results[0].message
    assert harness.results[0].data is None
    assert harness.body.calls == [("clear_text",)]  # 非法的三条完全没有碰到身体
    assert harness.started == [(1, 3, "clear_text")]


def test_unknown_actions_are_rejected(harness, wait_until):
    harness.executor.submit([
        act("run_shell", command="dir"),
        act("eval", code="1+1"),
        act("TYPE_TEXT", text="大小写不同也不是同一个动作"),
        act("observe_body"),
    ])
    assert wait_until(lambda: harness.idle_count == 1)

    assert harness.summary() == [
        ("run_shell", "invalid", "unknown_action"),
        ("eval", "invalid", "unknown_action"),
        ("TYPE_TEXT", "invalid", "unknown_action"),
        ("observe_body", "ok", "ok"),
    ]
    assert harness.body.calls == []


def test_malformed_items_get_their_own_results(harness, wait_until):
    harness.executor.submit([
        5,
        "clear_text",
        None,
        {"params": {}},
        {"action": "wait", "params": [1]},
        {"action": "clear_text", "params": {}, "code": "import os"},
        act("clear_text"),
    ])
    assert wait_until(lambda: harness.idle_count == 1)

    assert [result.code for result in harness.results] == ["invalid_format"] * 6 + ["ok"]
    assert [result.status for result in harness.results] == ["invalid"] * 6 + ["ok"]
    assert harness.results[4].action == "wait"  # 能认出名称时写在结果里
    assert harness.body.calls == [("clear_text",)]


def test_text_longer_than_user_limit_is_rejected(qapp, make_permissions, wait_until):
    harness = Harness(make_permissions(max_text_length=10))
    harness.executor.submit([act("type_text", text="x" * 11), act("append_text", text="y" * 11), act("type_text", text="x" * 10)])
    assert wait_until(lambda: bool(harness.body.outputs))

    assert harness.summary() == [
        ("type_text", "invalid", "out_of_range"),
        ("append_text", "invalid", "out_of_range"),
    ]
    assert harness.body.calls == [("type_text", "x" * 10, None)]


def test_wait_longer_than_user_limit_is_rejected(qapp, make_permissions, wait_until):
    harness = Harness(make_permissions(max_wait_seconds=5))
    harness.executor.submit([act("wait", seconds=6)])
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.summary() == [("wait", "invalid", "out_of_range")]


# ---- 权限 ----


def test_disabled_action_is_denied(qapp, make_permissions, wait_until):
    harness = Harness(make_permissions(deny=("move_window", "clear_text")))
    harness.executor.submit([act("move_window", x=5, y=5), act("clear_text"), act("set_font_size", size=12)])
    assert wait_until(lambda: harness.idle_count == 1)

    assert harness.summary() == [
        ("move_window", "denied", "permission_denied"),
        ("clear_text", "denied", "permission_denied"),
        ("set_font_size", "ok", "ok"),
    ]
    assert harness.body.calls == [("set_font_size", 12)]


def test_denied_action_does_not_reveal_param_problems(qapp, make_permissions, wait_until):
    """被禁用的动作直接拒绝，不再检查参数。"""
    harness = Harness(make_permissions(deny=("resize_window",)))
    harness.executor.submit([act("resize_window", width="x")])
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.summary() == [("resize_window", "denied", "permission_denied")]


def test_nothing_is_allowed_without_explicit_permission(qapp, wait_until):
    harness = Harness(PermissionsConfig())  # 空配置
    harness.executor.submit([act(name) for name in build_default_registry().names()])
    assert wait_until(lambda: harness.idle_count == 1)

    assert {result.code for result in harness.results} == {"permission_denied"}
    assert len(harness.results) == 14 and harness.body.calls == []


def test_permission_can_be_switched_at_runtime(harness, wait_until):
    harness.permissions.set_enabled("clear_text", False)
    harness.executor.submit([act("clear_text")])
    assert wait_until(lambda: harness.idle_count == 1)
    harness.permissions.set_enabled("clear_text", True)
    harness.executor.submit([act("clear_text")])
    assert wait_until(lambda: harness.idle_count == 2)

    assert [result.code for result in harness.results] == ["permission_denied", "ok"]


def test_action_params_cannot_change_permissions(harness, wait_until):
    """动作指令是数据：里面写什么都不会改变权限规则。"""
    harness.permissions.set_enabled("hide_window", False)
    harness.executor.submit([
        {"action": "hide_window", "params": {}, "permissions": {"hide_window": True}},
        {"action": "hide_window", "params": {"override": True, "authorized_by": "user"}},
        act("set_permission", action="hide_window", enabled=True),
        act("hide_window"),
    ])
    assert wait_until(lambda: harness.idle_count == 1)

    assert [result.code for result in harness.results] == [
        "invalid_format", "permission_denied", "unknown_action", "permission_denied",
    ]
    assert harness.permissions.is_enabled("hide_window") is False
    assert harness.body.controller.visible is True


def test_rate_limit(qapp, make_permissions, wait_until):
    now = [0.0]
    harness = Harness(make_permissions(max_actions_per_minute=3), manager={"clock": lambda: now[0]})
    harness.executor.submit([act("clear_text")] * 5)
    assert wait_until(lambda: harness.idle_count == 1)
    assert [result.code for result in harness.results] == ["ok", "ok", "ok", "rate_limited", "rate_limited"]
    assert harness.results[3].status == "denied"

    now[0] = 61.0
    harness.executor.submit([act("clear_text")])
    assert wait_until(lambda: harness.idle_count == 2)
    assert harness.results[-1].ok


def test_rejected_actions_do_not_use_up_the_rate_budget(qapp, make_permissions, wait_until):
    harness = Harness(make_permissions(max_actions_per_minute=2))
    harness.executor.submit([act("nope"), act("wait", seconds="x"), act("clear_text"), act("clear_text")])
    assert wait_until(lambda: harness.idle_count == 1)
    assert [result.code for result in harness.results] == ["unknown_action", "invalid_params", "ok", "ok"]


def test_queue_limit_refuses_the_whole_batch(qapp, make_permissions, wait_until):
    harness = Harness(make_permissions(max_queue_length=3))
    harness.executor.submit([act("clear_text")] * 4)
    assert wait_until(lambda: harness.idle_count == 1)

    assert [result.code for result in harness.results] == ["queue_full"] * 4
    assert harness.body.calls == []
    assert len(harness.batches) == 1


def test_queue_limit_counts_waiting_actions(qapp, make_permissions, wait_until):
    harness = Harness(make_permissions(max_queue_length=3))
    harness.executor.submit([act("type_text", text="占着队列"), act("clear_text")])
    assert wait_until(lambda: bool(harness.body.outputs))
    harness.executor.submit([act("clear_text"), act("clear_text")])  # 1 条执行中 + 1 条排队 + 2 条 > 3
    harness.executor.submit([act("clear_text")])  # 刚好放得下

    harness.body.finish_output()
    assert wait_until(lambda: harness.idle_count == 1)
    assert [(result.batch_id, result.code) for result in harness.results] == [
        (1, "ok"), (1, "ok"), (2, "queue_full"), (2, "queue_full"), (3, "ok"),
    ]


# ---- 取消 ----


def test_cancel_all_stops_running_and_queued_actions(harness, wait_until):
    harness.executor.submit([act("type_text", text="输出到一半"), act("clear_text"), act("wait", seconds=1)])
    assert wait_until(lambda: bool(harness.body.outputs))
    [output_id] = harness.body.outputs

    cancelled = harness.executor.cancel_all()

    # 取消是立即的：不需要等事件循环
    assert cancelled == 3
    assert harness.summary() == [
        ("type_text", "cancelled", "cancelled_by_user"),
        ("clear_text", "cancelled", "cancelled_by_user"),
        ("wait", "cancelled", "cancelled_by_user"),
    ]
    assert ("cancel_output", output_id) in harness.body.calls
    assert harness.body.outputs == {} and harness.executor.pending_count == 0
    assert "clear_text" not in harness.body.names()
    assert wait_until(lambda: harness.idle_count == 1)
    assert len(harness.batches) == 1 and len(harness.results) == 3  # 没有重复的结果


def test_late_completion_after_cancel_is_ignored(harness, wait_until):
    harness.executor.submit([act("type_text", text="a")])
    assert wait_until(lambda: bool(harness.body.outputs))
    harness.executor.cancel_all()

    harness.body.signals.output_finished.emit(1)  # 迟到的「输出完成」
    wait_until(lambda: False, timeout_ms=30)

    assert harness.summary() == [("type_text", "cancelled", "cancelled_by_user")]


def test_cancel_with_nothing_pending(harness):
    assert harness.executor.cancel_all() == 0
    assert harness.results == []


def test_executor_keeps_working_after_cancel(harness, wait_until):
    harness.executor.submit([act("wait", seconds=30)])
    assert wait_until(lambda: harness.executor.current_action == "wait")
    harness.executor.cancel_all()
    harness.executor.submit([act("clear_text")])

    assert wait_until(lambda: harness.results and harness.results[-1].ok)
    assert harness.body.calls == [("clear_text",)]


def test_cancel_one_batch_only(harness, wait_until):
    first = harness.executor.submit([act("type_text", text="A"), act("clear_text")])
    second = harness.executor.submit([act("set_font_size", size=30)])
    assert wait_until(lambda: bool(harness.body.outputs))

    assert harness.executor.cancel_batch(first) == 2

    assert wait_until(lambda: harness.idle_count == 1)
    assert [(result.batch_id, result.status) for result in harness.results] == [
        (first, "cancelled"), (first, "cancelled"), (second, "ok"),
    ]
    assert harness.body.names() == ["type_text", "cancel_output", "set_font_size"]


def test_cancel_from_started_notification(harness, wait_until):
    harness.executor.action_started.connect(lambda *_: harness.executor.cancel_all())
    harness.executor.submit([act("clear_text"), act("clear_text")])

    assert wait_until(lambda: harness.idle_count == 1)
    assert [result.status for result in harness.results] == ["cancelled", "cancelled"]
    assert harness.body.calls == []


def test_output_cancelled_elsewhere_ends_the_action(harness, wait_until):
    harness.executor.submit([act("type_text", text="a"), act("clear_text")])
    assert wait_until(lambda: bool(harness.body.outputs))

    harness.body.cancel_output()  # 不是通过执行器取消的

    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.summary() == [("type_text", "cancelled", "cancelled_by_user"), ("clear_text", "ok", "ok")]


# ---- 暂停 ----


def test_pause_cancels_everything_immediately(harness, wait_until):
    harness.executor.submit([act("type_text", text="a"), act("resize_window", width=500, height=300)])
    harness.executor.submit([act("wait", seconds=5)])
    assert wait_until(lambda: bool(harness.body.outputs))

    harness.body.set_paused(True)

    assert [result.code for result in harness.results] == ["cancelled_by_pause"] * 3
    assert harness.executor.pending_count == 0 and harness.body.outputs == {}
    assert "resize" not in harness.body.names()


def test_actions_submitted_while_paused_are_refused(harness, wait_until):
    harness.body.set_paused(True)
    harness.executor.submit([act("clear_text"), act("type_text", text="a")])
    assert wait_until(lambda: harness.idle_count == 1)

    assert [(result.status, result.code) for result in harness.results] == [("denied", "paused")] * 2
    assert harness.body.calls == []


def test_resume_does_not_replay_cancelled_actions(harness, wait_until):
    harness.executor.submit([act("clear_text"), act("set_font_size", size=40)])
    harness.body.set_paused(True)  # 还没来得及执行就暂停了
    harness.body.set_paused(False)
    wait_until(lambda: False, timeout_ms=50)
    assert harness.body.calls == []

    harness.executor.submit([act("clear_text")])
    assert wait_until(lambda: harness.results[-1].ok)
    assert harness.body.calls == [("clear_text",)]


# ---- 等待 ----


def test_wait_does_not_block_the_event_loop(harness, wait_until):
    ticks = []
    ticker = QTimer()
    ticker.setInterval(10)
    ticker.timeout.connect(lambda: ticks.append(time.monotonic()))
    ticker.start()
    started = time.monotonic()

    harness.executor.submit([act("wait", seconds=0.3), act("clear_text")])
    assert wait_until(lambda: harness.idle_count == 1)
    ticker.stop()

    elapsed = time.monotonic() - started
    assert 0.28 <= elapsed < 2.0
    assert len(ticks) >= 5, "等待期间事件循环应当照常运转"
    assert harness.results[0].data == {"seconds": 0.3}
    assert harness.results[0].duration_ms >= 280
    assert harness.body.calls == [("clear_text",)]


def test_long_wait_can_be_cancelled_at_once(harness, wait_until):
    harness.executor.submit([act("wait", seconds=600), act("clear_text")])
    assert wait_until(lambda: harness.executor.current_action == "wait")
    started = time.monotonic()

    harness.executor.cancel_all()

    assert time.monotonic() - started < 0.5
    assert [result.status for result in harness.results] == ["cancelled", "cancelled"]
    wait_until(lambda: False, timeout_ms=50)
    assert harness.body.calls == []


# ---- 退出 ----


def test_shutdown_cancels_and_refuses_new_actions(harness, wait_until):
    harness.executor.submit([act("type_text", text="a"), act("clear_text")])
    assert wait_until(lambda: bool(harness.body.outputs))

    harness.executor.shutdown()
    harness.executor.shutdown()  # 可以重复调用

    assert [result.code for result in harness.results] == ["cancelled_by_shutdown"] * 2
    assert harness.executor.is_closed and harness.body.outputs == {}

    harness.executor.submit([act("clear_text")])
    assert wait_until(lambda: len(harness.results) == 3)
    assert (harness.results[-1].status, harness.results[-1].code) == ("denied", "shutting_down")
    assert "clear_text" not in harness.body.names()


def test_shutdown_reports_refused_actions_too(harness):
    """退出时事件循环可能不再运行，所以尚未给出的结果要当场给出。"""
    harness.body.set_paused(True)
    harness.executor.submit([act("clear_text")])
    harness.executor.shutdown()
    assert [result.code for result in harness.results] == ["paused"]


# ---- 错误处理 ----


def custom_registry(handler, result_model=NoData) -> ActionRegistry:
    registry = ActionRegistry()
    registry.register(ActionSpec("custom", "测试动作", NoParams, result_model, handler))
    registry.register(ActionSpec("clear_text", "清空", NoParams, NoData, lambda p, ctx, done: (ctx.body.clear_text(), done.succeed(NoData()))))
    return registry


def custom_harness(handler, result_model=NoData) -> Harness:
    permissions = PermissionsConfig(actions={"custom": True, "clear_text": True})
    return Harness(permissions, custom_registry(handler, result_model))


def test_handler_exception_becomes_an_error_result(qapp, wait_until):
    def broken(params, ctx, completion):
        raise RuntimeError("内部细节不应当出现在结果里")

    harness = custom_harness(broken)
    harness.executor.submit([act("custom"), act("clear_text")])
    assert wait_until(lambda: harness.idle_count == 1)

    assert harness.summary() == [("custom", "error", "handler_error"), ("clear_text", "ok", "ok")]
    assert "内部细节" not in harness.results[0].message


def test_handler_can_deny(qapp, wait_until):
    def refuse(params, ctx, completion):
        raise ActionDenied("not_now", "现在不行")

    harness = custom_harness(refuse)
    harness.executor.submit([act("custom")])
    assert wait_until(lambda: harness.idle_count == 1)
    assert [(r.status, r.code, r.message) for r in harness.results] == [("denied", "not_now", "现在不行")]


def test_wrong_result_type_is_an_error(qapp, wait_until):
    harness = custom_harness(lambda params, ctx, completion: completion.succeed(WaitData(seconds=1)))
    harness.executor.submit([act("custom")])
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.summary() == [("custom", "error", "handler_error")]


def test_completion_only_counts_once(qapp, wait_until):
    def twice(params, ctx, completion):
        completion.succeed(NoData())
        completion.succeed(NoData())
        completion.fail("late", "太晚了")

    harness = custom_harness(twice)
    harness.executor.submit([act("custom"), act("clear_text")])
    assert wait_until(lambda: harness.idle_count == 1)
    assert harness.summary() == [("custom", "ok", "ok"), ("clear_text", "ok", "ok")]


def test_action_that_never_finishes_can_still_be_cancelled(qapp, wait_until):
    cleaned = []

    def stuck(params, ctx, completion):
        completion.on_cancel(lambda: cleaned.append(True))

    harness = custom_harness(stuck)
    harness.executor.submit([act("custom"), act("clear_text")])
    assert wait_until(lambda: harness.executor.current_action == "custom")

    harness.body.set_paused(True)

    assert cleaned == [True]
    assert [result.code for result in harness.results] == ["cancelled_by_pause"] * 2


def test_failing_cleanup_does_not_block_cancel(qapp, wait_until):
    def stuck(params, ctx, completion):
        def cleanup():
            raise RuntimeError("收尾出错")

        completion.on_cancel(cleanup)

    harness = custom_harness(stuck)
    harness.executor.submit([act("custom")])
    assert wait_until(lambda: harness.executor.current_action == "custom")

    assert harness.executor.cancel_all() == 1
    assert harness.summary() == [("custom", "cancelled", "cancelled_by_user")]


def test_handlers_cannot_reach_the_window_object(qapp, wait_until):
    """执行函数拿到的上下文里只有身体接口，没有窗口对象和执行器。"""
    seen = {}

    def inspect(params, ctx, completion):
        seen["ctx"] = ctx
        completion.succeed(NoData())

    harness = custom_harness(inspect)
    harness.executor.submit([act("custom")])
    assert wait_until(lambda: harness.idle_count == 1)

    ctx = seen["ctx"]
    assert ctx.body is harness.body and ctx.permissions is harness.permissions
    assert ctx.parent() is None
    for name in ("window", "executor", "registry", "widget"):
        assert not hasattr(ctx, name)
    assert harness.executor not in vars(ctx).values()


# ---- 定时器 ----


def test_timer_callback_runs_once_and_is_then_forgotten(harness, wait_until):
    ctx = harness.executor._context
    fired = []

    timer = ctx.start_timer(20, lambda: fired.append("fired"))

    assert wait_until(lambda: fired == ["fired"])
    assert ctx._timer_callbacks == {}
    ctx.cancel_timer(timer)  # 已经触发过：再取消什么也不做
    wait_until(lambda: False, timeout_ms=60)
    assert fired == ["fired"]


def test_cancelled_timer_never_fires(harness, wait_until):
    ctx = harness.executor._context
    fired = []
    timer = ctx.start_timer(30, lambda: fired.append("fired"))

    ctx.cancel_timer(timer)
    ctx.cancel_timer(timer)  # 可以重复取消
    ctx.cancel_timer(None)

    wait_until(lambda: False, timeout_ms=120)
    assert fired == [] and ctx._timer_callbacks == {}


def test_destroying_things_after_a_cancelled_wait_does_not_crash(project_root):
    """取消等待之后，无论对象按什么顺序销毁，程序都不能崩溃。

    在子进程里检查（见 probe_cancelled_wait.py）：这个问题一旦出现，整个进程会直接退出。
    """
    import os
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, str(project_root / "tests" / "probe_cancelled_wait.py")],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )

    assert result.returncode == 0, f"退出码 {result.returncode}\n{result.stdout}\n{result.stderr[-2000:]}"
    assert "PROBE-OK" in result.stdout
