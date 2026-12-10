"""「模型配置」界面：填密钥、给每项用途选择服务和模型、获取模型列表、测试。

界面在 offscreen 模式下运行。需要联网的操作对着本机模拟的服务进行，不连接任何真实服务。
测试里的密钥都是假的。
"""
from __future__ import annotations

import logging
import tomllib
from pathlib import Path

import pytest
from PySide6.QtWidgets import QLabel
from fake_llm_server import Reply, ollama_tags_reply, openai_embeddings_reply, openai_models_reply, openai_reply

from ati.dev.model_config_page import NOT_SET, UNSAVED_HINT, ModelConfigPage, role_problem
from ati.settings import ModelsConfig, ProviderConfig
from ati.settings.manager import model_role
from ati.settings.model_choices import ModelChoices, ModelChoiceStore
from ati.settings.secrets import SecretStore

KEY = "sk-test-0123456789abcdef"
DECISION = '{"actions": []}'


def base_models(url: str = "http://127.0.0.1:9") -> ModelsConfig:
    return ModelsConfig(
        active="mock",
        providers={
            "mock": ProviderConfig(type="mock", model="mock-echo", label="测试后端"),
            "online": ProviderConfig(
                type="api",
                model="online-default",
                label="某在线服务",
                models=["online-default", "online-big"],
                base_url=f"{url}/v1",
                api_key_env="ONLINE_KEY",
            ),
            "open": ProviderConfig(type="api", model="open-default", base_url=f"{url}/v1"),
            "claude": ProviderConfig(type="anthropic", model="claude-test", base_url=url, api_key_env="CLAUDE_KEY"),
            "local": ProviderConfig(type="ollama", model="local-model", base_url=url),
        },
    )


class Harness:
    def __init__(self, tmp_path: Path, models: ModelsConfig, environ: dict[str, str] | None = None) -> None:
        self.root = tmp_path
        self.store = ModelChoiceStore(tmp_path / "data")
        self.secrets = SecretStore(tmp_path, environ=environ or {})
        self.applied = 0
        self.apply_result: str | None = None
        self.confirm_answer = True
        self.confirmations: list[tuple[str, str]] = []
        self.models = models
        self.page = self.build()

    def build(self) -> ModelConfigPage:
        return ModelConfigPage(
            self.models,
            self.store,
            self.secrets,
            apply=self._apply,
            describe_backend=lambda: "测试用的后端说明",
            problem=lambda: "",
            confirm=self._confirm,
        )

    def _apply(self) -> str | None:
        self.applied += 1
        return self.apply_result

    def _confirm(self, title: str, text: str) -> bool:
        self.confirmations.append((title, text))
        return self.confirm_answer

    def env_text(self) -> str:
        path = self.root / ".env"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def saved(self) -> dict:
        return tomllib.loads(self.store.path.read_text(encoding="utf-8")) if self.store.path.exists() else {}

    def save_key(self, provider: str, value: str = KEY) -> bool:
        self.page.select_provider(provider)
        self.page.key_edit.setText(value)
        return self.page.save_key()

    def items(self, role: str) -> list[str]:
        box = self.page.rows[role].service_box
        return [box.itemText(index) for index in range(box.count())]

    def model_items(self, role: str) -> list[str]:
        box = self.page.rows[role].model_box
        return [box.itemText(index) for index in range(box.count())]


@pytest.fixture
def harness(qapp, tmp_path: Path, fake_server):
    created: list[Harness] = []

    def _make(models: ModelsConfig | None = None, environ: dict[str, str] | None = None) -> Harness:
        instance = Harness(tmp_path, models or base_models(fake_server.url), environ)
        created.append(instance)
        instance.page.show()
        qapp.processEvents()
        return instance

    yield _make
    for instance in created:
        instance.page.shutdown()
        instance.page.close()
        instance.page.deleteLater()
    qapp.processEvents()


# ---- 显示 ----


