"""用户数据文件夹：设置、角色资料、提示词、密钥、记忆和日志都放在这里，和程序本身分开。

默认是「文档\\Augustine」。设置了环境变量 ATI_HOME 时用它指定的文件夹（开发和测试用），
那个文件夹按原样使用，不复制任何东西。
程序更新、重新打包、换位置，都只换程序本身，这个文件夹里的东西不会被动到。

第一次使用这个文件夹时（里面还没有 config/app.toml），从「种子」复制一份过来：
- 从源代码运行时，种子就是项目文件夹：config、characters、prompts、data（记忆、备份、日志等）和 .env 都复制过来；
- 打包好的程序：打包时的项目文件夹还在，就和上面一样从它复制；不在了才用程序自带的默认 config、characters、prompts。
只复制，不删除也不覆盖：目标里已经有的文件一律保留。记忆数据库用 SQLite 自己的备份功能复制，
即使旧版程序还开着也能得到一份完整的副本。
以后再启动就不再复制任何东西：文件夹里的内容完全由用户自己管（删掉的文件也不会被悄悄补回来）。

只用标准库：tools/launcher.py 在虚拟环境建好之前也要用到它。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path

from ati.system import program_dir

ENV_HOME = "ATI_HOME"
HOME_FOLDER_NAME = "Augustine"
MARKER = Path("config") / "app.toml"
#: 第一次使用时复制的内容
FIRST_RUN_ITEMS = ("config", "characters", "prompts", "data", ".env", ".env.example")
#: 打包时记下的项目文件夹（在程序自带的 seed 文件夹里）
SOURCE_RECORD = "source_project.txt"
#: 不复制的（开发时的验证数据）
SKIP_PARTS = {"verification", "__pycache__"}
_FOLDERID_DOCUMENTS = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"


def documents_dir() -> Path:
    """「文档」文件夹的实际位置（可能被挪到了 D 盘或 OneDrive 里）。"""
    if sys.platform == "win32":
        try:
            return Path(_known_folder(_FOLDERID_DOCUMENTS))
        except Exception:  # noqa: BLE001 - 读不到就用常见位置
            pass
    return Path.home() / "Documents"


def _known_folder(folder_id: str) -> str:
    import ctypes  # noqa: PLC0415
    import uuid  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    guid = GUID.from_buffer_copy(uuid.UUID(folder_id).bytes_le)
    path = ctypes.c_wchar_p()
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    result = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path))
    try:
        if result != 0 or not path.value:
            raise OSError(f"SHGetKnownFolderPath 返回 {result}")
        return path.value
    finally:
        ole32.CoTaskMemFree(path)


def default_home() -> Path:
    return documents_dir() / HOME_FOLDER_NAME


def resolve_home() -> Path:
    """这次运行使用的用户数据文件夹。"""
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env).expanduser().resolve()
    return default_home()


def home_is_explicit() -> bool:
    """用户（或测试）用 ATI_HOME 指定了文件夹。"""
    return bool(os.environ.get(ENV_HOME))


def seed_dir() -> Path:
    """第一次使用时从哪里复制。

    打包好的程序：打包时记下了是从哪个项目文件夹打包的（seed/source_project.txt）。那个文件夹还在、
    里面有设置的话，就从它复制——这样不管先用源代码版还是先用打包版，原来的记忆和密钥都会带过来。
    找不到时才用程序自带的默认内容。"""
    bundle = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and bundle:
        bundled = Path(bundle) / "seed"
        try:
            project = Path((bundled / SOURCE_RECORD).read_text(encoding="utf-8").strip())
            if str(project) and is_home(project):
                return project
        except OSError:
            pass
        return bundled
    return program_dir()


def is_home(path: Path) -> bool:
    return (Path(path) / MARKER).is_file()


def prepare_home(home: Path, seed: Path | None = None) -> list[str]:
    """确保用户数据文件夹可以用。返回这次复制了哪些东西（给日志看，相对路径）。

    home 和种子是同一个文件夹时什么也不做。"""
    home = Path(home)
    seed = Path(seed) if seed is not None else seed_dir()
    try:
        if home.resolve() == seed.resolve():
            return []
    except OSError:
        pass
    copied: list[str] = []
    if is_home(home):
        return copied
    home.mkdir(parents=True, exist_ok=True)
    for name in FIRST_RUN_ITEMS:
        source = seed / name
        if source.is_dir():
            _copy_tree(source, home / name, home, copied)
        elif source.is_file():
            _copy_file(source, home / name, home, copied)
    return copied


def _copy_tree(source: Path, target: Path, home: Path, copied: list[str]) -> None:
    for item in sorted(source.rglob("*")):
        relative = item.relative_to(source)
        if SKIP_PARTS.intersection(relative.parts):
            continue
        if item.is_file():
            _copy_file(item, target / relative, home, copied)


def _copy_file(source: Path, target: Path, home: Path, copied: list[str]) -> None:
    if target.exists():
        return  # 已有的一律保留
    if source.name.endswith(("-wal", "-shm", "-journal")):
        return  # 数据库的临时文件：数据库本身用备份功能复制，已经包含了这些内容
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.suffix == ".sqlite3":
        _copy_database(source, target)
    else:
        shutil.copy2(source, target)
    copied.append(target.relative_to(home).as_posix())


def _copy_database(source: Path, target: Path) -> None:
    """用 SQLite 的备份功能复制：源数据库正在被别的程序使用时也能得到完整一致的副本。"""
    from urllib.request import pathname2url  # noqa: PLC0415

    temporary = target.with_name(target.name + ".copying")
    try:
        src = sqlite3.connect(f"file:{pathname2url(str(source))}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(temporary)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.replace(temporary, target)
    except sqlite3.Error:
        temporary.unlink(missing_ok=True)
        shutil.copy2(source, target)  # 读不了就按普通文件复制
    finally:
        temporary.unlink(missing_ok=True)
