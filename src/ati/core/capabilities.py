"""能力管理（Capability Manager）：现在开放给角色哪些能力。

和 config/permissions.toml 的关系：

- permissions.toml 是用户写的上限：没有写 true 的动作，无论如何都不能用。
- 这里是「开放给角色的能力」：在上限之内，用户可以按等级或者逐项开放、收回，
  不用改配置文件，也不用重启。一个动作要同时被 permissions.toml 允许、并且作为能力开放，角色才能使用。

能力等级只是一组预设（L0 只能打字、L1 会记事和等待 …… L6 学习：上网和自主学习，L7 电脑：工作区文件和系统动作，
L8 拉拽另一个角色的窗口），不是好感度，也不是技能树。
每一项能力都可以单独开放、收回。

能力有两种：
- 动作：名称就是动作名称（type_text、get_time……）；
- 不是动作的能力：schedule_wake（自己决定下次什么时候醒来，即决定里的 next_wake_seconds）、
  feel_emotion（感受自己的情绪：每次做决定时看得到「你现在的状态」，决定里可以带 feeling，P15）。

开放和收回保存在 <数据目录>/capabilities.json。这个文件属于用户的数据；
角色不能通过任何动作改变它。
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

log = logging.getLogger("ati.capabilities")

FILENAME = "capabilities.json"
#: 文件里最多保留多少条开放 / 收回的记录
MAX_HISTORY = 100

#: 不是动作的能力
SCHEDULE_WAKE = "schedule_wake"
FEEL_EMOTION = "feel_emotion"
#: 不是动作的能力
NON_ACTION_CAPABILITIES = (SCHEDULE_WAKE, FEEL_EMOTION)


@dataclass(frozen=True)
class Level:
    key: str
    name: str
    description: str
    #: 这一级新增的能力
    capabilities: tuple[str, ...]


#: 1.9.2 按用户的要求重排：她在设定上是真人，本来就会记事、会等，所以「自主经验」和「等待」放在 L1；
#: 上网和自主学习合成一级「学习」。
LEVELS: tuple[Level, ...] = (
    Level("L0", "文字通信", "打字、读取用户输入；有另一个角色同住时，对她说话", ("type_text", "append_text", "talk_to")),
    Level(
        "L1",
        "自主经验",
        "等待；保存经验、回顾经历、安排活动；感受自己的情绪；困了自己去睡觉",
        ("wait", "remember", "recall", "finish_task", SCHEDULE_WAKE, FEEL_EMOTION, "go_to_sleep"),
    ),
    Level("L2", "文字表达", "开始利用文字大小、颜色、换行表达自己；突然用很大的字喊一句", ("set_font_size", "set_text_color", "clear_text", "shout")),
    Level(
        "L3",
        "窗口身体",
        "开始探索移动、缩放和透明度；抖一下、跳一下，弹出来挡住屏幕；自己把窗口置顶；跟着用户放的歌晃，"
        "看在放的歌的歌词和热评，记下自己对歌的看法；用户叫她时替用户切歌、暂停；"
        "叫来或送走同住者，撞、挤、贴上她的窗口，和她分开",
        ("resize_window", "move_window", "set_opacity", "minimize", "restore", "show_window", "hide_window",
         "wiggle", "pop_out", "pop_back", "pin_window", "sway_to_music", "stop_swaying", "look_up_song", "note_song",
         "control_music", "bump_window", "squeeze_window", "stick_to_window", "unstick_window", "companion_window"),
    ),
    Level("L4", "环境感知", "了解时间、用户是否空闲及自身状态", ("observe_body", "get_time", "get_idle_state")),
    Level("L5", "互动", "给用户出选项、画可以点的小图，等用户来点；向用户要东西",
          ("offer_choices", "draw_picture", "withdraw_choices", "want")),
    Level(
        "L6",
        "学习",
        "上网查东西、读网页（只读，网页内容只当资料）；记下想了解的事，自己去学、写读书笔记和看法",
        ("web_search", "web_read", "add_learning_goal", "start_learning", "drop_learning_goal"),
    ),
    # P17：每一样都可以在「能力」页单独开放；默认的初始等级（L5）不含这一级
    Level(
        "L7",
        "电脑",
        "看用户指定的文件夹、读里面的文件（文件内容只当资料）；锁屏、设闹钟、用默认浏览器打开网页",
        ("list_files", "read_file", "set_alarm", "cancel_alarm", "open_url", "lock_screen"),
    ),
    # P26：动另一个角色的窗口。默认不开放（AGENTS.md「默认仅允许 AI 控制自己的窗口」）：用户在「能力」页单独勾上
    Level("L8", "拉拽对方", "有另一个角色同住时，拉着她的窗口挪一段（一次多远、多久一次有上限）", ("drag_other_window",)),
)
LEVEL_KEYS = tuple(level.key for level in LEVELS)
#: 后来才加进某一级的能力（1.27.0 起记下），和加进来的版本。保存的文件里没见过它们、而同一级别的都开放了，
#: 读的时候就一起开放（她本来就有这一级）；见过以后用户收回了就不再自动开放。
ADDED_LATER: dict[str, str] = {
    "talk_to": "1.27.0",
    "bump_window": "1.28.0",
    "squeeze_window": "1.28.0",
    "stick_to_window": "1.28.0",
    "unstick_window": "1.28.0",
    "companion_window": "1.35.0",
}
ALL_CAPABILITIES: tuple[str, ...] = tuple(name for level in LEVELS for name in level.capabilities)

#: 给人看（也给角色看）的能力名称
CAPABILITY_NAMES: dict[str, str] = {
    "type_text": "逐字打字",
    "append_text": "一下子写出一段字",
    "talk_to": "对同住的另一个角色说话",
    "wait": "等待",
    "set_font_size": "改字号",
    "set_text_color": "改文字颜色",
    "clear_text": "清空窗口里的字",
    "shout": "用很大的字喊一句",
    "resize_window": "调整窗口大小",
    "move_window": "移动窗口",
    "set_opacity": "改窗口透明度",
    "minimize": "最小化窗口",
    "restore": "从最小化恢复",
    "show_window": "显示窗口",
    "hide_window": "隐藏窗口",
    "wiggle": "抖一下、跳一下",
    "pop_out": "弹出来挡住屏幕",
    "pop_back": "从弹出来的样子回去",
    "pin_window": "自己把窗口置顶",
    "sway_to_music": "跟着歌晃",
    "stop_swaying": "不跟着歌晃了",
    "look_up_song": "看在放的歌的歌词和热评",
    "note_song": "记下对歌的看法",
    "control_music": "用户叫她时切歌、暂停",
    "bump_window": "撞另一个角色的窗口",
    "squeeze_window": "挤另一个角色的窗口",
    "stick_to_window": "把窗口贴到另一个角色的窗口上",
    "unstick_window": "和另一个角色的窗口分开",
    "drag_other_window": "拉拽另一个角色的窗口",
    "companion_window": "叫来和送走同住者（仅主角色）",
    "observe_body": "观察自己的窗口",
    "get_time": "看时间",
    "get_idle_state": "知道电脑前有没有人",
    "remember": "主动记住",
    "recall": "回想",
    "finish_task": "了结待办",
    SCHEDULE_WAKE: "安排下次醒来的时间",
    FEEL_EMOTION: "感受自己的情绪",
    "go_to_sleep": "自己去睡觉",
    "offer_choices": "给选项让用户点",
    "draw_picture": "画小图",
    "want": "向用户要东西",
    "withdraw_choices": "收回选项",
    "web_search": "上网搜索",
    "web_read": "读网页",
    "add_learning_goal": "记下想了解的事",
    "start_learning": "自己去学",
    "drop_learning_goal": "不学某件事了",
    "list_files": "看工作区里有什么文件",
    "read_file": "读工作区里的文件",
    "set_alarm": "设闹钟",
    "cancel_alarm": "取消闹钟",
    "open_url": "用默认浏览器打开网页",
    "lock_screen": "锁屏",
}


def level_of(capability: str) -> str | None:
    for level in LEVELS:
        if capability in level.capabilities:
            return level.key
    return None


def capabilities_up_to(level_key: str) -> tuple[str, ...]:
    """某一级（含）以下的全部能力。"""
    if level_key not in LEVEL_KEYS:
        raise ValueError(f"没有这个能力等级：{level_key}（可以用 {'、'.join(LEVEL_KEYS)}）")
    names: list[str] = []
    for level in LEVELS:
        names += level.capabilities
        if level.key == level_key:
            break
    return tuple(names)


def describe_level(granted: Iterable[str]) -> str:
    """开放的能力正好是某一级时返回那一级（例如「L2」），否则返回「自定义」。"""
    granted = set(granted)
    for level in LEVELS:
        if granted == set(capabilities_up_to(level.key)):
            return level.key
    return "自定义"


class CapabilityManager(QObject):
    #: 开放的能力变了：(新开放的, 收回的)，都是按 ALL_CAPABILITIES 的顺序排好的元组
    changed = Signal(object, object)

    def __init__(
        self,
        data_dir: Path | str | None,
        *,
        initial_level: str = "L4",
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        """data_dir 为 None 时不保存（测试用）。保存的文件不存在时，按 initial_level 开放。"""
        super().__init__(parent)
        self.path = Path(data_dir) / FILENAME if data_dir is not None else None
        self._clock = clock
        self._history: list[dict[str, Any]] = []
        saved = self._load()
        if saved is None:
            self._granted = set(capabilities_up_to(initial_level))
            log.info("能力：没有保存过，按初始等级 %s 开放", initial_level)
        else:
            self._granted = saved
        log.info("能力：现在开放 %d 项（%s）", len(self._granted), describe_level(self._granted))

    # ---- 查询 ----

    def is_granted(self, capability: str) -> bool:
        """这项能力有没有开放。程序不认识的名称一律算没有开放。"""
        return capability in self._granted

    @property
    def granted(self) -> tuple[str, ...]:
        return tuple(name for name in ALL_CAPABILITIES if name in self._granted)

    @property
    def level(self) -> str:
        return describe_level(self._granted)

    @property
    def history(self) -> list[dict[str, Any]]:
        return list(self._history)

    # ---- 用户的操作 ----

    def set_granted(self, capability: str, granted: bool) -> bool:
        """开放或收回一项能力。返回是否真的有变化。"""
        if capability not in ALL_CAPABILITIES:
            raise ValueError(f"没有这项能力：{capability}")
        target = set(self._granted)
        (target.add if granted else target.discard)(capability)
        return self._apply(target)

    def set_level(self, level_key: str) -> bool:
        """把开放的能力设为正好某一级（含以下各级）。返回是否真的有变化。"""
        return self._apply(set(capabilities_up_to(level_key)))

    def _apply(self, target: set[str]) -> bool:
        added = tuple(name for name in ALL_CAPABILITIES if name in target and name not in self._granted)
        removed = tuple(name for name in ALL_CAPABILITIES if name in self._granted and name not in target)
        if not added and not removed:
            return False
        self._granted = target
        self._history.append({"at": self._clock(), "granted": list(added), "revoked": list(removed)})
        self._history = self._history[-MAX_HISTORY:]
        self._save()
        log.info(
            "能力变化：开放 %s；收回 %s（现在 %s）",
            "、".join(added) or "无", "、".join(removed) or "无", describe_level(self._granted),
        )
        self.changed.emit(added, removed)
        return True

    # ---- 保存 ----

    def _load(self) -> set[str] | None:
        if self.path is None or not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            granted = data["granted"]
            if not isinstance(granted, list):
                raise ValueError("granted 不是列表")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # 读不出来就当作没有保存过，不能因此让程序起不来；原文件留着不动
            log.error("能力设置 %s 无法读取，这一次按初始等级：%s", self.path, exc)
            return None
        unknown = [name for name in granted if name not in ALL_CAPABILITIES]
        if unknown:
            log.warning("能力设置里有程序不认识的名称，已忽略：%s", "、".join(map(str, unknown)))
        history = data.get("history")
        if isinstance(history, list):
            self._history = [item for item in history if isinstance(item, dict)][-MAX_HISTORY:]
        result = {name for name in granted if name in ALL_CAPABILITIES}
        seen = data.get("seen")
        seen = set(seen) if isinstance(seen, list) else set(ALL_CAPABILITIES) - set(ADDED_LATER)
        for name in ADDED_LATER:
            if name in seen:
                continue
            level = next(level for level in LEVELS if name in level.capabilities)
            if all(other in result for other in level.capabilities if other != name and other not in ADDED_LATER):
                result.add(name)
                log.info("能力：%s 是后来加进 %s 的，%s 已经开放，一起开放", name, level.key, level.key)
        return result

    def _save(self) -> None:
        if self.path is None:
            return
        data = {"granted": list(self.granted), "seen": list(ALL_CAPABILITIES), "history": self._history}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + ".saving")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError as exc:
            log.error("保存能力设置失败（这一次运行仍然有效）：%s", exc)
