"""1.12.5：对话长度和滚动摘要。

- 原文攒够了，最早的一半在后台压进摘要；两次之间交给模型的开头不变（缓存能命中）；
- 自我认识（按话题变）放到后面，不打断前面的缓存；
- 没有模型、关掉摘要、压失败：原文照样一批一批地挪；
- 摘要存进记忆库，下次启动接着用；上一次运行没压进去的，启动时补压；
- 服务商报的缓存命中数记下来。
"""
from __future__ import annotations

import json

import pytest

from agent_rig import DECISION_PROMPT, SYSTEM_PROMPT, ScriptedProvider

from ati.actions import ActionResult, PermissionManager, build_default_registry, build_observation
from ati.core.character import CharacterLoader
from ati.core.context import HISTORY_TRUNCATED_NOTE, ContextBuilder
from ati.core.conversation import Conversation
from ati.core.history_summary import STATE_KEY, SUMMARY_TITLE, HistoryFolder, render_turns
from ati.core.protocol import parse_model_output
from ati.llm.api_provider import cached_tokens
from ati.llm.base import LLMProviderError
from ati.memory.database import MemoryDatabase
from ati.memory.store import MemoryStore
from ati.settings import AgentSection
from test_app_smoke import make_app  # noqa: F401 - fixture

SAY = '{"actions": [{"action": "type_text", "params": {"text": "%s"}}]}'


def summary_reply(text: str) -> str:
    return json.dumps({"summary": text}, ensure_ascii=False)


@pytest.fixture
def store(tmp_path):
    db = MemoryDatabase(tmp_path / "db")
    store = MemoryStore(db)
    store.start_session("test")
    yield store
    db.close()


class Setup:
    def __init__(self, rig, *, provider=None, store=None, self_summary=None, **config):
        self.r = rig()
        self.config = AgentSection(**config)
        self.provider = provider
        self.folder = HistoryFolder(
            lambda: self.config,
            provider_for=(lambda: provider) if provider is not None else None,
            store=store,
        )
        self.builder = ContextBuilder(
            system_prompt=SYSTEM_PROMPT,
            decision_prompt=DECISION_PROMPT,
            character=self.r.builder._character,
            registry=self.r.registry if hasattr(self.r, "registry") else build_default_registry(),
            permissions=self.r.permissions,
            config=self.config,
            self_summary=self_summary,
            history_window=self.folder.window,
        )
        self.conversation = Conversation()

    def talk(self, text: str, reply: str | None = None) -> None:
        turn = self.conversation.begin("user_message", (text,))
        turn.decision = parse_model_output(SAY % (reply or f"回{text}"))
        turn.results = [ActionResult(batch_id=1, index=0, action="type_text", status="ok", code="ok")]
        turn.finished = True
        self.folder.after_turn(self.conversation.finished_turns())

    def request(self, text: str = "现在"):
        current = self.conversation.begin("user_message", (text,))
        request = self.builder.build(
            current, self.conversation.finished_turns(), build_observation(self.r.body, self.r.permissions)
        )
        self.conversation._turns.remove(current)
        return request

    def all_text(self, request) -> str:
        return "\n".join(message.content for message in request.messages[1:])


def test_old_turns_are_folded_into_a_summary(rig, wait_until):
    provider = ScriptedProvider(summary_reply("[测试] 你们聊了消息0到消息5。"))
    s = Setup(rig, provider=provider, max_history_turns=6)
    for index in range(5):
        s.talk(f"消息{index}。")
    assert not s.folder.busy and s.folder.cut == 0  # 还没到 6 轮
    s.talk("消息5。")
    assert s.folder.busy
    assert wait_until(lambda: not s.folder.busy)
    # 压了最早的 3 轮，原文留后 3 轮
    assert s.folder.cut == 3 and s.folder.text == "[测试] 你们聊了消息0到消息5。"
    sent = provider.requests[0].messages[1].content
    assert "用户：消息0。" in sent and "你：回消息2。" in sent and "消息3。" not in sent
    request = s.request()
    text = s.all_text(request)
    assert SUMMARY_TITLE in request.messages[1].content
    assert "[测试] 你们聊了消息0到消息5。" in request.messages[1].content
    assert all(f"消息{index}。" in text for index in (3, 4, 5))
    assert all(f"\"\"\"\n消息{index}。" not in text for index in (0, 1, 2))
    assert HISTORY_TRUNCATED_NOTE not in text


