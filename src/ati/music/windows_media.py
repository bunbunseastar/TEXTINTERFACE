"""Windows：读「媒体控制」里在放的歌，读系统音量表。只用 Windows 自带的接口（ctypes），不加依赖。

读什么（用户 2026-12-09 定的 P22）：
- 歌名、歌手、在放还是暂停：Windows 的「媒体控制」（锁屏和音量浮窗上显示歌名的那个）。
  **只看网易云音乐、QQ音乐、Spotify 三家**：别的软件（浏览器、视频网站……）报的东西连读都不读。
  不碰播放：不切歌、不暂停（接口里那些方法一个都不调）。
- 后路（用户 2026-12-09 同意，1.20.1）：网易云 3.1 不把歌报给媒体控制。媒体控制里没有这三家时，
  找这三家**自己的程序**（cloudmusic.exe、QQMusic.exe、Spotify.exe）的顶层窗口，只读窗口标题，
  标题像「歌名 - 歌手」才算。先认程序、是这三家才读标题：别的软件的窗口标题一概不读；窗口里的其他内容不读。
  标题看不出在放还是暂停，所以这样读到的歌 state_known 为 False。
- 音量起伏：系统默认放音设备的「音量表」峰值（音量合成器里那根绿条），一个 0–1 的数。
  这不是录音：拿不到声音本身，只有「现在有多响」。只在她跟着晃的时候读，读到的数只在内存里用来对拍子。

在一个后台线程里读，界面线程只拿结果（latest / take_levels），模型调用和界面都不会被卡住。
不是 Windows、或者接口用不了时，什么都读不到（latest 一直是 None，problem 里写着原因）。
"""
from __future__ import annotations

import collections
import logging
import sys
import threading
import time
import uuid
from dataclasses import dataclass

log = logging.getLogger("ati.music.media")

#: 只看这三家。按「应用的标识」（AUMID）里有没有这几个字认：网易云是 cloudmusic.exe，QQ音乐是 QQMusic.exe，
#: Spotify 有 Spotify.exe 和应用商店版（SpotifyAB.SpotifyMusic_…!Spotify）两种
PLAYERS: tuple[tuple[str, str], ...] = (
    ("cloudmusic", "网易云音乐"),
    ("qqmusic", "QQ音乐"),
    ("spotify", "Spotify"),
)

#: 媒体控制报的播放状态（GlobalSystemMediaTransportControlsSessionPlaybackStatus）
_STATUS_PLAYING = 4
_STATUS_PAUSED = 5

#: 多久问一次在放什么（秒）
POLL_SECONDS = 2.0
#: 跟着晃的时候，一秒读几次音量表
METER_RATE = 40
#: 音量表最多攒多少个数等界面线程来拿（约 15 秒）
_MAX_LEVELS = METER_RATE * 15
#: 默认放音设备可能换（插耳机）：隔这么久重新找一次
_METER_REFRESH_SECONDS = 10.0


def player_of(app_id: str) -> str | None:
    """应用的标识 → 播放器的名字；不是那三家时为 None。"""
    lowered = app_id.lower()
    for key, name in PLAYERS:
        if key in lowered:
            return name
    return None


@dataclass(frozen=True)
class NowPlaying:
    """一个播放器现在的样子（只有那三家）。"""

    player: str
    title: str
    artist: str
    playing: bool
    #: 播放器报了在放还是暂停（从窗口标题读到的不知道，playing 只是「标题上有歌」）
    state_known: bool = True

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.player, self.title, self.artist)


def pick(sessions: list[NowPlaying]) -> NowPlaying | None:
    """好几家同时开着时：在放的优先，都没在放就取第一个（暂停着的）。"""
    for session in sessions:
        if session.playing:
            return session
    return sessions[0] if sessions else None


#: 窗口标题后路：程序名（小写）→ (播放器名, 标题里歌手在前吗, 不算歌的标题)
TITLE_PLAYERS: dict[str, tuple[str, bool, frozenset[str]]] = {
    "cloudmusic.exe": ("网易云音乐", False, frozenset({"网易云音乐", "netease cloud music", "桌面歌词", "网易云音乐桌面歌词"})),
    "qqmusic.exe": ("QQ音乐", False, frozenset({"qq音乐", "qqmusic", "桌面歌词", "qq音乐桌面歌词"})),
    "spotify.exe": ("Spotify", True, frozenset({"spotify", "spotify free", "spotify premium"})),
}
_SEPARATOR = " - "


