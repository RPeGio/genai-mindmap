"""量「检索打哪段文本」：同一 goal 下 A/B/C 三组，只看材料与一级分支。

缺陷的样子（`docs/QUERY-TERMS.md` 第 7 节）：`INPUT_EXTRACT` 打开之后，进 `主题：` 那一行
的是一个**名词短语**，而同一个字符串原来也被丢给检索。名词短语没有可剥的骨架
（`plan_terms` 按设计一个字都不动），于是检索撞上它其中一个泛词——蒲公英那次混进两篇
讲"知识传播"的论文，15 条一级分支里 2 条跑题。

三组（每组只差两件事：检索的输入源、生成的输入源）：

    A: 检索用 topic   + 生成用 topic     （改动前）
    B: 检索用 goal    + 生成用 topic     （改动后）
    C: 检索用 goal    + 生成用 goal      （对照：全用原话）

A/B/C 的 topic 用**上一轮实测的压缩产物**（写死在 `CASES` 里）：三次独立运行让模型自己
再压一遍会让"三组的差别"混进"这次压得不一样"，而那正是这个脚本要排除的东西。所以
`_read_input` 被打桩成返回固定形状 —— 打桩的是**输入形状**，不是检索、也不是生成。

用法：
    python scripts/measure_retrieval_source.py                 # 三条 × 三组
    python scripts/measure_retrieval_source.py --only 蒲公英     # 只跑一条
    python scripts/measure_retrieval_source.py --arms B         # 只跑一组

一次真实检索约 6–30 秒（代理开着时五个源），一次生成 4 次模型调用。九组约 10 分钟。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
os.chdir(BACKEND)
sys.path.insert(0, BACKEND)
sys.path.insert(0, HERE)  # `_pg_tmp` 在同目录

# 与 run-backend-all.bat 同一套（差一处：`MINDMAP_LIBRARY_IN_GENERATE=0` —— 库那条路
# 与这次的两个变量无关，开着只会多一个加噪来源）。
#
# **凭证一律从环境读，这里一个默认值都不写**：`MINDMAP_LLM_API_KEY` 与带口令的
# `MINDMAP_PG_DSN` 都进不了提交的文件（`scripts/check_no_secrets.py` 的「当前文件」
# 那一档会红，而它红了 CI 的第一步就停）。本机的取值在 `run-backend-all.bat` 里——
# 那个文件被 `.gitignore` 覆盖，属于"别进仓库"，不是"改掉"。
os.environ.setdefault("MINDMAP_LLM_MODE", "model")
os.environ.setdefault("MINDMAP_LLM_BASE_URL", "https://api.deepseek.com")
os.environ.setdefault("MINDMAP_LLM_MODEL", "deepseek-chat")
os.environ.setdefault("MINDMAP_LLM_MODEL_DEEP", "deepseek-reasoner")
os.environ.setdefault("MINDMAP_RERANK", "0")
os.environ.setdefault("MINDMAP_PROFILE_RERANK", "0")
os.environ.setdefault("MINDMAP_SECTION_SLICE", "1")
os.environ.setdefault("MINDMAP_NODE_SCALE", "1")
os.environ.setdefault("MINDMAP_DETAIL_LENGTH", "free")
os.environ.setdefault("MINDMAP_DETAIL_RETRIEVAL", "1")
# 这次要量的就是外部检索那一路，所以它必须开；缓存开着是**故意的**：B 与 C 的 query
# 完全相同，第二组直接复用第一组的抓取结果，两组之间就只剩"生成用哪段文本"一个变量。
os.environ.setdefault("MINDMAP_EXTERNAL_KNOWLEDGE", "1")
os.environ.setdefault("MINDMAP_EXTERNAL_CACHE", "1")
os.environ.setdefault("MINDMAP_EXTERNAL_PROXY", "http://127.0.0.1:7897")
os.environ.setdefault("MINDMAP_GRAPH_INGEST", "0")
os.environ.setdefault("MINDMAP_GRAPH_OUTLINE", "0")
os.environ.setdefault("MINDMAP_VERIFY_AFTER_GENERATE", "0")
os.environ.setdefault("MINDMAP_LIBRARY_IN_GENERATE", "0")
# `_retrieval_topic` 的第一道闸就是这个开关；A 组把它打桩成"没有第二个来源"。
os.environ.setdefault("MINDMAP_INPUT_EXTRACT", "1")
os.environ.setdefault("MINDMAP_INPUT_SELFCHECK", "1")

# 临时库的集群：`_pg_tmp` 会在这个集群里建一个一次性库并删掉。只认环境，不猜默认——
# 两个都没设时报清楚缺什么，而不是连一个不存在的库然后报 PoolTimeout。
_BASE_DSN = (os.environ.get("MINDMAP_TEST_DSN") or os.environ.get("MINDMAP_PG_DSN")
             or "").strip()
if not _BASE_DSN:
    print("缺 MINDMAP_PG_DSN（或 MINDMAP_TEST_DSN）：脚本要在它所在的集群里建临时库。\n"
          "  本机的取值在 run-backend-all.bat 里（那个文件不进仓库）。", file=sys.stderr)
    raise SystemExit(2)
if not os.environ.get("MINDMAP_LLM_API_KEY", "").strip():
    print("缺 MINDMAP_LLM_API_KEY：这一轮要真跑 9 次生成。\n"
          "  本机的取值在 run-backend-all.bat 里（那个文件不进仓库）。", file=sys.stderr)
    raise SystemExit(2)
os.environ["MINDMAP_PG_DSN"] = _BASE_DSN

from _pg_tmp import temp_database  # noqa: E402

from app.agent import tools as tools_module  # noqa: E402
from app.agent.contracts import (  # noqa: E402
    AgentRunRequest,
    RunBudget,
    RunContext,
    ToolCall,
)
from app.agent.tools import build_registry  # noqa: E402
from app.knowledge import external as external_module  # noqa: E402

#: `(goal, 上一轮实测的压缩 topic)`。第二列就是 `docs/QUERY-TERMS.md` §1.1 表里
#: "检索词"那一列的**输入**：
#:   蒲公英 —— 外层 agent 重试那次压成"…的方式"（名词短语），剥词一个字都没动；
#:   光合作用 —— 压成"…如何把阳光变成植物的食物"，骨架还在，剥到 `光合作用`；
#:   生成式 AI —— 压成"…在产品里的三个落地场景"，剥到三个词。
CASES: list[tuple[str, str]] = [
    ("蒲公英的种子是如何传播的", "蒲公英种子的传播方式"),
    ("光合作用是如何把阳光变成植物的食物", "光合作用如何把阳光变成植物的食物"),
    ("生成式 AI 在 产品里的三个落地场景", "生成式 AI 在产品里的三个落地场景"),
]

ARMS: dict[str, str] = {
    "A": "检索 topic + 生成 topic（改动前）",
    "B": "检索 goal + 生成 topic（改动后）",
    "C": "检索 goal + 生成 goal（对照）",
}


def _freeze_shape(topic: str, goal: str) -> tools_module._InputShape:
    """把「读输入」那一步的产物钉死（`source="model"` = 提取成功）。

    `intent` / `questions` / `constraints` 留空：它们进 user 的另一段（`_intent_block`），
    三组都一样，留着只会让提示词多几行噪声。
    """
    return tools_module._InputShape(
        topic=topic, original=goal, source="model", skip="", read_from="goal",
    )


class _Recorder:
    """把这一次 `_intake` 的产物留一份（材料清单与检索词只在它身上）。"""

    def __init__(self) -> None:
        self.intake: Any = None


async def one(goal: str, compressed: str, arm: str) -> dict[str, Any]:
    """跑一组：返回这一组的全部读数。"""
    topic_for_prompt = goal if arm == "C" else compressed
    shape = _freeze_shape(topic_for_prompt, goal)

    original_read_input = tools_module._read_input
    original_retrieval_topic = tools_module._retrieval_topic
    original_intake = tools_module._intake
    recorder = _Recorder()

    async def fake_read_input(_topic: str, _ctx: RunContext):
        return shape

    def fake_retrieval_topic(_topic: str, _ctx: RunContext):
        # A 组：没有第二个来源（改动前的行为）。
        return None

    async def wrapped_intake(topic: str, ctx: RunContext, **kwargs):
        out = await original_intake(topic, ctx, **kwargs)
        recorder.intake = out
        return out

    tools_module._read_input = fake_read_input          # type: ignore[assignment]
    tools_module._intake = wrapped_intake               # type: ignore[assignment]
    tools_module._retrieval_topic = (                   # type: ignore[assignment]
        fake_retrieval_topic if arm == "A" else original_retrieval_topic)
    try:
        registry = build_registry("create", has_library=False)
        request = AgentRunRequest(
            goal=goal, intent="create", thinking_model="default",
            budget=RunBudget(max_model_calls=40, max_tool_calls=8,
                             max_seconds=900.0, max_output_tokens=8192, max_repairs=1),
        )
        ctx = RunContext(request=request)
        started = time.perf_counter()
        result = await registry.execute(
            ToolCall(call_id=f"c-{arm}", name="mindmap_generate",
                     arguments={"topic": topic_for_prompt}),
            ctx,
        )
        seconds = round(time.perf_counter() - started, 1)
    finally:
        tools_module._read_input = original_read_input            # type: ignore[assignment]
        tools_module._retrieval_topic = original_retrieval_topic  # type: ignore[assignment]
        tools_module._intake = original_intake                    # type: ignore[assignment]

    intake = recorder.intake
    sources = list(getattr(intake, "sources", []) or [])
    root_label, branches, nodes = None, [], 0
    candidate = ctx.candidate
    if candidate is not None:
        root = getattr(candidate, "root", None)
        if root is not None:
            root_label = root.label
            branches = [child.label for child in root.children]
            nodes = sum(1 for _ in _walk(candidate))
    data = result.data or {}
    return {
        "arm": arm,
        "arm_text": ARMS[arm],
        "goal": goal,
        "topic_for_prompt": topic_for_prompt,
        "retrieval_from": getattr(intake, "retrieval_from", "?"),
        "retrieval_text_chars": getattr(intake, "retrieval_chars", 0),
        "query": getattr(intake, "retrieval_query", ""),
        "sources": len(sources),
        "chars": sum(len((source.text or "").strip()) for source in sources),
        "titles": [(source.filename or source.id)[:52] for source in sources[:5]],
        "root_label": root_label,
        "branches": branches,
        "nodes": nodes,
        "ok": bool(result.ok),
        "error": None if result.ok else (result.content or "")[:300],
        "seconds": seconds,
        "model_calls": ctx.model_calls_used,
        "input_reading": (data.get("input") or {}).get("retrieval"),
    }


def _walk(content):
    from app.agent import shapes

    yield from shapes.iter_nodes(content)


def _print_row(rows: list[dict[str, Any]]) -> None:
    for row in rows:
        print(f"\n--- aim={row['arm']}｜{row['arm_text']}")
        print(f"    goal          : {row['goal']}")
        print(f"    进主题行的那串: {row['topic_for_prompt']}")
        print(f"    检索输入源    : {row['retrieval_from']}（{row['retrieval_text_chars']} 字）")
        print(f"    检索词        : {row['query']!r}")
        print(f"    材料          : {row['sources']} 份 / {row['chars']} 字")
        for index, title in enumerate(row["titles"], 1):
            print(f"        {index}. {title}")
        print(f"    根节点        : {row['root_label']!r}")
        print(f"    一级分支      : {' / '.join(row['branches'])}")
        print(f"    节点/耗时     : {row['nodes']} 个 / {row['seconds']}s"
              f"（{row['model_calls']} 次模型调用）")
        if not row["ok"]:
            print(f"    失败          : {row['error']}")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="", help="只跑 goal 含这个子串的那些")
    parser.add_argument("--arms", default="ABC", help="只跑这几组（如 B / AB）")
    parser.add_argument("--out", default="", help="JSON 输出路径")
    args = parser.parse_args()

    cases = [item for item in CASES if args.only in item[0]] if args.only else CASES
    arms = [arm for arm in "ABC" if arm in args.arms.upper()]

    rows: list[dict[str, Any]] = []
    with temp_database("mm_retr_src") as dsn:
        print(f"临时库：{dsn}")
        for goal, compressed in cases:
            for arm in arms:
                print(f"[{arm}] 跑：{goal}（检索源={'goal' if arm != 'A' else 'topic'}）",
                      flush=True)
                row = await one(goal, compressed, arm)
                rows.append(row)
                print(f"    → 检索词={row['query']!r} 材料={row['sources']} 份 / "
                      f"{row['chars']} 字 分支={len(row['branches'])}", flush=True)

    _print_row(rows)
    out = args.out or os.path.join(HERE, "_retrieval_source.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(rows, handle, ensure_ascii=False, indent=2)
    print(f"\nJSON → {out}")

    # 顺带把"剥词对这两个形状分别做了什么"打一遍：这是三组差别**因果**的那一半。
    print("\n剥词对照（同一件事的两种投影）：")
    for goal, compressed in cases:
        print(f"  {compressed!r} → {external_module.plan_terms(compressed)!r}")
        print(f"  {goal!r} → {external_module.plan_terms(goal)!r}")


if __name__ == "__main__":
    asyncio.run(main())
