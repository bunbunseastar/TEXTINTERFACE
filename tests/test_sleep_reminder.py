"""说了去睡却没有真的去睡（1.19.1）。

用户：「她说去睡的时候没有真的用上那个工具，所以就没有降低疲劳。」

她在话里说自己要去睡了、这一次的决定里却没有 go_to_sleep：程序把这件事（一段事实）告诉她，让她重新输出一次。
睡不睡还是她自己定：程序不替她去睡，也不替她说话。一轮最多提醒一次；重新输出的那次没成，就用原来那次。
这里的模型都是按脚本回话的假后端，话都带「[测试]」。
"""
from __future__ import annotations

import dataclasses

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.core.capabilities import capabilities_up_to
from ati.emotion.service import EmotionService
from ati.emotion.slumber import GO_TO_SLEEP, ONLY_SAID_NOTE, Slumber, says_going_to_sleep
from ati.llm.base import LLMProviderError
from ati.settings.manager import RestSection
from test_app_smoke import display_text, make_app, send, settled  # noqa: F401 - make_app 是 fixture
from test_plain_talk import BAD, BETTER, guard
from test_slumber import Clock, at, awake_settings, store, with_state  # noqa: F401 - store 是 fixture
from test_web_app import request_text

# ---- 认不认得出「我要去睡了」 ----


@pytest.mark.parametrize("text", [
    "我去睡了",
    "[测试] 困了。我去睡了。",
    "那我先睡啦",
    "不行了，睡一会儿",
    "眯一下，十分钟",
    "我睡了",
    "困，睡了哦",
    "这就睡",
    "睡觉去",
    "晚安，我睡觉了",
    "去补个觉",
    "I'm going to sleep now.",
])
def test_recognizes_her_saying_she_is_going_to_sleep(text):
    assert says_going_to_sleep([text])


@pytest.mark.parametrize("text", [
    "",
    "晚安",
    "困了",
    "你快去睡",
    "你先睡吧",
    "去睡吧",
    "要去睡了吗？",
    "我还不睡",
    "我睡不着",
    "今天不想睡",
    "刚睡了二十分钟",
    "昨晚没睡好",
    "才睡了二十分钟",
    "等会儿再睡",
    "睡醒了",
    "明天再去睡个够",
    "Are you going to sleep?",
    "You should go to bed.",
])
def test_other_talk_about_sleep_does_not_count(text):
    assert not says_going_to_sleep([text])


def test_a_clause_naming_someone_else_does_not_count():
    assert says_going_to_sleep(["小安去睡了"])  # 程序不知道「小安」是谁
    assert not says_going_to_sleep(["小安去睡了"], others=("小安",))
    assert says_going_to_sleep(["小安晚安，我去睡了"], others=("小安", ""))


# ---- Slumber：什么时候才提醒 ----

ONLY_SAID = [say("[测试] 我去睡了")]


def make(store, *, available=True, names=(), **rest):  # noqa: F811 - store 是 fixture 传进来的
    clock = Clock(at(23))
    emotion = EmotionService(store, clock=clock, tick=False)
    slumber = Slumber(store, emotion, RestSection(**rest), available=lambda: available, names=lambda: names, clock=clock)
    emotion.rest = slumber.rest_mode
    return emotion, slumber


def test_the_note_is_given_only_when_she_said_it_without_the_action(store, qapp):  # noqa: F811
    _emotion, slumber = make(store)
    assert slumber.only_said_note(ONLY_SAID) == ONLY_SAID_NOTE
    assert "go_to_sleep" in ONLY_SAID_NOTE and "还没有执行" in ONLY_SAID_NOTE and "原样" in ONLY_SAID_NOTE
    # 真的用了动作、没提去睡、什么都没说：不提醒
    assert slumber.only_said_note([*ONLY_SAID, act(GO_TO_SLEEP)]) is None
    assert slumber.only_said_note([say("[测试] 今天好累")]) is None
    assert slumber.only_said_note([]) is None
    assert slumber.only_said_note(["不是动作", {"action": "type_text"}]) is None
    # 已经睡着了：不提醒
    slumber.fall_asleep(30)
    assert slumber.only_said_note(ONLY_SAID) is None


