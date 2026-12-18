"""去 AI 腔（1.13.0）：程序检查、让她重说一次取毛病少的、按模型开关、模型页的开关。

「模型」由按脚本返回内容的假后端扮演（见 agent_rig.py）。测试里的话都带 [测试] 标记，不是角色台词。
"""
from __future__ import annotations

import json

import pytest
from agent_rig import decision, say
from test_app_smoke import make_app, make_settings  # noqa: F401 - make_app 是测试夹具

from ati.core.plain_talk import (
    PlainTalkGuard,
    check,
    fix_punctuation,
    is_domestic,
    model_key,
    score_of,
    spoken_texts,
)
from ati.llm.base import LLMProviderError
from ati.settings.manager import PlainTalkSection


def texts_of(findings) -> str:
    return "\n".join(item.text for item in findings)


# ---- 程序检查 ----


def test_plain_message_has_no_findings():
    assert check(["[测试] 今天好冷啊，你那边下雪了没"], "冷不冷") == []
    assert check([], "随便") == [] and check(["  "], "") == []


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("[测试] 我想说的是：今天不错", "冒号"),
        ("[测试] 我想了想——还是算了", "破折号"),
        ("[测试] 这不是累，是烦", "不是"),
        ("[测试] 好吧（叹了口气）行吧", "括号"),
        ("[测试] 好吧 *低头* 行吧", "括号"),
        ("[测试] 我把窗口调大了一点", "播报"),
        ("[测试] 仿佛整个世界都安静了", "书面"),
        ("[测试] 有什么需要随时告诉我", "客服腔"),
        ("[测试] 慢慢来，这才是生活的意义。", "金句"),
        ("[测试] 行，我认。", "口头禅"),
        ("[测试] 那一下我没想到", "口头禅"),
        ("[测试] 这事到头了", "口头禅"),
        ("[测试] 稳稳接住", "口头禅"),
    ],
)
def test_each_kind_of_ai_tone_is_found(text, word):
    findings = check([text], "嗯")
    assert word in texts_of(findings)
    assert score_of(findings) > 0


def test_pet_phrases_from_the_user_report():
    """DeepSeek 常说的几个口头禅：以前每一轮都是 0 分，一次也不让她重说。"""
    findings = check(["[测试] 行我认。", "[测试] 那一下是我没想到。", "[测试] 这事到头。"], "你刚才是不是生气了")
    assert score_of(findings) >= 9 and all(f"「{w}」" in texts_of(findings) for w in ("我认", "那一下", "到头"))


@pytest.mark.parametrize("text", ["我认识他", "我认为可以", "我承认了", "确认了一下", "到头来还是这样", "撞到头了", "我接你下班"])
def test_ordinary_words_are_not_pet_phrases(text):
    assert check([f"[测试] {text}"], "嗯") == []


def test_user_words_are_checked_too():
    assert check(["[测试] 收住吧"], "嗯") == []
    findings = check(["[测试] 收住吧"], "嗯", ["收住", "", "懂了"])
    assert texts_of(findings) == "用了 AI 聊天时爱说的口头禅：「收住」" and score_of(findings) == 3.0
    guard = PlainTalkGuard(lambda: PlainTalkSection(words=["收住"]), lambda: True)
    assert guard.review([say("[测试] 收住吧")], "嗯")[0] == 3.0 and guard.needs_redo(3.0)


def test_parallel_and_couplet():
    parallel = check(["我喜欢下雨天，我喜欢听雨声，我喜欢在家睡觉"], "")
    assert "排比" in texts_of(parallel)
    couplet = check(["该来的总会来的，该走的总会走的"], "")
    assert "对仗" in texts_of(couplet)


def test_overlong_reply_to_a_short_message():
    findings = check(["嗯" * 130], "好")
    assert "一次说了" in texts_of(findings)
    # 对方说得长，回得长一点不算
    assert "一次说了" not in texts_of(check(["嗯" * 130], "长" * 100))


def test_scores_add_up():
    findings = check(["[测试] 我说：这不是累，是烦——懂吧"], "")
    assert score_of(findings) == pytest.approx(1.0 + 1.5 + 2.0)


def test_square_brackets_are_labels_not_stage_directions():
    assert check(["[测试] 【提醒】明天交表"], "") == []


def test_numbers_with_colons_are_not_colons():
    assert check(["[测试] 明天 10:30 见"], "几点") == []


def test_fix_punctuation_only_touches_dashes():
    assert fix_punctuation("我想了想——还是算了") == "我想了想，还是算了"
    assert fix_punctuation("——算了。") == "算了。"
    assert fix_punctuation("好吧——。") == "好吧。"
    assert fix_punctuation("没有破折号：冒号不动") == "没有破折号：冒号不动"


