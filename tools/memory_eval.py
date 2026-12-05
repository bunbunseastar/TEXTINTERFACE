"""记忆评测（PLAN_V2 第九节）：换一种说法问过去的事，能不能想起来。比较「只按字面」和「字面 + 意思（向量）」。

用法（在项目根目录）：

    .venv\\Scripts\\python.exe tools\\memory_eval.py <数据文件夹> <放临时记忆库的空目录> [--floor 0.45 --ceiling 0.8]

- 数据文件夹：用它的 config/models.toml、data/model_choices.toml（「记忆库向量」选的模型）和 .env（密钥）。
  密钥只交给向量模型的请求，不会打印出来。
- 记忆库是新建的，放在第二个参数给的目录里，里面只有下面这些虚构的记忆，不碰任何人的真实记忆。
- 会向向量模型发几次请求（每次最多 16 段文字），费用极少。

评测集：30 条虚构的记忆；30 个「换了说法」的问题，每个对应其中一条；6 个和哪条都无关的问题。
量的是：想起的第一条就是对的（命中@1）、前三条里有对的（命中@3）、MRR；无关的问题有没有错误地想起什么（误想起）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ati.llm.embeddings import BATCH_SIZE, create_embedding_client  # noqa: E402
from ati.memory.database import MemoryDatabase  # noqa: E402
from ati.memory.retrieval import RecallWeights  # noqa: E402
from ati.memory.store import MemoryStore  # noqa: E402
from ati.settings.manager import SettingsManager  # noqa: E402
from ati.settings.secrets import SecretStore  # noqa: E402

MEMORIES = [
    "用户上周去拔了一颗智齿，医生说要一周才能好",
    "用户养了一只橘猫，叫团子，三岁了",
    "用户下个月十五号要坐高铁去成都出差",
    "用户对花生过敏，吃了会起疹子",
    "用户最近在学弹钢琴，每周六上课",
    "用户的女儿今年考上了大学，在南京读书",
    "用户在一家医院做护士，经常上夜班",
    "用户喜欢喝不加糖的绿茶",
    "用户的生日是三月二十号",
    "用户上个月搬了家，新家离公司更远了",
    "用户的膝盖不好，下雨天会疼",
    "用户周末喜欢去公园跳广场舞",
    "用户最怕蛇，看到图片都会发抖",
    "用户以前在东北生活过十年",
    "用户的手机屏幕上周摔碎了，还没修",
    "用户最近在追一部讲古代宫廷的电视剧",
    "用户打算明年春天去日本看樱花",
    "用户的父亲住院做了心脏搭桥手术",
    "用户每天早上六点起床跑步",
    "用户不喜欢别人叫她全名",
    "用户和邻居因为停车位吵过一架",
    "用户种了一阳台的多肉植物",
    "用户最近失眠，晚上总是睡不着",
    "用户正在减肥，晚饭只吃水果",
    "用户年轻时候的梦想是当歌手",
    "用户的车是一辆白色的小轿车，开了八年",
    "用户上周被领导表扬了，很开心",
    "用户不会游泳，小时候差点淹过一次",
    "用户每个月给老家的母亲寄钱",
    "用户最近在戒烟，已经坚持了两个星期",
]

#: (问题, 对应第几条记忆，从 0 算)
QUESTIONS = [
    ("那颗牙现在还疼吗", 0),
    ("我家那只小家伙最近老掉毛", 1),
    ("下个月要去四川那边待几天", 2),
    ("这包零食里有坚果，我能吃吗", 3),
    ("今天老师说我指法进步了", 4),
    ("孩子开学了，一个人在外地读书", 5),
    ("刚下夜班，累死了", 6),
    ("帮我想想泡点什么喝", 7),
    ("我快过生日了", 8),
    ("现在每天通勤要一个多小时", 9),
    ("又要变天了，腿开始不舒服", 10),
    ("晚上又跟大妈们一起跳舞去了", 11),
    ("刚才在草丛里看到一条长虫，吓死我了", 12),
    ("我想念以前在哈尔滨的日子", 13),
    ("我手机裂得都看不清字了", 14),
    ("昨晚那集皇帝和妃子的剧情太狗血了", 15),
    ("我在查去东京的机票", 16),
    ("我爸今天出院了", 17),
    ("今天晨练跑了五公里", 18),
    ("别连名带姓地喊我", 19),
    ("楼下那家又把车停在我的位置上了", 20),
    ("阳台上那些小盆栽又长新叶子了", 21),
    ("昨晚又是三点才睡着", 22),
    ("我今晚只吃了一个苹果", 23),
    ("我小时候想上台唱歌", 24),
    ("我那辆老车又出毛病了", 25),
    ("今天老板夸我了", 26),
    ("朋友约我去海边玩水，我有点怕", 27),
    ("这个月的钱又打回老家了", 28),
    ("好想抽一根啊", 29),
]
UNRELATED = [
    "今天天气怎么样",
    "你觉得宇宙有边界吗",
    "帮我算一下三十七乘以十二",
    "最近股市跌得厉害",
    "你喜欢什么颜色",
    "推荐一本好看的小说",
]
TOP = 3


def embed_all(client, texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        vectors += client.embed(texts[start : start + BATCH_SIZE]).vectors
    return vectors


def evaluate(store: MemoryStore, ids: list[int], cosines: dict[str, dict[int, float]] | None, weights) -> dict:
    hit1 = hit3 = 0
    reciprocal = 0.0
    misses = []
    for question, index in QUESTIONS:
        semantic = cosines[question] if cosines is not None else None
        rows = store.search_memories(
            question, limit=TOP, max_chars=100_000, touch=False, include_important=False, semantic=semantic, weights=weights
        )
        found = [row["id"] for row in rows]
        target = ids[index]
        if found[:1] == [target]:
            hit1 += 1
        if target in found:
            hit3 += 1
            reciprocal += 1 / (found.index(target) + 1)
        else:
            misses.append(question)
    false_recall = []
    for question in UNRELATED:
        semantic = cosines[question] if cosines is not None else None
        rows = store.search_memories(
            question, limit=TOP, max_chars=100_000, touch=False, include_important=False, semantic=semantic, weights=weights
        )
        if rows:
            false_recall.append((question, [row["content"] for row in rows]))
    total = len(QUESTIONS)
    return {
        "命中@1": f"{hit1}/{total}",
        "命中@3": f"{hit3}/{total}",
        "MRR": round(reciprocal / total, 3),
        "没想起来的问题": misses,
        "误想起": f"{len(false_recall)}/{len(UNRELATED)}",
        "误想起的内容": false_recall,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("home", type=Path)
    parser.add_argument("workdir", type=Path)
    parser.add_argument("--floor", type=float, default=None)
    parser.add_argument("--ceiling", type=float, default=None)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args()

    settings = SettingsManager(args.home).load()
    client = create_embedding_client(
        settings.models, secrets=SecretStore(settings.root), dimensions=settings.app.memory.embedding_dimensions
    )
    if client is None:
        print("「模型配置」里没有给「记忆库向量」选模型，没法评测。")
        return 2
    print(f"向量模型：{client.signature}")

    args.workdir.mkdir(parents=True, exist_ok=True)
    if any(args.workdir.iterdir()):
        print("第二个参数要给一个空目录（评测用的临时记忆库放在那里）。")
        return 2
    db = MemoryDatabase(args.workdir)
    db.open()
    store = MemoryStore(db)
    event = store.record_event("user_message", ["[评测]"])
    ids = [
        store.add_memory(category="semantic", kind="user_stated", content=content, source_event_id=event, origin="user").memory_id
        for content in MEMORIES
    ]
    assert len(set(ids)) == len(MEMORIES), "评测集里有被当成重复合并掉的记忆"

    memory_vectors = embed_all(client, MEMORIES)
    questions = [question for question, _index in QUESTIONS] + UNRELATED
    question_vectors = embed_all(client, questions)
    cosines = {
        question: {memory_id: math.sumprod(qv, mv) for memory_id, mv in zip(ids, memory_vectors)}
        for question, qv in zip(questions, question_vectors)
    }

    # 相似度的分布：用来定下限和上限
    right = [cosines[question][ids[index]] for question, index in QUESTIONS]
    wrong = [value for question, index in QUESTIONS for memory_id, value in cosines[question].items() if memory_id != ids[index]]
    unrelated_top = [max(cosines[question].values()) for question in UNRELATED]
    distribution = {
        "对的那条": {"最小": round(min(right), 3), "中位": round(sorted(right)[len(right) // 2], 3), "最大": round(max(right), 3)},
        "错的那些": {
            "中位": round(sorted(wrong)[len(wrong) // 2], 3),
            "95%": round(sorted(wrong)[int(len(wrong) * 0.95)], 3),
            "最大": round(max(wrong), 3),
        },
        "无关问题里最像的": [round(value, 3) for value in unrelated_top],
    }

    base = settings.app.memory.recall_weights()
    weights = RecallWeights(
        semantic=base.semantic,
        literal=base.literal,
        importance=base.importance,
        confidence=base.confidence,
        recency=base.recency,
        floor=args.floor if args.floor is not None else base.floor,
        ceiling=args.ceiling if args.ceiling is not None else base.ceiling,
    )
    sweep = {}
    for floor in (0.45, 0.48, 0.5, 0.52, 0.54, 0.55, 0.56, 0.58, 0.6):
        tried = RecallWeights(
            semantic=weights.semantic, literal=weights.literal, importance=weights.importance,
            confidence=weights.confidence, recency=weights.recency, floor=floor, ceiling=weights.ceiling,
        )
        result = evaluate(store, ids, cosines, tried)
        sweep[str(floor)] = {key: result[key] for key in ("命中@1", "命中@3", "MRR", "误想起")}
    report = {
        "不同下限": sweep,
        "向量模型": client.signature,
        "向量长度": len(memory_vectors[0]),
        "下限/上限": [weights.floor, weights.ceiling],
        "相似度分布": distribution,
        "只按字面": evaluate(store, ids, None, None),
        "字面+意思": evaluate(store, ids, cosines, weights),
    }
    db.close()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.report is not None:
        args.report.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
