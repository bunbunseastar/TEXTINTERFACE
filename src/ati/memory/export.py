"""把记忆导出成文件：给用户自己保存、查看或搬到别处。

- JSON：完整的数据——全部记忆（包括已失效和被取代的）、全部事项、全部交流记录。
- Markdown：给人读的——记忆按状态和类别分组，还有事项。交流记录太长，只放在 JSON 里。

导出只读取记忆库，不修改它。先写到临时文件，写完再换成目标文件，中途出错不会留下半个文件。
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

from ati import __version__
from ati.memory.dynamics import EMOTIONS
from ati.memory.store import CATEGORIES, DIARY_LEVELS, KINDS, STATUSES, MemoryStore
from ati.self_model.schema import KINDS as GROWTH_KINDS, STATES as GROWTH_STATES

FORMAT_VERSION = 1
TASK_STATUSES = {"open": "还没做完", "done": "做完了", "dropped": "不做了"}


def _time(timestamp: Any) -> str:
    if not isinstance(timestamp, (int, float)):
        return ""
    return dt.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def export_json(data: dict[str, list[dict[str, Any]]], exported_at: dt.datetime) -> str:
    payload = {
        "format": "ati-memory-export",
        "format_version": FORMAT_VERSION,
        "app_version": __version__,
        "exported_at": exported_at.isoformat(timespec="seconds"),
        **data,
    }
    return json.dumps(payload, ensure_ascii=False, indent=1) + "\n"


def export_markdown(data: dict[str, list[dict[str, Any]]], exported_at: dt.datetime) -> str:
    memories = data.get("memories", [])
    tasks = data.get("tasks", [])
    by_status: dict[str, list[dict[str, Any]]] = {}
    for memory in memories:
        by_status.setdefault(str(memory.get("status")), []).append(memory)
    open_tasks = [task for task in tasks if task.get("status") == "open"]
    closed_tasks = [task for task in tasks if task.get("status") != "open"]

    lines = [
        "# 记忆导出",
        "",
        f"导出时间：{exported_at.strftime('%Y-%m-%d %H:%M')}　程序版本：ATI {__version__}",
        "",
        f"有效 {len(by_status.get('active', []))} 条，有争议 {len(by_status.get('disputed', []))} 条，"
        f"已失效或被取代 {len(by_status.get('invalid', [])) + len(by_status.get('superseded', []))} 条；"
        f"还没做完的事 {len(open_tasks)} 件。交流记录 {len(data.get('messages', []))} 条只在 JSON 导出里。",
    ]

    def memory_line(memory: dict[str, Any]) -> str:
        kind = KINDS.get(str(memory.get("kind")), str(memory.get("kind")))
        extra = f"{kind} · 重要 {memory.get('importance')} · 可信 {memory.get('confidence')} · {_time(memory.get('created_at'))}"
        emotion = EMOTIONS.get(str(memory.get("emotion") or ""), "")
        if emotion:
            extra += f" · {emotion} {memory.get('emotion_intensity') or 0:.1f}"
        if memory.get("blurred_at"):
            extra += " · 模糊了"
        note = f"（备注：{memory['note']}）" if memory.get("note") else ""
        gist = f"\n  大意：{memory['gist']}" if memory.get("gist") else ""
        return f"- [#{memory.get('id')}] {memory.get('content')}　（{extra}）{note}{gist}"

    def memory_section(title: str, items: list[dict[str, Any]], *, by_category: bool) -> None:
        lines.extend(["", f"## {title}", ""])
        if not items:
            lines.append("（没有）")
            return
        if not by_category:
            lines.extend(memory_line(memory) for memory in items)
            return
        for category, label in CATEGORIES.items():
            group = [memory for memory in items if memory.get("category") == category]
            if group:
                lines.extend([f"### {label}", ""])
                lines.extend(memory_line(memory) for memory in group)
                lines.append("")
        if lines[-1] == "":
            lines.pop()

    memory_section("有效的记忆", by_status.get("active", []), by_category=True)
    memory_section("有争议的记忆", by_status.get("disputed", []), by_category=False)

    lines.extend(["", "## 还没做完的事", ""])
    if open_tasks:
        for task in open_tasks:
            due = f"，定在 {_time(task['due_at'])[:10]}" if task.get("due_at") else ""
            lines.append(f"- [#{task.get('id')}] {task.get('content')}　（{_time(task.get('created_at'))} 记下{due}）")
    else:
        lines.append("（没有）")

    lines.extend(["", "## 已经了结的事", ""])
    if closed_tasks:
        for task in closed_tasks:
            status = TASK_STATUSES.get(str(task.get("status")), str(task.get("status")))
            note = f"：{task['note']}" if task.get("note") else ""
            lines.append(f"- [#{task.get('id')}] {task.get('content')}　（{status}{note}）")
    else:
        lines.append("（没有）")

    lines.extend(["", "## 她写的日记", ""])
    entries = data.get("diary", [])
    if entries:
        for entry in entries:
            level = DIARY_LEVELS.get(str(entry.get("level")), str(entry.get("level")))
            title = f"「{entry['title']}」" if entry.get("title") else ""
            lines.extend([
                f"### {level} {_time(entry.get('period_start'))[:10]} 到 {_time(entry.get('period_end'))[:10]}{title}",
                "",
                str(entry.get("content", "")),
                "",
            ])
        lines.pop()
    else:
        lines.append("（没有）")

    if data.get("self_model"):
        lines.extend(["", "## 自我认识", ""])
        for row in data["self_model"]:
            lines.append(f"- [#{row['id']}] {GROWTH_KINDS[row['kind']]} · {GROWTH_STATES[row['status']]}：{row['content']}")
    old = by_status.get("invalid", []) + by_status.get("superseded", [])
    old.sort(key=lambda memory: memory.get("id") or 0)
    lines.extend(["", "## 已失效或被取代的记忆", ""])
    if old:
        for memory in old:
            status = STATUSES.get(str(memory.get("status")), str(memory.get("status")))
            lines.append(f"{memory_line(memory)}　【{status}】")
    else:
        lines.append("（没有）")
    return "\n".join(lines) + "\n"


def export_memories(store: MemoryStore, path: Path | str, *, now: dt.datetime | None = None) -> dict[str, int]:
    """按文件后缀（.json 或 .md）导出，返回导出了多少条。"""
    path = Path(path)
    exported_at = now or dt.datetime.now()
    data = store.export_data()
    suffix = path.suffix.lower()
    if suffix == ".json":
        text = export_json(data, exported_at)
    elif suffix in (".md", ".markdown"):
        text = export_markdown(data, exported_at)
    else:
        raise ValueError(f"不支持的导出格式「{path.suffix or '（没有后缀）'}」：请用 .json 或 .md")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return {key: len(value) for key, value in data.items()}