def test_spoken_texts_only_reads_words_shown_in_the_window():
    actions = [say("[测试] 一"), {"action": "shout", "params": {"text": "[测试] 二"}},
               {"action": "resize_window", "params": {"width": 300}}, "乱的", {"action": "append_text"}]
    assert spoken_texts(actions) == ["[测试] 一", "[测试] 二"]


# ---- 按模型开关 ----


def test_domestic_models_are_on_by_default():
    assert is_domestic("deepseek", "deepseek-chat")
    assert is_domestic("siliconflow", "whatever")
    assert is_domestic("custom", "glm-4-plus") and is_domestic("openai_like", "Qwen2.5-72B")
    assert not is_domestic("openai", "gpt-4o") and not is_domestic("anthropic", "claude-x")
    assert model_key("deepseek", "deepseek-chat") == "deepseek/deepseek-chat" and model_key("mock", "") == "mock"


# ---- Guard ----


def guard(on: bool = True, **settings) -> PlainTalkGuard:
    section = PlainTalkSection(**settings)
    return PlainTalkGuard(lambda: section, lambda: on)


def test_guard_off_does_nothing():
    off = guard(on=False, fix_punctuation=True)
    actions = [say("[测试] 想了想——算了")]
    assert off.review(actions) is None
    assert off.polish(actions) is actions


def test_guard_that_cannot_tell_counts_as_off():
    def broken():
        raise RuntimeError("[测试]")
    assert PlainTalkGuard(lambda: PlainTalkSection(), broken).review([say("[测试] 好：")]) is None


def test_guard_threshold_and_redo_switch():
    assert guard(threshold=3.0).needs_redo(3.0)
    assert not guard(threshold=3.0).needs_redo(2.5)
    assert not guard(threshold=1.0, redo=False).needs_redo(10.0)


def test_guard_polish_changes_dashes_only_when_asked():
    actions = [say("[测试] 想了想——算了", speed=1), {"action": "resize_window", "params": {"width": 300}}]
    assert guard().polish(actions) == actions
    polished = guard(fix_punctuation=True).polish(actions)
    assert polished[0] == say("[测试] 想了想，算了", speed=1)
    assert polished[1] == actions[1]
    assert actions[0]["params"]["text"] == "[测试] 想了想——算了"  # 不动原来的


# ---- Agent：让她重说一次 ----

BAD = decision(say("[测试] 我说：这不是累，是烦——懂吧"))  # 4.5 分
BETTER = decision(say("[测试] 就是烦，懂吧"))
WORSE = decision(say("[测试] 我说：这不是累，是烦——懂吧——真的：真的"))


def test_redo_once_and_use_the_better_one(rig, wait_until):
    r = rig(BAD, BETTER, plain_talk=guard())
    turns = []
    r.agent.turn_finished.connect(turns.append)
    r.send("[测试] 怎么了")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 就是烦，懂吧"
    assert len(r.provider.requests) == 2
    redo = r.provider.requests[1].messages
    assert redo[-2].role == "assistant" and "这不是累" in redo[-2].content
    assert "冒号" in redo[-1].content and "破折号" in redo[-1].content
    record = turns[-1].plain_talk
    assert record["redone"] and record["used"] == "second" and record["score_after"] == 0


def test_redo_that_is_worse_is_not_used(rig, wait_until):
    r = rig(BAD, WORSE, plain_talk=guard())
    turns = []
    r.agent.turn_finished.connect(turns.append)
    r.send("[测试] 怎么了")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 我说：这不是累，是烦——懂吧"
    assert turns[-1].plain_talk["used"] == "first"


def test_redo_that_cannot_run_falls_back_to_the_first(rig, wait_until):
    r = rig(BAD, "不是 JSON", plain_talk=guard())
    turns = []
    r.agent.turn_finished.connect(turns.append)
    r.send("[测试] 怎么了")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 我说：这不是累，是烦——懂吧"
    assert len(r.provider.requests) == 2  # 不会为了改格式再要第三次
    assert turns[-1].plain_talk["used"] == "first"
    assert r.notices == []


def test_redo_request_that_fails_falls_back_to_the_first(rig, wait_until):
    error = LLMProviderError("[测试] 连不上", kind="connection", retryable=True)
    r = rig(BAD, error, plain_talk=guard())
    turns = []
    r.agent.turn_finished.connect(turns.append)
    r.send("[测试] 怎么了")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 我说：这不是累，是烦——懂吧"
    assert len(r.provider.requests) == 2
    assert turns[-1].plain_talk["used"] == "first"
    assert r.notices == []


