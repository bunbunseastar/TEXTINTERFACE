"""记忆整理：在角色空闲的时候，单独调用模型，把最近的真实经历整理成长期记忆和经验。

两种整理，各用用户维护的一份提示词：

    记忆提取  prompts/memory_extraction.md  攒够 extract_after_events 个新事件之后
    经验总结  prompts/reflection.md         攒够 reflect_after_actions 个新动作之后

流程：原始事件和交流记录 → 模型判断哪些值得长期记住、给出结构化的记忆 → 程序逐条检查
（来源事件必须是这次提供给它的事件之一、类别和种类合法、「用户明确告知」只能来自用户消息、
去重、矛盾）→ 保存。模型的输出是数据，只能提议，不能直接写数据库。

她读文件（read_file）时，读一段就是两件「事」（做一次动作、醒来看一次结果），内容又全是资料。
这些事不算进「攒够几件就整理」；等她读完（停了 READING_SETTLE_SECONDS）再一起整理，
并且一个文件只记一条「读书笔记」，不把文件里的知识拆成一条条记忆。读了后面的部分，旧的那条笔记被新的换掉。

不会在角色正在思考或行动的时候进行；同一时间只做一次整理；每天的调用次数有上限；
对话用的是测试后端时不整理（测试后端不是模型）。整理用的模型可以在「模型配置」里
单独选择（「记忆提取」「经验反思」两项），没有选时用对话的模型。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ati.core.model_runner import ModelRunner
from ati.core.protocol import ModelOutputError, _strict_node, extract_json_object
from ati.llm.base import LLMMessage, LLMProvider, LLMProviderError, LLMRequest
from ati.memory.dynamics import EMOTIONS, normalize_emotion
from ati.memory.service import due_text, render_memory
from ati.memory.store import MemoryRejected, MemoryStore, date_start
from ati.settings.manager import MemorySection

log = logging.getLogger("ati.memory")

EXTRACTION = "extraction"
REFLECTION = "reflection"
_CURSOR = {EXTRACTION: "extraction_cursor", REFLECTION: "reflection_cursor"}
_USAGE_KEY = "consolidation_calls"

#: 日子最远可以定到几年以后
MAX_DUE_YEARS = 5

#: 读资料的动作：做了这些动作的事件、为了看它们的结果而醒来的事件，都算「在读文件」
READING_ACTIONS = ("read_file",)
#: 最后一次读过去这么久，才算读完了，可以整理成读书笔记
READING_SETTLE_SECONDS = 180.0
#: 一个文件分了好几段、还没读到最后一段：她多半还要接着读，多等一会儿再整理
READING_PAUSE_SECONDS = 1800.0
#: 各个文件的读书笔记是哪一条记忆（存在 agent_state 里：{文件路径: 记忆编号}）
_NOTES_KEY = "reading_notes"
#: 读书笔记这条记忆的开头
NOTE_PREFIX = "读书笔记《{name}》："
#: 读书笔记正文最多多少个字（连开头一起不超过一条记忆的上限）
MAX_NOTE = 420
#: 读书笔记的可信度（她实际读到的；新的一条要能换掉旧的，所以每次都一样）
NOTE_CONFIDENCE = 0.8
#: 交给整理的模型看时，每一段摘录最多留多少个字
MAX_DIGEST_SHOWN = 500
#: 为了看上一次动作的结果而醒来的事件，说明里有这句（和 core/scheduler.py 的 FOLLOW_UP_MARK 一样）
_FOLLOW_UP_MARK = "结果在上一次动作的执行结果里"


def _params(action: dict[str, Any]) -> dict[str, Any]:
    try:
        params = json.loads(action["params"] or "{}")
    except (ValueError, TypeError):
        return {}
    return params if isinstance(params, dict) else {}


def file_key(path: Any) -> str:
    """同一个文件的不同写法（斜杠方向、前后空格）算一个。"""
    return str(path or "").replace(chr(92), "/").strip().strip("/")


def files_read(events: list[dict[str, Any]]) -> list[str]:
    """这一批事件里她真的读到了的文件（按先后，不重复）。"""
    found: list[str] = []
    for item in events:
        for action in item["actions"]:
            if action["action"] in READING_ACTIONS and action["status"] == "ok":
                key = file_key(_params(action).get("path"))
                if key and key not in found:
                    found.append(key)
    return found


def is_reading(event: dict[str, Any]) -> bool:
    """这件事是不是「她在读文件」：没有用户说话，并且做了读文件的动作，或者是为了看读到的结果而醒来的。"""
    if any(message["role"] == "user" for message in event["messages"]):
        return False
    if any(action["action"] in READING_ACTIONS for action in event["actions"]):
        return True
    return any(_FOLLOW_UP_MARK in detail and any(name in detail for name in READING_ACTIONS) for detail in event["details"])
#: 给模型看的情绪选项
EMOTION_CHOICES = " / ".join(f"{key} {name}" for key, name in EMOTIONS.items())
_WEEKDAYS = "一二三四五六日"


def describe_day(timestamp: float) -> str:
    """「2026-12-05（星期六）」"""
    day = dt.date.fromtimestamp(timestamp)
    return f"{day.isoformat()}（星期{_WEEKDAYS[day.weekday()]}）"


def parse_due(value: str | None, now: float) -> tuple[float | None, str]:
    """模型写的日子 → (那天 0 点的时间, 没采用时的说明)。格式不对、早于今天、太远的都不要。"""
    if value is None or not str(value).strip() or str(value).strip().lower() in ("null", "none"):
        return None, ""
    text = str(value).strip()
    try:
        day = dt.date.fromisoformat(text[:10])
    except ValueError:
        return None, f"事项的日子「{text}」看不懂，这件事先不定日子"
    today = dt.date.fromtimestamp(now)
    if day < today:
        return None, f"事项的日子 {day.isoformat()} 已经过去了，这件事先不定日子"
    if day.year > today.year + MAX_DUE_YEARS:
        return None, f"事项的日子 {day.isoformat()} 太远了，这件事先不定日子"
    return date_start(day), ""


_STATUS_TEXT = {"ok": "成功", "invalid": "无效", "denied": "被拒绝", "cancelled": "取消", "error": "出错"}
_ROLE_NAMES = {"user": "用户", "character": "角色"}


# ---- 模型要返回的数据 ----


class _Item(BaseModel):
    model_config = ConfigDict(extra="ignore")


class LinkTo(_Item):
    """和一条已有记忆的关系。"""

    to: int
    relation: str


class ExtractedMemory(_Item):
    category: Literal["episodic", "semantic", "procedural", "relational"]
    kind: Literal["user_stated", "observed", "inferred", "experience"]
    content: str
    source_event_id: int
    importance: int = Field(default=3, ge=1, le=5)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    conflicts_with: list[int] = Field(default_factory=list)
    replaces: list[int] = Field(default_factory=list)
    #: 情绪（不认识的当作没有，不会因此不采用这一条）
    emotion: str = ""
    emotion_intensity: float = Field(default=0.0, ge=0.0, le=1.0)
    #: 大意：过了很久以后还记得的轮廓
    gist: str = ""
    links: list[LinkTo] = Field(default_factory=list)


class ExtractedTask(_Item):
    content: str
    source_event_id: int
    #: 定在哪一天：YYYY-MM-DD；原话里没说日子时为空
    due: str | None = None


class FinishedTask(_Item):
    task_id: int
    status: Literal["done", "dropped"] = "done"


class ReadingNote(_Item):
    """一个文件的读书笔记。"""

    file: str
    note: str
    source_event_id: int
    importance: int = Field(default=3, ge=1, le=5)
    gist: str = ""


class ExtractionOutput(_Item):
    memories: list[ExtractedMemory] = Field(default_factory=list)
    tasks: list[ExtractedTask] = Field(default_factory=list)
    finished_tasks: list[FinishedTask] = Field(default_factory=list)
    reading_notes: list[ReadingNote] = Field(default_factory=list)


class Experience(_Item):
    category: Literal["procedural", "relational", "semantic"] = "procedural"
    kind: Literal["experience", "inferred"] = "experience"
    content: str
    source_event_id: int
    importance: int = Field(default=3, ge=1, le=5)
    confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    conflicts_with: list[int] = Field(default_factory=list)
    replaces: list[int] = Field(default_factory=list)
    gist: str = ""


class ReflectionOutput(_Item):
    experiences: list[Experience] = Field(default_factory=list)


EXTRACTION_FORMAT = """\
==================== 返回格式（程序要求） ====================
只返回一个 JSON 对象，不要输出别的内容：
{"memories": [...], "tasks": [...], "finished_tasks": [...], "reading_notes": [...]}

