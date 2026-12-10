"""替用户切歌、暂停（1.24.0，陪听歌加强第四步）：按网易云自己的全局快捷键。

用户 2026-12-09 定的：「只在你叫她切时才切」。试过的路子（在用户电脑上的网易云 3.1）：
- 给网易云窗口发 WM_APPCOMMAND（下一首、上一首、暂停、播放）：网易云不理；「播放/暂停」它不处理，
  Windows 就把它转给了当时在「媒体控制」里的别的程序（用户开着的 B 站视频被暂停了）——**会串到别的程序，不能用**；
- 按网易云的全局快捷键（默认 Ctrl+Alt+→ 下一首、Ctrl+Alt+← 上一首、Ctrl+Alt+P 播放/暂停）：成了。
  全局快捷键是网易云向 Windows 登记的，按下去只有登记的那个程序收到，别的程序收不到。

按之前都要过这几关（见 MusicControl.check）：
- 这个组合键现在**确实有程序登记着**（自己试着登记一下：登记得上说明没人占着，马上撤掉、不按——
  网易云没开全局快捷键时，按下去会落到前台的程序里）；
- 用户这时没按着 Ctrl、Alt、Shift、Win（不然会把用户正按着的键弄乱）。
网易云开没开、在放的是不是网易云的歌、是不是用户叫的，由 service.py 管。
"""
from __future__ import annotations

import ctypes
import logging
import sys
from dataclasses import dataclass

log = logging.getLogger("ati.music.control")

COMMANDS = {"next": "下一首", "previous": "上一首", "pause": "暂停", "resume": "接着放"}

_MODIFIERS = {"ctrl": (0x11, 0x2), "alt": (0x12, 0x1), "shift": (0x10, 0x4), "win": (0x5B, 0x8)}
_KEYS = {
    "right": (0x27, True), "left": (0x25, True), "up": (0x26, True), "down": (0x28, True),
    "space": (0x20, False), "home": (0x24, True), "end": (0x23, True), "pageup": (0x21, True), "pagedown": (0x22, True),
    **{f"f{n}": (0x6F + n, False) for n in range(1, 13)},
    **{chr(c): (ord(chr(c).upper()), False) for c in range(ord("a"), ord("z") + 1)},
    **{str(d): (0x30 + d, False) for d in range(10)},
}
_ALIASES = {"→": "right", "←": "left", "↑": "up", "↓": "down", "control": "ctrl", "windows": "win", "空格": "space"}
#: 用来试着登记的编号（马上撤掉）
_PROBE_ID = 0x7A31


@dataclass(frozen=True)
class Combo:
    """一个组合键，比如 Ctrl+Alt+Right。"""

    text: str
    modifiers: tuple[str, ...]
    key: str

    @property
    def vk(self) -> int:
        return _KEYS[self.key][0]

    @property
    def extended(self) -> bool:
        return _KEYS[self.key][1]

    @property
    def flags(self) -> int:
        result = 0
        for name in self.modifiers:
            result |= _MODIFIERS[name][1]
        return result


def parse_combo(text: str) -> Combo:
    """「Ctrl+Alt+Right」「ctrl + alt + →」「Ctrl+Alt+P」→ Combo。至少要有 Ctrl 或 Alt（不然会和打字撞上）。"""
    parts = [part.strip().casefold() for part in str(text).replace("＋", "+").split("+") if part.strip()]
    parts = [_ALIASES.get(part, part) for part in parts]
    if len(parts) < 2:
        raise ValueError(f"「{text}」不像组合键：要写成 Ctrl+Alt+Right 这样")
    *mods, key = parts
    unknown = [m for m in mods if m not in _MODIFIERS]
    if unknown:
        raise ValueError(f"「{text}」里的 {'、'.join(unknown)} 不是 Ctrl、Alt、Shift、Win")
    if key not in _KEYS:
        raise ValueError(f"「{text}」最后的键「{key}」认不出：可以是字母、数字、F1–F12、Right、Left、Up、Down、Space")
    if not ({"ctrl", "alt"} & set(mods)):
        raise ValueError(f"「{text}」里至少要有 Ctrl 或 Alt")
    ordered = tuple(m for m in _MODIFIERS if m in mods)
    return Combo("+".join([m.capitalize() for m in ordered] + [key.capitalize() if len(key) > 1 else key.upper()]),
                  ordered, key)


class KeyPresser:
    """真的去问 Windows、真的按键。测试里换成假的。"""

    def __init__(self) -> None:
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None

    def registered_by_someone(self, combo: Combo) -> bool:
        """这个组合键现在有没有程序登记着：自己试着登记，登记得上就马上撤掉、说没有。"""
        user32 = self._user32
        if user32 is None:
            return False
        if user32.RegisterHotKey(None, _PROBE_ID, combo.flags | 0x4000, combo.vk):  # 0x4000：按住不重复
            user32.UnregisterHotKey(None, _PROBE_ID)
            return False
        return ctypes.get_last_error() == 1409  # ERROR_HOTKEY_ALREADY_REGISTERED

    def modifiers_held(self) -> bool:
        user32 = self._user32
        if user32 is None:
            return False
        return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk, _flag in _MODIFIERS.values())

    def press(self, combo: Combo) -> bool:
        user32 = self._user32
        if user32 is None:
            return False
        from ctypes import wintypes

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class _Union(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _Union)]

        keys = [(_MODIFIERS[m][0], False) for m in combo.modifiers] + [(combo.vk, combo.extended)]
        sequence = [(vk, ext, False) for vk, ext in keys] + [(vk, ext, True) for vk, ext in reversed(keys)]
        inputs = (INPUT * len(sequence))()
        for item, (vk, ext, up) in zip(inputs, sequence):
            item.type = 1  # INPUT_KEYBOARD
            item.ki.wVk = vk
            item.ki.dwFlags = (0x1 if ext else 0) | (0x2 if up else 0)
        sent = user32.SendInput(len(sequence), inputs, ctypes.sizeof(INPUT))
        return sent == len(sequence)


class MusicControl:
    def __init__(self, presser: KeyPresser | None = None) -> None:
        self.presser = presser if presser is not None else KeyPresser()

    def check(self, combo: Combo) -> str | None:
        """按之前的检查：不能按时返回原因（给她看）。"""
        if not self.presser.registered_by_someone(combo):
            return (f"网易云的全局快捷键 {combo.text} 现在没有程序登记着（网易云「设置」→「快捷键」里的「启用全局快捷键」"
                    "可能没开，或者键改了）：按下去会落到别的程序里，所以没按")
        if self.presser.modifiers_held():
            return "用户这时正按着 Ctrl、Alt、Shift 或 Win，怕弄乱用户按的键，这次没按"
        return None

    def press(self, combo: Combo) -> bool:
        ok = self.presser.press(combo)
        log.info("切歌：按了 %s（%s）", combo.text, "送出了" if ok else "没送出去")
        return ok


def combos_from(settings) -> dict[str, Combo]:
    """设置里的三个键 → {"next": Combo, "previous": Combo, "toggle": Combo}。写错的抛 ValueError。"""
    return {
        "next": parse_combo(settings.netease_next_key),
        "previous": parse_combo(settings.netease_previous_key),
        "toggle": parse_combo(settings.netease_play_pause_key),
    }

