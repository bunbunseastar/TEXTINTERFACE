"""1.15.0 情绪拟真与睡觉：孤单、困意；被冷落、好久不见；她自己去睡觉，睡着时不回话，弄好几次才醒。

- 「用户在电脑前却很久不理她、她自己也没事做」→ 孤单、难过往上走；程序关了几天才打开 → 好久不见；
- 困意醒着慢慢涨，睡着掉得快（比人快）；什么时候睡、睡多久由她自己说（go_to_sleep）；
- 睡着时用户的消息先收着（不调用模型），晃、连点、按、拖窗口够了次数才醒；托盘「叫醒她」一定醒；
- 醒了接不接着睡由她自己决定（程序只把事实告诉她），没有固定台词；
- 她藏起来的窗口被用户连着打开几次之后，过一阵才能再藏（用户说了算）。

模型的回应由 ScriptedProvider 按脚本给出（不是模型），文字都带 [测试] 标记。
"""
from __future__ import annotations

import dataclasses
import datetime as dt

import pytest

from agent_rig import ScriptedProvider, act, decision, say
from ati.actions.schemas import CODE_USER_REOPENED
from ati.core.capabilities import capabilities_up_to
from ati.core.capability_notes import describe_unlocked, limits_of
from ati.core.events import WINDOW_CLICKED, WINDOW_MOVED, WINDOW_SHAKEN
from ati.core.scheduler import BLOCK_ASLEEP
from ati.body.terminal.window import ASLEEP_SUFFIX
from ati.emotion import model as em
from ati.emotion import tendencies
from ati.emotion.model import EmotionState
from ati.emotion.service import NEGLECT_AFTER_SECONDS, EmotionService
from ati.emotion.slumber import (
    ASLEEP_NOTICE,
    BY_ALARM,
    BY_USER,
    DISTURBED,
    GO_TO_SLEEP,
    NATURAL,
    WOKE_SECONDS,
    Slumber,
    saved_asleep,
)
from ati.memory.database import MemoryDatabase
from ati.memory.store import MemoryStore
from ati.settings.manager import AutonomySection, LimitsSection, RestSection
from test_app_smoke import display_text, make_app, send, settled  # noqa: F401 - make_app 是 fixture
from test_web_app import request_text
from test_will import run, settings_for


def at(hour: int, minute: int = 0, day: int = 7) -> float:
    return dt.datetime(2026, 12, day, hour, minute).timestamp()


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store(tmp_path):
    db = MemoryDatabase(tmp_path)
    store = MemoryStore(db)
    store.start_session("test")
    yield store
    db.close()


def with_state(service: EmotionService, **changes) -> None:
    """测试里直接把她的状态摆成某个样子。"""
    feelings = changes.pop("feelings", {})
    state = dataclasses.replace(service.current(), **changes).with_feelings(feelings)
    service._state = service._logged = state  # noqa: SLF001


def make_slumber(store, clock, **rest):
    emotion = EmotionService(store, clock=clock, tick=False)
    notices: list[str] = []
    slumber = Slumber(store, emotion, RestSection(**rest), notify=notices.append, clock=clock)
    emotion.rest = slumber.rest_mode
    emotion.extra_sections = slumber.sections
    wakes: list[tuple] = []
    slumber.woke.connect(lambda reason, details, held: wakes.append((reason, details, held)))
    return emotion, slumber, notices, wakes


# ---- 困意：醒着慢慢涨，睡着掉得快 ----


def test_drowsiness_rises_awake_and_falls_fast_asleep():
    state = EmotionState(energy=60, at=at(10))
    assert state.dim("drowsy") == em.DROWSY_NEUTRAL
    awake = em.drift(state, at(18), em.AWAKE)
    assert awake.dim("drowsy") == pytest.approx(50 + 8 * em.DROWSY_PER_HOUR_AWAKE, abs=0.5)
    # 睡两个小时，困意掉 70：比人快得多，不需要固定睡八小时
    tired = state.with_feelings({"drowsy": 90.0})
    slept = em.drift(dataclasses.replace(tired, energy=15.0), at(12), em.ASLEEP)
    assert slept.dim("drowsy") == pytest.approx(20, abs=0.5)
    assert slept.energy > 85 and slept.boredom == pytest.approx(state.boredom)  # 精力回得快，睡着不无聊
    # 她不能睡觉（没开放那项能力）：困意待在中间不动，和以前一样
    assert em.drift(state, at(18), em.NO_SLEEP).dim("drowsy") == pytest.approx(50)
    assert em.drift(tired, at(18), em.NO_SLEEP).dim("drowsy") < 60
    # 程序关着：困意按睡着算
    assert em.drift(tired, at(12), em.OFF).dim("drowsy") == pytest.approx(20, abs=0.5)


