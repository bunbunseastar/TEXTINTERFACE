"""P15 情绪：心情、精力、无聊；九种情绪和组合（借自 dsh-emotion-state，MIT）。

- 数和规则（思路借自 dsh-emotion，MIT）：一件事把心情往目标值拉（m + target − m × pull）；心情随时间回到平静；
  精力跟一天里的时间走；没人理就越来越无聊；
- 她自己说的心情（决定里的 feeling）往那个方向拉一大步，不直接覆盖；
- 每一次变化记在记忆库的 emotion_log 里，重启接着用；
- 开放 L1 的「感受自己的情绪」才附上「你现在的状态」、才读她的 feeling；没有开放时照样计算；
- 「设置」→「她的情绪」页：现在的状态、一天的曲线、每一次变化的原因。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.actions.schemas import ActionResult
from ati.core.capabilities import FEEL_EMOTION, capabilities_up_to
from ati.core.conversation import Turn
from ati.core.protocol import ModelDecision, ModelOutputError, decision_schema, parse_model_output
from ati.emotion import model as em
from ati.emotion.model import EmotionState, signed
from ati.emotion.service import EmotionService
from ati.memory.database import MIGRATIONS, MemoryDatabase, latest_version
from ati.memory.store import MemoryStore
from ati.settings.manager import CapabilitiesSection
from test_app_smoke import make_settings, send, settled
from test_web_app import request_text, system_text

STATE_TITLE = "=" * 20 + " 你现在的状态 "


def at(hour: int, minute: int = 0, day: int = 7) -> float:
    return dt.datetime(2026, 12, day, hour, minute).timestamp()


# ---- 数和规则 ----


def test_pull_is_the_dsh_emotion_formula():
    assert em.pull(0, 2, 0.08) == 2
    assert em.pull(50, 2, 0.08) == pytest.approx(48)  # 心情很高时，好事也拉不上去多少
    assert em.pull(-50, -4, 0.1) == pytest.approx(-49)


def test_user_message_lifts_mood_and_ends_boredom():
    state = EmotionState(mood=-10, energy=50, boredom=80, at=at(14))
    after = em.apply_rule(state, em.RULES["user_message"])
    assert after.mood > state.mood and after.boredom < 20 and after.energy > state.energy
    failed = em.apply_rule(state, em.RULES["action_failed"], 3)
    assert failed.mood < state.mood and failed.energy < state.energy


def test_time_brings_mood_back_and_boredom_up():
    state = EmotionState(mood=60, energy=70, boredom=0, at=at(10))
    later = em.drift(state, at(13))
    assert later.mood == pytest.approx(30, abs=0.5)  # 三个小时回到一半
    assert later.boredom == pytest.approx(45, abs=0.5)  # 白天每小时涨 15
    night = em.drift(EmotionState(mood=0, energy=20, boredom=0, at=at(1)), at(4))
    assert night.boredom < 20  # 夜里涨得慢
    assert night.energy < 25
    # 离上次很久：数照样在范围里，不会无限地算下去
    far = em.drift(state, at(13) + 400 * 86400)
    assert far.boredom == 100 and abs(far.mood) < 1


def test_energy_follows_the_time_of_day():
    assert em.energy_baseline(at(3)) < 20 < em.energy_baseline(at(11))
    morning = em.drift(EmotionState(mood=0, energy=20, boredom=0, at=at(8)), at(11))
    assert morning.energy > 60


def test_her_feeling_moves_the_mood_but_does_not_overwrite_it():
    state = EmotionState(mood=-20, energy=60, boredom=10, at=at(15))
    mild = em.apply_feeling(state, "开心", 1)
    strong = em.apply_feeling(state, "开心", 3)
    assert state.mood < mild.mood < strong.mood < em.FEELINGS["开心"][0]
    tired = em.apply_feeling(state, "累", 2)
    assert tired.energy < state.energy
    bored = em.apply_feeling(state, "无聊", 2)
    assert bored.boredom > state.boredom


def test_labels_and_intensity():
    assert em.intensity(EmotionState(mood=31)) == 3 and em.intensity(EmotionState(mood=-13)) == 2
    assert em.intensity(EmotionState(mood=4)) == 0
    assert em.label(EmotionState(mood=40, energy=70)) == "开心"
    assert em.label(EmotionState(mood=0, energy=70, boredom=70)) == "无聊"
    assert em.label(EmotionState(mood=0, energy=15)) == "困了"
    assert em.label(EmotionState(mood=-40, energy=70)) == "难过"
    assert em.describe(EmotionState(mood=18.4, energy=62, boredom=10)) == "心情 +18（轻快）· 精力 62 · 无聊 10"


# ---- 决定里的 feeling ----


def test_feeling_in_the_decision():
    parsed = parse_model_output('{"actions": [], "feeling": {"mood": "委屈", "intensity": 3, "why": "[测试] 没人理"}}')
    assert parsed.feeling is not None and parsed.feeling.mood == "委屈" and parsed.feeling.intensity == 3
    assert json.loads(parsed.to_json())["feeling"]["why"] == "[测试] 没人理"
    assert parse_model_output('{"actions": [], "feeling": {"mood": "平静"}}').feeling.intensity == 2
    for bad in ('{"mood": "狂喜"}', '{"mood": "开心", "intensity": 5}', '{"mood": "开心", "extra": 1}'):
        with pytest.raises(ModelOutputError):
            parse_model_output('{"actions": [], "feeling": %s}' % bad)
    assert "feeling" not in decision_schema(["type_text"])["properties"]
    assert "feeling" in decision_schema(["type_text"], feeling=True)["properties"]


# ---- 九种情绪和组合（dsh-emotion-state）----


def test_nine_feelings_start_at_their_baselines():
    state = EmotionState(energy=70, boredom=10)
    dims = state.dims()
    # 1.15.0 加了「孤单」
    assert list(em.RADAR) == ["curious", "happy", "worry", "sad", "bored", "spent", "sour", "angry", "surprise", "lonely"]
    assert dims["lonely"] == 0 and state.dim("drowsy") == em.DROWSY_NEUTRAL
    assert dims["happy"] == 25 and dims["worry"] == 10 and dims["sad"] == 5 and dims["curious"] == 0
    assert dims["bored"] == 10 and dims["spent"] == 30  # 无聊就是 boredom，疲惫是 100 − 精力
    assert em.describe_dims(state).startswith("好奇 0 · 开心 25 · 担心 10")


def test_feelings_decay_with_their_own_half_lives():
    state = EmotionState(at=at(14)).with_feelings({"surprise": 80.0, "happy": 75.0, "sad": 45.0})
    later = em.drift(state, at(14, 15))
    assert later.dim("surprise") == pytest.approx(40, abs=0.5)  # 惊讶十五分钟掉一半
    much_later = em.drift(state, at(15, 30))
    assert much_later.dim("happy") == pytest.approx(25 + 50 / 2, abs=0.5)  # 开心 90 分钟回到一半（往基线 25）
    assert much_later.dim("sad") > 25  # 难过掉得慢（240 分钟）


def test_stress_gathers_from_sad_worry_angry_and_fades():
    state = EmotionState(at=at(14)).with_feelings({"sad": 45.0, "angry": 30.0})
    assert state.dim("stress") == pytest.approx((40 + 30) * em.STRESS_INFLOW)
    assert em.drift(state, at(16)).dim("stress") == pytest.approx(35 - 4)
    # 往下走不加压力
    assert state.with_feelings({"sad": 0.0}).dim("stress") == pytest.approx(35)


def test_sour_tops_out_at_40():
    assert EmotionState().with_feelings({"sour": 90.0}).dim("sour") == 40


def test_events_and_her_words_move_the_feelings():
    state = EmotionState(at=at(14))
    assert em.apply_rule(state, em.RULES["user_message"]).dim("happy") == 29
    assert em.apply_rule(state, em.RULES["learning_done"]).dim("curious") == 10
    assert em.apply_rule(state, em.RULES["action_failed"], 2).dim("angry") == 4
    hurt = em.apply_feeling(state, "委屈", 2)
    assert hurt.dim("sad") == pytest.approx(5 + (55 - 5) * 0.4) and hurt.dim("angry") == pytest.approx(16)
    calm = em.apply_feeling(hurt, "平静", 3)
    assert calm.dim("sad") < hurt.dim("sad") and calm.dim("angry") < hurt.dim("angry")
    assert set(em.FEELING_DIMS) == set(em.FEELINGS)  # 她能说的每个词都知道往哪几种情绪去


def test_combos_need_both_feelings_over_their_thresholds():
    state = EmotionState(energy=70).with_feelings({"sad": 40.0, "angry": 20.0})
    assert em.active_combos(state) == []
    state = state.with_feelings({"angry": 35.0})
    assert [c.name for c in em.active_combos(state)] == ["委屈"]
    tired_bored = EmotionState(energy=30, boredom=70)
    assert "麻木" in [c.name for c in em.active_combos(tired_bored)]
    assert {c.name for c in em.COMBOS} == {
        "嫉妒", "心疼", "委屈", "烦躁", "麻木", "来劲", "赌气", "焦躁", "被冷落", "闹别扭", "想找人",  # 后三个是 1.15.0 加的
    }


def test_she_is_told_which_feelings_are_high_but_not_the_combo_name(store, qapp):
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    service.on_feeling("委屈", 3, "[测试] 被说了")
    service.on_feeling("委屈", 3, "[测试] 还是")
    text = service.describe_for_model()
    assert "各种情绪（0 到 100，吃醋最多 40）：好奇" in text
    line = next(line for line in text.splitlines() if "同时偏高" in line)
    assert line.startswith("难过（") and "生气（" in line and "话少、收着" in line
    # 组合的名字不告诉她（「委屈」只出现在她自己说过的那几行里）
    assert all("你说自己「委屈」" in ln for ln in text.splitlines() if "委屈" in ln)


def test_feelings_are_recorded_and_old_rows_still_read(store, qapp):
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    service.on_feeling("好奇", 3, "[测试] 想知道")
    row = service.rows(since=0)[-1]
    assert json.loads(row["feelings"])["curious"] > 30 and json.loads(row["feelings_before"])["curious"] == 0
    again = EmotionService(store, clock=clock, tick=False)
    assert again.current().dim("curious") == pytest.approx(service.current().dim("curious"))
    detail = service.detail(row["id"])
    assert "好奇 0" in detail and "好奇 +" in detail and "压力" in detail


def test_v7_rows_without_feelings_upgrade(tmp_path, qapp):
    old = MemoryDatabase(tmp_path, migrations=MIGRATIONS[:7])
    old.open()
    old.conn.execute(
        "INSERT INTO emotion_log (at, kind, cause, mood, energy, boredom) VALUES (?, 'event', '[测试] 以前的', 12, 60, 5)",
        (at(14),),
    )
    old.close()
    db = MemoryDatabase(tmp_path)
    db.open()
    assert db.version() == latest_version() >= 8
    store = MemoryStore(db)
    service = EmotionService(store, clock=Clock(at(14)), tick=False)
    state = service.current()
    assert state.mood == 12 and state.dim("happy") == 25  # 以前的行没有各种情绪，按基线算
    assert "好奇 0" in service.detail(service.rows(since=0)[0]["id"])
    db.close()


# ---- 记在记忆库里 ----


@pytest.fixture
def store(tmp_path):
    db = MemoryDatabase(tmp_path)
    store = MemoryStore(db)
    store.start_session("test")
    yield store
    db.close()


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_changes_are_recorded_and_survive_a_restart(store, qapp):
    assert store.db.version() == latest_version() >= 7
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    service.on_user_message("[测试] 你好")
    service.on_user_message("（点了你给的选项「[测试] 好」）")
    clock.now += 60
    service.on_feeling("开心", 2, "[测试] 他回我了")
    rows = service.rows(dt.date(2026, 12, 7))
    assert [row["kind"] for row in rows] == ["event", "event", "feeling"]
    assert rows[0]["cause"] == "用户发来消息" and rows[0]["mood"] > rows[0]["mood_before"]
    assert rows[1]["cause"] == "用户点了你给的选项或画的图"
    assert rows[2]["feeling"] == "开心" and rows[2]["why"] == "[测试] 他回我了"
    mood = service.current().mood
    again = EmotionService(store, clock=clock, tick=False)
    assert again.current().mood == pytest.approx(mood)
    assert again.last_feeling()["feeling"] == "开心"


def test_a_stretch_of_chat_lifts_the_mood_only_once(store, qapp):
    """1.12.6，一次连续对话只触发一次来信加成"""
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    service.on_user_message("[测试] 你好")
    first = service.current()
    for _ in range(10):
        clock.now += 60
        service.on_user_message("[测试] 接着聊")
    later = service.current()
    assert later.mood <= first.mood + 0.5 and later.dim("happy") <= first.dim("happy") + 0.5
    assert [row["cause"] for row in service.rows(since=0)] == ["用户发来消息"]  # 后面的不单独记
    clock.now += 31 * 60  # 隔了半个多小时再来：算新的一段
    service.on_user_message("[测试] 我回来了")
    assert [row["cause"] for row in service.rows(since=0)][-1] == "用户发来消息"
    again = EmotionService(store, clock=clock, tick=False)  # 重启之后接着聊：也不算新的一段
    store.conn.execute("INSERT INTO messages (at, role, text) VALUES (?, 'user', '[测试] 刚说的')", (clock.now,))
    again = EmotionService(store, clock=clock, tick=False)
    clock.now += 60
    count = len(again.rows(since=0))
    again.on_user_message("[测试] 重启后")
    assert len(again.rows(since=0)) == count


def test_pin_undone_makes_her_cross(store, qapp):
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    before = service.current()
    service.on_pin_undone(1)
    once = service.current()
    service.on_pin_undone(3)
    thrice = service.current()
    assert once.dim("angry") > before.dim("angry") and once.dim("sad") > before.dim("sad") and once.mood < before.mood
    assert thrice.dim("angry") - once.dim("angry") > once.dim("angry") - before.dim("angry")
    assert service.rows(since=0)[-1]["cause"] == "你设的置顶被用户取消了（连续第 3 次）"


def test_time_only_writes_a_row_when_something_really_changed(store, qapp):
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    clock.now += 60
    service.settle()
    assert service.rows(since=0) == []
    clock.now += 2 * 3600
    service.settle()
    rows = service.rows(since=0)
    assert len(rows) == 1 and rows[0]["kind"] == "time" and rows[0]["boredom"] > 25
    assert "没有发生什么" in rows[0]["cause"]


def test_detail_shows_the_whole_story(store, qapp):
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    service.on_user_message("[测试] 你好")
    rows = service.rows(since=0)
    detail = service.detail(rows[-1]["id"])
    assert "用户发来消息" in detail and "之前：" in detail and "之后：" in detail and "变化：" in detail
    assert "前后两分钟里窗口里没有话" in detail
    assert service.detail(9999) == "这一条已经不在了。"


def test_speech_energy_is_not_blamed_on_time(store, qapp):
    """只说了几句话没单独记一行；之后随时间记的那一行要写上「说了几段话」，不能说成「没有发生什么」。"""
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    chatty = Turn(number=1, event="scheduled_wake", texts=())
    chatty.decision = parse_model_output(decision(*(say(f"[测试] {i}") for i in range(4))))
    chatty.results = [ActionResult(batch_id=1, index=i, action="type_text", status="ok", code="ok") for i in range(4)]
    service.on_turn(chatty, feelings=True)
    assert service.rows(since=0) == []
    clock.now += 16
    service.settle()
    rows = service.rows(since=0)
    assert len(rows) == 1 and rows[0]["kind"] == "time"
    assert "说了 4 段话" in rows[0]["cause"] and "没有发生什么" not in rows[0]["cause"]
    # 记过一次就清零
    clock.now += 3 * 3600
    service.settle()
    assert "没有发生什么" in service.rows(since=0)[-1]["cause"]


def test_a_turn_changes_the_mood(store, qapp):
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    turn = Turn(number=1, event="scheduled_wake", texts=())
    turn.decision = parse_model_output(
        decision(say("[测试] 一"), say("[测试] 二"), act("move_window", x=1, y=1),
                 feeling={"mood": "烦", "intensity": 2, "why": "[测试] 动不了"})
    )
    turn.results = [
        ActionResult(batch_id=1, index=0, action="type_text", status="ok", code="ok"),
        ActionResult(batch_id=1, index=1, action="type_text", status="ok", code="ok"),
        ActionResult(batch_id=1, index=2, action="move_window", status="denied", code="not_granted", message="[测试]"),
    ]
    service.on_turn(turn, feelings=False)
    rows = service.rows(since=0)
    assert len(rows) == 1 and "1 个动作没成（move_window）" in rows[0]["cause"] and "说了 2 段话" in rows[0]["cause"]
    assert rows[0]["mood"] < 0 and rows[0]["energy"] < rows[0]["energy_before"]
    # 没开放「感受自己的情绪」时不读她的 feeling；开放了才算
    service.on_turn(turn, feelings=True)
    assert service.rows(since=0)[-1]["kind"] == "feeling"

    # 只是说了几句话：精力少一点，但不单独记一行
    count = len(service.rows(since=0))
    chatty = Turn(number=4, event="scheduled_wake", texts=())
    chatty.decision = parse_model_output(decision(say("[测试] 一")))
    chatty.results = [ActionResult(batch_id=2, index=0, action="type_text", status="ok", code="ok")]
    energy = service.current().energy
    service.on_turn(chatty, feelings=True)
    assert len(service.rows(since=0)) == count and service.current().energy == pytest.approx(energy - 1, abs=0.1)

    # 用户暂停、停止：不怪她，心情不变
    paused = Turn(number=2, event="scheduled_wake", texts=(), failure="用户暂停了程序")
    count = len(service.rows(since=0))
    service.on_turn(paused, feelings=True)
    assert len(service.rows(since=0)) == count
    broken = Turn(number=3, event="scheduled_wake", texts=(), failure="模型后端调用失败")
    service.on_turn(broken, feelings=True)
    assert "没能回应" in service.rows(since=0)[-1]["cause"]


def test_what_she_sees(store, qapp):
    clock = Clock(at(14))
    service = EmotionService(store, clock=clock, tick=False)
    service.on_user_message("[测试] 你好")
    service.on_feeling("兴奋", 3, "[测试] 要出门")
    text = service.describe_for_model()
    assert text.startswith("现在：心情 +")
    assert "用户发来消息" in text and "你说自己「兴奋」（强度 3）：[测试] 要出门" in text
    assert "由你自己决定" in text
    # 很久以前的变化不再列出来
    clock.now += 7 * 3600
    assert "最近的变化" not in service.describe_for_model()


# ---- 在程序里 ----


def settings_at(tmp_path, level: str = "L5"):
    settings = make_settings(tmp_path)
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


def test_feel_emotion_is_in_l1():
    assert FEEL_EMOTION in capabilities_up_to("L1") and FEEL_EMOTION not in capabilities_up_to("L0")


def test_she_sees_her_state_and_can_say_how_she_feels(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path))
    provider = ScriptedProvider(
        decision(say("[测试] 嗯"), feeling={"mood": "开心", "intensity": 2, "why": "[测试] 有人来了"}),
        decision(say("[测试] 好")),
    )
    app.runner.set_provider(provider)
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    first = request_text(provider)
    assert STATE_TITLE in first and "用户发来消息" in first  # 用户的消息在她做决定之前就算进去了
    assert '"feeling"' in system_text(provider) and "委屈" in system_text(provider)
    assert "feeling" in provider.requests[0].response_schema["properties"]
    rows = app.emotion.rows(since=0)
    assert rows[-1]["kind"] == "feeling" and rows[-1]["feeling"] == "开心"
    assert rows[-1]["event_id"] is not None

    send(app, "[测试] 还在吗")
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    assert "你说自己「开心」" in request_text(provider)


def test_without_the_capability_she_does_not_see_it(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path))
    app.capabilities.set_granted(FEEL_EMOTION, False)
    provider = ScriptedProvider(decision(say("[测试] 嗯"), feeling={"mood": "开心", "intensity": 2, "why": ""}))
    app.runner.set_provider(provider)
    send(app, "[测试] 你好")
    assert wait_until(lambda: len(provider.requests) >= 1 and settled(app))
    assert STATE_TITLE not in request_text(provider) and '"feeling"' not in system_text(provider)
    kinds = [row["kind"] for row in app.emotion.rows(since=0)]
    assert "event" in kinds and "feeling" not in kinds  # 照样计算，只是不读她说的


def test_unlocking_tells_her_how_it_works(make_app, tmp_path):
    from ati.core.capability_notes import describe_revoked, describe_unlocked

    app = make_app(settings_at(tmp_path))
    lines = describe_unlocked([FEEL_EMOTION], registry=app.registry, permissions=app.permissions,
                              autonomy=lambda: app.scheduler.settings)
    assert len(lines) == 1 and "「感受自己的情绪」" in lines[0] and "feeling" in lines[0] and "委屈" in lines[0]
    assert describe_unlocked([FEEL_EMOTION], registry=app.registry, permissions=app.permissions,
                             autonomy=lambda: app.scheduler.settings, has_emotion=False) == []
    assert "不再附上" in describe_revoked([FEEL_EMOTION], permissions=app.permissions)[0]


def test_memory_off_means_no_emotion(make_app, tmp_path):
    from ati.settings.manager import MemorySection

    settings = settings_at(tmp_path)
    settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"memory": MemorySection(enabled=False)}))
    app = make_app(settings)
    assert app.emotion is None and not app.capability_available(FEEL_EMOTION)
    assert not app.context_builder.feelings_enabled()


def test_emotion_page(make_app, tmp_path, wait_until):
    from PySide6.QtWidgets import QMessageBox

    app = make_app(settings_at(tmp_path))
    app.open_settings()
    page = app.emotion_page
    assert page is not None and "她的情绪" in app.settings_window.page_titles()
    app.settings_window.show_page(page)  # 藏着的页不跟着刷新（1.32.0），切过去再看
    app.emotion.on_user_message("[测试] 你好")
    app.emotion.on_feeling("好奇", 2, "[测试] 想知道")
    assert page.table.rowCount() == 2
    assert page.table.item(0, 1).text() == "她自己说的" and "好奇" in page.table.item(0, 2).text()
    assert "好奇" in page.status_label.text()
    assert page.mood_gauge.value_label.text() == signed(app.emotion.current().mood)
    # 这个数跟着真实的时间慢慢回落，页面读的和这里读的隔了一小会儿：整套测试一起跑、机器忙的时候差过十万分之三（1.19.1）
    assert page.radar.values["curious"] == pytest.approx(app.emotion.current().dim("curious"), abs=0.01)
    # 每一条可以打开看详情：完整的原因、前后的数、她说的为什么
    viewer = page.show_detail(0)
    text = viewer.text.toPlainText()
    assert "她自己说的" in text and "「好奇」，强度 2" in text and "[测试] 想知道" in text and "之前：" in text
    viewer.close()
    page.table.selectRow(1)
    assert page.detail_button.isEnabled()
    page.detail_button.click()
    app.emotion.on_feeling("委屈", 3, "[测试] 一")
    app.emotion.on_feeling("委屈", 3, "[测试] 二")
    assert "委屈：难过" in page.combo_label.text()  # 用户看得到组合的名字
    assert page.table.rowCount() == 4
    assert len(page.curve.points) >= 4
    page.date_edit.setDate(page.date_edit.date().addDays(-1))
    assert page.table.rowCount() == 0
    page.today_button.click()
    original = QMessageBox.question
    QMessageBox.question = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    try:
        page.reset()
    finally:
        QMessageBox.question = original
    assert page.table.item(0, 1).text() == "用户调的" and app.emotion.current().mood == pytest.approx(0, abs=0.5)
    page.grab()  # 画得出来


def test_a_click_counts_before_she_decides(make_app, tmp_path, wait_until):
    app = make_app(settings_at(tmp_path))
    provider = ScriptedProvider(decision(say("[测试] 好")))
    app.runner.set_provider(provider)
    choice_id, _ = app.body.interaction.offer_choices(["[测试] 甲", "[测试] 乙"])
    app.body.window.display.choice_clicked.emit(choice_id, 0)
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "用户点了你给的选项或画的图" in request_text(provider)
