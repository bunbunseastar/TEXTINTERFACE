"""动作系统：角色的一切行为都必须经过这里。

- schemas：每种动作的参数和返回数据定义，动作指令与执行结果的格式；
- registry：动作注册表（只有注册过的动作才存在）；
- permissions：权限、数值上限和频率限制；
- executor：按顺序执行动作队列，支持取消，给出每条动作的结果；
- handlers：Phase 2 的 14 个动作。
"""

from ati.actions.executor import (
    ActionContext,
    ActionDenied,
    ActionError,
    ActionExecutor,
    ActionRejected,
    Completion,
)
from ati.actions.handlers import ACTION_NAMES, build_default_registry, build_observation
from ati.actions.permissions import PermissionManager
from ati.actions.registry import ActionRegistry, ActionSpec
from ati.actions.schemas import (
    ActionData,
    ActionFormatError,
    ActionParams,
    ActionRequest,
    ActionResult,
    parse_action_payload,
)

__all__ = [
    "ACTION_NAMES",
    "ActionContext",
    "ActionData",
    "ActionDenied",
    "ActionError",
    "ActionExecutor",
    "ActionFormatError",
    "ActionParams",
    "ActionRegistry",
    "ActionRejected",
    "ActionRequest",
    "ActionResult",
    "ActionSpec",
    "Completion",
    "PermissionManager",
    "build_default_registry",
    "build_observation",
    "parse_action_payload",
]
