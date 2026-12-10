"""开放、收回能力时告诉角色的事实：这项能力叫什么、怎么用、有什么限制。

只陈述工具本身（和动作协议里的说明一致），不告诉她应该怎么想、怎么做。
用法和限制都来自程序真实的设置（permissions.toml 的 [limits]、自主活动的间隔）。
"""
from __future__ import annotations

from collections.abc import Callable, Iterable

from ati.actions.permissions import PermissionManager
from ati.actions.registry import ActionRegistry
from ati.core.capabilities import CAPABILITY_NAMES, FEEL_EMOTION, SCHEDULE_WAKE
from ati.emotion.model import FEELING_NAMES
from ati.core.protocol import describe_actions
from ati.settings.manager import AutonomySection, LimitsSection, RestSection


def _number(value: float) -> str:
    return f"{value:g}"


def limits_of(name: str, limits: LimitsSection, rest: RestSection | None = None) -> str:
    """一项能力的数值限制（没有特别限制时为空字符串）。"""
    if name == "type_text":
        return (
            f"一段最多 {limits.max_text_length} 个字（超过会被拒绝）；"
            f"自己指定速度时最快每秒 {_number(limits.max_typing_speed)} 个字。"
        )
    if name == "append_text":
        return f"一段最多 {limits.max_text_length} 个字（超过会被拒绝）。"
    if name == "wait":
        return f"一次最多等 {_number(limits.max_wait_seconds)} 秒（超过会被拒绝）。"
    if name == "set_font_size":
        return f"字号范围 {limits.min_font_size}–{limits.max_font_size} pt，超出时按最近的值执行。"
    if name == "resize_window":
        return (
            f"内容区域最大 {limits.max_window_width}×{limits.max_window_height} 像素，"
            "也不会超出屏幕；超出时按能做到的最大值执行。"
        )
    if name == "move_window":
        return "窗口不会被移出屏幕可见区域；超出时停在边上。"
    if name == "set_opacity":
        return f"不透明度最低 {_number(limits.min_opacity)}（1 是完全不透明），超出时按最近的值执行。"
    if name == "show_window":
        if limits.allow_reappear_after_user_close:
            return "用户亲手关掉窗口之后，也可以重新显示。"
        return "用户亲手关掉窗口之后，不能自己重新显示，只有用户能把它打开。"
    if name == "hide_window":
        note = "只有系统托盘图标可用（用户找得回窗口）时才会执行。"
        if limits.hide_wait_after_user_minutes > 0:
            note += (
                f"你藏起来的窗口被用户连着打开 {limits.hide_times_before_wait} 次之后，"
                f"{limits.hide_wait_after_user_minutes} 分钟里不能再藏。"
            )
        return note
    if name == "offer_choices":
        return (
            f"一组最多 {limits.max_choice_options} 项，每项最多 {limits.max_choice_length} 个字（超过会被拒绝）；"
            "同一时间只开着一组，用户点了、你收回了、或者你放了新的，这组就结束。"
        )
    if name == "draw_picture":
        return f"最大 {limits.max_picture_size}×{limits.max_picture_size} 格，最多 9 种颜色（超过会被拒绝）。"
    if name == "pop_out":
        if limits.max_pop_outs_per_hour <= 0:
            return "用户现在设成不让你弹出来（用了会被拒绝）。"
        return (
            f"每小时最多 {limits.max_pop_outs_per_hour} 次；填了秒数的最多挡 {_number(limits.max_pop_out_seconds)} 秒，"
            f"不填就一直挡着等你用 pop_back 回去，最长 {_number(limits.max_pop_out_minutes)} 分钟；"
            "用户开着免打扰时不行。"
        )
    if name == "pin_window":
        if limits.max_pins_per_hour <= 0:
            return "用户现在设成不让你自己改置顶（用了会被拒绝）。"
        wait = limits.pin_wait_after_user_minutes
        rule = f"用户亲手改了置顶之后，过 {limits.pin_retry_after_user_seconds} 秒你可以改回去"
        if wait > 0:
            rule += f"；你改的被用户连着改回去 {limits.pin_times_before_wait} 次之后，{wait} 分钟里不能再改回去"
        return f"每小时最多改 {limits.max_pins_per_hour} 次；{rule}。"
    if name == "go_to_sleep":
        if rest is None:
            return ""
        return (
            f"一次最短睡 {_number(rest.min_minutes)} 分钟、最长 {_number(rest.max_hours)} 小时（超出的会改到这个范围里）；"
            f"睡着时用户要在{_number(rest.disturb_window_seconds / 60)}分钟里晃、点、按窗口 "
            f"{rest.disturbances_light}–{rest.disturbances_deep} 次才会把你弄醒（睡得越沉越多）；"
            "用户在托盘菜单里点「叫醒她」一定会醒。"
        )
    if name == "shout":
        return f"字最大 {limits.max_shout_font_size} pt。"
    if name == "sway_to_music":
        return (
            "只有用户在「设置」里打开了陪听歌、电脑上正在放歌（网易云音乐、QQ音乐、Spotify）时能用；"
            "幅度有上限；换歌、歌停了、用户拖窗口、暂停、免打扰、你睡着时会自己停。"
        )
    if name == "look_up_song":
        return "只有用户在「陪听歌」里打开了「查歌词和热评」时能用；只查正在放的这一首，一天有上限。"
    if name == "control_music":
        return "只在你回用户发来的话的那一轮能用，用户说一次话最多按几下；要用户打开「替你切歌、暂停」；现在只会切网易云音乐。"
    if name == "note_song":
        return "只能给正在放的这一首记；记在你的记忆里，以后放到这首会告诉你。"
    return ""


