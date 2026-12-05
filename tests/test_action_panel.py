"""「动作测试」页（开发者模式下在「设置」窗口里）。"""
from __future__ import annotations

import json

import pytest

from ati.actions import ActionExecutor, ActionResult, PermissionManager, build_default_registry, parse_action_payload
from ati.body.terminal import TerminalBody
from ati.dev.action_panel import ACTION_PAGE_TITLE, ActionPage, build_examples, format_result
from ati.dev.settings_window import SettingsWindow
from ati.settings import AppConfig, TypingSection


@pytest.fixture
def setup(qapp, make_permissions):
    body = TerminalBody(AppConfig(typing=TypingSection(chars_per_second=2000)))
    body.window_controller.show()
    executor = ActionExecutor(
        build_default_registry(), PermissionManager(make_permissions()), body, window_recoverable=lambda: True
    )
    panel = ActionPage(executor, body)
    window = SettingsWindow("ATI")
    window.add_page(ACTION_PAGE_TITLE, panel)
    window.bring_to_front()
    qapp.processEvents()
    yield panel, executor, body
    executor.shutdown()
    window.force_close()
    body.window.force_close()
    window.deleteLater()
    body.window.deleteLater()
    qapp.processEvents()


def log_text(panel: ActionPage) -> str:
    return panel.log_view.toPlainText()


def example_index(panel: ActionPage, keyword: str) -> int:
    for index in range(panel.example_box.count()):
        if keyword in panel.example_box.itemText(index):
            return index
    raise AssertionError(f"没有包含「{keyword}」的示例")


# ---- 示例 ----


def test_every_action_has_an_example(setup):
    panel, executor, body = setup
    used = set()
    for _title, payload in build_examples(body.observe()):
        for item in parse_action_payload(payload):
            used.add(item["action"])
    assert set(executor.registry.names()) <= used


def test_example_texts_are_marked_as_test_data(setup):
    """示例文字只是测试数据，必须带有 [测试] 标记，不能看起来像角色说的话。"""
    panel, executor, body = setup
    for _title, payload in build_examples(body.observe()):
        for item in parse_action_payload(payload):
            text = item.get("params", {}).get("text")
            if text is not None:
                assert text.startswith("[测试]"), text


def test_selecting_an_example_fills_the_editor(setup):
    panel, executor, body = setup
    index = example_index(panel, "resize_window")
    panel.load_example(index)

    assert json.loads(panel.editor.toPlainText()) == {"action": "resize_window", "params": {"width": 480, "height": 300}}
    panel.load_example(example_index(panel, "type_text"))
    assert "[测试]" in panel.editor.toPlainText()  # 中文原样显示，不是 \uXXXX


# ---- 执行 ----


def test_running_an_instruction_changes_the_window(setup, wait_until):
    panel, executor, body = setup
    panel.editor.setPlainText('{"action": "resize_window", "params": {"width": 500, "height": 320}}')

    panel.run_button.click()

    assert wait_until(lambda: "批结束" in log_text(panel))
    state = body.window_controller.state()
    assert (state.width, state.height) == (500, 320)
    assert "#1.0 resize_window  ✔ 成功" in log_text(panel)
    assert '"width": 500' in log_text(panel)
    assert "大小 500×320" in panel.state_label.text()


def test_sequence_example_runs_in_order(setup, wait_until):
    panel, executor, body = setup
    panel.load_example(example_index(panel, "连续动作"))
    batch_id = panel.run_current()

    assert wait_until(lambda: f"第 {batch_id} 批结束：10 条成功，0 条没有成功" in log_text(panel), 8000)
    text = body.window.display.plain_text()
    assert text == "[测试] 第一步：逐字输出。\n[测试] 第二步：变大、换颜色之后的文字。"
    state = body.observe()
    assert (state.font_size, state.text_color, state.window.opacity) == (22, "#e6c07b", 0.7)


def test_malformed_json_is_reported_and_nothing_runs(setup, wait_until):
    panel, executor, body = setup
    panel.editor.setPlainText('{"action": "clear_text"')

    assert panel.run_current() is None
    assert "指令无法解析" in log_text(panel) and "不是合法的 JSON" in log_text(panel)
    assert executor.pending_count == 0


def test_illegal_params_example_is_rejected(setup, wait_until):
    panel, executor, body = setup
    before = body.observe()
    panel.load_example(example_index(panel, "非法参数"))
    panel.run_current()

    assert wait_until(lambda: "批结束：0 条成功，4 条没有成功" in log_text(panel))
    assert log_text(panel).count("✘ 不合法 [invalid_params]") == 4
    assert "width：必须是整数" in log_text(panel)
    assert body.observe() == before


def test_unknown_action_example_is_rejected(setup, wait_until):
    panel, executor, body = setup
    panel.load_example(example_index(panel, "未知动作"))
    panel.run_current()

    assert wait_until(lambda: "批结束" in log_text(panel))
    assert "run_shell  ✘ 不合法 [unknown_action]  没有名为 run_shell 的动作" in log_text(panel)


def test_out_of_range_example_is_adjusted(setup, wait_until):
    panel, executor, body = setup
    panel.load_example(example_index(panel, "超出范围"))
    panel.run_current()

    assert wait_until(lambda: "批结束：4 条成功，0 条没有成功" in log_text(panel))
    assert log_text(panel).count('"clamped": true') == 4
    state = body.observe()
    area = body.window_controller.work_area()
    assert state.window.opacity == 0.3 and state.font_size == 72
    assert state.window.frame_width <= area.width and state.window.x >= area.x