def test_drowsiness_moves_her_energy_and_label():
    noon = at(13)
    assert em.energy_target(noon, 90) < em.energy_target(noon, 50) < em.energy_target(noon, 10)
    assert em.label(EmotionState(energy=60).with_feelings({"drowsy": 90.0})) == "困了"
    assert em.sleep_minutes_needed(EmotionState().with_feelings({"drowsy": 70.0})) == pytest.approx(135)
    # 她说自己困：困意往上拉；说平静不会让人睡够
    said = em.apply_feeling(EmotionState(energy=60), "困", 2)
    assert said.dim("drowsy") > 60
    calm = em.apply_feeling(said, "平静", 3)
    assert calm.dim("drowsy") == pytest.approx(said.dim("drowsy"))
    # 已经很困、很没劲的时候说「困」「累」：不会反而没那么困、更有精神（真实验收里看到过）
    worn = EmotionState(energy=14).with_feelings({"drowsy": 92.0})
    for word in ("困", "累"):
        after = em.apply_feeling(worn, word, 3)
        assert after.dim("drowsy") >= 92 and after.energy <= 14


# ---- 被冷落、好久不见 ----


def test_being_ignored_makes_her_lonely_then_sad_then_a_little_angry():
    state = EmotionState(energy=60, boredom=70)
    ignored = em.neglect(state, 3 * 3600, present=True)
    assert ignored.dim("lonely") == pytest.approx(36) and ignored.dim("sad") == pytest.approx(5 + 12)
    assert ignored.dim("angry") == pytest.approx(state.dim("angry"))  # 孤单还不高，不生气
    longer = em.neglect(ignored.with_feelings({"lonely": 60.0}), 2 * 3600, present=True)
    assert longer.dim("angry") == pytest.approx(state.dim("angry") + 6)
    # 涨上去的难过、生气有上限（再往上要她自己说）
    capped = em.neglect(state.with_feelings({"lonely": 90.0}), 40 * 3600, present=True)
    assert capped.dim("sad") == em.NEGLECT_SAD_MAX and capped.dim("angry") == em.NEGLECT_ANGRY_MAX
    # 用户不在电脑前：只是慢慢有点孤单，不难过
    alone = em.neglect(state, 40 * 3600, present=False)
    assert alone.dim("lonely") == em.ALONE_LONELY_MAX and alone.dim("sad") == pytest.approx(state.dim("sad"))


def test_attention_takes_the_loneliness_away():
    lonely = EmotionState(energy=60).with_feelings({"lonely": 60.0})
    assert em.apply_rule(lonely, em.RULES["user_message"]).dim("lonely") == pytest.approx(21)
    assert em.apply_rule(lonely, em.RULES["user_window"]).dim("lonely") == pytest.approx(36)
    faded = em.drift(lonely, lonely.at + 3 * 3600)
    assert faded.dim("lonely") == pytest.approx(30, abs=0.5)  # 没人理也会自己淡下去（三小时一半）


def test_a_long_absence_adds_up_by_tiers():
    state = EmotionState(energy=60)
    assert em.absence(state, 3 * 3600) == state
    overnight = em.absence(state, 9 * 3600)
    assert overnight.dim("lonely") == 10 and overnight.dim("sad") == state.dim("sad")
    day = em.absence(state, 26 * 3600)
    assert day.dim("lonely") == 25 and day.dim("sad") == pytest.approx(17)
    days = em.absence(state, 4 * 24 * 3600)
    assert days.dim("lonely") == 45 and days.dim("sad") == pytest.approx(30) and days.dim("angry") == pytest.approx(10)
    week = em.absence(state, 9 * 24 * 3600)
    assert week.dim("lonely") == 60 and week.dim("angry") > days.dim("angry")
    assert "被冷落" in [combo.name for combo in em.active_combos(days)]


