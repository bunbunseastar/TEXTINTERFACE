"""屏幕分享的截图（P23，1.25.0）。只截用户选的那一块，图只在内存里，用完就丢，不存盘、不进日志。

- 一块区域：用 Qt 截那几个像素（在 GUI 主线程里，很快）；
- 一个窗口：用 Windows 的 PrintWindow 只画那一个窗口（被别的窗口挡着也只截它自己，不会截到挡在上面的东西）。
  对方程序卡住时 PrintWindow 可能要等，所以放在后台线程里截（见 service.py）；
- 标记和「停」按钮的小窗口设成「截屏时看不见」（Windows 10 2004 以后才有），免得她看到的画面里有这些框。

「画面和上一眼几乎一样」：把画面缩成 32×18 的灰度小图，比每个点差多少，平均差不到 UNCHANGED_BELOW 就算没变。
"""
from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QWidget

log = logging.getLogger("ati.screen.capture")

#: 画面平均变化不到这么多（0–1）算「和上一眼几乎一样」
UNCHANGED_BELOW = 0.02
#: 比较画面用的小图大小
FINGERPRINT_SIZE = (32, 18)
#: 窗口标题在列表里最多显示多少字
MAX_TITLE_CHARS = 80


@dataclass(frozen=True)
class WindowInfo:
    """列表里的一个窗口。标题只给用户挑的时候看，不进日志。"""

    hwnd: int
    title: str
    program: str

    @property
    def label(self) -> str:
        return f"{self.title} — {self.program}" if self.program else self.title


# ---- 比较画面 ----

def fingerprint(image: QImage) -> bytes:
    """画面 → 32×18 的灰度小图（576 个字节），用来比较两眼之间变了多少。"""
    width, height = FINGERPRINT_SIZE
    small = image.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_Grayscale8)
    raw = bytes(small.constBits())
    line = small.bytesPerLine()
    return b"".join(raw[row * line: row * line + width] for row in range(height))


def difference(before: bytes | None, after: bytes) -> float:
    """两张小图差多少：0 一模一样，1 完全相反。没有上一眼时是 1。"""
    if not before or len(before) != len(after):
        return 1.0
    return sum(abs(a - b) for a, b in zip(before, after, strict=True)) / (255 * len(after))


# ---- 截一块区域 ----

def grab_region(rect: QRect) -> QImage:
    """截屏幕上的一块（Qt 的逻辑坐标，可以跨几块屏幕）。只能在 GUI 主线程里调。"""
    result = QImage(rect.size(), QImage.Format.Format_RGB32)
    result.fill(Qt.GlobalColor.black)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    for screen in QGuiApplication.screens():
        geometry = screen.geometry()
        part = rect.intersected(geometry)
        if part.isEmpty():
            continue
        local = part.translated(-geometry.topLeft())
        pixmap = screen.grabWindow(0, local.x(), local.y(), local.width(), local.height())
        painter.drawPixmap(QRect(part.topLeft() - rect.topLeft(), part.size()), pixmap)
    painter.end()
    return result


# ---- 坐标：Windows 的真实像素 ↔ Qt 的逻辑坐标 ----

def native_to_logical(left: int, top: int, right: int, bottom: int) -> QRect:
    """Windows 报的窗口位置（真实像素）→ Qt 的逻辑坐标。Qt 6 在 Windows 上每块屏幕的左上角两边一样，大小按缩放比例除。"""
    center = QPoint((left + right) // 2, (top + bottom) // 2)
    for screen in QGuiApplication.screens():
        geometry, ratio = screen.geometry(), screen.devicePixelRatio()
        native = QRect(geometry.topLeft(), geometry.size() * ratio)
        if native.contains(center):
            origin = geometry.topLeft()
            return QRect(
                QPoint(origin.x() + round((left - origin.x()) / ratio), origin.y() + round((top - origin.y()) / ratio)),
                QPoint(origin.x() + round((right - origin.x()) / ratio) - 1,
                       origin.y() + round((bottom - origin.y()) / ratio) - 1),
            )
    return QRect(QPoint(left, top), QPoint(right - 1, bottom - 1))


# ---- 截屏时看不见 ----

def exclude_from_capture(widget: QWidget) -> bool:
    """让这个小窗口在截屏里看不见（标记和「停」按钮用）。做不到（太旧的 Windows）时返回 False。"""
    if sys.platform != "win32":
        return False
    import ctypes

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        return bool(user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(widget.winId())), 0x11))
    except (OSError, AttributeError):
        return False


# ---- 窗口 ----

