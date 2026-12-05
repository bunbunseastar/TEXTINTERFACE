"""ATI 启动入口。

用法:
    python main.py                # 启动程序
    python main.py --smoke-test   # 启动后自动退出，用于验证能否正常启动和退出
"""
from __future__ import annotations

import sys
from pathlib import Path

# 允许在未执行 `pip install -e .` 的情况下直接运行。
_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from ati.app import main  # noqa: E402

if __name__ == "__main__":
    main()
