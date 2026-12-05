"""按意思想起来（P9）：向量模型接口、向量表、混合打分、后台算向量、开始一轮之前先想起来。

真正的向量模型不在测试里调用。ConceptEmbeddings 是一个假的向量模型：按「概念词」算向量
（「智齿」「牙」「拔牙」都算「牙齿」这个概念），所以字面完全不同、意思相近的两句话，向量也相近。
"""
from __future__ import annotations

import threading
import time

import pytest

from agent_rig import ScriptedProvider, decision, say
from ati.core.conversation import Turn
from ati.core.lore import Lore, LoreEntry, lore_key, parse_lore
from ati.core.recall import Recollection
from ati.llm.base import LLMProviderError
from ati.llm.embeddings import (
    EmbeddingClient,
    EmbeddingResult,
    OllamaEmbeddings,
    OpenAIEmbeddings,
    create_embedding_client,
    normalize,
)
from ati.llm.api_provider import ApiOptions
from ati.llm.ollama_provider import OllamaOptions
from ati.memory.database import MemoryDatabase, latest_version
from ati.memory.retrieval import LITERAL_ONLY, RecallWeights, relevance, semantic_strength
from ati.memory.semantic import ITEM_LORE, ITEM_MEMORY, SemanticMemory, Similarities, compare, pack, unpack
from ati.memory.service import MEMORIES_TITLE, MemoryService
from ati.memory.store import MemoryStore
from ati.settings.manager import ModelsConfig, ProviderConfig, RoleChoice
from fake_llm_server import Reply, ollama_embed_reply, openai_embeddings_reply

CONCEPTS = {
    "牙齿": ("牙", "智齿", "拔", "口腔", "牙医"),
    "猫": ("猫", "团子", "喵", "铲屎", "猫粮"),
    "出行": ("火车", "车票", "高铁", "出差", "旅行"),
    "工作": ("上班", "加班", "老板", "工作", "辞职"),
}
#: 宽松的打分：假模型的相似度分布和真的不一样
TEST_WEIGHTS = RecallWeights(floor=0.3, ceiling=0.9)


class ConceptEmbeddings(EmbeddingClient):
    """假的向量模型。可以让它变慢、出错；记下每次送来的文字。"""

    def __init__(self, model: str = "concept", *, delay: float = 0.0, fail: bool = False) -> None:
        super().__init__("fake", model)
        self.delay = delay
        self.fail = fail
        self.calls: list[list[str]] = []
        self._lock = threading.Lock()

    def embed(self, texts, cancel=None) -> EmbeddingResult:
        with self._lock:
            self.calls.append(list(texts))
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise LLMProviderError("[测试] 向量服务出错了", kind="http", status=500)
        vectors = []
        for text in texts:
            vector = [sum(text.count(word) for word in words) for words in CONCEPTS.values()]
            vectors.append(normalize([*vector, 0.35]))
        return EmbeddingResult(vectors, tokens=len(texts))

    @property
    def texts(self) -> list[str]:
        return [text for call in self.calls for text in call]


@pytest.fixture
def store(tmp_path):
    db = MemoryDatabase(tmp_path / "memory")
    db.open()
    memory_store = MemoryStore(db)
    yield memory_store
    db.close()


def add(store: MemoryStore, content: str, *, importance: int = 3) -> int:
    event = store.record_event("user_message", ["[测试]"])
    return store.add_memory(
        category="semantic", kind="user_stated", content=content, source_event_id=event, origin="user", importance=importance
    ).memory_id


def distinct(index: int) -> str:
    """互相不像的一条记忆（不会被当成重复的合并掉）。"""
    return "[测试] " + "".join(chr(0x4E00 + index * 97 + offset * 13) for offset in range(4))