def test_the_start_of_the_request_stays_the_same_between_folds(rig, wait_until):
    """两次压缩之间，前面的消息一字不变：服务商的前缀缓存命中得上。以前每来一轮挤掉最早的一轮，开头天天变。"""
    provider = ScriptedProvider(summary_reply("[测试] 摘要一"), summary_reply("[测试] 摘要二"))
    s = Setup(rig, provider=provider, max_history_turns=6, self_summary=lambda current, history: f"[测试] 按话题：{current.texts}")
    for index in range(6):
        s.talk(f"消息{index}。")
    assert wait_until(lambda: not s.folder.busy)
    before = s.request("问题甲").messages
    s.talk("消息6。")
    s.talk("消息7。")
    after = s.request("问题乙").messages
    shared = len(before) - 1  # 最后一条是这一次的事情，本来就不同
    assert [m.content for m in after[:shared]] == [m.content for m in before[:shared]]
    # 自我认识按话题变，放在最后那条里，不在前面
    assert "按话题" in after[-1].content and all("按话题" not in m.content for m in after[:-1])


def test_without_a_model_turns_still_move_in_batches(rig):
    s = Setup(rig, provider=None, max_history_turns=6)
    for index in range(6):
        s.talk(f"消息{index}。")
    assert s.folder.cut == 3 and s.folder.text == ""
    assert "没有可以用来压摘要的模型" in s.folder.last_result
    s.talk("消息6。")
    assert s.folder.cut == 3  # 没到下一批，不挪
    request = s.request()
    assert request.messages[1].content.startswith(HISTORY_TRUNCATED_NOTE)
    assert "消息2。" not in s.all_text(request) and "消息3。" in s.all_text(request)


def test_summary_can_be_turned_off(rig):
    provider = ScriptedProvider(summary_reply("[测试] 不该用上"))
    s = Setup(rig, provider=provider, max_history_turns=4, summarize_history=False)
    for index in range(4):
        s.talk(f"消息{index}。")
    assert s.folder.cut == 2 and not provider.requests


def test_a_failed_fold_still_moves_on(rig, wait_until):
    provider = ScriptedProvider(LLMProviderError("[测试] 断网", kind="network"), "不是 JSON")
    s = Setup(rig, provider=provider, max_history_turns=4)
    for index in range(4):
        s.talk(f"消息{index}。")
    assert wait_until(lambda: not s.folder.busy)
    assert s.folder.cut == 2 and s.folder.text == "" and "压摘要失败" in s.folder.last_result
    s.talk("消息4。")
    s.talk("消息5。")
    assert wait_until(lambda: not s.folder.busy)
    assert s.folder.cut == 4 and "没有给出摘要" in s.folder.last_result


def test_long_turns_are_folded_before_the_length_cap_trims_them(rig, wait_until):
    provider = ScriptedProvider(summary_reply("[测试] 很长的几轮"))
    s = Setup(rig, provider=provider, max_history_turns=20, max_history_chars=3000)
    for index in range(5):
        s.talk(f"消息{index}。" + "长" * 500)
    assert wait_until(lambda: not s.folder.busy)
    assert s.folder.cut >= 2 and s.folder.text == "[测试] 很长的几轮"


def test_quiet_wakes_are_moved_without_a_call(rig):
    provider = ScriptedProvider()
    s = Setup(rig, provider=provider, max_history_turns=4)
    for _ in range(4):
        turn = s.conversation.begin("scheduled_wake")
        turn.decision = parse_model_output('{"actions": []}')
        turn.finished = True
        s.folder.after_turn(s.conversation.finished_turns())
    assert s.folder.cut == 2 and not provider.requests
    assert render_turns(s.conversation.finished_turns()) == ""


