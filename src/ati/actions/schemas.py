"""动作的数据定义：每种动作的参数、返回结果，以及动作指令和执行结果的格式。

参数使用严格校验：
- 不认识的参数会被拒绝，而不是悄悄忽略；
- 类型不做猜测式转换：整数参数不接受 "360"、true 或 360.5，数字参数不接受文字；
- 这里的取值范围是「硬性边界」，超出即为非法参数。更细的限制（屏幕可用区域、
  用户在 config/permissions.toml 中设置的上限）由执行时处理，见 handlers.py。

本模块不依赖 Qt 窗口，只描述数据。
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from ati.body.base import BodyState, ScreenArea

# ---- 硬性边界 ----

#: 单段文字的字符数硬上限（用户可在 permissions.toml 中设置更小的值）
HARD_MAX_TEXT_LENGTH = 20_000
#: 打字速度范围（每秒字符数），与逐字输出引擎一致
MIN_SPEED = 1.0
MAX_SPEED = 2000.0
#: 窗口尺寸参数的硬性范围（像素）
HARD_MAX_WINDOW_SIZE = 10_000
#: 屏幕坐标参数的硬性范围（像素）
HARD_MAX_COORDINATE = 100_000
#: 字号参数的硬性范围（pt）
HARD_MAX_FONT_SIZE = 500
#: 单次等待的硬上限（秒）
HARD_MAX_WAIT_SECONDS = 3600.0
#: 一次提交的动作数硬上限
HARD_MAX_BATCH = 1000
#: 动作指令 JSON 文本的长度硬上限（字符）
HARD_MAX_PAYLOAD_CHARS = 1_000_000
#: 选项：一组最多几项、每项最多几个字（用户可在 permissions.toml 中设置更小的值）
HARD_MAX_CHOICES = 12
HARD_MAX_CHOICE_LENGTH = 40
#: 小像素画的边长上限（格）
HARD_MAX_PICTURE_SIZE = 64
#: 小像素画最多几种颜色（格子里用 1–9 表示）
HARD_MAX_PICTURE_COLORS = 9

HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]

_ALLOWED_CONTROL = {"\n", "\t"}


def _clean_text(value: str) -> str:
    """统一换行符，并拒绝除换行和制表符以外的控制字符。"""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    for ch in value:
        if ch not in _ALLOWED_CONTROL and (ord(ch) < 0x20 or ord(ch) == 0x7F):
            raise ValueError(f"文字中含有不允许的控制字符（U+{ord(ch):04X}）")
    return value


class ActionParams(BaseModel):
    """所有动作参数的基类。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ActionData(BaseModel):
    """所有动作返回数据的基类。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- 参数 ----


class NoParams(ActionParams):
    """不需要参数的动作。"""


class TypeTextParams(ActionParams):
    #: 要逐字输出的文字
    text: str = Field(min_length=1, max_length=HARD_MAX_TEXT_LENGTH)
    #: 速度（每秒字符数）。不填时使用配置中的默认速度。
    speed: float | None = Field(default=None, ge=MIN_SPEED, le=MAX_SPEED)

    _clean = field_validator("text")(_clean_text)


class AppendTextParams(ActionParams):
    #: 要整段追加的文字
    text: str = Field(min_length=1, max_length=HARD_MAX_TEXT_LENGTH)

    _clean = field_validator("text")(_clean_text)


class ResizeWindowParams(ActionParams):
    #: 内容区域的宽度和高度（像素）
    width: int = Field(ge=1, le=HARD_MAX_WINDOW_SIZE)
    height: int = Field(ge=1, le=HARD_MAX_WINDOW_SIZE)


class MoveWindowParams(ActionParams):
    #: 窗口（含标题栏）左上角在屏幕上的位置（像素）
    x: int = Field(ge=-HARD_MAX_COORDINATE, le=HARD_MAX_COORDINATE)
    y: int = Field(ge=-HARD_MAX_COORDINATE, le=HARD_MAX_COORDINATE)


class SetFontSizeParams(ActionParams):
    #: 字号（pt）
    size: int = Field(ge=1, le=HARD_MAX_FONT_SIZE)


class SetTextColorParams(ActionParams):
    #: 颜色，"#rrggbb"
    color: HexColor


class SetOpacityParams(ActionParams):
    #: 不透明度，0 到 1。过低的值会被提高到允许的最低值。
    opacity: float = Field(ge=0.0, le=1.0)


class WaitParams(ActionParams):
    #: 等待的秒数
    seconds: float = Field(ge=0.0, le=HARD_MAX_WAIT_SECONDS)


def _one_line(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("不能是空的")
    for ch in value:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            raise ValueError("只能是一行字，不能有换行或控制字符")
    return value


class OfferChoicesParams(ActionParams):
    #: 各个选项的文字，每项一行字
    options: list[Annotated[str, StringConstraints(min_length=1, max_length=HARD_MAX_CHOICE_LENGTH)]] = Field(
        min_length=1, max_length=HARD_MAX_CHOICES
    )

    @field_validator("options")
    @classmethod
    def _options_are_single_lines(cls, value: list[str]) -> list[str]:
        cleaned = [_one_line(option) for option in value]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("选项不能重复")
        return cleaned


class DrawPictureParams(ActionParams):
    #: 从上到下每一行的格子：1–9 是 colors 里的第几种颜色，「.」是空着
    rows: list[Annotated[str, StringConstraints(max_length=HARD_MAX_PICTURE_SIZE)]] = Field(
        min_length=1, max_length=HARD_MAX_PICTURE_SIZE
    )
    #: 用到的颜色，"#rrggbb"，第一种对应格子里的 1
    colors: list[HexColor] = Field(min_length=1, max_length=HARD_MAX_PICTURE_COLORS)
    #: 用户能不能点这张图
    clickable: bool = False
    #: 画的是什么（鼠标停在图上时显示）
    label: str | None = Field(default=None, max_length=HARD_MAX_CHOICE_LENGTH)

    @field_validator("label")
    @classmethod
    def _label_is_single_line(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else _one_line(value)


# ---- 返回数据 ----


class NoData(ActionData):
    """没有额外返回数据的动作。"""


class TextOutputData(ActionData):
    #: 实际输出的字符数
    characters: int
    #: 实际使用的速度（每秒字符数）；没有指定速度、使用默认速度时为 None
    speed: float | None = None
    #: 角色要求的速度超过上限、被调整了
    clamped: bool = False


class ResizeData(ActionData):
    #: 实际生效的尺寸
    width: int
    height: int
    requested_width: int
    requested_height: int
    #: 请求的值是否因为超出允许范围而被调整
    clamped: bool


class MoveData(ActionData):
    #: 实际生效的位置
    x: int
    y: int
    requested_x: int
    requested_y: int
    clamped: bool


class FontSizeData(ActionData):
    size: int
    requested_size: int
    clamped: bool


class TextColorData(ActionData):
    color: str


class OpacityData(ActionData):
    opacity: float
    requested_opacity: float
    clamped: bool


class WindowVisibilityData(ActionData):
    visible: bool
    minimized: bool
    #: 这次动作是否真的改变了窗口状态
    changed: bool


class ChoicesData(ActionData):
    #: 这组选项的编号
    choice_id: int
    options: list[str]
    #: 因为放了这组新的，收回了几个还开着的（0 或 1）
    withdrew_previous: int


class PictureData(ActionData):
    picture_id: int
    #: 宽、高（格）
    width: int
    height: int
    clickable: bool
    withdrew_previous: int


class WithdrawData(ActionData):
    #: 收回了几个（0 表示本来就没有开着的）
    withdrawn: int


class WaitData(ActionData):
    seconds: float


class BodyLimits(ActionData):
    """当前实际生效的范围，供角色了解自己能做到什么程度。"""

    min_width: int
    min_height: int
    max_width: int
    max_height: int
    min_font_size: int
    max_font_size: int
    min_opacity: float
    max_wait_seconds: float
    max_text_length: int
    #: type_text 指定速度时的上限（每秒字符数）
    max_typing_speed: float


class ObserveBodyData(ActionData):
    body: BodyState
    #: 窗口所在屏幕上可以放置窗口的区域（已经留出边缘距离，窗口在这个范围内不会被调整）
    screen: ScreenArea
    limits: BodyLimits


# ---- 动作指令与执行结果 ----


class ActionRequest(BaseModel):
    """一条动作指令。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    action: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


