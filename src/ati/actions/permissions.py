"""权限管理：哪些动作允许执行、数值上限是多少、执行得是否太频繁。

规则来自用户维护的 config/permissions.toml。没有列出的动作一律禁止。
角色无法通过任何动作修改这里的规则；外部输入和记忆内容也只是数据，不会改变权限。

set_enabled 供用户界面（例如「动作测试」页的勾选框）在本次运行期间临时开关某个动作，
不会写回配置文件。

granted：能力管理（ati.core.capabilities）。一个动作要在这里允许、并且作为能力开放给了角色，才算可以使用。
"""
from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterable

from ati.settings.manager import LimitsSection, PermissionsConfig

#: 统计动作频率的时间窗口（秒）
RATE_WINDOW_SECONDS = 60.0


class PermissionManager:
    def __init__(
        self,
        config: PermissionsConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        granted: Callable[[str], bool] | None = None,
    ) -> None:
        self._enabled: dict[str, bool] = dict(config.actions)
        self._granted = granted
        self._limits = config.limits
        self._clock = clock
        self._recent: deque[float] = deque()

    @property
    def limits(self) -> LimitsSection:
        return self._limits

    # ---- 动作开关 ----

    def set_granted_check(self, granted: Callable[[str], bool] | None) -> None:
        """接上能力管理（None 表示不分能力，配置允许就能用）。"""
        self._granted = granted

    def is_configured(self, action: str) -> bool:
        """config/permissions.toml（以及「动作测试」页的临时开关）是否允许这个动作。"""
        return self._enabled.get(action, False) is True

    def is_granted(self, capability: str) -> bool:
        """这项能力是否开放给了角色。没有接上能力管理时一律算开放。"""
        return self._granted is None or self._granted(capability)

    def is_enabled(self, action: str) -> bool:
        """这个动作现在能不能用：配置允许，并且作为能力开放给了角色。没有明确允许的一律为否。"""
        return self.is_configured(action) and self.is_granted(action)

    def set_enabled(self, action: str, enabled: bool) -> None:
        """本次运行期间临时开关一个动作（不写回配置文件）。"""
        self._enabled[action] = bool(enabled)

    def enabled_actions(self) -> list[str]:
        return [name for name in self._enabled if self.is_enabled(name)]

    def unknown_actions(self, registered: Iterable[str]) -> list[str]:
        """配置里出现、但程序中并不存在的动作名称（多半是写错了）。"""
        known = set(registered)
        return sorted(name for name in self._enabled if name not in known)

    # ---- 频率限制 ----

    def try_consume_rate(self) -> bool:
        """登记一次动作执行。最近一分钟内的次数已达上限时返回 False，且不登记。"""
        now = self._clock()
        self._drop_expired(now)
        if len(self._recent) >= self._limits.max_actions_per_minute:
            return False
        self._recent.append(now)
        return True

    def recent_action_count(self) -> int:
        self._drop_expired(self._clock())
        return len(self._recent)

    def _drop_expired(self, now: float) -> None:
        while self._recent and now - self._recent[0] >= RATE_WINDOW_SECONDS:
            self._recent.popleft()
