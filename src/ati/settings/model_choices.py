"""用户在「模型配置」界面里保存的选择。

config/models.toml 是手写的、带大量说明的文件，程序不去改写它。用户在界面里做的选择
（每项用途用哪个服务、哪个模型，以及某个服务的接口地址）单独保存在
<数据目录>/model_choices.toml 里，启动时叠加到 models.toml 之上。
删除这个文件就回到 models.toml 原本的设置。

这里不保存密钥：密钥只放在 .env 里（见 ati.settings.secrets）。
本模块不依赖 Qt。
"""
from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ati.settings.manager import MODEL_ROLE_KEYS, ConfigError, ModelsConfig, RoleChoice

FILENAME = "model_choices.toml"

#: 界面可以替某个后端改写的选项。其余选项只能在 models.toml 里改。
PROVIDER_OVERRIDES = ("base_url",)

HEADER = (
    "# 这个文件由「模型配置」界面自动保存，记录每项用途使用哪个服务、哪个模型。\n"
    "# 密钥不在这里，在项目根目录的 .env 里。\n"
    "# 删除这个文件，就回到 config/models.toml 里原本的设置。\n"
)

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


class ModelChoices(BaseModel):
    """model_choices.toml 的内容。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    roles: dict[str, RoleChoice] = Field(default_factory=dict)
    providers: dict[str, dict[str, str]] = Field(default_factory=dict)

    @field_validator("roles")
    @classmethod
    def _known_roles(cls, value: dict[str, RoleChoice]) -> dict[str, RoleChoice]:
        unknown = sorted(set(value) - set(MODEL_ROLE_KEYS))
        if unknown:
            raise ValueError(f"程序不认识这些用途：{', '.join(unknown)}")
        return value

    @field_validator("providers")
    @classmethod
    def _allowed_overrides(cls, value: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        for name, overrides in value.items():
            unknown = sorted(set(overrides) - set(PROVIDER_OVERRIDES))
            if unknown:
                # 不引用具体的值：有人可能误把密钥写在了这里
                raise ValueError(
                    f"providers.{name} 里只能写 {', '.join(PROVIDER_OVERRIDES)}，不能写 {', '.join(unknown)}"
                )
        return value

    # ---- 修改（返回新的对象） ----

    def with_role(self, key: str, provider: str, model: str = "") -> "ModelChoices":
        roles = dict(self.roles)
        roles[key] = RoleChoice(provider=provider, model=model.strip())
        return ModelChoices(roles=roles, providers=self.providers)

    def without_role(self, key: str) -> "ModelChoices":
        roles = {name: choice for name, choice in self.roles.items() if name != key}
        return ModelChoices(roles=roles, providers=self.providers)

    def with_provider_option(self, name: str, option: str, value: str) -> "ModelChoices":
        providers = {key: dict(overrides) for key, overrides in self.providers.items()}
        providers.setdefault(name, {})[option] = value
        return ModelChoices(roles=self.roles, providers=providers)

    def without_provider_option(self, name: str, option: str) -> "ModelChoices":
        providers = {key: dict(overrides) for key, overrides in self.providers.items()}
        providers.get(name, {}).pop(option, None)
        return ModelChoices(roles=self.roles, providers={key: value for key, value in providers.items() if value})

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.roles:
            data["roles"] = {
                key: ({"provider": choice.provider, "model": choice.model} if choice.model else {"provider": choice.provider})
                for key, choice in self.roles.items()
            }
        if self.providers:
            data["providers"] = {name: dict(overrides) for name, overrides in self.providers.items()}
        return data


def _describe(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or '（顶层）'}: {error['msg'].removeprefix('Value error, ')}"
        for error in exc.errors(include_input=False)
    )


def parse_choices(data: dict[str, Any], source: Path | str | None = None) -> ModelChoices:
    try:
        return ModelChoices.model_validate(data)
    except ValidationError as exc:
        where = f"：{source}" if source else ""
        raise ConfigError(f"保存的模型选择内容不合法{where} —— {_describe(exc)}") from None


def apply_choices(
    base: ModelsConfig, choices: ModelChoices, source: Path | str | None = None
) -> ModelsConfig:
    """把用户保存的选择叠加到 models.toml 的内容之上，得到实际生效的模型配置。"""
    if not choices.roles and not choices.providers:
        return base
    where = f"（{source}）" if source else ""
    data = base.model_dump()
    for name, overrides in choices.providers.items():
        if name not in data["providers"]:
            raise ConfigError(
                f"保存的模型选择{where}里提到了后端 {name!r}，但 config/models.toml 里没有它。"
                "可以删除这个文件，回到 models.toml 原本的设置"
            )
        data["providers"][name] = {**data["providers"][name], **overrides}
    data["roles"] = {**data["roles"], **{key: choice.model_dump() for key, choice in choices.roles.items()}}
    try:
        return ModelsConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            f"保存的模型选择{where}和 config/models.toml 合不到一起 —— {_describe(exc)}。"
            "可以删除这个文件，回到 models.toml 原本的设置"
        ) from None


# ---- 写出 TOML（标准库只能读，不能写；这里只需要字符串和嵌套的表） ----


def _toml_key(key: str) -> str:
    return key if _BARE_KEY.match(key) else _toml_string(key)


def _toml_string(value: str) -> str:
    # JSON 的字符串写法同时也是合法的 TOML 基本字符串；只有 DEL 字符需要另外转义
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise TypeError(f"无法写成 TOML：{type(value).__name__}")


def dump_toml(data: dict[str, Any]) -> str:
    """把嵌套的字典写成 TOML 文字。支持字符串、数字、布尔值、它们的列表，以及嵌套的表。"""
    lines: list[str] = []

    def emit(table: dict[str, Any], path: tuple[str, ...]) -> None:
        scalars = {key: value for key, value in table.items() if not isinstance(value, dict)}
        tables = {key: value for key, value in table.items() if isinstance(value, dict)}
        if path and (scalars or not tables):
            if lines:
                lines.append("")
            lines.append("[" + ".".join(_toml_key(part) for part in path) + "]")
        for key, value in scalars.items():
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
        for key, value in tables.items():
            emit(value, (*path, key))

    emit(data, ())
    return "\n".join(lines) + ("\n" if lines else "")


def write_text_atomically(path: Path, text: str) -> None:
    """先写到旁边的临时文件再替换，避免写到一半时出错留下残缺的文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


class ModelChoiceStore:
    """读写 <数据目录>/model_choices.toml。"""

    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / FILENAME

    def read(self) -> ModelChoices:
        """读取保存的选择。文件不存在时返回空的选择；内容损坏时报 ConfigError。"""
        if not self.path.is_file():
            return ModelChoices()
        try:
            with self.path.open("rb") as handle:
                data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(
                f"保存的模型选择无法读取：{self.path} —— {exc}。可以删除这个文件，回到 models.toml 原本的设置"
            ) from exc
        except OSError as exc:
            raise ConfigError(f"保存的模型选择无法读取：{self.path} —— {exc}") from exc
        return parse_choices(data, self.path)

    def write(self, choices: ModelChoices) -> None:
        """保存选择。写不进去时报 ConfigError。"""
        try:
            write_text_atomically(self.path, HEADER + "\n" + dump_toml(choices.to_dict()))
        except OSError as exc:
            raise ConfigError(f"无法保存模型选择：{self.path} —— {exc}") from exc