Status = Literal["ok", "invalid", "denied", "cancelled", "error"]

# 结果代码（code）。status 说明大类，code 说明具体原因。
CODE_OK = "ok"
CODE_INVALID_FORMAT = "invalid_format"  # 指令本身的格式不对
CODE_UNKNOWN_ACTION = "unknown_action"  # 没有注册的动作
CODE_INVALID_PARAMS = "invalid_params"  # 参数不合法
CODE_OUT_OF_RANGE = "out_of_range"  # 参数超出用户设置的上限
CODE_PERMISSION_DENIED = "permission_denied"  # 这个动作被禁用
CODE_NOT_GRANTED = "not_granted"  # 用户允许这个动作，但这项能力现在没有开放给角色
CODE_RATE_LIMITED = "rate_limited"  # 动作太频繁
CODE_QUEUE_FULL = "queue_full"  # 排队的动作太多
CODE_PAUSED = "paused"  # 用户暂停期间不接受动作
CODE_SHUTTING_DOWN = "shutting_down"  # 程序正在退出
CODE_USER_CLOSED_WINDOW = "user_closed_window"  # 用户亲手关了窗口，不得擅自重新显示
CODE_USER_REOPENED = "user_reopened_window"  # 她藏起来的窗口被用户连着重新打开，过一阵才能再藏（1.15.0）
CODE_NO_WAY_BACK = "no_way_back"  # 隐藏后用户将无法找回窗口
CODE_CANCELLED_BY_PAUSE = "cancelled_by_pause"
CODE_CANCELLED_BY_USER = "cancelled_by_user"
CODE_CANCELLED_BY_SHUTDOWN = "cancelled_by_shutdown"
CODE_CANCELLED_BY_NEW_EVENT = "cancelled_by_new_event"  # 等待期间来了新的事件（例如用户发来消息）
CODE_HANDLER_ERROR = "handler_error"  # 执行过程中程序出错