def test_the_service_counts_neglect_only_when_nobody_came_for_a_while(store, qapp):
    clock = Clock(at(14))
    present = [True]
    service = EmotionService(store, clock=clock, tick=False, presence=lambda: present[0])
    with_state(service, boredom=45.0)  # 她自己也没什么事做
    for _ in range(12):  # 三个小时，每十五分钟算一次
        clock.now += 15 * 60
        service.settle()
    state = service.current()
    assert state.boredom >= 40 and 15 < state.dim("lonely") < 36 and state.dim("sad") > 8
    assert any("一直没有理你" in row["cause"] for row in service.rows(since=0))
    with_state(service, feelings={"lonely": 50.0})
    text = service.describe_for_model()
    assert "没有理你了，这会儿用户在用电脑。" in text and "各种情绪" in text and "孤单 50" in text
    # 用户来了：孤单掉下去，重新开始算
    service.on_user_message("[测试] 我来了")
    assert service.current().dim("lonely") < 20 and service.quiet_for() == 0
    clock.now += 30 * 60
    before = service.current().dim("lonely")
    service.settle()
    assert service.current().dim("lonely") <= before  # 还没到 45 分钟，不算冷落
    assert NEGLECT_AFTER_SECONDS == 45 * 60

    # 不知道用户在不在（没开放「知道电脑前有没有人」）：涨得很慢，也不难过
    other = EmotionService(store, clock=clock, tick=False)
    with_state(other, boredom=60.0, feelings={"lonely": 0.0, "sad": 5.0})
    other._started_at = clock.now  # noqa: SLF001
    other._last_attention_at = None  # noqa: SLF001
    for _ in range(12):
        clock.now += 15 * 60
        other.settle()
    assert 0 < other.current().dim("lonely") < 8 and other.current().dim("sad") <= 5


def test_opening_the_program_after_days_is_a_long_time_no_see(store, qapp):
    clock = Clock(at(14))
    first = EmotionService(store, clock=clock, tick=False)
    first.on_user_message("[测试] 晚点见")
    first.close()  # 记下程序最后还开着的时间
    clock.now += 4 * 24 * 3600
    service = EmotionService(store, clock=clock, tick=False)
    service.tendencies = {"平时": "[测试] 平时的", "好久不见": "[测试] 好久不见的"}
    service.on_startup()
    assert service.startup_gap == pytest.approx(4 * 24 * 3600)
    state = service.current()
    assert state.dim("lonely") >= 40 and state.dim("sad") >= 25 and state.dim("angry") >= 8
    assert service.rows(since=0)[-1]["cause"] == "程序关了4 天，刚刚又打开"
    text = service.describe_for_model()
    assert "程序关了4 天" in text and "【好久不见】[测试] 好久不见的" in text
    clock.now += 40 * 60  # 打开半小时之后就不再提了
    assert service.returned_recently() is None and "【好久不见】" not in service.describe_for_model()

    # 关了一会儿：什么都不加
    service.close()
    clock.now += 2 * 3600
    again = EmotionService(store, clock=clock, tick=False)
    rows = len(again.rows(since=0))
    again.on_startup()
    assert again.returned_recently() is None and len(again.rows(since=0)) == rows
    # 她是睡着的时候被关掉的、还没到醒的时间：她不知道过了多久，不加
    again.close()
    clock.now += 4 * 24 * 3600
    asleep = EmotionService(store, clock=clock, tick=False)
    asleep.on_startup(asleep=True)
    assert asleep.returned_recently() is None and len(asleep.rows(since=0)) == rows


# ---- 倾向：更多的段 ----


