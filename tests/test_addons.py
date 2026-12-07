"""附加包（1.19.0，见 ati/addons.py）：想要才装的功能，主程序里没有它也照常跑。

这里用一个临时写出来的假附加包，只测主程序这一头：找、装、装不上、它登记的东西各处用上、
它出了错不拖累主程序。真的附加包有它自己的测试。"""
from __future__ import annotations

import dataclasses
import sys
import uuid
from pathlib import Path

import pytest
from agent_rig import ScriptedProvider, decision, say
from test_app_smoke import display_text, make_app, make_settings, send, settled  # noqa: F401 - make_app 是 fixture

from ati.addons import ADDON_API, AddonError, AddonManager, default_dirs, find, import_module, read_manifest
from ati.app import AtiApplication, parse_args
from ati.core.events import EXTRA_EVENTS, OBSERVED_EVENTS, USER_MESSAGE, WAKE_PRIORITY, Event, register_observed
from ati.settings import ConfigError, SettingsManager
from ati.settings.manager import AutonomySection

NL = chr(10)

#: 假附加包的代码：把主程序给的每一样都登记一遍
DEMO_CODE = '''
from ati.core.events import register_observed

EVENT = "demo_addon_changed"
register_observed(EVENT, "[测试] 附加包那边有了变化。", reason="[测试] 附加包的事。", lost_when_asleep=True)


class Demo:
    def __init__(self, host):
        self.host = host
        self.calls = []
        self.text = "[测试] 附加包说的一段"
        self.fail = False
        self.section = host.section()
        host.add_context_section(self.describe)
        host.add_message_filter(self.filter)
        host.on_request_sent(lambda turn: self.calls.append("sent"))
        host.on_turn_finished(lambda turn: self.calls.append("finished"))
        self.item = host.add_tray_item("[测试] 小窗口", lambda: self.calls.append("tray"), visible=False)
        host.add_settings_page("[测试] 附加页", self.make_page)
        host.add_prompt("[测试] 附加提示词", "demo_addon.md", "## 一段" + chr(10) + chr(10) + "自带的原文" + chr(10), "附加包自带的。")
        host.on_prompts_reloaded(lambda character: self.calls.append("reloaded " + character.character_id))
        host.on_shutdown(lambda: self.calls.append("shutdown"))

    def describe(self):
        if self.fail:
            raise RuntimeError("[测试] 附加包坏了")
        return ("附加包的一段", self.text) if self.text else None

    def filter(self, text):
        if self.fail:
            raise RuntimeError("[测试] 附加包坏了")
        if text.strip() == "[测试] 暗号":
            self.calls.append("swallowed")
            return True
        return False

    def make_page(self):
        from PySide6.QtWidgets import QLabel

        self.page = QLabel("[测试] 附加页的内容")
        return self.page


def setup(host):
    return Demo(host)
'''


@pytest.fixture
def write_addon(tmp_path):
    """在临时文件夹里写一个附加包，返回放附加包的那个文件夹。包名每次都不一样，测试完从 sys.modules 里拿掉。"""
    modules: list[str] = []

    def _write(code: str = DEMO_CODE, *, addon_id: str = "demo", api: int = ADDON_API, base: str = "addons",
               module: str | None = None, manifest: str | None = None) -> Path:
        module = module or f"demo_addon_{uuid.uuid4().hex[:8]}"
        modules.append(module)
        folder = tmp_path / base / addon_id
        (folder / module).mkdir(parents=True)
        (folder / module / "__init__.py").write_text(code, encoding="utf-8")
        text = manifest if manifest is not None else NL.join([
            f'id = "{addon_id}"', 'title = "[测试] 假附加包"', 'version = "0.1"', f"api = {api}", f'module = "{module}"', "",
        ])
        (folder / "addon.toml").write_text(text, encoding="utf-8")
        return tmp_path / base

    yield _write
    for name in list(sys.modules):
        if any(name == module or name.startswith(module + ".") for module in modules if module.startswith("demo_addon_")):
            del sys.modules[name]


def request_text(provider, index: int = -1) -> str:
    return provider.requests[index].messages[-1].content


# ---- 没有附加包 ----


