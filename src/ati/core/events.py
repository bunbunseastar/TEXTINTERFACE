"""事件与事件总线。

角色的一切活动都从一个事件开始。事件只描述「发生了什么」，由程序根据实际情况写成，
不包含任何角色台词，也不替角色决定该做什么。

事件分两类：

- 会唤醒角色的事件：程序把它交给模型，由模型决定做什么、要不要保持沉默。
- 只记录的事件：动作执行完成、程序准备退出。它们不会触发新的模型请求
  （动作的执行结果会在下一次事件里一并告诉模型），这样不会出现「动作完成 → 调用模型 →
  又有动作完成 → 又调用模型」的循环。

用户消息不经过调度器，直接交给 Agent，并且优先于一切自主活动。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QObject, Signal

log = logging.getLogger("ati.events")

APP_STARTED = "app_started"
USER_MESSAGE = "user_message"
SCHEDULED_WAKE = "scheduled_wake"
ACTION_COMPLETED = "action_completed"
WINDOW_RESIZED = "window_resized"
WINDOW_MINIMIZED = "window_minimized"
WINDOW_RESTORED = "window_restored"
#: 用户把窗口拖到了别处（只是挪了个地方：不单独唤醒，下一次事件时一并告诉角色）
WINDOW_MOVED = "window_moved"
#: 用户拖着窗口来回晃
WINDOW_SHAKEN = "window_shaken"
#: 用户在窗口上连着点了好几下
WINDOW_CLICKED = "window_clicked"
#: 用户亲手改了窗口置顶（只记下，下一次事件时一并告诉角色）
WINDOW_PINNED = "window_pinned"
#: 用户按住窗口的某处好一会儿才松开（P18）
WINDOW_PRESSED = "window_pressed"
#: 用户拖着窗口走了好一会儿还没松手（P18，「拖到一半就感觉到」开着才有）
WINDOW_DRAGGING = "window_dragging"
#: 电脑前从「没有人」变成「有人」（只在开放了 get_idle_state 能力时产生）
USER_RETURNED = "user_returned"
#: 到了她记着的某件事的日子（P10，前瞻记忆）
TASK_DUE = "task_due"
#: 她在后台学完了一件事（P13，自主学习），或者没学成
LEARNING_FINISHED = "learning_finished"
#: 她想要的东西有了回音（P16）：用户放进了工作区，或者说不给；也包括「收到的」文件夹里多了别的文件
WISH_ANSWERED = "wish_answered"
#: 她定的闹钟响了，或者到的时候程序没开着、错过了（P17）
ALARM_RANG = "alarm_rang"
#: 用户的电脑在放歌、换了一首（P22 陪听歌，1.20.0，见 ati.music）。她睡着时不说，醒着能说时这首还在放才说
MUSIC_PLAYING = "music_playing"
#: 用户在给她看屏幕，又看了一眼（P23 屏幕分享，1.25.0，见 ati.screen）。她睡着、暂停、免打扰时不看
SCREEN_SEEN = "screen_seen"
#: 屏幕分享停了：用户点了「停」，或者到了时间、眼数、窗口关了（只记下，下一次事件时一并告诉她）
SCREEN_SHARE_ENDED = "screen_share_ended"
#: 她睡醒了（1.15.0，见 ati.emotion.slumber）：到时间自己醒、被用户弄醒、被闹钟叫醒
WOKE_UP = "woke_up"
#: 用户给角色开放了新的能力
CAPABILITY_UNLOCKED = "capability_unlocked"
#: 用户收回了角色的能力
CAPABILITY_REVOKED = "capability_revoked"
APP_SHUTDOWN = "app_shutdown"
#: 两个角色（P25）：同住的另一个角色用 talk_to 对她说话
HOUSEMATE_SPOKE = "housemate_spoke"
#: 两个角色（P25）：她旁听到的话（用户对另一个说的、另一个说的）
OVERHEARD = "overheard"
#: 两个角色（P26）：另一个角色碰了她的窗口（撞、挤、贴上、拉拽），或者躲开了她、和她分开了
HOUSEMATE_TOUCHED = "housemate_touched"
HOUSEMATE_INVITED = "housemate_invited"

#: 给模型看的事件说明
EVENT_DESCRIPTIONS: dict[str, str] = {
    APP_STARTED: "程序刚刚启动。",
    USER_MESSAGE: "用户在窗口里输入了文字并发送。",
    SCHEDULED_WAKE: "到了自主唤醒的时间。没有用户消息，这次醒来是因为时间到了。",
    ACTION_COMPLETED: "一批动作执行完毕。",
    WINDOW_RESIZED: "用户调整了窗口的大小。",
    WINDOW_MINIMIZED: "用户把窗口最小化了。",
    WINDOW_RESTORED: "用户把窗口重新显示出来了。",
    WINDOW_MOVED: "用户把窗口挪了个地方。",
    WINDOW_SHAKEN: "用户拖着窗口来回晃。",
    WINDOW_CLICKED: "用户在窗口上连着点了好几下。",
    WINDOW_PINNED: "用户改了窗口置顶。",
    WINDOW_PRESSED: "用户按住了窗口的某处好一会儿。",
    WINDOW_DRAGGING: "用户正拖着你的窗口走，还没松手。",
    USER_RETURNED: "电脑前好像有人回来了。",
    TASK_DUE: "到了你记着的某件事的日子。说不说、什么时候说、说什么，由你决定。",
    LEARNING_FINISHED: "你在后台的一次学习结束了。学到的东西已经记进长期记忆；要不要说、什么时候说，由你决定。",
    WISH_ANSWERED: "你想要的东西有了回音。",
    ALARM_RANG: "你定的闹钟到时间了。说不说、说什么，由你决定。",
    MUSIC_PLAYING: "用户的电脑在放歌（网易云音乐、QQ音乐或 Spotify 报给系统的歌名）。跟不跟着晃、说不说话，由你决定。",
    SCREEN_SEEN: "用户在给你看自己电脑屏幕上的一块，这是又看了一眼（看图模型写的描述）。说不说、说什么，由你决定。",
    SCREEN_SHARE_ENDED: "用户给你看的屏幕停了。",
    WOKE_UP: "你刚才睡着了，现在醒了。接着睡还是起来、说不说话，由你决定。",
    CAPABILITY_UNLOCKED: "用户给你开放了新的能力。",
    CAPABILITY_REVOKED: "用户收回了你的一些能力。",
    APP_SHUTDOWN: "程序准备退出。",
    HOUSEMATE_SPOKE: "和你住在一起的另一个角色对你说话了（她说的话在「你听到的」里）。回不回、怎么回，由你决定。",
    HOUSEMATE_INVITED: "你和同住者见面了。",
    OVERHEARD: "你在旁边听到了房间里的话（在「你听到的」里）。插不插话、说不说，由你决定。",
    HOUSEMATE_TOUCHED: "和你住在一起的另一个角色碰了你的窗口（撞、挤、贴上、拉拽），或者躲开了你、和你分开了。怎么回应由你决定。",
}

#: 由用户操作窗口引起的事件
WINDOW_EVENTS = frozenset({WINDOW_RESIZED, WINDOW_MINIMIZED, WINDOW_RESTORED, WINDOW_MOVED, WINDOW_SHAKEN, WINDOW_CLICKED, WINDOW_PINNED, WINDOW_PRESSED, WINDOW_DRAGGING})
#: 周围发生的、要告诉角色的事：等一会儿合并成一次唤醒；赶上用户消息时一并告诉她
#: （附加包登记的事件也会加进来，见下面的 register_observed，所以它是可以加东西的集合）
OBSERVED_EVENTS: set[str] = set(WINDOW_EVENTS) | {
    USER_RETURNED, CAPABILITY_UNLOCKED, CAPABILITY_REVOKED, TASK_DUE, LEARNING_FINISHED, WISH_ANSWERED, ALARM_RANG,
    WOKE_UP, MUSIC_PLAYING, SCREEN_SEEN, SCREEN_SHARE_ENDED, HOUSEMATE_SPOKE, HOUSEMATE_TOUCHED, HOUSEMATE_INVITED, OVERHEARD,
}
#: 其中只是记下来、等下一次事件一并告诉角色，不为它单独唤醒的
QUIET_OBSERVED_EVENTS = frozenset({CAPABILITY_REVOKED, WINDOW_MOVED, WINDOW_PINNED, SCREEN_SHARE_ENDED})
#: 一轮里最多告诉她最近几眼看到的屏幕（1.31.0：间隔可以很短，两次醒来之间会攒下很多眼）
MAX_LOOKS_PER_TURN = 3
#: 只记录、不唤醒角色的事件
RECORD_ONLY_EVENTS = frozenset({ACTION_COMPLETED, APP_SHUTDOWN})
#: 多个事件合并成一次唤醒时，用哪一个作为这次唤醒的类型（排在前面的优先）
WAKE_PRIORITY: list[str] = [
    APP_STARTED,
    WOKE_UP,
    HOUSEMATE_SPOKE,
    HOUSEMATE_TOUCHED,
    HOUSEMATE_INVITED,
    OVERHEARD,
    ALARM_RANG,
    TASK_DUE,
    LEARNING_FINISHED,
    WISH_ANSWERED,
    SCREEN_SEEN,
    MUSIC_PLAYING,
    CAPABILITY_UNLOCKED,
    WINDOW_RESTORED,
    WINDOW_MINIMIZED,
    WINDOW_SHAKEN,
    WINDOW_DRAGGING,
    WINDOW_CLICKED,
    WINDOW_PRESSED,
    WINDOW_RESIZED,
    USER_RETURNED,
    CAPABILITY_REVOKED,
    SCHEDULED_WAKE,
]


@dataclass(frozen=True)
class ExtraEvent:
    """附加包登记的、要她知道的一种事件（见 ati/addons.py）。"""

    type: str
    #: 给模型看的事件说明
    description: str
    #: 为它唤醒她时，「这次为什么醒」那一句
    reason: str
    #: 她睡着时发生的就算了，不留到醒来再说
    lost_when_asleep: bool = False


#: 附加包登记的事件：类型 -> ExtraEvent
EXTRA_EVENTS: dict[str, ExtraEvent] = {}


def register_observed(type: str, description: str, *, reason: str, lost_when_asleep: bool = False) -> None:
    """登记一种「周围发生的、要告诉角色的事」（附加包用）。和窗口事件一样：等一会儿合并成一次唤醒，
    赶上用户消息时一并告诉她；暂停、勿扰、睡着时不会为它调用模型。

    几个事件合成一次唤醒时，它排在「想要的东西有了回音」后面、「开放了新能力」前面。
    同一个类型登记第二次只是换说明；主程序自己的事件类型不能拿来登记。"""
    if type in EVENT_DESCRIPTIONS and type not in EXTRA_EVENTS:
        raise ValueError(f"事件类型 {type} 是主程序自己的，不能登记")
    EXTRA_EVENTS[type] = ExtraEvent(type, description, reason, lost_when_asleep)
    EVENT_DESCRIPTIONS[type] = description
    OBSERVED_EVENTS.add(type)
    if type not in WAKE_PRIORITY:
        WAKE_PRIORITY.insert(WAKE_PRIORITY.index(CAPABILITY_UNLOCKED), type)


@dataclass(frozen=True)
class Event:
    """一次事件。"""

    type: str
    #: 程序写的事实说明（每条一句）。不含用户的原话。
    details: tuple[str, ...] = ()
    #: 发生的时间（time.time()）
    at: float = field(default_factory=time.time)
    #: 她听到的话（P25：同住的角色说的、旁听到的用户的话），一条一句。给模型看、记进她的记忆，不进日志
    heard: tuple[str, ...] = ()
    #: 实际和她直接互动的角色，来自房间而非话语内容；旁听不算。
    peer_id: str | None = None

    @property
    def wakes(self) -> bool:
        return self.type not in RECORD_ONLY_EVENTS


def primary_type(events: list[Event] | tuple[Event, ...]) -> str:
    """几个事件合并成一次唤醒时，这次唤醒算作哪一种。"""
    types = {event.type for event in events}
    for candidate in WAKE_PRIORITY:
        if candidate in types:
            return candidate
    return events[0].type if events else SCHEDULED_WAKE


class EventBus(QObject):
    """事件总线：各个来源把事件发到这里，关心的部分（调度器、活动记录）自己订阅。

    只在 GUI 主线程中使用。
    """

    published = Signal(object)

    def publish(self, event: Event) -> None:
        log.debug("事件：%s %s", event.type, "；".join(event.details))
        self.published.emit(event)


def only_recent_looks(events: list[Event]) -> list[Event]:
    """屏幕看了很多眼时只留最近几眼（MAX_LOOKS_PER_TURN），并写明前面还看了几眼。别的事一件不少。"""
    looks = [index for index, event in enumerate(events) if event.type == SCREEN_SEEN]
    dropped = set(looks[:-MAX_LOOKS_PER_TURN])
    if not dropped:
        return events
    first = looks[len(dropped)]
    note = f"这之前还看了 {len(dropped)} 眼，太多了没有列出来，只给你最近的 {MAX_LOOKS_PER_TURN} 眼。"
    return [replace(event, details=(note, *event.details)) if index == first else event
            for index, event in enumerate(events) if index not in dropped]