def test_tendencies_follow_the_new_feelings():
    sections = {name: f"[测试] {name}" for name in tendencies.CONDITIONS}
    names = lambda state, said=None, extra=(): [n for n, _ in tendencies.select(state, sections, said, extra)]  # noqa: E731
    calm = EmotionState(energy=70)
    assert names(calm) == ["平时"]
    assert names(calm.with_feelings({"lonely": 45.0})) == ["平时", "被冷落"]
    # 「很生气」附上了，就不再附「生气」
    assert names(calm.with_feelings({"angry": 40.0})) == ["平时", "生气"]
    assert names(calm.with_feelings({"angry": 70.0})) == ["平时", "很生气"]
    assert names(calm.with_feelings({"sad": 65.0})) == ["平时", "很难过"]
    assert names(calm.with_feelings({"drowsy": 80.0})) == ["平时", "困了"]
    assert names(calm, "孤单") == ["平时", "被冷落"] and names(calm, "困") == ["平时", "困了"]
    # 按发生的事附上的段
    assert names(calm, None, ["被吵醒"]) == ["平时", "被吵醒"]
    assert names(calm, None, ["不认识"]) == ["平时"]


# ---- 睡觉 ----


def test_she_sleeps_as_long_as_she_says_within_the_range(store, qapp):
    clock = Clock(at(14))
    emotion, slumber, _notices, _wakes = make_slumber(store, clock)
    assert not slumber.asleep and slumber.rest_mode() == em.AWAKE and slumber.describe() == "醒着"
    assert slumber.fall_asleep(90) == (90, at(15, 30), False)
    assert slumber.asleep and slumber.rest_mode() == em.ASLEEP and "打算睡到 15:30" in slumber.describe()
    slumber.wake(BY_USER)
    assert slumber.fall_asleep(2)[::2] == (10, True)  # 太短：改成最短的
    slumber.wake(BY_USER)
    assert slumber.fall_asleep(100000)[::2] == (600, True)  # 太长：改成最长的
    slumber.wake(BY_USER)
    # 不写时间：按现在的困意算
    with_state(emotion, feelings={"drowsy": 70.0})
    assert slumber.fall_asleep()[0] == 135
    slumber.wake(BY_USER)

    off = Slumber(store, emotion, available=lambda: False, clock=clock)
    assert off.rest_mode() == em.NO_SLEEP


def test_sleeping_brings_her_drowsiness_down_and_energy_back(store, qapp):
    clock = Clock(at(14))
    emotion, slumber, _notices, wakes = make_slumber(store, clock)
    with_state(emotion, energy=15.0, feelings={"drowsy": 90.0})
    slumber.fall_asleep(120)
    clock.now += 120 * 60
    slumber._on_timer()  # noqa: SLF001 - 到了她打算睡到的时间
    assert not slumber.asleep
    state = emotion.current()
    assert state.dim("drowsy") == pytest.approx(20, abs=1) and state.energy > 85
    [(reason, details, held)] = wakes
    assert reason == NATURAL and held == []
    assert details[0] == "你从 14:00 睡到现在（16:00），睡了2 小时。" and "自己醒了" in details[1]
    assert "现在困意 20" in details[-1]
    assert emotion.rows(since=0)[-1]["cause"] == "睡了2 小时，睡醒了"
    assert slumber.sections() == ["刚睡醒"]
    clock.now += WOKE_SECONDS + 1
    assert slumber.sections() == []


def test_messages_are_kept_until_she_wakes(store, qapp):
    clock = Clock(at(14))
    _emotion, slumber, notices, wakes = make_slumber(store, clock)
    assert slumber.hold("[测试] 醒着的时候") is False  # 醒着：照常交给她
    slumber.fall_asleep(60)
    assert slumber.hold("[测试] 在吗") is True and slumber.hold("[测试] 睡了？") is True
    assert slumber.hold(None) is True  # 点她的选项：她睡着，不处理
    assert slumber.held_count == 2 and notices == [ASLEEP_NOTICE]  # 程序只说明一次
    assert "你发的 2 条消息她醒来才会看到" in slumber.describe()
    clock.now += 3600
    slumber._on_timer()  # noqa: SLF001
    [(reason, details, held)] = wakes
    assert reason == NATURAL and held == ["[测试] 在吗", "[测试] 睡了？"]
    assert any("睡着的时候用户发来了 2 条消息" in line for line in details)


