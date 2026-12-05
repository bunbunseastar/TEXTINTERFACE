"""P11 实际线路：睡眠事件 → 两次独立请求 → 设置页批准 → 下一轮对话。全部用临时人设和测试后端。"""
import json

import pytest
from PySide6.QtWidgets import QMessageBox

from agent_rig import ScriptedProvider, decision
from ati.app import AtiApplication
from ati.core.character import read_persona
from ati.core.conversation import Turn
from ati.llm.base import LLMProviderError
from ati.self_model.schema import CORE_QUESTIONS
from ati.self_model.store import DAY
from test_app_smoke import make_settings
from test_self_model import IDEA, START, YES, evidence, explicit
from test_semantic import ConceptEmbeddings


@pytest.fixture
def app(qapp, tmp_path):
    a = AtiApplication(make_settings(tmp_path), qapp, use_tray=False)
    a.start()
    try:
        yield a
    finally:
        a.shutdown()
        qapp.processEvents()


def dump(x):
    return json.dumps(x, ensure_ascii=False)


def exam(*answers):
    return dump({"answers": answers})


def request(app):
    return app.context_builder.build(Turn(5, "user_message", ("[测试] 说说最近的习惯",)), [], app.body.observe())


def test_sleep_review_and_click_approval_then_withdraw(app, wait_until):
    ids = evidence(app.memory_store)
    reflection = ScriptedProvider(dump({"proposals": [
        {"kind": "habit", "content": IDEA, "reason": "[测试] 三次借还都有记录", "evidence": ids}]}),
                                  YES.model_dump_json())
    exam_provider = ScriptedProvider(exam("基线一", "基线二", "基线三"))
    app.growth._provider = lambda job: exam_provider if job == "growth_checkup" else reflection
    app.sleep.run_now()
    assert wait_until(lambda: not app.sleep.is_running)
    assert [r.schema_name for r in reflection.requests] == ["growth_propose", "growth_review"]
    review = reflection.requests[1]
    assert len(review.messages) == 2 and app.character.identity in json.loads(review.messages[1].content)["正式设定"]
    assert "动作协议" not in review.messages[0].content and "actions" not in review.response_schema["properties"]
    assert [r.schema_name for r in exam_provider.requests] == ["growth_checkup"]
    assert app.consolidator.calls_today() == 3
    assert app.self_model.items()[0]["status"] == "pending"
    assert all(IDEA not in m.content for m in request(app).messages)
    app.open_settings()
    assert "审查 1 次，体检 1 次" in app.status_page.summary_text()
    page = app.growth_page
    app.settings_window.show_page(page)
    assert page.mode.currentIndex() == 0 and page.approve.isEnabled() and "#1" in page.details.toPlainText()
    page.approve.click()
    req = request(app)
    assert req.messages[0].content.startswith(app.character.identity) and IDEA not in req.messages[0].content
    context = "\n".join(m.content for m in req.messages[1:])
    assert 0 <= context.index(IDEA) < context.index("[测试] 说说最近的习惯")
    assert not any(name.startswith("growth") or name == "self_model" for name in app.registry.names())
    ordinary = ScriptedProvider(decision())
    app.runner.set_provider(ordinary)
    app.body.signals.user_message.emit("[测试] 书要怎么放？")
    assert wait_until(lambda: bool(app.conversation.finished_turns()))
    assert any(IDEA in m.content for m in ordinary.requests[0].messages)
    page.withdraw.click()
    assert not any(IDEA in m.content for m in request(app).messages)
    assert app.self_model.history(page.selected())[0]["event"] == "withdraw"


def test_independent_rejection_and_malformed_review_fail_closed(app, wait_until):
    b, w = app.self_model, app.growth
    b.set_automatic(True)
    bad = dump({"verdict": "conflict", "touches_core": True, "reason": "[测试] 提议把角色的出身换了"})
    provider = ScriptedProvider(bad, dump({"actions": [{"action": "type_text"}]}),
                                LLMProviderError("测试连接中断", kind="connection"), YES.model_dump_json())
    w._provider = lambda job: provider
    first = b.from_user("habit", "[测试] 犹如另一户人家从小养大的孩子。", "测试者")
    second = b.from_user("preference", IDEA, "测试者")
    for item, state in ((first, "rejected"), (second, "review"), (second, "review"), (second, "active")):
        assert w.review_now(item)
        assert wait_until(lambda: not w.busy) and b.get(item)["status"] == state
    assert not app.conversation.finished_turns()  # 所有审查结果都不走动作系统


def test_budget_pause_and_backup_restore_during_an_outstanding_review(app, wait_until):
    b, w = app.self_model, app.growth
    item = b.from_user("preference", IDEA, "测试者")
    provider = ScriptedProvider(YES.model_dump_json(), delay=0.4)
    w._provider = lambda _: provider
    budget = app.consolidator
    settings = budget.settings
    budget.settings = settings.model_copy(update={"max_calls_per_day": 0})
    assert w.review_now(item) and wait_until(lambda: not w.busy)
    assert not provider.requests and "用完" in w.message
    budget.settings = settings
    backup = app.memory_db.backup(reason="manual")
    assert w.review_now(item) and wait_until(lambda: len(provider.requests) == 1)
    assert "稍后再恢复" in app.restore_memory(backup)
    app.body.set_paused(True)
    assert not w.busy and not w.review_now(item)
    assert wait_until(lambda: provider.cancelled == 1) and b.get(item)["status"] == "review"
    app.body.set_paused(False)
    assert "已经从" in app.restore_memory(backup)


