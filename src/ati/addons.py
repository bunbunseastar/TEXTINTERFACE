"""附加包（1.19.0）：想要才装的功能。主程序里没有它也照常跑。

一个附加包是一个文件夹，里面有一份 addon.toml 和一个 Python 包：

    addons/<名字>/addon.toml     id、title、version、api、module
    addons/<名字>/<module>/      代码；__init__.py 里有 setup(host)，返回它自己的那个对象（可以不返回）

放在哪里（程序启动时各找一次）：
- 数据文件夹的 addons（默认「文档\\Augustine\\addons」）：换新版本的程序不用重新放；
- 程序文件夹的 addons（Augustine.exe 旁边；从源代码运行时是 main.py 旁边）。
同一个 id 两处都有，用先找到的那个（数据文件夹的）。

规矩：
- 附加包是代码，和程序本身有一样的权限：只有用户自己把文件夹放进去才算装上。
  程序不会自己下载、安装附加包，她也没有任何动作能装（她写不了这两个文件夹）；
- 只在启动时装。装不上（接口对不上、代码有错）就记进日志、不装，主程序照常启动；
- 附加包交给主程序的那些函数出了错，只记日志，当作它什么都没说；
- 启动时加 --no-addons 这一次不装任何附加包。

附加包能用的东西都在 AddonHost 上（接口第 ADDON_API 版）。要让她知道的新事件，
附加包自己用 ati.core.events.register_observed 登记。

两个角色（1.29.0，P27）：附加包只在主角色身上装一次。想也作用在第二个角色身上，用 host.on_companion(handler)：
第二个角色来了时 handler(她的 AddonHost)，走了（或程序退出）时 handler(None)。她的 AddonHost 和主角色的一样用，
只是 publish、notify、情绪、睡觉、记忆库、窗口、add_context_section 这些都是她的；托盘、「设置」页、提示词
仍然只在主角色那边登记。
"""
from __future__ import annotations

import importlib.util
import logging
import re
import sys
import tomllib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 只给看代码的人和工具用，运行时不导入
    from ati.app import AtiApplication

log = logging.getLogger(__name__)

#: 主程序给附加包的接口是第几版。附加包在 addon.toml 里写它是照哪一版做的（api）；对不上就不装
ADDON_API = 1
#: 放附加包的文件夹叫什么
FOLDER = "addons"
#: 附加包的说明文件
MANIFEST = "addon.toml"

_ID = re.compile(r"[a-z][a-z0-9_]{0,39}")


class AddonError(Exception):
    """附加包装不上。"""


@dataclass(frozen=True)
class AddonInfo:
    """addon.toml 里写的。"""

    #: 名字（小写字母、数字、下划线）。app.toml 里留给它的那一段、程序里找它都用这个
    id: str
    #: 给人看的名字
    title: str
    version: str
    #: 它是照主程序第几版接口做的
    api: int
    #: 文件夹里那个 Python 包叫什么
    module: str
    #: 这个附加包的文件夹
    path: Path


def read_manifest(folder: Path) -> AddonInfo:
    """读一个附加包的 addon.toml。写得不对就报 AddonError。"""
    path = folder / MANIFEST
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise AddonError(f"{path} 读不了：{exc}") from exc
    addon_id, module, api = data.get("id"), data.get("module"), data.get("api")
    if not isinstance(addon_id, str) or not _ID.fullmatch(addon_id):
        raise AddonError(f"{path}：id 要是小写字母开头的小写字母、数字、下划线")
    if not isinstance(module, str) or not module.isidentifier():
        raise AddonError(f"{path}：module 要是一个 Python 包的名字")
    if isinstance(api, bool) or not isinstance(api, int):
        raise AddonError(f"{path}：api 要是一个整数（主程序现在是 {ADDON_API}）")
    if not (folder / module / "__init__.py").is_file():
        raise AddonError(f"{path}：文件夹里没有 {module}/__init__.py")
    title, version = data.get("title", addon_id), data.get("version", "")
    return AddonInfo(id=addon_id, title=str(title), version=str(version), api=api, module=module, path=folder)


def find(dirs: Iterable[Path]) -> tuple[list[AddonInfo], list[str]]:
    """在这几个文件夹里找附加包。返回（找到的, 有问题的说明）。同一个 id 只要先找到的。"""
    found: dict[str, AddonInfo] = {}
    problems: list[str] = []
    for base in dirs:
        base = Path(base)
        if not base.is_dir():
            continue
        for folder in sorted(item for item in base.iterdir() if item.is_dir()):
            if not (folder / MANIFEST).is_file():
                continue
            try:
                info = read_manifest(folder)
            except AddonError as exc:
                problems.append(str(exc))
                continue
            if info.id in found:
                problems.append(f"附加包「{info.title}」有两份，用了 {found[info.id].path}，没用 {folder}")
                continue
            found[info.id] = info
    return list(found.values()), problems


