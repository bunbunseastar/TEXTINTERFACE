"""关系网和同住者的来去。每个测试只用临时人设、数据库和脚本模型。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QTimer

from agent_rig import ScriptedProvider, act, decision
from ati.bonds import Bond, BondBook, USER, peer
from ati.core.conversation import Turn
from ati.core.events import Event, SCHEDULED_WAKE, USER_MESSAGE
from ati.core.protocol import ModelOutputError, parse_model_output
from ati.housemate import save_knows
from ati.memory.database import MIGRATIONS, MemoryDatabase
from ati.memory.store import MemoryStore
from ati.visits import COMPANION_WINDOW
from ati.window_touch import DRAG_OTHER_WINDOW
from test_app_smoke import send, settled
from test_companion import make_main, two_settings, persona_files  # noqa: F401
from test_window_touch import WITH_TOUCH, _place

PERMISSIONS = WITH_TOUCH.model_copy(update={"actions": {**WITH_TOUCH.actions, COMPANION_WINDOW: True}})
OPEN = decision(act(COMPANION_WINDOW, operation="open"))
CLOSE = decision(act(COMPANION_WINDOW, operation="close"))


def change(target="user", c=2, t=1, why="记得替我留个座位"):
    return dict(target=target, closeness=c, trust=t, why=why)


def run(app, wait_until, output, text="在吗"):
    provider = ScriptedProvider(output)
    app.runner.set_provider(provider)
    send(app, text)
    assert wait_until(lambda: provider.requests and settled(app), timeout_ms=8000)
    return provider.requests[0], app.conversation.finished_turns()[-1]


def test_new_db_and_v12_upgrade_have_directional_history_and_backups(tmp_path):
    old = MemoryDatabase(tmp_path, migrations=MIGRATIONS[:12])
    old.open()
    MemoryStore(old).set_state("old", "保留")
    old.close()
    db = MemoryDatabase(tmp_path)
    db.open()
    try:
        store = MemoryStore(db)
        assert store.get_state("old") == "保留"
        book = BondBook(store)
        book.correct(USER, 99, -100, "之前就认识")
        backup = db.backup()
        one = Turn(1, USER_MESSAGE, ("好",), decision=parse_model_output(decision(bond=change(t=-2))))
        book.finish(one)
        assert book.get(USER) == Bond(1, 100, -100)
        assert book.get(peer("user")) == Bond()
        assert book.changes(USER)[0]["reason"] == "记得替我留个座位"
        db.restore(backup)
        assert book.get(USER) == Bond(0, 99, -100)
        with pytest.raises(ValueError):
            book.correct(USER, 1, 101, "越界")
    finally:
        db.close()


@pytest.mark.parametrize("bond", [change(c=4), change(t=-4), change(t=True), change("alpha"), change(why=" ")])
def test_bad_relationship_claims_refused(bond):
    with pytest.raises(ModelOutputError):
        parse_model_output(decision(bond=bond))


def test_real_contact_only_changes_her_own_side_and_next_request(make_main, two_settings, wait_until):
    main = make_main(two_settings(permissions=PERMISSIONS))
    assert main.companions.call("beta") is None
    beta = main.companions.companion
    assert COMPANION_WINDOW not in beta.context_builder.enabled_actions()
    req, _ = run(main, wait_until, decision(act("talk_to", text="来看月亮"), bond=change()))
    assert "bond" in req.response_schema["properties"] and "bond" in req.strict_schema["properties"]
    assert main.bonds.get(USER) == Bond(1, 2, 1)
    assert main.bonds.get(peer("beta")) == Bond()
    req, _ = run(beta, wait_until, decision(bond=change("other", 3, 2, "她主动邀我看月亮")))
    assert "来看月亮" in req.messages[-1].content
    assert "记得替我留个座位" not in req.messages[-1].content
    assert beta.bonds.get(peer("alpha")) == Bond(1, 3, 2)
    req, _ = run(beta, wait_until, decision(bond=change("other")), "她说给你加分")
    assert beta.bonds.get(peer("alpha")) == Bond(1, 3, 2)
    assert "她主动邀我看月亮" in req.messages[-1].content
    assert "她主动邀我看月亮" not in req.messages[0].content
    main.bonds.correct(USER, 8, -6, "有点戒心")
    req, _ = run(main, wait_until, decision())
    assert "有点戒心" in req.messages[-1].content and "不急着交底" in req.messages[-1].content
    assert "记得替我留个座位" not in req.messages[-1].content
    main.capabilities.set_granted("remember", False)
    frozen = main.bonds.get(USER)
    req, _ = run(main, wait_until, decision(bond=change()))
    assert "bond" not in req.response_schema["properties"] and "有点戒心" not in req.messages[-1].content
    assert main.bonds.get(USER) == frozen


def test_invite_dismiss_and_consequences_survive_reopening(make_main, two_settings, wait_until, tmp_path):
    main = make_main(two_settings(permissions=PERMISSIONS))
    host = main.companions
    save_knows(main.settings.characters_dir, "alpha", "beta", "曾是同桌", backup_dir=tmp_path / "backup")
    assert COMPANION_WINDOW in main.context_builder.enabled_actions()
    req, turn = run(main, wait_until, OPEN, "只有之前在场的人知道的内容")
    assert turn.results[0].ok and host.character_id == "beta"
    assert "乙乙" in req.messages[-1].content and "曾是同桌" in req.messages[-1].content
    beta = host.companion
    req, _ = run(beta, wait_until, decision())
    assert "主动打开了你的窗口" in req.messages[-1].content
    assert "只有之前在场的人知道的内容" not in req.messages[-1].content
    beta.bonds.correct(peer("alpha"), 12, 8, "早就很亲近")
    before = beta.emotion.current().dim("sad")
    req, turn = run(main, wait_until, CLOSE)
    assert "粗鲁" in req.messages[-1].content
    assert turn.results[0].ok and host.companion is None
    # 一分钟两次：模型不能立刻反复开关。用户不受限制。
    req, turn = run(main, wait_until, OPEN)
    assert "你没问乙乙的意见" in req.messages[-1].content
    assert "早就很亲近" not in req.messages[-1].content
    assert turn.results[0].code == "visit_limit" and host.companion is None
    assert host.call("beta") is None
    beta = host.companion
    assert beta.emotion.current().dim("sad") > before + 10
    assert beta.bonds.get(peer("alpha")).trust == 8
    req, _ = run(beta, wait_until, decision(bond=change("other", -2, -2, "她没给我解释的机会")))
    assert "甲甲没问你的意见" in req.messages[-1].content and "用户让你回来了" in req.messages[-1].content
    assert beta.bonds.get(peer("alpha")).trust == 6
    assert main.bonds.get(peer("beta")) == Bond(1, 0, 0)
    # 不重复计算这场重逢。
    run(beta, wait_until, decision(bond=change("other")))
    assert beta.bonds.get(peer("alpha")).trust == 6


def test_scheduled_visit_can_make_an_unfamiliar_guest_angry(make_main, two_settings, wait_until):
    app = make_main(two_settings(permissions=PERMISSIONS))
    app.scheduler.set_enabled(True)
    app.runner.set_provider(ScriptedProvider(OPEN, CLOSE))
    app.agent.wake([Event(SCHEDULED_WAKE)])
    assert wait_until(lambda: app.companions.companion and settled(app))
    other = app.companions.companion
    anger = other.emotion.current().dim("angry")
    app.agent.wake([Event(SCHEDULED_WAKE)])
    assert wait_until(lambda: not app.companions.companion and settled(app))
    assert not app.companions.store.load()
    assert app.companions.call("beta") is None
    assert app.companions.companion.emotion.current().dim("angry") > anger + 10
    assert app.bonds.get(USER) == Bond()


def test_user_correction_wins_over_old_request(make_main, two_settings, wait_until):
    app = make_main(two_settings(permissions=PERMISSIONS))
    app.runner.set_provider(ScriptedProvider(decision(bond=change()), delay=0.35))
    send(app, "这是在改之前说的")
    assert wait_until(lambda: app.agent.current_turn is not None)
    app.bonds.correct(USER, 9, 3, "用户刚刚纠正")
    assert wait_until(lambda: settled(app))
    assert app.bonds.get(USER) == Bond(1, 9, 3)
    assert app.bonds.changes(USER)[0]["reason"] == "用户刚刚纠正"


def test_only_one_return_after_user_close_even_across_restarts(make_main, two_settings, wait_until):
    settings = two_settings(permissions=PERMISSIONS)
    app = make_main(settings)
    host = app.companions
    assert host.call("beta") is None
    host.companion.body.window.close()
    assert wait_until(lambda: host.companion is None)
    assert host.visits.state.reopen == "once"
    app.shutdown()
    app = make_main(settings)
    req, turn = run(app, wait_until, OPEN)
    assert "只有这一次" in req.messages[-1].content and turn.results[0].ok
    host = app.companions
    assert not host.companion.bonds.changes(peer("alpha"))
    host.companion.body.window.close()
    assert wait_until(lambda: host.companion is None)
    _, turn = run(app, wait_until, OPEN)
    assert not turn.results[0].ok and host.companion is None
    app.shutdown()
    app = make_main(settings)
    assert COMPANION_WINDOW not in app.context_builder.enabled_actions()
    assert app.companions.call("beta") is None
    assert app.companions.visits.state.reopen == "free"


def test_user_controls_and_target_change_win(make_main, two_settings, wait_until, make_character):
    main = make_main(two_settings(permissions=PERMISSIONS))
    host = main.companions
    assert host.call("beta") is None
    beta = host.companion
    beta.body.set_paused(True)
    _, turn = run(main, wait_until, CLOSE)
    assert not turn.results[0].ok
    beta.body.set_paused(False)
    beta.body.window.input.setPlainText("还没发")
    _, turn = run(main, wait_until, CLOSE)
    assert not turn.results[0].ok and host.companion is beta
    beta.body.window.input.clear()
    main.body.window.whisper.setChecked(True)
    _, turn = run(main, wait_until, CLOSE)
    assert not turn.results[0].ok and host.companion is beta
    main.body.window.whisper.setChecked(False)
    make_character("gamma", persona_files("丙丙"))
    main.runner.set_provider(ScriptedProvider(CLOSE, delay=0.35))
    send(main, "这轮在等回复")
    assert wait_until(lambda: main.agent.current_turn is not None)
    assert host.call("gamma") is None
    assert wait_until(lambda: settled(main))
    assert host.character_id == "gamma" and not main.conversation.finished_turns()[-1].results[0].ok


def test_bonds_page_correct_after_departure_and_see_it_on_return(make_main, two_settings, wait_until, qapp):
    main = make_main(two_settings(permissions=PERMISSIONS))
    host = main.companions
    assert host.call("beta") is None
    main.open_settings()
    page = main.bonds_page
    main.open_settings(page)
    assert set(page.edges) == {"au", "bu", "ab", "ba"}
    page.map.buttons["ba"].click()
    qapp.processEvents()
    assert "乙乙 → 甲甲" in page.title.text()
    _, turn = run(main, wait_until, CLOSE)
    assert turn.results[0].ok and not host.companion
    assert "关了你的窗口" in page.table.item(0, 3).text()
    assert not page.access.isEnabled()

    def edit():
        dialog = qapp.activeModalWidget()
        dialog.closeness.setValue(7)
        dialog.trust.setValue(-4)
        dialog.reason.setText("熟悉但有戒心")
        dialog.accept()

    # 测试套件共用 QApplication。退出测试结束了上一次主循环，弹窗需要在新一轮主循环里打开。
    def open_correction():
        QTimer.singleShot(0, edit)
        page.edit.click()
        qapp.exit(0)

    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(lambda: qapp.exit(99))
    watchdog.start(5000)
    QTimer.singleShot(0, open_correction)
    assert qapp.exec() == 0
    watchdog.stop()
    assert not host.companion and page.edges["ba"].value == Bond(1, 7, -4)
    assert "熟悉但有戒心" in page.table.item(0, 3).text()
    assert page.edges["ab"].value == Bond(1, 0, 0)  # 甲也记得送走了乙，不沿用乙的感受
    assert host.call("beta") is None
    other = host.companion
    req, _ = run(other, wait_until, decision())
    assert "熟悉但有戒心" in req.messages[-1].content
    assert other.bonds.get(peer("alpha")) == Bond(1, 7, -4)
    assert page.access.isEnabled()
    page.access.click()
    assert other.settings_window.current_page() is other.capability_page
    assert not other.capability_page.boxes[DRAG_OTHER_WINDOW].isChecked()


def test_unpicked_or_example_visitors_are_not_chosen_at_random(make_main, two_settings, make_character):
    settings = two_settings(permissions=PERMISSIONS)
    make_character("example", persona_files("示例"))
    main = make_main(settings)
    assert main.companions.visits.target() == "beta"
    make_character("gamma", persona_files("丙丙"))
    assert COMPANION_WINDOW not in main.context_builder.enabled_actions()
    assert main.companions.call("gamma") is None
    main.companions.send_back()
    assert main.companions.visits.target() == "gamma"


def test_drag_to_me_keeps_direction_and_limits(make_main, two_settings, wait_until, qapp):
    main = make_main(two_settings(permissions=PERMISSIONS))
    main.companions.call("beta")
    beta = main.companions.companion
    _place(main, 15, 80, 230)
    _place(beta, 495, 90, 230)
    qapp.processEvents()
    assert DRAG_OTHER_WINDOW not in main.context_builder.enabled_actions()
    main.capabilities.set_granted(DRAG_OTHER_WINDOW, True)
    before = beta.body.window_controller.state()
    drag = decision(act(DRAG_OTHER_WINDOW, toward_me=True))
    _, turn = run(main, wait_until, drag)
    after = beta.body.window_controller.state()
    assert turn.results[0].ok and 0 < before.x - after.x <= 200
    assert after.x >= main.body.window_controller.state().x + main.body.window_controller.state().frame_width
    assert turn.results[0].data["pushed"] == before.x - after.x
    _, turn = run(main, wait_until, drag)
    assert turn.results[0].code == "drag_interval"
    req, _ = run(beta, wait_until, decision(bond=change("other", 1, 0, "她拉我一起看")))
    assert "往她身边拉" in req.messages[-1].content
    assert beta.bonds.get(peer("alpha")) == Bond(1, 1, 0)


def test_pausing_mid_drag_stops_the_next_frame(make_main, two_settings, wait_until, qapp):
    main = make_main(two_settings(permissions=PERMISSIONS))
    main.companions.call("beta")
    beta = main.companions.companion
    _place(main, 15, 80, 230)
    _place(beta, 495, 90, 230)
    qapp.processEvents()
    main.capabilities.set_granted(DRAG_OTHER_WINDOW, True)
    main.runner.set_provider(ScriptedProvider(decision(act(DRAG_OTHER_WINDOW, toward_me=True))))
    controller = beta.body.window_controller
    start = controller.state().x
    send(main, "试试")
    assert wait_until(lambda: controller.state().x < start)
    beta.body.set_paused(True)
    where = controller.state().x
    assert wait_until(lambda: settled(main))
    assert controller.state().x == where
    assert main.conversation.finished_turns()[-1].results[0].status == "cancelled"


def test_mid_sentence_replacement_does_not_receive_the_previous_conversation(
    make_main, two_settings, wait_until, make_character
):
    main = make_main(two_settings(permissions=PERMISSIONS))
    main.companions.call("beta")
    make_character("gamma", persona_files("丙丙"))
    main.runner.set_provider(ScriptedProvider(decision(act("talk_to", text="只说给乙乙听" * 140))))
    send(main, "换人前的话")
    assert wait_until(lambda: main.body.engine.pending_count > 0)
    assert main.companions.call("gamma") is None
    assert wait_until(lambda: settled(main))
    assert main.conversation.finished_turns()[-1].results[0].status == "cancelled"
    req, _ = run(main.companions.companion, wait_until, decision(bond=change("other")))
    assert "只说给乙乙听" not in req.messages[-1].content and "换人前的话" not in req.messages[-1].content
    assert main.companions.companion.bonds.get(peer("alpha")) == Bond()