def similarities(client: EmbeddingClient, query: str, store: MemoryStore) -> dict[int, float]:
    query_vector = client.embed([query]).vectors[0]
    rows = store.memories()
    vectors = client.embed([row["content"] for row in rows]).vectors
    return {int(row["id"]): sum(a * b for a, b in zip(query_vector, vector)) for row, vector in zip(rows, vectors)}


# ---- 向量模型接口 ----


def test_openai_embeddings_request_and_answer(fake_server):
    options = ApiOptions(base_url=f"{fake_server.url}/v1", api_key_env="EMB_KEY")
    client = OpenAIEmbeddings("zhipu", "embedding-3", options, lambda name: "sk-test-secret", dimensions=512)
    fake_server.add(openai_embeddings_reply([3.0, 4.0], [0.0, 2.0]))
    result = client.embed(["第一句", "第二句"])
    request = fake_server.received[-1]
    assert request.path == "/v1/embeddings"
    assert request.body == {"model": "embedding-3", "input": ["第一句", "第二句"], "dimensions": 512}
    assert request.headers["authorization"] == "Bearer sk-test-secret"
    # 应答顺序被打乱了：按 index 排回来；向量归一化
    assert result.vectors == [[0.6, 0.8], [0.0, 1.0]] and result.tokens == 7
    assert client.signature == "zhipu/embedding-3@512"


def test_openai_embeddings_errors_never_show_the_key(fake_server):
    options = ApiOptions(base_url=f"{fake_server.url}/v1", api_key_env="EMB_KEY")
    client = OpenAIEmbeddings("zhipu", "embedding-3", options, lambda name: "sk-test-secret")
    fake_server.add(Reply(401, {"error": {"message": "bad key sk-test-secret"}}))
    with pytest.raises(LLMProviderError) as caught:
        client.embed(["一句"])
    assert "sk-test-secret" not in str(caught.value)
    fake_server.add(openai_embeddings_reply([1.0, 0.0]))  # 送了两句，只回来一个
    with pytest.raises(LLMProviderError, match="个数不对"):
        client.embed(["一句", "两句"])
    fake_server.add(openai_embeddings_reply([0.0, 0.0]))
    with pytest.raises(LLMProviderError, match="全是 0"):
        client.embed(["一句"])
    with pytest.raises(LLMProviderError, match="空白"):
        client.embed(["   "])


def test_ollama_embeddings(fake_server):
    client = OllamaEmbeddings("local", "bge-m3", OllamaOptions(base_url=fake_server.url))
    fake_server.add(ollama_embed_reply([1.0, 1.0]))
    result = client.embed(["一句"])
    assert fake_server.received[-1].path == "/api/embed"
    assert fake_server.received[-1].body == {"model": "bge-m3", "input": ["一句"]}
    assert result.vectors[0] == pytest.approx([2**-0.5, 2**-0.5])
    assert client.signature == "local/bge-m3"


def test_embedding_client_follows_the_model_choice():
    providers = {
        "mock": ProviderConfig(type="mock", model="m"),
        "zhipu": ProviderConfig(type="api", model="glm", base_url="https://example.invalid/v4"),
        "claude": ProviderConfig(type="anthropic", model="c"),
    }
    assert create_embedding_client(ModelsConfig(providers=providers)) is None  # 没选：只按字面找
    chosen = ModelsConfig(providers=providers, roles={"embedding": RoleChoice(provider="zhipu", model="embedding-3")})
    client = create_embedding_client(chosen)
    assert isinstance(client, OpenAIEmbeddings) and client.signature == "zhipu/embedding-3"
    no_model = ModelsConfig(providers=providers, roles={"embedding": RoleChoice(provider="zhipu")})
    with pytest.raises(LLMProviderError, match="没有填模型名称"):
        create_embedding_client(no_model)
    with pytest.raises(ValueError, match="不能提供向量模型"):
        ModelsConfig(providers=providers, roles={"embedding": RoleChoice(provider="claude", model="x")})


# ---- 向量表 ----


