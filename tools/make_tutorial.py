"""把图文教程 docs/TUTORIAL.md 变成程序里打开的网页 src/ati/tutorial/index.html。

    python tools/make_tutorial.py

改教程只改 docs/TUTORIAL.md（GitHub 上直接显示它），改完运行一次这个脚本。
tests/test_tutorial.py 会查网页和 TUTORIAL.md 对不对得上。

只认教程里用到的几种写法（只用标准库，不加依赖）：
`# ` `## ` 标题、空行分开的段落、`- ` 列表（前面空两格是下一层）、`1. ` 编号列表、
单独一行的图片 `![说明](../src/ati/tutorial/img/x.png)`、`> ` 提示，
行内的 **粗体**、`代码`、[链接](地址)。
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "TUTORIAL.md"
TARGET = ROOT / "src" / "ati" / "tutorial" / "index.html"
#: TUTORIAL.md 里图片的路径前缀；网页和图片在同一个文件夹旁边，换成 img/
IMAGE_PREFIX = "../src/ati/tutorial/"

STYLE = """
body { margin: 0; background: #f4f1ea; color: #2a2a2a;
       font: 16px/1.75 "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 40px 28px 80px; background: #fffdf8;
       box-shadow: 0 0 0 1px #e6e0d2; min-height: 100vh; box-sizing: border-box; }
h1 { font-size: 30px; margin: 0 0 18px; color: #1f1f1f; }
h2 { font-size: 22px; margin: 44px 0 12px; padding-top: 18px; border-top: 1px solid #e6e0d2; color: #1f1f1f; }
nav { background: #f6f1e4; border-radius: 8px; padding: 12px 20px; margin: 20px 0 8px; font-size: 15px; }
nav ol { margin: 4px 0; padding-left: 22px; columns: 2; }
a { color: #b4620b; }
code { background: #f0ebe0; padding: 1px 5px; border-radius: 4px; font-family: Consolas, monospace; font-size: 14px; }
blockquote { margin: 16px 0; padding: 10px 16px; background: #fff3dc; border-left: 4px solid #f0a020; border-radius: 4px; }
blockquote p { margin: 0; }
figure { margin: 18px 0 22px; text-align: center; }
figure img { max-width: 100%; border-radius: 6px; box-shadow: 0 2px 10px rgba(0, 0, 0, .18); }
figcaption { color: #7a7368; font-size: 14px; margin-top: 6px; }
li { margin: 3px 0; }
"""

_IMAGE = re.compile(r"^!\[(?P<alt>[^\]]*)\]\((?P<src>[^)]+)\)$")
_ITEM = re.compile(r"^(?P<indent> *)(?P<mark>- |\d+\. )(?P<text>.*)$")


def inline(text: str) -> str:
    """行内的粗体、代码、链接；别的字原样（转义）。"""
    parts = re.split(r"(`[^`]+`)", text)
    out = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append(f"<code>{html.escape(part[1:-1])}</code>")
            continue
        piece = html.escape(part, quote=False)
        piece = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", piece)
        piece = re.sub(
            r"\[([^\]]+)\]\(([^)]+)\)",
            lambda m: f'<a href="{html.escape(m.group(2))}" target="_blank" rel="noopener">{m.group(1)}</a>',
            piece,
        )
        out.append(piece)
    return "".join(out)


def _image_src(src: str) -> str:
    return src[len(IMAGE_PREFIX):] if src.startswith(IMAGE_PREFIX) else src


def _list_html(items: list[tuple[int, str, str]]) -> str:
    """items：(缩进, 记号, 文字)。缩进多两格的挂在上一项下面。"""
    out: list[str] = []
    stack: list[tuple[int, str]] = []  # (缩进, 标签)
    for indent, mark, text in items:
        tag = "ol" if mark[0].isdigit() else "ul"
        while stack and stack[-1][0] > indent:
            out.append(f"</li></{stack.pop()[1]}>")
        if stack and stack[-1][0] == indent:
            out.append("</li>")
        else:
            stack.append((indent, tag))
            # 编号列表被图片隔开时接着原来的号往下数
            start = int(mark.split(".")[0]) if tag == "ol" else 1
            out.append(f'<ol start="{start}">' if start != 1 else f"<{tag}>")
        out.append(f"<li>{inline(text)}")
    while stack:
        out.append(f"</li></{stack.pop()[1]}>")
    return "".join(out)


def convert(markdown: str) -> str:
    """把 TUTORIAL.md 的内容变成一整页网页。"""
    lines = markdown.splitlines()
    body: list[str] = []
    headings: list[tuple[str, str]] = []
    title = "使用教程"
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("# "):
            title = line[2:].strip()
            body.append(f"<h1>{inline(title)}</h1>")
            i += 1
            continue
        if line.startswith("## "):
            text = line[3:].strip()
            anchor = f"s{len(headings) + 1}"
            headings.append((anchor, text))
            body.append(f'<h2 id="{anchor}">{inline(text)}</h2>')
            i += 1
            continue
        image = _IMAGE.match(line.strip())
        if image:
            alt = image.group("alt")
            src = html.escape(_image_src(image.group("src")))
            body.append(f'<figure><img src="{src}" alt="{html.escape(alt)}"><figcaption>{inline(alt)}</figcaption></figure>')
            i += 1
            continue
        if line.startswith("> "):
            quote = []
            while i < len(lines) and lines[i].startswith("> "):
                quote.append(lines[i][2:])
                i += 1
            body.append(f"<blockquote><p>{inline(' '.join(quote))}</p></blockquote>")
            continue
        if _ITEM.match(line):
            items = []
            while i < len(lines) and (match := _ITEM.match(lines[i])):
                items.append((len(match.group("indent")), match.group("mark"), match.group("text")))
                i += 1
            body.append(_list_html(items))
            continue
        paragraph = []
        while i < len(lines) and lines[i].strip() and not (
            lines[i].startswith(("#", "> ")) or _ITEM.match(lines[i]) or _IMAGE.match(lines[i].strip())
        ):
            paragraph.append(lines[i].strip())
            i += 1
        body.append(f"<p>{inline(''.join(paragraph))}</p>")
    nav = "".join(f'<li><a href="#{anchor}">{inline(re.sub(r"^\d+\. ", "", text))}</a></li>' for anchor, text in headings)
    # 目录放在第一个小标题前面
    first = next((k for k, part in enumerate(body) if part.startswith("<h2")), len(body))
    body.insert(first, f"<nav>目录<ol>{nav}</ol></nav>")
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{html.escape(title)}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n<main>\n"
        "<!-- 这个文件由 tools/make_tutorial.py 从 docs/TUTORIAL.md 生成，别直接改 -->\n"
        + "\n".join(body)
        + "\n</main>\n</body>\n</html>\n"
    )


def image_paths(markdown: str) -> list[str]:
    """教程里用到的图片（相对 src/ati/tutorial 的路径）。"""
    return [_image_src(m.group("src")) for line in markdown.splitlines() if (m := _IMAGE.match(line.strip()))]


def main() -> int:
    markdown = SOURCE.read_text(encoding="utf-8")
    missing = [path for path in image_paths(markdown) if not (TARGET.parent / path).is_file()]
    if missing:
        print("找不到这些图片：", ", ".join(missing))
        return 1
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(convert(markdown), encoding="utf-8", newline="\n")
    print(f"写好了：{TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