class WindowGrabber:
    """列出能给她看的窗口、只截一个窗口。只在 Windows 上能用。"""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        dwmapi = ctypes.WinDLL("dwmapi")
        handle = ctypes.c_void_p
        user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, handle, wintypes.LPARAM), wintypes.LPARAM]
        for name in ("IsWindow", "IsWindowVisible", "IsIconic"):
            getattr(user32, name).argtypes = [handle]
            getattr(user32, name).restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [handle]
        user32.GetWindowTextW.argtypes = [handle, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindow.argtypes = [handle, wintypes.UINT]
        user32.GetWindow.restype = handle
        user32.GetWindowLongW.argtypes = [handle, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetWindowThreadProcessId.argtypes = [handle, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowRect.argtypes = [handle, ctypes.POINTER(wintypes.RECT)]
        user32.GetClassNameW.argtypes = [handle, wintypes.LPWSTR, ctypes.c_int]
        user32.GetDC.argtypes = [handle]
        user32.GetDC.restype = handle
        user32.ReleaseDC.argtypes = [handle, handle]
        user32.PrintWindow.argtypes = [handle, handle, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL
        gdi32.CreateCompatibleDC.argtypes = [handle]
        gdi32.CreateCompatibleDC.restype = handle
        gdi32.CreateCompatibleBitmap.argtypes = [handle, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = handle
        gdi32.SelectObject.argtypes = [handle, handle]
        gdi32.SelectObject.restype = handle
        gdi32.DeleteObject.argtypes = [handle]
        gdi32.DeleteDC.argtypes = [handle]
        gdi32.GetDIBits.argtypes = [handle, handle, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
                                    wintypes.UINT]
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = handle
        kernel32.QueryFullProcessImageNameW.argtypes = [handle, wintypes.DWORD, wintypes.LPWSTR,
                                                        ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [handle]
        dwmapi.DwmGetWindowAttribute.argtypes = [handle, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        self._user32, self._gdi32, self._kernel32, self._dwmapi = user32, gdi32, kernel32, dwmapi

    def windows(self) -> list[WindowInfo]:
        """能给她看的窗口：看得见、有标题、不是工具小窗、不是这个程序自己的窗口。按 Windows 的前后顺序。"""
        ctypes, wintypes = self._ctypes, self._wintypes
        found: list[WindowInfo] = []
        own = os.getpid()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)
        def visit(hwnd, _param):
            try:
                info = self._describe(hwnd, own)
            except OSError:
                info = None
            if info is not None:
                found.append(info)
            return True

        self._user32.EnumWindows(visit, 0)
        return found

    def _describe(self, hwnd, own_pid: int) -> WindowInfo | None:
        ctypes, wintypes, user32 = self._ctypes, self._wintypes, self._user32
        if not hwnd or not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # GW_OWNER
            return None
        if user32.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
            return None
        if self._cloaked(hwnd):
            return None
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own_pid:
            return None
        klass = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, klass, 64)
        if klass.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return None
        bounds = self.bounds(hwnd)
        if bounds is None or bounds[2] - bounds[0] < 40 or bounds[3] - bounds[1] < 40:
            if not user32.IsIconic(hwnd):
                return None
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        text = " ".join(title.value.split())
        if len(text) > MAX_TITLE_CHARS:
            text = text[:MAX_TITLE_CHARS] + "…"
        return WindowInfo(int(hwnd), text, self._program(pid.value))

    def _cloaked(self, hwnd) -> bool:
        value = self._ctypes.c_int(0)
        result = self._dwmapi.DwmGetWindowAttribute(hwnd, 14, self._ctypes.byref(value), 4)  # DWMWA_CLOAKED
        return result == 0 and value.value != 0

    def _program(self, pid: int) -> str:
        ctypes, wintypes = self._ctypes, self._wintypes
        process = self._kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return ""
        try:
            size = wintypes.DWORD(512)
            buffer = ctypes.create_unicode_buffer(512)
            if not self._kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                return ""
            return os.path.basename(buffer.value)
        finally:
            self._kernel32.CloseHandle(process)

    def alive(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindow(self._ctypes.c_void_p(hwnd)))

    def minimized(self, hwnd: int) -> bool:
        return bool(self._user32.IsIconic(self._ctypes.c_void_p(hwnd)))

    def bounds(self, hwnd) -> tuple[int, int, int, int] | None:
        """窗口看得见的那一块（真实像素，不含看不见的拖动边）。窗口没了时是 None。"""
        ctypes, wintypes = self._ctypes, self._wintypes
        rect = wintypes.RECT()
        handle = ctypes.c_void_p(int(hwnd))
        if self._dwmapi.DwmGetWindowAttribute(handle, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:  # 可见边界
            if not self._user32.GetWindowRect(handle, ctypes.byref(rect)):
                return None
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        return rect.left, rect.top, rect.right, rect.bottom

    def grab(self, hwnd: int) -> QImage | None:
        """只画这一个窗口（被挡着也行）。窗口没了、最小化了、画不出来时是 None。可以在后台线程里调。"""
        ctypes, wintypes, user32, gdi32 = self._ctypes, self._wintypes, self._user32, self._gdi32
        handle = ctypes.c_void_p(hwnd)
        if not user32.IsWindow(handle) or user32.IsIconic(handle):
            return None
        outer = wintypes.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(outer)):
            return None
        width, height = outer.right - outer.left, outer.bottom - outer.top
        if width <= 0 or height <= 0 or width * height > 64_000_000:
            return None
        screen_dc = user32.GetDC(None)
        memory_dc = gdi32.CreateCompatibleDC(screen_dc)
        bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
        old = gdi32.SelectObject(memory_dc, bitmap)
        try:
            if not user32.PrintWindow(handle, memory_dc, 2):  # PW_RENDERFULLCONTENT
                return None
            header = (ctypes.c_uint32 * 10)()
            # BITMAPINFOHEADER：大小 40、宽、高（负数是从上往下）、1 个平面、32 位、不压缩
            header[0], header[1], header[2] = 40, width, ctypes.c_uint32(-height).value
            header[3] = 1 | (32 << 16)
            pixels = ctypes.create_string_buffer(width * height * 4)
            gdi32.SelectObject(memory_dc, old)
            old = None
            if not gdi32.GetDIBits(memory_dc, bitmap, 0, height, pixels, header, 0):
                return None
            image = QImage(pixels.raw, width, height, width * 4, QImage.Format.Format_RGB32).copy()
        finally:
            if old is not None:
                gdi32.SelectObject(memory_dc, old)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(memory_dc)
            user32.ReleaseDC(None, screen_dc)
        visible = self.bounds(hwnd)
        if visible is not None:
            crop = QRect(visible[0] - outer.left, visible[1] - outer.top,
                         visible[2] - visible[0], visible[3] - visible[1]).intersected(image.rect())
            if not crop.isEmpty():
                image = image.copy(crop)
        return image