def test_vectors_are_stored_per_model_and_removed_with_the_memory(store):
    assert store.db.version() == latest_version() >= 2
    first = add(store, "[测试] 一条记忆")
    vector = pack([0.6, 0.8])
    assert unpack(vector).tolist() == pytest.approx([0.6, 0.8])
    store.save_embeddings("a/1", [(ITEM_MEMORY, str(first), "h", 2, vector), (ITEM_LORE, "k", "k", 2, vector)])
    store.save_embeddings("b/2", [(ITEM_MEMORY, str(first), "h", 2, vector)])
    assert {row["item_type"] for row in store.load_embeddings("a/1")} == {ITEM_MEMORY, ITEM_LORE}
    # 用户删掉这条记忆：它的向量也删掉（每个模型的都删）
    assert store.delete_memory(first)
    assert [row["item_type"] for row in store.load_embeddings("a/1")] == [ITEM_LORE]
    assert store.load_embeddings("b/2") == []
    assert store.delete_embeddings("a/1") == 1 and store.load_embeddings("a/1") == []


def test_upgrading_an_old_database_backs_it_up_first(tmp_path):
    from ati.memory.database import MIGRATIONS

    old = MemoryDatabase(tmp_path / "memory", migrations=MIGRATIONS[:1])
    old.open()
    # 第一版的表：直接写，不经过现在的程序（现在的程序会写后来才有的列）
    old.conn.execute("INSERT INTO events (id, at, type) VALUES (1, 1, 'user_message')")
    old.conn.execute(
        "INSERT INTO memories (category, kind, content, source_event_id, origin, created_at, updated_at) "
        "VALUES ('semantic', 'observed', '[测试] 升级之前的记忆', 1, 'remember', 1, 1)"
    )
    old.close()

    upgraded = MemoryDatabase(tmp_path / "memory")
    upgraded.open()
    assert upgraded.version() == latest_version()
    assert any(f"before-v{latest_version()}" in path.name for path in upgraded.list_backups())
    assert MemoryStore(upgraded).memories()[0]["content"] == "[测试] 升级之前的记忆"
    upgraded.close()


# ---- 混合打分 ----


def test_without_vectors_search_is_exactly_as_before(store):
    add(store, "[测试] 阿禾上周拔了一颗智齿")
    add(store, "[测试] 阿禾养了一只猫叫团子")
    assert LITERAL_ONLY.semantic == 0 and relevance(0.5, None, LITERAL_ONLY) == pytest.approx(0.55 * 0.5)
    rows = store.search_memories("那颗牙还疼吗", semantic=None, include_important=False)
    assert all("智齿" not in row["content"] for row in rows)  # 字面上没有「智齿」：想不起来
    assert all(row["recall_cosine"] is None for row in rows)


def test_vectors_find_the_same_thing_said_differently(store):
    tooth = add(store, "[测试] 阿禾上周拔了一颗智齿")
    add(store, "[测试] 阿禾养了一只猫叫团子")
    add(store, "[测试] 阿禾下个月要坐高铁出差")
    client = ConceptEmbeddings()
    query = "那颗牙还疼吗"
    rows = store.search_memories(
        query, semantic=similarities(client, query, store), weights=TEST_WEIGHTS, include_important=False
    )
    assert [row["id"] for row in rows] == [tooth]  # 只有意思相近的那条：猫和出差的不相干，低于下限
    assert rows[0]["recall_cosine"] > 0.9 and rows[0]["recall_literal"] == 0


def test_semantic_strength_uses_floor_and_ceiling():
    weights = RecallWeights(floor=0.5, ceiling=0.8)
    assert semantic_strength(0.4, weights) == 0 and semantic_strength(0.95, weights) == 1
    assert semantic_strength(0.65, weights) == pytest.approx(0.5)
    assert semantic_strength(None, weights) == 0
    # 没有向量的条目：意思那一份并给字面
    assert relevance(0.5, None, weights) == pytest.approx((weights.semantic + weights.literal) * 0.5)


