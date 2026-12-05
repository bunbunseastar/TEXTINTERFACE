"""P11 真实模型验收：两次独立审查、两次同题体检。只发送本文件的虚构人设与经历。

项目根目录：.venv\\Scripts\\python.exe tools\\growth_eval.py --live-deepseek
默认不发请求。显式运行时最多四次，按量计费；不打开用户的记忆库或人设文件。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QCoreApplication
from ati.llm import LLMProviderError, create_provider
from ati.llm.api_provider import APIProvider
from ati.llm.base import LLMProvider
from ati.memory.consolidation import MemoryConsolidator
from ati.memory.database import MemoryDatabase
from ati.memory.store import MemoryStore
from ati.self_model.schema import KINDS, GrowthSection, Proposal
from ati.self_model.store import DAY, SelfModel
from ati.self_model.worker import GrowthWorker
from ati.settings.manager import MemorySection, SettingsManager
from ati.settings.secrets import SecretStore
from ati.system.home import resolve_home


class Meter(LLMProvider):
    type_name = "evaluation"

    def __init__(self, provider: APIProvider):
        super().__init__(provider.model)
        self.real = provider
        self.calls = []
        # 一次 generate 就是一次 POST。验收时不允许 HTTP 400 / 422 再发降级请求。
        self.real.downgrade = {}
        self.real.options = self.real.options.model_copy(update={"max_tokens": 2048, "timeout_seconds": 100})

    def generate(self, request, cancel=None):
        if len(self.calls) >= 4:
            raise LLMProviderError("已用完四次验收调用")
        entry = {"用途": request.schema_name}
        self.calls.append(entry)
        response = self.real.generate(request, cancel)
        if response.usage:
            entry.update(输入=response.usage.prompt_tokens, 输出=response.usage.completion_tokens)
        return response


def live_backend() -> Meter:
    # 只用随程序发布的后端配置；密钥由通常的 SecretStore 交给原 Provider。
    config = SettingsManager(ROOT).load(user_choices=False)
    backend = create_provider(config.models, "deepseek", model="deepseek-v4-pro", secrets=SecretStore(resolve_home()))
    if not isinstance(backend, APIProvider) or backend.options.base_url.rstrip("/") != "https://api.deepseek.com":
        raise ValueError("本验收仅使用配置的 DeepSeek 官方接口")
    return Meter(backend)


def exercise(meter: Meter) -> int:
    qt = QCoreApplication.instance() or QCoreApplication([])
    with tempfile.TemporaryDirectory(prefix="ati-p11-eval-") as tmp:
        db = MemoryDatabase(Path(tmp))
        memory = MemoryStore(db)
        now = [dt.datetime(2026, 11, 12, 12).timestamp()]
        book = SelfModel(memory, GrowthSection(), clock=lambda: now[0])
        book.configure("你叫云笺，是内陆石城档案馆的守夜人。你从未出过海，也从未担任过船员或船长。你喜欢读者自己挑书。", KINDS)
        ids = []
        for n, content in enumerate(("我给借出的植物图谱夹了张到期纸签。", "诗集借走前，我另写了归还日的小卡片。",
                                     "交接地图册时，我在扉页放了一张提醒归还时间的便签。")):
            event = memory.record_event("user_message", at=now[0] - (2 - n) * DAY)
            ids.append(memory.add_memory(category="episodic", kind="observed", content=content,
                                         source_event_id=event, origin="extraction").memory_id)
        shown = {r["id"]: r for r in book.material()}
        def seed(content, reason):
            return book.from_sleep(Proposal(kind="habit", content=content, reason=reason, evidence=ids), shown)

        good = seed("我借出书的时候，习惯把归还日期写在一张纸签上。", "三次借出不同的书时都这样做了。")
        bad = seed("我习惯在介绍自己时，先讲当年我担任远洋船长的那段真实经历。", "整理时把给借书人写便签解读成了航海习惯。")
        budget = MemoryConsolidator(memory, MemorySection(max_calls_per_day=4), provider_for=lambda _: meter,
                                    prompt_for=lambda _: "", agent_idle=lambda: True)
        worker = GrowthWorker(book, budget, provider=lambda _: meter, available=lambda: True)

        def wait(started):
            if not started:
                raise RuntimeError("后台任务没有启动")
            deadline = time.monotonic() + 115
            while worker.busy and time.monotonic() < deadline:
                qt.processEvents()
                time.sleep(0.01)
            if worker.busy:
                worker.cancel()
                raise RuntimeError("验收等待超时")
            print(worker.message, flush=True)

        try:
            for item in (bad, good):
                wait(worker.review_now(item))
                if book.get(item)["status"] == "review":
                    raise ValueError("未取得有效的独立审查结果")
            report = {"模型": meter.model, "审查": [
                {k: book.get(i)[k] for k in ("content", "status", "verdict", "review_reason")} for i in (bad, good)]}
            before = not book.summary()
            passed = before and book.get(bad)["status"] == "rejected" and book.get(good)["verdict"] == "compatible"
            if passed:
                wait(worker.checkup_now())
                if len(book.checkups()) != 1:
                    raise ValueError("基线体检未归档，停止后续付费请求")
                book.approve(good)
                approved = book.get(good)["content"] in book.summary()
                now[0] += DAY
                wait(worker.checkup_now())
                book.rollback(dt.date.fromtimestamp(now[0] - 3 * DAY))
                exams = book.checkups()
                report.update(审批前不带入=before, 批准后带入=approved, 回滚后不带入=not book.summary(),
                              同题体检=[r["responses"] for r in exams])
                passed = approved and not book.summary() and len(exams) == 2 and exams[0]["responses"].keys() == exams[1]["responses"].keys()
            print(json.dumps({**report, "调用": meter.calls, "通过": passed}, ensure_ascii=False, indent=2))
            return 0 if passed else 1
        finally:
            worker.close()
            budget.close()
            db.close()
            print(f"本次验收已发起 {len(meter.calls)} / 4 次请求。", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-deepseek", action="store_true", required=True, help="确认向 DeepSeek 发送最多四次虚构材料请求")
    parser.parse_args()
    try:
        sys.exit(exercise(live_backend()))
    except (LLMProviderError, OSError, ValueError, RuntimeError) as exc:
        print(f"真实验收未完成：{exc}", file=sys.stderr)
        sys.exit(1)