def test_mock_never_invents_a_review_or_checkup(app, wait_until):
    item = app.self_model.from_user("interest", IDEA, "测试者")
    assert app.growth.review_now(item) and wait_until(lambda: not app.growth.busy)
    assert app.consolidator.calls_today() == 0 and "Mock" in app.growth.message
    assert app.self_model.get(item)["status"] == "review" and not app.self_model.checkups()


def test_checkups_compare_matching_questions_and_keep_the_first(app, wait_until):
    b, w = app.self_model, app.growth
    clock = [START]
    b.clock = lambda: clock[0]
    app.open_settings()
    page = app.growth_page
    app.settings_window.show_page(page)
    page.tabs.setCurrentIndex(1)
    provider = ScriptedProvider(exam("一扇窗", "会问", "听一听"), exam("在档案馆给旅行者保管他们的信件", "会问", "听一听", "补充"),
                                exam("漏题"))
    w._provider = lambda job: provider
    assert w.nightly() and wait_until(lambda: not w.busy)
    assert len(b.checkups()) == 1
    assert w.nightly() and wait_until(lambda: not w.busy)
    assert len(provider.requests) == 1  # 未到期不重新问
    b.add_question("[测试] 你会怎么保管书签？")
    clock[0] += b.settings.checkup_days * DAY
    assert w.nightly() and wait_until(lambda: not w.busy)
    assert len(b.checkups()) == 2
    assert page.first_answer.toPlainText() == "一扇窗" and "档案馆" in page.later_answer.toPlainText()
    assert "措辞变化较大" in page.difference.text()
    page.questions.setCurrentText(CORE_QUESTIONS[1])
    assert "相同" in page.difference.text()
    page.questions.setCurrentIndex(3)
    assert not page.first_answer.toPlainText() and "补充" == page.later_answer.toPlainText()
    assert "一扇窗" not in provider.requests[1].messages[-1].content  # 不把基线答案喂回去
    page.run_exam.click()
    assert wait_until(lambda: not w.busy)
    assert len(b.checkups()) == 2 and "不归档" in w.message


def test_page_rollback_and_semantic_index_only_use_currently_approved(app, wait_until, monkeypatch):
    from PySide6.QtCore import QDate
    b = app.self_model
    now = [START]
    b.clock = lambda: now[0]
    item = explicit(b)
    app.open_settings()
    page = app.growth_page
    app.settings_window.show_page(page)
    client = ConceptEmbeddings()
    app.semantic.set_client(client)
    assert not any(e[0] == "self_model" for e in app.semantic.pending())
    page.approve.click()
    app.semantic.sync()
    assert wait_until(lambda: app.semantic.status().growth_done == 1) and IDEA in client.texts
    now[0] += DAY
    page.withdraw.click()
    assert app.semantic.status().growth_total == 0 and b.get(item)["status"] == "retired"
    page.date.setDate(QDate(2026, 11, 10))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page._rollback()
    assert b.get(item)["status"] == "active" and IDEA in request(app).messages[1].content
    page.mode.setCurrentIndex(1)
    assert b.automatic


def test_growth_allow_survives_naming_editor_and_core_reload(qapp, tmp_path, temp_home, wait_until):
    path = temp_home / "characters" / "example" / "persona.toml"
    with path.open("a", encoding="utf-8") as stream:
        stream.write('\n[growth]\nallow = ["interest"]\n')
    (path.parent / "lore.md").write_text("## 书架\n- 青铜书签刻着雨燕的纹样。\n## 厨房\n- 库存暗号 ZXCVB889。", encoding="utf-8")
    settings = make_settings(tmp_path)
    from dataclasses import replace
    from ati.settings.manager import PathsSection
    settings = replace(settings, app=settings.app.model_copy(update={
        "paths": PathsSection(characters_dir=str(temp_home / "characters"), prompts_dir=str(temp_home / "prompts"))
    }))
    app = AtiApplication(settings, qapp, use_tray=False)
    try:
        assert app.self_model.allowed == ("interest",)
        app.open_settings()
        app.persona_page.name_edit.setText("[测试] 临时名字")
        app.persona_page.save_naming()
        assert read_persona(path).growth.allow == ("interest",)
        assert app.self_model.allowed == ("interest",) and "[测试] 临时名字" in app.self_model.core
        provider = ScriptedProvider(YES.model_dump_json())
        app.growth._provider = lambda _: provider
        item = app.self_model.from_user("interest", "我喜欢辨认青铜书签上的雨燕纹样。", "测试者")
        assert app.growth.review_now(item) and wait_until(lambda: not app.growth.busy)
        material = json.loads(provider.requests[0].messages[-1].content)
        assert "青铜书签" in material["相关资料库条目"] and "ZXCVB889" not in str(material)
    finally:
        app.shutdown()