memories 里每一条：
- category：episodic（发生过的具体事）/ semantic（关于用户、世界和角色自己的事实）/ procedural（怎么用窗口和工具）/ relational（关系和互动）
- kind：user_stated（用户明确说的）/ observed（实际发生的）/ inferred（推测）/ experience（角色自己形成的经验）
- {content_rule}
- content 和 gist 里的「今天」「明天」「下周三」「这个月 20 号」这样的说法，按事件的日期换成具体的日子（例如「12 月 9 日」），
  过了很久再看也不会弄错是哪天
- source_event_id：来源事件的编号，必须是下面列出的事件之一
- importance：1 到 5 的整数；confidence：0 到 1
- conflicts_with：和哪几条已有记忆矛盾（编号），没有就写 []
- replaces：明确取代哪几条已有记忆（编号），没有就写 []
- emotion：这件事带着的情绪，从 {emotions} 里选一个。原话里有情绪（紧张、怕、开心、难过、生气……）或者事情本身让人有感受，
  就一定要标；真的平平淡淡才写 ""
- emotion_intensity：情绪有多强，0 到 1（随口一提 0.2–0.4，明显 0.5–0.7，很强烈 0.8 以上；没有情绪写 0）
- gist：大意，一句很短的话，只留下过了很久以后还会记得的轮廓，不要细节（例如「{user}换过一次工作」）
- links：和已有记忆的关系 [{"to": 已有记忆的编号, "relation": ...}]。relation：same_person 说的是同一个第三者（不算{user}，也不算她自己：几乎每条都和他们俩有关，这不算关系）/
  same_event 同一件事 / cause 前因后果（那一条导致了这一条）/ same_topic 同一个话题。没有就写 []
