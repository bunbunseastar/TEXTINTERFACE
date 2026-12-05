"""互动动作：给用户几个选项让她点、画一张小像素画、收回还开着的选项。

这些动作只在身体上放东西，不会替角色说话：要说的话她自己用打字动作先说。
用户点了之后，程序把「点了哪一项」当作一条用户消息交给她（见 ati.core.agent），
她再决定怎么回应。
"""
from __future__ import annotations

from ati.actions.executor import ActionContext, ActionRejected, Completion
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import (
    CODE_INVALID_PARAMS,
    CODE_OUT_OF_RANGE,
    ChoicesData,
    DrawPictureParams,
    NoParams,
    OfferChoicesParams,
    PictureData,
    WithdrawData,
)
from ati.body.base import InteractionSurface
from ati.body.picture import PictureError, normalize_rows, picture_size

OFFER_CHOICES = "offer_choices"
DRAW_PICTURE = "draw_picture"
WITHDRAW_CHOICES = "withdraw_choices"
INTERACTION_ACTIONS = (OFFER_CHOICES, DRAW_PICTURE, WITHDRAW_CHOICES)

CODE_UNSUPPORTED = "unsupported"

OFFER_DESCRIPTION = (
    "接着窗口里已经显示的字，另起一行放几个选项，每项显示成一个可以点的 [ 选项 ]，等用户点一个。"
    "用户点了以后，你会收到一条用户消息，写明她点了哪一项；她也可能不点、直接打字。"
    "同一时间只开着一组：再放新的选项或可以点的图时，还开着的那组自动收回。"
    "选项不会替你说话，想先说的话用打字动作先说。"
)
DRAW_DESCRIPTION = (
    "在窗口里另起一行画一张小像素画。rows 是从上到下的每一行，一个字符一格："
    "1–9 表示用 colors 里的第几种颜色涂这一格，「.」表示空着；各行不一样长时，短的在右边补空格子。"
    "colors 是颜色列表（#rrggbb），第一种对应 1。"
    "clickable 为 true 时用户可以点这张图，算一个互动（和选项一样：点了你会收到一条用户消息；"
    "同一时间只开着一个）。label 写这张图画的是什么，鼠标停在图上时显示。"
)
WITHDRAW_DESCRIPTION = "收回还开着的选项或可以点的图：它们变成灰色，不能再点。"


def _surface(ctx: ActionContext) -> InteractionSurface:
    surface = ctx.body.interaction
    if surface is None:
        raise ActionRejected(CODE_UNSUPPORTED, "现在这个身体放不了可以点的东西")
    return surface


def offer_choices(params: OfferChoicesParams, ctx: ActionContext, completion: Completion) -> None:
    limits = ctx.permissions.limits
    if len(params.options) > limits.max_choice_options:
        raise ActionRejected(
            CODE_OUT_OF_RANGE, f"选项太多：{len(params.options)} 项，最多 {limits.max_choice_options} 项"
        )
    too_long = [option for option in params.options if len(option) > limits.max_choice_length]
    if too_long:
        raise ActionRejected(
            CODE_OUT_OF_RANGE, f"选项「{too_long[0]}」太长：每项最多 {limits.max_choice_length} 个字"
        )
    choice_id, replaced = _surface(ctx).offer_choices(list(params.options))
    completion.succeed(ChoicesData(choice_id=choice_id, options=list(params.options), withdrew_previous=replaced))


def draw_picture(params: DrawPictureParams, ctx: ActionContext, completion: Completion) -> None:
    limits = ctx.permissions.limits
    try:
        rows = normalize_rows(params.rows, len(params.colors))
    except PictureError as exc:
        raise ActionRejected(CODE_INVALID_PARAMS, str(exc)) from exc
    width, height = picture_size(rows)
    if width > limits.max_picture_size or height > limits.max_picture_size:
        raise ActionRejected(
            CODE_OUT_OF_RANGE,
            f"图太大：{width}×{height} 格，最大 {limits.max_picture_size}×{limits.max_picture_size} 格",
        )
    surface = _surface(ctx)
    picture_id, replaced, clickable = surface.show_picture(
        rows, tuple(color.lower() for color in params.colors), clickable=params.clickable, label=params.label or ""
    )
    completion.succeed(
        PictureData(picture_id=picture_id, width=width, height=height, clickable=clickable, withdrew_previous=replaced)
    )


def withdraw_choices(params: NoParams, ctx: ActionContext, completion: Completion) -> None:
    completion.succeed(WithdrawData(withdrawn=_surface(ctx).withdraw()))


def register_interaction_actions(registry: ActionRegistry) -> None:
    registry.register(ActionSpec(OFFER_CHOICES, OFFER_DESCRIPTION, OfferChoicesParams, ChoicesData, offer_choices))
    registry.register(ActionSpec(DRAW_PICTURE, DRAW_DESCRIPTION, DrawPictureParams, PictureData, draw_picture))
    registry.register(ActionSpec(WITHDRAW_CHOICES, WITHDRAW_DESCRIPTION, NoParams, WithdrawData, withdraw_choices))