def test_every_purpose_has_its_own_row(harness):
    h = harness()
    page = h.page
    assert list(page.rows) == ["chat", "memory", "reflection", "embedding", "web", "learning", "vision", "listening"]
    assert page.selection("chat") == ("mock", "mock-echo")  # 没有保存过选择：对话用 models.toml 的 active
    for key in ("memory", "reflection", "embedding"):
        assert page.selection(key) == (None, "")
        assert h.items(key)[0] == NOT_SET
        assert not page.rows[key].model_box.isEnabled() and not page.rows[key].fetch_button.isEnabled()
    assert NOT_SET not in h.items("chat")  # 对话必须选一个
    assert "对话现在使用：测试用的后端说明" in page.current_label.text()


def test_embedding_purpose_is_in_use(harness):
    """P9 起「记忆库向量」真的会用到：不再标「尚未启用」，也可以测试。"""
    page = harness().page
    note = page.rows["embedding"].note_label.text()
    assert "不会被调用" not in note and "还没有开发" not in note and "按意思" in note
    assert all("尚未启用" not in label.text() for label in page.findChildren(QLabel))
    assert "算三句话的向量" in page.rows["embedding"].test_button.toolTip()


def test_embedding_row_only_offers_services_that_can_provide_one(harness):
    h = harness()
    offered = " ".join(h.items("embedding"))
    assert "某在线服务" in offered and "local" in offered and "open" in offered
    assert "claude" not in offered and "测试后端" not in offered  # Claude 接口没有向量模型；mock 不是模型
    with pytest.raises(ValueError, match="不能使用"):
        h.page.select_service("embedding", "claude")
    assert "claude" in " ".join(h.items("chat"))


def test_services_without_a_key_are_marked(harness):
    h = harness()
    marked = [text for text in h.items("chat") if "未填密钥" in text]
    assert len(marked) == 2 and any("某在线服务" in text for text in marked)
    h.page.select_service("chat", "online")
    assert "还没有填密钥" in h.page.rows["chat"].note_label.text()
    h.page.select_service("chat", "open")  # 没有配置密钥变量的服务不需要密钥
    assert "还没有填密钥" not in h.page.rows["chat"].note_label.text()


# ---- 密钥 ----


def test_saving_a_key_writes_env_and_never_shows_it(harness, caplog):
    h = harness()
    page = h.page
    page.select_provider("online")
    assert "还没有填" in page.key_status.text() and "ONLINE_KEY" in page.key_status.text()
    assert not page.key_clear_button.isEnabled()

    page.key_edit.setText(f"  {KEY}  ")
    with caplog.at_level(logging.DEBUG):
        assert page.save_key() is True

    assert h.env_text() == f"ONLINE_KEY={KEY}\n"
    assert page.key_edit.text() == ""  # 输入框立刻清空
    assert "已保存 ····cdef" in page.key_status.text()
    for shown in (page.key_status.text(), page.output_text(), page.current_label.text(), caplog.text):
        assert KEY not in shown
    assert "已保存到 .env" in page.output_text() and "ONLINE_KEY" in caplog.text
    assert not any("未填密钥" in text and "某在线服务" in text for text in h.items("chat"))
    assert page.key_clear_button.isEnabled()
    assert h.applied == 1  # 让程序用新的密钥重新创建后端


def test_key_field_is_masked_until_the_user_asks_to_see_it(harness):
    from PySide6.QtWidgets import QLineEdit

    page = harness().page
    page.select_provider("online")
    assert page.key_edit.echoMode() == QLineEdit.EchoMode.Password
    page.key_show_box.setChecked(True)
    assert page.key_edit.echoMode() == QLineEdit.EchoMode.Normal
    page.key_edit.setText(KEY)
    page.save_key()
    assert page.key_edit.echoMode() == QLineEdit.EchoMode.Password  # 保存后恢复遮挡


