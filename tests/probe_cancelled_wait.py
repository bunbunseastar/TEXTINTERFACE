"""独立运行的小脚本：取消一次「等待」之后，按最不利的顺序销毁各个对象。

由 test_action_executor.py 在子进程里运行。之所以放在子进程里：
这里检查的问题一旦出现，后果是整个进程直接崩溃，而不是一个普通的测试失败。

顺序是：等待被取消（定时器留下一条「稍后销毁」的事件）→ 执行器被丢弃并回收 →
处理「稍后销毁」事件。正常时打印 PROBE-OK 并以 0 退出。
"""
from __future__ import annotations

import gc
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ati.actions import ActionExecutor, PermissionManager, build_default_registry  # noqa: E402
from ati.body.terminal import TerminalBody  # noqa: E402
from ati.settings import AppConfig, PermissionsConfig  # noqa: E402


def main() -> int:
    qt = QApplication([])
    registry = build_default_registry()
    permissions = PermissionManager(PermissionsConfig(actions={name: True for name in registry.names()}))
    body = TerminalBody(AppConfig())
    executor = ActionExecutor(registry, permissions, body, window_recoverable=lambda: True)
    finished = []
    executor.action_finished.connect(finished.append)

    executor.submit([{"action": "wait", "params": {"seconds": 60}}])
    deadline = time.monotonic() + 5
    while executor.current_action != "wait" and time.monotonic() < deadline:
        qt.processEvents()
    if executor.current_action != "wait":
        print("PROBE-FAILED: 等待动作没有开始")
        return 1

    executor.cancel_all()
    qt.processEvents()
    if [result.status for result in finished] != ["cancelled"]:
        print("PROBE-FAILED: 等待动作没有被取消")
        return 1

    del executor
    finished.clear()
    gc.collect()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qt.processEvents()
    print("PROBE-OK", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
