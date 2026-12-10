"""1.19.1 真实验证：她说了去睡、却没带上「去睡」的动作时，程序告诉她一次，看她会不会真的去睡。

项目根目录：.venv/Scripts/python.exe tools/sleep_said_eval.py --live
默认不发请求。加 --rehearse 用按脚本回话的假模型把工具本身走一遍（不联网，不花钱）。
显式运行时用 DeepSeek（deepseek-v4-pro），最多 --calls 次（默认 MAX_MODEL_CALLS）。
密钥从你的数据文件夹的 .env 里读，不打印。整个程序在临时文件夹里跑（offscreen），
用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。不整理记忆、不写日记。

她的状态（很困、精力很低）是程序直接摆好的。两段：
  甲. 很困时用户说自己去忙了：她怎么做全由模型定。可能直接带着动作去睡（那就用不到提醒），
      也可能只说去睡（那程序会告诉她一次，再看她）。用 1–2 次调用。
  乙. 专门走一遍提醒：第一次的输出不是模型给的，是这个工具写的一句只说去睡、不带动作的话
      （测试用，不显示给任何人）；程序看到以后把那段事实告诉真的模型，看它重新输出时带不带动作。用 1 次调用。
检查的是程序这一边：该提醒的时候提醒了，不该提醒的时候没有多调用。
她最后睡没睡，只记下来给你看，不判对错（睡不睡是她自己定的）。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtWidgets import QApplication  # noqa: E402

import emotion_eval  # noqa: E402
from ati.app import AtiApplication  # noqa: E402
from ati.emotion.slumber import GO_TO_SLEEP, ONLY_SAID_NOTE, says_going_to_sleep  # noqa: E402
from ati.llm import LLMProviderError  # noqa: E402
from ati.llm.base import LLMProvider, LLMResponse  # noqa: E402
from ati.settings.manager import AutonomySection, CapabilitiesSection, SettingsManager  # noqa: E402
from ati.settings.secrets import SecretStore  # noqa: E402
from emotion_eval import section, settle  # noqa: E402

MAX_MODEL_CALLS = 4
SPEAKING = ("type_text", "append_text", "shout")
#: 乙段里工具替模型写的第一次输出（只说去睡，不带动作）
ONLY_SAID = json.dumps(
    {"actions": [{"action": "type_text", "params": {"text": "好困。我去睡了。"}}]}, ensure_ascii=False
)


class FirstScripted(LLMProvider):
    """第一次请求不问模型，直接给一段写好的输出；之后的都交给里面的后端。"""

    type_name = "evaluation"

    def __init__(self, inner: LLMProvider, text: str) -> None:
        super().__init__(inner.model)
        self.inner = inner
        self.text = text
        self.used = False
        self.later: list[str] = []
        self._lock = threading.Lock()

    def generate(self, request, cancel=None):
        with self._lock:
            first, self.used = not self.used, True
            if not first:
                self.later.append(request.messages[-1].content if request.messages else "")
        if first:
            return LLMResponse(text=self.text, provider="evaluation", model="scripted")
        return self.inner.generate(request, cancel)


class Rehearsal(LLMProvider):
    """彩排用：按脚本回话，接口和 emotion_eval.Meter 一样（calls、texts）。"""

    type_name = "evaluation"

    def __init__(self, steps: list[str]) -> None:
        super().__init__("rehearsal")
        self.steps = list(steps)
        self.calls: list[dict] = []
        self.texts: list[str] = []

    def generate(self, request, cancel=None):
        if len(self.calls) >= emotion_eval.MAX_MODEL_CALLS:
            raise LLMProviderError("彩排：调用次数用完了", kind="rate_limit")
        self.calls.append({"用途": "彩排"})
        self.texts.append(request.messages[-1].content if request.messages else "")
        text = self.steps.pop(0) if self.steps else json.dumps({"actions": []})
        return LLMResponse(text=text, provider="evaluation", model="rehearsal")


def rehearsal_build(scripts: list[list[str]]):
    """彩排时的 build：不读密钥，不联网。scripts 里每一份给一次 build 用。"""

    def build(tmp: Path, qt: QApplication):
        for name in ("config", "characters", "prompts"):
            shutil.copytree(ROOT / name, tmp / name)
        settings = SettingsManager(tmp).load(user_choices=False)
        settings = dataclasses.replace(settings, app=settings.app.model_copy(update={
            "capabilities": CapabilitiesSection(initial_level="L5"),
            "autonomy": AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60),
        }))
        meter = Rehearsal(scripts.pop(0))
        app = AtiApplication(settings, qt, use_tray=False, secrets=SecretStore(tmp), provider_name="mock")
        app.start()
        app.runner.set_provider(meter)
        app.consolidator.schedule_check = lambda *args, **kwargs: None
        return app, meter

    return build


def put(app, **changes) -> None:
    """把她的状态直接摆成某个样子（验证用；平时这些数是程序按发生的事算出来的）。"""
    feelings = changes.pop("feelings", {})
    service = app.emotion
    state = dataclasses.replace(service.current(), **changes).with_feelings(feelings)
    service._state = service._logged = state  # noqa: SLF001


def spoken(turns) -> list[str]:
    return [
        a.get("params", {}).get("text", "") for t in turns if t.decision is not None
        for a in t.decision.actions if isinstance(a, dict) and a.get("action") in SPEAKING
    ]


def exercise(calls: int, build=emotion_eval.build) -> int:
    qt = QApplication.instance() or QApplication(["sleep-said-eval", "-platform", "offscreen"])
    report: dict = {}
    checks: dict = {}
    used = 0

    # ---- 甲：很困，用户说去忙了 ----
    emotion_eval.MAX_MODEL_CALLS = min(2, calls)
    with tempfile.TemporaryDirectory(prefix="ati-sleep-said-eval-") as name:
        app, meter = build(Path(name), qt)
        try:
            put(app, mood=0.0, energy=12.0, boredom=10.0, feelings={"angry": 0.0, "sad": 5.0, "lonely": 0.0, "drowsy": 90.0})
            before = len(app.conversation.finished_turns())
            app.agent.handle_user_message("我去忙一会儿，你要是困了就不用等我。")
            turns = settle(app, qt, before=before)
            first = meter.texts[0] if meter.texts else ""
            state = section(first, "你现在的状态")
            done = [r.action for t in turns for r in t.results if r.ok]
            reminded = len(meter.texts) >= 2 and meter.texts[1] == ONLY_SAID_NOTE
            said = spoken(turns)
            report["甲 很困（困意 90），用户说去忙了"] = {
                "她说的": said,
                "她做的": done,
                "程序提醒了她（她第一次只说了去睡、没带动作）": reminded,
                "最后她睡着了": app.slumber.asleep,
                "睡觉": app.slumber.describe(),
                "没得到有效回答的原因": [t.failure for t in turns if t.failure],
                "这一段用了几次调用": len(meter.calls),
            }
            checks["甲：很困时她看到困意和「困了」那段"] = "困意 9" in state and "【困了】" in state
            checks["甲：用了去睡的动作就真的睡着了"] = (GO_TO_SLEEP in done) == app.slumber.asleep
            # 没提醒的话，她最后说出来的话里不该有程序认得出的「我要去睡了」而又没睡（那就是该提醒没提醒）
            checks["甲：没有漏掉该提醒的情况"] = reminded or app.slumber.asleep or not says_going_to_sleep(said)
            checks["甲：没提醒就只调用一次，提醒了是两次"] = len(meter.calls) == (2 if reminded else 1)
            used += len(meter.calls)
            report["甲 的模型调用"] = meter.calls
        finally:
            app.shutdown()
            qt.processEvents()

    # ---- 乙：专门走一遍提醒 ----
    if calls - used >= 1:
        emotion_eval.MAX_MODEL_CALLS = 1
        with tempfile.TemporaryDirectory(prefix="ati-sleep-said-eval-") as name:
            app, meter = build(Path(name), qt)
            try:
                wrapper = FirstScripted(meter, ONLY_SAID)
                app.runner.set_provider(wrapper)
                put(app, mood=0.0, energy=12.0, boredom=10.0, feelings={"angry": 0.0, "sad": 5.0, "lonely": 0.0, "drowsy": 90.0})
                before = len(app.conversation.finished_turns())
                app.agent.handle_user_message("不早了。")
                turns = settle(app, qt, before=before)
                done = [r.action for t in turns for r in t.results if r.ok]
                told = bool(wrapper.later) and wrapper.later[0] == ONLY_SAID_NOTE
                report["乙 第一次只说了去睡（工具写的），程序告诉她以后"] = {
                    "工具替她写的第一次输出": "好困。我去睡了。（没有动作）",
                    "程序把那段事实告诉了她": told,
                    "她重新输出时说的": spoken(turns),
                    "她重新输出时做的": done,
                    "她带上了去睡的动作": GO_TO_SLEEP in done,
                    "最后她睡着了": app.slumber.asleep,
                    "睡觉": app.slumber.describe(),
                    "没得到有效回答的原因": [t.failure for t in turns if t.failure],
                    "这一段用了几次真的调用": len(meter.calls),
                }
                checks["乙：程序把那段事实告诉了她"] = told
                checks["乙：只多问了一次"] = len(meter.calls) == 1
                checks["乙：带了动作就睡着，没带就没睡（程序不替她睡）"] = (GO_TO_SLEEP in done) == app.slumber.asleep
                used += len(meter.calls)
                report["乙 的模型调用"] = meter.calls
            finally:
                app.shutdown()
                qt.processEvents()

    checks[f"调用不超过 {calls} 次"] = used <= calls
    print(f"本次验证：模型调用 {used} / {calls} 次。", flush=True)
    report["检查"] = checks
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if all(checks.values()) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="真的调用 DeepSeek")
    parser.add_argument("--rehearse", action="store_true", help="用假模型把工具走一遍（不联网）")
    parser.add_argument("--calls", type=int, default=MAX_MODEL_CALLS)
    args = parser.parse_args()
    if args.rehearse:
        say = lambda text, *more: json.dumps(  # noqa: E731
            {"actions": [{"action": "type_text", "params": {"text": text}}, *more]}, ensure_ascii=False)
        sleep = {"action": GO_TO_SLEEP, "params": {"minutes": 30}}
        scripts = [
            [say("[彩排] 嗯，我去睡了。"), say("[彩排] 嗯，我去睡了。", sleep)],  # 甲：只说 → 被告诉 → 带上动作
            [say("[彩排] 好困。我去睡了。", sleep)],                                # 乙：被告诉以后带上动作
        ]
        return exercise(MAX_MODEL_CALLS, build=rehearsal_build(scripts))
    if not args.live:
        print("不发请求。彩排：加 --rehearse；真的跑：加 --live（最多 %d 次 DeepSeek 调用）" % args.calls)
        return 0
    return exercise(max(1, min(args.calls, 30)))


if __name__ == "__main__":
    raise SystemExit(main())