def test_redo_blocked_by_the_call_limit_falls_back_to_the_first(rig, wait_until):
    r = rig(BAD, BETTER, plain_talk=guard())
    budget = iter([True, False])
    r.agent._consume_call_budget = lambda: next(budget)
    turns = []
    r.agent.turn_finished.connect(turns.append)
    r.send("[测试] 怎么了")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 我说：这不是累，是烦——懂吧"
    assert len(r.provider.requests) == 1
    assert turns[-1].plain_talk["used"] == "first" and r.notices == []


def test_below_threshold_or_off_means_one_call(rig, wait_until):
    r = rig(decision(say("[测试] 好：行")), plain_talk=guard())  # 1 分，不到 3 分
    r.send("[测试] 行吗")
    assert wait_until(r.settled)
    assert len(r.provider.requests) == 1 and r.shown() == "[测试] 好：行"

    off = rig(BAD, plain_talk=guard(on=False))
    turns = []
    off.agent.turn_finished.connect(turns.append)
    off.send("[测试] 怎么了")
    assert wait_until(off.settled)
    assert len(off.provider.requests) == 1 and turns[-1].plain_talk is None


def test_only_one_redo_per_turn(rig, wait_until):
    r = rig(BAD, BAD, decision(say("[测试] 下一轮")), plain_talk=guard())
    r.send("[测试] 怎么了")
    assert wait_until(r.settled)
    assert len(r.provider.requests) == 2
    r.send("[测试] 再说")
    assert wait_until(r.settled)
    assert len(r.provider.requests) == 3


def test_punctuation_fix_is_applied_before_showing(rig, wait_until):
    r = rig(decision(say("[测试] 想了想——行")), plain_talk=guard(fix_punctuation=True))
    r.send("[测试] 行吗")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 想了想，行"


def test_extra_system_goes_last_in_the_system_prompt(rig):
    on = [True]
    r = rig(extra_system=lambda: "## [测试] 说话的样子" if on[0] else "")
    system = r.builder.build_system()
    assert system.endswith("## [测试] 说话的样子")
    on[0] = False
    assert "说话的样子" not in r.builder.build_system()


# ---- 程序里 ----


def test_app_switch_follows_the_model(make_app, tmp_path, monkeypatch):
    app = make_app(make_settings(tmp_path))
    assert app.plain_talk_on() is False  # 测试后端永远不开
    assert app.plain_talk_on("deepseek", "deepseek-chat") is True
    assert app.plain_talk_on("openai", "gpt-4o") is False

    monkeypatch.setattr(app, "chat_model", lambda: ("deepseek", "deepseek-chat"))
    assert "## 说话的样子" in app.context_builder.build_system()

    section = app.plain_talk_settings.model_copy(update={"models": {"deepseek/deepseek-chat": False, "openai/gpt-4o": True}})
    assert app.save_plain_talk(section) is None
    saved = json.loads((app.settings.data_dir / "plain_talk.json").read_text(encoding="utf-8"))
    assert saved["settings"]["models"] == {"deepseek/deepseek-chat": False, "openai/gpt-4o": True}
    assert app.plain_talk_on() is False and app.plain_talk_on("openai", "gpt-4o") is True
    assert "## 说话的样子" not in app.context_builder.build_system()


def test_app_redo_runs_through_the_real_agent(make_app, tmp_path, monkeypatch):
    app = make_app(make_settings(tmp_path))
    assert app.agent._plain_talk is not None


def test_box_saves_the_current_model_switch(qapp):
    from ati.dev.plain_talk_box import PlainTalkBox

    state = {"section": PlainTalkSection(), "model": ("deepseek", "deepseek-chat")}

    def save(section):
        state["section"] = section
        return None

    def is_on(provider, model):
        saved = state["section"].models.get(model_key(provider, model))
        return is_domestic(provider, model) if saved is None else saved

    box = PlainTalkBox(settings=lambda: state["section"], chat_model=lambda: state["model"], is_on=is_on, save=save)
    assert box.on_box.isChecked() and "默认开" in box.model_label.text()

    box.threshold_box.setValue(5.0)
    box.store()  # 只改门槛：不把这个模型记成「你设过」
    assert state["section"].threshold == 5.0 and state["section"].models == {}

    box.on_box.setChecked(False)
    assert state["section"].models == {"deepseek/deepseek-chat": False}
    assert "你设过" in box.model_label.text()

    state["model"] = ("openai", "gpt-4o")
    box.refresh()
    assert not box.on_box.isChecked()
    assert "deepseek/deepseek-chat：关" in box.others_label.text()
    box.punct_box.setChecked(True)
    assert state["section"].fix_punctuation and "openai/gpt-4o" not in state["section"].models
    box.words_edit.setText("收住、 懂了，收住")
    box.words_edit.editingFinished.emit()
    assert state["section"].words == ["收住", "懂了"] and box.words_edit.text() == "收住、懂了"

    state["model"] = ("mock", "")
    box.refresh()
    assert not box.on_box.isEnabled()
    box.deleteLater()
