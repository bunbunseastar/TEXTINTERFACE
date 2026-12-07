"""1.12.2：托盘菜单里的「重启」。不真的启动新程序：启动用的函数换成记下命令。"""
from __future__ import annotations

import subprocess
import sys

from ati.app import AtiApplication
from ati.system import program_dir
from ati.system.restart import restart_arguments, restart_command, start_again
from test_app_smoke import make_settings


def test_restart_keeps_the_runs_choices_but_not_one_time_flags():
    assert restart_arguments(["--provider", "deepseek", "--smoke-test", "--auto-quit-ms", "500", "--autostart",
                              "--dev-panel", "--auto-quit-ms=9", "--no-autonomy"]) == [
        "--provider", "deepseek", "--dev-panel", "--no-autonomy"]
    assert restart_arguments([]) == []


def test_restart_command_runs_main_py_from_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    command = restart_command(["--dev-panel", "--smoke-test"])
    assert command[1] == str(program_dir() / "main.py") and command[2:] == ["--dev-panel"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert restart_command(["--autostart"]) == [sys.executable]


def test_start_again_does_not_wait_and_reports_failure():
    started = []
    assert start_again(["x", "y"], popen=lambda command, **options: started.append((command, options)))
    command, options = started[0]
    assert command == ["x", "y"] and options["stdin"] is subprocess.DEVNULL and options["cwd"] == str(program_dir())

    def broken(*_args, **_options):
        raise OSError("[测试] 不能启动")

    assert start_again(["x"], popen=broken) is False


def test_restart_quits_and_marks_the_request(qapp, tmp_path, monkeypatch):
    app = AtiApplication(make_settings(tmp_path), qapp)
    quit_codes = []
    monkeypatch.setattr(app._qt_app, "exit", lambda code=0: quit_codes.append(code))  # noqa: SLF001
    try:
        assert app.restart_requested is False
        app.restart()
        assert app.restart_requested is True and quit_codes == [0]
        assert not app.body.window.isVisible()  # 和退出一样停下一切
    finally:
        app.shutdown()


def test_new_program_starts_only_after_the_lock_is_released(qapp, temp_home, monkeypatch):
    """从头跑一次 run()：启动后点「重启」，新的程序在「只运行一个」的锁放开之后才启动。"""
    from PySide6.QtCore import QTimer

    from ati import app as app_module
    from ati.system import restart as restart_module
    from ati.system.single_instance import SingleInstance

    order = []
    original_release = SingleInstance.release
    monkeypatch.setattr(SingleInstance, "release", lambda self: (order.append("release"), original_release(self))[1])
    monkeypatch.setattr(restart_module, "start_again", lambda command, **k: order.append(command) or True)
    original_start = AtiApplication.start

    def start_then_restart(self):
        original_start(self)
        QTimer.singleShot(300, self.restart)

    monkeypatch.setattr(AtiApplication, "start", start_then_restart)
    assert app_module.run(["--provider", "mock", "--no-autonomy"], root=temp_home) == 0
    [command] = [item for item in order if item != "release"]
    assert order.index(command) > order.index("release")
    assert command[-2:] == ["mock", "--no-autonomy"]  # 带上这一次 run() 收到的参数