@pytest.mark.parametrize("value", ["", "sk-abc def", "sk-line\nOTHER=1"])
def test_malformed_key_is_refused(harness, value):
    h = harness()
    assert h.save_key("online", value) is False
    assert h.env_text() == "" and "[没有保存]" in h.page.output_text()
    assert h.applied == 0


def test_services_without_a_key_variable_cannot_take_one(harness):
    h = harness()
    for name in ("mock", "local", "open"):
        h.page.select_provider(name)
        assert h.page.key_status.text() == "这个服务不需要密钥。"
        assert not h.page.key_edit.isEnabled() and not h.page.key_save_button.isEnabled()
        assert h.page.save_key() is False
    assert h.env_text() == ""


def test_clearing_a_key_asks_first(harness):
    h = harness()
    h.save_key("online")
    h.confirm_answer = False
    assert h.page.clear_key() is False and f"ONLINE_KEY={KEY}" in h.env_text()
    assert len(h.confirmations) == 1 and "无法恢复" in h.confirmations[0][1]

    h.confirm_answer = True
    assert h.page.clear_key() is True
    assert h.env_text() == "ONLINE_KEY=\n" and "还没有填" in h.page.key_status.text()
    assert any("未填密钥" in text and "某在线服务" in text for text in h.items("chat"))


def test_key_from_the_system_environment_is_reported_and_left_alone(harness):
    h = harness(environ={"ONLINE_KEY": "from-system-environment"})
    h.page.select_provider("online")
    assert "来自系统环境变量" in h.page.key_status.text()
    assert not h.page.key_clear_button.isEnabled() and h.page.clear_key() is False
    assert "from-system-environment" not in h.page.key_status.text()
    assert h.save_key("online") is True
    assert "优先使用系统环境变量" in h.page.output_text()


# ---- 应用并保存 ----


def test_nothing_is_saved_while_the_chosen_service_has_no_key(harness):
    h = harness()
    h.page.select_service("chat", "online")
    assert h.page.status_label.text() == UNSAVED_HINT
    assert h.page.apply_changes() is False
    assert "没有保存" in h.page.status_label.text() and "还没有填密钥" in h.page.status_label.text()
    assert "服务与密钥" in h.page.status_label.text()  # 告诉用户去哪里填
    assert h.saved() == {} and h.applied == 0
    assert h.page.selection("chat") == ("online", "online-default")  # 界面上的选择还在，填完密钥可以直接再点


def test_each_purpose_is_saved_with_its_own_service_and_model(harness):
    h = harness()
    page = h.page
    h.save_key("online")
    applied_before = h.applied

    page.select_service("chat", "online")
    page.set_model("chat", "online-big")
    page.select_service("memory", "open")  # 不改模型：用这个服务自己的默认模型
    page.select_service("embedding", "online")
    page.set_model("embedding", "some-embedding-model")
    assert page.has_unsaved_changes()
    assert page.apply_changes() is True

    assert h.saved() == {
        "roles": {
            "chat": {"provider": "online", "model": "online-big"},
            "memory": {"provider": "open"},
            "embedding": {"provider": "online", "model": "some-embedding-model"},
        }
    }
    assert h.applied == applied_before + 1
    assert page.status_label.text() == "已保存并生效。" and not page.has_unsaved_changes()
    assert page.models.role_model("chat") == "online-big" and page.models.role_model("memory") == "open-default"
    output = page.output_text()
    assert "对话与行动：某在线服务 / online-big" in output
    assert "记忆库向量：某在线服务 / some-embedding-model" in output and "尚未启用" not in output
    assert "对话与行动：某在线服务 / online-big（尚未启用" not in output

    # 重新打开界面：显示的是保存下来的选择
    again = h.build()
    try:
        assert again.selection("chat") == ("online", "online-big")
        assert again.selection("memory") == ("open", "open-default")
        assert again.selection("embedding") == ("online", "some-embedding-model")
        assert again.selection("reflection") == (None, "")
    finally:
        again.shutdown()
        again.deleteLater()


