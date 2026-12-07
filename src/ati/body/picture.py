"""她画的小像素画：检查格子、画成图片。

格式（也写在给她看的动作说明里）：
- rows：从上到下每一行是一串字符，一个字符一个格子；
- 字符 1–9 表示用 colors 里的第 1–9 种颜色涂这一格，「.」表示空着（透明）；
- 各行长短不一时，短的行在右边补空格子。

这里只做纯粹的检查和绘制，尺寸上限由动作系统按 permissions.toml 判断。
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QImage, QPainter

#: 表示空格子的字符
EMPTY_CELL = "."
#: 可以用来涂色的字符：1 对应 colors 的第一种颜色
COLOR_CELLS = "123456789"
MAX_COLORS = len(COLOR_CELLS)
#: 窗口里一张图的最长边最多多少像素（大图把格子缩小，不把窗口撑宽）
MAX_PICTURE_PIXELS = 480


class PictureError(ValueError):
    """格子写得不对。说明给她看，所以用她能照着改的话写。"""


def normalize_rows(rows: list[str] | tuple[str, ...], color_count: int) -> tuple[str, ...]:
    """检查每一格，把各行补成一样长。返回补齐之后的各行。"""
    if not rows:
        raise PictureError("rows 至少要有一行")
    allowed = set(COLOR_CELLS[:color_count]) | {EMPTY_CELL}
    width = max(len(row) for row in rows)
    if width == 0:
        raise PictureError("每一行都是空的，至少要有一个格子")
    painted = False
    for number, row in enumerate(rows, start=1):
        for ch in row:
            if ch not in allowed:
                usable = f"1–{color_count}" if color_count > 1 else "1"
                raise PictureError(
                    f"第 {number} 行有不认识的格子「{ch}」：只能用 {usable}（colors 里的第几种颜色）或「.」（空着）"
                )
            painted = painted or ch != EMPTY_CELL
    if not painted:
        raise PictureError("所有格子都是空的（「.」），至少要涂一格")
    return tuple(row.ljust(width, EMPTY_CELL) for row in rows)


def picture_size(rows: tuple[str, ...]) -> tuple[int, int]:
    """(宽, 高)，单位是格子。"""
    return (len(rows[0]) if rows else 0, len(rows))


def render_picture(rows: tuple[str, ...], colors: list[str] | tuple[str, ...], cell: int) -> QImage:
    """把格子画成图片。每格 cell×cell 像素，空格子透明。rows 要先经过 normalize_rows。"""
    width, height = picture_size(rows)
    cell = max(1, int(cell))
    image = QImage(width * cell, height * cell, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    palette = [QColor(color) for color in colors]
    painter = QPainter(image)
    try:
        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch != EMPTY_CELL:
                    painter.fillRect(x * cell, y * cell, cell, cell, palette[COLOR_CELLS.index(ch)])
    finally:
        painter.end()
    return image


def fitted_cell(cell: int, rows: tuple[str, ...], max_pixels: int = MAX_PICTURE_PIXELS) -> int:
    """格子大小：一般按 cell，但整张图的最长边不超过 max_pixels（至少 1 像素一格）。"""
    side = max(picture_size(rows)) or 1
    return max(1, min(int(cell), int(max_pixels) // side))


def history_picture(item: dict, cell: int = 14, max_pixels: int = 120) -> QImage | None:
    """从保存的格子与调色板重画，最长边不超过 max_pixels 像素（「聊天记录」页里是 120 像素的小图；
    放回窗口时按当时的大小画，见 TerminalBody.show_chat_history）。"""
    try:
        colors = item["colors"]
        rows = normalize_rows(item["rows"], len(colors))
        side = max(picture_size(rows))
        if side > max_pixels or not all(QColor(c).isValid() for c in colors):
            return None
        return render_picture(rows, colors, max(1, min(int(cell), int(max_pixels) // side)))
    except (ValueError, TypeError, IndexError, KeyError):
        return None


def dimmed(image: QImage, opacity: float = 0.45) -> QImage:
    """同一张图的暗一些的样子（已经不能点的图）。"""
    result = QImage(image.size(), QImage.Format.Format_ARGB32)
    result.fill(QColor(0, 0, 0, 0))
    painter = QPainter(result)
    try:
        painter.setOpacity(opacity)
        painter.drawImage(0, 0, image)
    finally:
        painter.end()
    return result
