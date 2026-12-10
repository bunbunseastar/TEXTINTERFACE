"""身体接口（Body Interface）。

角色通过「身体」与外界交互。文字窗口是第一种身体；以后可以增加可视化小人、
其他设备上的窗口等，而不需要改动人格、记忆和模型部分。

上层（动作执行器、Phase 3 的 Agent）只依赖这里定义的接口，不直接接触任何 Qt 窗口对象。

这里的方法只负责「照做」，不做权限判断，也不限制数值范围。权限和范围限制由
动作系统（ati.actions）负责，角色的所有行为都必须经过动作系统。

线程约定：这些接口的方法必须在 GUI 主线程中调用。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict
from PySide6.QtCore import QObject, Signal


class ScreenArea(BaseModel):
    """屏幕上可以放置窗口的区域（不含任务栏）。"""

    model_config = ConfigDict(frozen=True)

    x: int
    y: int
    width: int
    height: int


class WindowState(BaseModel):
    """窗口当前的真实状态。

    x、y 是整个窗口（含标题栏）左上角在屏幕上的位置；width、height 是内容区域的大小。
    """

    model_config = ConfigDict(frozen=True)

    x: int
    y: int
    width: int
    height: int
    #: 含标题栏和边框的整体大小
    frame_width: int
    frame_height: int
    visible: bool
    minimized: bool
    maximized: bool
    always_on_top: bool
    opacity: float
    #: 用户主动关闭（隐藏）了窗口。此时程序不得擅自把窗口重新显示出来。
    hidden_by_user: bool


class BodyState(BaseModel):
    """身体当前的真实状态。"""

    model_config = ConfigDict(frozen=True)

    body_type: str
    window: WindowState
    paused: bool
    #: 是否正在输出文字
    typing: bool
    #: 尚未输出完的文字段数（包括正在输出的那一段）
    pending_outputs: int
    #: 角色之后输出的文字将使用的字号（pt）和颜色
    font_size: int
    text_color: str


class BodySignals(QObject):
    """身体向外发出的通知。"""

    #: 用户发送了一条消息
    user_message = Signal(str)
    #: 暂停状态改变
    paused_changed = Signal(bool)
    #: 一段文字输出完成（参数为 type_text / append_text 返回的编号）
    output_finished = Signal(int)
    #: 一段文字在输出完成前被取消
    output_cancelled = Signal(int)
    #: 用户亲自操作了窗口：(种类, 说明)。种类是 "window_resized" / "window_moved" / "window_shaken" /
    #: "window_clicked" / "window_minimized" /
    #: "window_restored" / "window_pinned"（用户在菜单或托盘里改了置顶）；说明是若干句程序写的事实（tuple[str, ...]）。
    #: 程序和角色通过 WindowController 做的改变不算。
    window_event = Signal(str, object)
    #: 用户点了角色给的选项或可以点的图：(互动编号, 第几个选项，从 0 开始；图总是 0)
    choice_clicked = Signal(int, int)
    #: 用户正在输入框里打字（输入框的内容变了，而且不是空的）。只说明「还在打」，不带内容
    user_typing = Signal()


class WindowController(ABC):
    """对窗口本身的控制。"""

    @abstractmethod
    def show(self) -> None:
        """用户要求显示窗口：显示、从最小化恢复并带到前台。"""

    @abstractmethod
    def show_passive(self) -> None:
        """显示窗口，但不抢占键盘焦点，也不改变最小化状态。"""

    @abstractmethod
    def hide(self) -> None:
        """隐藏窗口（程序继续运行）。"""

    @abstractmethod
    def minimize(self) -> None:
        """最小化窗口。"""

    @abstractmethod
    def restore(self) -> None:
        """用户要求从最小化恢复：恢复并带到前台。"""

    @abstractmethod
    def restore_passive(self) -> None:
        """从最小化恢复，但不抢占键盘焦点。

        恢复可能要稍等片刻才反映在 state() 中（由系统完成）。
        """

    @abstractmethod
    def set_always_on_top(self, enabled: bool) -> None:
        """开关窗口置顶。"""

    def last_user_pin(self) -> tuple[bool, float] | None:
        """用户最近一次亲手改置顶：(置顶没有, time.monotonic())；没改过时为 None。"""
        return None

    def pin_reversals(self) -> list[float]:
        """用户连着把她改的置顶改回去的时间（time.monotonic()），1.12.6。"""
        return []

    def hide_reversals(self) -> list[float]:
        """用户把她自己藏起来的窗口重新打开的时间（time.time()），1.15.0。"""
        return []

    def set_always_on_top_by_her(self, enabled: bool) -> None:
        """她自己改置顶（pin_window）：和 set_always_on_top 一样，另外记下是她改的。"""
        self.set_always_on_top(enabled)

    def bring_to_front(self) -> None:
        """把窗口放到其他窗口前面，但不抢键盘焦点（弹出来挡屏幕时用）。默认什么都不做。"""

    @abstractmethod
    def resize(self, width: int, height: int) -> None:
        """把内容区域调整为指定大小。"""

    @abstractmethod
    def move(self, x: int, y: int) -> None:
        """把窗口（含标题栏）的左上角移动到屏幕上的指定位置。"""

    def animate_geometry(
        self, x: int, y: int, width: int, height: int, on_finished: Callable[[], None]
    ) -> Callable[[], None]:
        """平滑地把窗口移动到 (x, y)、内容区域调整为 width×height，完成后调用 on_finished。

        返回一个函数，调用它会停止动画（窗口停在当时的位置，不再调用 on_finished）。
        默认实现没有动画：直接到位。
        """
        state = self.state()
        if (width, height) != (state.width, state.height):
            self.resize(width, height)
        if (x, y) != (state.x, state.y):
            self.move(x, y)
        on_finished()
        return lambda: None

    @abstractmethod
    def set_opacity(self, opacity: float) -> None:
        """设置窗口不透明度，1.0 为完全不透明。"""

    @abstractmethod
    def minimum_size(self) -> tuple[int, int]:
        """内容区域允许的最小宽度和高度。"""

    @abstractmethod
    def work_area(self, x: int | None = None, y: int | None = None) -> ScreenArea:
        """可放置窗口的屏幕区域。

        给出 x、y 时返回包含该点的屏幕；否则返回窗口当前所在的屏幕。
        """

    @abstractmethod
    def state(self) -> WindowState:
        """读取窗口当前的真实状态。"""

    def user_is_moving(self) -> bool:
        """用户正按着窗口拖（或者调大小）、还没停下（P26：这时另一个角色碰不了它）。默认没有。"""
        return False


#: 互动的种类
CHOICES = "choices"
PICTURE = "picture"


@dataclass(frozen=True)
class Interaction:
    """角色放在身体上、等用户来点的东西：一组选项，或者一张可以点的图。"""

    id: int
    kind: str
    #: 选项的文字；图只有一项（label，没有时是空字符串）
    options: tuple[str, ...]
    #: 图上画的是什么（角色自己写的说明，可以没有）
    label: str = ""


class InteractionSurface(ABC):
    """身体上可以放「给用户点的东西」的地方。不是每种身体都有（Body.interaction 为 None）。

    同一时间最多开着一个互动：放新的选项或新的可以点的图时，还开着的那个自动收回。
    用户点了之后，那个互动就结束了。
    """

    @abstractmethod
    def offer_choices(self, options: list[str]) -> tuple[int, int]:
        """接着已经显示的文字放一组选项。返回 (互动编号, 因此收回了几个还开着的互动)。"""

    @abstractmethod
    def show_picture(
        self, rows: tuple[str, ...], colors: tuple[str, ...], *, clickable: bool, label: str = ""
    ) -> tuple[int, int, bool]:
        """显示一张像素画（rows 已经检查、补齐）。返回 (编号, 收回了几个, 是否可以点)。"""

    @abstractmethod
    def withdraw(self) -> int:
        """收回还开着的互动（显示为灰色、不能再点）。返回收回了几个。"""

    @abstractmethod
    def resolve(self, interaction_id: int, index: int) -> Interaction | None:
        """用户点了：把这个互动标成「已经选了」并结束它。

        这个互动已经不开着（收回了、被新的取代了、被清掉了）或者序号不对时返回 None。
        """

    @property
    @abstractmethod
    def current(self) -> Interaction | None:
        """现在还开着、等用户点的互动。"""


class Body(ABC):
    """角色身体的统一接口。"""

    #: 身体类型名
    body_type: str = ""

    signals: BodySignals

    @property
    @abstractmethod
    def window_controller(self) -> WindowController:
        """窗口控制接口。"""

    def describe_feel(self) -> str:
        """「你身上的感觉」（P18）：被按、被拖、被晃之后留下的感觉。没有体感的身体是空的。"""
        return ""

    @property
    def interaction(self) -> InteractionSurface | None:
        """放选项、可以点的图的地方。这种身体做不到时为 None。"""
        return None

    @abstractmethod
    def type_text(self, text: str, chars_per_second: float | None = None) -> int:
        """逐字输出一段文字。立即返回这段输出的编号，不等待输出完成。

        「输出完成」的通知一定在本方法返回之后才发出。append_text 同理。
        """

    @abstractmethod
    def append_text(self, text: str) -> int:
        """把一段文字整段输出（排在尚未输出完的文字之后）。返回这段输出的编号。"""

    @abstractmethod
    def cancel_output(self, output_id: int | None = None) -> list[int]:
        """取消尚未输出完的文字，返回被取消的编号。已显示的文字保留。

        给出 output_id 时只取消那一段；否则取消全部。
        """

    @abstractmethod
    def clear_text(self) -> None:
        """清空显示区域。"""

    @abstractmethod
    def set_font_size(self, size: int) -> None:
        """设置角色之后输出的文字的字号（pt）。已经显示的文字不变。"""

    @abstractmethod
    def set_text_color(self, color: str) -> None:
        """设置角色之后输出的文字的颜色（"#rrggbb"）。已经显示的文字不变。"""

    def show_asleep(self, asleep: bool) -> None:
        """标出她睡着了（1.15.0）：让用户看得到为什么不回话。默认什么都不做。"""

    @abstractmethod
    def set_paused(self, paused: bool) -> None:
        """暂停或恢复角色的输出。暂停不影响用户输入。"""

    @property
    @abstractmethod
    def is_paused(self) -> bool:
        ...

    @abstractmethod
    def observe(self) -> BodyState:
        """读取身体当前的真实状态。"""