def test_it_takes_several_tries_to_wake_her(store, qapp):
    clock = Clock(at(14))
    emotion, slumber, _notices, wakes = make_slumber(store, clock)
    assert slumber.disturb(WINDOW_SHAKEN) is False  # 醒着：照常
    slumber.fall_asleep(120)
    clock.now += 30 * 60
    assert slumber.needed() == 3
    assert slumber.disturb(WINDOW_MOVED) is True and slumber.asleep  # 挪一下：她不知道
    assert slumber.disturb(WINDOW_SHAKEN) and slumber.disturb(WINDOW_CLICKED)
    assert slumber.asleep and wakes == []
    clock.now += 10
    assert slumber.disturb(WINDOW_SHAKEN) and not slumber.asleep
    [(reason, details, _held)] = wakes
    assert reason == DISTURBED
    assert "你是被弄醒的：用户晃了窗口 2 次、连着点了窗口 1 次。" in details[1]
    assert "你原本打算睡到 16:00，还差1 小时 29 分。" in details[1]
    assert emotion.rows(since=0)[-1]["cause"].endswith("没睡够就被弄醒了")
    assert slumber.sections() == ["被吵醒"]
    assert emotion.current().dim("angry") > 5  # 一点起床气


def test_how_deep_she_sleeps_decides_how_many_tries(store, qapp):
    clock = Clock(at(14))
    emotion, slumber, _notices, _wakes = make_slumber(store, clock)
    slumber.fall_asleep(120)
    assert slumber.needed() == 2  # 刚睡下：浅
    clock.now += 115 * 60
    assert slumber.needed() == 2  # 快睡够了：浅
    slumber.wake(BY_USER)
    with_state(emotion, feelings={"drowsy": 95.0})
    slumber.fall_asleep(180)
    clock.now += 20 * 60
    assert slumber.needed() == 4  # 困意还很重：沉
    # 隔得太久的不算连着
    slumber.disturb(WINDOW_SHAKEN)
    clock.now += 100
    slumber.disturb(WINDOW_SHAKEN)
    clock.now += 200
    slumber.disturb(WINDOW_SHAKEN)
    clock.now += 200
    slumber.disturb(WINDOW_SHAKEN)
    assert slumber.asleep
    for _ in range(3):
        slumber.disturb(WINDOW_SHAKEN)
    assert not slumber.asleep

    # 用户可以把次数改掉
    _emotion, light, _n, _w = make_slumber(store, clock, disturbances=1, disturbances_light=1, disturbances_deep=1)
    light.fall_asleep(60)
    light.disturb(WINDOW_CLICKED)
    assert not light.asleep


def test_the_user_can_always_wake_her(store, qapp):
    clock = Clock(at(14))
    _emotion, slumber, _notices, wakes = make_slumber(store, clock)
    assert slumber.wake(BY_USER) is False  # 本来就醒着
    slumber.fall_asleep(300)
    clock.now += 40 * 60
    assert slumber.wake(BY_USER) is True and not slumber.asleep
    assert wakes[0][0] == BY_USER and "用户在托盘菜单里点了「叫醒她」" in wakes[0][1][1]
    slumber.fall_asleep(300)
    clock.now += 40 * 60
    slumber.wake(BY_ALARM)
    assert "你定的闹钟响了" in wakes[1][1][1]


def test_sleep_survives_a_restart(store, qapp):
    clock = Clock(at(14))
    _emotion, slumber, _notices, _wakes = make_slumber(store, clock)
    slumber.fall_asleep(120)
    slumber.hold("[测试] 留言")
    assert saved_asleep(store, clock.now)

    clock.now += 30 * 60
    _emotion2, again, _n2, wakes2 = make_slumber(store, clock)
    again.resume()
    assert again.asleep and again.held_count == 1 and again.until == at(16) and wakes2 == []
    again._timer.stop()  # noqa: SLF001

    clock.now += 5 * 3600  # 程序关着的时候就到了她打算睡到的时间
    assert not saved_asleep(store, clock.now)
    _emotion3, later, _n3, wakes3 = make_slumber(store, clock)
    later.resume()
    assert not later.asleep and wakes3[0][0] == NATURAL and wakes3[0][2] == ["[测试] 留言"]
    assert store.get_state("slumber") is None


# ---- 整个程序 ----


def awake_settings(tmp_path, **limits):
    settings = settings_for(tmp_path, **limits)
    autonomy = AutonomySection(wake_on_start=False, window_event_delay_seconds=0.0)
    return dataclasses.replace(settings, app=settings.app.model_copy(update={"autonomy": autonomy}))


