"""P18 真实验收：被按住、被晃、被拖着走的时候，她看到的「你身上的感觉」和她自己的反应。

项目根目录：.venv\\Scripts\\python.exe tools\\motion_eval.py --live
默认不发请求。显式运行时用 DeepSeek（deepseek-v4-pro），最多 --calls 次（默认 MAX_MODEL_CALLS）。
密钥从你的数据文件夹的 .env 里读，不打印。整个程序在一个临时文件夹里跑（offscreen），
用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。不整理记忆、不睡觉。

按、晃、拖是程序模拟的（时间也是模拟的），手感要用 tools\\motion_probe.py 亲手试。
步骤：
  1. 按住标题栏左边 4 秒再松开；
  2. 过 10 秒，拖着窗口左右晃 5 下；
  3. 过 20 秒，拖着窗口走了 4 秒还没松手（「拖到一半就叫醒她」打开）。
每一步记下她看到的「你身上的感觉」和她做了什么、说了什么。她怎么反应由她自己决定，不判对错；
检查的是：每一步都叫醒了她、她看到了身上的感觉、感觉的说法对得上发生的事、没有坐标和数字。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtWidgets import QApplication  # noqa: E402

import emotion_eval  # noqa: E402
from ati.core.events import WINDOW_DRAGGING, WINDOW_SHAKEN  # noqa: E402
from emotion_eval import build as build_app, section, settle  # noqa: E402

MAX_MODEL_CALLS = 8


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def exercise(calls: int) -> int:
    qt = QApplication.instance() or QApplication(["motion-eval", "-platform", "offscreen"])
    emotion_eval.MAX_MODEL_CALLS = calls
    report: dict = {}
    checks: dict = {}
    with tempfile.TemporaryDirectory(prefix="ati-motion-eval-") as name:
        app, meter = build_app(Path(name), qt)
        try:
            window = app.body.window
            clock = Clock()
            window.touch._clock = clock
            window.touch.feel.clock = clock
            window.touch.button = None
            app.save_motion_settings(app.motion_settings.model_copy(update={"wake_mid_drag": True}))

            def step(title: str, act) -> dict:
                before = len(app.conversation.finished_turns())
                sent = len(meter.calls)
                act()
                turns = settle(app, qt, before=before)
                seen = section(meter.texts[sent], "你身上的感觉") if len(meter.texts) > sent else ""
                said = [
                    a.get("params", {}).get("text", "") for t in turns if t.decision is not None
                    for a in t.decision.actions if isinstance(a, dict) and a.get("action") in ("type_text", "append_text", "shout")
                ]
                row = {
                    "叫醒的原因": [t.event for t in turns],
                    "她看到的身上的感觉": seen,
                    "她做的": [r.action for t in turns for r in t.results],
                    "她说的": said,
                    "她自己说的心情": [t.decision.feeling for t in turns if t.decision is not None and t.decision.feeling],
                }
                report[title] = row
                return row

            def press() -> None:
                window.touch._button_down = lambda: True
                window.touch.frame_press("title_left")
                clock.now += 4
                window.touch._button_down = lambda: False
                window.touch._check_button()

            pressed = step("1 按住标题栏左边 4 秒", press)

            def shake() -> None:
                clock.now += 10
                window.touch.feel.dragged(1400, 1.5)
                window.touch.feel.shaken(5)
                window.user_window_event.emit(WINDOW_SHAKEN, ("用户拖着窗口左右来回晃了 5 下，晃了 2 秒。",))

            shaken = step("2 被晃", shake)

            def dragging() -> None:
                clock.now += 20
                window.touch.feel.press("title_middle")
                clock.now += 4
                window.touch.feel.dragged(600, 4.0)
                window.user_window_event.emit(WINDOW_DRAGGING, ("用户拖着你的窗口走了 4 秒，还没松手。",))

            dragged = step("3 被拖着走", dragging)

            def has_numbers(text: str) -> bool:
                return any(word in text for word in ("0.", "像素", "牛顿", "坐标"))

            checks["每一步都叫醒了她"] = all(row["叫醒的原因"] for row in (pressed, shaken, dragged))
            checks["按住后她感觉到标题栏左边"] = "标题栏左边" in pressed["她看到的身上的感觉"]
            checks["晃过之后她感觉到晕"] = "晕" in shaken["她看到的身上的感觉"]
            checks["拖着走时她感觉到被按着、被拖"] = (
                "正被按着" in dragged["她看到的身上的感觉"] and "拖" in dragged["她看到的身上的感觉"]
            )
            checks["感觉里没有数值和坐标"] = not any(
                has_numbers(row["她看到的身上的感觉"]) for row in (pressed, shaken, dragged)
            )
            checks[f"调用不超过 {calls} 次"] = len(meter.calls) <= calls
            report["模型调用"] = meter.calls
        finally:
            app.shutdown()
            qt.processEvents()
            print(f"本次验收：DeepSeek {len(meter.calls)} / {calls} 次。", flush=True)
    report["检查"] = checks
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if all(checks.values()) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="真的调用 DeepSeek")
    parser.add_argument("--calls", type=int, default=MAX_MODEL_CALLS)
    args = parser.parse_args()
    if not args.live:
        print("不发请求。真的跑：加 --live（最多 %d 次 DeepSeek 调用）" % args.calls)
        return 0
    return exercise(min(args.calls, MAX_MODEL_CALLS))


if __name__ == "__main__":
    sys.exit(main())