def test_the_summary_survives_a_restart_and_catches_up(rig, store, wait_until, tmp_path):
    provider = ScriptedProvider(summary_reply("[测试] 第一次运行的摘要"))
    s = Setup(rig, provider=provider, store=store, max_history_turns=4)
    for index in range(4):
        s.talk(f"消息{index}。")
    assert wait_until(lambda: not s.folder.busy)
    assert store.get_state(STATE_KEY)["text"] == "[测试] 第一次运行的摘要"
    until = store.get_state(STATE_KEY)["until"]
    # 第一次运行最后还有两句没压进去（记在记忆库里）
    event = store.record_event("user_message", (), at=until + 10)
    store.conn.execute("INSERT INTO messages (at, role, text, event_id) VALUES (?, 'user', ?, ?)", (until + 10, "[测试] 最后一句", event))
    store.conn.execute("INSERT INTO messages (at, role, text, event_id) VALUES (?, 'character', ?, ?)", (until + 11, "[测试] 她回的", event))

    store.end_session()
    store.start_session("test")
    later = ScriptedProvider(summary_reply("[测试] 接上了"))
    folder = HistoryFolder(lambda: AgentSection(max_history_turns=4), provider_for=lambda: later, store=store)
    assert folder.text == "[测试] 第一次运行的摘要" and folder.cut == 0
    folder.catch_up(store.session_id)
    assert wait_until(lambda: not folder.busy)
    sent = later.requests[0].messages[1].content
    assert "[测试] 第一次运行的摘要" in sent and "用户：[测试] 最后一句" in sent and "你：[测试] 她回的" in sent
    assert "消息0。" not in sent  # 已经压进去的不再压
    assert folder.text == "[测试] 接上了" and store.get_state(STATE_KEY)["until"] == until + 11
    folder.catch_up(store.session_id)
    assert not folder.busy  # 没有新的了，不再调用
    folder.clear()
    assert store.get_state(STATE_KEY)["text"] == ""
    folder.close()


def test_cached_tokens_are_read_from_the_usage():
    assert cached_tokens({"prompt_tokens": 100, "prompt_cache_hit_tokens": 80}) == 80  # DeepSeek
    assert cached_tokens({"prompt_tokens_details": {"cached_tokens": 64}}) == 64  # OpenAI 一类
    assert cached_tokens({"prompt_tokens": 100}) == 0


def test_cached_tokens_reach_the_turn_and_the_stats(rig, wait_until):
    from ati.core.runtime_stats import RuntimeStats
    from ati.dev.status_page import cache_text
    from ati.llm.base import LLMResponse, TokenUsage

    reply = LLMResponse(text='{"actions": []}', provider="scripted", model="m",
                        usage=TokenUsage(prompt_tokens=1000, completion_tokens=10, cached_tokens=900))
    r = rig(reply)
    finished = []
    r.agent.turn_finished.connect(finished.append)
    r.agent.handle_user_message("[测试] 你好")
    assert wait_until(lambda: finished)
    assert finished[0].cached_tokens == 900
    stats = RuntimeStats()
    stats.record_turn(finished[0])
    assert cache_text(stats.counts) == "（缓存命中 900，90%）"


def test_context_page_saves_and_estimates(make_app, tmp_path):  # noqa: F811
    from test_app_smoke import make_settings

    from ati.settings.web_store import AgentStore

    app = make_app(make_settings(tmp_path))
    app.open_settings()
    page = app.context_page
    assert "固定部分" in page.cost_text() and "近期原文：平时 10–20 轮" in page.cost_text()
    page.turns_box.setValue(8)
    page.summary_chars_box.setValue(800)
    assert "平时 4–8 轮" in page.cost_text()
    page.save()
    assert app.agent_settings.max_history_turns == 8 and app.context_builder._config.max_history_turns == 8
    saved = json.loads((app.settings.data_dir / "agent.json").read_text(encoding="utf-8"))
    assert saved["settings"] == {"max_history_turns": 8, "max_summary_chars": 800}
    assert AgentStore(app.settings.data_dir).apply(app.settings.app.agent).max_history_turns == 8
    page.reset()
    assert page.turns_box.value() == 20


def test_a_long_summary_keeps_the_newest_part():
    from ati.core.history_summary import trim_summary

    short = "甲。" * 500  # 1000 字，上限 800：没超过 1.5 倍，不剪
    assert trim_summary(short, 800) == short
    long = "最早的事。" * 300 + "最近的事：要去配眼镜。"
    trimmed = trim_summary(long, 800)
    assert trimmed.startswith("（更早的略）") and trimmed.endswith("最近的事：要去配眼镜。")
    assert len(trimmed) <= 800 + 10 and "（更早的略）最早的事。" in trimmed