def test_without_addons_the_program_is_just_itself(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path))
    assert app.addons.loaded == {} and app.addons.problems == [] and app.addons.describe() == "没有装"
    assert app.addons.context_sections() == [] and not app.addons.filter_message("[测试] 暗号")
    assert "demo" not in app.addons and app.addons.get("demo") is None
    provider = ScriptedProvider(decision(say("[测试] 嗯。")))
    app.runner.set_provider(provider)
    send(app, "[测试] 暗号")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "附加包" not in request_text(provider) and "[附加包]" not in display_text(app)


def test_where_addons_are_looked_for_and_the_switch_to_skip_them(tmp_path):
    assert default_dirs(tmp_path / "home", tmp_path / "program") == (
        tmp_path / "home" / "addons", tmp_path / "program" / "addons")
    assert default_dirs(tmp_path, tmp_path) == (tmp_path / "addons",)  # 从源代码带着 ATI_HOME 跑：两处是同一个
    assert parse_args(["--no-addons"]).no_addons and not parse_args([]).no_addons


# ---- 找 ----


def test_finding_reads_the_manifest_and_reports_what_is_wrong(write_addon, tmp_path):
    base = write_addon()
    (base / "not-an-addon").mkdir()  # 没有 addon.toml 的文件夹不管
    write_addon(addon_id="broken", manifest="id = ")
    write_addon(addon_id="noapi", manifest='id = "noapi"' + NL + 'module = "x"' + NL)
    write_addon(addon_id="nocode", manifest='id = "nocode"' + NL + "api = 1" + NL + 'module = "missing_pkg"' + NL)
    write_addon(addon_id="badid", manifest='id = "Bad Id"' + NL + "api = 1" + NL + 'module = "x"' + NL)
    infos, problems = find([base, tmp_path / "nowhere"])
    [info] = infos
    assert (info.id, info.title, info.version, info.api) == ("demo", "[测试] 假附加包", "0.1", ADDON_API)
    assert info.path == base / "demo" and read_manifest(base / "demo") == info
    assert len(problems) == 4
    joined = NL.join(problems)
    assert "读不了" in joined and "api 要是一个整数" in joined and "missing_pkg/__init__.py" in joined and "id 要是" in joined


def test_the_same_addon_in_two_places_uses_the_first(write_addon, tmp_path):
    home = write_addon(base="home/addons")
    program = write_addon(base="program/addons")
    infos, problems = find([home, program])
    assert [info.path for info in infos] == [home / "demo"]
    assert len(problems) == 1 and "有两份" in problems[0] and str(program / "demo") in problems[0]


def test_a_package_name_that_is_already_taken_is_refused(write_addon):
    base = write_addon("def setup(host):" + NL + "    return None" + NL, module="json")
    [info] = find([base])[0]
    with pytest.raises(AddonError, match="重了"):
        import_module(info)
    import json

    assert "addons" not in (json.__file__ or "")  # 标准库的没被顶掉
    assert sys.path.count(str(info.path)) == 0   # 装附加包不动 sys.path


# ---- 装上以后 ----


def test_what_an_addon_registers_is_used_everywhere(make_app, write_addon, tmp_path, wait_until):
    base = write_addon()
    settings = dataclasses.replace(make_settings(tmp_path), extra_sections={"demo": {"word": "[测试] 设置里写的"}})
    app = make_app(settings, addon_dirs=(base,))
    demo = app.addons["demo"]
    assert "demo" in app.addons and app.addons.problems == [] and app.addons.describe() == "[测试] 假附加包 0.1"
    assert demo.section == {"word": "[测试] 设置里写的"} and demo.host.api == ADDON_API
    assert demo.host.data_dir == app.settings.data_dir and demo.host.character is app.character
    assert demo.host.naming() == app.naming and demo.host.parent is app

    provider = ScriptedProvider(decision(say("[测试] 第一句")), decision(say("[测试] 第二句")))
    app.runner.set_provider(provider)
    # 它的那一段每次请求都附上；用户的话照常交给她
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "附加包的一段" in request_text(provider) and "[测试] 附加包说的一段" in request_text(provider)
    assert demo.calls == ["sent", "finished"]
    # 它认领的消息不交给她
    send(app, "[测试] 暗号")
    assert wait_until(lambda: "swallowed" in demo.calls)
    assert not wait_until(lambda: len(provider.requests) > 1, timeout_ms=300)
    # 它说没有的时候就不附
    demo.text = ""
    send(app, "[测试] 再说一句")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    assert "附加包的一段" not in request_text(provider)

    # 「设置」里多一页（打开「设置」时才建），「提示词」页里多一份
    assert not hasattr(demo, "page")
    app.open_settings()
    titles = app.settings_window.page_titles()
    assert titles.index("[测试] 附加页") == titles.index("运动感知") + 1 and demo.page.text() == "[测试] 附加页的内容"
    [part] = [part for part in app.prompt_parts() if part.title == "[测试] 附加提示词"]
    assert part.path == app.settings.prompts_dir / "demo_addon.md" and "自带的原文" in part.builtin
    assert app.reload_prompts() is None and demo.calls[-1] == f"reloaded {app.character.character_id}"

    # 托盘：这里没有托盘，先记着显不显示
    assert demo.item.action is None and not demo.item.visible
    demo.item.set_visible(True)
    assert demo.item.visible
    app.shutdown()
    assert demo.calls[-1] == "shutdown"


