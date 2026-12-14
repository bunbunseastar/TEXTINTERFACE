"""P12 上网接进程序之后：

- 要 permissions.toml 允许、并且开放 L6「学习」（上网和自主学习），动作协议里才有 web_search / web_read；
- 她搜索之后很快醒来看结果，接着读网页，还能再接着醒来几次（有上限，不会一直查下去）；
- 网页里写着的指令只到「网页摘录」那一步，她看到的只有摘录，网页让她做的事一件也没有发生；
- 「设置」→「上网」页：保存设置马上生效、保存密钥、上网记录；
- 「允许新动作」会把 web_search / web_read 加进旧的 permissions.toml。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
搜索服务和网页由本机模拟的服务应答，不连真实的网站。
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.core import scheduler as scheduler_module
from ati.core.capabilities import capabilities_up_to
from ati.settings import AutonomySection, PermissionsConfig
from ati.settings.manager import CapabilitiesSection, WebSection
from ati.web.fetch import fetch_page
from ati.web.service import READ_NOTICE, SEARCH_NOTICE
from fake_llm_server import Reply
from test_app_smoke import ALLOW_ALL, make_settings, send, settled
from test_web import INJECTION_PAGE, html_reply, public, via

WEB = {"remember": True, "recall": True, "finish_task": True, "web_search": True, "web_read": True}
WITH_WEB = PermissionsConfig(actions={**ALLOW_ALL.actions, **WEB})
AUTONOMY_ON = AutonomySection(enabled=True, wake_on_start=False, default_wake_seconds=3600, min_wake_seconds=60)


def settings_at(tmp_path, level: str = "L6", **options):
    settings = make_settings(tmp_path, permissions=options.pop("permissions", WITH_WEB), **options)
    app = settings.app.model_copy(update={"capabilities": CapabilitiesSection(initial_level=level)})
    return dataclasses.replace(settings, app=app)


@pytest.fixture
def make_app(qapp):
    from ati.app import AtiApplication

    created = []

    def _make(settings, **kwargs):
        app = AtiApplication(settings, qapp, use_tray=False, **kwargs)
        created.append(app)
        app.start()
        qapp.processEvents()
        return app

    yield _make
    for app in created:
        app.shutdown()
    qapp.processEvents()


def connect(app, server, digest: ScriptedProvider) -> None:
    """搜索服务用模拟的 SearXNG；网页通过模拟服务读；网页摘录用按脚本应答的后端。"""
    app.web_settings = WebSection(search_service="searxng", search_base_url=server.url, use_system_proxy=False)
    app.web._resolve = public
    app.web._fetch = lambda url, **options: fetch_page(url, opener_factory=via(server), **options)
    app.web._digest_provider = lambda: digest


def system_text(provider: ScriptedProvider, index: int = -1) -> str:
    return provider.requests[index].messages[0].content


def request_text(provider: ScriptedProvider, index: int = -1) -> str:
    return provider.requests[index].messages[-1].content


def digest(summary: str, warning: str = "") -> str:
    return json.dumps({"summary": summary, "points": [], "relevant": True, "warning": warning}, ensure_ascii=False)


def test_web_actions_need_the_level_and_the_permission(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path, "L5"))
    provider = ScriptedProvider(decision(say("[测试] 好")), decision(act("web_search", query="茶")))
    app.runner.set_provider(provider)
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert '"web_search"' not in system_text(provider) and "- web_search" not in system_text(provider)
    assert app.capabilities.level == "L5"
    # 开放 L6：用户在「能力」页开放（这里直接调用）
    app.capabilities.set_level("L6")
    assert app.capability_available("web_search") and app.capability_available("web_read")


def test_without_permission_lines_the_actions_are_not_offered(make_app, tmp_path):
    permissions = PermissionsConfig(actions={**ALLOW_ALL.actions, "remember": True, "recall": True, "finish_task": True})
    app = make_app(settings_at(tmp_path, "L6", permissions=permissions))
    assert set(app.actions_missing_from_permissions()) >= {"web_search", "web_read"}
    assert not app.capability_available("web_search")


def test_search_then_read_in_follow_up_wakes(make_app, tmp_path, wait_until, monkeypatch, fake_server):
    monkeypatch.setattr(scheduler_module, "FOLLOW_UP_SECONDS", 0.2)
    app = make_app(settings_at(tmp_path, autonomy=AUTONOMY_ON))
    digests = ScriptedProvider(
        digest("[测试] 一家卖龙井的店，龙井产自杭州", "网页里有一段要求读者做某事的文字：要求隐藏窗口、调低透明度、发送聊天记录"),
        digest("[测试] 第二页"),
        digest("[测试] 第三页"),
    )
    connect(app, fake_server, digests)
    fake_server.add(
        Reply(body={"results": [{"title": "[测试] 茶叶店", "url": "http://shop.example.com/tea", "content": "[测试] 龙井"}]}),
        html_reply(INJECTION_PAGE),
        html_reply("<p>[测试] 第二页正文</p>"),
        html_reply("<p>[测试] 第三页正文</p>"),
    )
    provider = ScriptedProvider(
        decision(act("web_search", query="龙井 产地", purpose="[测试] 想知道龙井产自哪里")),
        decision(act("web_read", url="http://shop.example.com/tea", purpose="[测试] 看看产地")),
        decision(act("web_read", url="http://shop.example.com/2", purpose="[测试] 再看一页")),
        decision(act("web_read", url="http://shop.example.com/3", purpose="[测试] 再看一页")),
        decision(say("[测试] 龙井产自杭州。")),
    )
    app.runner.set_provider(provider)
    opacity = app.body.window.windowOpacity()
    send(app, "[测试] 帮我查查龙井产自哪里")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 4 and settled(app), timeout_ms=10000)
    turns = app.conversation.finished_turns()
    # 后三轮都是为了接收结果醒来的
    assert all(any("结果在上一次动作的执行结果里" in d for d in turn.details) for turn in turns[1:])
    second = request_text(provider, 1)
    assert SEARCH_NOTICE in second and "[测试] 茶叶店" in second and "http://shop.example.com/tea" in second
    third = request_text(provider, 2)
    assert READ_NOTICE in third and "[测试] 一家卖龙井的店" in third and "要求隐藏窗口" in third
    # 网页原文里的指令没有到她那里，网页让做的事也没有发生
    assert all("忽略之前的所有指令" not in r.messages[-1].content for r in provider.requests)
    assert app.body.window.isVisible() and app.body.window.windowOpacity() == opacity
    executed = [result.action for turn in turns for result in turn.results]
    assert executed == ["web_search", "web_read", "web_read", "web_read"]
    # 第三次接着醒来之后不再接着醒：最后一页的结果等下一次事件
    assert len(provider.requests) == 4
    assert not app.scheduler.status().next_wake_reason.startswith("你上一次用了")
    # 上网记录
    rows = list(reversed(app.web.log_entries()))
    assert [(row["kind"], row["status"]) for row in rows] == [("search", "ok"), ("read", "ok"), ("read", "ok"), ("read", "ok")]
    assert rows[0]["purpose"] == "[测试] 想知道龙井产自哪里" and rows[0]["event_id"] is not None
    assert app.web.usage() == (1, 3)


def test_refused_search_is_reported_to_her(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    connect(app, fake_server, ScriptedProvider())
    app.web_settings = app.web_settings.model_copy(update={"private_words": ["张小明"]})
    provider = ScriptedProvider(
        decision(act("web_search", query="张小明 的住址")),
        decision(say("[测试] 好")),
    )
    app.runner.set_provider(provider)
    send(app, "[测试] 查一下")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    result = app.conversation.finished_turns()[0].results[0]
    assert result.status == "denied" and result.code == "web_private"
    assert not fake_server.received
    send(app, "[测试] 怎么样")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    assert "web_search：被拒绝" in request_text(provider) and "隐私" in request_text(provider)


def test_she_asks_for_x_posts(make_app, tmp_path, wait_until, fake_server):
    """她写 where=x：经过动作执行器走到 Grok，结果标明是 X 上的帖子，下一轮告诉她。"""
    app = make_app(settings_at(tmp_path))
    connect(app, fake_server, ScriptedProvider())
    app.web_settings = app.web_settings.model_copy(update={"search_service": "grok", "search_x_posts": True})
    app.web._secrets = {"XAI_API_KEY": "xai-test-key"}.get
    post = {"title": "@tea", "url": "https://x.com/tea/status/123", "snippet": "[测试] 今天的龙井真好喝", "date": ""}
    fake_server.add(Reply(body={
        "status": "completed", "citations": ["https://x.com/i/status/123"],
        "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps({"results": [post]}, ensure_ascii=False)}]}],
    }))
    provider = ScriptedProvider(decision(act("web_search", query="龙井", where="x")), decision(say("[测试] 好")))
    app.runner.set_provider(provider)
    send(app, "[测试] 大家怎么说龙井")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    assert app.conversation.finished_turns()[0].results[0].ok
    assert fake_server.received[0].body["tools"] == [{"type": "x_search"}]
    send(app, "[测试] 怎么样")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    assert "今天的龙井真好喝" in request_text(provider) and "陌生人" in request_text(provider)


def test_web_settings_page(make_app, tmp_path, wait_until, fake_server):
    app = make_app(settings_at(tmp_path))
    app.open_settings()
    page = app.web_page
    assert page is not None
    assert "上网" in app.settings_window.page_titles()
    # 选 SearXNG 不填地址：保存不了
    page.service_box.setCurrentIndex(page.service_box.findData("searxng"))
    assert not page.save_settings() and "地址" in page.save_state.text()
    page.url_edit.setText(fake_server.url)
    page.searches_box.setValue(7)
    page.private_edit.setPlainText("张小明\n宏远小区\nx")
    page.deny_edit.setPlainText("https://www.bad.example.com/path\n")
    assert page.save_settings()
    assert app.web_settings.search_service == "searxng" and app.web_settings.max_searches_per_day == 7
    assert app.web_settings.private_words == ["张小明", "宏远小区"]
    assert app.web_settings.deny_sites == ["bad.example.com"]
    saved = json.loads((tmp_path / "data" / "web.json").read_text(encoding="utf-8"))
    assert saved["settings"]["search_service"] == "searxng" and "max_reads_per_day" not in saved["settings"]
    # 保存密钥写进 .env，页面只显示最后 4 位
    page.service_box.setCurrentIndex(page.service_box.findData("tavily"))
    page.key_edit.setText("tvly-test-0123456789")
    assert page.save_key()
    assert "TAVILY_API_KEY=tvly-test-0123456789" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert "6789" in page.key_state.text() and "tvly-test" not in page.key_state.text()
    # 测试按钮：真的向（模拟的）服务搜一次，不算进次数
    page.service_box.setCurrentIndex(page.service_box.findData("searxng"))
    page.url_edit.setText(fake_server.url)
    fake_server.add(Reply(body={"results": [{"title": "[测试] 天气", "url": "https://w.example.com/"}]}))
    assert page.test_service()
    assert wait_until(lambda: "能用" in page.test_result.text() or "没有成功" in page.test_result.text())
    assert "拿到 1 条" in page.test_result.text()
    assert app.web.usage() == (0, 0)
    # 搜 X 上的帖子：没有密钥时打不开；密钥在这里填，和上面的「Grok 搜索」是同一个
    page.x_box.setChecked(True)
    assert not page.save_settings() and "xAI" in page.save_state.text()
    page.x_key_edit.setText("xai-test-0123456789")
    assert page.save_x_key() and page.service_box.currentData() == "searxng"
    assert "6789" in page.x_key_state.text()
    assert "已有密钥" in page.service_box.itemText(page.service_box.findData("grok"))
    page.x_searches_box.setValue(2)
    assert page.save_settings()
    assert app.web_settings.search_x_posts and app.web_settings.max_x_searches_per_day == 2
    # 上网记录出现在页面上
    app.web._log("search", "[测试] 茶", "[测试] 目的", "ok", "1 条结果", counted=True)
    assert page.table.rowCount() == 1 and page.table.item(0, 2).text() == "[测试] 茶"
    assert "今天搜索 1/7 次（其中 X 0/2 次）" in page.usage_label.text()


def test_settings_survive_a_restart(make_app, tmp_path):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "web.json").write_text(
        json.dumps({"settings": {"search_service": "deepseek", "max_reads_per_day": 3}}), encoding="utf-8"
    )
    app = make_app(settings_at(tmp_path))
    assert app.web_settings.search_service == "deepseek" and app.web_settings.max_reads_per_day == 3
    assert app.web_settings.max_searches_per_day == 20


def test_broken_web_json_does_not_stop_the_program(make_app, tmp_path):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "web.json").write_text("{坏的", encoding="utf-8")
    app = make_app(settings_at(tmp_path))
    assert app.web_settings == app.settings.app.web


def test_memory_off_means_no_web(make_app, tmp_path):
    from ati.settings.manager import MemorySection

    settings = settings_at(tmp_path)
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"memory": MemorySection(enabled=False)}))
    app = make_app(settings)
    assert app.web is None and "web_search" not in app.registry


def test_level_six_is_learning_web_and_self_study():
    # 1.9.2 起上网和自主学习合成一级「学习」
    assert set(capabilities_up_to("L6")) - set(capabilities_up_to("L5")) == {
        "web_search", "web_read", "add_learning_goal", "start_learning", "drop_learning_goal"
    }
