"""工作区里的文件（P17）：哪些路径能看、列出文件夹、从文字类文件里取出文字、分段。

只有纯函数，不碰 Qt，在后台线程里也能用。

- 路径一律是相对工作区的写法（「收到的/3 一张猫的照片/猫.png」）；绝对路径、「..」、
  指到工作区外面去的快捷方式（符号链接）都不行。
- 文字类：纯文本、PDF（pypdf）、Word .docx（python-docx）、PPT .pptx（python-pptx）、电子书 .epub（标准库 zipfile
  加网页正文提取）。旧的 .doc / .ppt 读不了，照实说。
- 取出的文字只是资料：之后交给一次没有动作可用的摘录，她只看到摘录。
"""
from __future__ import annotations

import posixpath
import re
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from xml.etree import ElementTree

from ati.web.extract import extract_text, tidy
from ati.wishes.service import human_size, kind_of

TEXT_SUFFIXES = frozenset({
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".ini", ".toml", ".yaml", ".yml", ".xml",
    ".html", ".htm", ".srt", ".ass", ".lrc", ".rtf",
})
DOCUMENT_SUFFIXES = frozenset({".pdf", ".docx", ".pptx", ".epub"})
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"})
VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".flv", ".m4v"})
#: 认得、但还读不了的（照实告诉她）
UNSUPPORTED = {
    ".doc": "旧版 Word 文件（.doc）读不了，请用 Word 另存为 .docx",
    ".ppt": "旧版 PPT 文件（.ppt）读不了，请用 PowerPoint 另存为 .pptx",
    ".xls": "表格文件现在读不了（可以另存为 .csv）",
    ".xlsx": "表格文件现在读不了（可以另存为 .csv）",
    ".mobi": "这种电子书格式读不了，只能读 .epub",
    ".azw3": "这种电子书格式读不了，只能读 .epub",
    ".heic": "这种图片格式读不了（可以另存为 .jpg）",
    ".tif": "这种图片格式读不了（可以另存为 .png）",
    ".tiff": "这种图片格式读不了（可以另存为 .png）",
}
#: 一个文件夹最多列出多少项
MAX_LIST = 200
MAX_PATH = 500


class PathRefused(Exception):
    """这个路径不能看（在工作区外面、写法不对、不存在……）。消息可以直接给她看。"""


@dataclass(frozen=True)
class Entry:
    name: str
    #: 相对工作区的路径（用 / 分隔）
    path: str
    is_dir: bool
    size: int
    modified: float

    def describe(self) -> dict:
        if self.is_dir:
            return {"name": self.name, "path": self.path, "kind": "文件夹"}
        return {
            "name": self.name, "path": self.path, "kind": kind_of(self.name), "size": human_size(self.size),
            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(self.modified)),
        }


def resolve_inside(root: Path, relative: str) -> Path:
    """相对工作区的路径 → 真实路径。不在工作区里时报 PathRefused。"""
    text = (relative or "").strip().replace("\\", "/")
    if len(text) > MAX_PATH:
        raise PathRefused("路径太长了")
    if "\x00" in text:
        raise PathRefused("路径里有不能用的字符")
    if text.startswith("/") or PureWindowsPath(text).drive or PureWindowsPath(text).is_absolute():
        raise PathRefused("只能写工作区里的相对路径（例如「收到的/猫.png」），不能写完整的路径")
    parts = [part for part in PurePosixPath(text).parts if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PathRefused("不能用「..」去工作区外面")
    base = root.resolve()
    target = base.joinpath(*parts).resolve() if parts else base
    if target != base and base not in target.parents:
        raise PathRefused("这个路径指到工作区外面去了，不能看")
    return target


def relative_of(root: Path, path: Path) -> str:
    return posixpath.join(*path.resolve().relative_to(root.resolve()).parts) if path.resolve() != root.resolve() else ""


def list_folder(root: Path, relative: str = "") -> tuple[list[Entry], int]:
    """列出工作区里一个文件夹：文件夹在前，再按名字。返回 (列出的, 一共几项)。"""
    folder = resolve_inside(root, relative)
    if not folder.exists():
        raise PathRefused(f"工作区里没有「{relative}」")
    if not folder.is_dir():
        raise PathRefused(f"「{relative}」是一个文件，不是文件夹；要看内容用 read_file")
    entries: list[Entry] = []
    for child in folder.iterdir():
        if child.name.startswith(("~$", ".")) or child.name.lower() == "desktop.ini":
            continue
        try:
            if child.is_symlink():
                resolve_inside(root, relative_of(root, child.parent) + "/" + child.name)
            stat = child.stat()
        except (OSError, PathRefused):
            continue
        rel = relative_of(root, folder)
        path = f"{rel}/{child.name}" if rel else child.name
        entries.append(Entry(child.name, path, child.is_dir(), 0 if child.is_dir() else stat.st_size, stat.st_mtime))
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return entries[:MAX_LIST], len(entries)


def file_kind(path: Path) -> str:
    """text / document / image / video；读不了的报 PathRefused。"""
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in DOCUMENT_SUFFIXES:
        return "document"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix in UNSUPPORTED:
        raise PathRefused(UNSUPPORTED[suffix])
    raise PathRefused(f"「{path.name}」这种文件（{kind_of(path.name)}）读不了")


# ---- 取出文字 ----

def decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_plain(path: Path) -> tuple[str, str]:
    text = decode_text(path.read_bytes())
    if path.suffix.lower() in (".html", ".htm"):
        return extract_text(text)
    if path.suffix.lower() == ".rtf":
        text = _strip_rtf(text)
    return "", tidy(text)


def _strip_rtf(text: str) -> str:
    """很粗地去掉 RTF 的控制字（只求读得出字）。"""
    text = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("latin-1"), text)
    text = re.sub(r"\\par[d]?\b", "\n", text)
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?|[{}]", "", text)
    return text