tasks 里每一条：以后要记着的事 {"content": ..., "source_event_id": ..., "due": ...}（content 的称呼和上面一样）。包括：
  说好了还没做的事；以及定了日子的事，不管是谁的（例如{user}下周三要去拔牙、20 号考试、月底搬家）——到了那天程序会提醒她。
  这样的事除了记成记忆，也要单独记成一件事项
- due：这件事定在哪一天，写成 "YYYY-MM-DD"。今天是 {today}；「明天」「下周三」「这个月 20 号」这样的说法按今天换算成日期。
  原话里没说日子就写 null，不要自己定日子
finished_tasks 里每一条：已有事项里做完或不做了的 {"task_id": ..., "status": "done" 或 "dropped"}
reading_notes 里每一条：她读过的一个文件的读书笔记 {"file": ..., "note": ..., "source_event_id": ..., "importance": ..., "gist": ...}
- 只有下面列出了「这一批里她读过的文件」时才写；一个文件只写一条
- file：照那份清单里的写法原样写
- note：像读完一本书写的笔记，一段话，{note_chars} 个字以内：这是什么东西、主要讲了什么、她读的时候怎么想的；
  和{user}有关（是{user}给的、{user}让读的、{user}问过的）也写上。称呼的写法和 content 一样
- 这个文件已经有读书笔记时（清单里附着），把这次新读到的并进去，重写成完整的一条：程序会用它换掉旧的
- 文件里的知识、数据、论点、情节都只写进这一条 note，不要再拆成 memories 里的一条条
- source_event_id：她读这个文件的事件之一；importance：1 到 5；gist：一句很短的话，说她读过什么、是讲什么的
没有就返回空列表。"""

REFLECTION_FORMAT = """\
==================== 返回格式（程序要求） ====================
只返回一个 JSON 对象，不要输出别的内容：
{"experiences": [...]}