def test_no_note_when_she_cannot_sleep_or_the_user_turned_it_off(store, qapp):  # noqa: F811
    assert make(store, available=False)[1].only_said_note(ONLY_SAID) is None
    assert make(store, remind_when_only_said=False)[1].only_said_note(ONLY_SAID) is None
    assert make(store, names=("小安",))[1].only_said_note([say("[测试] 小安去睡了")]) is None
    assert RestSection().remind_when_only_said is True

    def broken():
        raise RuntimeError("[测试] 判断不了")

    _emotion, slumber = make(store)
    slumber._names = broken  # noqa: SLF001
    assert slumber.only_said_note(ONLY_SAID) is None  # 查不了就当没有


def test_when_she_cannot_sleep_the_state_text_says_so(store, qapp):  # noqa: F811
    emotion, _slumber = make(store, available=False)
    emotion.tendencies = {"平时": "[测试] 平时", "困了": "[测试] 可以去睡（go_to_sleep）"}
    with_state(emotion, energy=10.0)
    text = emotion.describe_for_model()
    assert "【困了】" in text and "你现在不能真的去睡" in text and "没有开放" in text

    emotion, _slumber = make(store)
    emotion.tendencies = {"平时": "[测试] 平时", "困了": "[测试] 可以去睡（go_to_sleep）"}
    with_state(emotion, energy=10.0)
    text = emotion.describe_for_model()
    assert "【困了】" in text and "你现在不能真的去睡" not in text


# ---- Agent：告诉她一次，让她重新输出 ----

FIRST = decision(say("[测试] 第一次"))
SECOND = decision(say("[测试] 第二次"), act("wait", seconds=0.01))
NOTE = "[测试] 你说了却没做"


def remind_first(actions):
    """只有一个动作时提醒（上面的 FIRST）。"""
    return NOTE if len(actions) == 1 else None


def test_she_is_told_once_and_her_new_output_is_used(rig, wait_until):
    r = rig(FIRST, SECOND, reminder=remind_first)
    r.send("[测试] 你好")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 第二次"  # 第一次的话没有显示出来
    assert len(r.provider.requests) == 2
    redo = r.provider.requests[1].messages
    assert redo[-2].role == "assistant" and "第一次" in redo[-2].content
    assert redo[-1].role == "user" and redo[-1].content == NOTE
    assert redo[:-2] == r.provider.requests[0].messages
    assert r.notices == []


def test_she_is_told_at_most_once_a_turn(rig, wait_until):
    r = rig(FIRST, FIRST, FIRST, reminder=lambda actions: NOTE)
    r.send("[测试] 你好")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 第一次" and len(r.provider.requests) == 2
    # 下一轮重新算
    r.send("[测试] 再来")
    assert wait_until(lambda: len(r.provider.requests) == 4 and r.settled())


def test_nothing_to_tell_means_one_call(rig, wait_until):
    def broken(actions):
        raise RuntimeError("[测试] 查不了")

    for reminder in (lambda actions: None, lambda actions: "", broken):
        r = rig(FIRST, SECOND, reminder=reminder)
        r.send("[测试] 你好")
        assert wait_until(r.settled)
        assert r.shown() == "[测试] 第一次" and len(r.provider.requests) == 1
        r.close()


def test_new_output_that_cannot_run_falls_back_to_the_first(rig, wait_until):
    r = rig(FIRST, "不是 JSON", reminder=remind_first)
    r.send("[测试] 你好")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 第一次"
    assert len(r.provider.requests) == 2 and r.notices == []


def test_new_request_that_fails_falls_back_to_the_first(rig, wait_until):
    error = LLMProviderError("[测试] 服务端太忙", kind="http", retryable=True)
    r = rig(FIRST, error, reminder=remind_first)
    r.send("[测试] 你好")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 第一次"
    assert len(r.provider.requests) == 2 and r.notices == []