def test_restore_example_brings_back_the_original_look(setup, wait_until):
    panel, executor, body = setup
    original = body.observe()
    panel.load_example(example_index(panel, "超出范围"))
    panel.run_current()
    assert wait_until(lambda: "第 1 批结束" in log_text(panel))

    panel.load_example(example_index(panel, "恢复原来的外观"))
    panel.run_current()
    assert wait_until(lambda: "第 2 批结束" in log_text(panel))

    restored = body.observe()
    assert (restored.font_size, restored.text_color) == (original.font_size, original.text_color)
    assert (restored.window.width, restored.window.height) == (original.window.width, original.window.height)
    assert restored.window.opacity == 1.0


# ---- 权限勾选框 ----


def test_permission_boxes_match_and_control_permissions(setup, wait_until):
    panel, executor, body = setup
    assert set(panel.permission_boxes) == set(executor.registry.names())
    assert all(box.isChecked() for box in panel.permission_boxes.values())

    panel.permission_boxes["clear_text"].setChecked(False)
    assert executor.permissions.is_enabled("clear_text") is False
    panel.editor.setPlainText('{"action": "clear_text"}')
    panel.run_current()
    assert wait_until(lambda: "✘ 被拒绝 [permission_denied]" in log_text(panel))

    panel.permission_boxes["clear_text"].setChecked(True)
    panel.run_current()
    assert wait_until(lambda: "#2.0 clear_text  ✔ 成功" in log_text(panel))


def test_permission_boxes_reflect_config(qapp, make_permissions):
    body = TerminalBody(AppConfig())
    executor = ActionExecutor(
        build_default_registry(), PermissionManager(make_permissions(deny=("hide_window",))), body
    )
    panel = ActionPage(executor, body)

    assert panel.permission_boxes["hide_window"].isChecked() is False
    assert panel.permission_boxes["type_text"].isChecked() is True
    panel.stop()
    panel.deleteLater()
    body.window.force_close()


# ---- 取消与暂停 ----


def test_cancel_button(setup, wait_until):
    panel, executor, body = setup
    panel.load_example(example_index(panel, "长时间等待"))
    panel.run_current()
    assert wait_until(lambda: executor.current_action == "wait")

    panel.cancel_button.click()

    assert executor.pending_count == 0
    assert "取消全部动作：取消了 2 条" in log_text(panel)
    assert log_text(panel).count("✘ 已取消 [cancelled_by_user]") == 2
    assert "等待结束" not in body.window.display.plain_text()


def test_pause_button_cancels_and_blocks_actions(setup, wait_until):
    panel, executor, body = setup
    panel.load_example(example_index(panel, "长时间等待"))
    panel.run_current()
    assert wait_until(lambda: executor.current_action == "wait")

    panel.pause_button.click()

    assert body.is_paused and executor.pending_count == 0
    assert "[cancelled_by_pause]" in log_text(panel)
    panel.run_current()
    assert wait_until(lambda: "✘ 被拒绝 [paused]" in log_text(panel))

    panel.pause_button.click()
    assert body.is_paused is False


def test_pause_button_follows_pause_from_elsewhere(setup):
    panel, executor, body = setup
    body.set_paused(True)  # 例如用户在托盘菜单里暂停
    assert panel.pause_button.isChecked() is True
    body.set_paused(False)
    assert panel.pause_button.isChecked() is False


def test_show_button_is_a_user_action(setup, qapp):
    """面板上的「显示主窗口」是用户本人的操作，可以重新打开用户关掉的窗口。"""
    panel, executor, body = setup
    body.window.close_to_tray = True
    body.window.close()
    qapp.processEvents()
    assert body.window_controller.state().hidden_by_user is True

    panel.show_button.click()

    state = body.window_controller.state()
    assert state.visible is True and state.hidden_by_user is False


# ---- 显示 ----


def test_state_label_describes_the_window(setup, qapp):
    panel, executor, body = setup
    panel.refresh_state()
    text = panel.state_label.text()
    assert "大小 360×240" in text and "不透明度 1" in text and "可见" in text
    assert "字号 11 pt" in text and "未暂停" in text

    body.window.close_to_tray = True
    body.window.close()
    qapp.processEvents()
    panel.refresh_state()
    assert "已隐藏（用户关闭）" in panel.state_label.text()


def test_closing_the_settings_window_does_not_affect_the_window(setup, qapp):
    panel, executor, body = setup
    window = panel.window()
    assert isinstance(window, SettingsWindow) and window.page_titles() == [ACTION_PAGE_TITLE]
    window.close()
    qapp.processEvents()

    assert not window.isVisible() and body.window.isVisible()
    window.bring_to_front()
    assert window.isVisible() and panel.isVisible()


def test_page_refresh_follows_visibility(setup, qapp):
    """定时刷新只在这一页看得见的时候进行；窗口关掉或程序退出时停止。"""
    panel, executor, body = setup
    window = panel.window()
    assert panel._refresh_timer.isActive()
    window.close()
    qapp.processEvents()
    assert not panel._refresh_timer.isActive()
    window.bring_to_front()
    qapp.processEvents()
    assert panel._refresh_timer.isActive()
    window.force_close()
    assert not panel._refresh_timer.isActive()


def test_format_result():
    ok = ActionResult(batch_id=3, index=1, action="wait", status="ok", code="ok", data={"seconds": 2.0}, duration_ms=2003)
    denied = ActionResult(batch_id=3, index=2, action="hide_window", status="denied", code="no_way_back", message="不能隐藏")
    nameless = ActionResult(batch_id=4, index=0, action="", status="invalid", code="invalid_format", message="格式不对")

    assert format_result(ok) == '#3.1 wait  ✔ 成功  2003 ms  {"seconds": 2.0}'
    assert format_result(denied) == "#3.2 hide_window  ✘ 被拒绝 [no_way_back]  不能隐藏"
    assert format_result(nameless) == "#4.0 （无名称）  ✘ 不合法 [invalid_format]  格式不对"
