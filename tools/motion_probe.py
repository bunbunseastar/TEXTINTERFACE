"""P18 手感试验：开一个单独的测试窗口（不是她，不调用模型、不读你的数据），你用手按、拖、甩、晃，
控制台打出程序读到的东西和她会看到的「你身上的感觉」。

项目根目录：.venv\\Scripts\\python.exe tools\\motion_probe.py
可选：--weight 0.5（拖着的分量）、--no-glide、--no-heavy、--mid-drag（拖到一半就告诉她）。关掉窗口就结束。

请试：
  1. 在标题栏左边、中间、右边各按住两三秒再松开（不要拖）；
  2. 在四条边、四个角上按住两三秒再松开（会出现调整大小的箭头，不要拖）；
  3. 在文字区、输入框里按住两三秒再松开；
  4. 拖着标题栏慢慢走，再快速一甩松手；
  5. 拖着标题栏左右来回晃。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ati.body.terminal.window import TerminalWindow  # noqa: E402
from ati.settings.manager import AppearanceSection, MotionSection, WindowSection  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weight", type=float, default=MotionSection().drag_weight)
    parser.add_argument("--no-glide", action="store_true")
    parser.add_argument("--no-heavy", action="store_true")
    parser.add_argument("--mid-drag", action="store_true")
    args = parser.parse_args()
    motion = MotionSection(glide=not args.no_glide, heavy_drag=not args.no_heavy, wake_mid_drag=args.mid_drag,
                           drag_weight=max(0.0, min(0.8, args.weight)))
    qt = QApplication.instance() or QApplication(sys.argv)
    window = TerminalWindow(WindowSection(title="P18 手感试验", width=420, height=280), AppearanceSection(),
                            motion=motion)
    window.display.append_text("这是测试窗口，不是她。按、拖、甩、晃，看控制台。")
    started = time.monotonic()

    def stamp() -> str:
        return f"[{time.monotonic() - started:6.1f}s]"

    window.user_window_event.connect(lambda kind, details: print(stamp(), "事件", kind, *details, flush=True))
    original_press = window.touch.frame_press

    def frame_press(region: str, at=None) -> None:
        where = f"（发光点在内容区的 {at[0]:.0%}, {at[1]:.0%}）" if at else ""
        print(stamp(), "读到标题栏/边框按下：", region, where, flush=True)
        original_press(region, at)

    window.touch.frame_press = frame_press
    window.touch.frame_released.connect(lambda region: print(stamp(), "松开：", region, flush=True))
    window._glide.finished.connect(lambda: print(stamp(), "滑完了，停在", window.x(), window.y(), flush=True))
    last = [""]

    def show_feel() -> None:
        text = window.touch.describe_for_model()
        if text != last[0]:
            last[0] = text
            print(stamp(), "她身上的感觉：", (text or "（没有）").replace("\n", " / "), flush=True)

    timer = QTimer()
    timer.timeout.connect(show_feel)
    timer.start(1000)
    window.show()
    print("设置：", motion.model_dump(include={"glide", "heavy_drag", "drag_weight", "wake_mid_drag"}), flush=True)
    return qt.exec()


if __name__ == "__main__":
    sys.exit(main())
