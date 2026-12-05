"""现在用哪个人设，以及每个人设的记忆放在哪里。

- 用户在「设置」→「人设」里选的人设记在 <数据目录>/persona.json，下次启动生效。
  没选过（或者选的那个人设已经不在了）就用 config/app.toml 里 [app] character 写的。
- 每个人设有自己的记忆：第一个人设（数据文件夹第一次用的时候 app.toml 里写的那个）的记忆
  和以前一样在 <数据目录>/memory.sqlite3；别的人设在 <数据目录>/personas/<名字>/memory.sqlite3。
  谁是「第一个」记在 <数据目录>/memory_owner.txt，以后改了 app.toml 也不会把别人的记忆认成自己的。
- 能力、自主活动、模型配置这些设置是整个程序共用的，不分人设。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path

from ati.core.character import IDENTITY_FILE, PERSONA_FILE, PersonaInfo, is_valid_id

log = logging.getLogger("ati.settings")

CHOICE_FILE = "persona.json"
OWNER_FILE = "memory_owner.txt"
PERSONAS_DIR = "personas"
#: 程序自带的示例人设
EXAMPLE_PERSONA = "example"


class PersonaChoiceStore:
    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / CHOICE_FILE

    def load(self) -> str | None:
        """用户选过的人设（没选过、文件坏了时为 None）。"""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("读不了 %s，按 app.toml 的人设启动：%s", self.path, exc)
            return None
        chosen = data.get("character") if isinstance(data, dict) else None
        return chosen if isinstance(chosen, str) and is_valid_id(chosen) else None

    def save(self, character_id: str) -> None:
        if not is_valid_id(character_id):
            raise ValueError(f"人设名字不合法：{character_id!r}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".saving")
        temporary.write_text(json.dumps({"character": character_id}, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self.path)


def active_character(data_dir: Path, characters_dir: Path, default: str) -> str:
    """这次启动用哪个人设。"""
    chosen = PersonaChoiceStore(data_dir).load()
    if chosen and chosen != default:
        if (Path(characters_dir) / chosen).is_dir():
            return chosen
        log.warning("选过的人设「%s」已经不在了，按 app.toml 用「%s」", chosen, default)
    return default


def memory_owner(data_dir: Path, default: str) -> str:
    """记忆放在 <数据目录>/memory.sqlite3 的那个人设。第一次问的时候记下来。"""
    path = Path(data_dir) / OWNER_FILE
    try:
        owner = path.read_text(encoding="utf-8").strip()
        if is_valid_id(owner):
            return owner
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("读不了 %s：%s", path, exc)
        return default
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(default + "\n", encoding="utf-8")
    except OSError as exc:
        log.warning("没能记下记忆属于哪个人设（%s）：%s", path, exc)
    return default


def memory_dir(data_dir: Path, character_id: str, default: str) -> Path:
    """这个人设的记忆数据库（和它的备份）放在哪个文件夹。"""
    data_dir = Path(data_dir)
    if character_id == memory_owner(data_dir, default):
        return data_dir
    return data_dir / PERSONAS_DIR / character_id


#: 新建人设时复制的模板
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "persona_template"

PERSONA_HEADER = """# 人设的名字和称呼。程序内置的提示词里的 {name}、{user_name}、{pronoun}、{self_name} 会换成这里写的。
# 在「设置」→「人设」里也可以改。
"""
_PERSONA_COMMENTS = {
    "name": "她叫什么（提示词里的简短叫法）",
    "pronoun": "说到她时用的代词：她 / 他 / 它",
    "user_name": "她怎么称呼你",
    "self_name": "她记下的记忆里，她自己写成什么",
}


def render_persona(info: PersonaInfo) -> str:
    """persona.toml 的内容（没写的项不出现）。"""
    lines = [PERSONA_HEADER]
    for key, comment in _PERSONA_COMMENTS.items():
        value = getattr(info, key)
        if value is not None:
            # TOML 的基本字符串和 JSON 字符串写法相同
            lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}  # {comment}")
    if "growth" in info.model_fields_set:
        lines.extend(["", "[growth]", "allow = " + json.dumps(info.growth.allow)])
    return "\n".join(lines) + "\n"


def save_persona(directory: Path, info: PersonaInfo, *, backup_dir: Path) -> Path | None:
    """写 <人设目录>/persona.toml。原来有的先复制到备份目录。返回备份的位置（原来没有时为 None）。"""
    path = Path(directory) / PERSONA_FILE
    backup = None
    if path.is_file():
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = backup_dir / f"{Path(directory).name}-persona-{stamp}.toml"
        shutil.copy2(path, backup)
    temporary = path.with_name(path.name + ".saving")
    temporary.write_text(render_persona(info), encoding="utf-8")
    os.replace(temporary, path)
    return backup


def create_persona(characters_dir: Path, character_id: str, name: str) -> Path:
    """从模板新建一个人设：characters/<character_id>/，名字写成 name。返回新人设的目录。"""
    if not is_valid_id(character_id):
        raise ValueError("文件夹名只能用小写英文字母、数字、下划线和连字符，例如 xiaoman")
    name = name.strip()
    if not name:
        raise ValueError("名字不能是空的")
    target = Path(characters_dir) / character_id
    if target.exists():
        raise ValueError(f"已经有叫 {character_id} 的人设了")
    target.mkdir(parents=True)
    for source in sorted(TEMPLATE_DIR.iterdir()):
        if source.is_file() and source.suffix == ".md":
            text = source.read_text(encoding="utf-8").replace("{name}", name)
            (target / source.name).write_text(text, encoding="utf-8")
    (target / PERSONA_FILE).write_text(render_persona(PersonaInfo(name=name, pronoun="她", user_name="朋友", self_name="我")),
                                       encoding="utf-8")
    if not (target / IDENTITY_FILE).is_file():
        raise OSError("模板里缺少 identity.md")
    return target
