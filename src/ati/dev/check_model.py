"""模型后端连接测试：`python main.py --check-model`（或双击「检查模型.cmd」）。

不打开窗口，只向模型后端发送一条很短的测试请求，然后用大白话报告结果：
能不能连上、密钥对不对、模型名对不对、模型能不能按动作协议返回 JSON。

这是连接测试，不是角色对话：请求里没有任何角色资料，返回的内容也不会进入对话记录。
使用在线服务时，这一次测试会产生极少量的调用费用。
"""
from __future__ import annotations

import time
from collections.abc import Callable

from ati.actions import ACTION_NAMES, build_default_registry
from ati.memory.actions import MEMORY_ACTION_NAMES, register_memory_actions
from ati.core.environment import ENVIRONMENT_ACTION_NAMES, Environment, register_environment_actions
from ati.core.protocol import ModelOutputError, decision_schema, parse_model_output, strict_decision_schema
from ati.llm import CancelToken, LLMMessage, LLMProviderError, LLMRequest, create_provider
from ati.llm.http_provider import HttpProvider
from ati.settings.manager import ModelsConfig, Settings

EXIT_OK = 0
EXIT_CHECK_FAILED = 5

TEST_SYSTEM = "这是一次连接测试，不是对话。请严格按照要求输出。"
TEST_USER = '请只返回这个 JSON 对象，不要添加任何别的内容：{"actions": []}'

ADVICE = {
    "config": "请检查 config/models.toml 中这个后端的配置，以及 .env 里是否填写了密钥。",
    "auth": "密钥不正确，或者这个密钥没有使用该模型的权限。请检查 .env 里的密钥。",
    "connection": "连不上服务。在线服务请检查网络和 base_url；Ollama 请确认它已经启动。",
    "timeout": "服务没有在规定时间内回应。可以稍后再试，或者把 timeout_seconds 调大。",
    "rate_limit": "服务提示请求太频繁或额度不足。请检查账户余额或稍后再试。",
    "billing": "账户余额不足或欠费。请到服务商的网站充值后再试。",
    "refused": "模型或服务商的内容审核拒绝了这次请求。可以换一个模型再试。",
    "http": "服务返回了错误。常见原因是模型名称写错，请对照服务商文档检查 model。",
    "invalid_response": "服务返回的内容无法识别。请确认 base_url 指向的是聊天接口。",
}


def check_model(
    settings: Settings,
    secrets: Callable[[str], str | None],
    provider_name: str | None = None,
    out: Callable[[str], None] = print,
    *,
    model: str | None = None,
    cancel: CancelToken | None = None,
) -> int:
    """model 不为空时测试这个模型名称，而不是配置里的那个。cancel 用来中途放弃（界面关闭时）。"""
    return check_models_config(settings.models, secrets, provider_name, out, model=model, cancel=cancel)


def check_models_config(
    models: ModelsConfig,
    secrets: Callable[[str], str | None],
    provider_name: str | None = None,
    out: Callable[[str], None] = print,
    *,
    model: str | None = None,
    cancel: CancelToken | None = None,
) -> int:
    name = provider_name or models.chat_provider
    out(f"模型后端：{name}")
    try:
        provider = create_provider(models, name, secrets=secrets, model=model)
    except LLMProviderError as exc:
        out(f"[失败] 无法创建这个后端：{exc}")
        out(f"建议：{ADVICE['config']}")
        return EXIT_CHECK_FAILED
    out(f"　　　　　{provider.describe()}")
    if provider.type_name == "mock":
        out("这是测试后端，不是真实模型。它不需要联网，下面的测试只说明程序本身是正常的。")

    # 和程序运行时一样列出全部动作（包括记忆动作），确认这个后端接受完整的输出格式。
    # 这里只用到动作的参数结构，不会真的执行，所以记忆动作不需要连上记忆库。
    registry = build_default_registry()
    register_memory_actions(registry, None)
    register_environment_actions(registry, Environment())
    names = list(ACTION_NAMES) + list(ENVIRONMENT_ACTION_NAMES) + list(MEMORY_ACTION_NAMES)
    request = LLMRequest(
        messages=[
            LLMMessage(role="system", content=TEST_SYSTEM),
            LLMMessage(role="user", content=TEST_USER),
        ],
        response_schema=decision_schema(names),
        strict_schema=strict_decision_schema(registry, names),
        trace={"event": "check_model", "user_text": TEST_USER},
    )
    provider.prepare()  # 先把组件载入好，下面统计的才是模型真正的回应时间
    out("正在发送测试请求……")
    started = time.monotonic()
    try:
        response = provider.generate(request, cancel)
    except LLMProviderError as exc:
        if exc.kind == "cancelled":
            out("测试已取消。")
            return EXIT_CHECK_FAILED
        out(f"[失败] {exc}")
        out(f"建议：{ADVICE.get(exc.kind, ADVICE['http'])}")
        return EXIT_CHECK_FAILED
    elapsed = time.monotonic() - started

    out(f"[成功] 已连上，模型在 {elapsed:.1f} 秒内返回了内容。")
    if response.usage is not None:
        out(f"　　　　用量：输入 {response.usage.prompt_tokens} / 输出 {response.usage.completion_tokens} tokens")
    if isinstance(provider, HttpProvider):
        out(f"　　　　结构化输出方式：{provider.structured_mode}")

    try:
        decision = parse_model_output(response.text)
    except ModelOutputError as exc:
        out(f"[注意] 模型返回的内容不符合动作协议：{exc}")
        out(f"　　　　模型返回的是：{response.text[:300]!r}")
        out("　　　　连接本身没有问题。正式运行时程序会要求模型改正，但这个模型可能不太适合。")
        return EXIT_CHECK_FAILED
    out(f"[成功] 模型按动作协议返回了 JSON（{len(decision.actions)} 个动作）。")
    out("这个后端可以使用。")
    return EXIT_OK


