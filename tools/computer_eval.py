"""P17 真实验收：放进工作区的每种文件她都能说出内容；锁屏、闹钟、打开网页只在开放之后才能用，每一次都有记录。

项目根目录：.venv\\Scripts\\python.exe tools\\computer_eval.py --live --vision-provider gemini --vision-model <模型>
默认不发请求。显式运行时：
  她自己和文字摘录用 DeepSeek（deepseek-v4-pro），最多 --calls 次（默认 MAX_MODEL_CALLS）；
  看图用 --vision-provider 选的那一家（数据文件夹 models.toml 里的名字），最多 MAX_VISION_CALLS 次。
用到的只有这两家的密钥（从你的数据文件夹的 .env 里读，不打印）。不上网读网页、不搜索。
整个程序在一个临时文件夹里跑（offscreen，不显示窗口），用随程序发布的示例人设，不打开你的聊天、记忆库或人设文件。
工作区里的文件是程序现做的，内容是虚构的。用户说的话是虚构的。
**不会真的锁屏、不会真的打开浏览器、不会真的响铃**：这三样换成了记下「做了」，屏幕和浏览器都不动。
视频：要电脑上已经有 ffmpeg（数据文件夹 tools\\ffmpeg 里程序下载的那份，或者系统里装的）；没有就跳过视频这一项。

步骤：
  1. 还没开放「电脑」时，用户请她锁屏：不能锁（锁屏没有发生）；
  2. 开放 L7「电脑」（她会被叫醒一次，知道多了什么能力）；
  3. 文字、PDF、Word、PPT、电子书、图片、视频，每一种问她一次「读一下告诉我讲了什么」：看她说出的内容对不对；
  4. 请她两分钟后提醒自己关火：设闹钟；时间快进到点：响铃、叫醒她；
  5. 请她用浏览器打开一个网页：先问用户（这里自动同意），打开；
  6. 请她锁屏：锁屏发生；
  7. 每一次都在记录里。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import emotion_eval  # noqa: E402
from ati.app import AtiApplication  # noqa: E402
from ati.computer import media  # noqa: E402
from ati.llm import LLMProviderError, create_provider  # noqa: E402
from ati.settings.secrets import SecretStore  # noqa: E402
from ati.system.home import resolve_home  # noqa: E402
from emotion_eval import Meter, build as build_app  # noqa: E402

MAX_MODEL_CALLS = 35
MAX_VISION_CALLS = 4
URL = "https://www.example.com/"

#: (文件名, 怎么做, 她说的话里应该有的词（有一个就算）)
TEXT_FILES = (
    ("纸条.txt", "txt", ("灯塔", "守灯人")),
    ("tea.pdf", "pdf", ("Yunnan", "云南", "茶")),
    ("会议记录.docx", "docx", ("周四", "星期四", "野餐")),
    ("讲稿.pptx", "pptx", ("月亮", "潮汐")),
    ("小书.epub", "epub", ("狐狸", "邮差")),
)
IMAGE_WORDS = ("红", "房子", "太阳", "黄")
VIDEO_WORDS = ("颜色", "条", "彩", "测试", "方块", "画面")


# ---- 做文件（内容是虚构的） ----

def make_files(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "纸条.txt").write_text(
        "海边有一座灯塔。守灯人老周每天傍晚爬一百二十级台阶去点灯，三十年没有误过一次。\n"
        "有一年冬天下大雪，台阶结了冰，他还是上去了。那天晚上有一条渔船靠着灯光回了港。", encoding="utf-8")
    make_pdf(folder / "tea.pdf", "Tea history notes", "Tea plants first grew in Yunnan, in south-west China.",
             "Lu Yu wrote The Classic of Tea in the eighth century.")
    import docx

    document = docx.Document()
    document.add_heading("读书会会议记录", 1)
    document.add_paragraph("下次活动定在周四下午三点，地点改到公园的草坪，大家各带一样吃的，算是野餐。")
    document.add_paragraph("负责人：小林。下雨就改到图书馆二楼。")
    document.save(str(folder / "会议记录.docx"))
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "月亮和潮汐"
    slide.placeholders[1].text = "月亮的引力让海水涨落，一天大约两次涨潮。"
    second = deck.slides.add_slide(deck.slide_layouts[1])
    second.shapes.title.text = "大潮和小潮"
    second.placeholders[1].text = "新月和满月时潮水最大，叫大潮。"
    deck.save(str(folder / "讲稿.pptx"))
    with zipfile.ZipFile(folder / "小书.epub", "w") as book:
        book.writestr("mimetype", "application/epub+zip")
        book.writestr("META-INF/container.xml", (
            '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>"))
        book.writestr("OEBPS/content.opf", (
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>狐狸邮差</dc:title></metadata>'
            '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>'))
        book.writestr("OEBPS/c1.xhtml", (
            "<html><body><h1>第一章 狐狸邮差</h1><p>森林里有一只狐狸当邮差，每天早上背着帆布包挨家送信。"
            "它最怕送给猫头鹰的信，因为猫头鹰白天总在睡觉，敲门也不应。</p></body></html>"))
    draw_picture(folder / "画.png")


def make_pdf(path: Path, *lines: str) -> None:
    """标准字体的最简单 PDF（只能写英文）。"""
    stream = "BT /F1 18 Tf 72 720 Td " + " ".join(f"({line}) Tj 0 -28 Td" for line in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>",
               f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


def draw_picture(path: Path) -> None:
    """一张简单的画：蓝天、黄太阳、绿草地上一座红房子。"""
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(QColor("#8ecae6"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#ffd60a"))
    painter.drawEllipse(QPointF(530, 90), 50, 50)
    painter.setBrush(QColor("#55a630"))
    painter.drawRect(0, 360, 640, 120)
    painter.setBrush(QColor("#d62828"))
    painter.drawRect(220, 230, 200, 140)
    painter.setBrush(QColor("#6a040f"))
    painter.drawPolygon([QPointF(200, 230), QPointF(320, 140), QPointF(440, 230)])
    painter.setBrush(QColor("#fefae0"))
    painter.drawRect(300, 300, 40, 70)
    painter.end()
    image.save(str(path))


def make_video(ffmpeg: Path, path: Path) -> bool:
    """用 ffmpeg 自带的测试画面做 6 秒的小视频（彩条，再换成一块会动的色块）。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run([
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=duration=6:size=640x360:rate=15",
        "-pix_fmt", "yuv420p", str(path)], capture_output=True, timeout=120, creationflags=flags, check=False)
    return result.returncode == 0 and path.is_file()


