"""真的睡觉（1.15.0）。

睡眠期间先收下留言，醒来再处理。

和 P10 的「睡一觉」（ati.memory.sleep，每天一次整理记忆、写日记）不是一回事：那个是后台的整理，她照样醒着；
这里是她自己用 go_to_sleep 动作说「我去睡了」，之后真的不理人：

- 什么时候睡、睡多久，只由她自己说（动作里的 minutes；不填就按现在的困意睡到不困）。程序不替她决定去睡。
- 睡着以后：不自主醒来（调度器不叫她）；用户发来的话她听不见，程序先收着，醒来才给她看（不调用模型）；
  电脑前有人回来、窗口被挪了这些她也不知道。
- 用户晃窗口、连着点、按住、拖着走，算「弄她」。几分钟之内弄够了次数才醒：刚睡下、快睡够时 2 次，平时 3 次，
  困意还很重（睡得沉）时 4 次。次数在 config/app.toml 的 [rest] 里。
- 到了她打算睡到的时间自己醒；她定的闹钟会叫醒她；用户在托盘菜单里点「叫醒她」一定会醒（用户说了算）。
- 醒来时程序把事实告诉她（睡了多久、怎么醒的、睡着时收到了什么、现在困意多少）。还困就接着睡，是她自己的决定
  （再用一次 go_to_sleep）；程序不掷骰子替她决定，也没有任何固定的梦话、起床台词。
- 睡着时困意掉得快、精力回得快（见 ati.emotion.model 的 drift）。
- 状态存在记忆库的 agent_state 里：睡着的时候关掉程序，再打开时没到时间就还睡着；收着的消息不会丢。

暂停、退出、关窗口不受影响，用户随时可以做。只在 GUI 主线程里用。
"""
from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import Field
from PySide6.QtCore import QObject, QTimer, Signal

from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import ActionData, ActionParams
from ati.core.events import WINDOW_CLICKED, WINDOW_DRAGGING, WINDOW_PRESSED, WINDOW_SHAKEN
from ati.core.plain_talk import spoken_texts
from ati.core.scheduler import format_duration
from ati.emotion.model import ASLEEP, AWAKE, DROWSY_NEUTRAL, NO_SLEEP, sleep_minutes_needed
from ati.emotion.service import EmotionService
from ati.memory.store import MemoryStore
from ati.settings.manager import RestSection

log = logging.getLogger("ati.slumber")

GO_TO_SLEEP = "go_to_sleep"
#: agent_state 里：{"since": 时间, "until": 时间, "held": [[时间, 文字], ...], "disturbed": [[时间, 哪种], ...]}
STATE_KEY = "slumber"

#: 怎么醒的
NATURAL, DISTURBED, BY_USER, BY_ALARM = "natural", "disturbed", "user", "alarm"
#: 被程序的别的部分弄醒的（wake 的 cause 里写是什么弄醒的）
BY_OTHER = "other"
#: 睡得多沉
LIGHT, NORMAL, DEEP = "light", "normal", "deep"
#: 会把她弄醒的窗口操作，和写给她看的说法
DISTURBING: dict[str, str] = {
    WINDOW_SHAKEN: "晃了窗口",
    WINDOW_CLICKED: "连着点了窗口",
    WINDOW_PRESSED: "按住了窗口",
    WINDOW_DRAGGING: "拖着窗口走",
}
#: 刚睡下这么久之内算睡得浅；睡到打算的时间只剩这个比例时也算浅
LIGHT_AT_START_SECONDS = 5 * 60.0
LIGHT_NEAR_END = 0.15
#: 困意到这个数算睡得沉；低于这个数算已经睡够（弄醒了不算没睡够）
DEEP_DROWSY = 60.0
ENOUGH_DROWSY = 30.0
#: 醒来之后这么久之内，附上「刚睡醒」或「被吵醒」那一段倾向
WOKE_SECONDS = 15 * 60.0
#: 收着的消息最多留多少条（再多就只留最新的）
MAX_HELD = 50

