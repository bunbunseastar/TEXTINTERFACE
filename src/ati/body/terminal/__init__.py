"""文字窗口身体。"""

from ati.body.terminal.terminal_body import TerminalBody
from ati.body.terminal.tray import TrayController, make_app_icon
from ati.body.terminal.typing_engine import TypingEngine, split_clusters
from ati.body.terminal.window import TerminalWindow
from ati.body.terminal.window_controller import TerminalWindowController

__all__ = [
    "TerminalBody",
    "TerminalWindow",
    "TerminalWindowController",
    "TrayController",
    "TypingEngine",
    "make_app_icon",
    "split_clusters",
]