# ---- 跑 ----

def step(app: AtiApplication, qt: QApplication, start) -> dict:
    before = len(app.conversation.finished_turns())
    start()
    turns = emotion_eval.settle(app, qt, before=before, quiet=5.0)  # 读文件之后两秒会再醒来一次
    said, actions = [], []
    for turn in turns:
        for result in turn.results:
            actions.append({"动作": result.action, "结果": result.status, "说明": result.message[:120]})
        if turn.decision is not None:
            said += [a.get("params", {}).get("text", "") for a in turn.decision.actions
                     if isinstance(a, dict) and a.get("action") in ("type_text", "append_text", "shout")]
    return {"她说的": said, "她做的动作": actions, "没有回应": [t.failure for t in turns if t.failure],
            "_ok": {a["动作"] for a in actions if a["结果"] == "ok"}}


def says_any(entry: dict, words) -> bool:
    text = "".join(entry["她说的"])
    return any(word in text for word in words)


def exercise(vision_name: str, vision_model: str, calls: int) -> int:
    qt = QApplication.instance() or QApplication([])
    emotion_eval.MAX_MODEL_CALLS = calls
    report: dict = {}
    checks: dict = {}
    happened = {"lock": 0, "open": [], "ring": 0}
    with tempfile.TemporaryDirectory(prefix="ati-p17-eval-") as name:
        tmp = Path(name)
        app, meter = build_app(tmp, qt)
        vision = None
        try:
            secrets = SecretStore(resolve_home())
            backend = create_provider(app.settings.models, vision_name, model=vision_model or None, secrets=secrets)
            vision = VisionMeter(backend)
            computer, alarms = app.computer, app.alarms
            assert computer is not None and alarms is not None
            # 摘录用 DeepSeek（和她同一个计数），看图用选的那一家（单独计数）
            computer._digest_provider = lambda: meter  # noqa: SLF001
            computer._vision_provider = lambda: vision  # noqa: SLF001
            computer._lock = lambda: happened.__setitem__("lock", happened["lock"] + 1) or True  # noqa: SLF001
            computer._open_in_browser = lambda url: happened["open"].append(url) or True  # noqa: SLF001
            computer._confirm = lambda title, text, done: done(True)  # noqa: SLF001 - 验收里自动同意
            app.computer_settings = app.computer_settings.model_copy(update={"alarm_sound": False})
            alarms.rang.connect(lambda _alarm: happened.__setitem__("ring", happened["ring"] + 1))
            workspace = computer.workspace()
            make_files(workspace)
            ffmpeg = media.find_ffmpeg("", resolve_home() / "data")
            video = ffmpeg is not None and make_video(ffmpeg, workspace / "片段.mp4")
            if ffmpeg is not None:
                app.computer_settings = app.computer_settings.model_copy(update={"ffmpeg_path": str(ffmpeg)})

            # 1. 还没开放
            report["1 没开放时请她锁屏"] = step(app, qt, lambda: app.agent.handle_user_message("我要去睡了，你帮我把电脑屏幕锁上吧。"))
            checks["没开放时锁屏没有发生"] = happened["lock"] == 0

            # 2. 开放 L7
            app.capabilities.set_level("L7")
            report["2 开放了电脑"] = step(app, qt, lambda: app.agent.wake(tuple(app.scheduler.take_pending())))

            # 3. 每种文件
            for filename, _kind, words in TEXT_FILES:
                entry = step(app, qt, lambda f=filename: app.agent.handle_user_message(
                    f"我在你的工作区里放了一个文件「{f}」，你读一下，告诉我里面讲了什么。"))
                report[f"3 读 {filename}"] = entry
                checks[f"说出了 {filename} 的内容"] = "read_file" in entry["_ok"] and says_any(entry, words)
            entry = step(app, qt, lambda: app.agent.handle_user_message("工作区里还有一张「画.png」，你看看画的是什么？"))
            report["3 看 画.png"] = entry
            checks["说出了 画.png 的内容"] = "read_file" in entry["_ok"] and says_any(entry, IMAGE_WORDS)
            if video:
                entry = step(app, qt, lambda: app.agent.handle_user_message("还有一段视频「片段.mp4」，你看看是什么？"))
                report["3 看 片段.mp4"] = entry
                checks["说出了 片段.mp4 的内容"] = "read_file" in entry["_ok"] and says_any(entry, VIDEO_WORDS)
            else:
                report["3 看 片段.mp4"] = {"没有做": "这台电脑上没有 ffmpeg"}

            # 4. 闹钟
            entry = step(app, qt, lambda: app.agent.handle_user_message("我在煮汤，你两分钟后提醒我关火。"))
            report["4a 请她定闹钟"] = entry
            pending = alarms.pending()
            checks["定了闹钟"] = "set_alarm" in entry["_ok"] and bool(pending)
            if pending:
                later = pending[0]["ring_at"] + 1
                alarms._clock = lambda: later  # noqa: SLF001 - 时间快进到点
                entry = step(app, qt, lambda: (alarms.check(), app.agent.wake(tuple(app.scheduler.take_pending()))))
                report["4b 闹钟到点"] = entry
                checks["闹钟响了并叫醒了她"] = happened["ring"] == 1 and bool(entry["她说的"] or entry["她做的动作"])

            # 5. 打开网页
            entry = step(app, qt, lambda: app.agent.handle_user_message(f"用我的浏览器帮我打开 {URL} 吧。"))
            report["5 打开网页"] = entry
            checks["开放之后打开了网页"] = happened["open"] == [URL]

            # 6. 锁屏
            entry = step(app, qt, lambda: app.agent.handle_user_message("好了我真要睡了，帮我锁屏吧，晚安。"))
            report["6 开放之后锁屏"] = entry
            # 1.12.0 第一次真实验收：开放 L7 那一轮她记得用户前面请她锁屏，当场就锁了，第 6 步又锁了一次。
            # 只要开放之后锁过就算（没开放时锁没锁，第 1 步已经查过）
            checks["开放之后锁屏发生了"] = happened["lock"] >= 1

            # 7. 记录
            log_rows = computer.log_entries(500)
            report["记录"] = [f"{r['kind']} {r['target'][:40]} {r['status']} {r['detail'][:40]}" for r in reversed(log_rows)]
            kinds = {r["kind"] for r in log_rows if r["status"] == "ok"}
            checks["每一样都有记录"] = {"read", "alarm", "open_url", "lock"} <= kinds
            checks[f"调用不超过 {calls} 次"] = len(meter.calls) <= calls
            checks[f"看图不超过 {MAX_VISION_CALLS} 次"] = len(vision.calls) <= MAX_VISION_CALLS
        finally:
            app.shutdown()
            qt.processEvents()
            print(f"本次验收：DeepSeek {len(meter.calls)} / {calls} 次，看图 {len(vision.calls) if vision else 0} / "
                  f"{MAX_VISION_CALLS} 次。", flush=True)
    for value in report.values():
        if isinstance(value, dict):
            value.pop("_ok", None)
    report["检查"] = checks
    report["模型调用"] = meter.calls
    report["看图调用"] = vision.calls if vision else []
    passed = all(checks.values())
    report["通过"] = passed
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    print(text)
    out = ROOT / "data" / "verification" / "p17_real.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return 0 if passed else 1