def test_lore_is_recalled_by_meaning_too():
    lore = Lore(
        parse_lore(
            "## 我的习惯\n- 每次看完牙医都要吃一碗冰淇淋\n- 讨厌坐火车，总是晕车\n\n## 我和团子\n- 团子是一只橘色的猫\n"
        )
    )
    client = ConceptEmbeddings()
    query = "拔完智齿了"
    query_vector = client.embed([query]).vectors[0]
    semantic = {
        lore_key(entry): sum(a * b for a, b in zip(query_vector, client.embed([entry.text]).vectors[0]))
        for entry in lore.entries
    }
    assert lore.recall(query) == []  # 只按字面：一条都想不起来
    recalled = lore.recall(query, semantic=semantic, weights=TEST_WEIGHTS)
    assert [entry.text for entry in recalled] == ["每次看完牙医都要吃一碗冰淇淋"]


# ---- 后台算向量 ----


@pytest.fixture
def semantic(qapp, store):
    created: list[SemanticMemory] = []

    def _make(client: EmbeddingClient | None = None, **kwargs) -> SemanticMemory:
        instance = SemanticMemory(store, **kwargs)
        instance.set_client(client)
        created.append(instance)
        return instance

    yield _make
    for instance in created:
        instance.close()


def test_sync_embeds_memories_and_lore_in_batches_and_keeps_them(semantic, store, wait_until):
    for index in range(20):
        add(store, distinct(index))
    client = ConceptEmbeddings()
    first = semantic(client)
    first.set_lore([LoreEntry("我和团子", "团子是一只橘色的猫")])
    first.sync()
    assert wait_until(lambda: first.status().memories_done == 20 and first.status().lore_done == 1)
    assert [len(call) for call in client.calls] == [16, 5]  # 一次最多 16 条
    assert "我和团子：团子是一只橘色的猫" in client.texts  # 资料带着标题一起算
    assert first.status().requests_today == 2 and first.pending() == []
    first.close()

    # 重新启动：已经算好的从数据库读进来，不再重算
    again = ConceptEmbeddings()
    second = semantic(again)
    second.set_lore([LoreEntry("我和团子", "团子是一只橘色的猫")])
    assert second.pending() == [] and again.calls == []


def test_edited_memories_and_a_new_model_are_recomputed(semantic, store, wait_until):
    memory_id = add(store, "[测试] 阿禾在学游泳")
    client = ConceptEmbeddings()
    vectors = semantic(client)
    vectors.sync()
    assert wait_until(lambda: vectors.pending() == [] and not vectors.status().syncing)
    store.edit_memory(memory_id, content="[测试] 阿禾在学弹钢琴", category="semantic", kind="user_stated", importance=3, confidence=0.9)
    assert [item[1] for item in vectors.pending()] == [str(memory_id)]  # 文字改了：要重算
    vectors.sync()
    assert wait_until(lambda: vectors.pending() == [] and not vectors.status().syncing)
    assert client.texts[-1] == "[测试] 阿禾在学弹钢琴"

    other = ConceptEmbeddings("another-model")
    vectors.set_client(other)  # 换了模型：以前算的不能用
    assert vectors.status().memories_done == 0 and vectors.signature == "fake/another-model"
    vectors.sync()
    assert wait_until(lambda: vectors.status().memories_done == 1)
    assert {row["item_key"] for row in store.load_embeddings("fake/concept")} == {str(memory_id)}  # 旧模型的留着


def test_failures_are_reported_and_retried_later(semantic, store, wait_until):
    add(store, "[测试] 一条记忆")
    client = ConceptEmbeddings(fail=True)
    vectors = semantic(client)
    vectors.sync()
    assert wait_until(lambda: "[测试] 向量服务出错了" in vectors.status().error)
    assert vectors.status().memories_done == 0
    assert vectors._sync_timer.isActive()  # 过一会儿再试
    client.fail = False
    vectors.sync()
    assert wait_until(lambda: vectors.status().memories_done == 1 and vectors.status().error == "")


