"""与系统窗口直接打交道的少量操作：标题栏配色、不抢焦点地恢复窗口。

窗口使用系统原生的标题栏（拖动、缩放、最小化都由系统处理）。Windows 默认会给
标题栏涂上用户的主题强调色，与黑色终端风格不搭。Windows 11 允许每个窗口单独指定
标题栏颜色，这里用它把标题栏改成深色。

Qt 把最小化的窗口恢复出来时会同时把它激活，抢走用户正在使用的窗口的键盘焦点。
角色自己恢复窗口时不应该打断用户，所以这里直接请系统「恢复但不激活」。

只影响本程序自己的窗口，不修改任何系统设置。在不支持的系统上什么也不做。
"""
from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger("ati.body.frame")

# dwmapi.h 中的属性编号（Windows 11 build 22000 起支持）
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36


def hex_to_colorref(color: str) -> int:
    """把 "#rrggbb" 转成 Windows 的 COLORREF（0x00bbggrr）。"""
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return (blue << 16) | (green << 8) | red


def apply_title_bar_colors(window_id: int, background: str, text: str) -> bool:
    """设置窗口标题栏的背景色和文字颜色。返回是否设置成功。"""
    if sys.platform != "win32":
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
    except (AttributeError, OSError):
        return False

    hwnd = ctypes.c_void_p(int(window_id))
    ok = True
    for attribute, color in (
        (_DWMWA_CAPTION_COLOR, background),
        (_DWMWA_BORDER_COLOR, background),
        (_DWMWA_TEXT_COLOR, text),
    ):
        value = ctypes.c_uint32(hex_to_colorref(color))
        try:
            result = dwmapi.DwmSetWindowAttribute(
                hwnd, ctypes.c_uint32(attribute), ctypes.byref(value), ctypes.sizeof(value)
            )
        except OSError:
            return False
        ok = ok and result == 0
    if not ok:
        log.debug("系统不支持自定义标题栏颜色，保留系统默认外观")
    return ok


_SW_SHOWNOACTIVATE = 4


def restore_without_activating(window_id: int) -> bool:
    """把最小化的窗口恢复到原来的大小和位置，但不把它变成当前窗口。

    返回是否交给了系统处理。返回 False 时调用方应改用 Qt 自己的方式。
    Qt 会在下一轮事件处理时得知窗口状态已经改变。
    """
    if sys.platform != "win32":
        return False
    try:
        ctypes.windll.user32.ShowWindow(ctypes.c_void_p(int(window_id)), _SW_SHOWNOACTIVATE)
    except (AttributeError, OSError):
        return False
    return True


_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010


def bring_to_front_without_activating(window_id: int, *, keep_on_top: bool = False) -> bool:
    """把窗口放到其他普通窗口的最上面，但不把它变成当前窗口（用户正在打字的地方不变）。

    先临时设为置顶再取消：取消置顶的窗口会停在普通窗口的最上面。窗口本来就置顶着（keep_on_top）时
    不取消，否则会把置顶弄丢。返回是否交给了系统处理。
    """
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = ctypes.c_void_p(int(window_id))
        flags = _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE
        user32.SetWindowPos(hwnd, ctypes.c_void_p(_HWND_TOPMOST), 0, 0, 0, 0, flags)
        if not keep_on_top:
            user32.SetWindowPos(hwnd, ctypes.c_void_p(_HWND_NOTOPMOST), 0, 0, 0, 0, flags)
    except (AttributeError, OSError):
        return False
    return True
