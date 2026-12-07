"""1.12.5 真实验收：老对话压成摘要之后她还接得上，DeepSeek 的缓存命中了多少，重开之后接不接得上。

项目根目录：.venv\\Scripts\\python.exe tools\\context_eval.py --live
默认不发请求。显式运行时用 DeepSeek（deepseek-v4-pro），最多 --calls 次（默认 MAX_MODEL_CALLS），
她自己和压摘要共用这个次数。密钥从你的数据文件夹的 .env 里读，不打印。
整个程序在一个临时文件夹里跑（offscreen），用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。
用户说的话是虚构的。

步骤：
  1. 「原文最多几轮」设成 8（原文攒到 8 轮压 4 轮），压摘要用同一个 DeepSeek；
  2. 用户先说几件自己的事（猫的名字、出差的地方、做菜），再随便聊；
  3. 每一次调用记下输入、缓存命中、输出；
  4. 最后问她那几件早就压进摘要的事；
  5. 模拟关掉重开：新的一次运行开始，补压上一次最后没压进去的交流，看摘要里有没有最后聊的事。
"""
from __future__ import annotations

import argparse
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
from ati.core.history_summary import HistoryFolder  # noqa: E402
from emotion_eval import build as build_app, settle  # noqa: E402

MAX_MODEL_CALLS = 32
TURNS = 8

FACTS = (
    "跟你说个事，我家新来了一只橘猫，名字叫豆包，特别能吃。",
    "下周三我要去青岛出差，待三天，有点烦。",
    "昨天第一次学做红烧肉，糖放多了，甜得发齁。",
)
CHAT = (
    "今天下雨了，地铁里全是湿伞。",
    "你觉得早上喝咖啡还是喝茶好？",
    "我同事今天把打印机弄卡纸了，修了半小时。",
    "最近在看一部讲深海的纪录片，有一种鱼会自己发光。",
    "晚饭吃了楼下的拉面，汤有点咸。",
    "周末想去爬山，不知道会不会下雨。",
    "我发现我总是记不住别人的生日。",
    "刚才电脑卡了一下，吓我一跳。",
    "你喜欢冬天还是夏天？",
    "楼上又在装修，电钻声一下午。",
    "今天走了一万两千步。",
    "我想换个手机壳，选了个深蓝色的。",
    "外卖小哥今天送错楼了，又跑回去一趟。",
    "我准备开始每天早上跑步，先坚持一周试试。",
    "刚刚看到天上有个很亮的星星，可能是金星。",
)
ASK = "对了，考考你：我家那只猫叫什么？我下周三要去哪？红烧肉我是哪里做坏了？"
ANSWERS = {"猫": ("豆包",), "出差": ("青岛",), "红烧肉": ("糖", "甜")}
LAST = "最后说一句：明天我要去配眼镜，旧的那副腿断了。"


def wait_folder(app, qt, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while app.history.busy and time.monotonic() < deadline:
        qt.processEvents()
        time.sleep(0.05)


def exercise(calls: int) -> int:
    qt = QApplication.instance() or QApplication(["context-eval", "-platform", "offscreen"])
    emotion_eval.MAX_MODEL_CALLS = calls
    report: dict = {"每次调用": []}
    checks: dict = {}
    with tempfile.TemporaryDirectory(prefix="ati-context-eval-") as name:
        app, meter = build_app(Path(name), qt)
        try:
            usage: list[dict] = []
            whole: list[str] = [""]
            real_generate = meter.real.generate

            def recording(request, cancel=None):
                if request.schema_name == "decision":
                    whole[0] = "\n".join(message.content for message in request.messages)
                response = real_generate(request, cancel)
                u = response.usage
                usage.append({
                    "用途": request.schema_name, "输入": u.prompt_tokens if u else 0,
                    "缓存命中": u.cached_tokens if u else 0, "输出": u.completion_tokens if u else 0,
                })
                return response

            meter.real.generate = recording
            config = app.agent_settings.model_copy(update={"max_history_turns": TURNS})
            app.agent_settings = config
            app.context_builder.set_config(config)
            app.history._provider_for = lambda: meter
            folded_at: list[int] = []

            def say(text: str) -> list:
                before = len(app.conversation.finished_turns())
                app.body.signals.user_message.emit(text)
                turns = settle(app, qt, before=before)
                wait_folder(app, qt)
                if not folded_at or folded_at[-1] != app.history.cut:
                    folded_at.append(app.history.cut)
                return turns

            fact_turns = []
            for text in FACTS:
                turns = say(text)
                fact_turns += [t.number for t in turns if t.event == "user_message"]
            for text in CHAT:
                if len(meter.calls) >= calls - 4:
                    break
                say(text)
            asked = say(ASK)
            answer = "\n".join(
                a.get("params", {}).get("text", "") for t in asked if t.decision is not None
                for a in t.decision.actions if isinstance(a, dict) and a.get("action") in ("type_text", "append_text")
            )
            last_request = whole[0]
            report["回答时用的动作"] = [r.action for t in asked for r in t.results]
            say(LAST)
            report["压缩后原文从第几轮之后开始"] = folded_at
            report["事实所在的轮"] = fact_turns
            report["摘要"] = app.history.text
            report["她最后的回答"] = answer
            checks["压过摘要"] = app.history.cut > max(fact_turns or [0])
            checks["摘要里有这几件事"] = all(any(w in app.history.text for w in words) for words in ANSWERS.values())
            checks["她答出了这几件事"] = {k: any(w in answer for w in words) for k, words in ANSWERS.items()}
            checks["问的时候原文里已经没有这几件事"] = not any(f"\"\"\"\n{t}\n\"\"\"" in last_request for t in FACTS)

            # 模拟关掉重开：新的一次运行，补压上一次最后没压进去的交流
            store = app.memory_store
            store.end_session()
            store.start_session("context-eval")
            folder = HistoryFolder(lambda: config, provider_for=lambda: meter, store=store)
            before = folder.text
            folder.catch_up(store.session_id)
            deadline = time.monotonic() + 120
            while folder.busy and time.monotonic() < deadline:
                qt.processEvents()
                time.sleep(0.05)
            report["重开后的摘要"] = folder.text
            checks["重开后接着用上次的摘要"] = bool(before) and before == app.history.text
            checks["重开后补压了最后的交流"] = "眼镜" in folder.text
            folder.close()

            report["每次调用"] = usage
            chat = [u for u in usage if u["用途"] == "decision"]
            report["对话调用"] = {
                "次数": len(chat),
                "平均输入": sum(u["输入"] for u in chat) // max(1, len(chat)),
                "平均缓存命中": sum(u["缓存命中"] for u in chat) // max(1, len(chat)),
                "命中比例": round(sum(u["缓存命中"] for u in chat) / max(1, sum(u["输入"] for u in chat)), 3),
            }
            report["压摘要调用"] = len([u for u in usage if u["用途"] == "history_summary"])
            report["一共调用"] = len(meter.calls)
        finally:
            app.shutdown()
            qt.processEvents()
            print(f"本次验收：DeepSeek {len(meter.calls)} / {calls} 次。", flush=True)
    report["检查"] = checks
    print(json.dumps(report, ensure_ascii=False, indent=2))
    flat = [v for v in checks.values() if isinstance(v, bool)] + list(checks["她答出了这几件事"].values())
    return 0 if all(flat) else 1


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
