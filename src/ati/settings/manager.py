"""配置读取与校验。

配置文件为 TOML，位于 <项目根目录>/config/。读取后用 Pydantic 校验：
未知的键、类型错误和越界的值都会报 ConfigError，而不是悄悄使用默认值。

本模块只读取配置，不依赖 Qt，也不读取角色资料或用户数据。
"""
from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from ati.self_model.schema import GrowthSection

#: "#rrggbb" 形式的颜色
HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]

ENV_HOME = "ATI_HOME"
APP_CONFIG = "app.toml"
MODELS_CONFIG = "models.toml"
PERMISSIONS_CONFIG = "permissions.toml"


class ConfigError(Exception):
    """配置文件缺失、无法解析或内容不合法。"""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AppSection(_Section):
    name: str = "Augustine — Text Interface"
    character: str = "example"


class WindowSection(_Section):
    title: str = "Augustine"
    width: int = Field(default=360, ge=200, le=3840)
    height: int = Field(default=240, ge=120, le=2160)
    min_width: int = Field(default=240, ge=160, le=3840)
    min_height: int = Field(default=140, ge=100, le=2160)
    always_on_top: bool = False
    #: 点击关闭按钮时隐藏到系统托盘而不是退出（没有可用托盘时自动改为退出）
    close_to_tray: bool = True
    #: 角色移动窗口、调整窗口大小时的动画时长（毫秒）。0 表示直接跳到目标位置。
    animation_ms: int = Field(default=400, ge=0, le=3000)
    #: 启动时把上次最后多少条聊天记录放回窗口（从长期记忆里取；0 表示不放，窗口从空白开始）
    history_on_start: int = Field(default=100, ge=0, le=1000)
    #: 退出时记下窗口的位置、大小和她的字号，下次启动时照着恢复（data/window_layout.json）
    remember_layout: bool = True

    @model_validator(mode="after")
    def _size_not_below_minimum(self) -> "WindowSection":
        if self.width < self.min_width or self.height < self.min_height:
            raise ValueError("width / height 不能小于 min_width / min_height")
        return self


class AppearanceSection(_Section):
    background: HexColor = "#101411"
    text_color: HexColor = "#b8e6bd"
    user_text_color: HexColor = "#7f9488"
    notice_color: HexColor = "#5d6b63"
    title_bar_color: HexColor = "#1b211d"
    title_bar_text_color: HexColor = "#d5dfd8"
    font_families: tuple[str, ...] = Field(
        default=("Cascadia Mono", "Consolas", "Microsoft YaHei UI"), min_length=1
    )
    font_size: int = Field(default=11, ge=6, le=72)
    cursor_blink_ms: int = Field(default=530, ge=100, le=5000)
    history_max_lines: int = Field(default=5000, ge=100, le=1_000_000)
    #: 新的一段文字距离上一段超过这么多秒时，中间空一行。0 表示从不空行。
    blank_line_after_seconds: float = Field(default=60.0, ge=0.0, le=86400.0)


class TypingSection(_Section):
    #: 逐字输出的默认速度（每秒字符数）
    chars_per_second: float = Field(default=12.0, ge=1.0, le=2000.0)


