"""她「真的听」（P22 加强第二步，1.22.0）：只录网易云音乐、QQ音乐、Spotify 这三家**程序自己**放出的声音。

用户 2026-12-09 定的：
- 只录这三家播放器的声音：用 Windows 的「只录某一个程序（连同它开的子程序）」接口
  （ActivateAudioInterfaceAsync + VAD\\Process_Loopback，Windows 10 2004 / build 20348 以后有）。
  别的程序的声音（语音通话、视频、游戏……）录不到；不录麦克风。
- 声音只在内存里：最近 RING_SECONDS 秒，转成 16 kHz 单声道 16 位（Windows 帮着转）。不写文件、不进日志。
- 用来：① 对拍子（每 10 毫秒一个「现在有多响」，低音加重，鼓点更明显）；
  ② 「听歌」模型要听的时候，从里面切最近一小段（clip）交给它（见 listening.py）。
- 只在陪听歌和「让她真的听」都开着、三家之一正在放歌时录（service 用 set_target 开关）。

在一个后台线程里录，界面线程只拿结果。不是 Windows、或者接口用不了时什么都录不到（problem 里写着原因）。
只用 Windows 自带的接口（ctypes），不加依赖。
"""
from __future__ import annotations

import array
import collections
import io
import logging
import math
import sys
import threading
import time
import uuid
import wave

log = logging.getLogger("ati.music.hearing")

#: 录成什么样：16 kHz 单声道 16 位（「听歌」模型也是按 16 kHz 听的，够用；也省得算）
SAMPLE_RATE = 16_000
#: 内存里留最近多少秒
RING_SECONDS = 40
#: 多少毫秒算一个「现在有多响」（拍子跟踪用）
LEVEL_MS = 10
#: 低音加重：一阶低通的截止频率（Hz），鼓点（底鼓）主要在这下面
_LOW_CUT_HZ = 150.0
#: 「现在有多响」最多攒多少个等界面线程来拿（约 15 秒）
_MAX_LEVELS = 1000 * 15 // LEVEL_MS
#: 比这还轻的算没声音（16 位满幅是 32768）
SILENCE_RMS = 60.0
#: 程序名（小写）→ 播放器名。和 windows_media.TITLE_PLAYERS 是同三家
PLAYER_EXES: dict[str, str] = {
    "cloudmusic.exe": "网易云音乐",
    "qqmusic.exe": "QQ音乐",
    "spotify.exe": "Spotify",
}

_IID_AUDIO_CLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
_IID_CAPTURE_CLIENT = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
_IID_COMPLETION_HANDLER = "41D949AB-9862-444A-80F6-C261334DA5EB"
_IID_UNKNOWN = "00000000-0000-0000-C000-000000000046"
_IID_AGILE = "94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"
_PROCESS_LOOPBACK_PATH = "VAD\\Process_Loopback"
_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
_INCLUDE_TARGET_PROCESS_TREE = 0
_VT_BLOB = 65
_STREAMFLAGS = 0x00020000 | 0x00040000 | 0x80000000 | 0x08000000  # LOOPBACK | EVENTCALLBACK | AUTOCONVERTPCM | SRC_DEFAULT_QUALITY
_BUFFER_HNS = 2_000_000  # 200 毫秒
_SILENT_FLAG = 0x2
_E_NOINTERFACE = -2147467262


def wav_bytes(samples: bytes, rate: int = SAMPLE_RATE) -> bytes:
    """16 位单声道 PCM → WAV 文件的内容（只在内存里）。"""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples)
    return buffer.getvalue()


class LevelMeter:
    """把一段段 PCM 变成每 LEVEL_MS 毫秒一个「现在有多响」（0–1，低音加重）。纯 Python，16 kHz 下很省。"""

    def __init__(self, rate: int = SAMPLE_RATE) -> None:
        self.block = rate * LEVEL_MS // 1000
        self._alpha = 1.0 - math.exp(-2 * math.pi * _LOW_CUT_HZ / rate)
        self._low = 0.0
        self._pending = array.array("h")

    def feed(self, samples: array.array) -> list[tuple[float, float]]:
        """samples：int16。返回 [(第几个块里的 RMS（全频）, 0–1 的响度)]，一个块一个。"""
        self._pending.extend(samples)
        out: list[tuple[float, float]] = []
        block, alpha, low = self.block, self._alpha, self._low
        pending = self._pending
        start = 0
        while len(pending) - start >= block:
            full = low_energy = 0.0
            for value in pending[start:start + block]:
                low += alpha * (value - low)
                full += value * value
                low_energy += low * low
            start += block
            rms = math.sqrt(full / block)
            mixed = math.sqrt((0.7 * low_energy + 0.3 * full) / block)
            out.append((rms, min(1.0, 3.0 * mixed / 32768.0)))
        self._low = low
        del pending[:start]
        return out


