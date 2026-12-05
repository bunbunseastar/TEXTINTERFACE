"""环境感知：现在几点、程序运行了多久、电脑前有没有人、用户上一次说话是什么时候。

只读取这些「状态」，不读取任何「内容」：
- 电脑空闲时间来自 Windows 的 GetLastInputInfo：只知道「最后一次有键盘或鼠标操作是多久以前」，
  不知道按了什么键、鼠标在哪里、在用什么软件。
- 不截屏、不录音、不读取其他软件的内容。

角色通过两个动作主动查看（get_time、get_idle_state），
开放了对应能力时，每次事件也会附上一段「周围」（见 ContextBuilder）。
IdleMonitor 在电脑从「没有人」变成「有人」时产生一次 user_returned 事件，并且限制频率。
"""
from __future__ import annotations

import datetime as dt
import logging
import sys
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Slot

from ati.actions.executor import ActionContext, Completion
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import ActionData, NoParams
from ati.core.events import USER_RETURNED, Event, EventBus
from ati.core.scheduler import format_duration

log = logging.getLogger("ati.environment")

WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
GET_TIME = "get_time"
GET_IDLE_STATE = "get_idle_state"
ENVIRONMENT_ACTION_NAMES = (GET_TIME, GET_IDLE_STATE)


def system_idle_seconds() -> float | None:
    """电脑多久没有键盘或鼠标操作了（秒）。不是 Windows 或者读取失败时返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        # 两个都是 32 位的毫秒计数，相减时按 32 位回绕处理（开机超过 49.7 天也正确）
        now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
        return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:  # noqa: BLE001 - 感知失败只是「不知道」，不能影响程序
        log.debug("读取电脑空闲时间失败", exc_info=True)
        return None


def _timezone() -> str:
    offset = time.strftime("%z")  # 例如 +1000
    return f"UTC{offset[:3]}:{offset[3:]}" if len(offset) == 5 else ""


def _clock_text(timestamp: float) -> str:
    return dt.datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M")


class TimeData(ActionData):
    #: 例如 2026-12-04 15:20:33
    now: str
    date: str
    weekday: str
    time: str
    timezone: str
    #: 这次程序已经运行了多少秒
    uptime_seconds: int
    uptime: str


class IdleStateData(ActionData):
    #: 能不能知道电脑的空闲时间（目前只有 Windows 可以）
    supported: bool
    #: 电脑多少秒没有键盘或鼠标操作了；不知道时为 null
    idle_seconds: int | None
    idle: str
    #: 空闲超过多久算「电脑前没有人」
    away_after_seconds: int
    #: 现在电脑前是不是没有人；不知道时为 null
    user_away: bool | None
    #: 用户上一次在窗口里发来消息的时间；没有记录时为 null
    last_user_message: str | None
    last_user_message_seconds_ago: int | None


class Environment:
    def __init__(
        self,
        *,
        away_after_seconds: int = 300,
        last_user_message_at: Callable[[], float | None] = lambda: None,
        idle_source: Callable[[], float | None] = system_idle_seconds,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.away_after_seconds = away_after_seconds
        self._last_user_message_at = last_user_message_at
        self._idle_source = idle_source
        self._clock = clock
        self.started_at = clock()

    def idle_seconds(self) -> float | None:
        return self._idle_source()

    def time_data(self) -> TimeData:
        now = self._clock()
        moment = dt.datetime.fromtimestamp(now)
        uptime = max(0.0, now - self.started_at)
        return TimeData(
            now=moment.strftime("%Y-%m-%d %H:%M:%S"),
            date=moment.strftime("%Y-%m-%d"),
            weekday=WEEKDAYS[moment.weekday()],
            time=moment.strftime("%H:%M:%S"),
            timezone=_timezone(),
            uptime_seconds=int(uptime),
            uptime=format_duration(uptime),
        )

    def idle_data(self) -> IdleStateData:
        idle = self.idle_seconds()
        last = self._last_user_message_at()
        now = self._clock()
        return IdleStateData(
            supported=idle is not None,
            idle_seconds=None if idle is None else int(idle),
            idle="不知道（这台电脑上读不到）" if idle is None else format_duration(idle),
            away_after_seconds=self.away_after_seconds,
            user_away=None if idle is None else idle >= self.away_after_seconds,
            last_user_message=None if last is None else _clock_text(last),
            last_user_message_seconds_ago=None if last is None else int(max(0.0, now - last)),
        )

    def describe_for_model(self, *, show_time: bool, show_idle: bool) -> str:
        """每次事件附带的「周围」。只写开放了的能力能知道的事；都没开放时返回空字符串。"""
        lines: list[str] = []
        if show_time:
            data = self.time_data()
            lines.append(
                f"现在：{data.date} {data.weekday} {data.time}（{data.timezone}）。这次程序已经运行了 {data.uptime}。"
            )
        if show_idle:
            data = self.idle_data()
            if data.idle_seconds is None:
                lines.append("电脑前有没有人：不知道（这台电脑上读不到空闲时间）。")
            elif data.user_away:
                lines.append(f"电脑前有没有人：已经 {data.idle} 没有键盘或鼠标操作了，可能不在电脑前。")
            else:
                lines.append(f"电脑前有没有人：最近一次键盘或鼠标操作在 {data.idle}前。")
        return "\n".join(lines)


def register_environment_actions(registry: ActionRegistry, environment: Environment) -> None:
    def get_time(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
        completion.succeed(environment.time_data())

    def get_idle_state(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
        completion.succeed(environment.idle_data())

    registry.register(
        ActionSpec(GET_TIME, "看现在的日期、星期、时间，以及这次程序运行了多久。", NoParams, TimeData, get_time)
    )
    registry.register(
        ActionSpec(
            GET_IDLE_STATE,
            "看电脑多久没有键盘或鼠标操作了（只知道时间，不知道操作的内容）、电脑前可能有没有人，以及用户上一次发来消息是什么时候。",
            NoParams,
            IdleStateData,
            get_idle_state,
        )
    )


class IdleMonitor(QObject):
    """定时看一眼电脑的空闲时间。电脑前从「没有人」变成「有人」时，发一次 user_returned 事件。

    - 只在 enabled() 为真时发事件（能力没开放时她就不会知道）；
    - 两次 user_returned 之间至少隔 min_interval_seconds，鼠标晃一晃不会每次都叫醒她。
    """

    def __init__(
        self,
        bus: EventBus,
        environment: Environment,
        *,
        enabled: Callable[[], bool],
        poll_seconds: float = 5.0,
        min_interval_seconds: float = 600.0,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._bus = bus
        self._environment = environment
        self._enabled = enabled
        self._min_interval = min_interval_seconds
        self._clock = clock
        #: 电脑前没有人的那一刻（推算的最后一次操作时间）；有人时为 None
        self._away_since: float | None = None
        self._last_returned_at: float | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(int(poll_seconds * 1000))
        self._timer.timeout.connect(self.poll)

    def start(self) -> None:
        if self._environment.idle_seconds() is None:
            log.info("这台电脑上读不到空闲时间，不检测用户是否回来")
            return
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    @property
    def away(self) -> bool:
        return self._away_since is not None

    @Slot()
    def poll(self) -> None:
        idle = self._environment.idle_seconds()
        if idle is None:
            return
        now = self._clock()
        threshold = self._environment.away_after_seconds
        if self._away_since is None:
            if idle >= threshold:
                self._away_since = now - idle
                log.info("电脑已经 %s 没有操作，记为电脑前没有人", format_duration(idle))
            return
        if idle >= threshold:
            return
        # 有人回来了
        away_for = max(0.0, (now - idle) - self._away_since)
        self._away_since = None
        if not self._enabled():
            log.info("电脑前有人回来了（%s 没有操作）；这项感知没有开放给角色，不告诉她", format_duration(away_for))
            return
        if self._last_returned_at is not None and now - self._last_returned_at < self._min_interval:
            log.info("电脑前有人回来了，但离上一次不到 %s，不再告诉角色", format_duration(self._min_interval))
            return
        self._last_returned_at = now
        detail = (
            f"电脑有大约 {format_duration(away_for)} 没有键盘或鼠标操作，刚才又有了操作。"
            "（只知道有操作，不知道是谁、做了什么。）"
        )
        log.info("用户回来了：%s", detail)
        self._bus.publish(Event(USER_RETURNED, (detail,)))
