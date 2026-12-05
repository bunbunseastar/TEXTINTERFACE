"""动作注册表。

角色能做的事情只有注册在这里的动作。执行器只按名称在注册表中查找，
没有「执行一段代码」「调用任意函数」这样的入口。
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from ati.actions.schemas import ActionData, ActionParams

_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

#: 动作的执行函数：handler(params, context, completion)。见 executor.py。
Handler = Callable[[Any, Any, Any], None]


@dataclass(frozen=True)
class ActionSpec:
    """一种动作的完整定义。"""

    name: str
    #: 给人和模型看的一句话说明
    description: str
    params_model: type[ActionParams]
    result_model: type[ActionData]
    handler: Handler

    def describe(self) -> dict[str, Any]:
        """这种动作的说明：名称、用途、参数和返回数据的 JSON Schema。"""
        return {
            "name": self.name,
            "description": self.description,
            "params": self.params_model.model_json_schema(),
            "result": self.result_model.model_json_schema(),
        }


class ActionRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, ActionSpec] = {}

    def register(self, spec: ActionSpec) -> None:
        if not _NAME_PATTERN.match(spec.name):
            raise ValueError(f"动作名称不合法：{spec.name!r}（只能使用小写字母、数字和下划线）")
        if spec.name in self._specs:
            raise ValueError(f"动作 {spec.name!r} 已经注册过了")
        if not (isinstance(spec.params_model, type) and issubclass(spec.params_model, ActionParams)):
            raise TypeError(f"动作 {spec.name!r} 的参数定义必须继承 ActionParams")
        if not (isinstance(spec.result_model, type) and issubclass(spec.result_model, ActionData)):
            raise TypeError(f"动作 {spec.name!r} 的返回数据定义必须继承 ActionData")
        if not callable(spec.handler):
            raise TypeError(f"动作 {spec.name!r} 的执行函数不可调用")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ActionSpec | None:
        return self._specs.get(name)

    def names(self) -> list[str]:
        """已注册的动作名称，按注册顺序。"""
        return list(self._specs)

    def describe(self) -> list[dict[str, Any]]:
        return [spec.describe() for spec in self._specs.values()]

    def __contains__(self, name: object) -> bool:
        return name in self._specs

    def __iter__(self) -> Iterator[ActionSpec]:
        return iter(self._specs.values())

    def __len__(self) -> int:
        return len(self._specs)