def test_a_purpose_can_be_unset_again(harness):
    h = harness()
    h.page.select_service("memory", "open")
    assert h.page.apply_changes() is True and "memory" in h.saved()["roles"]
    h.page.select_service("memory", None)
    assert h.page.apply_changes() is True
    assert "memory" not in h.saved().get("roles", {})


def test_embedding_needs_a_model_name(harness):
    h = harness()
    h.page.select_service("embedding", "open")
    assert h.page.selection("embedding") == ("open", "")  # 向量模型没有默认值，不会拿对话模型来充数
    assert h.page.apply_changes() is False
    assert "「记忆库向量」还没有填模型名称" in h.page.status_label.text() and h.saved() == {}


def test_discarding_changes_restores_what_was_saved(harness):
    h = harness()
    h.page.select_service("chat", "open")
    h.page.set_model("chat", "typed-but-not-saved")
    assert h.page.status_label.text() == UNSAVED_HINT
    h.page.discard_button.click()
    assert h.page.selection("chat") == ("mock", "mock-echo") and h.page.status_label.text() == ""
    assert h.saved() == {}


def test_typed_model_is_remembered_while_switching_services(harness):
    h = harness()
    page = h.page
    page.select_service("chat", "open")
    page.set_model("chat", "my-own-model")
    page.select_service("chat", "local")
    assert page.selection("chat") == ("local", "local-model")
    page.select_service("chat", "open")
    assert page.selection("chat") == ("open", "my-own-model")
    assert h.model_items("chat")[0] == "open-default"  # 下拉框里仍然有这个服务的默认模型


def test_model_box_offers_the_configured_suggestions(harness):
    h = harness()
    h.page.select_service("chat", "online")
    assert h.model_items("chat") == ["online-default", "online-big"]
    h.page.select_service("embedding", "online")
    assert h.model_items("embedding") == []  # 备选名称是对话模型，不能当作向量模型的建议


def test_saved_but_not_applied_is_reported(harness):
    h = harness()
    h.apply_result = "后端创建失败（测试）"
    h.page.select_service("chat", "open")
    assert h.page.apply_changes() is False
    assert h.saved() == {"roles": {"chat": {"provider": "open"}}}  # 已经保存
    assert "已保存，但没有生效：后端创建失败（测试）" in h.page.status_label.text()


def test_pending_choices_survive_saving_a_key(harness):
    h = harness()
    h.page.select_service("chat", "online")
    h.page.set_model("chat", "online-big")
    h.save_key("online")
    assert h.page.selection("chat") == ("online", "online-big") and h.page.has_unsaved_changes()
    assert h.page.apply_changes() is True
    assert h.saved()["roles"]["chat"] == {"provider": "online", "model": "online-big"}


def test_role_problem_checks_without_touching_the_network():
    models = base_models()
    empty = lambda name: None  # noqa: E731
    assert role_problem(models, model_role("chat"), empty) is None  # mock 不需要密钥
    assert role_problem(models, model_role("embedding"), empty) is None  # 没有选择：没有问题
    data = models.model_dump()
    data["roles"] = {"chat": {"provider": "claude"}, "embedding": {"provider": "online", "model": "e"}}
    chosen = ModelsConfig.model_validate(data)
    assert "还没有填密钥" in role_problem(chosen, model_role("chat"), empty)
    assert "还没有填密钥" in role_problem(chosen, model_role("embedding"), empty)
    filled = {"CLAUDE_KEY": KEY, "ONLINE_KEY": KEY}.get
    assert role_problem(chosen, model_role("chat"), filled) is None
    assert role_problem(chosen, model_role("embedding"), filled) is None


# ---- 接口地址 ----