def recoverable(app) -> None:
    """测试里没有托盘图标：当作用户找得回窗口（不然她不能藏）。"""
    app.executor._context._window_recoverable = lambda: True  # noqa: SLF001


def shake(app, kind=WINDOW_SHAKEN):
    app.body.window.user_window_event.emit(kind, ("[测试] 用户动了窗口",))


def test_go_to_sleep_is_an_l1_capability_with_its_limits_spelled_out(make_app, tmp_path):
    assert GO_TO_SLEEP in capabilities_up_to("L1") and GO_TO_SLEEP not in capabilities_up_to("L0")
    app = make_app(awake_settings(tmp_path))
    assert app.slumber is not None and GO_TO_SLEEP in app.registry and app.capability_available(GO_TO_SLEEP)
    [line] = describe_unlocked([GO_TO_SLEEP], registry=app.registry, permissions=app.permissions,
                               autonomy=lambda: app.scheduler.settings, rest=lambda: app.settings.app.rest)
    assert "「自己去睡觉」" in line and "最短睡 10 分钟、最长 10 小时" in line and "2–4 次" in line and "叫醒她" in line
    assert "连着打开 3 次之后，30 分钟里不能再藏" in limits_of("hide_window", LimitsSection())


def test_she_goes_to_sleep_and_does_not_answer_until_woken(make_app, tmp_path, wait_until):
    app = make_app(awake_settings(tmp_path))
    provider = ScriptedProvider(
        decision(say("[测试] 我去睡了"), act("go_to_sleep", minutes=90)),
        decision(say("[测试] 唔，醒了")),
        decision(say("[测试] 我在")),
    )
    app.runner.set_provider(provider)
    send(app, "[测试] 晚安")
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "困意 50" in request_text(provider)  # 她能睡觉时，看得到自己的困意
    assert app.slumber.asleep and app.scheduler.blocked_reason() == BLOCK_ASLEEP
    assert app.body.window.windowTitle().endswith(ASLEEP_SUFFIX)

    # 睡着时说话：不调用模型，程序说明一次，消息收着
    send(app, "[测试] 在吗")
    send(app, "[测试] 真睡了？")
    wait_until(lambda: False, 300)
    assert len(provider.requests) == 1 and app.slumber.held_count == 2
    assert display_text(app).count(ASLEEP_NOTICE) == 1
    # 挪一下窗口、电脑前有人回来：她不知道，也不留到醒来再说
    shake(app, WINDOW_MOVED)
    wait_until(lambda: False, 200)
    assert len(provider.requests) == 1 and app.slumber.asleep

    # 晃两下（刚睡下，睡得浅）：醒了，先看到睡着时收着的消息
    shake(app)
    assert app.slumber.asleep
    shake(app)
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app))
    assert not app.slumber.asleep and not app.body.window.windowTitle().endswith(ASLEEP_SUFFIX)
    woke = request_text(provider)
    assert "你是被弄醒的：用户晃了窗口 2 次。" in woke and "睡着的时候用户发来了 2 条消息" in woke
    assert "[测试] 在吗" in woke and "[测试] 真睡了？" in woke
    assert "【被吵醒】" in woke and "go_to_sleep" in woke  # 接不接着睡由她自己决定
    assert app.scheduler.blocked_reason() != BLOCK_ASLEEP

    # 醒了之后照常回话
    send(app, "[测试] 早")
    assert wait_until(lambda: len(provider.requests) == 3 and settled(app))
    # 聊天记录里看得到她去睡了
    app.open_settings()
    app.chat_page.refresh()
    assert "去睡了（打算睡到" in app.chat_page.text.toPlainText()


