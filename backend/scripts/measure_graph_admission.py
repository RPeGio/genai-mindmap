"""融合准入的机制读数：四组口径下**图证据到底进了几席、进的是不是对的位置**。

回答一个具体问题：`docs/GRAPH-ENTITY-MATCH.md` 第四节量出「图名次从 1 起算 → 图命中
无条件占满剩余 5 席（proper 平均 5.6 条/问法），对称化之后一条都进不了 top-10」，
于是那一轮判「二选一：插队或落榜」。这一轮把融合换成**准入口径**（图证据只在文本
top-k 填不满的缺口上补或换，见 `graph_search._fuse_admission`），本脚本量的是它实际
做了什么，而不是只看总分涨没涨。

## 为什么不能只看指标

`recall@k` 是二值量：图证据落区间 0 条时它**不可能**动；落区间 7 条时也未必动——只要
那 7 条所在的位置本来就有文本命中。真正该分两层看：

  1. **机制层**：图命中进了 top-10 几席、其中几条落标注区间（精度）、几条是文本 top-10
     没覆盖到的增量（边际贡献）；
  2. **指标层**：`bridge@10`（落在正确区间的命中覆盖了几份目标材料）与 `full_bridge@10`
     （两份都拿到）。这两个对"图补上了另一份材料"直接敏感，`coverage@10` 是软指标。

本脚本只报第 1 层 + 每个 query 的 A/D 逐位差异（第 2 层由
`scripts/evaluate_retrieval.py --suite crossdoc --strata …` 报）。

## 用法（在 `backend/` 下，要 Neo4j 里真有图）

    set MINDMAP_PG_DSN=<建图那一刻用的那个连接串>
    set MINDMAP_EVAL_DB_PATH=mindmaps
    set MINDMAP_NEO4J_PASSWORD=<图库口令>
    python scripts/measure_graph_admission.py --json data/graph-admission-mechanism.json

口令一律从环境变量取，本文件不写真值（与 `docs/NEO4J-LOCAL.md` 第四节同一条约定：
这份仓库是公开的，连接串里的真口令写进来就等于把忽略规则的用意作废）。

`MINDMAP_EVAL_DB_PATH` 必须指**建图那一刻**用的那个库：图上的边存的是入库那一刻的
`source_id`，换一个库就一条证据都解析不出来（丢证据是 `logger.debug`，从读数上看是
"图什么都没给"）。四组必须同一次运行里跑完：图与库都是外部状态。

## 为什么必须钉住 `MINDMAP_RERANK`

本脚本原来没钉这一维，于是它的读数**依赖进程环境**：线上默认 `1`，而
`evaluate_retrieval` 默认 `0`。同一张图、同一批 50 条跨文档问法，实测（2026-11-30）：

| 口径 | 图席位（A/B/C/D） | 落区间（A/B/C/D） |
|---|---|---|
| `--rerank 0` | 0 / 72 / 118 / 44 | 87 / 93 / 100 / 96 |
| `--rerank 1` | 0 / 72 / 118 / 44 | 87 / 93 / 100 / 96 |

两套**逐位相同**，原因是本机重排服务返回 `HTTP 400`（欠费），按 `rerank` 的三条降级
契约退成"原顺序的前 `top_k`"——两套口径实际走的是同一条路。这**不**等于"钉不钉都行"：
`service._rerank_depth()` 在重排**可用**时会把候选池从 `top_k` 扩到
`rerank.pool_size(top_k)`，而 `graph_search.fuse_hits` 的"文本路保底占半数席位"是按池子
等比放大的，图席位数会跟着变。本机量不到那一档，这是测量局限，不是结论。

所以：与历史读数比传 `--rerank 0`（那些都是 0 采的）；问"线上（重排默认开）还剩什么"
传 `--rerank 1`，并把"本机重排不可用"一起写进报告。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for entry in (str(BACKEND), str(SCRIPTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import evaluate_retrieval as ev  # noqa: E402
from app.knowledge.service import search_parent  # noqa: E402

#: 四组口径。`fusion=""` 表示不设这一维（跑 `graph_search` 的默认值）。
GROUPS: tuple[tuple[str, dict[str, str]], ...] = (
    ("A 不用图谱", {"graph": "0", "entity": "proper", "fusion": ""}),
    ("B 图+legacy实体+legacy融合", {"graph": "1", "entity": "legacy", "fusion": "legacy"}),
    ("C 图+proper实体+legacy融合", {"graph": "1", "entity": "proper", "fusion": "legacy"}),
    ("D 图+proper实体+准入融合", {"graph": "1", "entity": "proper", "fusion": "admission"}),
)

#: 与评测同一条窗口：`--top-k` 的最大值。
DEPTH = 10


def _hits_of(query: str, group: dict[str, str], id_map: dict[str, str]) -> list[dict]:
    """跑一条 query，把命中摊成"指纹 + 区间 + 来源"。"""
    env = {
        "MINDMAP_GRAPH_SEARCH": group["graph"],
        "MINDMAP_GRAPH_ENTITY_MODE": group["entity"],
        "MINDMAP_PARENT_RETRIEVAL": "1",
        "MINDMAP_HYBRID_SEARCH": "0",
        "MINDMAP_SOURCE_MODE": "rag",
    }
    if group["fusion"]:
        env["MINDMAP_GRAPH_FUSION"] = group["fusion"]
    with ev._env(**env):
        hits = search_parent([], query, DEPTH, library=True)
    return [
        {
            "key": (id_map.get(hit.source_id, hit.source_id), hit.start, hit.end),
            "origin": hit.origin or "text",
            "score": hit.score,
        }
        for hit in hits
    ]


def _covers(span: tuple[int, int], relevant) -> bool:
    return ev.hit_is_relevant(span, ev._merge(relevant))


def _profile(hits: list[dict], group: dict, baseline: list[dict]) -> dict:
    """一组的逐 query 读数：图席位数 / 落区间 / 落区间的图命中 / 增量。"""
    per_material: dict[str, list[tuple[int, int]]] = group["per_material"]
    mentioned = {hit["key"][0] for hit in hits if hit["key"][0] in per_material}
    strict = set()
    strict_graph = 0
    for hit in hits:
        fingerprint, start, end = hit["key"]
        if fingerprint not in per_material:
            continue
        if _covers((start, end), per_material[fingerprint]):
            strict.add(fingerprint)
            if hit["origin"] == "graph":
                strict_graph += 1
    # 增量：落区间、且基线（A 组）在同一份材料上一条落区间的命中都没有——
    # 那正是"文本做不到、图做到了"的定义，与上一轮的 4 条增量同口径。
    baseline_strict = {
        hit["key"][0] for hit in baseline
        if hit["key"][0] in per_material
        and _covers((hit["key"][1], hit["key"][2]), per_material[hit["key"][0]])
    }
    gains = sum(
        1 for hit in hits
        if hit["origin"] == "graph"
        and hit["key"][0] in per_material
        and _covers((hit["key"][1], hit["key"][2]), per_material[hit["key"][0]])
        and hit["key"][0] not in baseline_strict
    )
    total = len(per_material) or 1
    return {
        "graph_seats": sum(1 for hit in hits if hit["origin"] == "graph"),
        "relevant": sum(1 for hit in hits
                        if hit["key"][0] in per_material
                        and _covers((hit["key"][1], hit["key"][2]),
                                    per_material[hit["key"][0]])),
        "relevant_graph": strict_graph,
        "gains": gains,
        "doc_cover": round(len(mentioned) / total, 4),
        "bridge": round(len(strict) / total, 4),
        "full_bridge": 1.0 if len(strict) == len(per_material) else 0.0,
    }


def _diff(baseline: list[dict], other: list[dict], group: dict) -> list[dict]:
    """A 与某一组的逐位差异：哪个位置被换掉了、换入的是图还是文本、它落不落区间。"""
    per_material = group["per_material"]
    changes: list[dict] = []
    for index in range(DEPTH):
        before = baseline[index] if index < len(baseline) else None
        after = other[index] if index < len(other) else None
        if before is not None and after is not None and before["key"] == after["key"]:
            continue
        entry = {"rank": index + 1}
        if before is not None:
            entry["out"] = {"origin": before["origin"],
                            "relevant": (before["key"][0] in per_material
                                         and _covers((before["key"][1], before["key"][2]),
                                                     per_material[before["key"][0]]))}
        if after is not None:
            entry["in"] = {"origin": after["origin"],
                           "relevant": (after["key"][0] in per_material
                                        and _covers((after["key"][1], after["key"][2]),
                                                    per_material[after["key"][0]]))}
        changes.append(entry)
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="融合准入的机制读数（四组口径，逐 query）")
    parser.add_argument("--json", metavar="PATH", help="读数落盘")
    parser.add_argument("--quiet", action="store_true", help="只打汇总表")
    parser.add_argument("--rerank", choices=("0", "1"), default="0", metavar="0,1",
                        help="重排开关（默认 0，与 `evaluate_retrieval` 的默认同一理由）。"
                             "这一维改的是**候选池大小**，于是它直接决定图证据还剩几席："
                             "重排开时候选池扩到 40，保底席位等比放大，图证据进不了 top-10。"
                             "与历史读数比用 0；问「线上（重排默认开）还剩什么」用 1。")
    args = parser.parse_args(argv)

    # 钉住重排：不钉的话同一张图会读出两套图席位数（见模块 docstring）。
    os.environ["MINDMAP_RERANK"] = args.rerank

    logging.basicConfig(level=logging.DEBUG if not args.quiet else logging.WARNING,
                        format="%(levelname)s %(message)s")
    for name in ("neo4j", "httpx", "app.knowledge.graph_store"):
        logging.getLogger(name).setLevel(logging.WARNING)

    materials = ev.load_materials(list(ev.DEFAULT_MATERIALS), [])
    dataset = ev.build_crossdoc_dataset(materials)
    groups = dataset.crossdoc
    print(f"跨文档 case：{len(groups)} 条问法 / {len(materials)} 份材料")

    rows: list[dict] = []
    started = time.perf_counter()
    with ev._id_space(materials, need_library=True) as id_map:
        # 基线先跑：增量判定要用它。
        baseline = {group["query"]: _hits_of(group["query"], GROUPS[0][1], id_map)
                    for group in groups}
        for position, (label, config) in enumerate(GROUPS):
            per_query = []
            for group in groups:
                hits = _hits_of(group["query"], config, id_map)
                profile = _profile(hits, group, baseline[group["query"]])
                if position:
                    profile["changes"] = _diff(baseline[group["query"]], hits, group)
                per_query.append({"query": group["query"], **profile})
            total = {
                key: (round(sum(item[key] for item in per_query) / len(per_query), 4)
                      if isinstance(per_query[0][key], float) else
                      sum(item[key] for item in per_query))
                for key in ("graph_seats", "relevant", "relevant_graph", "gains",
                            "doc_cover", "bridge", "full_bridge")
            }
            rows.append({"label": label, "config": dict(config),
                         "total": total, "per_query": per_query})
    elapsed = time.perf_counter() - started

    if not args.quiet:
        print()
        print(f"逐条问法 @top{DEPTH}（每格 = 图席位 / 其中落区间 / 其中增量）：")
        header = ["#", "问法".ljust(28)] + [row["label"].split()[0] for row in rows]
        print("  ".join(f"{cell:<4}" if index > 1 else cell
                        for index, cell in enumerate(header)))
        for index, item in enumerate(rows[0]["per_query"], 1):
            cells = [f"{index:<2}", item["query"][:28].ljust(28)]
            for row in rows:
                one = row["per_query"][index - 1]
                cells.append(f"{one['graph_seats']}/{one['relevant_graph']}/"
                             f"{one['gains']}".ljust(4))
            print("  ".join(cells))

    print()
    print(f"四组机制读数 @top{DEPTH}（同一次运行，图与库的状态不变；总耗时 {elapsed:.1f}s）：")
    header = ["组", "图席位", "落区间", "落区间的图", "增量", "doc_cover", "bridge",
              "full_bridge"]
    print("  ".join(header))
    for row in rows:
        total = row["total"]
        print("  ".join([
            f"{row['label']:<26}",
            str(total["graph_seats"]),
            str(total["relevant"]),
            str(total["relevant_graph"]),
            str(total["gains"]),
            f"{total['doc_cover'] * 100:.1f}%",
            f"{total['bridge'] * 100:.1f}%",
            f"{total['full_bridge'] * 100:.1f}%",
        ]))

    print()
    print("A → 各组 的席位变化（rank：换出/换入那条是否落区间）：")
    for row in rows[1:]:
        changed = [item for item in row["per_query"] if item.get("changes")]
        print(f"  {row['label']}：{len(changed)} 条问法有变化")
        for item in changed[:6]:
            detail = "；".join(
                f"#{change['rank']} "
                f"{change.get('out', {}).get('origin', '—')}"
                f"({'中' if change.get('out', {}).get('relevant') else '空'}) → "
                f"{change.get('in', {}).get('origin', '—')}"
                f"({'中' if change.get('in', {}).get('relevant') else '空'})"
                for change in item["changes"])
            print(f"    · {item['query'][:26]}…  {detail}")

    if args.json:
        payload = {
            "depth": DEPTH,
            "rerank": args.rerank,
            "elapsed_seconds": round(elapsed, 2),
            "material_count": len(materials),
            "query_count": len(groups),
            "graph_entity_mode_env": os.getenv("MINDMAP_GRAPH_ENTITY_MODE", ""),
            "groups": rows,
        }
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写出：{args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