#: 开放这项能力之后，每次事件会多附上什么（被动知道的事）
PASSIVE_NOTES: dict[str, str] = {
    "observe_body": "之后每次事件都会附上「身体状态」：窗口现在的样子和可用范围。",
    "get_time": "之后每次事件都会附上「周围」：现在的日期、星期和时间。",
    "get_idle_state": "之后每次事件的「周围」里会写电脑前可能有没有人；电脑前有人回来时也会告诉你（不会很频繁）。",
}


def describe_unlocked(
    names: Iterable[str],
    *,
    registry: ActionRegistry,
    permissions: PermissionManager,
    autonomy: Callable[[], AutonomySection],
    has_emotion: bool = True,
    rest: Callable[[], RestSection] | None = None,
) -> list[str]:
    """新开放的能力，每项一句。permissions.toml 不允许的动作不算（她仍然用不了），不写进去。"""
    lines: list[str] = []
    for name in names:
        label = CAPABILITY_NAMES.get(name, name)
        if name == SCHEDULE_WAKE:
            settings = autonomy()
            lines.append(
                f"「{label}」：决定里可以附带 next_wake_seconds（数字，单位秒），表示希望多久之后再自主醒来。"
                f"程序会把它限制在 {settings.min_wake_seconds}–{settings.max_wake_seconds} 秒之间；"
                f"不写时按 {settings.default_wake_seconds} 秒。用户发来消息时随时会醒来，不受它影响。"
            )
            continue
        if name == FEEL_EMOTION:
            if not has_emotion:
                continue
            lines.append(
                f"「{label}」：之后每次事件都会附上「你现在的状态」：心情（−100 到 100）、精力（0 到 100）、无聊（0 到 100）"
                "和最近为什么变了。这些数由程序按发生的事和时间算出来，你不能直接改。"
                f"决定里可以附带 feeling 说你现在的心情（从{'、'.join(FEELING_NAMES)}里选，强度 1–3，加一句为什么），"
                "程序会把它算进去，但不会完全照搬。"
            )
            continue
        if not permissions.is_configured(name) or name not in registry:
            continue
        usage = describe_actions(registry, [name]).removeprefix("- ")
        parts = [f"「{label}」：{usage}"]
        limit = limits_of(name, permissions.limits, rest() if rest is not None else None)
        if limit:
            parts.append(f"限制：{limit}")
        if name in PASSIVE_NOTES:
            parts.append(PASSIVE_NOTES[name])
        lines.append(" ".join(parts))
    return lines


def describe_revoked(names: Iterable[str], *, permissions: PermissionManager, has_emotion: bool = True) -> list[str]:
    """收回的能力，每项一句。permissions.toml 本来就不允许的动作，收回前后都用不了，不写进去。"""
    lines: list[str] = []
    for name in names:
        label = CAPABILITY_NAMES.get(name, name)
        if name == SCHEDULE_WAKE:
            lines.append(f"「{label}」：之后决定里的 next_wake_seconds 不起作用，程序按默认间隔叫醒你。")
        elif name == FEEL_EMOTION:
            if has_emotion:
                lines.append(f"「{label}」：之后不再附上「你现在的状态」，决定里的 feeling 也不起作用。")
        elif permissions.is_configured(name):
            lines.append(f"「{label}」（{name}）：之后再用会被拒绝。")
    return lines