ASLEEP_NOTICE = (
    "[她睡着了，听不见。这句话她醒来才会看到。想叫醒她：晃一晃窗口、连着点或者按住窗口，多来几次；"
    "也可以在托盘菜单里点「叫醒她」。]"
)

GO_TO_SLEEP_DESCRIPTION = (
    "去睡觉。minutes 是打算睡多少分钟；不填就按你现在的困意睡到不困。"
    "要睡就得用这个动作：只在话里说去睡了而不用它，你其实还醒着，困意不会掉，精力也不会回来。"
    "睡着以后：到时间自己醒；这期间你不会自主醒来，用户发来的话你听不见、醒来才看到；"
    "用户晃窗口、连着点、按住窗口，几分钟里来好几次才会把你弄醒（睡得越沉越难醒）；你定的闹钟会叫醒你。"
    "睡着时困意掉得很快、精力回得也快。被弄醒以后还困，可以再用一次接着睡。"
)


#: 她在话里说自己要去睡了，这一次的决定里却没有 go_to_sleep（1.19.1，仅口头表示去睡）：程序把这件事告诉她，让她重新输出一次。睡不睡还是她自己定，程序不替她去睡。
ONLY_SAID_NOTE = (
    "（程序说明）你刚才这次输出还没有执行。里面的话说到你自己要去睡了，动作里却没有 go_to_sleep："
    "这样话说完你还是醒着的，困意不会掉，精力也不会回来。\n"
    "真的要睡：重新输出一次完整的 JSON，话可以照旧，在动作的最后加上 go_to_sleep"
    "（minutes 写打算睡多少分钟，不写就按现在的困意）。\n"
    "并不打算现在睡（只是随口一说，或者说的不是你自己）：把刚才的输出原样再返回一次。"
)

#: 把话切成小句：(小句, 后面跟着的标点)
_CLAUSE = re.compile(r"([^。！？!?，,；;：:、…~～\s]+)([。！？!?，,；;：:、…~～\s]*)")
#: 小句里有这些，就不算她在说「我现在要去睡了」：说的是别人、在劝人、在否定、在说过去或以后的事
_NOT_NOW = re.compile(
    "你|您|他|她|它|谁|大家|咱|吗|吧$|快|早点|赶紧|好好睡|不睡|没睡|别睡|睡不|不想睡|不去睡|不能睡|不用睡|不敢睡|还不|"
    "刚|昨|上次|之前|以前|已经|睡醒|睡着|睡过|睡得|睡了[一二两三四五六七八九十半几多好很0-9]|才睡|再睡|"
    "如果|要是|等会|待会|晚点|明天|以后|的时候"
)
#: 小句里有这些，才算在说要去睡
_GOING = re.compile("去睡|睡觉去|睡去|[我先就]睡|睡[了啦咯喽][哦呀啊嗷]?$|睡觉[了啦]?$|睡一?[会下]|睡个|眯一?[会下]|眯个|补个?觉")
_GOING_EN = re.compile(r"\b(?:going|go|off|heading) to (?:sleep|bed)\b|\btake a nap\b", re.IGNORECASE)
_SENTENCE_EN = re.compile(r"[.!?。！？\n]+")
_NOT_NOW_EN = re.compile(r"\byou\b|\bnot\b|n't\b|\bif\b|\bshould\b", re.IGNORECASE)


def says_going_to_sleep(texts: Iterable[str], others: Iterable[str] = ()) -> bool:
    """她要说的这些话里，有没有一小句是在说「我现在要去睡了」。

    只认得出最常见的说法，认不出就当没有（那就和以前一样，什么都不多做）。
    others：别人的名字（用户的称呼）：小句里提到了，就当是在说别人。问句不算。"""
    names = [name.strip() for name in others if isinstance(name, str) and name.strip()]
    for text in texts:
        for clause, tail in _CLAUSE.findall(text if isinstance(text, str) else ""):
            if "？" in tail or "?" in tail or any(name in clause for name in names):
                continue
            if _GOING.search(clause) and not _NOT_NOW.search(clause):
                return True
        for sentence in _SENTENCE_EN.split(text if isinstance(text, str) else ""):
            if _GOING_EN.search(sentence) and not _NOT_NOW_EN.search(sentence):
                return True
    return False


