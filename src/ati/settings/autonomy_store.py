"""data/autonomy.json：用户在界面里保存的自主活动设置，以及今天已经自主调用了几次。

    {
      "settings": {"enabled": false, "default_wake_seconds": 600},
      "usage": {"date": "2026-12-04", "calls": 12}
    }

- settings 只保存和 config/app.toml 不同的项，叠加在 app.toml 的 [autonomy] 之上。
  config/app.toml 不会被程序改动。
- usage 记录每日次数，所以重新启动程序不会把今天的次数清零。
- 文件损坏或内容不合法时不阻止程序启动：忽略它，按 app.toml 的设置运行，并在日志里说明。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ati.settings.manager import AutonomySection
from ati.settings.model_choices import write_text_atomically

FILENAME = "autonomy.json"

log = logging.getLogger("ati.autonomy")


class AutonomyStore:
    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / FILENAME
        #: 最近一次读取时发现的问题（没有问题时为空）
        self.problem = ""

    # ---- 读写整个文件 ----

    def _read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            self._report(f"无法读取 {self.path}：{exc}")
            return {}
        if not isinstance(data, dict):
            self._report(f"{self.path} 的内容不是 JSON 对象")
            return {}
        return data

    def _write(self, data: dict[str, Any]) -> None:
        write_text_atomically(self.path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def _report(self, problem: str) -> None:
        if problem != self.problem:
            log.warning("%s —— 忽略这个文件里的内容，按 config/app.toml 的设置运行", problem)
        self.problem = problem

    # ---- 设置 ----

    def apply(self, base: AutonomySection) -> AutonomySection:
        """把保存的设置叠加到 app.toml 的设置上。保存的设置不合法时返回 base。"""
        self.problem = ""
        overrides = self._read().get("settings") or {}
        if not isinstance(overrides, dict):
            self._report(f"{self.path} 里的 settings 不是对象")
            return base
        known = {key: value for key, value in overrides.items() if key in AutonomySection.model_fields}
        unknown = sorted(set(overrides) - set(known))
        if unknown:
            log.warning("%s 里有程序不认识的设置，已忽略：%s", self.path, ", ".join(unknown))
        try:
            return AutonomySection.model_validate({**base.model_dump(), **known})
        except ValidationError as exc:
            details = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors())
            self._report(f"{self.path} 里保存的自主活动设置不合法（{details}）")
            return base

    def save(self, section: AutonomySection, base: AutonomySection) -> None:
        """保存设置。只写和 app.toml 不同的项。"""
        data = self._read()
        current, default = section.model_dump(), base.model_dump()
        data["settings"] = {key: value for key, value in current.items() if value != default[key]}
        self._write(data)

    # ---- 每日次数 ----

    def calls_on(self, date: str) -> int:
        usage = self._read().get("usage")
        if not isinstance(usage, dict) or usage.get("date") != date:
            return 0
        calls = usage.get("calls")
        return calls if isinstance(calls, int) and calls >= 0 else 0

    def set_calls(self, date: str, calls: int) -> None:
        data = self._read()
        data["usage"] = {"date": date, "calls": int(calls)}
        try:
            self._write(data)
        except OSError as exc:
            # 记不下来不应该让程序出错；最坏的情况是重启之后今天的次数从 0 开始
            log.warning("无法保存今天的自主调用次数：%s", exc)
