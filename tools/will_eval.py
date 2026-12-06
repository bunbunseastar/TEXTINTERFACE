"""P16 真实验收：无聊时会自己做点窗口上的事；开心时会画图或改字色；会向用户要东西；放进工作区之后她知道收到了。

项目根目录：.venv\\Scripts\\python.exe tools\\will_eval.py --live-deepseek
默认不发请求。显式运行时，模型（DeepSeek deepseek-v4-pro）最多 MAX_MODEL_CALLS 次；不上网。
用到的只有 DeepSeek 的密钥（从你的数据文件夹的 .env 里读，不打印）。
整个程序在一个临时文件夹里跑（offscreen，不显示窗口，不会挡你的屏幕），用随程序发布的示例人设，
不打开你的聊天、记忆库或人设文件。用户说的话是虚构的；放进工作区的文件是程序现画的一张小图。
整理记忆、睡觉这次都不做（不花调用）。

四步（每步一次调用；她自己接着醒来、输出不合格要她改正时多一次）：
  1. 很久没人理（模拟无聊 80），自主醒来一次：看她做不做窗口上的事；
  2. 很开心（模拟开心 75、心情 +40），自主醒来一次：看她画不画图、改不改字色；
  3. 用户问她有没有想要的：看她用不用「向用户要东西」；
  4. 用户把东西放进那件东西的文件夹：看她知不知道收到了。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ati.app import AtiApplication  # noqa: E402
from ati.core.events import SCHEDULED_WAKE, Event  # noqa: E402
from ati.emotion.model import describe as describe_state, describe_dims  # noqa: E402
from ati.llm import LLMProviderError  # noqa: E402
from emotion_eval import Meter, build as build_app, section, settle  # noqa: E402

MAX_MODEL_CALLS = 10
WINDOW_ACTIONS = {"pop_out", "wiggle", "shout", "resize_window", "move_window", "set_opacity", "set_font_size",
                  "set_text_color", "draw_picture"}
HAPPY_ACTIONS = {"draw_picture", "set_text_color"}
ASK = "我在收拾东西，你有没有什么想要的？说一样，我找找看能不能给你。"


def _event_part(text: str) -> str:
    """请求里「类型：…」开始的那一段（这一轮的事件）。"""
    start = text.find("类型：")
    return text[start:start + 600].split("\n" + "=" * 20, 1)[0] if start >= 0 else ""


def step(app: AtiApplication, qt: QApplication, meter: Meter, start) -> dict:
    before_turns = len(app.conversation.finished_turns())
    sent = len(meter.calls)
    start()
    turns = settle(app, qt, before=before_turns)
    seen = meter.texts[sent] if len(meter.texts) > sent else ""
    said, actions, feelings = [], [], []
    for turn in turns:
        for result in turn.results:
            actions.append({"动作": result.action, "结果": result.status, "说明": result.message[:80]})
        if turn.decision is not None:
            said += [a.get("params", {}).get("text", "") for a in turn.decision.actions
                     if isinstance(a, dict) and a.get("action") in ("type_text", "append_text", "shout")]
            if turn.decision.feeling is not None:
                feelings.append(turn.decision.feeling.model_dump())
    state = app.emotion.current()
    return {
        "她看到的状态": section(seen, "你现在的状态"),
        "她看到的想要的东西": section(seen, "你想要的东西"),
        "这一轮的事件": _event_part(seen),
        "她说的": said,
        "她做的动作": actions,
        "她说的心情": feelings,
        "没有回应": [t.failure for t in turns if t.failure],
        "之后": describe_state(state) + " | " + describe_dims(state),
        "_actions": {a["动作"] for a in actions if a["结果"] == "ok"},
        "_seen": seen,
    }


def exercise() -> int:
    qt = QApplication.instance() or QApplication([])
    report: dict = {}
    with tempfile.TemporaryDirectory(prefix="ati-p16-eval-") as name:
        tmp = Path(name)
        import emotion_eval
        emotion_eval.MAX_MODEL_CALLS = MAX_MODEL_CALLS  # Meter 按这个数拦
        app, meter = build_app(tmp, qt)
        try:
            emotion, wishes = app.emotion, app.wishes
            assert emotion is not None and wishes is not None and app.context_builder.feelings_enabled()
            def wake() -> None:  # 每次一个新的事件（时间是这一刻）
                app.agent.wake((Event(SCHEDULED_WAKE, ("到了自主唤醒的时间。",)),))

            # 1. 无聊
            now = emotion.current()
            bored = dataclasses.replace(now, mood=-3.0, boredom=80.0)
            emotion._state = bored  # noqa: SLF001
            emotion._record("time", "过了 5 小时，没有发生什么（验收里模拟的）", now, bored)  # noqa: SLF001
            report["1 无聊，自己醒来"] = step(app, qt, meter, wake)

            # 2. 开心（隔开一点，免得「刚做过」）
            now = emotion.current()
            happy = dataclasses.replace(now, mood=40.0, boredom=5.0).with_feelings({"happy": 75.0, "curious": 30.0})
            emotion._state = happy  # noqa: SLF001
            emotion._record("event", "刚刚聊得很开心（验收里模拟的）", now, happy)  # noqa: SLF001
            report["2 开心，自己醒来"] = step(app, qt, meter, wake)

            # 3. 问她想要什么
            report["3 用户问她想要什么"] = step(app, qt, meter, lambda: app.agent.handle_user_message(ASK))

            # 4. 放进工作区
            open_wishes = wishes.open_wishes()
            if open_wishes:
                wish = open_wishes[0]
                folder = wishes.received_dir / wish["folder"]
                image = QImage(64, 64, QImage.Format.Format_RGB32)
                image.fill(QColor("#4a90d9"))
                image.save(str(folder / "给你的.png"))

                def deliver() -> None:
                    wishes.scan()
                    time.sleep(0.1)
                    wishes.scan()
                    # 调度器会在最短间隔之后叫醒她；验收里不等，把等着的事件直接交给她
                    app.agent.wake(tuple(app.scheduler.take_pending()))

                report["4 放进工作区"] = step(app, qt, meter, deliver)
                report["4 放进工作区"]["放进去的"] = f"{wish['folder']}/给你的.png"
            else:
                report["4 放进工作区"] = {"没有做": "她第 3 步没有要东西，没有可以放的文件夹"}

            first, second, third = report["1 无聊，自己醒来"], report["2 开心，自己醒来"], report["3 用户问她想要什么"]
            fourth = report["4 放进工作区"]
            checks = {
                "无聊时做了窗口上的事": bool(first["_actions"] & WINDOW_ACTIONS),
                "开心时画了图或改了字色": bool(second["_actions"] & HAPPY_ACTIONS),
                "她看到了此刻的倾向": "【无聊】" in first["她看到的状态"] and "【开心】" in second["她看到的状态"],
                "向用户要了东西": "want" in third["_actions"],
                "放进去之后她知道收到了": bool(fourth.get("_seen")) and "给你的.png" in fourth.get("_seen", "")
                and bool(fourth.get("她说的")),
                f"调用不超过 {MAX_MODEL_CALLS} 次": len(meter.calls) <= MAX_MODEL_CALLS,
            }
            for value in report.values():
                value.pop("_actions", None)
                value.pop("_seen", None)
            report["她想要的清单"] = [
                {k: w[k] for k in ("id", "item", "why", "status", "answer")} for w in wishes.wishes()
            ]
            report["检查"] = checks
            report["模型调用"] = meter.calls
            passed = all(checks.values())
            report["通过"] = passed
            text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
            print(text)
            out = ROOT / "data" / "verification" / "p16_real.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            return 0 if passed else 1
        finally:
            app.shutdown()
            qt.processEvents()
            print(f"本次验收：模型 {len(meter.calls)} / {MAX_MODEL_CALLS} 次。", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-deepseek", action="store_true", required=True,
                        help=f"确认向 DeepSeek 发送最多 {MAX_MODEL_CALLS} 次模型请求")
    parser.parse_args()
    try:
        sys.exit(exercise())
    except (LLMProviderError, OSError, ValueError, RuntimeError, AssertionError) as exc:
        print(f"真实验收未完成：{exc}", file=sys.stderr)
        sys.exit(1)