def test_address_can_be_changed_and_restored(harness, fake_server):
    h = harness()
    page = h.page
    page.select_provider("online")
    original = f"{fake_server.url}/v1"
    assert page.address_edit.text() == original and not page.address_reset_button.isEnabled()

    page.address_edit.setText("ftp://not-a-web-address")
    assert page.save_address() is False and h.saved() == {}
    assert "必须以 http:// 或 https:// 开头" in page.output_text()

    page.address_edit.setText(" https://proxy.example/v1/ ")
    assert page.save_address() is True
    assert h.saved() == {"providers": {"online": {"base_url": "https://proxy.example/v1"}}}
    assert page.address_edit.text() == "https://proxy.example/v1" and page.address_reset_button.isEnabled()
    assert h.applied == 1

    assert page.reset_address() is True
    assert h.saved() == {} and page.address_edit.text() == original
    assert not page.address_reset_button.isEnabled()


def test_test_backend_has_no_address(harness):
    h = harness()
    h.page.select_provider("mock")
    assert not h.page.address_edit.isEnabled() and h.page.save_address() is False


# ---- 获取模型列表 ----


def test_fetching_the_model_list_fills_the_box(harness, fake_server, wait_until):
    h = harness()
    page = h.page
    h.save_key("online")
    page.select_service("chat", "online")
    page.select_service("embedding", "online")
    page.set_model("chat", "keep-what-i-typed")
    fake_server.add(openai_models_reply("online-default", "listed-chat", "listed-embedding"))

    assert page.fetch_models("chat") is True
    assert page.is_busy and page.stop_button.isEnabled()
    assert not page.rows["chat"].fetch_button.isEnabled() and not page.rows["chat"].test_button.isEnabled()
    assert page.fetch_models("embedding") is False  # 一次只进行一个
    assert wait_until(lambda: not page.is_busy)

    assert h.model_items("chat") == ["online-default", "online-big", "listed-chat", "listed-embedding"]
    assert h.model_items("embedding") == ["online-default", "listed-chat", "listed-embedding"]  # 同一个服务的另一行也用上
    assert page.selection("chat") == ("online", "keep-what-i-typed")  # 正在填的内容没有被冲掉
    assert "返回了 3 个模型" in page.output_text() and KEY not in page.output_text()
    assert page.rows["chat"].fetch_button.isEnabled() and not page.stop_button.isEnabled()
    assert fake_server.received[-1].method == "GET"
    assert h.saved() == {}  # 获取列表不保存任何东西


def test_fetching_from_a_local_service(harness, fake_server, wait_until):
    h = harness()
    h.page.select_service("embedding", "local")
    fake_server.add(ollama_tags_reply("bge-m3:latest"))
    assert h.page.fetch_models("embedding") is True
    assert wait_until(lambda: not h.page.is_busy)
    assert h.model_items("embedding") == ["bge-m3:latest"]


def test_failed_fetch_explains_what_to_do(harness, fake_server, wait_until):
    h = harness()
    h.save_key("online")
    h.page.select_service("chat", "online")
    fake_server.add(Reply(401, {"error": {"message": f"invalid api key {KEY}"}}))
    assert h.page.fetch_models("chat") is True
    assert wait_until(lambda: not h.page.is_busy)
    output = h.page.output_text()
    assert "[失败] 服务端拒绝了密钥" in output and "建议：密钥不正确" in output
    assert KEY not in output
    assert h.model_items("chat") == ["online-default", "online-big"]


def test_fetch_without_a_key_fails_without_sending_anything(harness, fake_server, wait_until):
    h = harness()
    h.page.select_service("chat", "online")
    assert h.page.fetch_models("chat") is True
    assert wait_until(lambda: not h.page.is_busy)
    assert "没有找到密钥" in h.page.output_text() and fake_server.received == []


# ---- 测试 ----


def test_testing_uses_the_choice_on_screen_before_it_is_saved(harness, fake_server, wait_until):
    h = harness()
    h.save_key("online")
    h.page.select_service("chat", "online")
    h.page.set_model("chat", "not-saved-yet")
    fake_server.add(openai_reply(DECISION))

    assert h.page.test_role("chat") is True
    assert wait_until(lambda: not h.page.is_busy)
    assert fake_server.received[-1].body["model"] == "not-saved-yet"
    output = h.page.output_text()
    assert "—— 测试「对话与行动」——" in output and "这个后端可以使用。" in output
    assert KEY not in output and h.saved() == {}


