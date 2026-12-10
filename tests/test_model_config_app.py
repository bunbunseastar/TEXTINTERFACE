"""「模型配置」接进整个程序之后：保存的选择立刻生效、缺密钥时也能打开界面、面板分页、启动文件。

进程内测试用的是测试后端或本机模拟的模型服务；子进程测试通过 main.py 和启动器走完整流程。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fake_llm_server import openai_reply
from test_app_smoke import (  # noqa: F401 - make_app 是测试夹具
    display_text,
    make_app,
    make_settings,
    read_log,
    run_main,
    send,
    settled,
    two_backends,
)
from test_launcher import run_launcher, wait_for_log

from ati.app import (
    EXIT_OK,
    EXIT_PROVIDER_ERROR,
    FALLBACK_BACKEND_NAME,
    MOCK_NOTICE,
    MODEL_CONFIG_APPLIED_NOTICE,
    AtiApplication,
    parse_args,
)
from ati.dev.action_panel import ACTION_PAGE_TITLE
from ati.llm import LLMProviderError
from ati.llm.mock_provider import MOCK_TAG
from ati.settings import ModelsConfig, ProviderConfig, SettingsManager
from ati.settings.model_choices import ModelChoices, ModelChoiceStore
from ati.settings.secrets import SecretStore

KEY = "sk-test-0123456789abcdef"


def needs_key(url: str = "https://api.example.com") -> ModelsConfig:
    """对话选定的后端需要密钥（ATI_TEST_ONLINE_KEY），另外有一个测试后端。"""
    return ModelsConfig(
        active="online",
        providers={
            "online": ProviderConfig(
                type="api", model="online-model", label="某在线服务", base_url=f"{url}/v1",
                api_key_env="ATI_TEST_ONLINE_KEY", timeout_seconds=10,
            ),
            "mock": ProviderConfig(type="mock", model="mock-echo"),
        },
    )


# ---- 面板分页 ----


def test_model_config_is_a_page_of_the_settings_window(make_app, tmp_path):
    app = make_app(make_settings(tmp_path))
    assert app.settings_window is None and app.model_page is None

    app.open_settings()
    tabs = app.settings_window.tabs
    assert app.settings_window.page_titles() == ["模型配置", "自主活动", "人设", "提示词", "记忆", "聊天记录", "她的变化", "上网", "她在学什么", "她的情绪", "运动感知", "她想要的", "电脑", "陪听歌", "屏幕分享", "能力", "运行状态", "对话长度", "启动与退出"]
    assert tabs.currentIndex() == 0

    app.open_dev_panel()  # 开发者模式：「动作测试」加在最前面
    assert app.settings_window.page_titles() == [ACTION_PAGE_TITLE, "模型配置", "自主活动", "人设", "提示词", "记忆", "聊天记录", "她的变化", "上网", "她在学什么", "她的情绪", "运动感知", "她想要的", "电脑", "陪听歌", "屏幕分享", "能力", "运行状态", "对话长度", "启动与退出"]
    assert app.settings_window.current_page() is app.action_page

    app.open_model_config()
    assert app.settings_window.current_page() is app.model_page and app.settings_window.isVisible()
    app.open_model_config()  # 重复打开不会再加一页
    assert tabs.count() == 20  # 1.25.0 加了「屏幕分享」；1.20.0 加了「陪听歌」；1.19.0 有一页搬成了附加包（装了才有，见 ati/addons.py）；P18 加了「运动感知」；1.12.5 加了「对话长度」；P17 加了「电脑」；P12 加了「上网」，P13 加了「她在学什么」，P15 加了「她的情绪」，P16 加了「她想要的」
    assert "对话现在使用：mock" in app.model_page.current_label.text()


def test_ctrl_enter_only_runs_actions_on_the_action_page(make_app, tmp_path, wait_until):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app = make_app(make_settings(tmp_path))
    app.open_dev_panel()
    app.open_model_config()
    panel = app.action_page
    panel.editor.setPlainText('{"action": "append_text", "params": {"text": "[测试] 不应该出现"}}')
    panel.activateWindow()
    app.model_page.key_edit.setFocus()
    QTest.keyClick(app.model_page.key_edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    wait_until(lambda: False, timeout_ms=200)
    assert "[测试] 不应该出现" not in display_text(app)
    assert "提交第" not in panel.log_view.toPlainText()


def test_model_config_flag():
    assert parse_args(["--model-config"]).model_config is True
    assert parse_args([]).model_config is False


# ---- 保存的选择立刻生效 ----


def test_applying_a_choice_switches_the_backend_and_keeps_the_conversation(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, models=two_backends()))
    changed = []
    app.provider_changed.connect(changed.append)
    send(app, "改配置之前说的话")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))

    app.open_model_config()
    page = app.model_page
    page.select_service("chat", "second")
    assert page.apply_changes() is True

    assert app.provider_name == "second" and app.provider.model == "mock-second"
    assert app.settings.models.chat_provider == "second" and changed == ["second"]
    assert MODEL_CONFIG_APPLIED_NOTICE.format(name="second", model="mock-second") in display_text(app)
    assert len(app.conversation) == 1 and "改配置之前说的话" in display_text(app)
    assert "对话现在使用：second" in page.current_label.text()
    assert ModelChoiceStore(app.settings.data_dir).read() == ModelChoices().with_role("chat", "second")

    send(app, "改配置之后说的话")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 2 and settled(app))
    assert [turn.provider for turn in app.conversation.turns] == ["mock/mock-echo", "mock/mock-second"]


def test_choosing_another_model_of_the_same_service(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, models=two_backends()))
    app.open_model_config()
    app.model_page.set_model("chat", "mock-renamed")
    assert app.model_page.apply_changes() is True
    assert app.provider_name == "mock" and app.provider.model == "mock-renamed"
    assert "mock-renamed" in display_text(app)

    # 没有任何变化时再点一次：不重复提示
    before = display_text(app)
    assert app.model_page.apply_changes() is True
    assert display_text(app) == before


def test_saved_choice_is_used_at_the_next_start(qapp, temp_home: Path):
    manager = SettingsManager(temp_home)
    settings = manager.load()
    ModelChoiceStore(settings.data_dir).write(ModelChoices().with_role("chat", "mock", "mock-chosen-earlier"))

    app = AtiApplication(manager.load(), qapp, use_tray=False)
    try:
        assert app.provider_name == "mock" and app.provider.model == "mock-chosen-earlier"
        assert not (temp_home / "config" / "model_choices.toml").exists()
        original = (temp_home / "config" / "models.toml").read_bytes()
        app.open_model_config()
        app.model_page.set_model("chat", "mock-chosen-now")
        assert app.model_page.apply_changes() is True
        assert (temp_home / "config" / "models.toml").read_bytes() == original  # 手写的配置文件没有被改动
    finally:
        app.shutdown()
    assert SettingsManager(temp_home).load().models.role_model("chat") == "mock-chosen-now"


def test_key_saved_in_the_page_reaches_the_running_backend(make_app, tmp_path, fake_server, wait_until, monkeypatch):
    """启动时缺密钥 → 在界面里填上 → 不用重启，下一条消息就由真实的网络请求处理。"""
    monkeypatch.delenv("ATI_TEST_ONLINE_KEY", raising=False)
    settings = make_settings(tmp_path, models=needs_key(fake_server.url))
    app = make_app(settings, secrets=SecretStore(tmp_path, environ={}), fallback_to_mock=True)
    assert app.provider.type_name == "mock" and "某在线服务" not in app.describe_backend()

    app.open_model_config()
    page = app.model_page
    assert "注意：模型后端「online」无法使用" in page.current_label.text()
    page.select_provider("online")
    page.key_edit.setText(KEY)
    assert page.save_key() is True

    assert app.provider.type_name == "api" and app.provider_name == "online"
    assert app.startup_problem == "" and "注意" not in page.current_label.text()
    assert KEY not in display_text(app) and KEY not in page.output_text()

    fake_server.add(openai_reply('{"actions": [{"action": "append_text", "params": {"text": "[测试] 来自模型服务"}}]}'))
    send(app, "密钥填好之后的第一句话")
    assert wait_until(lambda: "[测试] 来自模型服务" in display_text(app), timeout_ms=8000)
    assert fake_server.received[-1].headers["authorization"] == f"Bearer {KEY}"


def test_reload_failure_keeps_the_working_backend(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, models=needs_key()), secrets=lambda name: KEY)
    provider = app.provider
    store = ModelChoiceStore(app.settings.data_dir)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("损坏的内容 = = =", encoding="utf-8")
    error = app.reload_models()
    assert error and "无法读取" in error
    assert app.provider is provider and app.provider_name == "online"


# ---- 缺密钥时的启动 ----


def test_missing_key_still_stops_a_normal_start(qapp, tmp_path):
    with pytest.raises(LLMProviderError, match="没有找到密钥"):
        AtiApplication(make_settings(tmp_path, models=needs_key()), qapp, use_tray=False, secrets=lambda name: None)


def test_fallback_start_uses_the_test_backend_and_says_so(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, models=needs_key()), secrets=lambda name: None, fallback_to_mock=True)
    assert app.provider.type_name == "mock" and app.provider_name == "mock"
    assert "模型后端「online」无法使用：没有找到密钥" in app.startup_problem
    shown = display_text(app)
    assert "[错误] 模型后端「online」无法使用" in shown and "这一次先用测试后端运行（不是真实模型）" in shown
    assert MOCK_NOTICE in shown  # 明确标出现在不是真实模型


def test_fallback_without_a_configured_test_backend(make_app, tmp_path):
    models = needs_key()
    models = ModelsConfig(active="online", providers={"online": models.providers["online"]})
    app = make_app(make_settings(tmp_path, models=models), secrets=lambda name: None, fallback_to_mock=True)
    assert app.provider.type_name == "mock" and app.provider_name == FALLBACK_BACKEND_NAME


def test_fallback_is_not_used_when_the_backend_works(make_app, tmp_path):
    app = make_app(make_settings(tmp_path), fallback_to_mock=True)
    assert app.startup_problem == "" and "[错误]" not in display_text(app)


def test_replies_during_fallback_are_marked_as_test_data(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, models=needs_key()), secrets=lambda name: None, fallback_to_mock=True)
    send(app, "这时候说的话")
    assert wait_until(lambda: f"{MOCK_TAG} #1 回显：这时候说的话" in display_text(app))


# ---- 托盘 ----


def test_tray_has_model_config_and_follows_saved_choices(qapp, tmp_path, monkeypatch):
    from ati.body.terminal import TrayController

    monkeypatch.setattr(TrayController, "is_available", staticmethod(lambda: True))
    app = AtiApplication(make_settings(tmp_path, models=two_backends()), qapp)
    try:
        app.start()
        entries = {action.text(): action for action in app.tray.menu.actions()}
        assert "模型配置" in entries
        entries["模型配置"].trigger()
        assert app.settings_window is not None and app.settings_window.current_page() is app.model_page

        app.model_page.select_service("chat", "second")
        app.model_page.set_model("chat", "mock-third")
        assert app.model_page.apply_changes() is True
        actions = app._backend_group.actions()
        assert [action.data() for action in actions] == ["mock", "second"]
        assert [action.isChecked() for action in actions] == [False, True]
        assert "mock-third" in actions[1].text()  # 菜单上显示的是现在选的模型

        actions[0].trigger()  # 托盘里的临时切换照旧可用
        assert app.provider_name == "mock"
    finally:
        app.shutdown()


# ---- 子进程：完整的启动流程 ----


def use_backend_without_key(home: Path) -> None:
    path = home / "config" / "models.toml"
    text = path.read_text(encoding="utf-8")
    assert 'active = "mock"' in text
    path.write_text(text.replace('active = "mock"', 'active = "online"'), encoding="utf-8")


def test_main_with_model_config(project_root: Path, temp_home: Path):
    result = run_main(project_root, temp_home, "--model-config", "--smoke-test")
    assert result.returncode == EXIT_OK, result.stderr
    log_text = read_log(temp_home)
    assert "「模型配置」已打开" in log_text and "Traceback" not in log_text and "CRITICAL" not in log_text


def test_main_with_model_config_starts_even_without_a_key(project_root: Path, temp_home: Path):
    use_backend_without_key(temp_home)
    assert run_main(project_root, temp_home, "--smoke-test").returncode == EXIT_PROVIDER_ERROR  # 平时照旧报错退出

    result = run_main(project_root, temp_home, "--model-config", "--smoke-test")
    assert result.returncode == EXIT_OK, result.stderr
    log_text = read_log(temp_home)
    assert "模型后端「online」无法使用" in log_text and "临时改用测试后端" in log_text
    assert "「模型配置」已打开" in log_text


def test_main_uses_choices_saved_by_the_page(project_root: Path, temp_home: Path):
    settings = SettingsManager(temp_home).load()
    ModelChoiceStore(settings.data_dir).write(ModelChoices().with_role("chat", "mock", "mock-from-page"))
    result = run_main(project_root, temp_home, "--smoke-test")
    assert result.returncode == EXIT_OK, result.stderr
    assert "mock-from-page" in read_log(temp_home)

    check = run_main(project_root, temp_home, "--check-model")
    assert check.returncode == EXIT_OK and "mock-from-page" in check.stdout


def test_main_reports_unusable_saved_choices(project_root: Path, temp_home: Path):
    settings = SettingsManager(temp_home).load()
    store = ModelChoiceStore(settings.data_dir)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text('[roles.chat]\nprovider = "removed-backend"\n', encoding="utf-8")
    result = run_main(project_root, temp_home, "--smoke-test")
    assert result.returncode != EXIT_OK
    log_text = read_log(temp_home)
    assert "配置加载失败" in log_text and "model_choices.toml" in log_text and "可以删除这个文件" in log_text


# ---- 启动文件 ----


def test_model_config_cmd_opens_the_page(project_root: Path):
    text = (project_root / "模型配置.cmd").read_text(encoding="ascii")
    lines = [line for line in text.splitlines() if "launcher.py" in line and not line.startswith("rem")]
    assert len(lines) == 3 and all(line.endswith("launcher.py start --model-config") for line in lines)


def test_start_with_model_config_through_the_launcher(project_root: Path, temp_home: Path):
    use_backend_without_key(temp_home)
    result = run_launcher(project_root, "start", "--model-config", "--smoke-test", ATI_HOME=str(temp_home))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[出错]" not in result.stdout
    assert "「模型配置」已打开" in wait_for_log(temp_home, "「模型配置」已打开")