def test_daily_limit_stops_requests(semantic, store, wait_until):
    for index in range(20):
        add(store, distinct(index))
    client = ConceptEmbeddings()
    vectors = semantic(client, max_requests_per_day=1)
    vectors.sync()
    assert wait_until(lambda: vectors.status().memories_done == 16 and not vectors.status().syncing)
    found: list = []
    vectors.lookup("[测试] 随便问问", found.append)
    assert found == [None]  # 今天的次数用完了：只按字面
    assert len(client.calls) == 1 and vectors.status().requests_today == 1


def test_lookup_compares_the_topic_with_everything(semantic, store, wait_until):
    tooth = add(store, "[测试] 阿禾拔了智齿")
    cat = add(store, "[测试] 团子又挑食了")
    client = ConceptEmbeddings()
    vectors = semantic(client)
    vectors.set_lore([LoreEntry("我的习惯", "看完牙医要吃冰淇淋")])
    vectors.sync()
    assert wait_until(lambda: vectors.pending() == [] and not vectors.status().syncing)
    found: list[Similarities | None] = []
    vectors.lookup("牙还疼吗", found.append)
    assert wait_until(lambda: found)
    result = found[0]
    assert result is not None and result.memory[tooth] > 0.9 > result.memory[cat]
    assert list(result.lore.values())[0] > 0.9
    calls = len(client.calls)
    vectors.lookup("牙还疼吗", found.append)  # 同一段话：不再算
    assert wait_until(lambda: len(found) == 2) and len(client.calls) == calls


def test_without_a_model_nothing_is_sent(semantic, store):
    add(store, "[测试] 一条记忆")
    vectors = semantic(None)
    found: list = []
    vectors.lookup("[测试] 问问", found.append)
    vectors.sync()
    assert found == [None] and not vectors.available and vectors.status().memories_total == 0


def test_compare_skips_vectors_of_another_size():
    from array import array

    snapshot = [((ITEM_MEMORY, "1"), ("h", array("f", [1.0, 0.0]))), ((ITEM_MEMORY, "2"), ("h", array("f", [1.0])))]
    assert compare(array("f", [1.0, 0.0]), snapshot).memory == {1: 1.0}


# ---- 开始一轮之前先想起来 ----


def turn_with(texts: tuple[str, ...]) -> Turn:
    return Turn(number=1, event="user_message", texts=texts, at=0.0)


def test_recollection_prepares_then_uses_the_vectors(semantic, store, wait_until):
    tooth = add(store, "[测试] 阿禾拔了智齿")
    client = ConceptEmbeddings()
    vectors = semantic(client)
    vectors.sync()
    assert wait_until(lambda: vectors.pending() == [] and not vectors.status().syncing)
    service = MemoryService(store)
    recollection = Recollection(memory=service, semantic=vectors, weights=lambda: TEST_WEIGHTS)
    done: list[bool] = []
    recollection.prepare(("那颗牙还疼吗",), [], lambda: done.append(True))
    assert wait_until(lambda: done == [True])
    sections = dict(recollection(turn_with(("那颗牙还疼吗",)), []))
    assert f"#{tooth}" in sections[MEMORIES_TITLE]
    recollection.prepare(("那颗牙还疼吗",), [], lambda: done.append(True))  # 已经算过：马上好
    assert done == [True, True]