def test_tray_items_of_an_addon_are_in_the_menu(qapp, write_addon, tmp_path, monkeypatch):
    from ati.body.terminal import TrayController

    monkeypatch.setattr(TrayController, "is_available", staticmethod(lambda: True))
    app = AtiApplication(make_settings(tmp_path), qapp, addon_dirs=(write_addon(),))
    try:
        demo = app.addons["demo"]
        entries = {action.text(): action for action in app.tray.menu.actions()}
        assert demo.item.action is entries["[测试] 小窗口"] and not demo.item.action.isVisible()
        demo.item.set_visible(True)
        assert demo.item.action.isVisible()
        demo.item.action.trigger()
        assert demo.calls == ["tray"]
    finally:
        app.shutdown()


def test_an_event_registered_by_an_addon_wakes_her_like_a_shake(make_app, write_addon, tmp_path, wait_until):
    settings = make_settings(tmp_path, autonomy=AutonomySection(wake_on_start=False, window_event_delay_seconds=0.0))
    app = make_app(settings, addon_dirs=(write_addon(),))
    kind = "demo_addon_changed"
    assert kind in OBSERVED_EVENTS and EXTRA_EVENTS[kind].reason == "[测试] 附加包的事。"
    assert WAKE_PRIORITY.index("wish_answered") < WAKE_PRIORITY.index(kind) < WAKE_PRIORITY.index("capability_unlocked")
    provider = ScriptedProvider(decision(say("[测试] 怎么了？")))
    app.runner.set_provider(provider)
    app.events.publish(Event(kind, ("[测试] 变了一下",)))
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "[测试] 附加包那边有了变化。" in request_text(provider) and "[测试] 变了一下" in request_text(provider)
    [turn] = app.conversation.finished_turns()
    assert turn.event == kind

    # 暂停时不为它调用模型；登记时说了「睡着时发生的就算了」的，她睡着时不留到醒来
    app.body.set_paused(True)
    app.events.publish(Event(kind, ("[测试] 又变了",)))
    assert not wait_until(lambda: len(provider.requests) > 1, timeout_ms=300)
    app.body.set_paused(False)
    app.scheduler.take_pending()
    app.scheduler.asleep = lambda: True
    app.events.publish(Event(kind, ("[测试] 睡着时变的",)))
    assert app.scheduler.take_pending() == []


def test_registering_events_cannot_take_over_the_programs_own():
    with pytest.raises(ValueError, match="主程序自己的"):
        register_observed(USER_MESSAGE, "[测试]", reason="[测试]")
    before = list(WAKE_PRIORITY)
    register_observed("demo_addon_twice", "[测试] 第一次", reason="[测试] 一")
    register_observed("demo_addon_twice", "[测试] 第二次", reason="[测试] 二")  # 再登记一次只是换说明
    assert EXTRA_EVENTS["demo_addon_twice"].description == "[测试] 第二次"
    assert WAKE_PRIORITY.count("demo_addon_twice") == 1 and len(WAKE_PRIORITY) <= len(before) + 1
    assert not EXTRA_EVENTS["demo_addon_twice"].lost_when_asleep


# ---- 装不上、出了错 ----