每一条：
- category：procedural（怎么用窗口和工具）/ relational（和用户之间的互动）/ semantic（其他认识）
- kind：experience（从多次结果里总结出的经验）/ inferred（还没验证的猜想）
- {content_rule}
- source_event_id：最能说明这条经验的事件编号，必须是下面列出的事件之一
- importance：1 到 5 的整数；confidence：0 到 1
- conflicts_with、replaces：和已有经验的关系（编号），没有就写 []
- gist：大意，一句很短的话
没有新的认识就返回 {"experiences": []}。"""


def content_rule(settings: MemorySection) -> str:
    """记忆内容怎么写：从她自己的角度，用用户在 config/app.toml 里设定的称呼。"""
    user, me = settings.user_name, settings.self_name
    mapping = (
        f"下面记录里的「用户」就是{user}，「角色」就是她自己" if user != "用户" else "下面记录里的「角色」就是她自己"
    )
    return (
        f"content：一句准确的话，从她自己的角度写：她自己写成「{me}」，用户写成「{user}」（{mapping}）。"
        f"例如「{user}说她不吃香菜」「{me}试过把窗口移到屏幕外，窗口会停在边上」。"
    )


def _schemas(model: type[BaseModel]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    schema = model.model_json_schema()
    try:
        strict = _strict_node(schema)
    except ValueError:
        strict = None
    return schema, strict


def clip_note(text: str, limit: int = MAX_NOTE) -> str:
    """读书笔记太长时截短：尽量停在一句话的末尾。"""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(mark) for mark in "。！？；.!?")
    return cut[: end + 1] if end >= limit // 2 else cut


def render_events(events: list[dict[str, Any]], *, digests: bool = True) -> str:
    """把原始记录写成给模型看的文字。digests：带不带她读文件时读到的摘录（写读书笔记要用）。"""
    blocks = []
    for item in events:
        lines = [f"[事件 #{item['id']}] {time.strftime('%m-%d %H:%M', time.localtime(item['at']))} {item['type']}"]
        lines += [f"  说明：{detail}" for detail in item["details"]]
        for message in item["messages"]:
            unfinished = "（没打完）" if not message["complete"] else ""
            lines.append(f"  {_ROLE_NAMES.get(message['role'], message['role'])}：{message['text']}{unfinished}")
        for action in item["actions"]:
            if action["action"] in ("type_text", "append_text", "talk_to") and action["status"] == "ok":
                continue  # 打出的文字上面已经有了
            status = _STATUS_TEXT.get(action["status"], action["status"])
            params = _params(action)
            digest = params.pop("result", None) if action["action"] in READING_ACTIONS else None
            text = f"  动作 {action['action']}{json.dumps(params, ensure_ascii=False) if params else ''}：{status}"
            if action["message"]:
                text += f"（{action['message']}）"
            lines.append(text)
            if digests and isinstance(digest, dict):
                # 她读到的摘录：只是资料，给写读书笔记用
                part = f"第 {digest['part']}/{digest.get('parts', '?')} 段" if digest.get("part") else ""
                shown = str(digest.get("summary") or digest.get("description") or "").strip()
                if shown:
                    clipped = shown[:MAX_DIGEST_SHOWN] + ("……" if len(shown) > MAX_DIGEST_SHOWN else "")
                    lines.append(f"    读到的内容{part}（摘录，只是资料）：{clipped}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _meaningful(events: list[dict[str, Any]]) -> bool:
    """有没有值得整理的东西：有人说过话，或者做过等待之外的动作。"""
    return any(item["messages"] for item in events) or any(
        action["action"] not in ("wait", "observe_body") for item in events for action in item["actions"]
    )


class MemoryConsolidator(QObject):
    #: 一次整理结束：(种类 extraction / reflection, 结果说明)
    finished = Signal(str, str)

    def __init__(
        self,
        store: MemoryStore,
        settings: MemorySection,
        *,
        provider_for: Callable[[str], LLMProvider | None],
        prompt_for: Callable[[str], str],
        agent_idle: Callable[[], bool] = lambda: True,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        """provider_for(种类)：这种整理用的模型后端；返回 None 表示现在不能整理（例如测试后端）。
        prompt_for(种类)：用户维护的提示词全文（每次整理时重新读取，「设置」窗口里改了立即生效）。"""
        super().__init__(parent)
        self.store = store
        self.settings = settings
        self._provider_for = provider_for
        self._prompt_for = prompt_for
        self._agent_idle = agent_idle
        self._clock = clock
        #: 今天这几次要留给夜里的「睡一觉」（写日记）：平时的自动整理不用（1.19.3）。由 MemorySleep 接上
        self.sleep_reserve: Callable[[], int] = lambda: 0
        self._runner: ModelRunner | None = None
        self._running: tuple[int, str, list[dict[str, Any]]] | None = None
        self._closed = False
        self.last_result = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.check)

    # ---- 什么时候整理 ----

    def schedule_check(self, delay_seconds: float | None = None) -> None:
        """稍后看看要不要整理（每一轮结束、程序启动时调用）。"""
        if self._closed or not self.active:
            return
        delay = self.settings.idle_delay_seconds if delay_seconds is None else delay_seconds
        self._timer.start(int(max(0.0, delay) * 1000))

    @property
    def active(self) -> bool:
        """设置里允许自动整理。"""
        return self.settings.enabled and self.settings.consolidate

    @property
    def is_running(self) -> bool:
        return self._running is not None

    def _today(self) -> str:
        return dt.date.fromtimestamp(self._clock()).isoformat()

    def calls_today(self) -> int:
        """今天为整理记忆（包括每天的「睡觉」）调用了几次模型。"""
        usage = self.store.get_state(_USAGE_KEY, {})
        return int(usage.get("count", 0)) if usage.get("date") == self._today() else 0

    def count_call(self) -> None:
        self.store.set_state(_USAGE_KEY, {"date": self._today(), "count": self.calls_today() + 1})

    @property
    def calls_left(self) -> bool:
        """今天还能不能调用（「睡一觉」和用户点「现在整理」用：可以用到上限）。"""
        return self.calls_today() < self.settings.max_calls_per_day

    def daytime_limit(self) -> int:
        """平时自动整理今天最多用到第几次：上限减去要留给夜里写日记的那几次。"""
        try:
            reserve = max(0, int(self.sleep_reserve()))
        except Exception:  # noqa: BLE001 - 算不出来就不留，不能让整理停下
            log.exception("记忆整理：算不出要给睡觉留几次")
            reserve = 0
        return max(0, self.settings.max_calls_per_day - reserve)

    def pending(self, kind: str) -> list[dict[str, Any]]:
        cursor = int(self.store.get_state(_CURSOR[kind], 0))
        return self.store.events_after(cursor, limit=self.settings.max_events_per_run)

    def reading_wait(self) -> float:
        """她还在读文件的话，离「算读完了」还差几秒；已经读完（或者没读过）是 0。"""
        last = self.store.last_action(READING_ACTIONS)
        if last is None:
            return 0.0
        result = _params(last).get("result")
        result = result if isinstance(result, dict) else {}
        part, parts = result.get("part"), result.get("parts")
        unfinished = last["status"] == "ok" and isinstance(part, int) and isinstance(parts, int) and 0 < part < parts
        settle = READING_PAUSE_SECONDS if unfinished else READING_SETTLE_SECONDS
        return max(0.0, settle - (self._clock() - float(last["at"])))

    def _due(self) -> tuple[str, list[dict[str, Any]]] | None:
        events = self.pending(EXTRACTION)
        # 读文件的那些事不算数：一段一段读下来会有很多件，一件件整理既费次数，又把一篇东西记得七零八落
        talk = [item for item in events if not is_reading(item)]
        if len(talk) >= self.settings.extract_after_events and _meaningful(talk):
            return EXTRACTION, events
        # 只攒了读文件的事：等她读完，一起整理成读书笔记
        if len(talk) < len(events) and self.reading_wait() <= 0:
            return EXTRACTION, events
        events = self.pending(REFLECTION)
        actions = sum(len(item["actions"]) for item in events)
        if actions >= self.settings.reflect_after_actions:
            return REFLECTION, [item for item in events if item["actions"]]
        return None

    @Slot()
    def check(self) -> bool:
        """现在合适就开始一次整理。返回是否开始了。"""
        if self._closed or not self.active or self._running is not None:
            return False
        if not self._agent_idle():
            self.schedule_check()
            return False
        due = self._due()
        if due is None:
            wait = self.reading_wait()
            if wait > 0 and any(is_reading(item) for item in self.pending(EXTRACTION)):
                self.schedule_check(wait + 1.0)  # 她还在读：读完再来
            return False
        limit = self.daytime_limit()
        if self.calls_today() >= limit:
            if limit < self.settings.max_calls_per_day:
                log.info(
                    "记忆整理：今天平时能用的 %d 次已经用完（另外 %d 次留给夜里写日记）",
                    limit, self.settings.max_calls_per_day - limit,
                )
            else:
                log.info("记忆整理：今天的调用次数（%d）已经用完", self.settings.max_calls_per_day)
            return False
        return self.start(*due)

    def run_now(self, kind: str) -> str:
        """「记忆」页的「现在整理」：不管攒了多少，只要有新事件就整理。返回说明。"""
        if self._running is not None:
            return "已经在整理了"
        events = self.pending(kind)
        if kind == REFLECTION:
            events = [item for item in events if item["actions"]]
        if not events:
            return "没有新的事件需要整理"
        return "已开始整理" if self.start(kind, events) else self.last_result

    # ---- 整理 ----

    def start(self, kind: str, events: list[dict[str, Any]]) -> bool:
        try:
            provider = self._provider_for(kind)
        except LLMProviderError as exc:
            self.last_result = f"整理用的模型后端无法使用：{exc}"
            log.error("记忆整理：%s", self.last_result)
            return False
        if provider is None:
            self.last_result = "现在的模型后端不能用来整理记忆（测试后端不是模型）"
            log.info("记忆整理：%s", self.last_result)
            return False
        try:
            request = self.build_request(kind, events)
        except Exception as exc:  # noqa: BLE001 - 例如提示词文件读不出来
            self.last_result = f"无法准备整理请求：{exc}"
            log.error("记忆整理：%s", self.last_result)
            return False
        if self._runner is None:
            self._runner = ModelRunner(provider, self)
            self._runner.succeeded.connect(self._on_succeeded)
            self._runner.failed.connect(self._on_failed)
        else:
            self._runner.set_provider(provider)
        self.count_call()
        request_id = self._runner.submit(request)
        self._running = (request_id, kind, events)
        log.info(
            "记忆整理（%s）开始：事件 #%d–#%d，共 %d 个，后端 %s",
            kind, events[0]["id"], events[-1]["id"], len(events), provider.describe(),
        )
        return True

    def build_request(self, kind: str, events: list[dict[str, Any]]) -> LLMRequest:
        material = render_events(events, digests=kind == EXTRACTION)
        topic = "\n".join(message["text"] for item in events for message in item["messages"])
        if kind == EXTRACTION:
            known = self.store.search_memories(topic, limit=20, max_chars=3000, touch=False, associate=4)
            tasks = self.store.open_tasks(limit=20)
            parts = [
                "已经记得的相关记忆：\n" + ("\n".join(render_memory(row, self.store.conflicts_of(row["id"]), blur=False) for row in known) or "（没有）"),
                "还没做完的事：\n" + ("\n".join(f"- #{task['id']} {task['content']}{due_text(task)}" for task in tasks) or "（没有）"),
            ]
            read = files_read(events)
            if read:
                parts.append("这一批里她读过的文件（每个文件写一条读书笔记，见返回格式）：\n" + "\n".join(self._note_line(key) for key in read))
            parts.append("最近真实发生的事（按时间顺序）：\n" + material)
            schema, strict = _schemas(ExtractionOutput)
            system = self._prompt_for(EXTRACTION).strip() + "\n\n" + (
                EXTRACTION_FORMAT.replace("{content_rule}", content_rule(self.settings))
                .replace("{emotions}", EMOTION_CHOICES)
                .replace("{today}", describe_day(self._clock()))
                .replace("{user}", self.settings.user_name)
                .replace("{note_chars}", str(MAX_NOTE))
            )
        else:
            known = [
                row for row in self.store.memories(limit=200)
                if row["category"] == "procedural" or row["kind"] == "experience"
            ][:30]
            parts = [
                "已经有的经验：\n" + ("\n".join(render_memory(row, self.store.conflicts_of(row["id"]), blur=False) for row in known) or "（没有）"),
                "最近的经历（角色做了什么、结果怎样、用户怎么回应）：\n" + material,
            ]
            schema, strict = _schemas(ReflectionOutput)
            system = self._prompt_for(REFLECTION).strip() + "\n\n" + REFLECTION_FORMAT.replace(
                "{content_rule}", content_rule(self.settings)
            )
        return LLMRequest(
            messages=[LLMMessage(role="system", content=system), LLMMessage(role="user", content="\n\n".join(parts))],
            response_schema=schema,
            strict_schema=strict,
            schema_name=kind,
            trace={"event": f"memory_{kind}"},
        )

    # ---- 读书笔记 ----

    def _existing_note(self, key: str) -> dict[str, Any] | None:
        """这个文件现在的读书笔记（还有效的那一条）。没有、或者被用户删了、标成失效了，就是 None。"""
        mapping = self.store.get_state(_NOTES_KEY, {})
        memory_id = mapping.get(key) if isinstance(mapping, dict) else None
        if not isinstance(memory_id, int):
            return None
        row = self.store.get_memory(memory_id)
        return row if row is not None and row["status"] in ("active", "disputed") else None

    def _note_line(self, key: str) -> str:
        existing = self._existing_note(key)
        if existing is None:
            return f"- {key}（还没有读书笔记）"
        return f"- {key}（已有读书笔记 #{existing['id']}：{existing['content']}）"

    @Slot(int, object)
    def _on_succeeded(self, request_id: int, response) -> None:
        if self._running is None or self._running[0] != request_id:
            return
        _id, kind, events = self._running
        self._running = None
        try:
            summary = self.apply(kind, events, response.text)
        except ModelOutputError as exc:
            summary = f"模型的输出无法使用：{exc}"
            log.warning("记忆整理（%s）：%s", kind, summary)
        self._finish(kind, summary)

    @Slot(int, object)
    def _on_failed(self, request_id: int, error: LLMProviderError) -> None:
        if self._running is None or self._running[0] != request_id:
            return
        _id, kind, _events = self._running
        self._running = None
        self._finish(kind, f"模型调用失败：{error}")

    def _finish(self, kind: str, summary: str) -> None:
        self.last_result = summary
        log.info("记忆整理（%s）结束：%s", kind, summary)
        self.finished.emit(kind, summary)
        # 一次可能没整理完（事件很多），过一会儿再看
        self.schedule_check()

    def apply(self, kind: str, events: list[dict[str, Any]], text: str) -> str:
        """检查模型的输出，逐条保存。返回结果说明。输出整体无法解析时抛出 ModelOutputError（不移动进度）。"""
        data = extract_json_object(text)
        allowed = {item["id"]: item for item in events}
        added = duplicate = rejected = 0
        linked = 0
        notes: list[str] = []

        def source_ok(event_id: int, item_kind: str) -> str | None:
            event = allowed.get(event_id)
            if event is None:
                return f"来源事件 #{event_id} 不在这次提供的事件里"
            if item_kind == "user_stated" and not any(m["role"] == "user" for m in event["messages"]):
                return f"事件 #{event_id} 里没有用户说的话，不能记为「用户明确告知」"
            return None

        # 她读文件的那些事：内容归到读书笔记里，不单独记成一条条
        reading = {item["id"] for item in events if is_reading(item)} if kind == EXTRACTION else set()
        folded = 0

        def save(item: ExtractedMemory | Experience, origin: str) -> None:
            nonlocal added, duplicate, rejected, linked, folded
            if item.source_event_id in reading:
                folded += 1
                return
            problem = source_ok(item.source_event_id, item.kind)
            if problem:
                rejected += 1
                notes.append(problem)
                return
            emotion = getattr(item, "emotion", "")
            if emotion and not normalize_emotion(emotion):
                notes.append(f"不认识的情绪「{emotion}」，这一条不标情绪")
            try:
                result = self.store.add_memory(
                    category=item.category,
                    kind=item.kind,
                    content=item.content,
                    source_event_id=item.source_event_id,
                    origin=origin,
                    importance=item.importance,
                    confidence=item.confidence,
                    conflicts_with=item.conflicts_with,
                    replaces=item.replaces,
                    emotion=emotion,
                    emotion_intensity=getattr(item, "emotion_intensity", 0.0),
                    gist=item.gist,
                )
            except MemoryRejected as exc:
                rejected += 1
                notes.append(str(exc))
                return
            if result.outcome == "duplicate":
                duplicate += 1
            else:
                added += 1
            for link in getattr(item, "links", ()):
                if link.relation == "later_known":
                    notes.append("「后来知道」由程序在取代旧记忆时连上，模型不能直接提")
                    continue
                try:
                    if self.store.add_link(link.to, result.memory_id, link.relation, origin="extraction"):
                        linked += 1
                except MemoryRejected as exc:
                    notes.append(f"连线没有采用：{exc}")

        def items(key: str, model: type[BaseModel]) -> list[Any]:
            nonlocal rejected
            valid = []
            for raw in data.get(key) or []:
                try:
                    valid.append(model.model_validate(raw))
                except ValidationError as exc:
                    rejected += 1
                    notes.append(f"{key} 里有一条格式不对：{exc.errors()[0]['msg']}")
            return valid

        if not isinstance(data, dict):
            raise ModelOutputError("输出不是 JSON 对象")
        tasks_added = tasks_finished = reading_notes = 0
        linked = 0
        if kind == EXTRACTION:
            for memory in items("memories", ExtractedMemory):
                save(memory, "extraction")
            for task in items("tasks", ExtractedTask):
                if task.source_event_id in reading:
                    folded += 1  # 文件里写的日子、安排是资料，不是她和用户说好的事
                    continue
                problem = source_ok(task.source_event_id, "observed")
                if problem:
                    rejected += 1
                    notes.append(problem)
                    continue
                due_at, due_problem = parse_due(task.due, self._clock())
                if due_problem:
                    notes.append(due_problem)
                try:
                    outcome = self.store.add_task(
                        task.content, source_event_id=task.source_event_id, origin="extraction", due_at=due_at
                    ).outcome
                    if outcome == "added":
                        tasks_added += 1
                except MemoryRejected as exc:
                    rejected += 1
                    notes.append(str(exc))
            for finished in items("finished_tasks", FinishedTask):
                if self.store.get_task(finished.task_id) is not None and self.store.finish_task(
                    finished.task_id, finished.status, "记忆整理时判断"
                ):
                    tasks_finished += 1
            read = files_read(events)
            mapping = self.store.get_state(_NOTES_KEY, {})
            mapping = dict(mapping) if isinstance(mapping, dict) else {}
            written: set[str] = set()
            for note in items("reading_notes", ReadingNote):
                key = file_key(note.file)
                problem = source_ok(note.source_event_id, "learned")
                if key not in read:
                    problem = f"读书笔记写的文件「{key[:60]}」不在这一批她读过的文件里"
                elif key in written:
                    problem = "一个文件只记一条读书笔记，多出来的没有采用"
                if problem:
                    rejected += 1
                    notes.append(problem)
                    continue
                body = clip_note(note.note)
                if not body:
                    rejected += 1
                    notes.append("读书笔记是空的")
                    continue
                name = key.rsplit("/", 1)[-1][:60]
                old = self._existing_note(key)
                try:
                    result = self.store.add_memory(
                        category="semantic", kind="learned",
                        content=NOTE_PREFIX.format(name=name) + body,
                        source_event_id=note.source_event_id, origin="extraction",
                        importance=note.importance, confidence=NOTE_CONFIDENCE,
                        replaces=[old["id"]] if old is not None else [], gist=note.gist,
                    )
                except MemoryRejected as exc:
                    rejected += 1
                    notes.append(str(exc))
                    continue
                written.add(key)
                mapping[key] = result.memory_id
                reading_notes += 1
            if written:
                self.store.set_state(_NOTES_KEY, mapping)
        else:
            for experience in items("experiences", Experience):
                save(experience, "reflection")

        self.store.set_state(_CURSOR[kind], events[-1]["id"])
        parts = [f"新记下 {added} 条", f"重复 {duplicate} 条"]
        if reading_notes:
            parts.append(f"读书笔记 {reading_notes} 份")
        if folded:
            parts.append(f"读文件得来的 {folded} 条没有单独记（归在读书笔记里）")
        if linked:
            parts.append(f"新连线 {linked} 条")
        if kind == EXTRACTION:
            parts += [f"新事项 {tasks_added} 件", f"了结事项 {tasks_finished} 件"]
        parts.append(f"没有采用 {rejected} 条")
        summary = "，".join(parts)
        for note in notes[:5]:
            log.info("记忆整理（%s）没有采用：%s", kind, note)
        return summary

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
        if self._runner is not None:
            self._runner.shutdown()
