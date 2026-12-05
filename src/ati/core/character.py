"""CharacterLoader：读取用户维护的角色资料。

角色资料在 characters/<角色名>/ 下，由用户编写和维护。本模块**只读取，从不写入**，
也不会替用户补充任何设定：某个文件没有提供，就如实记为「没有提供」，
对应的内容不会出现在给模型的上下文里。

    persona.toml         名字和称呼（可选）：她叫什么、怎么称呼用户、代词。内置提示词里的
                         {name}、{user_name}、{pronoun}、{self_name} 换成这里写的（见 ati.core.prompts）
    identity.md          核心人格：她是谁、性格、说话习惯。放在系统提示词的最前面。
                         （旧格式的数据文件夹里有 prompts/agent_system.md 时，核心人格写在那份文件里，
                         这个文件可以没有；有的话照旧作为「核心人格」附在角色资料里。）
    biography.md         角色经历（可选）
    relationships.md     关系（可选）
    world.md             世界观（可选）
    lore.md              资料库（可选）：不全文发送，按话题想起其中几条（见 ati.core.lore）
    initial_state.json   角色初始状态（可选；本阶段只校验，不使用）
"""
from __future__ import annotations

import json
import logging
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ati.core.prompts import Naming
from ati.self_model.schema import PersonaGrowth

log = logging.getLogger("ati.character")

IDENTITY_FILE = "identity.md"
PERSONA_FILE = "persona.toml"
LORE_FILE = "lore.md"
STATE_FILE = "initial_state.json"

#: 可选的设定文件：(文件名, 属性名, 中文名称)
OPTIONAL_FILES: tuple[tuple[str, str, str], ...] = (
    ("biography.md", "biography", "角色经历"),
    ("relationships.md", "relationships", "关系"),
    ("world.md", "world", "世界观"),
)

#: 单个设定文件的长度上限（字符）。超过时拒绝加载，而不是悄悄截断。
MAX_FILE_CHARS = 200_000

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class CharacterError(Exception):
    """角色资料缺失或不合法。"""


class PersonaInfo(BaseModel):
    """characters/<角色名>/persona.toml：名字和称呼。每一项都可以不写，不写时用默认的。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: 她叫什么（提示词里的简短叫法，例如「小满」）
    name: str | None = Field(default=None, min_length=1, max_length=30)
    #: 说到她时用的代词：她 / 他 / 它……
    pronoun: str | None = Field(default=None, min_length=1, max_length=4)
    #: 她怎么称呼用户（例如「阿青」）
    user_name: str | None = Field(default=None, min_length=1, max_length=20)
    #: 她记下的记忆里，她自己写成什么
    self_name: str | None = Field(default=None, min_length=1, max_length=20)
    growth: PersonaGrowth = PersonaGrowth()

    @field_validator("user_name")
    @classmethod
    def _not_second_person(cls, value: str | None) -> str | None:
        # 提示词是对她说的话，「你」指的是她自己。称呼用户写成「你」，「你说累了」就成了说她自己
        if value is not None and value.strip() in ("你", "您"):
            raise ValueError("她怎么称呼你不能写「你」：提示词里的「你」指的是她自己。写你的名字或昵称")
        return value


class CharacterState(BaseModel):
    """characters/<角色名>/initial_state.json（字段见项目书第 07 节）。

    本阶段只读取并校验，尚未参与运行。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    character_id: str
    active_body: str = "terminal"
    current_activity: str | None = None
    current_focus: tuple[str, ...] = ()
    pending_intentions: tuple[str, ...] = ()
    recent_experiences: tuple[str, ...] = ()
    known_capabilities: tuple[str, ...] = ()
    last_interaction_at: str | None = None
    next_wake_at: str | None = None
    self_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class CharacterProfile:
    """一个角色的全部资料。内容与文件逐字一致（只去掉首尾空白）。"""

    character_id: str
    directory: Path
    identity: str | None = None
    biography: str | None = None
    relationships: str | None = None
    world: str | None = None
    lore: str | None = None
    initial_state: CharacterState | None = None
    persona: PersonaInfo | None = None

    def naming(self, *, user_name: str = "用户", self_name: str = "我") -> Naming:
        """提示词里的称呼。persona.toml 没写的：名字用角色目录名，代词用「她」，
        称呼用户和自称用传进来的（来自 config/app.toml 的 [memory]，旧版本在那里设定）。"""
        persona = self.persona or PersonaInfo()
        return Naming(
            name=persona.name or self.character_id,
            user_name=persona.user_name or user_name,
            pronoun=persona.pronoun or "她",
            self_name=persona.self_name or self_name,
        )

    @property
    def provided(self) -> tuple[str, ...]:
        """已经提供的文件名。"""
        names = [PERSONA_FILE] if self.persona is not None else []
        names += [IDENTITY_FILE] if self.identity is not None else []
        names += [filename for filename, attr, _label in OPTIONAL_FILES if getattr(self, attr) is not None]
        if self.lore is not None:
            names.append(LORE_FILE)
        if self.initial_state is not None:
            names.append(STATE_FILE)
        return tuple(names)

    @property
    def missing(self) -> tuple[str, ...]:
        """还没有提供的文件名。"""
        provided = set(self.provided)
        every = [PERSONA_FILE, IDENTITY_FILE, *(filename for filename, _attr, _label in OPTIONAL_FILES), LORE_FILE, STATE_FILE]
        return tuple(name for name in every if name not in provided)


