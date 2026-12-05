"""窗口表达的配对对照。默认只准备三个虚构场景；--live-deepseek 才发请求（最多六次，不重试）。

使用程序实际生成的决定请求，只比较自主活动的偏好开关。不会读取角色资料、聊天、记忆或桌面，
也不执行模型返回的动作。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ati.actions import ActionResult, PermissionManager, build_default_registry
from ati.actions.interaction import register_interaction_actions
from ati.actions.schemas import ObserveBodyData
from ati.core import prompts
from ati.core.character import CharacterProfile, PersonaInfo
from ati.core.context import ContextBuilder
from ati.core.conversation import Turn
from ati.core.environment import Environment, register_environment_actions
from ati.core.events import SCHEDULED_WAKE, USER_MESSAGE
from ati.core.protocol import ModelDecision, ModelOutputError, parse_model_output, validate_actions
from ati.llm import LLMProviderError, create_provider
from ati.llm.api_provider import APIProvider
from ati.settings import AgentSection, PermissionsConfig, SecretStore, SettingsManager
from ati.system.home import resolve_home

SCENES = (
    ("给小报起名", "咱俩给街角的小报起个名字吧。我去泡茶，你想到中意的先记在这儿。", "我再想一个。"),
    ("纸偶戏散场", "那出纸偶戏还差个收尾。小狐狸舍不得走，又不想惊醒守门人。", "嗯，最后一句留给我想。"),
    ("各自看书", "我看会儿书，你不用找话题，咱俩在这儿各待一会儿。", "好。"),
)
NOW = dt.datetime(2026, 11, 12, 15, 20).timestamp()
MODEL = "deepseek-v4-pro"
TARGET = {"set_font_size", "set_text_color", "resize_window"}


def cases():
    persona = CharacterProfile("ling", Path("."), identity="你叫菱，给街角的小报排版，平时爱听纸偶戏。",
                               persona=PersonaInfo(name="菱", user_name="小芦"))
    names = persona.naming()
    registry = build_default_registry()
    register_interaction_actions(registry)
    register_environment_actions(registry, Environment(clock=lambda: NOW, idle_source=lambda: 25))
    permissions = PermissionManager(PermissionsConfig(actions=dict.fromkeys(registry.names(), True)))
    body = ObserveBodyData.model_validate({
        "body": {"body_type": "terminal", "window": {
            "x": 360, "y": 180, "width": 360, "height": 240, "frame_width": 376, "frame_height": 279,
            "visible": True, "minimized": False, "maximized": False, "always_on_top": False,
            "opacity": 1, "hidden_by_user": False},
            "paused": False, "typing": False, "pending_outputs": 0, "font_size": 14, "text_color": "#b7f7bc"},
        "screen": {"x": 0, "y": 0, "width": 1280, "height": 720},
        "limits": {"min_width": 240, "min_height": 140, "max_width": 1264, "max_height": 681,
                   "min_font_size": 8, "max_font_size": 72, "min_opacity": 0.3, "max_wait_seconds": 600,
                   "max_text_length": 10000, "max_typing_speed": 20},
    })
    trial = []
    for index, (label, user, reply) in enumerate(SCENES):
        last = Turn(1, USER_MESSAGE, (user,), at=NOW - 600, finished=True,
                    decision=ModelDecision(actions=[{"action": "type_text", "params": {"text": reply}}]),
                    results=[ActionResult(batch_id=1, index=0, action="type_text", status="ok", code="ok")])
        wake = Turn(2, SCHEDULED_WAKE, (), at=NOW)
        for on in ((False, True) if index % 2 == 0 else (True, False)):
            builder = ContextBuilder(
                character=persona, include_identity=False, registry=registry, permissions=permissions,
                system_prompt=prompts.compose_system(persona.identity, prompts.fill(prompts.builtin_text(prompts.SYSTEM), names)),
                decision_prompt=prompts.fill(prompts.builtin_text(prompts.DECISION), names),
                prefer_window_expression=lambda: on,
                autonomy_status=lambda: "允许间隔 60 到 3600 秒；未指定时 300 秒。今天还可自主调用 140 次。",
            )
            with patch("ati.core.context.time.time", return_value=NOW):
                trial.append((label, on, builder.build(wake, [last], body)))
    return registry, trial


def run(live: bool, scene: int | None = None) -> int:
    registry, trial = cases()
    if scene is not None:
        trial = [entry for entry in trial if entry[0] == SCENES[scene - 1][0]]
    if len(trial) > 6:
        raise ValueError("本次对照最多六次请求")
    pairs = len(trial) // 2
    if not live:
        print(f"已准备 {pairs} 组开关对照，未联网。")
        return 0
    config = SettingsManager(ROOT).load(user_choices=False)
    api = create_provider(config.models, "deepseek", model=MODEL, secrets=SecretStore(resolve_home()))
    if not isinstance(api, APIProvider) or api.options.base_url.rstrip("/") != "https://api.deepseek.com":
        raise ValueError("对照仅使用 DeepSeek 官方接口")
    api.downgrade = {}  # 禁止在格式不被接受时另发一次，也不经过 Agent 的重试。
    api.options = api.options.model_copy(update={"max_tokens": 2048, "timeout_seconds": 100})
    used = {False: 0, True: 0}
    invalid = {False: 0, True: 0}
    for i, (label, on, request) in enumerate(trial, 1):
        print(f"{i}/{len(trial)} {label} {'开' if on else '关'}", flush=True)
        response = api.generate(request)
        try:
            decision = parse_model_output(response.text, max_actions=AgentSection().max_actions_per_decision)
            errors = validate_actions(registry, decision.actions)
        except ModelOutputError as exc:
            errors = [str(exc)]
        if errors:
            # 无效决定不是沉默，也不能算成功。保留结果，不为这格补发请求。
            invalid[on] += 1
            print("无效决定：" + "；".join(errors), flush=True)
            continue
        targeted = [a for a in decision.actions if a["action"] in TARGET]
        used[on] += bool(targeted)
        print(json.dumps({"动作": decision.actions, "用量": response.usage.model_dump() if response.usage else None},
                         ensure_ascii=False), flush=True)
    for on in (False, True):
        print(f"{'开' if on else '关'}：{pairs} 个场景中选用目标动作 {used[on]} 次，无效决定 {invalid[on]} 次。")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-deepseek", action="store_true", help="向 DeepSeek 发送六次虚构材料请求，按量计费")
    parser.add_argument("--scene", type=int, choices=range(1, len(SCENES) + 1), help="只运行指定的一组对照（两次请求）")
    args = parser.parse_args()
    try:
        sys.exit(run(args.live_deepseek, args.scene))
    except (LLMProviderError, ModelOutputError, OSError, ValueError) as exc:
        sys.exit(f"对照未完成：{exc}")