def import_module(info: AddonInfo) -> Any:
    """导入附加包的那个 Python 包。不动 sys.path：只认它自己文件夹里的那个包。

    包名和已经有的模块重了（标准库、程序自己的、别的附加包的）就不装，免得把原来的顶掉。"""
    init = (info.path / info.module / "__init__.py").resolve()
    existing = sys.modules.get(info.module)
    if existing is not None:
        origin = getattr(existing, "__file__", None)
        if origin and Path(origin).resolve() == init:
            return existing  # 这一次运行里已经导入过（同一个文件夹）
        raise AddonError(f"附加包「{info.title}」的包名 {info.module} 和已经有的模块重了")
    try:
        taken = importlib.util.find_spec(info.module) is not None
    except (ImportError, ValueError):
        taken = False
    if taken:
        raise AddonError(f"附加包「{info.title}」的包名 {info.module} 和已经有的模块重了")
    spec = importlib.util.spec_from_file_location(info.module, init, submodule_search_locations=[str(init.parent)])
    if spec is None or spec.loader is None:
        raise AddonError(f"附加包「{info.title}」读不了：{init}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[info.module] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        for name in [name for name in sys.modules if name == info.module or name.startswith(info.module + ".")]:
            del sys.modules[name]
        raise
    return module


class TrayItem:
    """附加包在托盘菜单里的一项。主程序建好菜单后才真的有；之前先记着显不显示。"""

    def __init__(self, title: str, callback: Callable[[], None], visible: bool = True) -> None:
        self.title = title
        self.callback = callback
        self.visible = visible
        #: 菜单里那一项（QAction）。没有托盘（测试、系统不支持）时一直是 None
        self.action: Any = None

    def set_visible(self, visible: bool) -> None:
        self.visible = bool(visible)
        if self.action is not None:
            self.action.setVisible(self.visible)


@dataclass(frozen=True)
class PromptEntry:
    """附加包自带的一份提示词：「提示词」页里多一份；用户改了的存在数据文件夹 prompts/<name>。"""

    title: str
    name: str
    #: 自带的原文（还没有换称呼）
    builtin: str
    description: str


@dataclass(frozen=True)
class LoadedAddon:
    info: AddonInfo
    #: setup(host) 返回的东西（附加包自己的对象；没返回就是 None）
    instance: Any


class AddonHost:
    """主程序交给附加包的东西（接口第 ADDON_API 版）。附加包的 setup(host) 拿到的就是它。

    setup 被调用的时候：设置、人设、记忆库、情绪、睡觉、窗口都已经建好；对话引擎、托盘、「设置」窗口还没有，
    所以这些只能先登记（add_…、on_…），主程序建到那一步时再接上。"""

    api = ADDON_API

    def __init__(self, app: AtiApplication, manager: AddonManager, info: AddonInfo) -> None:
        self._app = app
        self._manager = manager
        self.info = info

    # ---- 主程序的东西 ----

    @property
    def settings(self) -> Any:
        """读好的全部设置（ati.settings.manager.Settings）。"""
        return self._app.settings

    @property
    def data_dir(self) -> Path:
        return self._app.settings.data_dir

    @property
    def prompts_dir(self) -> Path:
        return self._app.settings.prompts_dir

    def section(self, name: str | None = None) -> dict[str, Any]:
        """config/app.toml 里留给附加包的那一段（默认是 [<id>]）。没写就是空的。"""
        return dict(self._app.settings.extra_sections.get(name or self.info.id, {}))

    @property
    def character(self) -> Any:
        """现在的人设（换了人设要等重启）。"""
        return self._app.character

    def naming(self, character: Any = None) -> Any:
        """提示词里的称呼（ati.core.prompts.Naming）。"""
        from ati.app import naming_for

        return naming_for(self._app.settings, character if character is not None else self._app.character)

    @property
    def memory_store(self) -> Any:
        """记忆库（没开就是 None）。附加包自己的状态可以用它的 get_state / set_state 存。"""
        return self._app.memory_store

    @property
    def emotion(self) -> Any:
        """她的情绪（ati.emotion.service.EmotionService；没开记忆库就是 None）。"""
        return self._app.emotion

    @property
    def slumber(self) -> Any:
        """她的睡觉（ati.emotion.slumber.Slumber；没开记忆库就是 None）。"""
        return self._app.slumber

    @property
    def parent(self) -> Any:
        """给附加包自己的 QObject 当父对象（程序退出时一起收掉）。"""
        return self._app

    def publish(self, event: Any) -> None:
        """发一个事件（ati.core.events.Event）。要她知道的事件先用 register_observed 登记。"""
        self._app.events.publish(event)

    def notify(self, text: str) -> None:
        """在她的窗口里写一行灰色的程序提示（不是她说的话）。"""
        self._app.body.show_notice(text)

    def shake_window(self, strength: int) -> bool:
        """她的窗口抖一阵（两三秒，越来越轻；1.21.0）。strength 是像素，最多 30。
        暂停、免打扰、睡着、窗口没显示时不抖。返回抖没抖。"""
        return self._app.shake_window(strength)

    # ---- 登记 ----

    def add_context_section(self, provider: Callable[[], tuple[str, str] | None]) -> None:
        """每次请求里多一段给她看的内容：provider() 返回（标题, 内容），没有就返回 None。

        一轮里可能被调用好几次，所以 provider 不能改状态。"""
        self._manager.context_providers.append(provider)

    def add_message_filter(self, handler: Callable[[str], bool]) -> None:
        """用户发来的消息先给 handler 看：返回 True 表示这条是给程序的，不交给她。"""
        self._manager.message_filters.append(handler)

    def on_request_sent(self, handler: Callable[[Any], None]) -> None:
        """一次请求发给模型了（对话引擎的 request_sent）。"""
        self._manager.request_handlers.append(handler)

    def on_turn_finished(self, handler: Callable[[Any], None]) -> None:
        """一轮结束了（对话引擎的 turn_finished）。"""
        self._manager.turn_handlers.append(handler)

    def add_tray_item(self, title: str, callback: Callable[[], None], *, visible: bool = True) -> TrayItem:
        """托盘菜单里多一项。"""
        item = TrayItem(title, callback, visible)
        self._manager.tray_items.append(item)
        return item

    def add_settings_page(self, title: str, factory: Callable[[], Any]) -> None:
        """「设置」窗口里多一页。factory() 在第一次打开「设置」时才被调用，返回那一页（QWidget）。"""
        self._manager.settings_pages.append((title, factory))

    def add_prompt(self, title: str, name: str, builtin: str, description: str) -> None:
        """「提示词」页里多一份可以改的提示词。用户改了的存在 prompts/<name>，恢复默认就是删掉它。"""
        self._manager.prompts.append(PromptEntry(title, name, builtin, description))

    def on_prompts_reloaded(self, handler: Callable[[Any], None]) -> None:
        """提示词、人设重新读过了（用户在「提示词」「人设」页里改了）：handler(人设)。"""
        self._manager.reload_handlers.append(handler)

    def on_shutdown(self, handler: Callable[[], None]) -> None:
        """程序退出时。"""
        self._manager.shutdown_handlers.append(handler)

    def on_companion(self, handler: Callable[[AddonHost | None], None]) -> None:
        """第二个角色来了：handler(她的 AddonHost)；走了：handler(None)（1.29.0）。已经在的，登记时马上告诉一次。"""
        self._manager.companion_handlers.append((self.info, handler))
        partner = self._manager.companion
        if partner is not None:
            self._manager._tell_companion(self.info, handler, partner)


class AddonManager:
    """找附加包、装上、把它们登记的东西交给主程序的各处。没有附加包时就是一堆空列表。"""

    def __init__(self, app: AtiApplication, dirs: Sequence[Path] = ()) -> None:
        self.loaded: dict[str, LoadedAddon] = {}
        #: 没装上的、有问题的（给人看的说明）
        self.problems: list[str] = []
        self.context_providers: list[Callable[[], tuple[str, str] | None]] = []
        self.message_filters: list[Callable[[str], bool]] = []
        self.request_handlers: list[Callable[[Any], None]] = []
        self.turn_handlers: list[Callable[[Any], None]] = []
        self.tray_items: list[TrayItem] = []
        self.settings_pages: list[tuple[str, Callable[[], Any]]] = []
        self.prompts: list[PromptEntry] = []
        self.reload_handlers: list[Callable[[Any], None]] = []
        self.shutdown_handlers: list[Callable[[], None]] = []
        #: 想知道第二个角色来去的（1.29.0）
        self.companion_handlers: list[tuple[AddonInfo, Callable[[AddonHost | None], None]]] = []
        #: 现在的第二个角色（她那一份程序）
        self.companion: Any = None
        infos, self.problems = find(dirs)
        for info in infos:
            try:
                self.loaded[info.id] = LoadedAddon(info, self._set_up(app, info))
            except Exception as exc:  # noqa: BLE001 - 附加包里什么错都可能有；装不上不能拖累主程序
                self.problems.append(f"附加包「{info.title}」没装上：{exc}")
                log.exception("附加包「%s」（%s）没装上", info.title, info.path)
            else:
                log.info("附加包「%s」%s 装上了（%s）", info.title, info.version, info.path)
        for problem in self.problems:
            log.warning("%s", problem)

    def _set_up(self, app: AtiApplication, info: AddonInfo) -> Any:
        if info.api != ADDON_API:
            raise AddonError(f"它是照第 {info.api} 版接口做的，这个程序是第 {ADDON_API} 版：请换一个对得上的版本")
        module = import_module(info)
        setup = getattr(module, "setup", None)
        if not callable(setup):
            raise AddonError(f"{info.module} 里没有 setup(host)")
        # 装到一半出错：它已经登记的东西要退回去，不能留半个附加包在程序里
        lists = (
            self.context_providers, self.message_filters, self.request_handlers, self.turn_handlers,
            self.tray_items, self.settings_pages, self.prompts, self.reload_handlers, self.shutdown_handlers,
            self.companion_handlers,
        )
        sizes = [len(items) for items in lists]
        try:
            return setup(AddonHost(app, self, info))
        except BaseException:
            for items, size in zip(lists, sizes):
                del items[size:]
            raise

    # ---- 找附加包自己的对象 ----

    def __contains__(self, addon_id: str) -> bool:
        return addon_id in self.loaded

    def __getitem__(self, addon_id: str) -> Any:
        return self.loaded[addon_id].instance

    def get(self, addon_id: str) -> Any:
        loaded = self.loaded.get(addon_id)
        return loaded.instance if loaded is not None else None

    def describe(self) -> str:
        """给「运行状态」页看的一句话。"""
        if not self.loaded and not self.problems:
            return "没有装"
        names = [f"{item.info.title} {item.info.version}".strip() for item in self.loaded.values()]
        parts = ["、".join(names)] if names else []
        if self.problems:
            parts.append(f"{len(self.problems)} 个有问题（见日志）")
        return "；".join(parts)

    # ---- 主程序各处来拿 ----

    def context_sections(self) -> list[tuple[str, str]]:
        sections: list[tuple[str, str]] = []
        for provider in self.context_providers:
            try:
                section = provider()
            except Exception:  # noqa: BLE001
                log.exception("附加包给她看的那一段出错了，这次不附")
                continue
            if section is not None and section[1].strip():
                sections.append((section[0], section[1]))
        return sections

    def filter_message(self, text: str) -> bool:
        for handler in self.message_filters:
            try:
                if handler(text):
                    return True
            except Exception:  # noqa: BLE001
                log.exception("附加包看用户消息时出错了，这条照常交给她")
        return False

    def request_sent(self, turn: Any) -> None:
        self._call(self.request_handlers, turn)

    def turn_finished(self, turn: Any) -> None:
        self._call(self.turn_handlers, turn)

    def prompts_reloaded(self, character: Any) -> None:
        self._call(self.reload_handlers, character)

    def shutdown(self) -> None:
        self._call(self.shutdown_handlers)

    # ---- 第二个角色来去（1.29.0）----

    def companion_joined(self, companion: Any) -> None:
        """第二个角色来了（她那一份程序已经启动）。"""
        self.companion = companion
        for info, handler in list(self.companion_handlers):
            self._tell_companion(info, handler, companion)

    def companion_left(self) -> None:
        """第二个角色要走了（她那一份程序还没停）。"""
        if self.companion is None:
            return
        self.companion = None
        self._call([handler for _info, handler in self.companion_handlers], None)

    def _tell_companion(self, info: AddonInfo, handler: Callable[[AddonHost | None], None], companion: Any) -> None:
        try:
            handler(AddonHost(companion, companion.addons, info))
        except Exception:  # noqa: BLE001
            log.exception("附加包「%s」接第二个角色时出错了", info.title)

    @staticmethod
    def _call(handlers: list[Callable[..., None]], *args: Any) -> None:
        for handler in list(handlers):
            try:
                handler(*args)
            except Exception:  # noqa: BLE001
                log.exception("附加包出错了（%s）", getattr(handler, "__qualname__", handler))


def default_dirs(home: Path, program: Path) -> tuple[Path, ...]:
    """程序正常启动时去哪里找附加包：数据文件夹的 addons，再是程序文件夹的 addons。"""
    dirs: list[Path] = []
    for base in (home, program):
        folder = Path(base) / FOLDER
        if folder not in dirs:
            dirs.append(folder)
    return tuple(dirs)