def test_recollection_does_not_wait_forever(semantic, store, wait_until):
    add(store, "[测试] 阿禾拔了智齿")
    vectors = semantic(ConceptEmbeddings(delay=1.5))
    recollection = Recollection(memory=MemoryService(store), semantic=vectors, wait_seconds=lambda: 0.2)
    done: list[float] = []
    started = time.monotonic()
    recollection.prepare(("牙还疼吗",), [], lambda: done.append(time.monotonic() - started))
    assert wait_until(lambda: done, timeout_ms=1000)
    assert done[0] < 1.0
    # 这一次只按字面：没有「智齿」两个字，想不起来
    assert MEMORIES_TITLE not in dict(recollection(turn_with(("牙还疼吗",)), []))
    wait_until(lambda: False, timeout_ms=1600)
    assert done == [done[0]]  # 后来算好了也不会再叫一次


def test_recollection_without_vectors_is_ready_at_once(store):
    recollection = Recollection(memory=MemoryService(store))
    done: list[bool] = []
    recollection.prepare(("随便",), [], lambda: done.append(True))
    assert done == [True]


# ---- Agent：想好了再开口 ----


class HeldPreparation:
    """假的「开始一轮之前的准备」：记下每次要准备什么，由测试决定什么时候好。"""

    def __init__(self, *, at_once: bool = False) -> None:
        self.at_once = at_once
        self.calls: list[tuple[tuple[str, ...], int]] = []
        self.waiting: list = []

    def __call__(self, texts, history, done) -> None:
        self.calls.append((tuple(texts), len(history)))
        if self.at_once:
            done()
        else:
            self.waiting.append(done)

    def finish(self, index: int = -1) -> None:
        self.waiting.pop(index)()


def test_agent_waits_until_prepared_before_calling_the_model(rig, wait_until):
    preparation = HeldPreparation()
    r = rig(decision(say("[测试] 想好了")), prepare=preparation)
    r.send("[测试] 牙还疼吗")
    wait_until(lambda: False, timeout_ms=200)
    assert preparation.calls == [(("[测试] 牙还疼吗",), 0)]
    assert r.provider.requests == [] and r.agent.state == "idle" and r.agent.pending_messages == 1
    preparation.finish()
    assert wait_until(lambda: "[测试] 想好了" in r.shown() and r.settled())
    assert len(r.provider.requests) == 1 and "[测试] 牙还疼吗" in r.last_user_message()


def test_preparing_starts_while_she_waits_for_more_messages(rig, wait_until):
    preparation = HeldPreparation(at_once=True)
    r = rig(decision(say("[测试] 一起回")), prepare=preparation, reply_delay_seconds=0.3, max_reply_delay_seconds=10)
    r.send("[测试] 第一条")
    assert preparation.calls == [(("[测试] 第一条",), 0)]  # 一收到就开始准备，不等那 0.3 秒
    r.send("[测试] 第二条")
    assert preparation.calls[-1] == (("[测试] 第一条", "[测试] 第二条"), 0)
    assert wait_until(lambda: "[测试] 一起回" in r.shown() and r.settled())
    assert len(preparation.calls) == 2 and len(r.provider.requests) == 1  # 开始的时候已经准备好了，不再准备一次


def test_a_stale_preparation_is_ignored(rig, wait_until):
    preparation = HeldPreparation()
    r = rig(decision(say("[测试] 回两条")), prepare=preparation)
    r.send("[测试] 第一条")
    r.send("[测试] 第二条")  # 还在准备第一条：改成准备两条
    assert [call[0] for call in preparation.calls] == [("[测试] 第一条",), ("[测试] 第一条", "[测试] 第二条")]
    preparation.finish(0)  # 第一条的准备好了：已经过时，不开始
    wait_until(lambda: False, timeout_ms=150)
    assert r.provider.requests == []
    preparation.finish()
    assert wait_until(lambda: "[测试] 回两条" in r.shown() and r.settled())
    request = r.last_user_message()
    assert "[测试] 第一条" in request and "[测试] 第二条" in request and len(r.provider.requests) == 1