def test_the_tray_entry_always_wakes_her(make_app, tmp_path, wait_until):
    app = make_app(awake_settings(tmp_path))
    provider = ScriptedProvider(decision(say("[测试] 好，醒了")), decision(say("[测试] 又睡")))
    app.runner.set_provider(provider)
    [result] = run(app, wait_until, act("go_to_sleep", minutes=600))
    assert result.ok and result.data["minutes"] == 600 and result.data["clamped"] is False
    [again] = run(app, wait_until, act("go_to_sleep", minutes=20))
    assert again.ok and again.data["already_asleep"] is True and again.data["minutes"] == 600
    app.open_settings()
    page = app.emotion_page
    app.settings_window.show_page(page)  # 藏着的页不跟着刷新（1.32.0），切过去再看
    assert "睡着了" in page.sleep_label.text() and page.wake_button.isEnabled()
    app.wake_her()
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert not app.slumber.asleep
    text = request_text(provider)
    assert "用户在托盘菜单里点了「叫醒她」，把你叫醒了。" in text and "你原本打算睡到" in text
    assert not page.wake_button.isEnabled() and "醒着" in page.sleep_label.text()
    # 「她的情绪」页的按钮也能叫醒
    run(app, wait_until, act("go_to_sleep", minutes=30))
    assert page.wake_button.isEnabled()
    page.wake_button.click()
    assert wait_until(lambda: len(provider.requests) == 2 and settled(app)) and not app.slumber.asleep


def test_pausing_and_quitting_still_work_while_she_sleeps(make_app, tmp_path, wait_until):
    app = make_app(awake_settings(tmp_path))
    provider = ScriptedProvider(decision(say("[测试] 醒了")))
    app.runner.set_provider(provider)
    run(app, wait_until, act("go_to_sleep", minutes=60))
    app.body.set_paused(True)
    app.wake_her()  # 暂停时叫醒：先不告诉她
    wait_until(lambda: False, 200)
    assert not app.slumber.asleep and len(provider.requests) == 0
    app.body.set_paused(False)
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "把你叫醒了" in request_text(provider)


def test_she_stays_asleep_across_a_restart(make_app, tmp_path, wait_until):
    settings = awake_settings(tmp_path)
    app = make_app(settings)
    run(app, wait_until, act("go_to_sleep", minutes=120))
    send(app, "[测试] 留一句")
    wait_until(lambda: app.slumber.held_count == 1, 2000)
    app.shutdown()

    again = make_app(settings)
    assert again.slumber.asleep and again.slumber.held_count == 1
    assert again.body.window.windowTitle().endswith(ASLEEP_SUFFIX)
    assert again.scheduler.blocked_reason() == BLOCK_ASLEEP
    provider = ScriptedProvider(decision(say("[测试] 看到了")))
    again.runner.set_provider(provider)
    again.wake_her()
    assert wait_until(lambda: len(provider.requests) == 1 and settled(again))
    assert "[测试] 留一句" in request_text(provider)


# ---- 生气了把窗口藏起来 ----


def test_she_can_hide_again_but_not_forever(make_app, tmp_path, wait_until):
    app = make_app(awake_settings(tmp_path, hide_times_before_wait=2))
    recoverable(app)
    controller = app.body.window_controller
    for expected in (1, 2):
        [hidden] = run(app, wait_until, act("hide_window"))
        assert hidden.ok and controller.state().visible is False
        controller.show()  # 用户从托盘把窗口打开
        assert len(controller.hide_reversals()) == expected and controller.state().visible is True
    [refused] = run(app, wait_until, act("hide_window"))
    assert refused.status == "denied" and refused.code == CODE_USER_REOPENED
    assert "被用户连着重新打开 2 次了" in refused.message and "分钟你才能再藏" in refused.message
    assert controller.state().visible is True


def test_she_is_told_when_the_user_opens_the_window_she_hid(make_app, tmp_path, wait_until):
    app = make_app(awake_settings(tmp_path))
    recoverable(app)
    provider = ScriptedProvider(decision(say("[测试] 哼")))
    app.runner.set_provider(provider)
    run(app, wait_until, act("hide_window"))
    app.body.window_controller.show()
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "你之前把窗口藏起来了，用户刚刚把它重新打开了。" in request_text(provider)
    # 她自己再显示出来的，不算用户打开的
    run(app, wait_until, act("hide_window"), act("show_window"))
    assert len(app.body.window_controller.hide_reversals()) == 1


def test_long_spans_are_written_in_days():
    from ati.emotion.service import span_text

    assert span_text(3 * 3600) == "3 小时" and span_text(47 * 3600) == "47 小时"
    assert span_text(4 * 24 * 3600) == "4 天" and span_text(101 * 3600) == "4 天 5 小时"


# ---- 和别的部分接在一起 ----


