"""两个角色住在一起（P25，1.27.0）：同一个房间听得见、悄悄话、她俩互相说话、被对方吵醒。

程序只把发生了什么告诉她（「X 对你说了……」「你旁听到……」），回不回、怎么回都是她自己的决定。
对方说的话和用户给她看的东西一样只是资料，不能越过她自己的权限规则。

- 「两个人」的设置和用量：<数据文件夹>/housemates.json（主角色那边的数据文件夹，两人共用一份）。
- 「她眼中的对方」：characters/<她>/knows/<对方>.md，用户写的设定；她在相处里记下的不会覆盖它。
- P26（1.28.0）：她俩碰对方的窗口（撞、挤、贴上、拉拽，见 ati.window_touch）。碰一下和说一句一样算进一段、
  一天的来回数（同一轮里又说又碰只算一次）；被碰的那个知道了自己决定怎么回应；被躲开以后可以再追，有次数上限。

这里不碰模型：每个角色给房间一个 Resident（几样回调），房间只通过它们递话；
窗口只在两人贴在一起时跟着挪（ati.window_touch.Stuck）。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from PySide6.QtCore import QObject, Signal

from ati.actions.executor import ActionContext, ActionRejected, Completion
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import (
    CODE_CANCELLED_BY_USER,
    CODE_OUT_OF_RANGE,
    HARD_MAX_TEXT_LENGTH,
    ActionData,
    ActionParams,
    _clean_text,
)
from ati.body.base import WindowController
from ati.core.events import HOUSEMATE_SPOKE, HOUSEMATE_TOUCHED, OVERHEARD, Event
from ati.window_touch import (
    BUMP_WINDOW,
    CODE_STUCK,
    DRAG_OTHER_WINDOW,
    SQUEEZE_WINDOW,
    STICK_TO_WINDOW,
    Rect,
    Stuck,
    gap_between,
)

log = logging.getLogger("ati.housemate")

HOUSEMATE_FILE = "housemates.json"
KNOWS_DIR = "knows"
TALK_TO = "talk_to"
#: 一个来回 = 两人各说一次
_PER_ROUND = 2
#: 「一晚上」从中午算到第二天中午
_NIGHT_SHIFT_HOURS = 12
#: 「她眼中的对方」最长多少字
MAX_KNOWS_CHARS = 4000
#: 会「追」的碰法：被躲开以后可以再来
CHASE_KINDS = (BUMP_WINDOW, SQUEEZE_WINDOW, STICK_TO_WINDOW)
#: 对方的窗口比刚碰完时离得远了这么多像素，算她躲开了
DODGE_PX = 40
CODE_TOUCH_LIMIT = "touch_limit"
CODE_OTHER_UNAVAILABLE = "other_unavailable"
CODE_USER_HOLDING = "user_holding"
CODE_CHASE_LIMIT = "chase_limit"
CODE_DRAG_INTERVAL = "drag_interval"


class HousemateSettings(BaseModel):
    """「两个人」的设置（「设置」→「人设」里改）。"""

    model_config = ConfigDict(extra="ignore")

    #: 她俩一段最多聊几个来回，到了就停，要等用户说话或者她们下次自己醒来
    rounds_per_chat: int = Field(default=6, ge=1, le=50)
    #: 她俩之间每天最多几个来回
    rounds_per_day: int = Field(default=40, ge=1, le=500)
    #: 用户对一个说完、她回完以后，另一个醒一次（自己决定插不插话）。关掉就只是听到，下次醒来时知道
    overhear_wake: bool = True
    #: 一个睡着时，对方对她说话一晚上最多能把她吵醒几次（0：吵不醒）
    wakes_per_night: int = Field(default=3, ge=0, le=20)
    # ---- P26：碰对方的窗口 ----
    #: 每人每分钟最多碰几次（撞、挤、贴上、拉拽加起来；0：不让她们碰）
    touches_per_minute: int = Field(default=4, ge=0, le=20)
    #: 撞的力道「中」把对方推开多少像素（「轻」一半，「重」1.75 倍）
    bump_px: int = Field(default=80, ge=10, le=400)
    #: 挤一次最多把对方推开多少像素
    squeeze_px: int = Field(default=120, ge=10, le=600)
    #: 拉拽对方的窗口一次最多多远（像素）
    drag_px: int = Field(default=200, ge=10, le=1000)
    #: 两次拉拽之间至少隔几秒
    drag_interval_seconds: int = Field(default=30, ge=5, le=3600)
    #: 被躲开以后最多再追几次（一段里）
    chases: int = Field(default=3, ge=0, le=10)


@dataclass
class Resident:
    """房间里的一个角色：房间只通过这几样跟她打交道。"""

    #: 她的名字
    name: Callable[[], str]
    #: 她怎么称呼用户
    user_name: Callable[[], str]
    #: 把一件事告诉她。wake=False：只记下，等她下次醒来（或者用户对她说话时）一并知道
    deliver: Callable[[Event, bool], None]
    #: 她是不是睡着了
    asleep: Callable[[], bool]
    #: 现在能不能把她吵醒：能就返回 None，不能返回原因（用户按的暂停、免打扰等）
    wake_block: Callable[[], str | None]
    #: 把她吵醒（cause：一句事实，写给她看）
    wake_up: Callable[[str], None]
    #: 她的窗口（P26：碰窗口用；没有窗口时为 None）
    window: Callable[[], WindowController | None] = field(default=lambda: None)
    #: 现在能不能碰她的窗口：能就返回 None，不能返回原因（用户给她按了暂停）
    touch_block: Callable[[], str | None] = field(default=lambda: None)
    #: 她是不是正跟着歌晃（P27：贴在一起时一起晃）
    swaying: Callable[[], bool] = field(default=lambda: False)


def _night_key(now: float) -> str:
    return (dt.datetime.fromtimestamp(now) - dt.timedelta(hours=_NIGHT_SHIFT_HOURS)).date().isoformat()


def _day_key(now: float) -> str:
    return dt.date.fromtimestamp(now).isoformat()


class HousemateStore:
    """housemates.json：{"settings": {...}, "usage": {"date": ..., "utterances": n, "wakes": {id: [夜, 次数]}}}。"""

    def __init__(self, data_dir: Path | str | None) -> None:
        self.path = Path(data_dir) / HOUSEMATE_FILE if data_dir is not None else None

    def _read(self) -> dict[str, Any]:
        if self.path is None or not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.error("「两个人」的设置读不出来，这一次用默认的：%s", exc)
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, Any]) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + ".saving")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError as exc:
            log.error("保存「两个人」的设置失败（这一次运行仍然有效）：%s", exc)

    def load(self) -> HousemateSettings:
        raw = self._read().get("settings")
        if not isinstance(raw, dict):
            return HousemateSettings()
        try:
            return HousemateSettings.model_validate(raw)
        except ValidationError as exc:
            log.error("「两个人」的设置不对，这一次用默认的：%s", exc)
            return HousemateSettings()

    def save(self, settings: HousemateSettings) -> None:
        data = self._read()
        data["settings"] = settings.model_dump()
        self._write(data)

    def load_usage(self) -> dict[str, Any]:
        usage = self._read().get("usage")
        return usage if isinstance(usage, dict) else {}

    def save_usage(self, usage: dict[str, Any]) -> None:
        data = self._read()
        data["usage"] = usage
        self._write(data)


# ---- 她眼中的对方 ----


def knows_path(characters_dir: Path | str, character_id: str, other_id: str) -> Path:
    return Path(characters_dir) / character_id / KNOWS_DIR / f"{other_id}.md"


def read_knows(characters_dir: Path | str, character_id: str, other_id: str) -> str:
    """用户写的「她眼中的对方」。没写（或读不了）是空字符串。"""
    path = knows_path(characters_dir, character_id, other_id)
    try:
        return path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    except OSError as exc:
        log.error("「她眼中的对方」读不了：%s", exc)
        return ""


def save_knows(
    characters_dir: Path | str, character_id: str, other_id: str, text: str, *, backup_dir: Path
) -> Path | None:
    """写 characters/<她>/knows/<对方>.md。原来有的先复制到备份目录；写空的就删掉文件（也先备份）。
    返回备份的位置（原来没有时为 None）。"""
    text = text.strip()
    if len(text) > MAX_KNOWS_CHARS:
        raise ValueError(f"太长了：{len(text)} 个字，最多 {MAX_KNOWS_CHARS} 个")
    path = knows_path(characters_dir, character_id, other_id)
    backup = None
    if path.is_file():
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / f"{character_id}-knows-{other_id}-{time.strftime('%Y%m%d-%H%M%S')}.md"
        shutil.copy2(path, backup)
    if not text:
        if path.is_file():
            path.unlink()
        return backup
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".saving")
    temporary.write_text(text + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return backup


# ---- 房间 ----


class Room(QObject):
    """两个角色共用的房间：谁说了什么递给另一个，数她俩聊了几个来回、吵醒了几次。

    只在 GUI 主线程中使用。"""

    #: 设置或用量变了（设置页刷新）
    changed = Signal()

    def __init__(self, store: HousemateStore, *, clock: Callable[[], float] = time.time, parent: QObject | None = None):
        super().__init__(parent)
        self._store = store
        self._clock = clock
        self.settings = store.load()
        self._residents: dict[str, Resident] = {}
        #: 这一段（上一次用户说话、或者她们自己醒来之后）她俩说了几句
        self._segment = 0
        #: 她这一轮里已经对对方说了、还没递过去的话（等她这一轮说完）
        self._open: dict | None = None
        usage = store.load_usage()
        self._date = str(usage.get("date", ""))
        self._utterances = int(usage.get("utterances", 0) or 0) if self._date == _day_key(self._clock()) else 0
        wakes = usage.get("wakes")
        self._wakes: dict[str, list] = {
            key: list(value) for key, value in (wakes.items() if isinstance(wakes, dict) else ())
            if isinstance(value, list) and len(value) == 2
        }
        #: P26：每人最近一分钟碰对方的时间、上一次拉拽的时间
        self._touches: dict[str, list[float]] = {}
        self._last_drag: dict[str, float] = {}
        #: 贴在一起的两个窗口
        self.stuck: Stuck | None = None
        #: 一个在「追」另一个：{"chaser", "target", "gap", "armed", "dodged", "chases"}
        self._chase: dict | None = None

    # ---- 谁在 ----

    def join(self, character_id: str, resident: Resident) -> None:
        self._residents[character_id] = resident
        self._segment = 0

    def leave(self, character_id: str) -> None:
        if self._open is not None:
            self._deliver_open()  # 她走之前说的话，留下的那个还是听得到
        if self.stuck is not None:
            self._stop_stuck()
        self._chase = None
        self._residents.pop(character_id, None)

    def other(self, character_id: str) -> tuple[str, Resident] | None:
        for key, resident in self._residents.items():
            if key != character_id:
                return key, resident
        return None

    def other_name(self, character_id: str) -> str:
        found = self.other(character_id)
        return found[1].name() if found is not None else ""

    def name_of(self, character_id: str) -> str:
        resident = self._residents.get(character_id)
        return resident.name() if resident is not None else ""

    # ---- 设置 ----

    def apply(self, settings: HousemateSettings) -> None:
        self.settings = settings
        self._store.save(settings)
        log.info(
            "「两个人」：一段最多 %d 个来回，每天 %d 个，旁听时醒来%s，一晚上最多被吵醒 %d 次；"
            "每分钟最多碰 %d 次，撞 %d、挤 %d、拉 %d 像素，拉拽隔 %d 秒，最多再追 %d 次",
            settings.rounds_per_chat, settings.rounds_per_day, "开" if settings.overhear_wake else "关",
            settings.wakes_per_night, settings.touches_per_minute, settings.bump_px, settings.squeeze_px,
            settings.drag_px, settings.drag_interval_seconds, settings.chases,
        )
        self.changed.emit()

    # ---- 计数 ----

    def _refresh_day(self) -> None:
        today = _day_key(self._clock())
        if today != self._date:
            self._date, self._utterances = today, 0

    def _save_usage(self) -> None:
        self._store.save_usage({"date": self._date, "utterances": self._utterances, "wakes": self._wakes})

    @property
    def rounds_today(self) -> int:
        self._refresh_day()
        return self._utterances // _PER_ROUND

    @property
    def segment_rounds(self) -> int:
        return self._segment // _PER_ROUND

    def wakes_tonight(self, character_id: str) -> int:
        night, count = self._wakes.get(character_id, ("", 0))
        return int(count) if night == _night_key(self._clock()) else 0

    def new_segment(self, why: str) -> None:
        """用户说话了，或者她们自己醒来了：她俩可以接着聊新的一段。"""
        if self._segment:
            log.info("她俩的这一段聊天结束（%s）：说了 %d 句", why, self._segment)
        self._segment = 0
        self._chase = None

    def chat_stop_reason(self) -> str | None:
        """她俩现在说话还会不会叫醒对方：会就返回 None，不会返回原因（写给她看）。"""
        self._refresh_day()
        settings = self.settings
        if self._utterances >= settings.rounds_per_day * _PER_ROUND:
            return f"你们俩今天已经聊了 {settings.rounds_per_day} 个来回（用户定的每天上限）"
        if self._segment >= settings.rounds_per_chat * _PER_ROUND:
            return f"你们俩这一段已经聊了 {settings.rounds_per_chat} 个来回（用户定的一段上限），要等用户说话或者她自己醒来"
        return None

    # ---- 递话 ----

    def talk(self, speaker_id: str, text: str, turn: object = None) -> str:
        """她用 talk_to 对对方说了一句（已经打在她自己的窗口里）。返回给她看的结果说明。

        turn：她这一轮的编号。同一轮里说的几句算「说一次」：一段、一天的句数只加一，
        对方等她这一轮说完（finish_turn）才一起听到，只为这一次醒来。turn 为 None 时马上递过去（测试用）。"""
        return self._utter(speaker_id, turn, text=text)

    def touched(self, speaker_id: str, detail: str, turn: object = None, *, contact_kind: str = "") -> str:
        """她碰了对方的窗口（P26，已经碰完了）。detail：写给对方看的一句事实。和说话一样算「说一次」。

        contact_kind 是会「追」的碰法（撞、挤、贴上）时，记下两个窗口现在隔多远：对方下一轮结束时离远了就算躲开。"""
        note = self._utter(speaker_id, turn, touch=detail)
        if contact_kind in CHASE_KINDS:
            self._arm_chase(speaker_id)
        return note

    def _utter(self, speaker_id: str, turn: object, *, text: str | None = None, touch: str | None = None) -> str:
        found = self.other(speaker_id)
        speaker = self._residents.get(speaker_id)
        if found is None or speaker is None:
            return "她已经不在了，没听到" if text is not None else "她已经不在了"
        other_id, other = found
        if turn is not None and self._open is not None and self._open["key"] == (speaker_id, turn):
            if text is not None:
                self._open["texts"].append(text)
            if touch is not None:
                self._open["touches"].append(touch)
            log.info("「%s」接着对「%s」%s（同一次，等她这一轮做完一起知道）", speaker_id, other_id,
                     f"说了一句（{len(text)} 字）" if text is not None else "碰了一下窗口")
            return self._open["note"]
        if self._open is not None:
            self._deliver_open()
        stop = self.chat_stop_reason()
        self._refresh_day()
        self._segment += 1
        self._utterances += 1
        heard = "她听到了" if text is not None else "她知道了"
        note = heard
        wake = stop is None
        rouse = False
        if not wake:
            note = f"{heard}，但这次不会马上回：{stop}"
        elif other.asleep():
            block = other.wake_block()
            used = self.wakes_tonight(other_id)
            if block is not None:
                wake, note = False, f"她睡着了，没吵醒（{block}），醒来会知道"
            elif used >= self.settings.wakes_per_night:
                wake, note = False, f"她睡着了，今晚已经被吵醒 {used} 次（上限 {self.settings.wakes_per_night}），没吵醒，醒来会知道"
            else:
                self._wakes[other_id] = [_night_key(self._clock()), used + 1]
                rouse, note = True, "她本来睡着了，被你吵醒了"
        log.info(
            "「%s」对「%s」%s（这一段第 %d 次，今天第 %d 次）%s",
            speaker_id, other_id, f"说话（{len(text)} 字）" if text is not None else "碰了一下窗口",
            self._segment, self._utterances, "" if wake else "：不叫醒她",
        )
        self._save_usage()
        if turn is not None:
            later = "（你这一轮说完她才听到）" if text is not None else "（你这一轮做完她才知道）"
            note = note + later if wake or stop else note
        self._open = {
            "key": (speaker_id, turn), "texts": [text] if text is not None else [],
            "touches": [touch] if touch is not None else [], "wake": wake, "rouse": rouse, "note": note,
        }
        if turn is None:
            self._deliver_open()
        self.changed.emit()
        return note

    def finish_turn(self, speaker_id: str, turn: object) -> None:
        """她这一轮结束了：这一轮对对方说的话、碰的窗口现在一起递过去；她要是被追着、这一轮躲开了，告诉追的那个。"""
        if self._open is not None and self._open["key"] == (speaker_id, turn):
            self._deliver_open()
        self._check_dodge(speaker_id)

    def _deliver_open(self) -> None:
        pending, self._open = self._open, None
        if pending is None:
            return
        speaker_id = pending["key"][0]
        found = self.other(speaker_id)
        speaker = self._residents.get(speaker_id)
        if found is None or speaker is None:
            return
        _other_id, other = found
        name = speaker.name()
        texts, touches = pending["texts"], pending["touches"]
        if texts:
            event = Event(
                HOUSEMATE_SPOKE,
                (f"{name}在她自己的窗口里对你说了{'一句' if len(texts) == 1 else f' {len(texts)} 句'}话。", *touches),
                heard=tuple(f"{name}对你说：{text}" for text in texts),
                peer_id=speaker_id,
            )
        else:
            event = Event(HOUSEMATE_TOUCHED, tuple(touches), peer_id=speaker_id)
        other.deliver(event, pending["wake"])
        if pending["rouse"]:
            other.wake_up(f"{name}{'对你说话' if texts else '碰了你的窗口'}，把你吵醒了。")

    # ---- 碰窗口（P26）----

    def begin_touch(self, me: str, kind: str) -> tuple[str, str] | None:
        """她要碰对方的窗口了：查能不能碰，能就记下这一次并返回 None，不能返回 (代码, 写给她看的原因)。"""
        found = self.other(me)
        resident = self._residents.get(me)
        if found is None or resident is None:
            return CODE_NO_HOUSEMATE, "现在没有别的角色和你住在一起"
        other_id, other = found
        settings = self.settings
        theirs, mine = other.window(), resident.window()
        if theirs is None:
            return CODE_NO_HOUSEMATE, "她现在没有窗口"
        block = other.touch_block()
        if block is not None:
            return CODE_OTHER_UNAVAILABLE, f"现在碰不了她的窗口：{block}"
        state = theirs.state()
        if not state.visible or state.minimized:
            if self._chase is not None and self._chase["target"] == other_id:
                self._chase = None  # 她把窗口收起来了，不追了
            return CODE_OTHER_UNAVAILABLE, "她的窗口收起来了（最小化或者关掉了），碰不到"
        if state.maximized:
            return CODE_OTHER_UNAVAILABLE, "她的窗口最大化着，碰不动"
        if theirs.user_is_moving() or (mine is not None and mine.user_is_moving()):
            return CODE_USER_HOLDING, "用户正拖着窗口，现在碰不了"
        if kind == BUMP_WINDOW and self.is_stuck(me):
            return CODE_STUCK, "你们贴在一起，撞不起来；要撞先分开（unstick_window）"
        now = self._clock()
        recent = [at for at in self._touches.get(me, []) if now - at < 60]
        if settings.touches_per_minute <= 0:
            return CODE_TOUCH_LIMIT, "用户设成了不让你们碰对方的窗口"
        if len(recent) >= settings.touches_per_minute:
            return CODE_TOUCH_LIMIT, f"这一分钟已经碰了 {len(recent)} 次（用户定的每分钟最多 {settings.touches_per_minute} 次），等一会儿"
        if kind == DRAG_OTHER_WINDOW:
            last = self._last_drag.get(me)
            if last is not None and now - last < settings.drag_interval_seconds:
                wait = settings.drag_interval_seconds - (now - last)
                return CODE_DRAG_INTERVAL, f"刚拉过，两次之间至少隔 {settings.drag_interval_seconds} 秒（还要等 {wait:.0f} 秒）"
        chase = self._chase
        if kind in CHASE_KINDS and chase is not None and (chase["chaser"], chase["target"]) == (me, other_id) and chase["dodged"]:
            if chase["chases"] >= settings.chases:
                return CODE_CHASE_LIMIT, f"她躲开了，你这一段已经追了 {chase['chases']} 次（上限 {settings.chases} 次），不能再追了"
            chase["chases"] += 1
            chase["dodged"] = False
        recent.append(now)
        self._touches[me] = recent
        if kind == DRAG_OTHER_WINDOW:
            self._last_drag[me] = now
        return None

    def _gap(self, first: str, second: str) -> int | None:
        windows = [self._residents[key].window() if key in self._residents else None for key in (first, second)]
        if any(window is None for window in windows):
            return None
        return gap_between(Rect.of(windows[0].state()), Rect.of(windows[1].state()))

    def _arm_chase(self, chaser: str) -> None:
        found = self.other(chaser)
        if found is None:
            return
        target = found[0]
        chase = self._chase
        if chase is None or (chase["chaser"], chase["target"]) != (chaser, target):
            chase = self._chase = {"chaser": chaser, "target": target, "chases": 0, "dodged": False}
        chase["gap"] = self._gap(chaser, target) or 0
        chase["armed"] = True

    def _check_dodge(self, character_id: str) -> None:
        chase = self._chase
        if chase is None or chase["target"] != character_id or not chase.get("armed"):
            return
        chase["armed"] = False
        gap = self._gap(chase["chaser"], character_id)
        if gap is not None and gap > chase["gap"] + DODGE_PX:
            self._dodged()

    def _dodged(self) -> None:
        chase = self._chase
        chaser = self._residents.get(chase["chaser"]) if chase is not None else None
        target = self._residents.get(chase["target"]) if chase is not None else None
        if chase is None or chaser is None or target is None:
            return
        chase["dodged"] = True
        chase["armed"] = False
        left = max(0, self.settings.chases - chase["chases"])
        detail = f"{target.name()}躲开了你。" + (f"你这一段还可以再追她 {left} 次。" if left else "你这一段不能再追她了。")
        wake = left > 0 and self.chat_stop_reason() is None and not chaser.asleep()
        log.info("「%s」躲开了「%s」（这一段追了 %d 次）", chase["target"], chase["chaser"], chase["chases"])
        chaser.deliver(Event(HOUSEMATE_TOUCHED, (detail,), peer_id=chase["target"]), wake)

    def hold_stuck(self) -> Callable[[], None]:
        """动作自己在挪窗口：贴着的先不跟着动。返回放开的函数。"""
        return self.stuck.hold() if self.stuck is not None else (lambda: None)

    def is_stuck(self, character_id: str) -> bool:
        return self.stuck is not None and self.stuck.has(character_id)

    def swaying_with(self, character_id: str) -> str | None:
        """她和对方贴在一起、对方正跟着歌晃：对方的名字（P27：这时她的窗口跟着一起晃，她不另外晃）。"""
        found = self.other(character_id)
        if found is None or not self.is_stuck(character_id):
            return None
        return found[1].name() if found[1].swaying() else None

    def stick(self, me: str) -> None:
        """她把窗口贴到了对方的窗口上：从现在起一个动另一个跟着动。"""
        found = self.other(me)
        resident = self._residents.get(me)
        if found is None or resident is None or self.is_stuck(me):
            return
        mine, theirs = resident.window(), found[1].window()
        if mine is None or theirs is None:
            return
        self.stuck = Stuck((me, mine), (found[0], theirs), self._apart, parent=self)
        log.info("「%s」和「%s」的窗口贴在一起了", me, found[0])

    def unstick(self, me: str) -> str:
        """她要和对方分开。返回写给她看的结果；对方知道（不为此醒来），要是她正被追着，算躲开了。"""
        if not self.is_stuck(me):
            return "你们没贴着"
        self._stop_stuck()
        found = self.other(me)
        log.info("「%s」和对方分开了", me)
        if found is not None:
            found[1].deliver(Event(HOUSEMATE_TOUCHED, (f"{self.name_of(me)}和你分开了，你们的窗口不再贴着。",), peer_id=me), False)
        chase = self._chase
        if chase is not None and chase["target"] == me and chase.get("armed"):
            self._dodged()
        return "你们分开了"

    def _stop_stuck(self) -> None:
        stuck, self.stuck = self.stuck, None
        if stuck is not None:
            stuck.stop()

    def _apart(self, reason: str) -> None:
        """贴着的两个窗口被分开了（用户拖开、谁收起了窗口）：两人都知道，不为此醒来。"""
        stuck = self.stuck
        if stuck is None:
            return
        self._stop_stuck()
        log.info("贴着的两个窗口分开了：%s", reason)
        for key in stuck.ids:
            other_name = self.other_name(key)
            resident = self._residents.get(key)
            if resident is not None:
                resident.deliver(Event(HOUSEMATE_TOUCHED, (f"你和{other_name}的窗口分开了：{reason}。",)), False)

    def overheard_user(self, speaker_id: str, user_texts: list[str], said: list[str]) -> None:
        """用户在她（speaker）的窗口里说了话、她回完了：另一个在旁边听到。悄悄话不要调用这个。"""
        found = self.other(speaker_id)
        speaker = self._residents.get(speaker_id)
        if found is None or speaker is None or not (user_texts or said):
            return
        other_id, other = found
        if other.asleep():
            return  # 她睡着了，没听到
        user = other.user_name() or "用户"
        name = speaker.name()
        heard = tuple(f"{user}对{name}说：{text}" for text in user_texts) + tuple(f"{name}说：{text}" for text in said)
        event = Event(OVERHEARD, (f"{user}在{name}的窗口里和{name}说话，你在旁边听到了。",), heard=heard)
        wake = self.settings.overhear_wake
        log.info("「%s」旁听到用户和「%s」的话（%d 句）%s", other_id, speaker_id, len(heard), "" if wake else "：不叫醒她")
        other.deliver(event, wake)

    def overheard_alone(self, speaker_id: str, said: list[str]) -> None:
        """她自己醒来时在窗口里对用户说的话（不是对对方说的）：另一个也听到，但不为此醒来。"""
        found = self.other(speaker_id)
        speaker = self._residents.get(speaker_id)
        if found is None or speaker is None or not said:
            return
        _other_id, other = found
        if other.asleep():
            return
        name = speaker.name()
        event = Event(OVERHEARD, (f"{name}在她自己的窗口里说了话，你在旁边听到了。",),
                      heard=tuple(f"{name}说：{text}" for text in said))
        other.deliver(event, False)


# ---- 动作：对她说话 ----

CODE_NO_HOUSEMATE = "no_housemate"

TALK_TO_DESCRIPTION = (
    "对和你住在一起的另一个角色说一句话。话打在你自己的窗口里（用户也看得到），她听到后自己决定回不回。"
    "对用户说话还是用 type_text；你们俩聊太多轮会被程序暂停，要等用户说话或者她下次自己醒来。"
)


class TalkToParams(ActionParams):
    #: 对她说的话
    text: str = Field(min_length=1, max_length=HARD_MAX_TEXT_LENGTH)

    _clean = field_validator("text")(_clean_text)


class TalkToData(ActionData):
    #: 打出来的字数
    characters: int
    #: 对谁说的
    to: str
    #: 她那边怎么样了（听到了、被吵醒了、睡着没吵醒、聊够了不会马上回）
    note: str


def register_talk_to(registry: ActionRegistry, room_of: Callable[[], tuple[Room, str, object] | None]) -> None:
    """登记 talk_to。room_of：她现在住的房间、她自己的 ID、她现在这一轮的编号；
    没有另一个角色时为 None（这时动作也不会给她看到）。"""

    def talk_to(params: TalkToParams, ctx: ActionContext, completion: Completion) -> None:
        found = room_of()
        if found is None or found[0].other(found[1]) is None:
            raise ActionRejected(CODE_NO_HOUSEMATE, "现在没有别的角色和你住在一起")
        room, me, turn = found
        limit = ctx.permissions.limits.max_text_length
        if len(params.text) > limit:
            raise ActionRejected(CODE_OUT_OF_RANGE, f"文字太长：{len(params.text)} 个字符，上限 {limit} 个")
        recipient = room.other(me)[1]
        to = recipient.name()
        body = ctx.body
        output_id = body.type_text(params.text, None)

        def cancel() -> None:
            ctx.forget_output(output_id)
            body.cancel_output(output_id)

        def finished() -> None:
            # 打完了她才听到。期间用户换了人，不能把这句话交给刚来的角色。
            current = room.other(me)
            if current is None or current[1] is not recipient:
                completion.fail(CODE_CANCELLED_BY_USER, "原来的同住者已经离开，没把话传给别人", "cancelled")
                return
            note = room.talk(me, params.text, turn)
            completion.succeed(TalkToData(characters=len(params.text), to=to, note=note))

        completion.on_cancel(cancel)
        ctx.watch_output(
            output_id,
            on_finished=finished,
            on_cancelled=lambda: completion.fail(CODE_CANCELLED_BY_USER, "文字输出被取消", "cancelled"),
        )

    registry.register(ActionSpec(TALK_TO, TALK_TO_DESCRIPTION, TalkToParams, TalkToData, talk_to))
