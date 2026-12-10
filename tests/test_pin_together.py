"""两个角色时，用户改置顶两个窗口一起改（1.29.1）。

用户 2026-12-10 定的：用户在任何一个窗口的右键菜单或托盘里勾上、去掉「窗口置顶」，两个窗口都跟着变，
两人都被告知，都算用户亲手改的（她们要隔一会儿才能改回去）；她们自己用 pin_window 只改自己的窗口。
人设是临时目录里的两个测试人设（甲甲、乙乙），模型是测试后端。
"""
from __future__ import annotations

from agent_rig import act
from ati.actions.body_language import CODE_USER_CHOSE_PIN
from test_companion import make_main, two_settings  # noqa: F401 - pytest 的 fixture
from test_will import run
from test_window_touch import WITH_TOUCH, _two

WITH_PIN = WITH_TOUCH.model_copy(update={"actions": {**WITH_TOUCH.actions, "pin_window": True}})


def pinned(app) -> bool:
    return app.body.window_controller.state().always_on_top


def _pins(app) -> list[str]:
    said = []
    app.events.published.connect(lambda e: said.append(e.details[0]) if e.type == "window_pinned" else None)
    return said


def test_the_user_pins_one_and_both_follow(make_main, two_settings, wait_until):  # noqa: F811
    main, beta = _two(make_main, two_settings(permissions=WITH_PIN))
    for app in (main, beta):
        app.body.window.show()
    said_main, said_beta = _pins(main), _pins(beta)

    beta.body.window.user_set_always_on_top(True)  # 用户在乙乙的窗口里勾上置顶
    assert pinned(main) and pinned(beta)
    assert said_beta == ["用户把你和甲甲的窗口都设成了置顶。"]
    assert said_main == ["用户把你和乙乙的窗口都设成了置顶。"]
    # 两个都算用户亲手改的：她们一时改不回去
    for app in (main, beta):
        assert app.body.window_controller.last_user_pin()[0] is True
        [refused] = run(app, wait_until, act("pin_window", on=False))
        assert refused.status == "denied" and refused.code == CODE_USER_CHOSE_PIN
        assert pinned(app)

    main.body.window.user_set_always_on_top(False)  # 在甲甲的窗口里去掉
    assert not pinned(main) and not pinned(beta)
    assert said_main[-1] == "用户把你和乙乙的窗口都取消了置顶。"
    assert said_beta[-1] == "用户把你和甲甲的窗口都取消了置顶。"


def test_her_own_pin_stays_hers(make_main, two_settings, wait_until):  # noqa: F811
    main, beta = _two(make_main, two_settings(permissions=WITH_PIN))
    for app in (main, beta):
        app.body.window.show()
    [up] = run(beta, wait_until, act("pin_window", on=True))
    assert up.ok and pinned(beta) and not pinned(main)  # 她自己置顶不带着对方

    # 她置顶了、用户取消：照旧算「被关了一次」，另一个窗口本来就没置顶，不说什么
    said_main, said_beta = _pins(main), _pins(beta)
    beta.body.window.user_set_always_on_top(False)
    assert not pinned(beta) and not pinned(main)
    assert said_beta == ["用户取消了你设的置顶。"]
    assert said_main == []
    assert beta.body.window_controller.pin_reversals()


def test_alone_and_after_she_leaves_it_is_as_before(make_main, two_settings):  # noqa: F811
    main, beta = _two(make_main, two_settings(permissions=WITH_PIN))
    main.body.window.show()
    main.companions.send_back()
    said = _pins(main)
    main.body.window.user_set_always_on_top(True)
    assert pinned(main)
    assert said == ["用户把窗口设成了置顶。"]