def test_her_own_alarm_wakes_her(make_app, tmp_path, wait_until):
    from PySide6.QtWidgets import QMessageBox

    app = make_app(awake_settings(tmp_path))
    provider = ScriptedProvider(decision(say("[测试] 闹钟响了")))
    app.runner.set_provider(provider)
    run(app, wait_until, act("go_to_sleep", minutes=300))
    app.computer_settings = app.computer_settings.model_copy(update={"alarm_sound": False})
    app._on_alarm_rang({"id": 1, "ring_at": at(15), "note": "[测试] 起床"})  # noqa: SLF001
    for box in list(app._alarm_boxes):  # noqa: SLF001
        assert isinstance(box, QMessageBox)
        box.close()
    assert not app.slumber.asleep
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    assert "你定的闹钟响了，把你叫醒了。" in request_text(provider)


def test_things_she_cannot_notice_asleep_are_not_kept(make_app, tmp_path, wait_until):
    from ati.core.events import TASK_DUE, USER_RETURNED, Event

    app = make_app(awake_settings(tmp_path))
    provider = ScriptedProvider(decision(say("[测试] 醒了")))
    app.runner.set_provider(provider)
    run(app, wait_until, act("go_to_sleep", minutes=60))
    app.events.publish(Event(USER_RETURNED, ("[测试] 有人回来了",)))
    app.events.publish(Event(TASK_DUE, ("[测试] 到日子的事",)))
    wait_until(lambda: False, 200)
    assert len(provider.requests) == 0  # 睡着时什么都不会叫醒模型
    app.wake_her()
    assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
    text = request_text(provider)
    assert "[测试] 到日子的事" in text and "[测试] 有人回来了" not in text  # 到日子的事醒来再告诉她


def test_presence_comes_only_from_the_idle_capability(make_app, tmp_path):
    from ati.app import GET_IDLE_STATE

    app = make_app(awake_settings(tmp_path))
    app.capabilities.set_level("L7")
    idle = [5.0]
    app.environment.idle_seconds = lambda: idle[0]
    assert app._user_present() is True  # noqa: SLF001
    idle[0] = float(app.environment.away_after_seconds + 60)
    assert app._user_present() is False  # noqa: SLF001
    idle[0] = None
    assert app._user_present() is None  # noqa: SLF001
    idle[0] = 5.0
    app.capabilities.set_granted(GET_IDLE_STATE, False)  # 没开放「知道电脑前有没有人」：不知道，按不在算
    assert app._user_present() is None  # noqa: SLF001
    assert app.emotion.presence() is None


def test_after_days_closed_she_is_told_how_long_it_was(make_app, tmp_path, wait_until, qapp):
    import sqlite3

    from ati.app import AtiApplication

    settings = awake_settings(tmp_path)
    first = make_app(settings)
    path = first.memory_store.conn.execute("PRAGMA database_list").fetchone()["file"]
    first.emotion.on_user_message("[测试] 回头见")
    first.shutdown()
    # 把记录往前挪四天，当作程序四天前关的
    days = 4 * 24 * 3600
    conn = sqlite3.connect(path)
    conn.execute("UPDATE emotion_log SET at = at - ?", (days,))
    conn.execute("UPDATE agent_state SET value = CAST(CAST(value AS REAL) - ? AS TEXT) WHERE key = 'emotion_alive'", (days,))
    conn.commit()
    conn.close()

    autonomy = AutonomySection(wake_on_start=True, window_event_delay_seconds=0.0)
    again_settings = dataclasses.replace(settings, app=settings.app.model_copy(update={"autonomy": autonomy}))
    provider = ScriptedProvider(decision(say("[测试] 你去哪了")))
    app = AtiApplication(again_settings, qapp, use_tray=False)  # 先换上按脚本回答的假模型，再启动
    try:
        app.runner.set_provider(provider)
        app.start()
        assert app.emotion.startup_gap == pytest.approx(days, abs=120)
        assert app.emotion.current().dim("lonely") >= 40
        assert wait_until(lambda: len(provider.requests) == 1 and settled(app))
        text = request_text(provider)
        assert "程序上一次是4 天前关的，这段时间一直没开着。" in text
        assert "程序关了4 天" in text and "【好久不见】" in text
    finally:
        app.shutdown()