def test_a_broken_preparation_does_not_stop_her(rig, wait_until):
    def broken(texts, history, done):
        raise RuntimeError("[测试] 准备出错")

    r = rig(decision(say("[测试] 照样回")), prepare=broken)
    r.send("[测试] 你好")
    assert wait_until(lambda: "[测试] 照样回" in r.shown() and r.settled())


# ---- 程序里 ----

from test_app_smoke import make_settings, send, settled  # noqa: E402
from test_memory_app import WITH_MEMORY, make_app  # noqa: E402,F401 - make_app 是 fixture


def app_with_vectors(make_app, tmp_path, wait_until, *contents: str):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    ids = []
    for content in contents:
        ids.append(
            app.memory_store.add_memory(
                category="episodic", kind="user_stated", content=content,
                source_event_id=app.memory_store.record_event("user_message"), origin="user",
            ).memory_id
        )
    client = ConceptEmbeddings()
    app.semantic.set_client(client)
    app.semantic.sync()
    assert wait_until(lambda: app.semantic.pending() == [] and not app.semantic.status().syncing)
    return app, client, ids


def test_she_remembers_what_was_said_differently(make_app, tmp_path, wait_until):
    app, client, _ids = app_with_vectors(
        make_app, tmp_path, wait_until, "[测试] 阿禾上周拔了一颗智齿", "[测试] 阿禾的猫叫团子"
    )
    provider = ScriptedProvider(decision(say("[测试] 好些了吗")))
    app.runner.set_provider(provider)
    send(app, "那颗牙还疼吗")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    request = provider.requests[-1].messages[-1].content
    assert MEMORIES_TITLE in request and "[测试] 阿禾上周拔了一颗智齿" in request
    assert "团子" not in request  # 不相干的那条没有想起来
    assert "那颗牙还疼吗" in client.texts  # 话题算过向量


def test_recall_action_finds_by_meaning(make_app, tmp_path, wait_until):
    from agent_rig import act

    app, _client, _ids = app_with_vectors(make_app, tmp_path, wait_until, "[测试] 阿禾下个月坐高铁出差")
    provider = ScriptedProvider(decision(act("recall", query="她要去旅行吗")), decision())
    app.runner.set_provider(provider)
    send(app, "[测试] 你记得吗")
    assert wait_until(lambda: len(app.conversation.finished_turns()) >= 1 and settled(app))
    result = app.conversation.finished_turns()[0].results[0]
    assert result.status == "ok"
    assert [memory["content"] for memory in result.data["memories"]] == ["[测试] 阿禾下个月坐高铁出差"]


def test_new_memories_get_vectors_after_the_turn(make_app, tmp_path, wait_until):
    from agent_rig import act

    app, client, _ids = app_with_vectors(make_app, tmp_path, wait_until)
    remember = act("remember", content="[测试] 用户养了一只猫", category="semantic", kind="user_stated")
    provider = ScriptedProvider(decision(say("[测试] 记住了"), remember))
    app.runner.set_provider(provider)
    app.semantic._sync_timer.setInterval(0)
    send(app, "[测试] 我养了一只猫")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
    app.semantic.schedule_sync(0)
    assert wait_until(lambda: "[测试] 用户养了一只猫" in client.texts)


def test_the_chosen_embedding_model_is_used(make_app, tmp_path):
    models = ModelsConfig(
        providers={
            "mock": ProviderConfig(type="mock", model="m"),
            "emb": ProviderConfig(type="api", model="chat", base_url="http://127.0.0.1:9/v1"),
        },
        roles={"embedding": RoleChoice(provider="emb", model="embedding-x")},
    )
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY, models=models))
    assert app.semantic.available and app.semantic.signature == "emb/embedding-x"
    assert app.agent._prepare is not None


def test_no_embedding_model_means_literal_only(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    assert app.semantic is not None and not app.semantic.available
    provider = ScriptedProvider(decision(say("[测试] 照常")))
    app.runner.set_provider(provider)
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(app.conversation.finished_turns()) == 1 and settled(app))