#: 测试向量模型用的三句话：前两句意思相近、字面几乎不同，第三句不相干
EMBEDDING_SAMPLES = ("上次拔的那颗牙还疼吗", "智齿手术之后恢复得怎么样", "明天的火车票买好了")


def check_embedding(
    models: ModelsConfig,
    secrets: Callable[[str], str | None],
    provider_name: str,
    model: str,
    out: Callable[[str], None] = print,
    *,
    dimensions: int = 0,
    cancel: CancelToken | None = None,
) -> int:
    """「记忆库向量」的测试：用选的服务和模型算三句话的向量，看意思相近的两句是不是比不相干的更接近。"""
    from ati.llm.embeddings import create_embedding_client
    from ati.settings.manager import RoleChoice

    roles = {**models.roles, "embedding": RoleChoice(provider=provider_name, model=model)}
    out(f"向量模型：{provider_name} / {model or '（没有填模型名称）'}")
    try:
        client = create_embedding_client(models.model_copy(update={"roles": roles}), secrets=secrets, dimensions=dimensions)
    except LLMProviderError as exc:
        out(f"[失败] 无法创建：{exc}")
        out(f"建议：{ADVICE['config']}")
        return EXIT_CHECK_FAILED
    assert client is not None
    out("正在算三句话的向量……")
    started = time.monotonic()
    try:
        result = client.embed(list(EMBEDDING_SAMPLES), cancel)
    except LLMProviderError as exc:
        if exc.kind == "cancelled":
            out("测试已取消。")
            return EXIT_CHECK_FAILED
        out(f"[失败] {exc}")
        advice = ADVICE.get(exc.kind, ADVICE["http"])
        if exc.kind == "http":
            advice = "服务返回了错误。常见原因是模型名称写错（要填向量模型，不是对话模型），或者这个服务没有向量接口。"
        out(f"建议：{advice}")
        return EXIT_CHECK_FAILED
    elapsed = time.monotonic() - started
    a, b, c = result.vectors
    near = sum(x * y for x, y in zip(a, b))
    far = sum(x * y for x, y in zip(a, c))
    out(f"[成功] {elapsed:.1f} 秒算好了，每个向量 {len(a)} 个数" + (f"，用量 {result.tokens} tokens。" if result.tokens else "。"))
    out(f"　　　　「{EMBEDDING_SAMPLES[0]}」和「{EMBEDDING_SAMPLES[1]}」的相似度：{near:.2f}")
    out(f"　　　　「{EMBEDDING_SAMPLES[0]}」和「{EMBEDDING_SAMPLES[2]}」的相似度：{far:.2f}")
    if near > far:
        out("意思相近的两句更接近。这个向量模型可以使用。")
        return EXIT_OK
    out("[注意] 意思相近的两句反而没有更接近，这个模型可能不适合中文。")
    return EXIT_CHECK_FAILED