def test_an_addon_made_for_another_interface_is_not_loaded(make_app, write_addon, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path), addon_dirs=(write_addon(api=ADDON_API + 1),))
    assert app.addons.loaded == {} and len(app.addons.problems) == 1
    assert f"第 {ADDON_API + 1} 版接口" in app.addons.problems[0] and "没装上" in app.addons.problems[0]
    assert "1 个有问题" in app.addons.describe()
    assert "[附加包] 附加包「[测试] 假附加包」没装上" in display_text(app)  # 用户看得到
    provider = ScriptedProvider(decision(say("[测试] 我在。")))
    app.runner.set_provider(provider)
    send(app, "[测试] 暗号")  # 主程序照常
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))


def test_an_addon_that_fails_half_way_leaves_nothing_behind(make_app, write_addon, tmp_path):
    code = NL.join([
        "def setup(host):",
        "    host.add_context_section(lambda: ('[测试] 半截', '[测试] 不该出现'))",
        "    host.add_message_filter(lambda text: True)",
        "    host.add_settings_page('[测试] 半截页', lambda: None)",
        "    raise RuntimeError('[测试] 装到一半坏了')",
        "",
    ])
    base = write_addon(code, addon_id="half")
    write_addon()  # 旁边那个好的照常装上
    app = make_app(make_settings(tmp_path), addon_dirs=(base,))
    assert list(app.addons.loaded) == ["demo"] and "装到一半坏了" in app.addons.problems[0]
    assert app.addons.context_sections() == [("附加包的一段", "[测试] 附加包说的一段")]
    assert not app.addons.filter_message("[测试] 随便什么")
    app.open_settings()
    assert "[测试] 半截页" not in app.settings_window.page_titles()


def test_an_addon_without_setup_or_with_broken_code_is_not_loaded(qapp, write_addon, tmp_path):
    base = write_addon("VALUE = 1" + NL, addon_id="nosetup")
    write_addon("def setup(host:" + NL, addon_id="syntax")
    manager = AddonManager(None, (base,))
    assert manager.loaded == {} and len(manager.problems) == 2
    assert "里没有 setup(host)" in NL.join(manager.problems)


def test_a_failing_addon_does_not_take_the_program_down(make_app, write_addon, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path), addon_dirs=(write_addon(),))
    demo = app.addons["demo"]
    demo.fail = True
    provider = ScriptedProvider(decision(say("[测试] 听到了。")))
    app.runner.set_provider(provider)
    send(app, "[测试] 暗号")  # 它看消息时出错：这条照常交给她；它那一段出错：这次不附
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "附加包的一段" not in request_text(provider) and "[测试] 听到了。" in display_text(app)
    # 页建不出来只少那一页
    demo.make_page = None
    app.addons.settings_pages[0] = ("[测试] 附加页", lambda: 1 / 0)
    app.open_settings()
    assert "[测试] 附加页" not in app.settings_window.page_titles() and "运行状态" in app.settings_window.page_titles()


# ---- 设置文件里留给附加包的段 ----


def test_sections_the_program_does_not_know_are_kept_for_addons(temp_home: Path):
    path = temp_home / "config" / "app.toml"
    original = path.read_text(encoding="utf-8")
    path.write_text(original + NL + "[remote]" + NL + "enabled = true" + NL + 'item_name = "[测试] 小铃铛"' + NL, encoding="utf-8")
    settings = SettingsManager(temp_home).load()
    assert settings.extra_sections == {"remote": {"enabled": True, "item_name": "[测试] 小铃铛"}}
    assert not hasattr(settings.app, "remote")
    assert SettingsManager(temp_home).load(user_choices=False).extra_sections == settings.extra_sections
    # 只放过整段的：顶层写错的单个设置、认识的段里写错的名字照样报错
    path.write_text("oops = 1" + NL + original, encoding="utf-8")
    with pytest.raises(ConfigError, match="oops"):
        SettingsManager(temp_home).load()
    path.write_text(original.replace("[interface]", "[interface]" + NL + "colour = 1", 1), encoding="utf-8")
    with pytest.raises(ConfigError, match="colour"):
        SettingsManager(temp_home).load()
    path.write_text(original, encoding="utf-8")
    assert SettingsManager(temp_home).load().extra_sections == {}