class AudioTap:
    """后台线程：录 set_target 指定的那个播放器程序的声音。

    界面线程用：set_target(播放器名或 None)、take_levels()、clip(秒)、buffered_seconds()、
    silent_for()、problem、hearing（这会儿是不是真的在录）。"""

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._target: str | None = None
        self._ring: collections.deque[bytes] = collections.deque()
        self._ring_bytes = 0
        self._levels: collections.deque[tuple[float, float]] = collections.deque(maxlen=_MAX_LEVELS)
        self._last_sound: float | None = None
        self._capturing_for: str | None = None
        #: 录不了的原因（给设置页看）；录得到时为空
        self.problem = "" if sys.platform == "win32" else "这台电脑不是 Windows，录不了播放器的声音。"

    # ---- 界面线程用 ----

    @property
    def hearing(self) -> bool:
        """这会儿是不是真的在录（找到了播放器的程序、接口打开了）。"""
        with self._lock:
            return self._capturing_for is not None

    def set_target(self, player: str | None) -> None:
        """录哪一家（PLAYER_EXES 里的播放器名）；None 是不录，内存里的声音也清掉。"""
        with self._lock:
            changed = player != self._target
            self._target = player
            if changed:
                self._clear_locked()
        if player is not None and sys.platform == "win32" and not self._running():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="ati-hearing", daemon=True)
            self._thread.start()
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        with self._lock:
            self._target = None
            self._clear_locked()

    def clear(self) -> None:
        """换歌了：上一首录的声音不要了（接着录）。"""
        with self._lock:
            self._clear_locked()

    def take_levels(self) -> list[tuple[float, float]]:
        """拿走攒下的「现在有多响」：[(time.monotonic(), 0–1)]，每 10 毫秒一个。"""
        with self._lock:
            levels = list(self._levels)
            self._levels.clear()
        return levels

    def buffered_seconds(self) -> float:
        with self._lock:
            return self._ring_bytes / (2 * SAMPLE_RATE)

    def silent_for(self) -> float | None:
        """多少秒没声音了（一直没录到过声音是 None）。"""
        with self._lock:
            last = self._last_sound
        return None if last is None else max(0.0, self._clock() - last)

    def clip(self, seconds: float) -> bytes | None:
        """最近 seconds 秒（WAV）。录到的不够一半时是 None。"""
        want = int(seconds * SAMPLE_RATE) * 2
        with self._lock:
            if self._ring_bytes < want // 2:
                return None
            data = b"".join(self._ring)
        return wav_bytes(data[-want:])

    # ---- 后台线程用（测试也用它往里放声音） ----

    def push(self, samples: bytes, meter: LevelMeter, now: float | None = None) -> None:
        """放进一段录到的 PCM（int16 单声道）。"""
        if not samples:
            return
        now = self._clock() if now is None else now
        pcm = array.array("h")
        pcm.frombytes(samples[: len(samples) - len(samples) % 2])
        levels = meter.feed(pcm)
        step = LEVEL_MS / 1000.0
        with self._lock:
            self._ring.append(bytes(samples))
            self._ring_bytes += len(samples)
            limit = RING_SECONDS * SAMPLE_RATE * 2
            while self._ring_bytes - len(self._ring[0]) >= limit:
                self._ring_bytes -= len(self._ring.popleft())
            first = now - step * (len(levels) - 1)
            for index, (rms, level) in enumerate(levels):
                self._levels.append((first + index * step, level))
                if rms >= SILENCE_RMS:
                    self._last_sound = first + index * step

    def _clear_locked(self) -> None:
        self._ring.clear()
        self._ring_bytes = 0
        self._levels.clear()
        self._last_sound = None

    def _running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        from ati.music.windows_media import _WinApi

        api = _WinApi()
        try:
            api.init_thread()
        except OSError as exc:
            self.problem = f"Windows 的接口用不了：{exc}"
            return
        capture: _ProcessLoopback | None = None
        meter = LevelMeter()
        retry_at = 0.0
        try:
            while not self._stop.is_set():
                with self._lock:
                    target = self._target
                if capture is not None and capture.player != target:
                    capture.close()
                    capture = None
                    with self._lock:
                        self._capturing_for = None
                if target is None:
                    self._wake.wait(1.0)
                    self._wake.clear()
                    continue
                if capture is None:
                    if time.monotonic() < retry_at:
                        self._wake.wait(0.5)
                        self._wake.clear()
                        continue
                    pid = find_player_process(target)
                    if pid is None:
                        self.problem = f"没找到{target}的程序（没开着？）"
                        retry_at = time.monotonic() + 3.0
                        continue
                    try:
                        capture = _ProcessLoopback(api, pid, target)
                    except OSError as exc:
                        self.problem = f"录不了{target}的声音：{exc}"
                        log.warning("真的听：%s", self.problem)
                        retry_at = time.monotonic() + 10.0
                        continue
                    self.problem = ""
                    meter = LevelMeter()
                    with self._lock:
                        self._capturing_for = target
                    log.info("真的听：开始录 %s 的声音", target)
                try:
                    data = capture.read(timeout_ms=200)
                except OSError as exc:  # 播放器关了、设备换了……：过一会儿重新找
                    log.info("真的听：录音断了，重新找（%s）", exc)
                    capture.close()
                    capture = None
                    with self._lock:
                        self._capturing_for = None
                    retry_at = time.monotonic() + 2.0
                    continue
                if data:
                    with self._lock:
                        still = self._target == capture.player
                    if still:
                        self.push(data, meter)
        finally:
            if capture is not None:
                capture.close()
            with self._lock:
                self._capturing_for = None
            api.done_thread()


