"""第二个角色（P24，1.26.0）：叫出来、各住各的（记忆、设置、模型、暂停）、下次启动还在、关窗口让她回去。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。人设是临时目录里的两个测试人设。
"""
from __future__ import annotations

import json
import logging

import pytest

from agent_rig import ScriptedProvider, decision, say
from ati.app import AtiApplication
from ati.companion import (
    CHAT_CHOICE_FILE,
    COMPANION_FILE,
    ChatChoiceStore,
    CompanionStore,
    companion_dir,
    companion_models,
)
from ati.dev.persona_page import PersonaPage
from ati.settings import AppConfig, AutonomySection, ModelsConfig, PermissionsConfig, ProviderConfig, Settings
from ati.settings.manager import AgentSection, AppSection, PathsSection, RoleChoice, TypingSection
from test_app_smoke import ALLOW_ALL, PROJECT_ROOT, display_text, send, settled

NO_AUTONOMY = AutonomySection(enabled=False, wake_on_start=False)
WITH_MEMORY = PermissionsConfig(actions={**ALLOW_ALL.actions, "remember": True, "recall": True})
TWO_MOCKS = ModelsConfig(
    providers={
        "mock": ProviderConfig(type="mock", model="mock-echo"),
        "mock2": ProviderConfig(type="mock", model="mock-other"),
    }
)


def persona_files(name: str) -> dict[str, str]:
    return {
        "identity.md": f"# [测试] {name}\n\n测试用的占位人格，不是角色设定。",
        "persona.toml": f'name = "{name}"\nuser_name = "测试员"\n',
    }


@pytest.fixture
def two_settings(tmp_path, make_character):
    """临时目录里两个测试人设：alpha（主角色）、beta。"""
    make_character("alpha", persona_files("甲甲"))
    make_character("beta", persona_files("乙乙"))

    def _settings(models: ModelsConfig = TWO_MOCKS, permissions: PermissionsConfig = WITH_MEMORY) -> Settings:
        return Settings(
            root=tmp_path,
            app=AppConfig(
                app=AppSection(name="Augustine", character="alpha"),
                typing=TypingSection(chars_per_second=2000),
                agent=AgentSection(retry_backoff_seconds=0.0, reply_delay_seconds=0.0),
                paths=PathsSection(
                    characters_dir=str(tmp_path / "characters"), prompts_dir=str(PROJECT_ROOT / "prompts")
                ),
                autonomy=NO_AUTONOMY,
            ),
            models=models,
            permissions=permissions,
        )

    return _settings


@pytest.fixture
def make_main(qapp):
    created: list[AtiApplication] = []

    def _make(settings: Settings) -> AtiApplication:
        app = AtiApplication(settings, qapp, use_tray=False)
        created.append(app)
        app.start()
        qapp.processEvents()
        return app

    yield _make
    for app in created:
        app.shutdown()
    qapp.processEvents()


# ---- 不用程序的部分 ----


def test_companion_store_round_trip_and_rejects_bad_names(tmp_path):
    store = CompanionStore(tmp_path)
    assert store.load() is None
    store.save("beta")
    assert json.loads((tmp_path / COMPANION_FILE).read_text(encoding="utf-8")) == {"character": "beta"}
    assert store.load() == "beta"
    with pytest.raises(ValueError):
        store.save("../别的")
    (tmp_path / COMPANION_FILE).write_text("坏了", encoding="utf-8")
    assert store.load() is None
    store.clear()
    store.clear()  # 没有也不出错
    assert store.load() is None


def test_companion_models_only_change_chat():
    vision = ModelsConfig.model_validate(
        {**TWO_MOCKS.model_dump(), "roles": {"vision": {"provider": "mock", "model": "看图"}}}
    )
    assert companion_models(vision, None) is vision
    mine = companion_models(vision, RoleChoice(provider="mock2", model="另一个"))
    assert mine.chat_provider == "mock2" and mine.role_model("chat") == "另一个"
    assert mine.roles["vision"] == vision.roles["vision"]  # 看图还是共用的
    # 她选的服务不在了：和主角色一样
    assert companion_models(vision, RoleChoice(provider="gone")) is vision


def test_chat_choice_store(tmp_path):
    store = ChatChoiceStore(tmp_path)
    assert store.load() is None
    store.save(RoleChoice(provider="mock2", model="m"))
    assert store.load() == RoleChoice(provider="mock2", model="m")
    store.save(None)
    assert not (tmp_path / CHAT_CHOICE_FILE).exists() and store.load() is None


# ---- 程序里 ----


def test_single_character_is_unchanged(make_main, two_settings, tmp_path):
    main = make_main(two_settings())
    assert main.companions is not None and main.companions.companion is None
    assert main.char_dir == tmp_path / "data" and not main.is_companion
    assert not (tmp_path / "data" / COMPANION_FILE).exists()
    assert not (tmp_path / "data" / "personas").exists()


