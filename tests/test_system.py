"""开机启动、只运行一个程序，以及「设置」里的「启动与退出」页。

开机启动的测试写的是一个测试专用的注册表位置（HKCU\\Software\\ATI-pytest\\Run），
不碰真正的启动项，测试结束时删掉。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ati.dev.startup_page import StartupPage
from ati.system import program_dir
from ati.system.autostart import AUTOSTART_FLAG, Autostart, launch_command
from ati.system.single_instance import LOCK_FILENAME, SingleInstance, server_name
from test_app_smoke import read_log

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="开机启动只在 Windows 上有")
TEST_PARENT = r"Software\ATI-pytest"
TEST_KEY = TEST_PARENT + r"\Run"


@pytest.fixture
def test_registry():
    import winreg

    yield TEST_KEY
    for path in (TEST_KEY, TEST_PARENT):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            pass


# ---- 开机启动 ----


def test_launch_command_points_at_this_program():
    command = launch_command()
    assert command.endswith(AUTOSTART_FLAG)
    assert str(program_dir() / "main.py") in command
    assert (program_dir() / "main.py").is_file()


@windows_only
def test_autostart_enable_and_disable(test_registry):
    autostart = Autostart('"C:\\测试\\ati.exe" --autostart', key_path=test_registry)
    assert autostart.current() is None and not autostart.is_enabled()
    autostart.disable()  # 没开时关闭也不出错

    autostart.enable()
    assert autostart.current() == '"C:\\测试\\ati.exe" --autostart'
    assert autostart.is_enabled() and autostart.is_current()

    moved = Autostart('"D:\\新位置\\ati.exe" --autostart', key_path=test_registry)
    assert moved.is_enabled() and not moved.is_current()  # 程序挪了位置
    moved.enable()
    assert moved.is_current() and not autostart.is_current()

    moved.disable()
    assert autostart.current() is None


@windows_only
def test_startup_page(qapp, tmp_path, test_registry):
    autostart = Autostart("old-command", key_path=test_registry)
    quits: list[int] = []
    answers = [False, True]
    opened: list[Path] = []
    page = StartupPage(
        Autostart("new-command", key_path=test_registry),
        program_dir=tmp_path / "程序",
        data_dir=tmp_path / "数据",
        quit_app=lambda: quits.append(1),
        confirm=lambda parent, title, text: answers.pop(0),
        open_folder=opened.append,
    )
    try:
        assert not page.autostart_box.isChecked() and "没有开启" in page.autostart_status.text()
        page.autostart_box.setChecked(True)
        assert autostart.current() == "new-command" and "已开启" in page.autostart_status.text()
        page.autostart_box.setChecked(False)
        assert autostart.current() is None and "已关闭开机启动" in page.message.text()

        autostart.enable()  # 以前从别的位置开启过
        page.refresh()
        assert page.autostart_box.isChecked() and not page.update_button.isHidden()
        assert "指向别的位置" in page.autostart_status.text()
        page.update_button.click()
        assert autostart.current() == "new-command" and page.update_button.isHidden()

        assert str(tmp_path / "数据") in page.location_label.text()
        page.folder_button.click()
        assert opened == [tmp_path / "数据"]

        page.quit_button.click()  # 问了，用户说不
        assert quits == []
        page.quit_button.click()
        assert quits == [1]
    finally:
        page.deleteLater()


@windows_only
def test_startup_page_is_in_the_settings_window(qapp, tmp_path, test_registry):
    from ati.app import AtiApplication
    from test_app_smoke import make_settings

    app = AtiApplication(make_settings(tmp_path), qapp, use_tray=False)
    app.autostart = Autostart("cmd", key_path=test_registry)
    try:
        app.start()
        app.open_settings()
        assert app.settings_window.page_titles()[-3:] == ["运行状态", "对话长度", "启动与退出"]
        assert app.startup_page is not None and not app.startup_page.autostart_box.isChecked()
        assert str(app.settings.root) in app.startup_page.location_label.text()
    finally:
        app.shutdown()


# ---- 只运行一个 ----


def test_single_instance_lock(qapp, tmp_path):
    first = SingleInstance(tmp_path / "a")
    second = SingleInstance(tmp_path / "a")
    other = SingleInstance(tmp_path / "b")
    assert server_name(tmp_path / "a") != server_name(tmp_path / "b")
    try:
        assert first.acquire() is True
        assert second.acquire() is False  # 同一个数据文件夹，已经有一个了
        assert other.acquire() is True  # 别的数据文件夹不受影响
        first.release()
        assert second.acquire() is True  # 前一个退出以后就可以了
    finally:
        for instance in (first, second, other):
            instance.release()


def test_stale_lock_from_a_crash_is_taken_over(qapp, tmp_path):
    """程序异常退出留下的锁：记录的进程已经不在了，下次启动时自动接手。"""
    data = tmp_path / "data"
    data.mkdir()
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()  # 一个已经结束的进程号
    (data / LOCK_FILENAME).write_text(f"{process.pid}\npython\n{os.environ.get('COMPUTERNAME', '')}\n", encoding="utf-8")
    instance = SingleInstance(data)
    try:
        assert instance.acquire() is True
    finally:
        instance.release()


def test_second_launch_shows_the_running_window(qapp, tmp_path, wait_until):
    """另一个进程再启动一次：通知已经在运行的这个显示窗口，它自己退出。"""
    data = tmp_path / "data"
    running = SingleInstance(data)
    assert running.acquire()
    shown: list[int] = []
    running.show_requested.connect(lambda: shown.append(1))
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "app = QCoreApplication([])\n"
        "from ati.system.single_instance import SingleInstance\n"
        "second = SingleInstance(Path(sys.argv[1]))\n"
        "print(second.acquire(), second.notify_running(5.0))\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(data)], stdout=subprocess.PIPE, text=True,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
    )
    try:
        assert wait_until(lambda: bool(shown), timeout_ms=10000)
        assert process.communicate(timeout=10)[0].split() == ["False", "True"]
    finally:
        process.kill()
        running.release()


def test_main_twice_only_runs_one(project_root: Path, temp_home: Path):
    """真的启动两次程序：第二次不开新的，让第一个把窗口显示出来，自己正常退出。"""
    env = dict(os.environ, ATI_HOME=str(temp_home), QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
    first = subprocess.Popen(
        [sys.executable, str(project_root / "main.py"), "--provider", "mock", "--auto-quit-ms", "20000"],
        cwd=project_root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if (temp_home / "data" / "logs" / "ati.log").is_file() and "窗口已显示" in read_log(temp_home):
                break
            time.sleep(0.2)
        assert "窗口已显示" in read_log(temp_home)

        second = subprocess.run(
            [sys.executable, str(project_root / "main.py"), "--provider", "mock", "--smoke-test"],
            cwd=project_root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        assert second.returncode == 0, second.stderr
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and "又启动了一次" not in read_log(temp_home):
            time.sleep(0.2)
        log_text = read_log(temp_home)
        assert "ATI 已经在运行" in log_text and "已经让它把窗口显示出来" in log_text
        assert "又启动了一次" in log_text
        assert log_text.count("窗口已显示") == 1  # 第二次没有再开一个
        assert first.poll() is None  # 第一个还在运行
    finally:
        first.kill()
        first.wait(timeout=10)