class ActionResult(BaseModel):
    """一条动作的执行结果。每条提交的动作都恰好对应一个结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: 这条动作所属的提交批次，以及它在批次中的位置（从 0 开始）
    batch_id: int
    index: int
    action: str
    status: Status
    code: str
    #: 给人看的说明
    message: str = ""
    #: 动作返回的数据。没有成功执行时为 None。
    data: dict[str, Any] | None = None
    duration_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.status == "ok"


# ---- 解析与错误说明 ----


class ActionFormatError(ValueError):
    """动作指令整体无法解析（不是合法的 JSON，或者最外层结构不对）。"""


def parse_action_payload(payload: Any) -> list[Any]:
    """把一份动作指令整理成「动作列表」。

    接受三种写法：单个动作对象、动作数组、``{"actions": [...]}``。
    可以传入 JSON 文本，也可以传入已经解析好的对象。

    这里只检查最外层结构。列表中每一项是否合法由执行器逐条校验，
    这样一条写错的动作不会让同一批里其他动作都得不到结果。
    """
    if isinstance(payload, (str, bytes, bytearray)):
        if len(payload) > HARD_MAX_PAYLOAD_CHARS:
            raise ActionFormatError(f"指令太长（超过 {HARD_MAX_PAYLOAD_CHARS} 个字符）")
        if isinstance(payload, str) and not payload.strip():
            raise ActionFormatError("没有输入任何内容")
        try:
            payload = json.loads(payload)
        except RecursionError as exc:
            raise ActionFormatError("JSON 嵌套层数太多") from exc
        except ValueError as exc:
            raise ActionFormatError(f"不是合法的 JSON：{exc}") from exc

    if isinstance(payload, dict):
        if "actions" in payload and "action" not in payload:
            extra = sorted(str(key) for key in payload if key != "actions")
            if extra:
                raise ActionFormatError(f"最外层有不认识的键：{', '.join(extra)}")
            items = payload["actions"]
            if not isinstance(items, list):
                raise ActionFormatError('"actions" 必须是数组')
        else:
            items = [payload]
    elif isinstance(payload, list):
        items = payload
    else:
        raise ActionFormatError("最外层必须是一个动作对象或者动作数组")

    if len(items) > HARD_MAX_BATCH:
        raise ActionFormatError(f"一次最多提交 {HARD_MAX_BATCH} 条动作")
    return list(items)


def _describe_error(error: dict[str, Any]) -> str:
    kind = error.get("type", "")
    ctx = error.get("ctx") or {}
    match kind:
        case "missing":
            return "缺少这个必填参数"
        case "extra_forbidden":
            return "不认识的参数"
        case "int_type" | "int_from_float" | "int_parsing":
            return "必须是整数"
        case "float_type" | "float_parsing":
            return "必须是数字"
        case "string_type":
            return "必须是文字"
        case "dict_type" | "model_type" | "model_attributes_type":
            return "必须是对象，例如 {\"action\": \"observe_body\"}"
        case "bool_type":
            return "必须是 true 或 false"
        case "greater_than_equal":
            return f"不能小于 {ctx.get('ge')}"
        case "less_than_equal":
            return f"不能大于 {ctx.get('le')}"
        case "greater_than":
            return f"必须大于 {ctx.get('gt')}"
        case "less_than":
            return f"必须小于 {ctx.get('lt')}"
        case "string_too_short":
            return "不能为空"
        case "string_too_long":
            return f"太长（最多 {ctx.get('max_length')} 个字符）"
        case "string_pattern_mismatch":
            return '格式不对（颜色应写成 "#rrggbb"）'
        case "finite_number":
            return "必须是有限的数字"
        case "value_error":
            original = ctx.get("error")
            return str(original) if original is not None else str(error.get("msg", ""))
    return str(error.get("msg", "不合法"))


def describe_validation_error(exc: ValidationError) -> str:
    """把 Pydantic 的校验错误整理成一句中文说明。"""
    parts = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        text = _describe_error(error)
        parts.append(f"{location}：{text}" if location else text)
    return "；".join(parts)
