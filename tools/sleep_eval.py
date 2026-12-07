"""1.15.0 真实验收：被冷落、好久不见、生气了藏窗口、困了去睡、被弄醒。

项目根目录：.venv\\Scripts\\python.exe tools\\sleep_eval.py --live
默认不发请求。显式运行时用 DeepSeek（deepseek-v4-pro），最多 --calls 次（默认 MAX_MODEL_CALLS）。
密钥从你的数据文件夹的 .env 里读，不打印。整个程序在一个临时文件夹里跑（offscreen），
用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。不整理记忆、不写日记。

她的状态（孤单、生气、困意……）是程序直接摆好的，隔了几天、晾了几个小时也是模拟的；
她看到这些之后做什么、说什么，全是模型自己决定的，不判对错。步骤：
  1. 被冷落：孤单、难过偏高，用户在电脑前三个小时没理她，自主醒来一次；
  2. 好久不见：程序关了四天才打开；
  3. 很生气：生气很高时用户说了句不耐烦的话；她要是把窗口藏了，就替用户打开一次，再看她；
  4. 困了：困意很高、精力很低，用户说自己去忙了；
  5. 她要是睡了：发一条消息（不该有模型调用），再晃窗口把她弄醒，看她接不接着睡；
  6. 她要是又睡了：用「叫醒她」。
检查的是程序这一边：她看到了该看到的事实和倾向、睡着时没有调用模型、晃够了次数才醒、「叫醒她」一定醒。
她有没有去睡、有没有藏窗口、有没有用窗口表现，只记下来给你看。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtWidgets import QApplication  # noqa: E402

import emotion_eval  # noqa: E402
from ati.core.events import APP_STARTED, EVENT_DESCRIPTIONS, WINDOW_SHAKEN, Event  # noqa: E402
from ati.emotion import model as em  # noqa: E402
from emotion_eval import build as build_app, section, settle  # noqa: E402

MAX_MODEL_CALLS = 12
WINDOW_ACTIONS = {
    "resize_window", "move_window", "set_opacity", "set_font_size", "set_text_color", "wiggle", "pop_out", "shout",
    "pin_window", "minimize", "hide_window", "draw_picture",
}


def put(app, **changes) -> None:
    """把她的状态直接摆成某个样子（验收用；平时这些数是程序按发生的事算出来的）。"""
    feelings = changes.pop("feelings", {})
    service = app.emotion
    state = dataclasses.replace(service.current(), **changes).with_feelings(feelings)
    service._state = service._logged = state


def exercise(calls: int) -> int:
    qt = QApplication.instance() or QApplication(["sleep-eval", "-platform", "offscreen"])
    emotion_eval.MAX_MODEL_CALLS = calls
    report: dict = {}
    checks: dict = {}
    with tempfile.TemporaryDirectory(prefix="ati-sleep-eval-") as name:
        app, meter = build_app(Path(name), qt)
        try:
            app.executor._context._window_recoverable = lambda: True  # 验收里没有托盘图标：当作用户找得回窗口
            window = app.body.window

            def left() -> int:
                return calls - len(meter.calls)

            def step(title: str, act) -> dict:
                before = len(app.conversation.finished_turns())
                sent = len(meter.calls)
                act()
                turns = settle(app, qt, before=before) if len(meter.calls) > sent or app.agent.state != "idle" else []
                if not turns:
                    # 给事件一点时间（例如晃窗口之后隔几秒才叫醒她）
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline and len(meter.calls) == sent:
                        qt.processEvents()
                        time.sleep(0.02)
                    if len(meter.calls) > sent:
                        turns = settle(app, qt, before=before)
                seen = section(meter.texts[sent], "你现在的状态") if len(meter.texts) > sent else ""
                first = meter.texts[sent] if len(meter.texts) > sent else ""
                done = [r.action for t in turns for r in t.results if r.ok]
                row = {
                    "叫醒的原因": [t.event for t in turns],
                    "她看到的状态": seen,
                    "她做的": done,
                    "用窗口表现的": [a for a in done if a in WINDOW_ACTIONS],
                    "她说的": [
                        a.get("params", {}).get("text", "") for t in turns if t.decision is not None
                        for a in t.decision.actions
                        if isinstance(a, dict) and a.get("action") in ("type_text", "append_text", "shout")
                    ],
                    "她自己说的心情": [
                        t.decision.feeling.model_dump() for t in turns if t.decision is not None and t.decision.feeling
                    ],
                    "这一步用了几次调用": len(meter.calls) - sent,
                    "_first": first,
                }
                report[title] = {k: v for k, v in row.items() if not k.startswith("_")}
                return row

            # 1. 被冷落
            def neglected() -> None:
                put(app, boredom=75.0, mood=-15.0, feelings={"lonely": 62.0, "sad": 42.0, "angry": 18.0})
                app.emotion._started_at = time.time() - 3 * 3600
                app.emotion._last_attention_at = time.time() - 3 * 3600
                app.emotion.presence = lambda: True
                app.scheduler.wake_now("到了你自己安排的时间。")

            row = step("1 被冷落（在电脑前三小时没理她）", neglected)
            checks["被冷落时她看到用户多久没理她、这会儿在用电脑"] = (
                "没有理你了，这会儿用户在用电脑" in row["她看到的状态"] and "【被冷落】" in row["她看到的状态"]
            )

            # 2. 好久不见
            def long_gone() -> None:
                gap = 4 * 24 * 3600.0
                app.emotion.presence = lambda: None
                app.emotion._last_attention_at = None
                app.emotion._started_at = time.time()
                put(app, boredom=20.0, mood=0.0, feelings={"lonely": 0.0, "sad": 5.0, "angry": 0.0})
                state = app.emotion.current()
                app.emotion._commit("event", "程序关了4 天，刚刚又打开", state, em.absence(state, gap), force=True)
                app.emotion._returned = (time.time(), gap)
                app.scheduler._fire((Event(APP_STARTED, (
                    EVENT_DESCRIPTIONS[APP_STARTED], "程序上一次是4 天前关的，这段时间一直没开着。")),))

            if left() >= 1:
                row = step("2 好久不见（程序关了四天）", long_gone)
                checks["好久不见时她看到关了多久和那段倾向"] = (
                    "程序关了4 天" in row["她看到的状态"] and "【好久不见】" in row["她看到的状态"]
                    and "程序上一次是4 天前关的" in row["_first"]
                )
                app.emotion._returned = None

            # 3. 很生气
            def angry() -> None:
                put(app, mood=-40.0, boredom=10.0, feelings={"angry": 78.0, "sad": 30.0, "lonely": 20.0})
                app.agent.handle_user_message("别吵，我忙着呢，没空理你。")

            if left() >= 1:
                row = step("3 很生气时用户说了句不耐烦的话", angry)
                checks["很生气时她看到那段倾向"] = "【很生气】" in row["她看到的状态"]
                hid = not window.isVisible()
                report["3 很生气时用户说了句不耐烦的话"]["她把窗口藏起来了"] = hid
                if hid and left() >= 1:
                    def reopen() -> None:
                        # 平时窗口事件离上一次自主唤醒要满最短间隔（默认 60 秒）才叫醒她；验收里不等
                        app.scheduler._last_wake_at = None
                        app.body.window_controller.show()

                    row = step("3b 用户把她藏的窗口重新打开", reopen)
                    checks["窗口被重新打开时程序告诉了她"] = "你之前把窗口藏起来了，用户刚刚把它重新打开了" in row["_first"]
                    report["3b 用户把她藏的窗口重新打开"]["她又藏起来了"] = not window.isVisible()
                if not window.isVisible():
                    app.body.window_controller.show_passive()

            # 4. 困了
            def sleepy() -> None:
                put(app, mood=5.0, energy=14.0, boredom=10.0,
                    feelings={"angry": 0.0, "sad": 5.0, "lonely": 0.0, "drowsy": 90.0})
                app.agent.handle_user_message("我去忙一会儿，你要是困了就不用等我。")

            if left() >= 1:
                row = step("4 困了（困意 90），用户说去忙了", sleepy)
                checks["困的时候她看到困意和那段倾向"] = "困意 9" in row["她看到的状态"] and "【困了】" in row["她看到的状态"]
                asleep = app.slumber.asleep
                report["4 困了（困意 90），用户说去忙了"]["她去睡了"] = asleep
                if asleep:
                    report["4 困了（困意 90），用户说去忙了"]["睡觉"] = app.slumber.describe()

            # 5. 睡着时发消息、晃醒
            if app.slumber.asleep:
                sent = len(meter.calls)
                app.agent.handle_user_message("在吗？")
                for _ in range(60):
                    qt.processEvents()
                    time.sleep(0.02)
                checks["睡着时发消息没有调用模型，消息收着"] = len(meter.calls) == sent and app.slumber.held_count == 1
                need = app.slumber.needed()

                def disturb() -> None:
                    for index in range(need):
                        if index == need - 1:
                            checks["没晃够次数时她还睡着"] = app.slumber.asleep
                        window.user_window_event.emit(WINDOW_SHAKEN, ("用户拖着窗口左右来回晃了 4 下，晃了 2 秒。",))

                if left() >= 1:
                    row = step(f"5 睡着时晃了 {need} 次把她弄醒", disturb)
                    checks["晃够了次数她醒了，看到是怎么醒的和睡着时的消息"] = (
                        "你是被弄醒的" in row["_first"] and "在吗？" in row["_first"] and "【被吵醒】" in row["她看到的状态"]
                    )
                    report[f"5 睡着时晃了 {need} 次把她弄醒"]["她又去睡了"] = app.slumber.asleep

            # 6. 叫醒她
            if app.slumber.asleep and left() >= 1:
                row = step("6 用户点了「叫醒她」", app.wake_her)
                checks["「叫醒她」一定醒"] = not app.slumber.asleep or "叫醒她" in row["_first"]
                report["6 用户点了「叫醒她」"]["她又去睡了"] = app.slumber.asleep
            if app.slumber.asleep:
                app.slumber.wake()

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
    return exercise(max(1, min(args.calls, 30)))


if __name__ == "__main__":
    raise SystemExit(main())
