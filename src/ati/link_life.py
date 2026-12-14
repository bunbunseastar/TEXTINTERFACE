"""两端的状态仲裁。时间用 Unix 毫秒传输，本地定时器仍服从本地限制。"""
import math
import time

KEY = "link_life_v2"


def check_life(data):
    if not isinstance(data, dict) or set(data) != {"focus", "rest", "since", "until", "mood", "due", "quiet"}:
        raise ValueError("状态字段无效")
    for name in ("focus", "rest", "since", "until", "due"):
        if type(data[name]) is not int or not 0 <= data[name] < 4102444800000:
            raise ValueError("时间无效")
    if max(data["focus"], data["rest"], data["since"]) > time.time()*1000 + 300000:
        raise ValueError("设备时间相差过大")
    if not (0 <= data["until"] - data["since"] <= 86400000 and bool(data["since"]) == bool(data["until"])
            and type(data["quiet"]) is bool and isinstance(data["mood"], list) and len(data["mood"]) == 13
            and all(type(v) in (int, float) and -100 <= v <= 100 and math.isfinite(v) for v in data["mood"])):
        raise ValueError("无效情绪或睡眠")
    return data


class SharedLife:
    def __init__(self, link, emotion, sleep, scheduler):
        self.link, self.emotion, self.sleep, self.scheduler = link, emotion, sleep, scheduler
        self.reload()
        self.scheduler.link_gate = self.block
        self.sleep.transition = self.transition
        self.emotion.user_reset = self.take

    def reload(self):
        state = self.link.store.get_state(KEY) or {}
        self.focus = max(state.get("focus", 0), int((self.link.store.last_message_at() or 0)*1000))
        self.rest = state.get("rest", 0)
        self.remote_focus = 0
        self.following = self.quiet = False
        self.lease = 0
        self.startup = time.monotonic() + 12 if self.link.key else 0

    def _save(self):
        self.link.store.set_state(KEY, {"focus": self.focus, "rest": self.rest})

    def take(self, *_):
        if self.link.key:
            self.focus = max(int(time.time()*1000), self.remote_focus + 1, self.focus + 1)
            self.following = False
            self.startup = 0
            self._save()

    def transition(self, when, active):
        if self.link.key:
            self.rest = max(self.rest + 1, int(when*1000))
            if active:
                self.take()
            else:
                self._save()

    def block(self):
        if self.link.key and not self.link.pending:
            if time.monotonic() < self.startup:
                return "正在接续手机状态"
            if time.monotonic() < self.lease:
                if self.quiet:
                    return "手机已关闭自主活动或开启免打扰"
                if self.following:
                    return "正在手机上自主活动"
        return None

    def snapshot(self):
        state = self.emotion.current()
        schedule = self.scheduler.status()
        since = int((self.sleep.since or 0)*1000)
        return {"focus": self.focus, "rest": max(self.rest, since), "since": since,
                "until": int((self.sleep.until or 0)*1000),
                "mood": [state.mood, state.energy, state.boredom, *state.feelings],
                "due": int((schedule.next_wake_at or 0)*1000),
                "quiet": not schedule.enabled or schedule.dnd_until is not None}

    def receive(self, other):
        check_life(other)
        self.startup = 0
        self.lease = time.monotonic() + 16
        self.quiet = other["quiet"]
        self.remote_focus = other["focus"]
        self.following = other["focus"] > self.focus  # 同毫秒时统一由电脑负责
        if other["rest"] > max(self.rest, int((self.sleep.since or 0)*1000)):
            self.rest = other["rest"]
            self.sleep.follow(other["since"]/1000, other["until"]/1000)
            self._save()
        if self.following:
            self.emotion.follow(other["mood"])
            if other["due"] <= time.time()*1000 + 86400000:
                self.scheduler.follow_wake(other["due"]/1000)