def read_pdf(path: Path) -> tuple[str, str]:
    from pypdf import PdfReader  # 只有读 PDF 时才用

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:  # noqa: BLE001 - pypdf 的异常种类很多
            raise PathRefused("这个 PDF 有密码，读不了") from exc
    title = ""
    try:
        title = str((reader.metadata or {}).get("/Title") or "")
    except Exception:  # noqa: BLE001
        title = ""
    pages = []
    for number, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - 个别页取不出字，跳过
            text = ""
        if text.strip():
            pages.append(f"〔第 {number} 页〕\n{text.replace(chr(9), ' ').strip()}")
    if not pages:
        raise PathRefused("这个 PDF 里取不出文字（可能是扫描的图片）")
    return title, tidy("\n\n".join(pages))


def read_docx(path: Path) -> tuple[str, str]:
    import docx  # python-docx

    document = docx.Document(str(path))
    lines = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            lines.append(" | ".join(cells))
    title = document.core_properties.title or ""
    return title, tidy("\n".join(lines))


def read_pptx(path: Path) -> tuple[str, str]:
    from pptx import Presentation  # python-pptx

    presentation = Presentation(str(path))
    slides = []
    for number, slide in enumerate(presentation.slides, 1):
        texts = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                texts.append(shape.text_frame.text.strip())
            elif getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    texts.append(" | ".join(cell.text.strip() for cell in row.cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                texts.append(f"（备注）{notes}")
        slides.append(f"〔第 {number} 页〕\n" + "\n".join(texts))
    title = presentation.core_properties.title or ""
    return title, tidy("\n\n".join(slides))


_OPF = "{http://www.idpf.org/2007/opf}"
_DC = "{http://purl.org/dc/elements/1.1/}"


def read_epub(path: Path) -> tuple[str, str]:
    """按书脊（spine）的顺序取出每一章的正文。"""
    try:
        book = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise PathRefused("这个电子书文件坏了，打不开") from exc
    with book:
        try:
            container = ElementTree.fromstring(book.read("META-INF/container.xml"))
            rootfile = next(e for e in container.iter() if e.tag.endswith("rootfile")).attrib["full-path"]
            opf = ElementTree.fromstring(book.read(rootfile))
        except (KeyError, StopIteration, ElementTree.ParseError) as exc:
            raise PathRefused("这个电子书文件的格式不对，读不了") from exc
        base = posixpath.dirname(rootfile)
        title_element = opf.find(f".//{_DC}title")
        title = (title_element.text or "").strip() if title_element is not None else ""
        manifest = {item.get("id"): item.get("href") for item in opf.iter(f"{_OPF}item")}
        chapters = []
        for ref in opf.iter(f"{_OPF}itemref"):
            href = manifest.get(ref.get("idref"))
            if not href:
                continue
            name = posixpath.normpath(posixpath.join(base, href.split("#", 1)[0]))
            try:
                html_text = decode_text(book.read(name))
            except KeyError:
                continue
            _chapter_title, body = extract_text(html_text)
            if body.strip():
                chapters.append(body.strip())
    if not chapters:
        raise PathRefused("这本电子书里取不出文字")
    return title, tidy("\n\n".join(chapters))


READERS = {".pdf": read_pdf, ".docx": read_docx, ".pptx": read_pptx, ".epub": read_epub}


def read_text_of(path: Path) -> tuple[str, str]:
    """文字类文件 → (标题, 正文)。取不出字时报 PathRefused；文件坏了时也是。"""
    reader = READERS.get(path.suffix.lower(), read_plain)
    try:
        return reader(path)
    except PathRefused:
        raise
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise PathRefused(f"「{path.name}」打不开或者坏了：{exc}") from exc
    except Exception as exc:  # noqa: BLE001 - 第三方库的异常种类很多，坏文件都按打不开算
        raise PathRefused(f"「{path.name}」打不开或者坏了（{type(exc).__name__}）") from exc


def split_parts(text: str, part_chars: int) -> list[str]:
    """分段：每段不超过 part_chars 个字，尽量在段落（再不行在句子）处断开。"""
    text = text.strip()
    if len(text) <= part_chars:
        return [text] if text else []
    parts: list[str] = []
    rest = text
    while rest:
        if len(rest) <= part_chars:
            parts.append(rest)
            break
        window = rest[:part_chars]
        cut = window.rfind("\n\n")
        if cut < part_chars // 2:
            cut = window.rfind("\n")
        if cut < part_chars // 2:
            cut = max(window.rfind(mark) for mark in "。！？.!?")
            cut = cut + 1 if cut >= part_chars // 2 else part_chars
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [part for part in parts if part]