class LoggingSection(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    directory: str = "data/logs"
    filename: str = "ati.log"
    max_bytes: int = Field(default=1_048_576, ge=1024)
    backup_count: int = Field(default=5, ge=0, le=100)
    console: bool = True


class PathsSection(_Section):
    data_dir: str = "data"
    characters_dir: str = "characters"
    prompts_dir: str = "prompts"


class AgentSection(_Section):
    """角色核心：给模型看多少对话、失败后重试几次、调用频率上限。"""

    #: 每次最多把最近多少轮对话的原文交给模型。1.12.5 起：原文攒到这么多轮时，最早的一半压进摘要，
    #: 所以平时给的是一半到这么多轮之间（见 core/history_summary.py）。
    max_history_turns: int = Field(default=20, ge=2, le=200)
    #: 交给模型的近期对话总长度上限（字符）。超过时从最早的开始省略。
    max_history_chars: int = Field(default=24_000, ge=1_000, le=400_000)
    #: 挪出去的老对话压成摘要（用「记忆」的模型，每压一批调用一次）。关掉就像以前一样直接不给
    summarize_history: bool = True
    #: 摘要最多多少字
    max_summary_chars: int = Field(default=1500, ge=200, le=6000)
    #: 一次事件中，模型调用失败或输出无效时最多再试几次。硬性上限 5，不允许无限重试。
    max_retries: int = Field(default=2, ge=0, le=5)
    #: 网络类失败后等多久再试（秒）。每多试一次，等待时间翻倍。
    retry_backoff_seconds: float = Field(default=1.5, ge=0.0, le=60.0)
    #: 模型一次决定里最多可以有多少个动作
    max_actions_per_decision: int = Field(default=20, ge=1, le=100)
    #: 每分钟最多调用模型多少次（包括重试）
    max_model_calls_per_minute: int = Field(default=20, ge=1, le=600)
    #: 收到用户消息后先等这么久（秒）再开始想：这期间又发来的消息、用户还在输入框里打字，都会让她接着等，
    #: 最后把连着发的几条合在一起看、一起回。0 表示收到就马上回。
    reply_delay_seconds: float = Field(default=3.0, ge=0.0, le=60.0)
    #: 从第一条消息算起最多等这么久（秒）：用户一直在打字也不再等下去
    max_reply_delay_seconds: float = Field(default=60.0, ge=0.0, le=600.0)


#: 自主唤醒间隔的硬性范围（秒）。用户设置也不能超出。
MIN_WAKE_SECONDS_FLOOR = 10
MAX_WAKE_SECONDS_CEILING = 24 * 3600
#: 每日自主调用次数的硬性上限
DAILY_BUDGET_CEILING = 5000


class AutonomySection(_Section):
    """自主活动：没有用户消息时，什么时候让角色醒来，以及一天最多醒来几次。

    这些值是默认设置。用户在「设置」窗口「自主活动」一页里保存的设置叠加在它上面（存在 data/autonomy.json）。
    """

    #: 是否开启自主活动。关闭时角色只回应用户的消息。
    enabled: bool = True
    #: 程序启动时是否让角色醒来一次（计入每日次数）
    wake_on_start: bool = True
    #: 在定时唤醒中鼓励用字号、字色和窗口大小表达，不改变唤醒时间或权限。
    prefer_window_expression: bool = True
    #: 两次自主唤醒之间最短隔多少秒。角色建议得更短时按这个算。
    min_wake_seconds: int = Field(default=60, ge=MIN_WAKE_SECONDS_FLOOR, le=MAX_WAKE_SECONDS_CEILING)
    #: 最长隔多少秒。角色建议得更长时按这个算。
    max_wake_seconds: int = Field(default=3600, ge=MIN_WAKE_SECONDS_FLOOR, le=MAX_WAKE_SECONDS_CEILING)
    #: 角色没有建议时隔多少秒
    default_wake_seconds: int = Field(default=300, ge=MIN_WAKE_SECONDS_FLOOR, le=MAX_WAKE_SECONDS_CEILING)
    #: 每天最多自主调用模型多少次（回应用户消息的调用不算在内）。0 表示不限制。
    daily_call_budget: int = Field(default=150, ge=0, le=DAILY_BUDGET_CEILING)
    #: 用户调整窗口之后等几秒再告诉角色（这期间的多次调整合并成一次）
    window_event_delay_seconds: float = Field(default=3.0, ge=0.0, le=60.0)

    @model_validator(mode="after")
    def _intervals_in_order(self) -> "AutonomySection":
        if not self.min_wake_seconds <= self.default_wake_seconds <= self.max_wake_seconds:
            raise ValueError("必须满足 min_wake_seconds ≤ default_wake_seconds ≤ max_wake_seconds")
        return self


class MemorySection(_Section):
    """长期记忆（data/memory.sqlite3）。"""

    #: 是否使用长期记忆：保存经历、整理记忆、把相关记忆告诉角色。关闭时程序和 Phase 4 一样，重启后什么都不记得。
    enabled: bool = True
    #: 是否在空闲时自动整理记忆（单独调用模型）。关闭后仍然保存原始记录，角色也可以用 remember 主动记住。
    consolidate: bool = True
    #: 攒够多少个新事件之后整理一次记忆
    extract_after_events: int = Field(default=8, ge=1, le=500)
    #: 攒够多少个新动作之后总结一次经验
    reflect_after_actions: int = Field(default=15, ge=1, le=1000)
    #: 一次最多整理多少个事件（太多会让请求很长）
    max_events_per_run: int = Field(default=40, ge=1, le=500)
    #: 角色空闲多少秒之后才开始整理（不和对话抢模型）
    idle_delay_seconds: float = Field(default=30.0, ge=0.0, le=3600.0)
    #: 每天最多为整理记忆调用模型多少次
    max_calls_per_day: int = Field(default=24, ge=0, le=1000)
    #: 程序启动时自动备份一次记忆数据库（最多保留最近 10 份自动备份）
    backup_on_start: bool = True
    #: 记忆里怎么称呼用户（她记下的话里，用户写成这个）
    user_name: str = Field(default="用户", min_length=1, max_length=20)
    #: 记忆里她怎么称呼自己
    self_name: str = Field(default="我", min_length=1, max_length=20)
    #: 按意思想起来（向量检索）。要在「模型配置」里给「记忆库向量」选了模型才有用；关掉或没选时只按字面找
    semantic_search: bool = True
    #: 向量的维数。0 表示用模型自己的默认值。只有部分服务支持（例如智谱 embedding-3 可以是 256/512/1024/2048）。
    #: 改了之后所有向量要重新算（程序会在后台自己算）
    embedding_dimensions: int = Field(default=0, ge=0, le=8192)
    #: 每天最多向向量模型发多少次请求（算一批记忆是一次，最多 16 条；每次想起来算话题也是一次）
    max_embedding_requests_per_day: int = Field(default=2000, ge=0, le=100_000)
    #: 想起一条记忆时的打分：意思相近、字面相同、重要程度、可信度、新近，各占多少
    recall_weight_semantic: float = Field(default=0.45, ge=0.0, le=1.0)
    recall_weight_literal: float = Field(default=0.2, ge=0.0, le=1.0)
    recall_weight_importance: float = Field(default=0.15, ge=0.0, le=1.0)
    recall_weight_confidence: float = Field(default=0.1, ge=0.0, le=1.0)
    recall_weight_recency: float = Field(default=0.1, ge=0.0, le=1.0)
    #: 记忆强度（常想起、常提起的强，很久没碰的弱）和情绪强度各占多少
    recall_weight_strength: float = Field(default=0.1, ge=0.0, le=1.0)
    recall_weight_emotion: float = Field(default=0.05, ge=0.0, le=1.0)
    #: 记忆强度低于这个就变模糊：想起来只有大意，原文还在（「设置」→「记忆」里看得到）。0 表示永远不模糊
    blur_below: float = Field(default=0.3, ge=0.0, le=0.95)
    #: 每天睡一觉：写日记、周记、章节，整理记忆之间的连线，更新记忆强度（要开着 consolidate）
    sleep: bool = True
    #: 过了几点算新的一天、可以睡了（0–23，默认夜里 3 点）。那时程序没开着，就在下次启动以后
    sleep_hour: int = Field(default=3, ge=0, le=23)
    #: 用户多少小时没说话，就提前睡（离上一次睡至少隔 12 小时）。0 表示只按钟点
    sleep_after_quiet_hours: float = Field(default=4.0, ge=0.0, le=72.0)
    #: 意思相近的程度（余弦相似度）低于这个就当作不相关，高于上限当作完全相关
    semantic_floor: float = Field(default=0.5, ge=-1.0, le=1.0)
    semantic_ceiling: float = Field(default=0.8, ge=-1.0, le=1.0)
    #: 想起来之前，最多等话题的向量多少秒。超过就这一次只按字面找，不让她干等
    semantic_wait_seconds: float = Field(default=4.0, ge=0.0, le=30.0)

    @model_validator(mode="after")
    def _semantic_range_is_ordered(self) -> "MemorySection":
        if self.semantic_floor >= self.semantic_ceiling:
            raise ValueError("semantic_floor 必须小于 semantic_ceiling")
        return self

    def recall_weights(self):
        """想起来时的打分权重（ati.memory.retrieval.RecallWeights）。"""
        from ati.memory.retrieval import RecallWeights

        return RecallWeights(
            semantic=self.recall_weight_semantic,
            literal=self.recall_weight_literal,
            importance=self.recall_weight_importance,
            confidence=self.recall_weight_confidence,
            recency=self.recall_weight_recency,
            strength=self.recall_weight_strength,
            emotion=self.recall_weight_emotion,
            floor=self.semantic_floor,
            ceiling=self.semantic_ceiling,
        )


class CapabilitiesSection(_Section):
    """开放给角色的能力（在 config/permissions.toml 允许的范围内）。

    这里只是第一次运行时的初始等级。之后用户在「设置」窗口「能力」一页里的开放、收回
    保存在 data/capabilities.json，以那里为准。
    """

    #: L0 只能打字、L1 会记事和等待 …… L6 学习（上网和自主学习），L7 电脑（P17）。
    #: 默认 L5：学习和电脑要用户自己在「能力」页开放
    initial_level: Literal["L0", "L1", "L2", "L3", "L4", "L5", "L6", "L7"] = "L5"


class EnvironmentSection(_Section):
    """环境感知：电脑空闲时间（只知道多久没有键盘鼠标操作，不知道内容）。"""

    #: 是否检测「电脑前有人回来了」。关闭后不产生 user_returned 事件；get_idle_state 仍可以用
    idle_detection: bool = True
    #: 电脑多少秒没有键盘或鼠标操作，就算「电脑前没有人」
    away_after_seconds: int = Field(default=300, ge=30, le=86400)
    #: 每隔几秒看一次空闲时间
    poll_seconds: float = Field(default=5.0, ge=1.0, le=600.0)
    #: 两次「有人回来了」之间至少隔多少秒（避免频繁叫醒她）
    min_seconds_between_returns: int = Field(default=600, ge=0, le=86400)


class WebSection(_Section):
    """上网（只读，P12）：搜索服务、每天的次数、网站名单、隐私检查。

    这里是默认值。用户在「设置」→「上网」里保存的设置在 data/web.json，叠加在这里之上。
    她要真的能上网，还要 permissions.toml 允许 web_search / web_read，并且在「能力」页开放。
    """

    #: 用哪家搜索服务（deepseek / zhipu / bocha / tavily / brave / grok / searxng）。空字符串表示还没选，不能搜索
    search_service: str = ""
    #: 改写所选搜索服务的地址（SearXNG 必须填）；空字符串用默认地址
    search_base_url: str = ""
    #: 一次搜索最多要几条结果
    max_results: int = Field(default=5, ge=1, le=10)
    #: 每天最多搜几次、读几页（按本地日期，用完就等到第二天）
    max_searches_per_day: int = Field(default=20, ge=0, le=500)
    max_reads_per_day: int = Field(default=30, ge=0, le=500)
    #: 每次搜索之前先在窗口里问用户同不同意
    confirm_before_search: bool = False
    #: 她能不能搜 X（推特）上的帖子（用 Grok，要 xAI 的密钥；和上面选哪家搜索服务无关）。按取回的帖子条数收费，所以默认关
    search_x_posts: bool = False
    #: 每天最多搜几次 X（也算进上面每天的搜索次数）
    max_x_searches_per_day: int = Field(default=5, ge=0, le=100)
    #: 「Grok 搜索」和搜 X 用哪个 Grok 模型
    grok_model: str = Field(default="grok-4.7", min_length=1, max_length=100)
    #: 打开网页、调用搜索服务时最多等几秒
    timeout_seconds: float = Field(default=20.0, ge=5.0, le=120.0)
    #: 一个网页最多读多少 KB（超过只用前面的部分）
    max_page_kb: int = Field(default=2000, ge=100, le=10000)
    #: 交给「网页摘录」那一步的正文最多多少字
    max_page_chars: int = Field(default=12000, ge=1000, le=60000)
    #: 摘录（她最后看到的内容）最多多少字
    max_digest_chars: int = Field(default=1500, ge=300, le=4000)
    #: 只允许去这些网站（为空表示不限）；永远不去这些网站。写域名，包括子域名
    allow_sites: list[str] = Field(default_factory=list, max_length=500)
    deny_sites: list[str] = Field(default_factory=list, max_length=500)
    #: 不能出现在搜索词和网址里的个人信息（名字、地址、单位……）
    private_words: list[str] = Field(default_factory=list, max_length=500)
    #: 使用系统代理设置
    use_system_proxy: bool = True


class LearningSection(_Section):
    """自主学习（P13）：她自己挑想了解的事，去查、记读书笔记、形成看法。

    这里是默认值。用户在「设置」→「她在学什么」里保存的设置在 data/learning.json，叠加在这里之上。
    她要真的能学，还要 permissions.toml 允许 start_learning 等动作，并且在「能力」页开放 L6「学习」（和上网同一级）。
    学习时的搜索和读网页也算进「上网」的每天次数。
    """

    #: 暂停学习：她不能开始新的学习（想了解的事照样可以记下）
    paused: bool = False
    #: 每天最多学几次（按本地日期）
    max_sessions_per_day: int = Field(default=10, ge=0, le=100)
    #: 学一次最多调用几次模型（想搜什么、挑哪几个、每个网页的摘录、写笔记都算）
    max_calls_per_session: int = Field(default=8, ge=4, le=20)
    #: 学一次最多搜几次、读几个网页
    max_searches_per_session: int = Field(default=2, ge=1, le=5)
    max_reads_per_session: int = Field(default=3, ge=1, le=6)
    #: 睡觉写日记时顺便想想有什么想了解的（每晚最多几条，0 表示不想）
    goals_per_night: int = Field(default=3, ge=0, le=5)
    #: 想了解的事最多留多少条还没学的（再多就不加新的）
    max_open_goals: int = Field(default=30, ge=5, le=200)
    #: 网上学来的东西，可信度最高多少（用户亲口说的默认 0.8 以上）
    max_learned_confidence: float = Field(default=0.6, ge=0.1, le=0.9)


class ComputerSection(_Section):
    """操控电脑（P17）：工作区、看文件、锁屏、闹钟、打开网页。

    这里是默认值。用户在「设置」→「电脑」里保存的设置在 data/computer.json，叠加在这里之上。
    每一样还要 permissions.toml 允许、并且在「能力」页开放（L7「电脑」，可以逐项开放）才能用。
    """

    #: 她能看的文件夹。空字符串表示用默认的工作区（数据文件夹 workspace/<人设>，她收到的东西也在里面）
    workspace: str = Field(default="", max_length=1000)
    #: 每天最多读几个文件（每读一次要调用一次摘录或看图的模型）
    max_reads_per_day: int = Field(default=40, ge=0, le=500)
    #: 文字文件一段多少字（太长的分段读，一次读一段）
    part_chars: int = Field(default=8000, ge=1000, le=40000)
    #: 摘录（她看到的内容）最多多少字
    max_digest_chars: int = Field(default=2000, ge=300, le=6000)
    #: 能读的文件最大多少 MB（视频不算，视频只抽几帧）
    max_file_mb: int = Field(default=50, ge=1, le=1000)
    #: 看视频时抽几帧
    video_frames: int = Field(default=4, ge=1, le=8)
    #: ffmpeg 的位置（空字符串：先找程序下载的那份，再找系统里装的）
    ffmpeg_path: str = Field(default="", max_length=1000)
    #: 打开网页之前先问用户
    confirm_open_url: bool = True
    #: 每天最多打开几个网页、锁几次屏、设几个闹钟
    max_open_urls_per_day: int = Field(default=10, ge=0, le=100)
    max_locks_per_day: int = Field(default=3, ge=0, le=20)
    max_alarms_per_day: int = Field(default=10, ge=0, le=100)
    #: 闹钟最远设到几天以后
    max_alarm_days: int = Field(default=30, ge=1, le=365)
    #: 闹钟响的时候放声音
    alarm_sound: bool = True


class PlainTalkSection(_Section):
    """去 AI 腔（1.13.0，见 core/plain_talk.py）。按模型开关：models 里没写的模型，国产模型默认开、其他默认关。

    用户在「模型配置」页保存的在 data/plain_talk.json，叠加在这里之上。"""

    #: 「服务/模型」→ 开不开。没写的按 is_domestic 定
    models: dict[str, bool] = Field(default_factory=dict)
    #: 毛病的分数到多少就让她重说一次（冒号 1 分、破折号 1.5 分、「不是…是…」2 分……）
    threshold: float = Field(default=3.0, ge=0.5, le=50.0)
    #: 超过门槛时让她重说一次（多一次调用）。关掉就只靠提示词
    redo: bool = True
    #: 显示之前把破折号换成逗号（只改标点）
    fix_punctuation: bool = False
    #: 除了程序本来就查的，还要查的说法（用户自己加的口头禅，2026-12-18）。说到一个算 3 分
    words: list[str] = Field(default_factory=list)


class MotionSection(_Section):
    """运动感知（P18，1.14.0，见 body/sensation.py 和 body/terminal/touch.py）。

    用户在「设置」→「运动感知」里保存的在 data/motion.json，叠加在这里之上。"""

    #: 总开关：关掉就不算体感、不告诉她身上的感觉、按住也不叫醒她（原来的挪、晃、缩放、连点照旧）
    enabled: bool = True
    #: 甩出去会滑：快速拖动后松手，窗口顺着往前滑一段、减速停下
    glide: bool = True
    #: 拖着有分量：拖动时窗口稍微落后于鼠标（Windows）
    heavy_drag: bool = True
    #: 按住的地方发光
    glow: bool = True
    #: 拖到一半就叫醒她一次（多花调用）
    wake_mid_drag: bool = False
    #: 按住多久（秒）、松开时告诉她「被按住了」
    long_press_seconds: float = Field(default=1.5, ge=0.5, le=30.0)
    #: 拖了多久（秒）算「拖到一半」
    mid_drag_seconds: float = Field(default=3.0, ge=1.0, le=60.0)
    #: 被按的地方压感减半要几秒
    pressure_half_life: float = Field(default=20.0, ge=2.0, le=600.0)
    #: 被晃的晕减半要几秒
    dizzy_half_life: float = Field(default=40.0, ge=2.0, le=600.0)
    #: 甩出去最多滑多远（像素）
    glide_max_px: int = Field(default=400, ge=0, le=2000)
    #: 拖着的分量：0 跟手，越大越沉（最多 0.8）
    drag_weight: float = Field(default=0.35, ge=0.0, le=0.8)


class RestSection(_Section):
    """她自己去睡觉（1.15.0，见 emotion/slumber.py）。什么时候睡、睡多久由她自己说，这里只是范围和叫醒的难易。"""

    #: 她说要睡的时间，最短几分钟、最长几小时（超出的改到这个范围里）
    min_minutes: float = Field(default=10.0, ge=1.0, le=120.0)
    max_hours: float = Field(default=10.0, ge=0.5, le=24.0)
    #: 睡着时，用户晃窗口、连着点、按住、拖着走，几分钟之内要来几次才醒：
    #: 刚睡下或快睡够（睡得浅）、平时、困意还很重（睡得沉）
    disturbances_light: int = Field(default=2, ge=1, le=20)
    disturbances: int = Field(default=3, ge=1, le=20)
    disturbances_deep: int = Field(default=4, ge=1, le=20)
    #: 上面说的「几分钟之内」是多少秒
    disturb_window_seconds: float = Field(default=180.0, ge=10.0, le=3600.0)
    #: 她在话里说去睡了、却没有用 go_to_sleep 时，程序把这件事告诉她、让她重新输出一次（1.19.1）。
    #: 这种时候会多调用一次模型；关掉就和以前一样，什么都不多做
    remind_when_only_said: bool = True


class MusicSection(_Section):
    """陪听歌（P22，1.20.0，见 ati/music）。用户在「设置」→「陪听歌」里保存的在 data/music.json，叠加在这里之上。

    打开以后程序会从 Windows 的「媒体控制」读网易云音乐、QQ音乐、Spotify 在放的歌名和歌手（别的软件不读），
    她跟着晃的时候读系统音量表的起伏（只是「现在有多响」，不录声音）。都不存盘、不进日志。"""

    #: 总开关（默认关：打开时设置页会说明读什么）
    enabled: bool = False
    #: 换歌时叫醒她一次，告诉她在放什么（每次是一次调用）。关掉就等她下次醒来时在「在放的歌」里看到
    wake_on_change: bool = True
    #: 一首歌放了多少秒才告诉她（来回切歌时不每一首都叫她）
    settle_seconds: float = Field(default=12.0, ge=0.0, le=120.0)
    #: 她晃的幅度最多多少像素（她自己定幅度，超过的按这个）
    max_sway_px: int = Field(default=24, ge=4, le=60)
    #: 她跟着晃的时候，暂停了多少秒算「歌停了」、她就停下来
    stop_after_pause_seconds: float = Field(default=4.0, ge=0.0, le=60.0)
    #: 让她真的听（1.22.0，默认关）：录那三家播放器程序自己放出的声音（别的程序的声音录不到），
    #: 只在内存里留最近几十秒，用来对拍子；选了「听歌」模型时还会把一小段交给它听
    hear: bool = False
    #: 每次听多少秒
    listen_seconds: float = Field(default=15.0, ge=5.0, le=30.0)
    #: 一首歌听几段（开头一段，以后大约每隔一分多钟一段）；0 是只用声音对拍子、不交给模型听
    listens_per_song: int = Field(default=2, ge=0, le=4)
    #: 一天最多听多少段（每段是「听歌」模型的一次调用）
    max_listens_per_day: int = Field(default=80, ge=0, le=1000)
    #: 查歌词和热评（1.23.0，默认关）：她用 look_up_song 时，把在放的歌名、歌手发给网易云的网站，查这一首的歌词和热评（不登录）
    look_up: bool = False
    #: 一天最多查几次
    max_lookups_per_day: int = Field(default=30, ge=0, le=500)
    #: 替用户切歌、暂停（1.24.0，默认关）：只在用户叫她的那一轮，按网易云自己的全局快捷键
    control: bool = False
    #: 网易云「设置」→「快捷键」里的全局快捷键（用户改过就跟着改）
    netease_next_key: str = "Ctrl+Alt+Right"
    netease_previous_key: str = "Ctrl+Alt+Left"
    netease_play_pause_key: str = "Ctrl+Alt+P"
    #: 用户说一次话，她最多按几下（「连切三首」够用）
    max_controls_per_message: int = Field(default=3, ge=1, le=10)

    @field_validator("netease_next_key", "netease_previous_key", "netease_play_pause_key")
    @classmethod
    def _combo(cls, value: str) -> str:
        from ati.music.control import parse_combo

        return parse_combo(value).text


class ScreenSection(_Section):
    """屏幕分享（P23，1.25.0，见 ati/screen）。用户在「设置」→「屏幕分享」里保存的在 data/screen.json，叠加在这里之上。

    只有用户能打开（托盘菜单或设置页里「给她看屏幕」→ 圈一块区域 / 选一个窗口），她自己不能开。
    开着时每隔一段截一张用户选的那一块，缩小后交给「看图」模型描述，她看到的只是描述。截图只在内存里，用完就丢。"""

    #: 多久看一眼（秒，可以带小数）。1.31.0 起 0.1–60（用户定的「0-60秒自己输入」），以前是 20–1800
    interval_seconds: float = Field(default=60.0, ge=0.1, le=60.0)
    #: 画面和上一眼几乎一样时跳过（不花钱）
    skip_unchanged: bool = True
    #: 每天最多看几眼（每一眼是「看图」模型的一次调用）
    max_looks_per_day: int = Field(default=200, ge=1, le=2000)
    #: 一次最长看多少分钟，到了自己停
    max_minutes: float = Field(default=60.0, ge=1.0, le=720.0)

    @field_validator("interval_seconds", mode="before")
    @classmethod
    def _old_long_intervals(cls, value):
        """1.31.0 以前能存到 1800 秒：超过 60 的按 60，别让整份设置作废。"""
        return 60.0 if isinstance(value, int | float) and value > 60 else value


class InterfaceSection(_Section):
    """「设置」、菜单这些窗口的颜色（1.16.1，见 dev/theme.py）。附加包自己的窗口也跟着。

    她自己的窗口不归这里管（那是 [appearance]）。用户在「设置」窗口最下面选的在 data/interface.json。"""

    #: dark：深色（原来的）；light：亮色（白底橙色）
    theme: Literal["dark", "light"] = "dark"


class AppConfig(_Section):
    """config/app.toml"""

    app: AppSection = AppSection()
    window: WindowSection = WindowSection()
    appearance: AppearanceSection = AppearanceSection()
    typing: TypingSection = TypingSection()
    agent: AgentSection = AgentSection()
    autonomy: AutonomySection = AutonomySection()
    memory: MemorySection = MemorySection()
    growth: GrowthSection = GrowthSection()
    capabilities: CapabilitiesSection = CapabilitiesSection()
    environment: EnvironmentSection = EnvironmentSection()
    web: WebSection = WebSection()
    learning: LearningSection = LearningSection()
    computer: ComputerSection = ComputerSection()
    plain_talk: PlainTalkSection = PlainTalkSection()
    motion: MotionSection = MotionSection()
    rest: RestSection = RestSection()
    music: MusicSection = MusicSection()
    screen: ScreenSection = ScreenSection()
    interface: InterfaceSection = InterfaceSection()
    logging: LoggingSection = LoggingSection()
    paths: PathsSection = PathsSection()


@dataclass(frozen=True)
class ModelRole:
    """程序里一项需要模型的用途。每一项可以单独选择服务和模型。"""

    key: str
    label: str
    #: chat = 对话模型；embedding = 向量模型
    kind: Literal["chat", "embedding"]
    #: 程序现在是否真的会用到它。False 表示只是先把选择保存下来，对应的功能还没有开发。
    in_use: bool
    note: str


MODEL_ROLES: tuple[ModelRole, ...] = (
    ModelRole("chat", "对话与行动", "chat", True, "角色说话和控制窗口时使用的模型。"),
    ModelRole(
        "memory", "记忆提取", "chat", True, "空闲时把最近的经历整理成长期记忆。不选就用对话的模型。"
    ),
    ModelRole(
        "reflection", "经验反思", "chat", True, "总结动作经验；整理和独立审查自我认识。不选就用对话的模型。"
    ),
    ModelRole(
        "embedding",
        "记忆库向量",
        "embedding",
        True,
        "让她按意思想起以前的事：长期记忆和资料库的每一条都用它算一次，每次想起来再算一次话题。"
        "不选就只按字面找。换了模型，以前算的要在后台重新算一遍。",
    ),
    ModelRole(
        "web", "网页和文件摘录", "chat", True,
        "她读网页、读工作区里的文字文件（PDF、Word、PPT、电子书、纯文本）时，先由它在没有任何动作可用的情况下"
        "按她的目的摘录内容，她只看到摘录。不选就用对话的模型。",
    ),
    ModelRole(
        "learning", "自主学习", "chat", True,
        "她自己学东西时：想好搜什么、挑读哪几个网页、写读书笔记和看法。不选就用对话的模型。",
    ),
    ModelRole(
        "vision", "看图", "chat", True,
        "她看工作区里的图片和视频（抽几帧）时，由它在没有任何动作可用的情况下描述画面，她只看到描述。"
        "要选一个能看图的模型；不选就看不了图片和视频（对话的模型不一定能看图）。",
    ),
    ModelRole(
        "listening", "听歌", "chat", True,
        "陪听歌里「让她真的听」开着时，由它在没有任何动作可用的情况下听播放器的一小段声音、写下听到了什么，"
        "她看到的是它写的。要选一个能听声音的模型（比如 Gemini）；不选就只用声音对拍子，不听内容。",
    ),
)
MODEL_ROLE_KEYS = tuple(role.key for role in MODEL_ROLES)
#: 可以提供向量模型的后端类型（Claude 的接口没有向量模型；mock 不是模型）
EMBEDDING_PROVIDER_TYPES = ("api", "ollama")


def model_role(key: str) -> ModelRole:
    for role in MODEL_ROLES:
        if role.key == key:
            return role
    raise KeyError(key)


class ProviderConfig(BaseModel):
    """一个模型后端的配置。type、model、label、models 之外的键由各 Provider 自行解释。"""

    model_config = ConfigDict(extra="allow", frozen=True)

    type: str = Field(min_length=1)
    model: str = ""
    #: 界面上显示的名字。不填就显示配置里的名称。
    label: str = ""
    #: 界面上「模型」下拉框里的备选名称。只是方便挑选，不限制能填什么。
    models: tuple[str, ...] = ()

    def options(self) -> dict[str, Any]:
        """type 和 model 之外的后端专属选项。"""
        return dict(self.model_extra or {})


class RoleChoice(_Section):
    """一项用途的选择：用哪个后端，用它的哪个模型（不填就用这个后端自己的 model）。"""

    provider: str = Field(min_length=1)
    model: str = Field(default="", max_length=200)


class ModelsConfig(_Section):
    """config/models.toml（加上用户在「模型配置」界面里保存的选择）"""

    active: str = "mock"
    providers: dict[str, ProviderConfig] = Field(
        default_factory=lambda: {"mock": ProviderConfig(type="mock", model="mock-echo")}
    )
    #: 各项用途分别使用哪个后端、哪个模型。没有写 chat 时，对话使用 active 指定的后端。
    roles: dict[str, RoleChoice] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _active_must_exist(self) -> "ModelsConfig":
        known = ", ".join(sorted(self.providers)) or "（无）"
        if self.active not in self.providers:
            raise ValueError(f"active = {self.active!r} 不在 providers 中，已配置的有：{known}")
        for key, choice in self.roles.items():
            if key not in MODEL_ROLE_KEYS:
                raise ValueError(f"roles 里有程序不认识的用途 {key!r}，可以使用的有：{', '.join(MODEL_ROLE_KEYS)}")
            if choice.provider not in self.providers:
                raise ValueError(f"roles.{key} 选择的后端 {choice.provider!r} 不在 providers 中，已配置的有：{known}")
            if model_role(key).kind == "embedding":
                kind = self.providers[choice.provider].type
                if kind not in EMBEDDING_PROVIDER_TYPES:
                    raise ValueError(f"roles.{key}：{kind} 类型的后端不能提供向量模型")
        return self

    @property
    def active_provider(self) -> ProviderConfig:
        return self.providers[self.active]

    @property
    def chat_provider(self) -> str:
        """对话使用的后端名称。"""
        choice = self.roles.get("chat")
        return choice.provider if choice is not None else self.active

    def role_provider(self, role: str) -> str | None:
        """某项用途选择的后端名称。没有选择时返回 None（对话除外：它总有一个）。"""
        if role == "chat":
            return self.chat_provider
        choice = self.roles.get(role)
        return choice.provider if choice is not None else None

    def resolved(self, name: str, role: str = "chat") -> ProviderConfig:
        """名为 name 的后端在某项用途下实际使用的配置：这项用途单独选了模型时，用选的那个。"""
        config = self.providers[name]
        choice = self.roles.get(role)
        if choice is not None and choice.provider == name and choice.model:
            return config.model_copy(update={"model": choice.model})
        return config

    def role_model(self, role: str) -> str:
        """某项用途实际使用的模型名称。没有选择后端时返回空字符串。"""
        name = self.role_provider(role)
        if name is None:
            return ""
        if model_role(role).kind == "embedding":
            choice = self.roles.get(role)
            return choice.model if choice is not None else ""
        return self.resolved(name, role).model


class LimitsSection(_Section):
    """动作的数值限制。这里的上下界是硬性边界，配置文件也不能突破。"""

    #: 窗口内容区域的最大尺寸（像素）。实际还会受屏幕可用区域限制。
    #: 1.12.4 起默认不另外限制（只受屏幕限制）：以前默认 1600×1200，宽屏上她放大窗口时右边空出一条。
    max_window_width: int = Field(default=7680, ge=240, le=7680)
    max_window_height: int = Field(default=4320, ge=140, le=4320)
    #: 角色文字字号的范围（pt）
    min_font_size: int = Field(default=8, ge=6, le=96)
    max_font_size: int = Field(default=72, ge=6, le=96)
    #: 窗口最低不透明度。硬性下限 0.1，防止窗口完全不可见。
    min_opacity: float = Field(default=0.3, ge=0.1, le=1.0)
    #: 单次 wait 的最长秒数
    max_wait_seconds: float = Field(default=600.0, gt=0, le=3600.0)
    #: 单段文字的最大字符数
    max_text_length: int = Field(default=10_000, ge=1, le=20_000)
    #: 角色在 type_text 里自己指定速度时，最快每秒多少个字。超过时按这个速度。
    #: 不影响 app.toml 里的默认打字速度。
    max_typing_speed: float = Field(default=20.0, ge=1.0, le=2000.0)
    #: 每分钟最多执行的动作数
    max_actions_per_minute: int = Field(default=120, ge=1, le=6000)
    #: 最多允许排队等待执行的动作数
    max_queue_length: int = Field(default=100, ge=1, le=1000)
    #: 用户亲手关掉窗口后，是否允许角色自己重新显示窗口
    allow_reappear_after_user_close: bool = False
    #: 一组选项最多几项、每项最多几个字
    max_choice_options: int = Field(default=6, ge=1, le=12)
    max_choice_length: int = Field(default=20, ge=1, le=40)
    #: 她画的小图最多几格宽、几格高
    max_picture_size: int = Field(default=64, ge=4, le=64)
    #: 她突然用很大的字喊一句（shout）时，字最大多少 pt
    max_shout_font_size: int = Field(default=160, ge=24, le=400)
    #: 她弹出来挡屏幕（pop_out）：每小时最多几次（0 = 不让她这样做），一次最多挡几秒
    max_pop_outs_per_hour: int = Field(default=3, ge=0, le=30)
    max_pop_out_seconds: float = Field(default=30.0, ge=3.0, le=120.0)
    #: 她不填秒数、一直挡着（等她自己 pop_back）时，最长多少分钟后程序替她放回去（1.12.7）
    max_pop_out_minutes: float = Field(default=30.0, ge=1.0, le=240.0)
    #: 她自己改窗口置顶（pin_window）：每小时最多改几次（0 = 不让她改）
    max_pins_per_hour: int = Field(default=6, ge=0, le=30)
    #: 用户亲手改了置顶之后，过多少秒她就可以改回去（和用户倔一下，1.12.6）
    pin_retry_after_user_seconds: int = Field(default=60, ge=0, le=3600)
    #: 她改的被用户连着改回去这么多次之后，pin_wait_after_user_minutes 分钟里不能再改回去（0 分钟 = 不用等）
    pin_times_before_wait: int = Field(default=3, ge=1, le=10)
    pin_wait_after_user_minutes: int = Field(default=30, ge=0, le=1440)
    #: 她自己藏起来的窗口（hide_window）被用户连着重新打开这么多次之后，
    #: hide_wait_after_user_minutes 分钟里不能再藏（1.15.0；0 分钟 = 不用等）
    hide_times_before_wait: int = Field(default=3, ge=1, le=10)
    hide_wait_after_user_minutes: int = Field(default=30, ge=0, le=1440)

    @model_validator(mode="after")
    def _font_range_is_ordered(self) -> "LimitsSection":
        if self.min_font_size > self.max_font_size:
            raise ValueError("min_font_size 不能大于 max_font_size")
        return self


class PermissionsConfig(_Section):
    """config/permissions.toml

    没有列出的动作一律视为禁止，所以默认值（空表）代表「什么都不允许」。
    """

    #: 只接受明确的 true / false：写成 1、"yes" 之类一律报错，避免误开权限
    actions: dict[str, StrictBool] = Field(default_factory=dict)
    limits: LimitsSection = LimitsSection()


@dataclass(frozen=True)
class Settings:
    """已加载并校验的全部配置。"""

    root: Path
    app: AppConfig
    #: 实际生效的模型配置：models.toml 加上用户在「模型配置」界面里保存的选择
    models: ModelsConfig
    #: 默认值代表「不允许任何动作」
    permissions: PermissionsConfig = PermissionsConfig()
    #: 只来自 models.toml 的模型配置（不含用户在界面里的选择）。None 表示和 models 相同。
    base_models: ModelsConfig | None = None
    #: app.toml 里主程序不认识的段（例如 [remote]）：留给附加包自己读、自己检查（见 ati/addons.py）
    extra_sections: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def resolve(self, relative: str) -> Path:
        """把配置中的相对路径解析为绝对路径（相对于项目根目录）。"""
        path = Path(relative)
        return path if path.is_absolute() else self.root / path

    @property
    def data_dir(self) -> Path:
        return self.resolve(self.app.paths.data_dir)

    @property
    def log_dir(self) -> Path:
        return self.resolve(self.app.logging.directory)

    @property
    def characters_dir(self) -> Path:
        return self.resolve(self.app.paths.characters_dir)

    @property
    def prompts_dir(self) -> Path:
        return self.resolve(self.app.paths.prompts_dir)


def find_project_root() -> Path:
    """定位项目根目录（包含 config/app.toml 的目录）。

    顺序：环境变量 ATI_HOME → 从本文件向上查找 → 当前工作目录。
    """
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env).expanduser().resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "config" / APP_CONFIG).is_file():
            return parent
    return Path.cwd().resolve()