def parse_title(exe: str, title: str) -> NowPlaying | None:
    """三家之一的窗口标题 → 歌；不像「歌名 - 歌手」（空闲、设置、登录窗口……）就是 None。
    网易云、QQ音乐是「歌名 - 歌手」，Spotify 是「歌手 - 歌名」。歌名里也可能有「 - 」，所以从歌手那一头切。"""
    known = TITLE_PLAYERS.get(exe.lower())
    if known is None:
        return None
    player, artist_first, idle = known
    text = " ".join(title.split())
    if not text or text.lower() in idle or _SEPARATOR not in text:
        return None
    if artist_first:
        artist, name = text.split(_SEPARATOR, 1)
    else:
        name, artist = text.rsplit(_SEPARATOR, 1)
    name, artist = name.strip(), artist.strip()
    if not name or not artist or name.lower() in idle or artist.lower() in idle:
        return None
    return NowPlaying(player=player, title=name, artist=artist, playing=True, state_known=False)


class MediaSource:
    """后台线程：每隔 POLL_SECONDS 秒问一次在放什么；metering 开着时每秒读 METER_RATE 次音量表。

    界面线程用 latest()、take_levels()、set_metering()、problem；start() / stop() 开关线程。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._latest: NowPlaying | None = None
        self._levels: collections.deque[tuple[float, float]] = collections.deque(maxlen=_MAX_LEVELS)
        self._metering = False
        #: 读不了的原因（给设置页看）；读得到时为空
        self.problem = "" if sys.platform == "win32" else "这台电脑不是 Windows，读不到在放什么歌。"

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running or sys.platform != "win32":
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ati-music", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        with self._lock:
            self._latest = None
            self._levels.clear()

    def latest(self) -> NowPlaying | None:
        with self._lock:
            return self._latest

    def set_metering(self, on: bool) -> None:
        with self._lock:
            self._metering = bool(on)
            if not on:
                self._levels.clear()
        self._wake.set()

    def take_levels(self) -> list[tuple[float, float]]:
        """拿走攒下的音量表读数：[(time.monotonic(), 0–1)]。"""
        with self._lock:
            levels = list(self._levels)
            self._levels.clear()
        return levels

    # ---- 后台线程 ----

    def _run(self) -> None:
        api = _WinApi()
        try:
            api.init_thread()
        except OSError as exc:
            self.problem = f"Windows 的接口用不了：{exc}"
            log.warning("陪听歌：%s", self.problem)
            return
        media = _MediaControl(api)
        titles = _WindowTitles()
        meter: _PeakMeter | None = None
        meter_at = 0.0
        next_poll = 0.0
        failures = 0
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= next_poll:
                    try:
                        latest = pick(media.read())
                        failures = 0
                        self.problem = ""
                        if latest is None:
                            latest = titles.read()  # 后路：媒体控制里没有这三家
                    except Exception as exc:  # noqa: BLE001 - 读不到就当没在放，过一会儿再试
                        latest = None
                        failures += 1
                        media.reset()
                        self.problem = f"读不到在放什么：{exc}"
                        if failures in (1, 10):
                            log.warning("陪听歌：读媒体控制出错（第 %d 次）：%s", failures, exc)
                    with self._lock:
                        self._latest = latest
                    # 连着出错时问得慢一点
                    next_poll = now + POLL_SECONDS * (1 if failures < 3 else 5)
                with self._lock:
                    metering = self._metering
                if not metering:
                    if meter is not None:
                        meter.close()
                        meter = None
                    self._wake.wait(max(0.05, next_poll - time.monotonic()))
                    self._wake.clear()
                    continue
                try:
                    if meter is None or now - meter_at > _METER_REFRESH_SECONDS:
                        if meter is not None:
                            meter.close()
                        meter, meter_at = _PeakMeter(api), now
                    value = meter.peak()
                    with self._lock:
                        if self._metering:
                            self._levels.append((time.monotonic(), value))
                except Exception as exc:  # noqa: BLE001 - 读不到音量就当是安静的，过一会儿重新找设备
                    if meter is not None:
                        meter.close()
                    meter = None
                    meter_at = 0.0
                    log.debug("陪听歌：读音量表出错：%s", exc)
                    self._stop.wait(0.5)
                    continue
                self._stop.wait(1.0 / METER_RATE)
        finally:
            if meter is not None:
                meter.close()
            media.close()
            api.done_thread()


# ---- Windows 接口（ctypes）----
#
# WinRT / COM 的对象是「指向函数表的指针」：第 n 个方法就是函数表里第 n 项。
# IUnknown 占 0–2（QueryInterface、AddRef、Release），IInspectable 再占 3–5，所以 WinRT 接口自己的方法从 6 开始。
# 下面每个 IID、每个序号都在这台电脑上实际调通过（见 DEVELOPMENT_LOG 的 1.20.0 一条）。

_IID_MANAGER_STATICS = "2050C4EE-11A0-57DE-AED7-C97C70338245"  # IGlobalSystemMediaTransportControlsSessionManagerStatics
_IID_ASYNC_INFO = "00000036-0000-0000-C000-000000000046"  # IAsyncInfo
_CLSID_DEVICE_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"  # MMDeviceEnumerator
_IID_DEVICE_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"  # IMMDeviceEnumerator
_IID_METER = "C02216F6-8C67-4B5B-9D00-D008E73E0064"  # IAudioMeterInformation
_MANAGER_CLASS = "Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager"
_CLSCTX_ALL = 0x17
_ASYNC_TIMEOUT = 3.0


class _WinApi:
    """ctypes 的那些零碎：GUID、调第 n 个方法、HSTRING。"""

    def __init__(self) -> None:
        import ctypes
        from ctypes import POINTER, c_uint32, c_void_p, c_wchar_p

        self.ctypes = ctypes

        class GUID(ctypes.Structure):
            _fields_ = [("bytes", ctypes.c_ubyte * 16)]

        self.GUID = GUID
        self.combase = ctypes.WinDLL("combase")
        self.ole32 = ctypes.WinDLL("ole32")
        self.combase.RoInitialize.argtypes = [ctypes.c_int]
        self.combase.RoInitialize.restype = ctypes.c_long
        self.combase.WindowsCreateString.argtypes = [c_wchar_p, c_uint32, POINTER(c_void_p)]
        self.combase.WindowsCreateString.restype = ctypes.c_long
        self.combase.WindowsGetStringRawBuffer.argtypes = [c_void_p, POINTER(c_uint32)]
        self.combase.WindowsGetStringRawBuffer.restype = c_void_p
        self.combase.WindowsDeleteString.argtypes = [c_void_p]
        self.combase.RoGetActivationFactory.argtypes = [c_void_p, POINTER(GUID), POINTER(c_void_p)]
        self.combase.RoGetActivationFactory.restype = ctypes.c_long
        self.ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
        self.ole32.CoCreateInstance.restype = ctypes.c_long
        self._initialized = False

    def init_thread(self) -> None:
        # 1 = RO_INIT_MULTITHREADED（同时也是 COM 的多线程模式）。1（S_FALSE）表示这个线程已经初始化过
        hr = self.combase.RoInitialize(1)
        if hr < 0:
            raise OSError(f"RoInitialize 失败（0x{hr & 0xFFFFFFFF:08X}）")
        self._initialized = True

    def done_thread(self) -> None:
        if self._initialized:
            self.combase.RoUninitialize()
            self._initialized = False

    def guid(self, text: str):
        value = self.GUID()
        self.ctypes.memmove(self.ctypes.byref(value), uuid.UUID(text).bytes_le, 16)
        return value

    def call(self, pointer, index: int, *args) -> None:
        """调对象函数表里第 index 个方法；args 是 (ctypes 类型, 值) 对。失败报 OSError。"""
        ctypes = self.ctypes
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *(kind for kind, _ in args))
        hr = prototype(table[index])(pointer, *(value for _, value in args))
        if hr < 0:
            raise OSError(f"第 {index} 个方法失败（0x{hr & 0xFFFFFFFF:08X}）")

    def out(self, pointer, index: int):
        """调一个「把结果放进最后一个参数」的方法，返回那个指针。"""
        ctypes = self.ctypes
        result = ctypes.c_void_p()
        self.call(pointer, index, (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(result)))
        return result

    def release(self, pointer) -> None:
        ctypes = self.ctypes
        if pointer is None:
            return
        value = pointer.value if isinstance(pointer, ctypes.c_void_p) else pointer
        if not value:
            return
        table = ctypes.cast(value, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(table[2])(value)

    def take_string(self, handle) -> str:
        """HSTRING → str，并且释放它。"""
        ctypes = self.ctypes
        value = handle.value if isinstance(handle, ctypes.c_void_p) else handle
        if not value:
            return ""
        length = ctypes.c_uint32()
        try:
            raw = self.combase.WindowsGetStringRawBuffer(value, ctypes.byref(length))
            return ctypes.wstring_at(raw, length.value) if raw else ""
        finally:
            self.combase.WindowsDeleteString(value)

    def wait(self, operation):
        """等一个 IAsyncOperation 做完，返回它的结果（并释放 operation）。"""
        ctypes = self.ctypes
        info = ctypes.c_void_p()
        try:
            iid = self.guid(_IID_ASYNC_INFO)
            self.call(operation, 0, (ctypes.POINTER(self.GUID), ctypes.byref(iid)),
                      (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(info)))
            status = ctypes.c_int()
            deadline = time.monotonic() + _ASYNC_TIMEOUT
            while True:
                self.call(info, 7, (ctypes.POINTER(ctypes.c_int), ctypes.byref(status)))
                if status.value != 0:  # 0 = 还在做
                    break
                if time.monotonic() > deadline:
                    raise OSError("等太久了")
                time.sleep(0.01)
            if status.value != 1:  # 1 = 做完了；2 = 取消了；3 = 出错了
                raise OSError(f"没做成（状态 {status.value}）")
            return self.out(operation, 8)  # GetResults
        finally:
            self.release(info)
            self.release(operation)


class _MediaControl:
    """GlobalSystemMediaTransportControlsSessionManager：列出所有报了播放信息的应用。"""

    def __init__(self, api: _WinApi) -> None:
        self.api = api
        self._manager = None

    def _ensure(self):
        if self._manager is not None:
            return self._manager
        api = self.api
        ctypes = api.ctypes
        handle = ctypes.c_void_p()
        hr = api.combase.WindowsCreateString(_MANAGER_CLASS, len(_MANAGER_CLASS), ctypes.byref(handle))
        if hr < 0:
            raise OSError("WindowsCreateString 失败")
        statics = ctypes.c_void_p()
        try:
            iid = api.guid(_IID_MANAGER_STATICS)
            hr = api.combase.RoGetActivationFactory(handle, ctypes.byref(iid), ctypes.byref(statics))
        finally:
            api.combase.WindowsDeleteString(handle)
        if hr < 0:
            raise OSError(f"这台电脑没有「媒体控制」（0x{hr & 0xFFFFFFFF:08X}）")
        try:
            self._manager = api.wait(api.out(statics, 6))  # RequestAsync
        finally:
            api.release(statics)
        return self._manager

    def read(self) -> list[NowPlaying]:
        api = self.api
        ctypes = api.ctypes
        manager = self._ensure()
        sessions = api.out(manager, 7)  # GetSessions → IVectorView<Session>
        found: list[NowPlaying] = []
        try:
            size = ctypes.c_uint32()
            api.call(sessions, 7, (ctypes.POINTER(ctypes.c_uint32), ctypes.byref(size)))  # Size
            for index in range(min(size.value, 32)):
                session = ctypes.c_void_p()
                api.call(sessions, 6, (ctypes.c_uint32, index), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(session)))
                try:
                    # 先看是哪个应用：不是那三家的，标题、歌手一概不读
                    player = player_of(api.take_string(api.out(session, 6)))  # SourceAppUserModelId
                    if player is None:
                        continue
                    found.append(self._read_session(session, player))
                finally:
                    api.release(session)
        finally:
            api.release(sessions)
        return found

    def _read_session(self, session, player: str) -> NowPlaying:
        api = self.api
        ctypes = api.ctypes
        info = api.out(session, 9)  # GetPlaybackInfo
        try:
            status = ctypes.c_int()
            api.call(info, 7, (ctypes.POINTER(ctypes.c_int), ctypes.byref(status)))  # PlaybackStatus
        finally:
            api.release(info)
        properties = api.wait(api.out(session, 7))  # TryGetMediaPropertiesAsync
        try:
            title = api.take_string(api.out(properties, 6))  # Title
            artist = api.take_string(api.out(properties, 9))  # Artist
        finally:
            api.release(properties)
        return NowPlaying(player=player, title=title, artist=artist, playing=status.value == _STATUS_PLAYING)

    def reset(self) -> None:
        self.close()

    def close(self) -> None:
        manager, self._manager = self._manager, None
        if manager is not None:
            self.api.release(manager)


class _PeakMeter:
    """默认放音设备的音量表（IAudioMeterInformation）。只有峰值，拿不到声音。"""

    def __init__(self, api: _WinApi) -> None:
        self.api = api
        ctypes = api.ctypes
        enumerator = ctypes.c_void_p()
        clsid, iid = api.guid(_CLSID_DEVICE_ENUMERATOR), api.guid(_IID_DEVICE_ENUMERATOR)
        hr = api.ole32.CoCreateInstance(ctypes.byref(clsid), None, _CLSCTX_ALL, ctypes.byref(iid), ctypes.byref(enumerator))
        if hr < 0:
            raise OSError(f"找不到放音设备（0x{hr & 0xFFFFFFFF:08X}）")
        self._meter = ctypes.c_void_p()
        try:
            device = ctypes.c_void_p()
            # GetDefaultAudioEndpoint(eRender = 0, eConsole = 0)
            api.call(enumerator, 4, (ctypes.c_int, 0), (ctypes.c_int, 0),
                     (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(device)))
            try:
                meter_iid = api.guid(_IID_METER)
                api.call(device, 3, (ctypes.POINTER(api.GUID), ctypes.byref(meter_iid)), (ctypes.c_uint32, _CLSCTX_ALL),
                         (ctypes.c_void_p, None), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(self._meter)))  # Activate
            finally:
                api.release(device)
        finally:
            api.release(enumerator)

    def peak(self) -> float:
        ctypes = self.api.ctypes
        value = ctypes.c_float()
        self.api.call(self._meter, 3, (ctypes.POINTER(ctypes.c_float), ctypes.byref(value)))  # GetPeakValue
        return min(1.0, max(0.0, float(value.value)))

    def close(self) -> None:
        meter, self._meter = self._meter, None
        self.api.release(meter)


class _WindowTitles:
    """后路：三家自己程序的顶层窗口标题。先看窗口属于哪个程序，是那三家才读标题。"""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.wintypes = wintypes
        self.user32 = ctypes.WinDLL("user32")
        self.kernel32 = ctypes.WinDLL("kernel32")
        self.kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        self.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user32.IsWindowVisible.argtypes = [wintypes.HWND]

    def _exe(self, pid: int, cache: dict[int, str]) -> str:
        if pid in cache:
            return cache[pid]
        name = ""
        handle = self.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                buffer = self.ctypes.create_unicode_buffer(1024)
                size = self.wintypes.DWORD(1024)
                if self.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, self.ctypes.byref(size)):
                    name = buffer.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
            finally:
                self.kernel32.CloseHandle(handle)
        cache[pid] = name
        return name

    def read(self) -> NowPlaying | None:
        ctypes, wintypes = self.ctypes, self.wintypes
        cache: dict[int, str] = {}
        found: list[NowPlaying] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _param):
            pid = wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = self._exe(pid.value, cache)
            if exe not in TITLE_PLAYERS:
                return True  # 不是那三家：标题不读
            buffer = ctypes.create_unicode_buffer(512)
            self.user32.GetWindowTextW(hwnd, buffer, 512)
            song = parse_title(exe, buffer.value)
            if song is not None:
                found.append(song)
                return False  # 找到了就不往下看
            return True

        self.user32.EnumWindows(visit, 0)
        return found[0] if found else None
