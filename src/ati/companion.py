"""第二个角色（P24，1.26.0，见 docs/PLAN_V5.md）：和主角色同时住着，各是各的。

- 用户在「设置」→「人设」里选一个人设「让她也来」，记在 <数据目录>/companion.json：
  {"character": "example"}。下次启动还在；用户关掉她的窗口（或点「让她回去」）就删掉，回到只有一个角色。
- 她自己的设置（能力、自主活动、窗口位置、对话长度、说话的样子、运动感知、电脑、学习……）
  放在 <数据目录>/personas/<名字>/ 下面；主角色的设置还在原来的位置，一个也不搬。
  她的记忆库在哪由 ati.settings.personas.memory_dir 决定（和她当主角色时是同一份）。
- 对话模型：默认和主角色一样；在她的「设置」→「模型」里可以单独选（personas/<名字>/chat_model.json）。
  密钥、看图和听歌的模型、上网的设置都是共用的。
- 这一期她俩还不知道对方存在：提示词不改，各自醒来、各自说话。陪听歌、屏幕分享、附加包只在主角色身上（P27 再一起）。

没叫第二个角色时，这个文件里的东西都不出现，程序和以前一模一样。
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import replace
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QAction

from ati.core.character import is_valid_id
from ati.housemate import HousemateStore, Room
from ati.settings.manager import ModelsConfig, RoleChoice, Settings
from ati.settings.personas import PERSONAS_DIR

log = logging.getLogger("ati.companion")

COMPANION_FILE = "companion.json"
CHAT_CHOICE_FILE = "chat_model.json"


def companion_dir(data_dir: Path | str, character_id: str) -> Path:
    """第二个角色自己的设置放在哪个文件夹。"""
    return Path(data_dir) / PERSONAS_DIR / character_id


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".saving")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


class CompanionStore:
    """<数据目录>/companion.json：叫出来的是哪个人设。"""

    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / COMPANION_FILE

    def load(self) -> str | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("读不了 %s，这次不叫第二个角色：%s", self.path, exc)
            return None
        chosen = data.get("character") if isinstance(data, dict) else None
        return chosen if isinstance(chosen, str) and is_valid_id(chosen) else None

    def save(self, character_id: str) -> None:
        if not is_valid_id(character_id):
            raise ValueError(f"人设名字不合法：{character_id!r}")
        _write_json(self.path, {"character": character_id})

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class ChatChoiceStore:
    """personas/<名字>/chat_model.json：她对话用哪个服务、哪个模型。没有这个文件就和主角色一样。"""

    def __init__(self, directory: Path | str) -> None:
        self.path = Path(directory) / CHAT_CHOICE_FILE

    def load(self) -> RoleChoice | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return RoleChoice.model_validate(data)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("读不了 %s，对话模型和主角色一样：%s", self.path, exc)
            return None

    def save(self, choice: RoleChoice | None) -> None:
        if choice is None:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            return
        _write_json(self.path, choice.model_dump())


def companion_models(models: ModelsConfig, choice: RoleChoice | None) -> ModelsConfig:
    """她实际用的模型配置：和主角色的一样，只是对话换成她自己选的（选的服务已经不在了就不换）。"""
    if choice is None:
        return models
    if choice.provider not in models.providers:
        log.warning("她选的对话服务「%s」已经不在模型配置里了，和主角色用同一个", choice.provider)
        return models
    data = models.model_dump()
    data["roles"] = {**data["roles"], "chat": choice.model_dump()}
    return ModelsConfig.model_validate(data)


def companion_settings(settings: Settings, models: ModelsConfig, title: str) -> Settings:
    """她那一份 Settings：模型换成她的，窗口标题是她的名字。其余（app.toml、permissions.toml）和主角色共用。"""
    window = settings.app.window.model_copy(update={"title": title})
    return replace(settings, models=models, app=settings.app.model_copy(update={"window": window}))


class CompanionHost(QObject):
    """主角色这边管着第二个角色：叫出来、让她回去、退出时一起停，以及托盘里她的那一组菜单。

    factory(character_id) 造出她那一份 AtiApplication（不在这里 import，免得绕圈）。"""

    #: 第二个角色来了或者走了（「人设」页刷新按钮用）
    changed = Signal()

    def __init__(
        self,
        main,
        factory: Callable[[str], object],
        *,
        tray_menu: Callable[[str], object] | None = None,
        remove_menu: Callable[[object], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.main = main
        self._factory = factory
        self._tray_menu = tray_menu
        self._remove_menu = remove_menu
        self.store = CompanionStore(main.settings.data_dir)
        #: 她俩共用的房间（P25）：设置和用量在 housemates.json；只有叫了第二个角色出来才用得上
        self.room = Room(HousemateStore(main.settings.data_dir), parent=self)
        self.companion = None
        self._menu = None
        self._actions: dict[str, QAction] = {}

    @property
    def character_id(self) -> str | None:
        return self.companion.character_id if self.companion is not None else None

    def start_saved(self) -> None:
        """程序启动时：上次叫出来的还在，就接着叫出来。"""
        chosen = self.store.load()
        if chosen is None:
            return
        if chosen == self.main.character_id:
            log.info("上次叫出来的第二个角色「%s」现在是主角色了，不再另开一个窗口", chosen)
            self.store.clear()
            return
        problem = self.call(chosen, remember=False)
        if problem:
            log.error("上次叫出来的第二个角色「%s」这次没能叫出来：%s", chosen, problem)
            self.main.body.show_notice(f"[提示] 第二个角色「{chosen}」这次没能叫出来：{problem}")

    def call(self, character_id: str, *, remember: bool = True) -> str | None:
        """让她也来。返回 None 表示叫出来了；否则是没叫出来的原因。"""
        if character_id == self.main.character_id:
            return "她就是现在的主角色"
        if not (self.main.settings.characters_dir / character_id).is_dir():
            return f"找不到人设文件夹「{character_id}」"
        if self.companion is not None:
            if self.companion.character_id == character_id:
                self.companion.body.window_controller.show()
                return None
            self.send_back()
        try:
            companion = self._factory(character_id)
        except Exception as exc:  # noqa: BLE001 - 人设坏了、模型建不出来：主角色照常，告诉用户原因
            log.exception("第二个角色「%s」没能叫出来", character_id)
            return str(exc) or type(exc).__name__
        self.companion = companion
        companion.user_closed_window = self._on_user_closed
        if remember:
            try:
                self.store.save(character_id)
            except (OSError, ValueError) as exc:
                log.warning("没能记下第二个角色（下次启动不会自己出来）：%s", exc)
        # 主角色的模型配置改了：没单独选模型的她跟着换
        self.main.provider_changed.connect(self._follow_main_models)
        # 住进同一个房间（P25）：互相听得到、能对对方说话
        self.main.join_room(self.room)
        companion.join_room(self.room)
        companion.start()
        # 附加包（1.29.0）：想作用在她身上的，现在接上
        self.main.addons.companion_joined(companion)
        self._build_menu()
        log.info("第二个角色「%s」来了", character_id)
        self.changed.emit()
        return None

    def send_back(self) -> None:
        """让她回去：停下她的一切，收起窗口；她的记忆和设置都留着。"""
        companion = self.companion
        if companion is None:
            return
        self.companion = None
        self.store.clear()
        self._teardown(companion)
        log.info("第二个角色「%s」回去了（记忆和设置都留着）", companion.character_id)
        self.changed.emit()

    def shutdown(self) -> None:
        """程序退出：她也停下，但还记着她（下次启动她还在）。"""
        companion = self.companion
        if companion is None:
            return
        self.companion = None
        self._teardown(companion)

    # ---- 内部 ----

    def _teardown(self, companion) -> None:
        self.main.addons.companion_left()
        companion.leave_room()
        self.main.leave_room()
        try:
            self.main.provider_changed.disconnect(self._follow_main_models)
        except (RuntimeError, TypeError):
            pass
        companion.shutdown()
        if self._menu is not None and self._remove_menu is not None:
            self._remove_menu(self._menu)
        self._menu = None
        self._actions = {}

    def _on_user_closed(self) -> None:
        log.info("用户关掉了第二个角色的窗口：她回去了")
        # 窗口正在关的这一下里不去停她，等这一下过去
        QTimer.singleShot(0, self.send_back)

    def _follow_main_models(self, _name: str) -> None:
        if self.companion is not None:
            self.companion.reload_models()

    def _build_menu(self) -> None:
        if self._tray_menu is None or self.companion is None:
            return
        companion = self.companion
        menu = self._tray_menu(companion.naming.name or companion.character_id)
        self._menu = menu
        menu.addAction("显示窗口").triggered.connect(lambda _checked=False: companion.body.window_controller.show())
        pause = menu.addAction("暂停")
        pause.setCheckable(True)
        pause.setChecked(companion.body.is_paused)
        pause.triggered.connect(companion.body.set_paused)
        companion.body.signals.paused_changed.connect(pause.setChecked)
        self._actions["pause"] = pause
        autonomy = menu.addAction("自主活动")
        autonomy.setCheckable(True)
        autonomy.setChecked(companion.scheduler.settings.enabled)
        autonomy.triggered.connect(companion.set_autonomy_enabled)
        companion.scheduler.status_changed.connect(lambda: autonomy.setChecked(companion.scheduler.settings.enabled))
        self._actions["autonomy"] = autonomy
        dnd = menu.addMenu("免打扰")
        from ati.app import DND_CHOICES

        for text, minutes in DND_CHOICES:
            dnd.addAction(text).triggered.connect(
                lambda _checked=False, value=minutes: companion.set_do_not_disturb(value)
            )
        dnd.addSeparator()
        dnd.addAction("关闭免打扰").triggered.connect(lambda _checked=False: companion.scheduler.clear_do_not_disturb())
        if companion.slumber is not None:
            wake = menu.addAction("叫醒她")
            wake.triggered.connect(lambda _checked=False: companion.wake_her())
            wake.setEnabled(companion.slumber.asleep)
            companion.slumber.changed.connect(lambda: wake.setEnabled(companion.slumber.asleep))
            self._actions["wake"] = wake
        menu.addAction("设置").triggered.connect(lambda _checked=False: companion.open_settings())
        menu.addSeparator()
        menu.addAction("让她回去").triggered.connect(lambda _checked=False: self.send_back())