class SettingsManager:
    """读取 config/ 下的 TOML 配置。"""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).resolve() if root is not None else find_project_root()
        self.config_dir = self.root / "config"

    def load(self, *, user_choices: bool = True) -> Settings:
        """读取全部配置。user_choices=False 时不合并用户在「模型配置」界面里保存的选择。"""
        from ati.settings.model_choices import ModelChoiceStore, apply_choices

        # app.toml 里主程序不认识的段留给附加包（没装那个附加包时就是放着不用）。
        # 只放过整段的：顶层写错的单个设置照样报错
        app_data = self._read_toml(self.config_dir / APP_CONFIG)
        extra = {
            name: value for name, value in app_data.items()
            if name not in AppConfig.model_fields and isinstance(value, dict)
        }
        app = self._validate(
            self.config_dir / APP_CONFIG, {name: value for name, value in app_data.items() if name not in extra}, AppConfig
        )
        base_models = self._load_model(MODELS_CONFIG, ModelsConfig)
        permissions = self._load_model(PERMISSIONS_CONFIG, PermissionsConfig)
        settings = Settings(
            root=self.root, app=app, models=base_models, permissions=permissions, base_models=base_models,
            extra_sections=extra,
        )
        if not user_choices:
            return settings
        store = ModelChoiceStore(settings.data_dir)
        return replace(settings, models=apply_choices(base_models, store.read(), source=store.path))

    def _load_model[T: BaseModel](self, filename: str, model: type[T]) -> T:
        path = self.config_dir / filename
        return self._validate(path, self._read_toml(path), model)

    @staticmethod
    def _validate[T: BaseModel](path: Path, data: dict[str, Any], model: type[T]) -> T:
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or '（顶层）'}: {err['msg']}"
                for err in exc.errors()
            )
            raise ConfigError(f"配置文件内容不合法：{path} —— {details}") from exc

    @staticmethod
    def _read_toml(path: Path) -> dict[str, Any]:
        if not path.is_file():
            raise ConfigError(f"找不到配置文件：{path}")
        try:
            with path.open("rb") as fh:
                return tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"配置文件不是合法的 TOML：{path} —— {exc}") from exc
        except OSError as exc:
            raise ConfigError(f"无法读取配置文件：{path} —— {exc}") from exc
