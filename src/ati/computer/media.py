"""图片和视频（P17）：把图片缩小编码成发给「看图」模型的样子；用 ffmpeg 读视频的时长、抽几帧；下载 ffmpeg。

- 图片用 Qt 的 QImage 读和缩小（不另装图片库），最长边不超过 MAX_IMAGE_SIDE，编码成 JPEG。
- ffmpeg 不随程序打包。找的顺序：「设置」→「电脑」里填的位置 → 程序下载的那份（数据文件夹 tools/ffmpeg/）→ 系统里装的。
  运行时只用固定的参数（读时长、在某个时间点取一帧），参数里只有文件路径，不经过 shell。
- 下载：只在 Windows 上由程序下载（gyan.dev 的 essentials 版本，核对 SHA-256 之后只取出 ffmpeg.exe），
  用户同意了才下。别的系统请用系统的包管理器装。
这里的函数都可以在后台线程里调用。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage

from ati.computer.files import PathRefused
from ati.llm.base import CancelToken, LLMImage

log = logging.getLogger("ati.computer")

#: 发给看图模型的图片最长边（像素）
MAX_IMAGE_SIDE = 1280
#: 视频抽出的帧最长边
MAX_FRAME_SIDE = 768
JPEG_QUALITY = 85

FFMPEG_DIR = Path("tools") / "ffmpeg"
FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_SHA_URL = FFMPEG_URL + ".sha256"
#: 下载的压缩包最大多少（字节），防止下到别的东西
FFMPEG_MAX_BYTES = 400 * 1024 * 1024
#: 运行 ffmpeg 一次最多等几秒
FFMPEG_TIMEOUT = 60


def encode_image(image: QImage, max_side: int = MAX_IMAGE_SIDE) -> LLMImage:
    if image.isNull():
        raise PathRefused("图片打不开")
    if max(image.width(), image.height()) > max_side:
        image = image.scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    if image.hasAlphaChannel():
        flat = QImage(image.size(), QImage.Format.Format_RGB32)
        flat.fill(Qt.GlobalColor.white)
        from PySide6.QtGui import QPainter

        painter = QPainter(flat)
        painter.drawImage(0, 0, image)
        painter.end()
        image = flat
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPEG", JPEG_QUALITY)
    buffer.close()
    return LLMImage(media_type="image/jpeg", data=base64.b64encode(bytes(data)).decode("ascii"))


def load_image(path: Path) -> tuple[LLMImage, str]:
    """图片文件 → (发给模型的图片, 「1920×1080」)。"""
    image = QImage(str(path))
    if image.isNull():
        raise PathRefused(f"「{path.name}」打不开（可能不是图片，或者坏了）")
    return encode_image(image), f"{image.width()}×{image.height()}"


# ---- ffmpeg ----

def find_ffmpeg(configured: str, data_root: Path) -> Path | None:
    """ffmpeg 在哪里；找不到时为 None。"""
    if configured.strip():
        path = Path(configured.strip())
        return path if path.is_file() else None
    name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    downloaded = data_root / FFMPEG_DIR / name
    if downloaded.is_file():
        return downloaded
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def can_download_ffmpeg() -> bool:
    return sys.platform == "win32"


def _run(args: list[str], timeout: float = FFMPEG_TIMEOUT) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(args, capture_output=True, timeout=timeout, creationflags=flags, check=False)


@dataclass(frozen=True)
class VideoInfo:
    seconds: float
    size: str = ""
    codec: str = ""
    has_audio: bool = False

    def describe(self) -> str:
        minutes, seconds = divmod(int(round(self.seconds)), 60)
        parts = [f"时长 {minutes} 分 {seconds} 秒" if minutes else f"时长 {seconds} 秒"]
        if self.size:
            parts.append(f"画面 {self.size}")
        parts.append("有声音" if self.has_audio else "没有声音")
        return "，".join(parts)


_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO = re.compile(r"Stream #[^\n]*Video:\s*([a-zA-Z0-9_]+)[^\n]*?\b(\d{2,5})x(\d{2,5})\b")


def parse_info(stderr: str) -> VideoInfo:
    match = _DURATION.search(stderr)
    if not match:
        raise PathRefused("读不出这个视频的时长（可能不是视频，或者坏了）")
    hours, minutes, seconds = match.groups()
    total = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    video = _VIDEO.search(stderr)
    return VideoInfo(
        seconds=total,
        size=f"{video.group(2)}×{video.group(3)}" if video else "",
        codec=video.group(1) if video else "",
        has_audio=bool(re.search(r"Stream #[^\n]*Audio:", stderr)),
    )


def video_info(ffmpeg: Path, path: Path) -> VideoInfo:
    # ffmpeg 只给输入不给输出时会报错退出，但时长等信息已经写在 stderr 里
    result = _run([str(ffmpeg), "-hide_banner", "-i", str(path)])
    return parse_info(result.stderr.decode("utf-8", errors="replace"))


def frame_times(seconds: float, count: int) -> list[float]:
    """均匀取 count 个时间点（不取开头和结尾那一下）。"""
    if seconds <= 0:
        return [0.0]
    count = max(1, count)
    return [round(seconds * (index + 1) / (count + 1), 2) for index in range(count)]


def grab_frame(ffmpeg: Path, path: Path, at: float, cancel: CancelToken | None = None) -> LLMImage:
    if cancel is not None:
        cancel.raise_if_cancelled()
    result = _run([
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(path),
        "-frames:v", "1", "-vf", f"scale='min({MAX_FRAME_SIDE},iw)':-2", "-f", "image2pipe", "-c:v", "png", "pipe:1",
    ])
    image = QImage.fromData(result.stdout, "PNG")
    if image.isNull():
        raise PathRefused(f"第 {at:.0f} 秒的画面取不出来")
    return encode_image(image, MAX_FRAME_SIDE)


def download_ffmpeg(data_root: Path, *, cancel: CancelToken, progress: Callable[[int, int], None] | None = None,
                    opener: Callable[..., object] = urllib.request.urlopen) -> Path:
    """下载 ffmpeg（只在 Windows 上）。返回 ffmpeg.exe 的位置。出错时报 OSError / ValueError。"""
    if not can_download_ffmpeg():
        raise ValueError("只能在 Windows 上由程序下载 ffmpeg；别的系统请用系统的包管理器安装")
    target_dir = data_root / FFMPEG_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    with opener(FFMPEG_SHA_URL, timeout=30) as response:  # type: ignore[attr-defined]
        expected = response.read(200).decode("ascii", errors="replace").split()[0].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("下载页给的校验码不对，没有下载")
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="ati-ffmpeg-", dir=target_dir) as tmp:
        archive = Path(tmp) / "ffmpeg.zip"
        with opener(FFMPEG_URL, timeout=60) as response, archive.open("wb") as out:  # type: ignore[attr-defined]
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            while True:
                cancel.raise_if_cancelled()
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                done += len(chunk)
                if done > FFMPEG_MAX_BYTES:
                    raise ValueError("下载的文件比预计的大很多，停下了")
                digest.update(chunk)
                out.write(chunk)
                if progress is not None:
                    progress(done, total)
        if digest.hexdigest() != expected:
            raise ValueError("下载的文件和校验码对不上（可能没下完整），没有使用")
        with zipfile.ZipFile(archive) as bundle:
            member = next((n for n in bundle.namelist() if n.endswith("/bin/ffmpeg.exe")), None)
            if member is None:
                raise ValueError("下载的压缩包里没有 ffmpeg.exe")
            partial = target_dir / "ffmpeg.exe.part"
            with bundle.open(member) as source, partial.open("wb") as out:
                shutil.copyfileobj(source, out)
        final = target_dir / "ffmpeg.exe"
        os.replace(partial, final)
    log.info("ffmpeg 已下载到 %s", final)
    return final
