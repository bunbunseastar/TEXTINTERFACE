"""密钥读取。

API Key 不写在配置文件里，也不写进代码。程序按名字去两个地方找：

1. 系统环境变量；
2. 项目根目录下的 .env 文件（已在 .gitignore 中，不会进入版本库）。

环境变量优先。.env 每次读取时重新加载，所以改完不需要重启程序就能在切换后端时生效。
密钥的值不会被写进日志。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

ENV_FILE = ".env"
MAX_SECRET_LENGTH = 512

_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def is_valid_name(name: str) -> bool:
    return bool(_NAME_PATTERN.match(name))


def read_env_file(path: Path) -> dict[str, str]:
    """读取 KEY=VALUE 形式的文件。文件不存在或无法读取时返回空表。

    支持 # 注释、空行、可选的 export 前缀，以及用引号包起来的值。
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if name.startswith("export "):
            name = name[len("export ") :].strip()
        if not is_valid_name(name):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[name] = value
    return values


class SecretError(Exception):
    """密钥没有保存成功。报错文字里不包含密钥本身。"""


def check_secret_value(value: str) -> str:
    """检查用户输入的密钥，返回去掉首尾空白之后的内容。不合格时报 SecretError（不引用输入的内容）。"""
    value = value.strip()
    if not value:
        raise SecretError("密钥是空的")
    if len(value) > MAX_SECRET_LENGTH:
        raise SecretError(f"密钥太长了（超过 {MAX_SECRET_LENGTH} 个字符），请确认复制的是密钥本身")
    if any(char.isspace() or not char.isprintable() for char in value):
        raise SecretError("密钥中间不应该有空格或换行，请重新复制一次")
    if value[0] in "\"'" or value[-1] in "\"'":
        raise SecretError("密钥两头不应该有引号，请只复制密钥本身")
    return value


def mask_secret(value: str) -> str:
    """给人看的密钥摘要：只露出最后 4 位，足够认出是哪一个，又不会泄露。"""
    return f"····{value[-4:]}" if len(value) >= 12 else "····"


def _assigned_name(line: str) -> str | None:
    """.env 里的一行如果是「名字=值」，返回名字；否则返回 None。"""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    name = stripped.partition("=")[0].strip()
    if name.startswith("export "):
        name = name[len("export ") :].strip()
    return name if is_valid_name(name) else None


def set_env_value(text: str, name: str, value: str) -> str:
    """在 .env 的文字里把 name 的值改成 value（没有这一行就加在末尾）。其余内容一个字都不动。"""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline) if text else []
    found = False
    for index, line in enumerate(lines):
        if _assigned_name(line) == name:
            lines[index] = f"{name}={value}"
            found = True
    if not found:
        if lines and lines[-1] == "":
            lines.insert(len(lines) - 1, f"{name}={value}")
        else:
            lines.extend([f"{name}={value}", ""])
    return newline.join(lines)


class SecretStore:
    """按名字查找密钥：先看环境变量，再看 .env。也负责把用户在界面里输入的密钥写进 .env。"""

    def __init__(self, root: Path | str, environ: Mapping[str, str] | None = None) -> None:
        self.env_file = Path(root) / ENV_FILE
        self._environ = os.environ if environ is None else environ

    def source(self, name: str) -> str | None:
        """密钥来自哪里："env"（系统环境变量）、"file"（.env 文件），没有设置时返回 None。"""
        if not is_valid_name(name):
            return None
        value = self._environ.get(name)
        if value and value.strip():
            return "env"
        value = read_env_file(self.env_file).get(name)
        if value and value.strip():
            return "file"
        return None

    def set(self, name: str, value: str) -> None:
        """把密钥保存到 .env（没有这个文件就创建）。已有的其他内容不受影响。"""
        if not is_valid_name(name):
            raise SecretError("保存密钥用的变量名不合法")
        self._write(name, check_secret_value(value))

    def remove(self, name: str) -> None:
        """清除 .env 里保存的这个密钥（那一行保留，等号后面清空）。系统环境变量不受影响。"""
        if not is_valid_name(name):
            raise SecretError("保存密钥用的变量名不合法")
        if self.env_file.exists():
            self._write(name, "")

    def _write(self, name: str, value: str) -> None:
        try:
            text = self.env_file.read_bytes().decode("utf-8-sig") if self.env_file.exists() else ""
        except UnicodeDecodeError:
            raise SecretError(f"{self.env_file} 不是 UTF-8 编码，程序不敢改动它。请用「配置密钥.cmd」手动编辑") from None
        except OSError as exc:
            raise SecretError(f"无法读取 {self.env_file}：{exc}") from None
        updated = set_env_value(text, name, value)
        temporary = self.env_file.with_name(self.env_file.name + ".tmp")
        try:
            temporary.write_bytes(updated.encode("utf-8"))
            os.replace(temporary, self.env_file)
        except OSError as exc:
            raise SecretError(f"无法写入 {self.env_file}：{exc}") from None
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass

    def get(self, name: str) -> str | None:
        """返回密钥；没有设置或为空时返回 None。"""
        if not is_valid_name(name):
            return None
        value = self._environ.get(name)
        if value and value.strip():
            return value.strip()
        value = read_env_file(self.env_file).get(name)
        if value and value.strip():
            return value.strip()
        return None

    def __call__(self, name: str) -> str | None:
        return self.get(name)
