"""data/web.json：用户在「设置」→「上网」里保存的设置。

    {"settings": {"search_service": "deepseek", "private_words": ["张三"]}}

- 只保存和 config/app.toml 的 [web] 不同的项，叠加在它之上。config/app.toml 不会被程序改动。
- 个人信息名单（private_words）也存在这里：它在数据文件夹里，不进版本库。
- 文件损坏或内容不合法时不阻止程序启动：忽略它，按 app.toml 的设置运行，并在日志里说明。
- 每天用了几次不存在这里，按记忆库里的上网记录（web_log）算，重启不会清零。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from ati.settings.manager import (
    AgentSection,
    ComputerSection,
    InterfaceSection,
    LearningSection,
    MotionSection,
    MusicSection,
    PlainTalkSection,
    ScreenSection,
    WebSection,
)
from ati.settings.model_choices import write_text_atomically

FILENAME = "web.json"

log = logging.getLogger("ati.web")


class SectionStore:
    """data/<文件>.json：用户在「设置」里保存的一节设置，只存和 app.toml 不同的项。子类指定文件名和那一节。"""

    FILENAME: ClassVar[str]
    SECTION: ClassVar[type[BaseModel]]
    LABEL: ClassVar[str] = "设置"

    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / self.FILENAME
        #: 最近一次读取时发现的问题（没有问题时为空）
        self.problem = ""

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

    def _report(self, problem: str) -> None:
        if problem != self.problem:
            log.warning("%s —— 忽略这个文件里的内容，按 config/app.toml 的设置运行", problem)
        self.problem = problem

    def apply(self, base):
        """把保存的设置叠加到 app.toml 的设置上。保存的设置不合法时返回 base。"""
        self.problem = ""
        overrides = self._read().get("settings") or {}
        if not isinstance(overrides, dict):
            self._report(f"{self.path} 里的 settings 不是对象")
            return base
        known = {key: value for key, value in overrides.items() if key in self.SECTION.model_fields}
        unknown = sorted(set(overrides) - set(known))
        if unknown:
            log.warning("%s 里有程序不认识的设置，已忽略：%s", self.path, ", ".join(unknown))
        try:
            return self.SECTION.model_validate({**base.model_dump(), **known})
        except ValidationError as exc:
            details = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors())
            self._report(f"{self.path} 里保存的{self.LABEL}不合法（{details}）")
            return base

    def save(self, section, base) -> None:
        """保存设置。只写和 app.toml 不同的项。写不进去时报 OSError。"""
        data = self._read()
        current, default = section.model_dump(), base.model_dump()
        data["settings"] = {key: value for key, value in current.items() if value != default[key]}
        write_text_atomically(self.path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


class WebStore(SectionStore):
    FILENAME = FILENAME
    SECTION = WebSection
    LABEL = "上网设置"


class LearningStore(SectionStore):
    """data/learning.json：「设置」→「她在学什么」里保存的学习设置（暂停、每天几次……）。"""

    FILENAME = "learning.json"
    SECTION = LearningSection
    LABEL = "学习设置"


class ComputerStore(SectionStore):
    """data/computer.json：「设置」→「电脑」里保存的设置（工作区文件夹、打开网页前问不问……）。"""

    FILENAME = "computer.json"
    SECTION = ComputerSection
    LABEL = "电脑设置"


class AgentStore(SectionStore):
    """data/agent.json：「设置」→「对话长度」里保存的设置（给几轮原文、压不压摘要……）。1.12.5。"""

    FILENAME = "agent.json"
    SECTION = AgentSection
    LABEL = "对话长度设置"


class PlainTalkStore(SectionStore):
    """data/plain_talk.json：「模型配置」页里的「去 AI 腔」（哪些模型开着、门槛……）。1.13.0。"""

    FILENAME = "plain_talk.json"
    SECTION = PlainTalkSection
    LABEL = "去 AI 腔设置"


class InterfaceStore(SectionStore):
    """data/interface.json：「设置」窗口最下面选的界面颜色。1.16.1。"""

    FILENAME = "interface.json"
    SECTION = InterfaceSection
    LABEL = "界面颜色"


class MotionStore(SectionStore):
    """data/motion.json：「设置」→「运动感知」里保存的设置（甩出去会滑、拖着有分量……）。P18，1.14.0。"""

    FILENAME = "motion.json"
    SECTION = MotionSection
    LABEL = "运动感知设置"


class ScreenStore(SectionStore):
    """data/screen.json：「设置」→「屏幕分享」里保存的设置。P23，1.25.0。"""

    FILENAME = "screen.json"
    SECTION = ScreenSection
    LABEL = "屏幕分享设置"


class MusicStore(SectionStore):
    """data/music.json：「设置」→「陪听歌」里保存的设置。P22，1.20.0。"""

    FILENAME = "music.json"
    SECTION = MusicSection
    LABEL = "陪听歌设置"
