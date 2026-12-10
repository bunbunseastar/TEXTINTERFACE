"""整体流程：启动、用户输入 → 模型后端 → 动作系统 → 逐字输出、切换后端、关闭与退出。

进程内测试把各部分组装起来检查行为；子进程测试通过 main.py 走完整的启动 → 退出流程。
这里的「模型」是 Mock 测试后端，或者本机模拟的模型服务（见 fake_llm_server.py）：
检查的是程序的线路是否正确，不是模型本身的表现。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from agent_rig import ScriptedProvider, act, decision, say
from fake_llm_server import anthropic_reply, ollama_reply, openai_reply
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from ati.actions import ACTION_NAMES
from ati.app import (
    BACKEND_SWITCH_FAILED_NOTICE,
    BACKEND_SWITCHED_NOTICE,
    EXIT_CHARACTER_ERROR,
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    EXIT_PROVIDER_ERROR,
    MOCK_NOTICE,
    MODEL_ERROR_NOTICE,
    PAUSE_CANCELLED_NOTICE,
    PAUSED_NOTICE,
    AtiApplication,
    parse_args,
)
from ati.core import CharacterError
from ati.dev.action_panel import ACTION_PAGE_TITLE
from ati.llm import LLMProviderError
from ati.llm.mock_provider import MOCK_TAG
from ati.settings import (
    AgentSection,
    AppConfig,
    AutonomySection,
    ModelsConfig,
    PermissionsConfig,
    ProviderConfig,
    Settings,
    TypingSection,
)
from ati.settings.manager import ConfigError, PathsSection

PROJECT_ROOT = Path(__file__).resolve().parent.parent
#: 这里的测试检查用户消息的线路，所以默认不自主唤醒（自主活动见 test_autonomy_app.py）
NO_AUTONOMY = AutonomySection(enabled=False, wake_on_start=False)
#: 进程内测试读取真实的 characters/ 和 prompts/（只读取，不修改）
REAL_PATHS = PathsSection(
    characters_dir=str(PROJECT_ROOT / "characters"),
    prompts_dir=str(PROJECT_ROOT / "prompts"),
)
ALLOW_ALL = PermissionsConfig(actions={name: True for name in ACTION_NAMES})

UNICODE_SAMPLE = "中文 English :) (｡･ω･｡) ¯\\_(ツ)_/¯ 😀"
TEST_KEY = "sk-test-0123456789abcdefghij"


def run_main(project_root: Path, home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, ATI_HOME=str(home), QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
    return subprocess.run(
        [sys.executable, str(project_root / "main.py"), *args],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def make_settings(
    tmp_path: Path,
    *,
    permissions: PermissionsConfig = ALLOW_ALL,
    chars_per_second: float = 2000,
    models: ModelsConfig | None = None,
    paths: PathsSection = REAL_PATHS,
    autonomy: AutonomySection = NO_AUTONOMY,
    **provider_options,
) -> Settings:
    return Settings(
        root=tmp_path,
        app=AppConfig(
            typing=TypingSection(chars_per_second=chars_per_second),
            agent=AgentSection(retry_backoff_seconds=0.0, reply_delay_seconds=0.0),
            paths=paths,
            autonomy=autonomy,
        ),
        models=models or ModelsConfig(providers={"mock": ProviderConfig(type="mock", **provider_options)}),
        permissions=permissions,
    )


@pytest.fixture
def make_app(qapp):
    """创建并启动程序，测试结束后关闭。"""
    created: list[AtiApplication] = []

    def _make(settings: Settings, **kwargs) -> AtiApplication:
        app = AtiApplication(settings, qapp, use_tray=False, **kwargs)
        created.append(app)
        app.start()
        qapp.processEvents()
        return app

    yield _make
    for app in created:
        app.shutdown()
    qapp.processEvents()


@pytest.fixture
def application(make_app, tmp_path):
    return make_app(make_settings(tmp_path))


def send(application: AtiApplication, text: str) -> None:
    application.body.window.input.setPlainText(text)
    QTest.keyClick(application.body.window.input, Qt.Key.Key_Return)


def display_text(application: AtiApplication) -> str:
    return application.body.window.display.plain_text()


def settled(application: AtiApplication) -> bool:
    return (
        application.agent.state == "idle"
        and application.agent.pending_messages == 0
        and not application.executor.is_busy
    )


# ---- 进程内：Mock 测试后端 ----


def test_parse_args_defaults():
    args = parse_args([])
    assert args.smoke_test is False and args.auto_quit_ms == 0
    assert args.provider is None and args.check_model is False


def test_parse_args_model_flags():
    args = parse_args(["--provider", "ollama", "--check-model"])
    assert args.provider == "ollama" and args.check_model is True


def test_start_shows_window_with_mock_notice(application):
    window = application.body.window
    assert window.isVisible()
    assert (window.width(), window.height()) == (360, 240)
    assert window.windowTitle() == "Augustine"
    assert display_text(application) == MOCK_NOTICE
    assert MOCK_NOTICE.startswith(MOCK_TAG)  # 明确标出这是测试后端，不是角色在说话


def test_character_and_prompts_are_loaded_from_the_user_files(application):
    identity = (PROJECT_ROOT / "characters" / "example" / "identity.md").read_text(encoding="utf-8").strip()

    system = application.context_builder.build_system()

    assert application.character.character_id == "example"
    # 核心人格放在最开头，后面接内置的规则（称呼换成人设里写的）
    assert system.startswith(identity)
    assert "## 像真人发消息" in system and "阿青" in system and "{user_name}" not in system
    assert "核心人格（identity.md）" not in system  # 不在角色资料里再附一遍


def test_user_message_is_echoed_by_mock_and_typed_out(application, wait_until):
    send(application, UNICODE_SAMPLE)

    expected = f"{MOCK_NOTICE}\n> {UNICODE_SAMPLE}\n{MOCK_TAG} #1 回显：{UNICODE_SAMPLE}"
    assert wait_until(lambda: display_text(application) == expected), display_text(application)


def test_multiline_message_roundtrip(application, wait_until):
    send(application, "第一行\n第二行")

    expected_tail = f"> 第一行\n  第二行\n{MOCK_TAG} #1 回显：第一行\n第二行"
    assert wait_until(lambda: display_text(application).endswith(expected_tail)), display_text(application)


def test_rapid_messages_are_all_answered_without_piling_up_model_calls(make_app, tmp_path, wait_until):
    """连续快速发送：每条输入立即显示；等待模型期间攒下的消息合并成一次事件，一条都不丢。"""
    app = make_app(make_settings(tmp_path, latency_ms=200))
    messages = [f"快速输入 {index}" for index in range(40)]

    for message in messages:
        send(app, message)

    assert all(f"> {message}" in display_text(app) for message in messages)  # 输入不用等模型
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 2 and settled(app), timeout_ms=15000)
    assert app.provider.call_count == 2  # 不是 40 次
    turns = app.conversation.turns
    assert turns[0].texts == ("快速输入 0",) and turns[1].texts == tuple(messages[1:])
    text = display_text(app)
    assert f"{MOCK_TAG} #1 回显：快速输入 0" in text
    reply = text[text.index(f"{MOCK_TAG} #2 回显：") :]
    positions = [reply.index(message) for message in messages[1:]]
    assert positions == sorted(positions)  # 第二次的回应里按发送顺序包含其余每一条


def test_long_message_roundtrip(application, wait_until):
    long_text = "长文本 long text (｡･ω･｡) " * 200  # 约 4000 个字符
    send(application, long_text)

    echo = f"{MOCK_TAG} #1 回显：{long_text.rstrip()}"
    assert wait_until(lambda: display_text(application).endswith(echo), timeout_ms=20000)


def test_window_stays_responsive_while_mock_is_slow(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, latency_ms=500))

    send(app, "慢速后端")
    # 等待模型期间，用户仍然可以继续输入，输入立即显示
    send(app, "等待中的第二条")

    assert "> 等待中的第二条" in display_text(app)
    assert MOCK_TAG + " #1" not in display_text(app)
    assert wait_until(lambda: display_text(app).count("回显：") == 2, timeout_ms=5000)


def test_model_failure_shows_notice_not_fake_reply(application, wait_until):
    application.runner.set_provider(
        ScriptedProvider(LLMProviderError("[测试] 服务内部细节-XYZ", kind="http", status=500))
    )

    send(application, "这次模型会失败")

    assert wait_until(lambda: MODEL_ERROR_NOTICE in display_text(application))
    assert wait_until(lambda: settled(application))
    text = display_text(application)
    assert text == f"{MOCK_NOTICE}\n> 这次模型会失败\n{MODEL_ERROR_NOTICE}"  # 只有程序提示，没有任何「回复」
    assert "细节-XYZ" not in text


# ---- 进程内：文字输出经过动作系统 ----


def test_mock_reply_is_a_type_text_action(application, wait_until):
    results = []
    application.executor.action_finished.connect(results.append)

    send(application, "经过动作系统")

    assert wait_until(lambda: len(results) == 1)
    assert (results[0].action, results[0].status) == ("type_text", "ok")
    assert MOCK_TAG + " #1 回显：经过动作系统" in display_text(application)


def test_model_controls_the_window_only_through_actions(application, wait_until):
    """模型返回文字和窗口动作：全部经过动作系统执行，原始 JSON 不会出现在窗口里。"""
    application.runner.set_provider(
        ScriptedProvider(
            "<think>内部推理-AAA</think>"
            + decision(
                say("[测试] 模型输出的文字"),
                act("resize_window", width=500, height=320),
                act("set_font_size", size=22),
                act("run_shell", cmd="dir"),
            ),
            decision(
                say("[测试] 模型输出的文字"),
                act("resize_window", width=500, height=320),
                act("set_font_size", size=22),
            ),
        )
    )

    send(application, "x")

    assert wait_until(lambda: len(application.conversation.finished_turns()) == 1 and settled(application))
    state = application.body.observe()
    assert (state.window.width, state.window.height, state.font_size) == (500, 320, 22)
    text = display_text(application)
    assert text.endswith("> x\n[测试] 模型输出的文字")
    assert "actions" not in text and "内部推理" not in text and "run_shell" not in text
    assert len(application.runner.provider.requests) == 2  # 第一次的输出里有不存在的动作，被要求改正


def test_denied_output_is_reported_not_faked(make_app, tmp_path, wait_until):
    """type_text 被禁止时，窗口里只能出现程序提示，不能出现任何回复。"""
    permissions = PermissionsConfig(actions={name: name != "type_text" for name in ACTION_NAMES})
    app = make_app(make_settings(tmp_path, permissions=permissions))

    send(app, "这条不会有回复")

    assert wait_until(lambda: "[未执行]" in display_text(app))
    assert "回显：" not in display_text(app)


def test_default_permissions_allow_nothing(make_app, tmp_path, wait_until):
    """没有权限配置时一律禁止：不会因为缺少配置而放开。"""
    settings = Settings(
        root=tmp_path,
        app=AppConfig(typing=TypingSection(chars_per_second=2000), paths=REAL_PATHS),
        models=ModelsConfig(),
    )
    app = make_app(settings)

    send(app, "默认什么都不允许")

    assert wait_until(lambda: "[未执行]" in display_text(app))
    assert "回显：" not in display_text(app)


def test_message_while_paused_calls_no_model(application, wait_until):
    application.body.set_paused(True)

    send(application, "暂停时发送")

    assert PAUSED_NOTICE in display_text(application)
    application.body.set_paused(False)
    send(application, "恢复后发送")
    # 暂停期间没有调用模型，所以恢复后的第一条回复编号仍然是 #1
    assert wait_until(lambda: MOCK_TAG + " #1 回显：恢复后发送" in display_text(application))
    assert "回显：暂停时发送" not in display_text(application)


def test_pause_cancels_unfinished_output(make_app, tmp_path, wait_until, qapp):
    app = make_app(make_settings(tmp_path, chars_per_second=20))
    send(app, "一段足够长的文字，用来在输出到一半的时候暂停" * 3)
    assert wait_until(lambda: app.body.observe().typing)

    app.body.set_paused(True)

    assert app.executor.pending_count == 0
    assert app.body.observe().pending_outputs == 0
    assert PAUSE_CANCELLED_NOTICE in display_text(app)
    shown = display_text(app)
    app.body.set_paused(False)
    qapp.processEvents()
    QTest.qWait(150)
    assert display_text(app) == shown, "取消暂停后，被取消的输出不应继续"


def test_reply_arriving_during_pause_is_not_typed(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, latency_ms=200))
    send(app, "回复到达前暂停")

    app.body.set_paused(True)

    assert wait_until(lambda: display_text(app).count("[已暂停]") >= 1)
    wait_until(lambda: False, timeout_ms=400)
    assert "回显：" not in display_text(app)


def test_shutdown_cancels_pending_actions(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, chars_per_second=5))
    results = []
    app.executor.action_finished.connect(results.append)
    app.executor.submit([
        {"action": "type_text", "params": {"text": "退出时还没输出完的文字"}},
        {"action": "wait", "params": {"seconds": 30}},
    ])
    assert wait_until(lambda: app.body.observe().typing)

    app.shutdown()

    assert [result.code for result in results] == ["cancelled_by_shutdown"] * 2
    assert app.executor.is_closed and app.executor.pending_count == 0
    assert app.body.observe().pending_outputs == 0


def test_shutdown_while_waiting_for_the_model(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, latency_ms=400))
    send(app, "退出时模型还没有返回")
    assert app.agent.state == "thinking"

    app.shutdown()
    wait_until(lambda: False, timeout_ms=600)

    assert "回显：" not in display_text(app)


# ---- 进程内：开发者面板 ----


def test_settings_window_opens_and_closes_with_app(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    assert app.settings_window is None  # 平时不创建

    app.open_settings()
    app.open_settings()  # 重复打开只是把它带到前面

    window = app.settings_window
    assert window is not None and window.isVisible()
    assert ACTION_PAGE_TITLE not in window.page_titles()  # 「动作测试」只在开发者模式里有
    assert app.action_page is None
    app.shutdown()
    assert not window.isVisible()


def test_dev_mode_adds_the_action_page_to_the_settings_window(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    app.open_settings()
    window = app.settings_window
    app.open_dev_panel()
    app.open_dev_panel()  # 重复打开不会再加一页

    assert app.settings_window is window  # 同一个窗口，不会有两套界面
    titles = window.page_titles()
    assert titles[0] == ACTION_PAGE_TITLE and titles.count(ACTION_PAGE_TITLE) == 1
    assert window.current_page() is app.action_page
    app.shutdown()
    assert not window.isVisible() and not app.action_page._refresh_timer.isActive()


def test_settings_is_always_in_the_tray_menu(qapp, tmp_path, monkeypatch):
    from ati.body.terminal import TrayController

    monkeypatch.setattr(TrayController, "is_available", staticmethod(lambda: True))
    app = AtiApplication(make_settings(tmp_path), qapp)
    try:
        entries = {action.text(): action for action in app.tray.menu.actions()}
        assert "设置" in entries and "动作测试" not in entries
        entries["设置"].trigger()
        assert app.settings_window is not None and app.settings_window.isVisible()
        app.open_dev_panel()
        assert "动作测试" in {action.text() for action in app.tray.menu.actions()}
    finally:
        app.shutdown()


def test_dev_panel_shows_what_the_model_returned(application, wait_until):
    """模型的原始输出只出现在开发者面板里，不出现在角色窗口里。"""
    application.open_dev_panel()
    panel = application.action_page

    send(application, "给面板看的消息")

    assert wait_until(lambda: "第 1 轮结束" in panel.log_view.toPlainText())
    panel_log = panel.log_view.toPlainText()
    assert "══ 第 1 轮开始：user_message（1 条用户消息）→ 调用模型 ══" in panel_log
    assert '[模型原始输出] {"actions"' in panel_log
    assert '{"actions"' not in display_text(application)
    assert "已进行 1 轮" in panel.agent_label.text() and "mock" in panel.agent_label.text()


def test_dev_panel_flag():
    assert parse_args(["--dev-panel"]).dev_panel is True
    assert parse_args([]).dev_panel is False


# ---- 进程内：模型后端的创建与切换 ----


def two_backends(**second) -> ModelsConfig:
    return ModelsConfig(
        active="mock",
        providers={
            "mock": ProviderConfig(type="mock"),
            "second": ProviderConfig(**{"type": "mock", "model": "mock-second", **second}),
        },
    )


def test_unknown_backend_type_raises(qapp, tmp_path):
    models = ModelsConfig(active="x", providers={"x": ProviderConfig(type="telepathy")})
    with pytest.raises(LLMProviderError, match="未知的模型后端类型"):
        AtiApplication(make_settings(tmp_path, models=models), qapp, use_tray=False)


def test_online_backend_without_a_key_is_refused(qapp, tmp_path):
    models = ModelsConfig(
        active="online",
        providers={
            "online": ProviderConfig(
                type="api", model="m", base_url="https://api.example.com/v1", api_key_env="ATI_TEST_KEY"
            )
        },
    )
    with pytest.raises(LLMProviderError, match="没有找到密钥"):
        AtiApplication(make_settings(tmp_path, models=models), qapp, use_tray=False, secrets=lambda name: None)


def test_provider_name_overrides_the_active_backend(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, models=two_backends()), provider_name="second")

    assert app.provider_name == "second" and app.provider.model == "mock-second"
    assert "second（mock / mock-second" in app.describe_backend()


def test_missing_character_and_prompts_are_reported(qapp, tmp_path, make_character):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(CharacterError):
        AtiApplication(
            make_settings(tmp_path, paths=PathsSection(characters_dir=str(empty), prompts_dir=REAL_PATHS.prompts_dir)),
            qapp,
            use_tray=False,
        )
    # 提示词文件夹是空的：用内置的规则，照常启动
    app = AtiApplication(
        make_settings(tmp_path, paths=PathsSection(characters_dir=REAL_PATHS.characters_dir, prompts_dir=str(empty))),
        qapp,
        use_tray=False,
    )
    app.shutdown()
    # 人设里没有核心人格：报错，而不是让她不知道自己是谁
    characters = tmp_path / "characters"
    shutil.copytree(PROJECT_ROOT / "characters", characters)
    (characters / "example" / "identity.md").unlink()
    with pytest.raises(ConfigError, match="identity.md"):
        AtiApplication(
            make_settings(tmp_path, paths=PathsSection(characters_dir=str(characters), prompts_dir=str(empty))),
            qapp,
            use_tray=False,
        )


def test_switching_backend_keeps_conversation_and_character(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, models=two_backends()))
    changed = []
    app.provider_changed.connect(changed.append)
    system_before = app.context_builder.build_system()
    send(app, "切换之前说的话")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))

    assert app.switch_provider("second") is True

    assert changed == ["second"] and app.provider_name == "second"
    assert BACKEND_SWITCHED_NOTICE.format(name="second") in display_text(app)
    assert len(app.conversation) == 1  # 对话没有被清除
    assert app.context_builder.build_system() == system_before  # 角色资料没有变化
    assert "切换之前说的话" in display_text(app)  # 窗口里已有的文字也还在

    send(app, "切换之后说的话")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 2 and settled(app))
    assert [turn.provider for turn in app.conversation.turns] == ["mock/mock-echo", "mock/mock-second"]
    # 新后端收到的上下文里有切换之前的对话；它是新建的，所以回复编号从 #1 开始
    assert f"{MOCK_TAG} #1 回显：切换之后说的话" in display_text(app)


def test_new_backend_receives_the_earlier_conversation(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path))
    send(app, "[测试] 早先的消息")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))

    replacement = ScriptedProvider()
    app.runner.set_provider(replacement)
    send(app, "[测试] 后来的消息")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 2)

    context = "\n".join(message.content for message in replacement.requests[0].messages)
    assert "[测试] 早先的消息" in context and f"{MOCK_TAG} #1 回显：[测试] 早先的消息" in context


def test_failed_switch_keeps_the_current_backend(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, models=two_backends(latency_ms=-5)))
    old_provider = app.provider

    assert app.switch_provider("second") is False
    assert app.switch_provider("没有这个后端") is False

    assert app.provider is old_provider and app.provider_name == "mock"
    assert BACKEND_SWITCH_FAILED_NOTICE.split("「")[0] in display_text(app)
    send(app, "原来的后端仍然可用")
    assert wait_until(lambda: f"{MOCK_TAG} #1 回显：原来的后端仍然可用" in display_text(app))


def test_tray_menu_lists_backends_and_switches_between_them(qapp, tmp_path, monkeypatch):
    """托盘右键菜单里的「模型后端」：列出配置的全部后端，点一下就切换，勾选跟着变。"""
    from ati.body.terminal import TrayController

    monkeypatch.setattr(TrayController, "is_available", staticmethod(lambda: True))
    models = two_backends()
    broken = ProviderConfig(type="api", model="m", base_url="https://api.example.com/v1", api_key_env="ATI_NOT_SET")
    models = ModelsConfig(active="mock", providers={**models.providers, "broken": broken})
    app = AtiApplication(make_settings(tmp_path, models=models), qapp, secrets=lambda name: None)
    try:
        app.start()
        actions = app._backend_group.actions()
        assert [action.data() for action in actions] == ["mock", "second", "broken"]
        assert [action.isChecked() for action in actions] == [True, False, False]
        assert "mock-second" in actions[1].text()

        actions[1].trigger()

        assert app.provider_name == "second"
        assert [action.isChecked() for action in actions] == [False, True, False]

        actions[2].trigger()  # 这个后端没有密钥，切换失败

        assert app.provider_name == "second"
        assert [action.isChecked() for action in actions] == [False, True, False]  # 勾选回到实际在用的后端
        assert "无法切换到模型后端「broken」" in display_text(app)
    finally:
        app.shutdown()
        qapp.processEvents()


def test_switching_to_the_same_backend_does_nothing(application):
    provider = application.provider
    assert application.switch_provider("mock") is True
    assert application.provider is provider and display_text(application) == MOCK_NOTICE


# ---- 进程内：经过真实的网络请求（本机模拟的模型服务）----

MODEL_DECISION = decision(
    say("[测试] 模型服务返回的文字"),
    act("resize_window", width=540, height=330),
    act("set_text_color", color="#88ccff"),
)


def http_models(kind: str, url: str) -> ModelsConfig:
    if kind == "ollama":
        config = ProviderConfig(type="ollama", model="test-model", base_url=url, timeout_seconds=10)
    elif kind == "anthropic":
        config = ProviderConfig(
            type="anthropic", model="test-model", base_url=url, api_key_env="ATI_TEST_KEY", timeout_seconds=10
        )
    else:
        config = ProviderConfig(
            type="api",
            model="test-model",
            base_url=url + "/v1",
            api_key_env="ATI_TEST_KEY",
            timeout_seconds=10,
            use_system_proxy=False,
        )
    return ModelsConfig(active="real", providers={"real": config})


@pytest.mark.parametrize("kind", ["ollama", "api", "anthropic"])
def test_full_path_through_an_http_backend(make_app, tmp_path, wait_until, fake_server, caplog, kind):
    """用户输入 → HTTP 请求 → 模型服务的应答 → 文字和两种窗口动作，全程走真实的网络代码。"""
    reply = {"ollama": ollama_reply, "api": openai_reply, "anthropic": anthropic_reply}[kind]
    fake_server.add(reply("<think>不给用户看的推理</think>\n" + MODEL_DECISION))
    caplog.set_level("DEBUG")
    app = make_app(
        make_settings(tmp_path, models=http_models(kind, fake_server.url)),
        secrets=lambda name: TEST_KEY if name == "ATI_TEST_KEY" else None,
    )
    assert display_text(app) == ""  # 不是 Mock 后端：没有 [mock] 提示

    send(app, "[测试] 发给模型服务的消息")

    # 第一次使用 Claude 接口的程序库时，它要先做几秒初始化（和机器有关），所以多等一会儿
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app), timeout_ms=20000)
    assert display_text(app) == "> [测试] 发给模型服务的消息\n[测试] 模型服务返回的文字"
    state = app.body.observe()
    assert (state.window.width, state.window.height) == (540, 330)
    assert state.text_color == "#88ccff"

    received = fake_server.received[0]
    assert received.path == {"ollama": "/api/chat", "api": "/v1/chat/completions", "anthropic": "/v1/messages"}[kind]
    messages = received.body["messages"]
    identity = (PROJECT_ROOT / "characters" / "example" / "identity.md").read_text(encoding="utf-8").strip()
    if kind == "anthropic":
        # Claude 接口：系统提示词（含角色资料）单独放在 system 里，并带缓存标记
        system = received.body["system"]
        assert identity in system[0]["text"] and system[0]["cache_control"] == {"type": "ephemeral"}
        assert [message["role"] for message in messages] == ["user"]
        assert received.headers["x-api-key"] == TEST_KEY
        offered = received.body["output_config"]["format"]["schema"]["properties"]["actions"]["items"]["anyOf"]
        assert len(offered) == 14  # ALLOW_ALL 只允许 14 个身体动作
    else:
        assert messages[0]["role"] == "system" and identity in messages[0]["content"]
    assert messages[-1]["role"] == "user" and "[测试] 发给模型服务的消息" in messages[-1]["content"]
    assert "身体状态" in messages[-1]["content"]
    if kind == "api":
        assert received.headers["authorization"] == f"Bearer {TEST_KEY}"
    assert TEST_KEY not in caplog.text  # 密钥不进日志
    assert TEST_KEY not in json.dumps(received.body, ensure_ascii=False)  # 也不会被放进给模型的内容里


def test_unreachable_model_service_is_reported_and_retries_stop(make_app, tmp_path, wait_until, fake_server):
    fake_server.default = fake_server.default.__class__(503, {"error": "[测试] 服务暂时不可用"})
    app = make_app(make_settings(tmp_path, models=http_models("ollama", fake_server.url)))

    send(app, "x")

    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app), timeout_ms=10000)
    wait_until(lambda: False, timeout_ms=300)
    assert len(fake_server.received) == 3  # 第一次 + 两次重试，然后停止
    assert display_text(app) == f"> x\n{MODEL_ERROR_NOTICE}"


# ---- 进程内：关闭与退出 ----


def test_close_without_tray_quits(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    assert app.body.window.close_to_tray is False

    app.body.window.close()  # 没有托盘时，关闭窗口就是退出

    assert app._shut_down is True
    assert not app.body.window.isVisible()


def test_shutdown_cancels_everything_and_is_repeatable(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, chars_per_second=5))
    app.body.type_text("这段文字输出到一半时程序退出")
    assert wait_until(lambda: app.body.observe().typing)

    app.shutdown()
    app.shutdown()

    state = app.body.observe()
    assert state.pending_outputs == 0 and state.window.visible is False
    with pytest.raises(RuntimeError):
        app.runner.submit(None)  # 模型调用已停止接收请求


def test_quit_ends_event_loop_even_when_paused_and_typing(make_app, tmp_path, qapp):
    """用户要求退出时，暂停状态和未完成的输出都不能阻止退出。"""
    from PySide6.QtCore import QTimer

    app = make_app(make_settings(tmp_path, chars_per_second=1))
    app.body.type_text("很慢很慢的输出" * 50)
    app.body.set_paused(True)

    QTimer.singleShot(50, app.quit)
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(lambda: qapp.exit(99))
    watchdog.start(5000)

    assert qapp.exec() == EXIT_OK
    watchdog.stop()


def test_quit_ends_event_loop_while_the_model_is_thinking(make_app, tmp_path, qapp):
    """模型迟迟不返回时，退出同样不能被拖住。"""
    from PySide6.QtCore import QTimer

    app = make_app(make_settings(tmp_path, latency_ms=30000))
    send(app, "模型要想很久")

    QTimer.singleShot(50, app.quit)
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(lambda: qapp.exit(99))
    watchdog.start(5000)

    assert qapp.exec() == EXIT_OK
    watchdog.stop()


# ---- 子进程：真实入口 ----


def read_log(home: Path) -> str:
    return (home / "data" / "logs" / "ati.log").read_text(encoding="utf-8")


def test_main_starts_and_exits_cleanly(project_root: Path, temp_home: Path):
    result = run_main(project_root, temp_home, "--smoke-test")

    assert result.returncode == EXIT_OK, result.stderr
    log_text = read_log(temp_home)
    assert "启动" in log_text
    assert "窗口已显示" in log_text and "mock / mock-echo" in log_text
    assert "程序正常退出，退出码 0" in log_text
    assert "Traceback" not in log_text and "CRITICAL" not in log_text


def test_main_reports_broken_config(project_root: Path, temp_home: Path):
    (temp_home / "config" / "app.toml").write_text("[window]\nwidth = -1\n", encoding="utf-8")

    result = run_main(project_root, temp_home, "--smoke-test")

    assert result.returncode == EXIT_CONFIG_ERROR
    log_text = read_log(temp_home)
    assert "配置加载失败" in log_text and "window.width" in log_text


def test_main_refuses_unknown_backend_type(project_root: Path, temp_home: Path):
    (temp_home / "config" / "models.toml").write_text(
        'active = "x"\n\n[providers.x]\ntype = "telepathy"\n', encoding="utf-8"
    )

    result = run_main(project_root, temp_home, "--smoke-test")

    assert result.returncode == EXIT_PROVIDER_ERROR
    assert "模型后端创建失败" in read_log(temp_home)


def test_main_refuses_a_key_written_in_the_config_file(project_root: Path, temp_home: Path):
    """密钥被直接写进 models.toml 时拒绝启动，而且日志里不能出现这串密钥。"""
    (temp_home / "config" / "models.toml").write_text(
        'active = "x"\n\n[providers.x]\ntype = "api"\nmodel = "m"\n'
        f'base_url = "https://api.example.com/v1"\napi_key = "{TEST_KEY}"\n',
        encoding="utf-8",
    )

    result = run_main(project_root, temp_home, "--smoke-test")

    assert result.returncode == EXIT_PROVIDER_ERROR
    log_text = read_log(temp_home)
    assert "不要把密钥写在 models.toml 里" in log_text
    assert TEST_KEY not in log_text and TEST_KEY not in result.stdout + result.stderr


def test_main_with_provider_flag(project_root: Path, temp_home: Path):
    result = run_main(project_root, temp_home, "--provider", "online", "--smoke-test")

    # 示例配置里的在线后端没有密钥：明确报错，而不是悄悄换成别的后端
    assert result.returncode == EXIT_PROVIDER_ERROR
    assert "没有找到密钥" in read_log(temp_home)

    assert run_main(project_root, temp_home, "--provider", "不存在", "--smoke-test").returncode == EXIT_PROVIDER_ERROR
    assert run_main(project_root, temp_home, "--provider", "mock", "--smoke-test").returncode == EXIT_OK


def test_main_reports_missing_character(project_root: Path, temp_home: Path):
    shutil.rmtree(temp_home / "characters" / "example")

    result = run_main(project_root, temp_home, "--smoke-test")

    assert result.returncode == EXIT_CHARACTER_ERROR
    assert "角色资料加载失败" in read_log(temp_home)


def test_main_reports_missing_prompt(project_root: Path, temp_home: Path):
    # 覆盖内置提示词的文件是空的：报错，不悄悄换回内置的
    (temp_home / "prompts" / "decision.md").write_text("", encoding="utf-8")

    result = run_main(project_root, temp_home, "--smoke-test")

    assert result.returncode == EXIT_CONFIG_ERROR
    assert "decision.md" in read_log(temp_home)


def test_main_with_dev_panel(project_root: Path, temp_home: Path):
    result = run_main(project_root, temp_home, "--dev-panel", "--smoke-test")

    assert result.returncode == EXIT_OK, result.stderr
    log_text = read_log(temp_home)
    assert "「动作测试」页已加入「设置」窗口" in log_text
    assert "允许的动作 51 个" in log_text  # 1.27.0 加了 talk_to（只有一个角色时她看不到）；1.24.0 加了 control_music；1.23.0 加了 look_up_song、note_song；1.20.0 加了 sway_to_music、stop_swaying；1.15.0 加了 go_to_sleep；P12 加了 web_search、web_read；P13 加了三个学习的动作；P16 加了 pop_out、wiggle、shout、want；P17 加了六个电脑的动作
    assert "Traceback" not in log_text and "CRITICAL" not in log_text


def test_main_reports_missing_permissions_file(project_root: Path, temp_home: Path):
    (temp_home / "config" / "permissions.toml").unlink()

    result = run_main(project_root, temp_home, "--smoke-test")

    assert result.returncode == EXIT_CONFIG_ERROR
    log_text = read_log(temp_home)
    assert "配置加载失败" in log_text and "permissions.toml" in log_text


def test_main_check_model_with_mock(project_root: Path, temp_home: Path):
    result = run_main(project_root, temp_home, "--check-model")

    assert result.returncode == EXIT_OK, result.stdout + result.stderr
    assert "模型后端：mock" in result.stdout
    assert "这是测试后端，不是真实模型" in result.stdout
    assert "这个后端可以使用" in result.stdout
    assert result.stderr.strip() == ""  # 结果只显示一遍，不夹杂日志
    assert "这个后端可以使用" in read_log(temp_home)  # 同时记进了日志文件


def test_main_check_model_reports_failure(project_root: Path, temp_home: Path):
    result = run_main(project_root, temp_home, "--check-model", "--provider", "online")

    assert result.returncode == 5
    assert "[失败] 无法创建这个后端" in result.stdout and "没有找到密钥" in result.stdout
    assert "没有找到密钥" in read_log(temp_home)


def test_version_flag(project_root: Path, temp_home: Path):
    result = run_main(project_root, temp_home, "--version")
    assert result.returncode == 0
    assert result.stdout.startswith("ATI ")
