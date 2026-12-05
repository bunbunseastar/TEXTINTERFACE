"""在用户点了「允许新动作」之后，把程序新增的动作加进 permissions.toml。

permissions.toml 由用户维护，程序平时不改它。程序更新后多了新动作时，用户自己的
permissions.toml 里还没有这几行（没有写的动作一律禁止），这里提供一个由用户亲手触发的办法：

- 只加「文件里完全没有提到」的动作，写成 `名称 = true`。用户写过 false 的不动；
- 改之前把原文件复制一份到备份文件夹；
- 只在 [actions] 这一节末尾插入新行，文件其余部分（注释、顺序、[limits]）原样保留；
- 写完再读一遍，确认还是合法的 TOML，否则换回原文件。
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path

ACTIONS_HEADER = "[actions]"


def missing_actions(configured: Mapping[str, object], names: Iterable[str]) -> list[str]:
    """names 里 permissions.toml 完全没有提到的（既不是 true 也不是 false）。"""
    return [name for name in names if name not in configured]


def add_action_lines(text: str, lines: list[str]) -> str:
    """把几行插进 [actions] 这一节的末尾（下一节前面的空行和注释之前）。没有这一节就在文件末尾新建。"""
    if not lines:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    rows = text.splitlines(keepends=True)
    header = next((i for i, row in enumerate(rows) if row.strip() == ACTIONS_HEADER), None)
    added = [line + newline for line in lines]
    if header is None:
        prefix = "" if not text or text.endswith(("\n", "\r")) else newline
        return text + prefix + newline + ACTIONS_HEADER + newline + "".join(added)
    end = next((i for i in range(header + 1, len(rows)) if rows[i].lstrip().startswith("[")), len(rows))
    # 下一节前面的空行和注释属于下一节：新行放在它们前面
    while end - 1 > header and (not rows[end - 1].strip() or rows[end - 1].lstrip().startswith("#")):
        end -= 1
    if end > 0 and not rows[end - 1].endswith(("\n", "\r")):
        rows[end - 1] += newline
    return "".join(rows[:end] + added + rows[end:])


def allow_actions(
    path: Path, names: list[str], *, backup_dir: Path, comments: Mapping[str, str] | None = None
) -> Path:
    """把 names 写成 true 加进 path 的 [actions]。返回备份文件的位置。出错时抛出 OSError / ValueError。"""
    # 按原样读（保留原来的换行符），写回去时也不转换
    original = path.read_bytes().decode("utf-8")
    configured = tomllib.loads(original).get("actions", {})
    names = missing_actions(configured if isinstance(configured, dict) else {}, names)
    if not names:
        raise ValueError("没有需要加的动作")
    comments = comments or {}
    lines = [f"{name} = true" + (f"  # {comments[name]}" if comments.get(name) else "") for name in names]
    updated = add_action_lines(original, lines)
    tomllib.loads(updated)  # 写坏了就不写

    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / f"{path.stem}-{stamp}{path.suffix}"
    shutil.copy2(path, backup)
    temporary = path.with_name(path.name + ".saving")
    temporary.write_text(updated, encoding="utf-8", newline="")
    os.replace(temporary, path)
    return backup
