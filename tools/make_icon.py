"""把程序图标（代码里画的 ">_"）存成 Windows 的 .ico 文件，给打包用。

    python tools/make_icon.py <输出路径>

.ico 里放 16 到 256 像素的几种尺寸（每种都是 PNG 数据），资源管理器和任务栏按需要挑选。
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from PySide6.QtCore import QBuffer, QByteArray, QIODevice  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ati.body.terminal.tray import draw_icon_pixmap  # noqa: E402

SIZES = (16, 24, 32, 48, 64, 128, 256)


def png_bytes(size: int) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    draw_icon_pixmap(size).save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def build_ico(images: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    payload = b""
    for size, png in images:
        side = 0 if size >= 256 else size  # 256 在目录里写成 0
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(png), offset + len(payload))
        payload += png
    return header + entries + payload


def main(argv: list[str]) -> int:
    target = Path(argv[1]) if len(argv) > 1 else Path("build") / "ati.ico"
    _app = QApplication.instance() or QApplication([])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(build_ico([(size, png_bytes(size)) for size in SIZES]))
    print(f"图标已生成：{target}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
