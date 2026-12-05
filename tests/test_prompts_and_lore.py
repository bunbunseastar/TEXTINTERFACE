"""资料库按话题想起、工作台的「提示词」页。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ati.actions import ActionResult, PermissionManager, build_default_registry, build_observation
from ati.core.character import CharacterLoader
from ati.core.context import ContextBuilder
from ati.core.conversation import Conversation
from ati.core.lore import Lore, parse_lore
from ati.core.protocol import parse_model_output
from ati.core.recall import LORE_TITLE, Recollection, spoken_texts, topic_of
from ati.dev.prompts_page import PromptPart, PromptsPage, save_part

LORE = """# 说明文字，不是条目

- 标题之前的这一条也不算

## 我的口味
- 我喜欢在冬天煮[测试]火锅，放很多蘑菇。
- 我不喝酒，喜欢大杯的[测试]抹茶奶盖。

## 我和阿青
- 阿青是我的[测试]同事，
  这一条写成了两行。
- 阿青每次都迟到。

## 我的童年
- 小时候我在院子里挖[测试]蚯蚓。
"""


def lore() -> Lore:
    return Lore(parse_lore(LORE))


# ---- 解析 ----


def test_parse_lore_reads_sections_and_entries_only():
    entries = parse_lore(LORE)
    assert [(entry.section, entry.text) for entry in entries] == [
        ("我的口味", "我喜欢在冬天煮[测试]火锅，放很多蘑菇。"),
        ("我的口味", "我不喝酒，喜欢大杯的[测试]抹茶奶盖。"),
        ("我和阿青", "阿青是我的[测试]同事， 这一条写成了两行。"),
        ("我和阿青", "阿青每次都迟到。"),
        ("我的童年", "小时候我在院子里挖[测试]蚯蚓。"),
    ]
    assert parse_lore(None) == () and parse_lore("") == ()


# ---- 按话题想起 ----


def test_recall_finds_entries_sharing_rare_words():
    recalled = lore().recall("晚上吃火锅吧")
    assert [entry.text for entry in recalled] == ["我喜欢在冬天煮[测试]火锅，放很多蘑菇。"]


def test_common_chat_words_do_not_trigger_recall():
    assert lore().recall("你在干嘛？今天怎么样") == []
    assert lore().recall("") == [] and lore().recall("   ") == []


def test_naming_the_person_of_a_section_prefers_it():
    recalled = lore().recall("阿青")
    assert recalled and all(entry.section == "我和阿青" for entry in recalled)


def test_recall_respects_limit_and_length_budget():
    hotpot = [f"- 火锅的事之{i}" for i in range(6)]
    others = [f"- 别的事情编号{i}" for i in range(60)]
    many = Lore(parse_lore("## 块\n" + "\n".join(hotpot + others)))
    assert len(many.recall("火锅", limit=3)) == 3
    budget = many.recall("火锅", max_chars=25)
    assert sum(len(entry.text) for entry in budget) <= 25 and len(budget) >= 1


def test_real_lore_file_loads():
    root = Path(__file__).resolve().parents[1]
    profile = CharacterLoader(root / "characters").load("example")
    assert profile.lore is not None
    assert len(Lore(parse_lore(profile.lore))) >= 5


# ---- 话题和回调 ----


def _turn(conversation: Conversation, event: str, texts=(), output: str | None = None, results=()):
    turn = conversation.begin(event, tuple(texts))
    turn.decision = parse_model_output(output) if output is not None else None
    turn.results = list(results)
    turn.finished = True
    return turn


def _ok(action: str) -> ActionResult:
    return ActionResult(batch_id=1, index=0, action=action, status="ok", code="ok")


def test_topic_is_the_user_message_or_recent_conversation():
    conversation = Conversation()
    said = _turn(
        conversation,
        "user_message",
        ["[测试] 你还记得蚯蚓吗"],
        '{"actions": [{"action": "type_text", "params": {"text": "[测试] 记得，院子里的"}}, {"action": "wait"}]}',
        [_ok("type_text"), _ok("wait")],
    )
    assert spoken_texts(said) == ["[测试] 记得，院子里的"]
    current = conversation.begin("user_message", ("[测试] 火锅",))
    assert topic_of(current, [said]) == "[测试] 火锅"
    woke = conversation.begin("timer_wake", ())
    assert topic_of(woke, [said]) == "[测试] 你还记得蚯蚓吗\n[测试] 记得，院子里的"


def test_failed_text_is_not_part_of_the_topic():
    conversation = Conversation()
    turn = _turn(
        conversation,
        "user_message",
        [],
        '{"actions": [{"action": "type_text", "params": {"text": "没打出来"}}]}',
        [ActionResult(batch_id=1, index=0, action="type_text", status="denied", code="denied")],
    )
    assert spoken_texts(turn) == []


def test_recollection_puts_recalled_lore_before_the_event(rig, make_character):
    r = rig()
    builder = ContextBuilder(
        system_prompt="[测试] 系统",
        decision_prompt="[测试] 决策",
        character=CharacterLoader(make_character()).load("tester"),
        registry=build_default_registry(),
        permissions=r.permissions,
        recall=Recollection(lore()),
    )
    conversation = Conversation()
    current = conversation.begin("user_message", ("[测试] 想吃火锅",))

    def fake_observation():
        return build_observation(r.body, r.permissions)

    request = builder.build(current, [], fake_observation())
    last = request.messages[-1].content
    assert LORE_TITLE in last
    assert last.index("我喜欢在冬天煮[测试]火锅") < last.index("[测试] 想吃火锅")
    # 没有相关的就不出现这一节
    quiet = builder.build(conversation.begin("user_message", ("[测试] 嗯",)), [], fake_observation())
    assert LORE_TITLE not in quiet.messages[-1].content


def test_update_prompts_takes_effect_on_the_next_request(qapp, make_character, make_permissions):
    character = CharacterLoader(make_character()).load("tester")
    builder = ContextBuilder(
        system_prompt="[测试] 旧的",
        decision_prompt="[测试] 旧决策",
        character=character,
        registry=build_default_registry(),
        permissions=PermissionManager(make_permissions()),
    )
    builder.update_prompts(system_prompt="[测试] 新的", decision_prompt="[测试] 新决策", character=character)
    assert builder.build_system().startswith("[测试] 新的")
    assert "目前可以使用的动作" in builder.protocol_text()


# ---- 提示词页 ----


def test_save_part_backs_up_and_rejects_empty_required(tmp_path):
    target = tmp_path / "prompts" / "agent_system.md"
    target.parent.mkdir()
    target.write_text("旧内容\n", encoding="utf-8")
    part = PromptPart("系统提示词", "说明", path=target, label="prompts/agent_system.md", required=True)
    backups = tmp_path / "backups"

    with pytest.raises(ValueError):
        save_part(part, "   \n", backups)
    assert target.read_text(encoding="utf-8") == "旧内容\n"

    backup = save_part(part, "新内容", backups)
    assert target.read_text(encoding="utf-8") == "新内容\n"
    assert backup is not None and backup.read_text(encoding="utf-8") == "旧内容\n"
    assert not list(target.parent.glob("*.saving"))


def test_prompts_page_edits_saves_and_reports(qapp, tmp_path):
    first = tmp_path / "a.md"
    first.write_text("[测试] 第一部分\n", encoding="utf-8")
    saved = []
    parts = [
        PromptPart("第一部分", "说明一", path=first, label="prompts/a.md", required=True),
        PromptPart("程序生成", "说明二", label="程序生成（x.py）", generated=lambda: "[测试] 生成的内容"),
    ]
    page = PromptsPage(parts, backup_dir=tmp_path / "backups", on_saved=lambda: saved.append(1) or None)

    assert "prompts/a.md" in page.title.text() and page.editor.toPlainText() == "[测试] 第一部分\n"
    assert not page.save_button.isEnabled()
    page.editor.setPlainText("[测试] 改过的")
    assert page.has_unsaved_changes() and page.save_button.isEnabled()
    page.save_current()
    assert first.read_text(encoding="utf-8") == "[测试] 改过的\n"
    assert saved == [1] and "已保存" in page.status.text() and not page.has_unsaved_changes()

    page.list.setCurrentRow(1)
    assert page.editor.isReadOnly() and page.editor.toPlainText() == "[测试] 生成的内容"
    assert "只能查看" in page.title.text()

    page.list.setCurrentRow(0)
    page.editor.setPlainText("")
    page.save_current()
    assert "没有保存" in page.status.text() and first.read_text(encoding="utf-8") == "[测试] 改过的\n"
    page.revert_current()
    assert page.editor.toPlainText() == "[测试] 改过的\n" and not page.has_unsaved_changes()
    page.deleteLater()


def test_drafts_survive_switching_between_parts(qapp, tmp_path):
    files = [tmp_path / "a.md", tmp_path / "b.md"]
    for path in files:
        path.write_text(f"[测试] {path.stem}\n", encoding="utf-8")
    page = PromptsPage(
        [PromptPart(path.stem, "", path=path, label=path.name) for path in files], backup_dir=tmp_path / "bk"
    )
    page.editor.setPlainText("[测试] a 的草稿")
    page.list.setCurrentRow(1)
    page.list.setCurrentRow(0)
    assert page.editor.toPlainText() == "[测试] a 的草稿"
    assert files[0].read_text(encoding="utf-8") == "[测试] a\n"
    page.deleteLater()


def test_app_prompt_page_lists_every_part_and_reloads(qapp, tmp_path, project_root):
    """真实的程序：页里列出的文件都存在；改了系统提示词保存后，下一次请求就用新的。"""
    from test_app_smoke import make_settings

    from ati.app import AtiApplication
    from ati.settings.manager import PathsSection

    prompts = tmp_path / "prompts"
    characters = tmp_path / "characters"
    shutil.copytree(project_root / "prompts", prompts)
    shutil.copytree(project_root / "characters", characters)
    settings = make_settings(
        tmp_path, paths=PathsSection(characters_dir=str(characters), prompts_dir=str(prompts))
    )
    app = AtiApplication(settings, qapp, use_tray=False)
    try:
        parts = app.prompt_parts()
        titles = [part.title for part in parts]
        assert titles[:2] == ["核心人格", "说话和行动的规则"]
        assert "资料库" in titles and "动作协议" in titles and "决策提示词" in titles
        for part in parts:
            if part.editable:
                # 内置的部分没改过时还没有文件，显示的是内置的内容
                assert part.path.is_file() or part.builtin is not None or not part.required, part.label
                assert part.label and not Path(part.label).is_absolute()
        identity_part = parts[0]
        save_part(identity_part, "[测试] 改过的核心人格", tmp_path / "bk")
        assert app.reload_prompts() is None
        assert app.context_builder.build_system().startswith("[测试] 改过的核心人格")

        # 改坏了（决策提示词变成空的）：保持原来的内容，报告原因
        decision = next(part for part in parts if part.title == "决策提示词")
        decision.path.parent.mkdir(parents=True, exist_ok=True)
        decision.path.write_text("", encoding="utf-8")
        assert app.reload_prompts()
        assert app.context_builder.build_system().startswith("[测试] 改过的核心人格")
    finally:
        app.shutdown()