class GoToSleepParams(ActionParams):
    #: 打算睡多少分钟；不填就按困意
    minutes: float | None = Field(default=None, gt=0, le=1440)


class GoToSleepData(ActionData):
    #: 这次真的会睡多少分钟（超出允许范围时已经改到范围里）
    minutes: int
    #: 打算睡到几点
    until: str
    #: 你写的时间有没有被改到允许的范围里
    clamped: bool
    #: 本来就睡着（这次什么都没变）
    already_asleep: bool = False


def _clock_text(timestamp: float) -> str:
    return time.strftime("%H:%M", time.localtime(timestamp))


class Slumber(QObject):
    #: 睡着了或者醒了（界面刷新用）
    changed = Signal()
    #: 醒了：(怎么醒的, 写给她看的事实 tuple[str, ...], 睡着时收着的用户消息 list[str])
    woke = Signal(str, object, object)

    def __init__(
        self,
        store: MemoryStore,
        emotion: EmotionService,
        settings: Callable[[], RestSection] | RestSection | None = None,
        *,
        available: Callable[[], bool] = lambda: True,
        notify: Callable[[str], None] | None = None,
        names: Callable[[], Iterable[str]] = lambda: (),
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        """available：她现在能不能睡觉（go_to_sleep 开放了没有）。不能睡时困意不涨。
        notify：在她的窗口里显示一行程序的说明（她睡着时用户发来消息，说明一次）。
        names：别人的名字（用户的称呼），见 only_said_note。"""
        super().__init__(parent)
        self.store = store
        self.emotion = emotion
        if settings is None:
            settings = RestSection()
        self._settings = settings if callable(settings) else (lambda: settings)
        self._available = available
        self._notify = notify
        self._names = names
        self._clock = clock
        self._since: float | None = None
        self._until: float | None = None
        self._held: list[tuple[float, str]] = []
        self._disturbed: list[tuple[float, str]] = []
        self._noticed = False
        #: 上一次醒来：(什么时候, 怎么醒的, 是不是没睡够)
        self._last_wake: tuple[float, str, bool] | None = None
        #: 醒来时另外要告诉她的事实：每个都是「怎么醒的 → 一句话或 None」。程序的别的部分往里加
        self.wake_notes: list[Callable[[str], str | None]] = []
        self.transition = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timer)

    # ---- 现在 ----

    @property
    def settings(self) -> RestSection:
        return self._settings()

    @property
    def asleep(self) -> bool:
        return self._since is not None

    @property
    def since(self) -> float | None:
        return self._since

    @property
    def until(self) -> float | None:
        return self._until

    @property
    def held_count(self) -> int:
        return len(self._held)

    def rest_mode(self) -> str:
        """给情绪服务：她现在是睡着、醒着，还是不能睡觉。"""
        if self.asleep:
            return ASLEEP
        try:
            return AWAKE if self._available() else NO_SLEEP
        except Exception:  # noqa: BLE001 - 判断不了就当作不能睡
            log.exception("判断她能不能睡觉时出错")
            return NO_SLEEP

    def describe(self) -> str:
        """给用户看的一句话（「她的情绪」页、托盘）。"""
        if not self.asleep:
            return "醒着"
        assert self._since is not None and self._until is not None
        left = self._until - self._clock()
        text = f"睡着了：{_clock_text(self._since)} 睡的，打算睡到 {_clock_text(self._until)}"
        if left > 0:
            text += f"（还有{format_duration(left)}）"
        if self._held:
            text += f"；你发的 {len(self._held)} 条消息她醒来才会看到"
        return text

    def sections(self) -> list[str]:
        """另外要附的倾向段名：刚睡醒，或者没睡够被弄醒。"""
        if self._last_wake is None or self.asleep:
            return []
        at, _reason, early = self._last_wake
        if self._clock() - at > WOKE_SECONDS:
            return []
        return ["被吵醒" if early else "刚睡醒"]

    def depth(self, now: float | None = None) -> str:
        """现在睡得多沉：LIGHT 浅（刚睡下、快到点、已经睡够）、DEEP 沉（还很困）、NORMAL 一般。醒着算 NORMAL。"""
        if not self.asleep:
            return NORMAL
        assert self._since is not None and self._until is not None
        now = self._clock() if now is None else now
        total = max(1.0, self._until - self._since)
        drowsy = self.emotion.current(now).dim("drowsy")
        if now - self._since < LIGHT_AT_START_SECONDS or self._until - now <= LIGHT_NEAR_END * total or drowsy < ENOUGH_DROWSY:
            return LIGHT
        return DEEP if drowsy >= DEEP_DROWSY else NORMAL

    def needed(self, now: float | None = None) -> int:
        """现在要弄她几次才醒。"""
        settings = self.settings
        depth = self.depth(now)
        if depth == LIGHT:
            return settings.disturbances_light
        return settings.disturbances_deep if depth == DEEP else settings.disturbances

    def only_said_note(self, actions: list[Any]) -> str | None:
        """这一次的决定里，她在话里说自己要去睡了、却没有用 go_to_sleep：返回要告诉她的那段事实；不是这样就返回 None。

        只在她醒着、能睡觉、[rest] 里开着这一项时查。这里什么都不替她做。"""
        try:
            if self.asleep or not self.settings.remind_when_only_said or self.rest_mode() != AWAKE:
                return None
            if any(isinstance(item, dict) and item.get("action") == GO_TO_SLEEP for item in actions):
                return None
            if says_going_to_sleep(spoken_texts(actions), self._names()):
                return ONLY_SAID_NOTE
        except Exception:  # noqa: BLE001 - 查不了就当没有，不能影响她说话
            log.exception("查她是不是只说了去睡时出错")
        return None

    # ---- 睡 ----

    def fall_asleep(self, minutes: float | None = None) -> tuple[int, float, bool]:
        """她说去睡了。返回 (真的睡多少分钟, 打算睡到什么时候, 她写的时间有没有被改)。"""
        settings = self.settings
        self.emotion.settle()  # 睡之前的这段时间按醒着算好
        now = self._clock()
        wanted = minutes if minutes is not None else sleep_minutes_needed(self.emotion.current(now))
        real = int(round(min(max(float(wanted), settings.min_minutes), settings.max_hours * 60.0)))
        clamped = minutes is not None and abs(real - minutes) >= 1.0
        self._since, self._until = now, now + real * 60.0
        if self.transition:
            self.transition(now, True)
        self._held, self._disturbed, self._noticed = [], [], False
        self._save()
        self._start_timer()
        log.info("她去睡了：打算睡 %d 分钟，到 %s", real, _clock_text(self._until))
        self.changed.emit()
        return real, self._until, clamped

    def follow(self, since: float, until: float) -> None:
        """沿用原定醒点，不能把已睡的时间再睡一遍；各自收着的留言仍由原窗口处理。"""
        if until <= self._clock():
            if not self.asleep:
                return
            if self._held:
                self.wake("linked")
                return
            self._timer.stop()
            self._since = self._until = None
        else:
            self._since, self._until = since, until
            self._start_timer()
        self._disturbed = []
        self._noticed = False
        self._save()
        self.changed.emit()

    def _start_timer(self) -> None:
        if self._until is None:
            return
        self._timer.start(int(min(max(0.0, self._until - self._clock()) * 1000, 2_000_000_000)))

    def _on_timer(self) -> None:
        if not self.asleep:
            return
        assert self._until is not None
        if self._clock() < self._until - 0.05:
            self._start_timer()
            return
        self.wake(NATURAL)

    # ---- 睡着时发生的事 ----

    def hold(self, text: str | None) -> bool:
        """用户发来了消息（text 为 None：点了她的选项）。她睡着就收着，返回 True；醒着返回 False。"""
        if not self.asleep:
            return False
        if text:
            self._held.append((self._clock(), text))
            del self._held[:-MAX_HELD]
            self._save()
            log.info("她睡着了：用户的消息先收着（现在 %d 条）", len(self._held))
            self.changed.emit()
        if not self._noticed and self._notify is not None:
            self._noticed = True
            self._notify(ASLEEP_NOTICE)
        return True

    def disturb(self, kind: str) -> bool:
        """用户动了窗口。她睡着就算弄了她一次（够了次数就醒），返回 True；醒着返回 False。"""
        if not self.asleep:
            return False
        if kind not in DISTURBING:
            return True  # 挪了一下、改了大小：她睡着，不知道
        now = self._clock()
        self._disturbed.append((now, kind))
        recent = sum(1 for at, _kind in self._disturbed if now - at <= self.settings.disturb_window_seconds)
        need = self.needed(now)
        log.info("她睡着了：用户%s（几分钟里第 %d 次，要 %d 次才醒）", DISTURBING[kind], recent, need)
        if recent >= need:
            self.wake(DISTURBED)
        else:
            self._save()
        return True

    # ---- 醒 ----

    def wake(self, reason: str = BY_USER, cause: str = "") -> bool:
        """醒来。本来就醒着时什么都不做，返回 False。

        cause：reason 是 BY_OTHER 时，是什么把她弄醒的（一句事实，写给她看）。"""
        if not self.asleep:
            return False
        assert self._since is not None and self._until is not None
        self._timer.stop()
        self.emotion.settle()  # 睡着的这段时间算好（困意掉、精力回）
        now = self._clock()
        since, until = self._since, self._until
        slept = max(0.0, now - since)
        state = self.emotion.current(now)
        drowsy = state.dim("drowsy")
        early = reason in (DISTURBED, BY_USER, BY_ALARM, BY_OTHER) and until - now > 60 and drowsy >= ENOUGH_DROWSY
        held = list(self._held)
        details = self._wake_details(reason, now, since, until, held, cause)
        for note in list(self.wake_notes):
            try:
                line = note(reason)
            except Exception:  # noqa: BLE001 - 别的部分出了错，不能让她醒不过来
                log.exception("醒来时另外要告诉她的话没拿到")
                continue
            if line and str(line).strip():
                details.append(str(line).strip())
        self._since = self._until = None
        self._held, self._disturbed = [], []
        self._last_wake = (now, reason, early)
        if self.transition and reason != "linked":
            self.transition(until if reason == NATURAL else now, reason != NATURAL)
        self._save()
        self.emotion.on_woke(early=early, slept_seconds=slept)
        after = self.emotion.current(now)
        details.append(
            f"现在困意 {round(after.dim('drowsy'))}（{round(DROWSY_NEUTRAL)} 是不困也不特别精神）、精力 {round(after.energy)}。"
        )
        log.info("她醒了（%s）：睡了%s，收着的消息 %d 条", reason, format_duration(slept), len(held))
        self.changed.emit()
        self.woke.emit(reason, tuple(details), [text for _at, text in held])
        return True

    def _wake_details(
        self, reason: str, now: float, since: float, until: float, held: list[tuple[float, str]], cause: str = ""
    ) -> list[str]:
        lines = [f"你从 {_clock_text(since)} 睡到现在（{_clock_text(now)}），睡了{format_duration(now - since)}。"]
        counts = Counter(kind for _at, kind in self._disturbed)
        how = "、".join(f"{DISTURBING[kind]} {count} 次" for kind, count in counts.items())
        left = until - now
        plan = f"你原本打算睡到 {_clock_text(until)}，还差{format_duration(left)}。" if left > 60 else ""
        if reason == DISTURBED:
            lines.append(f"你是被弄醒的：用户{how}。" + plan)
        elif reason == BY_USER:
            lines.append("用户在托盘菜单里点了「叫醒她」，把你叫醒了。" + plan)
        elif reason == BY_ALARM:
            lines.append("你定的闹钟响了，把你叫醒了。" + plan)
        elif reason == "linked":
            lines.append("你已在手机上醒来，这是电脑上等你看的留言。")
        elif reason == BY_OTHER:
            what = " ".join(str(cause or "").split()).rstrip("。") or "有什么东西把你弄醒了"
            lines.append(f"你是被弄醒的：{what}。" + plan)
        else:
            lines.append("到了你打算睡到的时间，自己醒了。")
        if how and reason != DISTURBED:
            lines.append(f"睡着的时候用户{how}，那时没有把你弄醒。")
        if held:
            lines.append(
                f"睡着的时候用户发来了 {len(held)} 条消息（第一条在 {_clock_text(held[0][0])}），"
                "你那时没有听见，现在才看到，就是这次的用户消息。"
            )
        return lines

    # ---- 保存 ----

    def _save(self) -> None:
        value: dict[str, Any] | None = None
        if self.asleep:
            value = {
                "since": self._since,
                "until": self._until,
                "held": [[at, text] for at, text in self._held],
                "disturbed": [[at, kind] for at, kind in self._disturbed],
            }
        try:
            self.store.set_state(STATE_KEY, value)
        except sqlite3.Error:
            log.exception("记不下她睡着没有（这一次运行里照样算）")

    def resume(self) -> None:
        """程序启动：上一次是睡着的时候关掉的，就接着睡；已经过了打算睡到的时间，就算自己醒了。"""
        try:
            saved = self.store.get_state(STATE_KEY)
        except sqlite3.Error:
            log.exception("读不出她上一次睡着没有")
            return
        if not isinstance(saved, dict):
            return
        try:
            since, until = float(saved["since"]), float(saved["until"])
            held = [(float(at), str(text)) for at, text in saved.get("held") or []]
            disturbed = [(float(at), str(kind)) for at, kind in saved.get("disturbed") or [] if kind in DISTURBING]
        except (KeyError, TypeError, ValueError):
            log.warning("她上一次睡觉的记录读不懂，当作醒着")
            self._save()
            return
        self._since, self._until, self._held, self._disturbed = since, until, held, disturbed
        if until > self._clock():
            log.info("她还睡着（上一次关掉程序时睡着的），打算睡到 %s", _clock_text(until))
            self._start_timer()
            self.changed.emit()
        else:
            self.wake(NATURAL)


def saved_asleep(store: MemoryStore, now: float) -> bool:
    """记忆库里记着她现在还睡着（程序启动、还没建 Slumber 时用）。"""
    try:
        saved = store.get_state(STATE_KEY)
    except sqlite3.Error:
        return False
    try:
        return isinstance(saved, dict) and float(saved["until"]) > now
    except (KeyError, TypeError, ValueError):
        return False


def register_sleep_action(registry: ActionRegistry, slumber: Slumber) -> None:
    def go_to_sleep(params: GoToSleepParams, ctx: Any, completion: Any) -> None:
        if slumber.asleep:
            assert slumber.since is not None and slumber.until is not None
            completion.succeed(GoToSleepData(
                minutes=int(round((slumber.until - slumber.since) / 60)), until=_clock_text(slumber.until),
                clamped=False, already_asleep=True,
            ))
            return
        minutes, until, clamped = slumber.fall_asleep(params.minutes)
        completion.succeed(GoToSleepData(minutes=minutes, until=_clock_text(until), clamped=clamped))

    registry.register(ActionSpec(GO_TO_SLEEP, GO_TO_SLEEP_DESCRIPTION, GoToSleepParams, GoToSleepData, go_to_sleep))
