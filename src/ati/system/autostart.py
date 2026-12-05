"""开机自动启动（Windows）：在当前用户的「启动项」注册表里写一条启动命令。

位置：HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run，只影响当前用户，不需要管理员权限。
默认不开启，只有用户在「设置 → 启动与退出」里勾选才写入；取消勾选就删掉这一条。
程序挪了位置以后，原来那条命令会失效：页面上会提示，重新勾选一次即可。
"""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

from ati.system import program_dir

log = logging.getLogger("ati.system")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "AugustineTextInterface"
AUTOSTART_FLAG = "--autostart"


class AutostartError(Exception):
    pass


def launch_command() -> str:
    """开机时执行的命令：打包好的程序直接启动自己；从源代码运行时用 pythonw 启动 main.py（不弹黑窗口）。"""
    if getattr(sys, "frozen", False):
        return subprocess.list2cmdline([sys.executable, AUTOSTART_FLAG])
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    if windowless.is_file():
        python = windowless
    return subprocess.list2cmdline([str(python), str(program_dir() / "main.py"), AUTOSTART_FLAG])


class Autostart:
    def __init__(self, command: str, *, key_path: str = RUN_KEY, value_name: str = VALUE_NAME) -> None:
        self.command = command
        self._key_path = key_path
        self._value_name = value_name

    @staticmethod
    def is_supported() -> bool:
        return sys.platform == "win32"

    def current(self) -> str | None:
        """注册表里现在的启动命令；没有时为 None。"""
        if not self.is_supported():
            return None
        import winreg  # noqa: PLC0415 - 只有 Windows 有

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._key_path) as key:
                value, _type = winreg.QueryValueEx(key, self._value_name)
        except FileNotFoundError:
            return None
        except OSError as exc:
            log.warning("读取开机启动设置失败：%s", exc)
            return None
        return str(value)

    def is_enabled(self) -> bool:
        return self.current() is not None

    def is_current(self) -> bool:
        """开着，而且命令指向的就是现在这个程序。"""
        return self.current() == self.command

    def enable(self) -> None:
        if not self.is_supported():
            raise AutostartError("只有 Windows 上可以设置开机启动")
        import winreg  # noqa: PLC0415

        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, self._value_name, 0, winreg.REG_SZ, self.command)
        except OSError as exc:
            raise AutostartError(f"写入开机启动设置失败：{exc}") from exc
        log.info("已开启开机启动：%s", self.command)

    def disable(self) -> None:
        if not self.is_supported():
            return
        import winreg  # noqa: PLC0415

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, self._value_name)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise AutostartError(f"删除开机启动设置失败：{exc}") from exc
        log.info("已关闭开机启动")
