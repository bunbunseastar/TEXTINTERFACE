"""和操作系统打交道的小功能：开机自动启动、只运行一个程序。"""
from __future__ import annotations

import sys
from pathlib import Path


def program_dir() -> Path:
    """程序本身所在的文件夹：打包好的程序是 exe 所在的文件夹，从源代码运行时是项目文件夹（main.py 所在）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]