def test_failed_test_shows_the_reason_and_advice(harness, fake_server, wait_until):
    h = harness()
    h.save_key("online")
    h.page.select_service("memory", "online")
    fake_server.add(Reply(402, {"error": {"message": "Insufficient Balance"}}))
    assert h.page.test_role("memory") is True
    assert wait_until(lambda: not h.page.is_busy)
    output = h.page.output_text()
    assert "[失败] 账户余额不足或欠费" in output and "充值" in output


def test_embedding_test_compares_three_sentences(harness, fake_server, wait_until):
    h = harness()
    h.page.select_service("embedding", "open")
    h.page.set_model("embedding", "e")
    fake_server.add(openai_embeddings_reply([1.0, 0.0], [0.9, 0.1], [0.0, 1.0]))
    assert h.page.test_role("embedding") is True
    assert wait_until(lambda: not h.page.is_busy)
    request = fake_server.received[-1]
    assert request.path == "/v1/embeddings" and request.body["model"] == "e" and len(request.body["input"]) == 3
    output = h.page.output_text()
    assert "—— 测试「记忆库向量」——" in output and "每个向量 2 个数" in output
    assert "这个向量模型可以使用。" in output


def test_embedding_test_without_a_model_name_says_so(harness, wait_until):
    h = harness()
    h.page.select_service("embedding", "open")
    h.page.set_model("embedding", "")
    assert h.page.test_role("embedding") is True
    assert wait_until(lambda: not h.page.is_busy)
    assert "没有填模型名称" in h.page.output_text()


def test_stop_button_abandons_a_slow_request(harness, fake_server, wait_until):
    import time

    h = harness()
    h.save_key("online")
    h.page.select_service("chat", "online")
    fake_server.add(openai_reply(DECISION, delay=20))
    assert h.page.test_role("chat") is True
    assert fake_server.wait_for_requests(1)

    started = time.monotonic()
    h.page.stop_button.click()
    assert wait_until(lambda: not h.page.is_busy, timeout_ms=4000)
    assert time.monotonic() - started < 3
    assert "测试已取消。" in h.page.output_text()
    assert h.page.rows["chat"].test_button.isEnabled()


def test_closing_while_a_request_is_running_does_not_hang(harness, fake_server, wait_until):
    import time

    h = harness()
    h.save_key("online")
    h.page.select_service("chat", "online")
    fake_server.add(openai_reply(DECISION, delay=20))
    assert h.page.test_role("chat") is True
    assert fake_server.wait_for_requests(1)

    started = time.monotonic()
    h.page.shutdown()
    h.page.shutdown()  # 重复调用不出错
    wait_until(lambda: False, timeout_ms=300)
    assert time.monotonic() - started < 2
    assert h.page.fetch_models("chat") is False  # 关闭之后不再开始新的任务


# ---- 保存的内容损坏 ----


def test_unreadable_saved_choices_do_not_break_the_page(qapp, tmp_path: Path):
    store = ModelChoiceStore(tmp_path / "data")
    store.path.parent.mkdir(parents=True)
    store.path.write_text("这不是 TOML = = =", encoding="utf-8")
    page = ModelConfigPage(base_models(), store, SecretStore(tmp_path, environ={}))
    try:
        assert page.selection("chat") == ("mock", "mock-echo")
        assert "[错误]" in page.output_text() and "读不出来" in page.status_label.text()
        page.select_service("chat", "open")
        assert page.apply_changes() is True  # 重新保存之后文件恢复正常
        assert store.read() == ModelChoices().with_role("chat", "open")
    finally:
        page.shutdown()
        page.deleteLater()
        qapp.processEvents()
