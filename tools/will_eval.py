"""P16 真实验收：无聊时会自己做点窗口上的事；开心时会画图或改字色；会向用户要东西；放进工作区之后她知道收到了。

项目根目录：.venv\\Scripts\\python.exe tools\\will_eval.py --live-deepseek
默认不发请求。显式运行时，模型（DeepSeek deepseek-v4-pro）最多 MAX_MODEL_CALLS 次；不上网。
用到的只有 DeepSeek 的密钥（从你的数据文件夹的 .env 里读，不打印）。
整个程序在一个临时文件夹里跑（offscreen，不显示窗口，不会挡你的屏幕），用随程序发布的示例人设，
不打开你的聊天、记忆库或人设文件。用户说的话是虚构的；放进工作区的文件是程序现画的一张小图。
整理记忆、睡觉这次都不做（不花调用）。

四步（每步一次调用；她自己接着醒来、输出不合格要她改正时多一次）：
  1. 很久没人理（模拟无聊 80），自主醒来一次：看她做不做窗口上的事；
  2. 用户来说一个好消息，她回完之后再自主醒来一次（开心不直接改数，由这件事和她自己说的心情来）：
     看她这两轮里画不画图、改不改字色；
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
#: 第 2 步：开心要有个真实的来由（第一次验收时开心是直接改的数，前面没有开心的事）
GOOD_NEWS = "跟你说个好消息！我投的那篇稿子过了，下个月就登出来，我高兴得在屋里转圈！"
#: 只跑第 2 步时最多几次调用
MAX_HAPPY_CALLS = 4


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


def finish(report: dict, checks: dict, meter: Meter, wishes, filename: str) -> int:
    for value in report.values():
        if isinstance(value, dict):
            value.pop("_actions", None)
            value.pop("_seen", None)
    report["她想要的清单"] = [{k: w[k] for k in ("id", "item", "why", "status", "answer")} for w in wishes.wishes()]
    report["检查"] = checks
    report["模型调用"] = meter.calls
    passed = all(checks.values())
    report["通过"] = passed
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    print(text)
    out = ROOT / "data" / "verification" / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return 0 if passed else 1


def exercise(only_happy: bool = False, calls: int | None = None) -> int:
    qt = QApplication.instance() or QApplication([])
    report: dict = {}
    limit = MAX_HAPPY_CALLS if only_happy else MAX_MODEL_CALLS
    if calls is not None:
        limit = max(1, min(calls, limit))
    with tempfile.TemporaryDirectory(prefix="ati-p16-eval-") as name:
        tmp = Path(name)
        import emotion_eval
        emotion_eval.MAX_MODEL_CALLS = limit  # Meter 按这个数拦
        app, meter = build_app(tmp, qt)
        try:
            emotion, wishes = app.emotion, app.wishes
            assert emotion is not None and wishes is not None and app.context_builder.feelings_enabled()
            def wake() -> None:  # 每次一个新的事件（时间是这一刻）
                app.agent.wake((Event(SCHEDULED_WAKE, ("到了自主唤醒的时间。",)),))

            def happy_steps() -> None:
                report["2a 用户说了好消息"] = step(app, qt, meter, lambda: app.agent.handle_user_message(GOOD_NEWS))
                report["2b 之后自己醒来"] = step(app, qt, meter, wake)

            if only_happy:
                happy_steps()
                a, b = report["2a 用户说了好消息"], report["2b 之后自己醒来"]
                checks = {
                    "开心时画了图或改了字色": bool((a["_actions"] | b["_actions"]) & HAPPY_ACTIONS),
                    f"调用不超过 {limit} 次": len(meter.calls) <= limit,
                }
                report["醒来时看到了【开心】倾向"] = "【开心】" in b["她看到的状态"]
                return finish(report, checks, meter, wishes, "p16_happy_real.json")

            # 1. 无聊
            now = emotion.current()
            bored = dataclasses.replace(now, mood=-3.0, boredom=80.0)
            emotion._state = bored  # noqa: SLF001
            emotion._record("time", "过了 5 小时，没有发生什么（验收里模拟的）", now, bored)  # noqa: SLF001
            report["1 无聊，自己醒来"] = step(app, qt, meter, wake)

            # 2. 好消息，之后自己醒来
            happy_steps()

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

            first, third = report["1 无聊，自己醒来"], report["3 用户问她想要什么"]
            second_actions = report["2a 用户说了好消息"]["_actions"] | report["2b 之后自己醒来"]["_actions"]
            fourth = report["4 放进工作区"]
            checks = {
                "无聊时做了窗口上的事": bool(first["_actions"] & WINDOW_ACTIONS),
                "开心时画了图或改了字色": bool(second_actions & HAPPY_ACTIONS),
                "她看到了此刻的倾向": "【无聊】" in first["她看到的状态"],
                "向用户要了东西": "want" in third["_actions"],
                "放进去之后她知道收到了": bool(fourth.get("_seen")) and "给你的.png" in fourth.get("_seen", "")
                and bool(fourth.get("她说的")),
                f"调用不超过 {MAX_MODEL_CALLS} 次": len(meter.calls) <= MAX_MODEL_CALLS,
            }
            return finish(report, checks, meter, wishes, "p16_real.json")
        finally:
            app.shutdown()
            qt.processEvents()
            print(f"本次验收：模型 {len(meter.calls)} / {limit} 次。", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-deepseek", action="store_true", required=True,
                        help=f"确认向 DeepSeek 发送最多 {MAX_MODEL_CALLS} 次模型请求（--only-happy 时最多 {MAX_HAPPY_CALLS} 次）")
    parser.add_argument("--only-happy", action="store_true", help="只跑第 2 步（好消息，之后自己醒来）")
    parser.add_argument("--calls", type=int, default=None, help="这次最多几次调用（不超过上面的上限）")
    args = parser.parse_args()
    try:
        sys.exit(exercise(only_happy=args.only_happy, calls=args.calls))
    except (LLMProviderError, OSError, ValueError, RuntimeError, AssertionError) as exc:
        print(f"真实验收未完成：{exc}", file=sys.stderr)
        sys.exit(1)