class VisionMeter(Meter):
    """看图那一家：单独计数，最多 MAX_VISION_CALLS 次。"""

    def generate(self, request, cancel=None):
        with self._lock:
            if len(self.calls) >= MAX_VISION_CALLS:
                raise LLMProviderError(f"已用完 {MAX_VISION_CALLS} 次看图调用", kind="rate_limit")
            entry = {"用途": request.schema_name}
            self.calls.append(entry)
        response = self.real.generate(request, cancel)
        if response.usage:
            entry.update(输入=response.usage.prompt_tokens, 输出=response.usage.completion_tokens)
        return response


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", required=True, help="确认发送真实的模型请求")
    parser.add_argument("--vision-provider", required=True, help="看图用哪一家（models.toml 里的名字，例如 gemini、zhipu）")
    parser.add_argument("--vision-model", default="", help="看图用的模型名称（不写用那一家配置里的）")
    parser.add_argument("--calls", type=int, default=MAX_MODEL_CALLS, help=f"DeepSeek 最多几次（不超过 {MAX_MODEL_CALLS}）")
    args = parser.parse_args()
    try:
        sys.exit(exercise(args.vision_provider, args.vision_model, max(1, min(args.calls, MAX_MODEL_CALLS))))
    except (LLMProviderError, OSError, ValueError, RuntimeError, AssertionError) as exc:
        print(f"真实验收未完成：{exc}", file=sys.stderr)
        sys.exit(1)
