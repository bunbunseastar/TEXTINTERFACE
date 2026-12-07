"""提示词：哪些是程序内置的，哪些由用户自己写，怎么拼在一起。

内置提示词（随程序更新，`src/ati/builtin_prompts/`）：不管是什么角色都通用的部分——
像真人那样说话、这个窗口是什么、怎么行动、输出格式（system.md），每次事件旁边的决策提示词（decision.md），
以及记忆整理（memory_extraction.md）、经验总结（reflection.md）、每天睡一觉时写日记（diary.md）
和情绪倾向（tendencies.md，P16）。

用户可以覆盖任何一份：在数据文件夹的 prompts/ 里放一个同名文件，就用用户的版本；删掉它就回到内置的。
程序更新时只更新内置的，不碰用户的覆盖。

人设（characters/<角色>/）由用户写：identity.md 是核心人格，放在系统提示词的最前面；
persona.toml 写名字和称呼，内置提示词里的 {name}、{user_name}、{pronoun}、{self_name} 会换成这里写的。

旧格式：数据文件夹里有 prompts/agent_system.md 时（1.x 的写法，人设和规则写在一份文件里），
整份照旧使用，不再拼内置的 system.md 和 identity.md——用户写的东西不会被悄悄改掉。

本模块只读文件，不写文件。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: 内置提示词所在的文件夹
BUILTIN_DIR = Path(__file__).resolve().parent.parent / "builtin_prompts"

#: 内置的规则：拼在核心人格后面
SYSTEM = "system.md"
#: 每次事件旁边的决策提示词
DECISION = "decision.md"
#: 记忆整理
MEMORY_EXTRACTION = "memory_extraction.md"
#: 经验总结
REFLECTION = "reflection.md"
#: 每天睡一觉时写日记、周记、章节
DIARY = "diary.md"
#: 情绪倾向（P16）：按「## 段名」分段，程序按她此刻的状态挑几段附在「你现在的状态」后面
TENDENCIES = "tendencies.md"
#: 说话的样子（去 AI 腔，1.13.0）：对话用的模型开了「去 AI 腔」才加进系统提示词
PLAIN_TALK = "plain_talk.md"
BUILTIN_NAMES = (SYSTEM, DECISION, MEMORY_EXTRACTION, REFLECTION, DIARY, TENDENCIES, PLAIN_TALK)

#: 旧格式：整份系统提示词（人设和规则写在一起）
LEGACY_SYSTEM = "agent_system.md"

#: 提示词里可以用的变量
VARIABLES = ("name", "user_name", "pronoun", "self_name")


class PromptError(Exception):
    """提示词缺失、是空的或读不了。"""


@dataclass(frozen=True)
class Naming:
    """提示词里的称呼（来自人设的 persona.toml）。"""

    #: 她叫什么（提示词里的简短叫法）
    name: str = "她"
    #: 她怎么称呼用户
    user_name: str = "用户"
    #: 提示词里说到她时用的代词
    pronoun: str = "她"
    #: 她记下的记忆里，她自己写成什么
    self_name: str = "我"


def fill(text: str, naming: Naming) -> str:
    """把 {name}、{user_name}、{pronoun}、{self_name} 换成人设里写的。别的花括号原样保留。"""
    for key in VARIABLES:
        text = text.replace("{" + key + "}", getattr(naming, key))
    return text


def builtin_text(name: str) -> str:
    """内置提示词的原文（还没有换变量）。"""
    if name not in BUILTIN_NAMES:
        raise PromptError(f"没有这份内置提示词：{name}")
    path = BUILTIN_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PromptError(f"程序自带的提示词读不了：{path} —— {exc}") from exc


def read_file(path: Path) -> str | None:
    """读一份用户的提示词。不存在时返回 None；是空的时报错（空的提示词会让她什么都不知道）。"""
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise PromptError(f"无法读取提示词文件：{path} —— {exc}") from exc
    if not text.strip():
        raise PromptError(f"提示词文件是空的：{path}（不想改就把这个文件删掉，会用回内置的）")
    return text.replace("\r\n", "\n")


def override_path(prompts_dir: Path, name: str) -> Path:
    """用户覆盖某份内置提示词时放在哪里。"""
    return Path(prompts_dir) / name


def is_overridden(prompts_dir: Path, name: str) -> bool:
    return override_path(prompts_dir, name).is_file()


def load(prompts_dir: Path, name: str, naming: Naming) -> str:
    """一份提示词的最终内容：用户覆盖了就用用户的，否则用内置的；变量都换好。"""
    text = read_file(override_path(prompts_dir, name))
    if text is None:
        text = builtin_text(name)
    return fill(text, naming)


def legacy_system(prompts_dir: Path) -> str | None:
    """旧格式的整份系统提示词（没有时为 None）。原样使用，不换变量。"""
    return read_file(Path(prompts_dir) / LEGACY_SYSTEM)


def compose_system(identity: str | None, rules: str) -> str:
    """新格式的系统提示词：核心人格在最前面，后面是规则（内置的或用户覆盖的）。"""
    if identity is None or not identity.strip():
        raise PromptError("人设里没有核心人格（identity.md）：她不知道自己是谁。")
    return identity.strip() + "\n\n" + rules.strip()