def find_player_process(player: str) -> int | None:
    """播放器名 → 它最上面那个程序的进程号（网易云开着好几个 cloudmusic.exe，要的是父进程不是它自己的那个）。"""
    exes = {exe for exe, name in PLAYER_EXES.items() if name == player}
    processes = list_processes()
    by_pid = {pid: (parent, exe) for pid, parent, exe in processes}
    roots = [
        pid for pid, parent, exe in processes
        if exe in exes and by_pid.get(parent, (0, ""))[1] not in exes
    ]
    return min(roots) if roots else None


def list_processes() -> list[tuple[int, int, str]]:
    """[(进程号, 父进程号, 程序名小写)]。只看名字，不读别的。"""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return []
    out: list[tuple[int, int, str]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            out.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), entry.szExeFile.lower()))
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return out


class _CompletionHandler:
    """ActivateAudioInterfaceAsync 要的回调对象（IActivateAudioInterfaceCompletionHandler），用 ctypes 拼的 COM 对象。
    只说自己是 IUnknown、IAgileObject、这个回调；完成时把 done 设上。"""

    def __init__(self, api) -> None:  # noqa: ANN001 - _WinApi
        ctypes = api.ctypes
        self.done = threading.Event()
        known = {uuid.UUID(text).bytes_le for text in (_IID_UNKNOWN, _IID_AGILE, _IID_COMPLETION_HANDLER)}
        HRESULT = ctypes.c_long

        def query(this, riid, out):  # noqa: ANN001
            if bytes(riid.contents.bytes) in known:
                out[0] = this
                return 0
            out[0] = None
            return _E_NOINTERFACE

        def add_ref(this):  # noqa: ANN001
            return 1

        def completed(this, operation):  # noqa: ANN001
            self.done.set()
            return 0

        self._functions = [
            ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(api.GUID), ctypes.POINTER(ctypes.c_void_p))(query),
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(add_ref),
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(add_ref),
            ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p)(completed),
        ]
        self._table = (ctypes.c_void_p * 4)(*[ctypes.cast(function, ctypes.c_void_p).value for function in self._functions])
        self._object = (ctypes.c_void_p * 1)(ctypes.addressof(self._table))
        self.pointer = ctypes.addressof(self._object)


