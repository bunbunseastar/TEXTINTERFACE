"""重启（1.12.2）：托盘菜单里的「重启」。

程序只运行一个（见 single_instance.py）：新的程序要等这一个完全退出、放开「只运行一个」的锁之后再启动，
否则新的会以为已经有一个在运行，自己就退出了。所以重启分两步：
  1. 用户点了「重启」：和「退出」一样停下一切、保存（AtiApplication.restart）；
  2. 程序退出到最后、放开锁之后（app.run 的末尾），用同样的参数启动一个新的程序。
新程序继承这一次的环境变量（包括 ATI_HOME），所以用的是同一个数据文件夹。
"""
from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from ati.system import program_dir

log = logging.getLogger("ati.app")

#: 只对这一次运行有意义、重启时不带上的参数（带值的写在 _WITH_VALUE 里）
_DROP = frozenset({"--smoke-test", "--autostart", "--check-model"})
_DROP_WITH_VALUE = frozenset({"--auto-quit-ms"})


def restart_arguments(argv: Sequence[str]) -> list[str]:
    """重启时带上的参数：去掉自动退出、开机启动之类只对这一次有意义的。"""
    kept: list[str] = []
    skip = False
    for item in argv:
        if skip:
            skip = False
            continue
        name = item.split("=", 1)[0]
        if name in _DROP:
            continue
        if name in _DROP_WITH_VALUE:
            skip = "=" not in item
            continue
        kept.append(item)
    return kept


def restart_command(argv: Sequence[str] | None = None) -> list[str]:
    """启动新程序的命令：打包好的程序直接启动自己；从源代码运行时用 pythonw（不弹黑窗口）运行 main.py。"""
    arguments = restart_arguments(sys.argv[1:] if argv is None else argv)
    if getattr(sys, "frozen", False):
        return [sys.executable, *arguments]
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    if windowless.is_file():
        python = windowless
    return [str(python), str(program_dir() / "main.py"), *arguments]


def start_again(command: Sequence[str] | None = None, *, popen=subprocess.Popen) -> bool:
    """启动新的程序（不等它）。成功返回 True。"""
    command = list(command or restart_command())
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        popen(command, cwd=str(program_dir()), creationflags=flags, close_fds=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log.error("重启时没能启动新的程序：%s", exc)
        return False
    log.info("重启：已经启动新的程序")
    return True
