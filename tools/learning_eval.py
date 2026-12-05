"""P13 真实验收：她用真实模型自己挑想了解的事、自己决定去学、真的搜索和读网页、写笔记，之后聊到相关话题能用上。

项目根目录：.venv\\Scripts\\python.exe tools\\learning_eval.py --live-deepseek
默认不发请求。显式运行时：
- 模型（DeepSeek deepseek-v4-pro：她说话、整理记忆、写日记、学习的每一步、网页摘录）合计最多 10 次；
- 搜索和读网页合计最多 10 次（DeepSeek 搜索；网页由程序自己打开）。
用到的只有 DeepSeek 的密钥（从你的数据文件夹的 .env 里读，不打印）。
整个程序在一个临时文件夹里跑（offscreen，不显示窗口），用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。
用户说的话是虚构的。

模拟两天（一次运行里，用真实模型，不拨时钟）：
第一天
  1. 用户随口提到一件她可能不懂的事（1 次调用）；
  2. 睡一觉：整理记忆、写日记，日记那一步可以顺便记下想了解的事（2 次调用；自我认识那一步这里关掉，不花调用）；
  3. 自主醒来一次：她看着「想了解的事」，自己决定学不学、学哪件（1 次调用）；
  4. 她决定学的话，后台学一次：想搜什么、搜索、读网页（每页一次摘录）、写笔记（最多 4 次调用）。
     学习期间开着免打扰，学完的消息先留着，不另花一次调用。
第二天（关掉程序、重新打开，同一个数据文件夹）
  5. 用户问一个相关的问题：看她这一轮想起来的记忆里有没有学到的笔记、回答有没有用上（1 次调用）。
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

from PySide6.QtWidgets import QApplication  # noqa: E402

from ati.app import AtiApplication  # noqa: E402
from ati.core import scheduler as scheduler_module  # noqa: E402
from ati.core.events import LEARNING_FINISHED, SCHEDULED_WAKE, Event  # noqa: E402
from ati.llm import LLMProviderError, create_provider  # noqa: E402
from ati.llm.api_provider import APIProvider  # noqa: E402
from ati.llm.base import LLMProvider  # noqa: E402
from ati.settings.manager import (  # noqa: E402
    AutonomySection,
    CapabilitiesSection,
    LearningSection,
    SettingsManager,
    WebSection,
)
from ati.settings.secrets import SecretStore  # noqa: E402
from ati.system.home import resolve_home  # noqa: E402

MAX_MODEL_CALLS = 10
MAX_WEB_REQUESTS = 10
TURN_TIMEOUT = 300

DAY1 = "我最近在学做味噌汤，朋友说好的味噌要放好几个月才能吃，我一直搞不懂为什么要放那么久。"
DAY2 = "昨天说的味噌，你现在知道它为什么要放那么久了吗？"


class Meter(LLMProvider):
    """包着真实的 DeepSeek：数次数、记 token，到上限就不再发。"""

    type_name = "evaluation"

    def __init__(self, provider: APIProvider):
        super().__init__(provider.model)
        self.real = provider
        self.calls: list[dict] = []
        #: 每次请求的最后一条消息（看她这一轮想起了什么）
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


def build(tmp: Path, qt: QApplication, meter: Meter | None) -> tuple[AtiApplication, Meter]:
    for name in ("config", "characters", "prompts"):
        if not (tmp / name).exists():
            shutil.copytree(ROOT / name, tmp / name)
    settings = SettingsManager(tmp).load(user_choices=False)
    app_config = settings.app.model_copy(update={
        "capabilities": CapabilitiesSection(initial_level="L6"),
        "autonomy": AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60),
        "web": WebSection(search_service="deepseek", max_results=2, max_searches_per_day=4, max_reads_per_day=6),
        "learning": LearningSection(max_sessions_per_day=2, max_calls_per_session=4, max_searches_per_session=1,
                                    max_reads_per_session=2, goals_per_night=3),
    })
    settings = dataclasses.replace(settings, app=app_config)
    secrets = SecretStore(resolve_home())
    if not secrets("DEEPSEEK_API_KEY"):
        raise ValueError(f"数据文件夹 {resolve_home()} 的 .env 里没有 DEEPSEEK_API_KEY")
    if meter is None:
        backend = create_provider(settings.models, "deepseek", model="deepseek-v4-pro", secrets=secrets)
        if not isinstance(backend, APIProvider) or backend.options.base_url.rstrip("/") != "https://api.deepseek.com":
            raise ValueError("本验收仅使用配置的 DeepSeek 官方接口")
        meter = Meter(backend)
    app = AtiApplication(settings, qt, use_tray=False, secrets=secrets, provider_name="mock")
    app.start()
    app.runner.set_provider(meter)
    app.web._digest_provider = lambda: meter
    app.learning._provider = lambda: meter
    app.consolidator._provider_for = lambda _kind: meter
    app.sleep._provider_for = lambda: meter
    app.sleep.growth = None  # 自我认识那一步不在这次验收里（P11 已验收），不花调用
    return app, meter


def settle(app: AtiApplication, qt: QApplication, *, before: int, quiet: float = 1.0) -> list:
    """等她这一轮和接着醒来的几轮都做完。返回这几轮。"""
    deadline = time.monotonic() + TURN_TIMEOUT
    quiet_since = None
    while time.monotonic() < deadline:
        qt.processEvents()
        time.sleep(0.02)
        busy = app.agent.state != "idle" or app.agent.pending_messages or app.executor.is_busy
        follow_up = app.scheduler.status().next_wake_reason.startswith("你上一次用了")
        if busy or follow_up or len(app.conversation.finished_turns()) == before:
            quiet_since = None
            continue
        quiet_since = quiet_since or time.monotonic()
        if time.monotonic() - quiet_since > quiet:
            break
    return app.conversation.finished_turns()[before:]


def wait_for(qt: QApplication, condition, timeout: float = TURN_TIMEOUT) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qt.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


def describe(turns: list) -> list[dict]:
    out = []
    for turn in turns:
        asked = list(turn.decision.actions) if turn.decision is not None else []
        out.append({
            "事件": turn.event,
            "她决定的动作": [json.loads(item.model_dump_json()) if hasattr(item, "model_dump_json") else item
                           for item in asked],
            "执行结果": [{"动作": r.action, "结果": r.status, "说明": r.message[:200]} for r in turn.results],
            "没有回应": turn.failure or "",
        })
    return out


def exercise() -> int:
    qt = QApplication.instance() or QApplication([])
    scheduler_module.FOLLOW_UP_SECONDS = 1.0
    report: dict = {}
    with tempfile.TemporaryDirectory(prefix="ati-p13-eval-") as name:
        tmp = Path(name)
        app, meter = build(tmp, qt, None)
        app2 = None
        try:
            # ---- 第一天 1：随口一提 ----
            app.agent.handle_user_message(DAY1)
            turns = settle(app, qt, before=0)
            report["1 第一天聊天"] = {"轮次": describe(turns), "她说的": app.body.window.display.plain_text()[-500:]}

            # ---- 第一天 2：睡一觉 ----
            done: list[str] = []
            app.sleep.finished.connect(done.append)
            app.sleep.run_now()
            wait_for(qt, lambda: bool(done))
            goals = app.learning_book.goals("open")
            report["2 睡一觉"] = {
                "结果": done[0] if done else "没睡完",
                "想了解的事": [{"编号": g["id"], "问题": g["question"], "为什么": g["why"], "来源": g["origin"]} for g in goals],
            }

            # ---- 第一天 3、4：自主醒来，她自己决定学不学 ----
            pending: list[Event] = []
            app.events.published.connect(lambda event: pending.append(event) if event.type == LEARNING_FINISHED else None)
            before = len(app.conversation.finished_turns())
            sent = len(meter.calls)
            app.agent.wake((Event(SCHEDULED_WAKE, ("到了自主唤醒的时间。",)),))
            # 她这一轮的请求发出去之后再开免打扰（免不免打扰会写进她看到的状态，不能影响她的决定）：
            # 学完的消息先留着，不另外叫醒她花一次调用
            wait_for(qt, lambda: len(meter.calls) > sent, 60)
            app.scheduler.set_do_not_disturb(60)
            turns = settle(app, qt, before=before)
            started = [r for t in turns for r in t.results if r.action == "start_learning" and r.ok]
            session = None
            if started:
                wait_for(qt, lambda: not app.learning.busy)
                session = app.learning_book.sessions(limit=1)[0]
            report["3 自主醒来"] = {"轮次": describe(turns), "她决定去学": bool(started)}
            if session is not None:
                notes = app.learning_book.notes(session_id=session["id"])
                report["4 学一次"] = {
                    "想了解的事": session["question"],
                    "结果": session["status"],
                    "搜 / 读 / 调用": [session["searches"], session["reads"], session["calls"]],
                    "过程": session["steps"],
                    "笔记": [{"内容": n["content"], "可信度": n["confidence"], "记忆": n["memory_id"], "出处": n["sources"],
                             "看法": n["opinion"]} for n in notes],
                    "学完告诉她的": [list(event.details) for event in pending],
                }
            learned = [row for row in app.memory_store.memories() if row["kind"] in ("learned", "opinion")]
            learned_ids = {row["id"] for row in learned}
            searches, reads = app.web.usage()
            web_rows = [{k: row[k] for k in ("kind", "target", "status", "detail")} for row in reversed(app.web.log_entries())]
            app.shutdown()
            qt.processEvents()
            app = None

            # ---- 第二天：重新打开程序，聊到相关话题 ----
            app2, _ = build(tmp, qt, meter)
            calls_before = len(meter.calls)
            app2.agent.handle_user_message(DAY2)
            turns = settle(app2, qt, before=0)
            day2_text = "\n".join(meter.texts[calls_before:])
            recalled = sorted(mid for mid in learned_ids if f"#{mid}（" in day2_text)
            report["5 第二天"] = {
                "轮次": describe(turns),
                "她说的": app2.body.window.display.plain_text()[-600:],
                "这一轮的调用": len(meter.calls) - calls_before,
                "这一轮想起了学到的记忆": recalled,
            }
            report["学到的记忆"] = [{"编号": r["id"], "种类": r["kind"], "内容": r["content"], "可信度": r["confidence"]}
                                   for r in learned]
            report["上网记录"] = web_rows
            report["模型调用"] = meter.calls
            report["真实的搜索/读网页次数"] = {"搜索": searches, "读网页": reads}
            passed = bool(
                report["2 睡一觉"]["想了解的事"] and started and session is not None and session["status"] == "done"
                and any(row["kind"] == "learned" for row in learned) and recalled
                and len(meter.calls) <= MAX_MODEL_CALLS and searches + reads <= MAX_WEB_REQUESTS
            )
            report["通过"] = passed
            text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
            print(text)
            out = ROOT / "data" / "verification" / "p13_real.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            return 0 if passed else 1
        finally:
            for item in (app, app2):
                if item is not None:
                    item.shutdown()
            qt.processEvents()
            print(f"本次验收：模型 {len(meter.calls)} / {MAX_MODEL_CALLS} 次。", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-deepseek", action="store_true", required=True,
                        help=f"确认向 DeepSeek 发送最多 {MAX_MODEL_CALLS} 次模型请求、最多 {MAX_WEB_REQUESTS} 次搜索和读网页")
    parser.parse_args()
    try:
        sys.exit(exercise())
    except (LLMProviderError, OSError, ValueError, RuntimeError) as exc:
        print(f"真实验收未完成：{exc}", file=sys.stderr)
        sys.exit(1)
