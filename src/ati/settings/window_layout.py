"""data/window_layout.json：上一次退出时她的窗口在哪、多大、她用的字号和文字颜色、窗口置顶没有。下次启动时照着恢复。

    {"x": 840, "y": 120, "width": 420, "height": 300, "font_size": 14, "text_color": "#b8e6bd", "always_on_top": false}

- x、y 是窗口（包括标题栏）左上角在屏幕上的位置；width、height 是窗口里面的大小（不含标题栏和边框）。
  最大化、最小化着退出时，记的是还原以后的大小，位置用上一次记下的。
- font_size、text_color 是她最后用的字号和文字颜色（她用改字号、改文字颜色的动作改的）。
- always_on_top 是窗口置顶没有（你在右键菜单或托盘里点的）。
- 文件里没有 text_color、always_on_top，或者写得不对时，这两样按 config/app.toml 的设置。透明度不记。
- 文件坏了、内容不对时不阻止启动：忽略它，按 config/app.toml 的 [window] 和 [appearance] 启动，并在日志里说明。
- 不想恢复的话，把 config/app.toml 的 [window] remember_layout 改成 false。
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from ati.settings.model_choices import write_text_atomically

FILENAME = "window_layout.json"

log = logging.getLogger("ati.window")

_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class WindowLayout:
    x: int | None
    y: int | None
    width: int
    height: int
    font_size: int
    text_color: str | None = None
    always_on_top: bool | None = None


class WindowLayoutStore:
    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / FILENAME

    def load(self) -> WindowLayout | None:
        """读上一次记下的。没有、或者读不出来时返回 None。"""
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            position = (data.get("x"), data.get("y"))
            if not all(isinstance(value, int) for value in position):
                position = (None, None)
            color = data.get("text_color")
            on_top = data.get("always_on_top")
            layout = WindowLayout(
                x=position[0], y=position[1],
                width=int(data["width"]), height=int(data["height"]), font_size=int(data["font_size"]),
                text_color=color.lower() if isinstance(color, str) and _COLOR.match(color) else None,
                always_on_top=on_top if isinstance(on_top, bool) else None,
            )
        except (OSError, UnicodeDecodeError, ValueError, TypeError, KeyError, AttributeError) as exc:
            log.warning("上一次的窗口位置和大小读不出来（%s：%s），按 config/app.toml 的设置启动", self.path, exc)
            return None
        if layout.width <= 0 or layout.height <= 0 or layout.font_size <= 0:
            log.warning("上一次的窗口位置和大小不对（%s），按 config/app.toml 的设置启动", self.path)
            return None
        return layout

    def save(self, layout: WindowLayout) -> None:
        try:
            write_text_atomically(self.path, json.dumps(asdict(layout), ensure_ascii=False) + "\n")
        except OSError as exc:
            log.warning("记不下这次的窗口位置和大小（%s）：%s", self.path, exc)
