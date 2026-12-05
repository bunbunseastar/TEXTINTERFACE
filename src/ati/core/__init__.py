"""角色核心：角色资料加载、上下文组装、模型输出协议、Agent、后台模型调用、事件总线和调度器。"""

from ati.core.activity_log import ActivityLog
from ati.core.agent import Agent
from ati.core.character import CharacterError, CharacterLoader, CharacterProfile
from ati.core.context import ContextBuilder
from ati.core.conversation import Conversation, Turn
from ati.core.events import Event, EventBus
from ati.core.model_runner import ModelRunner
from ati.core.protocol import ModelDecision, ModelOutputError, parse_model_output
from ati.core.scheduler import AutonomyStatus, Scheduler

__all__ = [
    "ActivityLog",
    "Agent",
    "AutonomyStatus",
    "CharacterError",
    "CharacterLoader",
    "CharacterProfile",
    "ContextBuilder",
    "Conversation",
    "Event",
    "EventBus",
    "ModelDecision",
    "ModelOutputError",
    "ModelRunner",
    "Scheduler",
    "Turn",
    "parse_model_output",
]
