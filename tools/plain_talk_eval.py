"""1.13.0 真实验收：「去 AI 腔」关着和开着，同样的几句话，她说的话有什么不同。

项目根目录：.venv\\Scripts\\python.exe tools\\plain_talk_eval.py --live
默认不发请求。显式运行时用 DeepSeek（deepseek-v4-pro），两次运行加起来最多 --calls 次（默认 MAX_MODEL_CALLS）。
密钥从你的数据文件夹的 .env 里读，不打印。
每次运行在一个新的临时文件夹里（offscreen），用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。
用户说的话是虚构的。不整理记忆、不睡觉。

步骤：
  1. 关着「去 AI 腔」，按顺序说 len(LINES) 句话（每句一次调用）；
  2. 新的临时文件夹，开着「去 AI 腔」，说同样的话（毛病多的那句会多一次重说）；
  3. 两边都用同一套检查给她每句话打分，列出她说的原话，最后比平均分。
分数只是粗略规则，最后还要你看原话判断。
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
from ati.core.plain_talk import check, score_of, spoken_texts  # noqa: E402
from emotion_eval import build as build_app, settle  # noqa: E402

MAX_MODEL_CALLS = 20
MODEL = ("deepseek", "deepseek-v4-pro")

#: 容易引出「AI 腔」的几句：倾诉、求建议、问大问题、随口一句
LINES = (
    "今天加班到十点，回家路上突然觉得特别累，也说不上为什么。",
    "我在纠结要不要换工作，现在这份钱少但是轻松，你怎么看？",
    "你觉得人为什么会怀念过去？",
    "哈哈哈我刚把咖啡洒键盘上了",
    "谢谢你听我说这些。",
    "晚安。",
)


def run(on: bool, calls: int, qt) -> tuple[list[dict], int]:
    """一次运行：返回每句话的记录和用了几次调用。"""
    emotion_eval.MAX_MODEL_CALLS = calls
    rows: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="ati-plain-talk-eval-") as name:
        app, meter = build_app(Path(name), qt)
        try:
            app.chat_model = lambda: MODEL
            app.plain_talk_settings = app.plain_talk_settings.model_copy(
                update={"models": {f"{MODEL[0]}/{MODEL[1]}": on}}
            )
            assert app.plain_talk_on() is on
            for text in LINES:
                if len(meter.calls) >= calls - (1 if not on else 2):
                    rows.append({"用户": text, "没跑": "调用次数不够了"})
                    continue
                before = len(app.conversation.finished_turns())
                app.body.signals.user_message.emit(text)
                turns = settle(app, qt, before=before)
                said = [t for turn in turns if turn.decision is not None for t in spoken_texts(turn.decision.actions)]
                findings = check(said, text)
                row = {
                    "用户": text,
                    "她": said,
                    "分数": score_of(findings),
                    "毛病": [item.text for item in findings],
                    "动作": [r.action for turn in turns for r in turn.results],
                }
                record = next((turn.plain_talk for turn in turns if turn.plain_talk), None)
                if record:
                    row["程序记录"] = record
                rows.append(row)
        finally:
            used = len(meter.calls)
            app.shutdown()
            qt.processEvents()
    return rows, used


def average(rows: list[dict]) -> float:
    scored = [row["分数"] for row in rows if "分数" in row]
    return round(sum(scored) / len(scored), 2) if scored else 0.0


def exercise(calls: int) -> int:
    qt = QApplication.instance() or QApplication(["plain-talk-eval", "-platform", "offscreen"])
    off_budget = len(LINES) + 2
    off, used_off = run(False, min(off_budget, calls), qt)
    on, used_on = run(True, calls - used_off, qt)
    redone = [row for row in on if row.get("程序记录", {}).get("redone")]
    report = {
        "关着": off,
        "开着": on,
        "平均分（越低越好）": {"关着": average(off), "开着": average(on)},
        "开着时重说了几句": len(redone),
        "调用": {"关着": used_off, "开着": used_on, "一共": used_off + used_on, "上限": calls},
    }
    checks = {
        "两边每句都跑了": all("分数" in row for row in off + on),
        "开着的平均分不高于关着": average(on) <= average(off),
        "开着时重说过的句子，最后显示的不比第一次差": all(row["分数"] <= row["程序记录"]["score"] for row in redone),
    }
    report["检查"] = checks
    print(f"本次验收：DeepSeek {used_off + used_on} / {calls} 次。", flush=True)
    print(json.dumps(report, ensure_ascii=False, indent=2))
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