def test_companion_lives_separately(make_main, two_settings, tmp_path, wait_until):
    main = make_main(two_settings())
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    assert beta is not None and beta.is_companion and beta.character_id == "beta"
    data = tmp_path / "data"
    # 两个窗口，标题是她的名字，摆在旁边而不是叠在一起
    assert beta.body.window.isVisible() and main.body.window.isVisible()
    assert beta.body.window.windowTitle() == "乙乙"
    assert beta.body.window.frameGeometry() != main.body.window.frameGeometry()
    # 记忆分开：主角色在 data/，她在 data/personas/beta/
    assert main.memory_db.path.parent == data
    assert beta.memory_db.path.parent == companion_dir(data, "beta")
    # 设置分开：她的能力、自主活动记在她的文件夹里
    assert beta.char_dir == companion_dir(data, "beta")
    assert beta.capabilities is not main.capabilities and beta.scheduler is not main.scheduler

    main_provider = ScriptedProvider(decision(say("[测试] 我是甲甲")))
    beta_provider = ScriptedProvider(decision(say("[测试] 我是乙乙")))
    main.runner.set_provider(main_provider)
    beta.runner.set_provider(beta_provider)
    send(beta, "[测试] 你好乙乙")
    assert wait_until(lambda: len(beta.conversation.finished_turns()) == 1 and settled(beta))
    assert "[测试] 我是乙乙" in display_text(beta)
    assert not main_provider.requests and len(beta_provider.requests) == 1
    assert len(main.conversation.finished_turns()) == 0
    # 她的提示词是她自己的人设
    assert "乙乙" in beta_provider.requests[0].messages[0].content
    assert "甲甲" not in beta_provider.requests[0].messages[0].content
    # 她的这一轮只进她的记忆
    count = "SELECT count(*) FROM messages WHERE role = 'user'"
    assert beta.memory_store.conn.execute(count).fetchone()[0] == 1
    assert main.memory_store.conn.execute(count).fetchone()[0] == 0

    # 暂停各管各的
    beta.body.set_paused(True)
    assert beta.body.is_paused and not main.body.is_paused
    beta.body.set_paused(False)


def test_companion_comes_back_after_restart_and_leaves_when_closed(make_main, two_settings, tmp_path, wait_until):
    data = tmp_path / "data"
    first = make_main(two_settings())
    assert first.companions.call("beta") is None
    assert CompanionStore(data).load() == "beta"
    first.shutdown()
    # 退出时还记着她
    assert CompanionStore(data).load() == "beta"

    second = make_main(two_settings())
    beta = second.companions.companion
    assert beta is not None and beta.character_id == "beta" and beta.body.window.isVisible()
    # 用户亲手关掉她的窗口：她回去了，主角色照常，下次不再出来
    beta.body.window.close()
    assert wait_until(lambda: second.companions.companion is None)
    assert beta._shut_down and not second._shut_down
    assert second.body.window.isVisible()
    assert CompanionStore(data).load() is None
    # 她的记忆还在
    assert (companion_dir(data, "beta") / "memory.sqlite3").exists()


def test_cannot_call_the_main_character_or_a_missing_one(make_main, two_settings):
    main = make_main(two_settings())
    assert main.companions.call("alpha")  # 她就是主角色
    assert main.companions.call("nobody")  # 没有这个人设
    assert main.companions.companion is None


def test_saved_companion_that_became_the_main_character_is_dropped(make_main, two_settings, tmp_path):
    CompanionStore(tmp_path / "data").save("alpha")
    main = make_main(two_settings())
    assert main.companions.companion is None
    assert CompanionStore(tmp_path / "data").load() is None


def test_companion_model_follows_main_unless_chosen(make_main, two_settings, tmp_path):
    main = make_main(two_settings())
    main.companions.call("beta")
    beta = main.companions.companion
    assert beta.provider_name == main.provider_name == "mock"
    assert beta.save_companion_chat(RoleChoice(provider="mock2")) is None
    assert beta.provider_name == "mock2" and main.provider_name == "mock"
    assert (companion_dir(tmp_path / "data", "beta") / CHAT_CHOICE_FILE).exists()
    # 主角色的模型配置重新读了一次：她自己选的不变
    assert main.reload_models() is None
    assert beta.provider_name == "mock2"
    # 换回和主角色一样
    assert beta.save_companion_chat(None) is None
    assert beta.provider_name == "mock"


def test_companion_settings_window_has_only_her_pages(make_main, two_settings):
    main = make_main(two_settings())
    main.companions.call("beta")
    beta = main.companions.companion
    beta.open_settings()
    titles = beta.settings_window.page_titles()
    assert "模型" in titles and "能力" in titles and "自主活动" in titles and "人设" in titles
    for shared in ("模型配置", "陪听歌", "屏幕分享", "启动与退出", "上网"):
        assert shared not in titles
    assert "乙乙" in beta.settings_window.windowTitle()
    # 她的「人设」页只改她的名字和称呼
    assert beta.persona_page.current == "beta"
    main.open_settings()
    assert "模型配置" in main.settings_window.page_titles()
    assert "乙乙" not in main.settings_window.windowTitle()


def test_companion_log_lines_carry_her_name(make_main, two_settings, wait_until, caplog):
    main = make_main(two_settings())
    main.companions.call("beta")
    beta = main.companions.companion
    beta.runner.set_provider(ScriptedProvider(decision(say("[测试] 嗯"))))
    with caplog.at_level(logging.INFO, logger="ati"):
        send(beta, "[测试] 在吗")
        assert wait_until(lambda: len(beta.conversation.finished_turns()) == 1 and settled(beta))
    agent_lines = [record.getMessage() for record in caplog.records if record.name == "ati.agent"]
    assert agent_lines and all(line.startswith("【乙乙】") for line in agent_lines)


def test_persona_page_calls_and_sends_back(make_main, two_settings, qapp):
    main = make_main(two_settings())
    main.open_settings()
    page: PersonaPage = main.persona_page
    for row in range(page.list.count()):
        if page.list.item(row).data(0x0100) == "beta":
            page.list.setCurrentRow(row)
    assert page.call_button.isEnabled() and not page.send_back_button.isEnabled()
    page.call_selected()
    assert main.companions.character_id == "beta"
    texts = {page.list.item(row).data(0x0100): page.list.item(row).text() for row in range(page.list.count())}
    assert "也在" in texts["beta"] and "正在用" in texts["alpha"]
    assert page.send_back_button.isEnabled()
    page.send_back()
    assert main.companions.companion is None and not page.send_back_button.isEnabled()