class CharacterLoader:
    def __init__(self, characters_dir: Path | str) -> None:
        self.characters_dir = Path(characters_dir)

    def load(self, character_id: str) -> CharacterProfile:
        if not _ID_PATTERN.match(character_id):
            raise CharacterError(
                f"角色名不合法：{character_id!r}（只能使用小写字母、数字、下划线和连字符）"
            )
        directory = self.characters_dir / character_id
        if not directory.is_dir():
            raise CharacterError(f"找不到角色资料目录：{directory}")

        optional = {attr: self._read_text(directory / filename) for filename, attr, _label in OPTIONAL_FILES}
        profile = CharacterProfile(
            character_id=character_id,
            directory=directory,
            identity=self._read_text(directory / IDENTITY_FILE),
            lore=self._read_text(directory / LORE_FILE),
            initial_state=self._read_state(directory / STATE_FILE, character_id),
            persona=read_persona(directory / PERSONA_FILE),
            **optional,
        )
        log.info(
            "角色资料已加载：%s（已提供：%s；没有提供：%s）",
            character_id,
            "、".join(profile.provided),
            "、".join(profile.missing) or "无",
        )
        return profile

    @staticmethod
    def _read_text(path: Path) -> str | None:
        """读取一个设定文件。不存在或只有空白时返回 None。"""
        if not path.is_file():
            return None
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CharacterError(f"角色资料必须使用 UTF-8 编码保存：{path}") from exc
        except OSError as exc:
            raise CharacterError(f"无法读取角色资料：{path} —— {exc}") from exc
        if len(text) > MAX_FILE_CHARS:
            raise CharacterError(
                f"角色资料过长：{path}（{len(text)} 个字符，上限 {MAX_FILE_CHARS}）"
            )
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        return text or None

    @staticmethod
    def _read_state(path: Path, character_id: str) -> CharacterState | None:
        if not path.is_file():
            return None
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise CharacterError(f"角色初始状态不是合法的 JSON：{path} —— {exc}") from exc
        try:
            state = CharacterState.model_validate(data)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or '（顶层）'}: {error['msg']}"
                for error in exc.errors()
            )
            raise CharacterError(f"角色初始状态内容不合法：{path} —— {details}") from exc
        if state.character_id != character_id:
            raise CharacterError(
                f"角色初始状态中的 character_id 是 {state.character_id!r}，"
                f"与目录名 {character_id!r} 不一致：{path}"
            )
        return state


def read_persona(path: Path) -> PersonaInfo | None:
    """读取 persona.toml。没有这个文件时返回 None。"""
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise CharacterError(f"人设的名字和称呼写得不对（要是 TOML 格式）：{path} —— {exc}") from exc
    try:
        return PersonaInfo.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '（顶层）'}: {error['msg']}" for error in exc.errors()
        )
        raise CharacterError(f"人设的名字和称呼写得不对：{path} —— {details}") from exc


def list_characters(characters_dir: Path) -> list[str]:
    """characters/ 下面有哪些人设（目录名合法、里面有 identity.md 或 persona.toml 的）。"""
    directory = Path(characters_dir)
    if not directory.is_dir():
        return []
    return sorted(
        item.name
        for item in directory.iterdir()
        if item.is_dir()
        and _ID_PATTERN.match(item.name)
        and ((item / IDENTITY_FILE).is_file() or (item / PERSONA_FILE).is_file())
    )


def is_valid_id(character_id: str) -> bool:
    return bool(_ID_PATTERN.match(character_id))