class _ProcessLoopback:
    """录一个程序（连同它开的子程序）放出的声音：16 kHz 单声道 16 位。"""

    def __init__(self, api, pid: int, player: str) -> None:  # noqa: ANN001 - _WinApi
        import ctypes
        from ctypes import wintypes

        self.api = api
        self.player = player
        self._client = ctypes.c_void_p()
        self._capture = ctypes.c_void_p()
        self._event = None
        self._kernel32 = None

        class LOOPBACK_PARAMS(ctypes.Structure):
            _fields_ = [("ActivationType", ctypes.c_int), ("TargetProcessId", wintypes.DWORD), ("Mode", ctypes.c_int)]

        class BLOB(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("pBlobData", ctypes.c_void_p)]

        class PROPVARIANT(ctypes.Structure):
            _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                        ("blob", BLOB)]

        class WAVEFORMATEX(ctypes.Structure):
            _pack_ = 1
            _fields_ = [("wFormatTag", ctypes.c_ushort), ("nChannels", ctypes.c_ushort), ("nSamplesPerSec", ctypes.c_ulong),
                        ("nAvgBytesPerSec", ctypes.c_ulong), ("nBlockAlign", ctypes.c_ushort),
                        ("wBitsPerSample", ctypes.c_ushort), ("cbSize", ctypes.c_ushort)]

        params = LOOPBACK_PARAMS(_ACTIVATION_TYPE_PROCESS_LOOPBACK, pid, _INCLUDE_TARGET_PROCESS_TREE)
        variant = PROPVARIANT()
        variant.vt = _VT_BLOB
        variant.blob.cbSize = ctypes.sizeof(params)
        variant.blob.pBlobData = ctypes.addressof(params)
        handler = _CompletionHandler(api)
        try:
            mmdevapi = ctypes.WinDLL("mmdevapi")
        except OSError as exc:
            raise OSError(f"这台 Windows 没有录音接口（{exc}）") from exc
        activate = mmdevapi.ActivateAudioInterfaceAsync
        activate.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(api.GUID), ctypes.POINTER(PROPVARIANT), ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_void_p)]
        activate.restype = ctypes.c_long
        operation = ctypes.c_void_p()
        iid = api.guid(_IID_AUDIO_CLIENT)
        hr = activate(_PROCESS_LOOPBACK_PATH, ctypes.byref(iid), ctypes.byref(variant), handler.pointer,
                      ctypes.byref(operation))
        if hr < 0:
            raise OSError(f"打不开只录一个程序的接口（0x{hr & 0xFFFFFFFF:08X}，Windows 版本太老？）")
        try:
            if not handler.done.wait(5.0):
                raise OSError("打开录音接口超时")
            result = ctypes.c_long()
            api.call(operation, 3, (ctypes.POINTER(ctypes.c_long), ctypes.byref(result)),
                     (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(self._client)))  # GetActivateResult
            if result.value < 0:
                raise OSError(f"打开录音接口失败（0x{result.value & 0xFFFFFFFF:08X}）")
        finally:
            api.release(operation)
        try:
            fmt = WAVEFORMATEX(1, 1, SAMPLE_RATE, SAMPLE_RATE * 2, 2, 16, 0)
            api.call(self._client, 3, (ctypes.c_int, 0), (wintypes.DWORD, _STREAMFLAGS), (ctypes.c_longlong, _BUFFER_HNS),
                     (ctypes.c_longlong, 0), (ctypes.POINTER(WAVEFORMATEX), ctypes.byref(fmt)), (ctypes.c_void_p, None))
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.CreateEventW.restype = wintypes.HANDLE
            kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, ctypes.c_wchar_p]
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self._kernel32 = kernel32
            self._event = kernel32.CreateEventW(None, False, False, None)
            api.call(self._client, 13, (wintypes.HANDLE, self._event))  # SetEventHandle
            capture_iid = api.guid(_IID_CAPTURE_CLIENT)
            api.call(self._client, 14, (ctypes.POINTER(api.GUID), ctypes.byref(capture_iid)),
                     (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(self._capture)))  # GetService
            api.call(self._client, 10)  # Start
        except Exception:
            self.close()
            raise

    def read(self, timeout_ms: int = 200) -> bytes:
        """等一会儿，把这期间录到的都拿出来（没声音时可能是空的）。"""
        import ctypes

        api = self.api
        self._kernel32.WaitForSingleObject(self._event, timeout_ms)
        chunks: list[bytes] = []
        while True:
            size = ctypes.c_uint32()
            api.call(self._capture, 5, (ctypes.POINTER(ctypes.c_uint32), ctypes.byref(size)))  # GetNextPacketSize
            if size.value == 0:
                break
            data = ctypes.c_void_p()
            frames = ctypes.c_uint32()
            flags = ctypes.c_uint32()
            api.call(self._capture, 3, (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(data)),
                     (ctypes.POINTER(ctypes.c_uint32), ctypes.byref(frames)),
                     (ctypes.POINTER(ctypes.c_uint32), ctypes.byref(flags)),
                     (ctypes.c_void_p, None), (ctypes.c_void_p, None))  # GetBuffer
            count = frames.value * 2
            if flags.value & _SILENT_FLAG or not data.value:
                chunks.append(bytes(count))
            else:
                chunks.append(ctypes.string_at(data.value, count))
            api.call(self._capture, 4, (ctypes.c_uint32, frames.value))  # ReleaseBuffer
        return b"".join(chunks)

    def close(self) -> None:
        api = self.api
        if self._client:
            try:
                api.call(self._client, 11)  # Stop
            except OSError:
                pass
        api.release(self._capture)
        api.release(self._client)
        self._capture = self.api.ctypes.c_void_p()
        self._client = self.api.ctypes.c_void_p()
        if self._event:
            self._kernel32.CloseHandle(self._event)
            self._event = None
