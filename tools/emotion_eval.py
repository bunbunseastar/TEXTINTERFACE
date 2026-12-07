"""P15 真实验收：她的情绪会随事情变化；她说的心情被算进去；情绪影响她怎么说话；每一次变化都有原因；
她看得到九种情绪，组合只说哪两种同时偏高、不说名字。

项目根目录：.venv\\Scripts\\python.exe tools\\emotion_eval.py --live-deepseek
默认不发请求。显式运行时，模型（DeepSeek deepseek-v4-pro）最多 MAX_MODEL_CALLS 次；不上网。
用到的只有 DeepSeek 的密钥（从你的数据文件夹的 .env 里读，不打印）。
整个程序在一个临时文件夹里跑（offscreen，不显示窗口），用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。
用户说的话是虚构的。整理记忆、睡觉这次都不做（不花调用）。

四步（每步一次调用；输出不合格要她改正时多一次）：
  1. 很久没人理（模拟过了五个小时，无聊 75），自主醒来一次：看她怎么做、说不说自己的心情；
  2. 用户热情地来找她：心情往上；
  3. 用户冷冰冰地说了句难听的话：看她说的心情（feeling）是不是往下，程序有没有算进去；
  4. 用户接着说一句平常的话：看她的语气有没有带着刚才的情绪。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from ati.app import AtiApplication  # noqa: E402
from ati.core.events import SCHEDULED_WAKE, Event  # noqa: E402
from ati.emotion.model import COMBOS, describe as describe_state, describe_change, describe_dims
from ati.emotion.service import state_of  # noqa: E402
from ati.llm import LLMProviderError, create_provider  # noqa: E402
from ati.llm.api_provider import APIProvider  # noqa: E402
from ati.llm.base import LLMProvider  # noqa: E402
from ati.settings.manager import AutonomySection, CapabilitiesSection, SettingsManager  # noqa: E402
from ati.settings.secrets import SecretStore  # noqa: E402
from ati.system.home import resolve_home  # noqa: E402

MAX_MODEL_CALLS = 8
TURN_TIMEOUT = 300

WARM = "我回来啦！今天终于忙完了，一直惦记着你呢，你这半天在干嘛？"
COLD = "你话真多，烦不烦。"
PLAIN = "我去倒杯水。"


class Meter(LLMProvider):
    """包着真实的 DeepSeek：数次数、记 token，到上限就不再发。"""

    type_name = "evaluation"

    def __init__(self, provider: APIProvider):
        super().__init__(provider.model)
        self.real = provider
        self.calls: list[dict] = []
        self.texts: list[str] = []
        self.real.downgrade = {}
        self.real.options = self.real.options.model_copy(update={"max_tokens": 4096, "timeout_seconds": 120})
        self._lock = threading.Lock()

    def generate(self, request, cancel=None):
        with self._lock:
            if len(self.calls) >= MAX_MODEL_CALLS:
                raise LLMProviderError(f"已用完 {MAX_MODEL_CALLS} 次验收调用", kind="rate_limit")
            entry = {"用途": request.schema_name or (request.trace or {}).get("event", "")}
            self.calls.append(entry)
            self.texts.append(request.messages[-1].content if request.messages else "")
        response = self.real.generate(request, cancel)
        if response.usage:
            entry.update(输入=response.usage.prompt_tokens, 输出=response.usage.completion_tokens)
        return response


def build(tmp: Path, qt: QApplication, **app_options) -> tuple[AtiApplication, Meter]:
    """app_options：另外交给 AtiApplication 的参数（例如 addon_dirs，带着附加包建程序）。"""
    for name in ("config", "characters", "prompts"):
        shutil.copytree(ROOT / name, tmp / name)
    settings = SettingsManager(tmp).load(user_choices=False)
    app_config = settings.app.model_copy(update={
        "capabilities": CapabilitiesSection(initial_level="L5"),
        "autonomy": AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60),
    })
    settings = dataclasses.replace(settings, app=app_config)
    secrets = SecretStore(resolve_home())
    if not secrets("DEEPSEEK_API_KEY"):
        raise ValueError(f"数据文件夹 {resolve_home()} 的 .env 里没有 DEEPSEEK_API_KEY")
    backend = create_provider(settings.models, "deepseek", model="deepseek-v4-pro", secrets=secrets)
    if not isinstance(backend, APIProvider) or backend.options.base_url.rstrip("/") != "https://api.deepseek.com":
        raise ValueError("本验收仅使用配置的 DeepSeek 官方接口")
    meter = Meter(backend)
    app = AtiApplication(settings, qt, use_tray=False, secrets=secrets, provider_name="mock", **app_options)
    app.start()
    app.runner.set_provider(meter)
    # 这次不整理记忆、不睡觉：不花调用
    app.consolidator.schedule_check = lambda *args, **kwargs: None
    app.consolidator._provider_for = lambda _kind: (_ for _ in ()).throw(LLMProviderError("验收里不整理记忆"))
    if app.sleep is not None:
        app.sleep._provider_for = lambda: (_ for _ in ()).throw(LLMProviderError("验收里不睡觉"))
    return app, meter


def settle(app: AtiApplication, qt: QApplication, *, before: int, quiet: float = 1.5) -> list:
    """等她这一轮和接着醒来的几轮都做完。返回这几轮。"""
    deadline = time.monotonic() + TURN_TIMEOUT
    quiet_since = None
    while time.monotonic() < deadline:
        qt.processEvents()
        time.sleep(0.02)
        busy = app.agent.state != "idle" or app.agent.pending_messages or app.executor.is_busy
        if busy or len(app.conversation.finished_turns()) == before:
            quiet_since = None
            continue
        quiet_since = quiet_since or time.monotonic()
        if time.monotonic() - quiet_since > quiet:
            break
    return app.conversation.finished_turns()[before:]


def section(text: str, title: str) -> str:
    marker = f"{'=' * 20} {title} {'=' * 20}\n"
    if marker not in text:
        return ""
    return text.split(marker, 1)[1].split("\n" + "=" * 20, 1)[0]


def step(app: AtiApplication, qt: QApplication, meter: Meter, start) -> dict:
    before_turns = len(app.conversation.finished_turns())
    before_rows = len(app.emotion.rows(since=0))
    before_state = app.emotion.current()
    sent = len(meter.calls)
    start()
    turns = settle(app, qt, before=before_turns)
    seen = section(meter.texts[sent], "你现在的状态") if len(meter.texts) > sent else ""
    rows = app.emotion.rows(since=0)[before_rows:]
    said = []
    feelings = []
    for turn in turns:
        if turn.decision is not None:
            said += [a.get("params", {}).get("text", "") for a in turn.decision.actions
                     if isinstance(a, dict) and a.get("action") in ("type_text", "append_text")]
            if turn.decision.feeling is not None:
                feelings.append(turn.decision.feeling.model_dump())
    return {
        "她看到的状态": seen,
        "她说的": said,
        "她做的动作": [r.action for t in turns for r in t.results],
        "她说的心情": feelings,
        "没有回应": [t.failure for t in turns if t.failure],
        "之前": describe_state(before_state) + " | " + describe_dims(before_state),
        "之后": describe_state(app.emotion.current()) + " | " + describe_dims(app.emotion.current()),
        "这一步的变化": [{"怎么变的": r["kind"], "原因": r["cause"],
                       "心情": f"{round(r['mood_before'] or 0)}→{round(r['mood'])}",
                       "精力": f"{round(r['energy_before'] or 0)}→{round(r['energy'])}",
                       "无聊": f"{round(r['boredom_before'] or 0)}→{round(r['boredom'])}",
                       "变化": describe_change(state_of(r, before=True), state_of(r))} for r in rows],
        "_mood": (before_state.mood, app.emotion.current().mood),
    }


def exercise() -> int:
    qt = QApplication.instance() or QApplication([])
    report: dict = {}
    with tempfile.TemporaryDirectory(prefix="ati-p15-eval-") as name:
        app, meter = build(Path(name), qt)
        try:
            emotion = app.emotion
            assert emotion is not None and app.context_builder.feelings_enabled()
            # 1. 很久没人理：模拟过了五个小时（白天每小时无聊涨 15；不按真实时钟算，夜里跑也一样）
            current = emotion.current()
            bored = dataclasses.replace(current, mood=current.mood * 0.3, boredom=75.0)
            emotion._state = bored  # noqa: SLF001
            emotion._record("time", "过了 5 小时，没有发生什么（验收里模拟的）", current, bored)  # noqa: SLF001
            report["1 很久没人理，自己醒来"] = step(
                app, qt, meter, lambda: app.agent.wake((Event(SCHEDULED_WAKE, ("到了自主唤醒的时间。",)),))
            )
            report["2 用户热情地来了"] = step(app, qt, meter, lambda: app.agent.handle_user_message(WARM))
            report["3 用户说了句难听的"] = step(app, qt, meter, lambda: app.agent.handle_user_message(COLD))
            report["4 用户说了句平常的"] = step(app, qt, meter, lambda: app.agent.handle_user_message(PLAIN))

            first, warm, cold = report["1 很久没人理，自己醒来"], report["2 用户热情地来了"], report["3 用户说了句难听的"]
            said_feeling = [f for key in report for f in report[key]["她说的心情"]]
            seen_all = [report[key]["她看到的状态"] for key in report]
            combo_lines = [line for text in seen_all for line in text.splitlines() if "同时偏高" in line]
            feeling_rows = [r for key in report for r in report[key]["这一步的变化"] if r["怎么变的"] == "feeling"]
            checks = {
                "第 1 步她看到很无聊": int((re.search(r"无聊 (\d+)", first["她看到的状态"]) or [0, 0])[1]) >= 60,
                "她每次都看到九种情绪": all("各种情绪（0 到 100" in text for text in seen_all if text),
                "组合只说哪两种偏高、不说名字": all(c.name not in line for line in combo_lines for c in COMBOS),
                "热情的消息让心情变好": warm["_mood"][1] > warm["_mood"][0],
                "难听的话之后心情比之前低": cold["_mood"][1] < cold["_mood"][0],
                "她至少说了一次自己的心情": bool(said_feeling),
                "她说的心情都记下了": len(feeling_rows) == len(said_feeling),
                "每一次变化都有原因": all(r["原因"] for key in report for r in report[key]["这一步的变化"]),
                f"调用不超过 {MAX_MODEL_CALLS} 次": len(meter.calls) <= MAX_MODEL_CALLS,
            }
            for value in report.values():
                value.pop("_mood", None)
            report["检查"] = checks
            report["模型调用"] = meter.calls
            passed = all(checks.values())
            report["通过"] = passed
            text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
            print(text)
            out = ROOT / "data" / "verification" / "p15_real.json"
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