def test_new_request_blocked_by_the_call_limit_falls_back_to_the_first(rig, wait_until):
    r = rig(FIRST, SECOND, reminder=remind_first)
    budget = iter([True, False])
    r.agent._consume_call_budget = lambda: next(budget)  # noqa: SLF001
    r.send("[测试] 你好")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 第一次" and len(r.provider.requests) == 1 and r.notices == []


def test_the_plain_talk_check_still_runs_on_the_new_output(rig, wait_until):
    r = rig(FIRST, BAD, BETTER, reminder=remind_first, plain_talk=guard())
    turns = []
    r.agent.turn_finished.connect(turns.append)
    r.send("[测试] 怎么了")
    assert wait_until(r.settled)
    assert r.shown() == "[测试] 就是烦，懂吧" and len(r.provider.requests) == 3
    assert turns[-1].plain_talk["used"] == "second" and turns[-1].attempts == 3


# ---- 整个程序：说了去睡，被告诉之后真的去睡 ----


def test_she_only_said_it_then_really_goes_to_sleep(make_app, tmp_path, wait_until):  # noqa: F811
    app = make_app(awake_settings(tmp_path))
    provider = ScriptedProvider(
        decision(say("[测试] 困了，我去睡了")),
        decision(say("[测试] 困了，我去睡了"), act("go_to_sleep", minutes=40)),
    )
    app.runner.set_provider(provider)
    send(app, "[测试] 不早了")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    assert request_text(provider) == ONLY_SAID_NOTE
    assert "困了，我去睡了" in provider.requests[1].messages[-2].content
    assert app.slumber.asleep
    assert display_text(app).count("[测试] 困了，我去睡了") == 1  # 只说了一遍


def test_she_may_answer_that_she_is_not_going_to_sleep(make_app, tmp_path, wait_until):  # noqa: F811
    app = make_app(awake_settings(tmp_path))
    same = decision(say("[测试] 再聊五分钟我就去睡了"))
    provider = ScriptedProvider(same, same, decision(say("[测试] 嗯")))
    app.runner.set_provider(provider)
    send(app, "[测试] 不早了")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    assert not app.slumber.asleep  # 程序不替她去睡
    assert display_text(app).count("[测试] 再聊五分钟我就去睡了") == 1
    # 没提去睡的一轮：只调用一次
    send(app, "[测试] 好")
    assert wait_until(lambda: len(provider.requests) == 3 and settled(app))


def test_really_using_the_action_needs_no_second_call(make_app, tmp_path, wait_until):  # noqa: F811
    app = make_app(awake_settings(tmp_path))
    provider = ScriptedProvider(decision(say("[测试] 我去睡了"), act("go_to_sleep", minutes=30)))
    app.runner.set_provider(provider)
    send(app, "[测试] 晚安")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert app.slumber.asleep
    everything = " ".join(message.content for message in provider.requests[0].messages)
    assert "要睡就得用这个动作" in everything  # 动作的说明里写清楚了


def test_the_user_can_turn_the_reminder_off(make_app, tmp_path, wait_until):  # noqa: F811
    settings = awake_settings(tmp_path)
    rest = settings.app.rest.model_copy(update={"remind_when_only_said": False})
    app = make_app(dataclasses.replace(settings, app=settings.app.model_copy(update={"rest": rest})))
    provider = ScriptedProvider(decision(say("[测试] 我去睡了")))
    app.runner.set_provider(provider)
    send(app, "[测试] 晚安")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert not app.slumber.asleep


def test_no_reminder_when_sleeping_is_not_open_to_her(make_app, tmp_path, wait_until):  # noqa: F811
    assert GO_TO_SLEEP in capabilities_up_to("L1")
    app = make_app(awake_settings(tmp_path))
    app.capabilities.set_granted(GO_TO_SLEEP, False)
    provider = ScriptedProvider(decision(say("[测试] 我去睡了")))
    app.runner.set_provider(provider)
    send(app, "[测试] 晚安")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert not app.slumber.asleep
