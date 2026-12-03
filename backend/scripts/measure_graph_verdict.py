"""图检索这一项的读数，一条命令复算三处：四组 / 分层+变异 / 池内精度。

## 为什么要有这份脚本

`docs/SCOPE.md` §3.4 第四轮把判词从"不做（没有兑换路径）"改成**"机制成立、收益条件化"**，
而支撑它的三个读数此前只由三个**未入库**的临时脚本产出（`backend/data/_run_four2.py`、
`_strata2.py`、`_graph_pool.py`）。`backend/data/` 是 gitignore，换一台机器就没了——于是
文档里那三组数字的"复算入口"指向一个不存在的文件。这份脚本把三处口径收在一处：`GROUPS`
只写一遍，三个读数共用同一份 `dataset` 与同一个 `id_map`。

## 三个读数各自回答什么

**`groups`** —— 四组 × 两套库口径 × N 次重复，把"抖动"和"组间差"分开。为什么必须重复：
`library=1` 的候选池是**整个库**，里面除了本轮四份材料，还有别的实验留下的外部材料
**以及这四份材料自己的历史副本**（同名文件两行、长度不同）。同分并列的先后取决于进程内
哈希顺序，于是同一配置两次跑能差一条问法。不测抖动就报"B 与 D 打平"，等于把一条问法的
抖动说成结论。

**`strata`** —— 按 A 组（纯文本路）的 `full_bridge@10` 分桶（缺口 / 已拿全），外带一个
**变异**：把 `MINDMAP_NEO4J_PASSWORD` 清空跑 D 组，它必须与 A **逐位相同**。不分层时
缺口档的 +9.5pp 与已拿全档的 −2.3pp 会互相抵消成 0。

**`pool`** —— 把闸门放开到图路**自己的候选池**，回答"图到底给出了什么"。这是本项栽过
三次的地方：`measure_graph_admission.py` 只数进了 top-10 的图席位，图证据一条都没进时它
报 0/0 —— 分母是 0，精度无从算起，而"0/0"与"图真没用"在终端上是同一个形状。

## `pool --gate` 的三档（与 `measure_acceptance.py multimodal` 同一套语义）

    2 MISSING  图存储没配（`MINDMAP_NEO4J_PASSWORD` 空）—— 这不是"0 条"，是没测过
    1 ZERO     图配了，却一条图证据都没落在标注区间上 —— 这是个读数，且正是 id 错配的形状
    0 OK       池内落区间 > 0

★ 为什么第 1 档要判红而不是打印：2026-12-01 那次，建图那一侧走 `read_text()`、评测那一侧
走 `parse_text()`（会 strip），同一份 `docs/PLAN.md` 算出两个 `content_hash`（59397 / 59396
字，差的正是结尾那个换行）；图边指向建图那行，评测的 `id_map` 只有评测那行——**图证据全被
丢掉**，而丢证据只记 `logger.debug`，从读数上看与"图没用"完全一样。修掉之后同一批 50 条的
池内落区间 **0 → 46 条**、增量 **0 → 8 条**。这一档红不红，就是那个 bug 在不在。

## 跑法（在 `backend/` 下）

    set MINDMAP_PG_DSN=...           # 库口径要它；`--scope materials` 不要
    set MINDMAP_NEO4J_PASSWORD=...   # 图。口令一律从环境变量取，本文件不写真值
    python scripts/measure_graph_verdict.py groups --json data/graph-groups.json
    python scripts/measure_graph_verdict.py strata --json data/graph-strata.json
    python scripts/measure_graph_verdict.py pool   --json data/graph-pool.json
    python scripts/measure_graph_verdict.py pool --gate

四个读数里的"机制层"（图进了几席 top-10、其中几条落区间）不在这里，由
`scripts/measure_graph_admission.py` 报：它数的是**交付口径**（top-10 席位），这里数的是
**候选池口径**，两者回答的问题不同，别把它们的图精度混成一张表。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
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

TOP_K = (1, 3, 5, 10)
DEPTH = 10
#: `(标签, MINDMAP_GRAPH_SEARCH, MINDMAP_GRAPH_ENTITY_MODE, MINDMAP_GRAPH_FUSION)`
GROUPS: tuple[tuple[str, str, str, str], ...] = (
    ("A 不用图谱", "0", "proper", ""),
    ("B 图+legacy实体+legacy融合", "1", "legacy", "legacy"),
    ("C 图+proper实体+legacy融合", "1", "proper", "legacy"),
    ("D 图+proper实体+准入融合", "1", "proper", "admission"),
)
#: 分层只比 A 与 D：B/C 是"实体口径"那一维的对照，不是这一轮的判词依据。
STRATA_GROUPS = (GROUPS[0], GROUPS[3])
DEFAULT_REPEATS = {"library": 3, "materials": 2}
#: 池内探针放开到多深。与 `measure_graph_admission` 的 `DEPTH` 是两件事：那个是交付口径，
#: 这个是图路自己的候选池口径。
DEFAULT_POOL = 40


def _apply(group: tuple[str, str, str, str]) -> None:
    """把一组的三个开关写进环境。空 fusion 要 `pop`，不能留空串——空串会被当成一个值。"""
    _label, graph, entity, fusion = group
    os.environ["MINDMAP_GRAPH_SEARCH"] = graph
    os.environ["MINDMAP_GRAPH_ENTITY_MODE"] = entity
    if fusion:
        os.environ["MINDMAP_GRAPH_FUSION"] = fusion
    else:
        os.environ.pop("MINDMAP_GRAPH_FUSION", None)


def _dataset():
    materials = ev.load_materials(list(ev.DEFAULT_MATERIALS), [])
    return materials, ev.build_crossdoc_dataset(materials)


def _score(dataset, id_map, group, *, library: bool) -> dict:
    _apply(group)
    _label, _graph, _entity, fusion = group
    config = ev.Config(source_mode="rag", hybrid=False, parent=True,
                       library=library, fusion=fusion)
    return ev.score_config(dataset, config, list(TOP_K), id_map)


def _span(values: list[float]) -> str:
    """`中位数 (最小–最大)`，抖动为 0 时只打中位数——**不许把一次读数写成区间**。"""
    low, high = min(values) * 100, max(values) * 100
    middle = statistics.median(values) * 100
    if high - low < 1e-9:
        return f"{middle:.1f}"
    return f"{middle:.1f} ({low:.1f}-{high:.1f})"


def cmd_groups(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="measure_graph_verdict groups",
                                     description="四组 × 两套库口径 × N 次重复")
    parser.add_argument("--scope", choices=("library", "materials", "both"), default="both")
    parser.add_argument("--repeats", type=int, default=0,
                        help=f"每组重复几次（缺省 library {DEFAULT_REPEATS['library']} / "
                             f"materials {DEFAULT_REPEATS['materials']}）")
    parser.add_argument("--json", metavar="PATH", help="读数落盘")
    args = parser.parse_args(argv)

    os.environ["MINDMAP_RERANK"] = "0"
    materials, dataset = _dataset()
    scopes = ("library", "materials") if args.scope == "both" else (args.scope,)
    print(f"跨文档 case：{dataset.annotations['case_count']} 条问法 / "
          f"{len(dataset.cases)} 对 / {len(materials)} 份材料")

    results: dict[str, dict] = {}
    started = time.perf_counter()
    with ev._id_space(materials, need_library=True) as id_map:
        for scope in scopes:
            repeats = args.repeats or DEFAULT_REPEATS[scope]
            for group in GROUPS:
                runs = []
                for _ in range(repeats):
                    report = _score(dataset, id_map, group, library=(scope == "library"))
                    runs.append({
                        "recall10": report["metrics"]["recall"]["10"],
                        "coverage10": report["metrics"]["coverage"]["10"],
                        "ndcg10": report["metrics"]["ndcg"]["10"],
                        "bridge": report["crossdoc"]["10"]["bridge"],
                        "doc_cover": report["crossdoc"]["10"]["doc_cover"],
                        "full_bridge": report["crossdoc"]["10"]["full_bridge"],
                        "full_flags": {item["query"]: item["full_bridge"]
                                       for item in report["crossdoc"]["per_query"]},
                    })
                results[f"{scope}/{group[0]}"] = {"scope": scope, "label": group[0],
                                                  "runs": runs}
                r10 = [f"{run['recall10'] * 100:.1f}" for run in runs]
                full = [f"{run['full_bridge'] * 100:.1f}" for run in runs]
                print(f"  [{scope}] {group[0]}: R@10 {r10} full_bridge {full}", flush=True)
    elapsed = time.perf_counter() - started

    for scope in scopes:
        print(f"\n=== 库口径 {scope}"
              f"（{'全库候选池' if scope == 'library' else '仅本轮材料'}）===")
        for group in GROUPS:
            runs = results[f"{scope}/{group[0]}"]["runs"]
            jitter = (max(run["recall10"] for run in runs)
                      - min(run["recall10"] for run in runs)) * 100
            print(f"  {group[0]:<28} R@10 {_span([run['recall10'] for run in runs]):<16}"
                  f" full_bridge {_span([run['full_bridge'] for run in runs]):<16}"
                  f" 抖动 {jitter:.1f}pp")

    print("\n逐条翻面（同组多次之间 full_bridge 变过的 query）：")
    flips = 0
    for key, entry in results.items():
        queries = entry["runs"][0]["full_flags"]
        flipped = [query for query in queries
                   if len({run["full_flags"][query] for run in entry["runs"]}) > 1]
        flips += len(flipped)
        if flipped:
            print(f"  [{key}] {len(flipped)} 条 —— "
                  + "；".join(query[:18] for query in flipped[:6]))
    if not flips:
        print("  （无）")

    if args.json:
        payload = {
            "depth": DEPTH, "top_k": list(TOP_K),
            "elapsed_seconds": round(elapsed, 1),
            "case_count": dataset.annotations["case_count"],
            "pair_count": dataset.annotations["pair_count"],
            "groups": results,
        }
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写出：{path}")
    return 0


def _per_query(report: dict) -> dict[str, dict]:
    return {item["query"]: item for item in report["crossdoc"]["per_query"]}


def cmd_strata(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="measure_graph_verdict strata",
                                     description="按纯文本路 full_bridge 分桶 + 变异")
    parser.add_argument("--scope", choices=("library", "materials", "both"), default="both")
    parser.add_argument("--json", metavar="PATH", help="读数落盘")
    args = parser.parse_args(argv)

    os.environ["MINDMAP_RERANK"] = "0"
    materials, dataset = _dataset()
    scopes = ("library", "materials") if args.scope == "both" else (args.scope,)
    saved_password = os.environ.get("MINDMAP_NEO4J_PASSWORD", "")
    rows: list[dict] = []
    payload: dict = {}

    with ev._id_space(materials, need_library=True) as id_map:
        for scope in scopes:
            library = scope == "library"
            reports = {group[0]: _score(dataset, id_map, group, library=library)
                       for group in STRATA_GROUPS}
            # 变异：图配置消失（开关仍是 1）。按接线契约它必须与 A 逐位相同。
            os.environ["MINDMAP_NEO4J_PASSWORD"] = ""
            try:
                degraded = _score(dataset, id_map, GROUPS[3], library=library)
            finally:
                os.environ["MINDMAP_NEO4J_PASSWORD"] = saved_password

            def spans(report: dict) -> list:
                return [(item["query"], item["hits@10"], round(item["recall@10"], 6))
                        for item in report["per_case"]]

            base = reports[GROUPS[0][0]]
            differences = sum(1 for left, right in zip(spans(base), spans(degraded))
                              if left != right)
            print(f"\n=== {scope} 口径 ===")
            print(f"  变异（图存储未配置）与 A 逐位相同：{differences == 0}"
                  f"（差异 {differences} 条）")

            buckets = {
                "未拿全两份": {item["query"] for item in _per_query(base).values()
                               if item["full_bridge"] <= 0},
                "已拿全两份": {item["query"] for item in _per_query(base).values()
                               if item["full_bridge"] > 0},
            }
            print(f"  分桶：未拿全 {len(buckets['未拿全两份'])} 条 / "
                  f"已拿全 {len(buckets['已拿全两份'])} 条")
            header = ("组", "档", "case", "R@10", "COV@10", "bridge", "full_bridge")
            print("  " + "  ".join(f"{cell:<12}" for cell in header))
            for label, report in reports.items():
                per_query = _per_query(report)
                for bucket, queries in buckets.items():
                    picked_cases = [row for row in report["per_case"] if row["query"] in queries]
                    picked = [item for query, item in per_query.items() if query in queries]
                    row = {
                        "scope": scope, "label": label, "bucket": bucket,
                        "cases": len(picked),
                        "recall": sum(item["recall@10"] for item in picked_cases) / len(picked_cases),
                        "coverage": sum(item["coverage@10"] for item in picked_cases) / len(picked_cases),
                        "bridge": sum(item["bridge"] for item in picked) / len(picked),
                        "full_bridge": sum(item["full_bridge"] for item in picked) / len(picked),
                    }
                    rows.append(row)
                    print("  " + "  ".join([
                        f"{label:<12}", f"{bucket:<12}", f"{row['cases']:<12}",
                        f"{row['recall'] * 100:5.1f}%", f"{row['coverage'] * 100:5.1f}%",
                        f"{row['bridge'] * 100:5.1f}%", f"{row['full_bridge'] * 100:5.1f}%"]))
            payload[scope] = {
                "degraded_equals_base": differences == 0,
                "metrics": {label: report["metrics"] for label, report in reports.items()},
                "crossdoc": {label: report["crossdoc"] for label, report in reports.items()},
            }

    payload["strata"] = rows
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写出：{path}")
    return 0


def _pool_total(payload: dict) -> dict:
    total = payload.get("total") if isinstance(payload, dict) else None
    return total if isinstance(total, dict) else {}


def _pool_verdict(total: dict) -> tuple[int, str]:
    """池内读数 → `(退出码, 一句话)`。三档语义见模块 docstring。"""
    queries = int(total.get("queries") or 0)
    span = max(int(total.get("on_span_proper") or 0), int(total.get("on_span_legacy") or 0))
    evidence = max(int(total.get("pool_proper") or 0), int(total.get("pool_legacy") or 0))
    hits = max(int(total.get("entity_hit_proper") or 0), int(total.get("entity_hit_legacy") or 0))
    if queries == 0:
        return 2, "MISSING：读数里一条问法都没有，这不是 0 条，是没测过"
    if span > 0:
        return 0, (f"OK：池内 {evidence} 条图证据，{span} 条落在标注区间"
                   f"（{span}/{evidence}）；指标不看这里，看 `groups` 与 `measure_graph_admission`")
    if evidence:
        return 1, (f"ZERO：池内 {evidence} 条图证据，落区间 0 条 —— 这是 id 错配的形状"
                   f"（建图与评测的正文口径不同 → 图边指向的行不在评测的 id_map 里）")
    if hits:
        return 1, (f"ZERO：{hits}/{queries} 条问法命中了图实体，却一条图证据都没出来 —— "
                   f"图里的边是断的（边指向另一个库，或语料换了没重灌）")
    return 1, (f"ZERO：{queries} 条问法一个图实体都没命中 —— 图与这批语料不对齐，"
               f"先 `scripts/ingest_graph_corpus.py --reset` 重灌再量")


def cmd_pool(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="measure_graph_verdict pool",
                                     description="池内图证据：不受 top-10 限制地量图精度")
    parser.add_argument("--pool", type=int, default=DEFAULT_POOL,
                        help=f"图路候选池深度（缺省 {DEFAULT_POOL}）")
    parser.add_argument("--json", metavar="PATH", help="读数落盘")
    parser.add_argument("--from-json", metavar="PATH",
                        help="不采集，直接判一份已落盘的读数（供反例用例喂合成输入）")
    parser.add_argument("--gate", action="store_true",
                        help="池内一条图证据都没落区间时非零退出（CI / 收尾用）")
    args = parser.parse_args(argv)

    if args.from_json:
        payload = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
        total = _pool_total(payload)
        code, line = _pool_verdict(total)
        print(json.dumps(total, ensure_ascii=False, indent=2))
        print(line)
        return code if args.gate else 0

    from app.knowledge import graph_search, graph_store

    if not graph_store.configured():
        line = ("MISSING：`MINDMAP_NEO4J_PASSWORD` 没配 —— 这不是「0 条图证据」，"
                "是图存储没接上（见 docs/NEO4J-LOCAL.md）")
        print(line)
        return 2 if args.gate else 0

    os.environ["MINDMAP_RERANK"] = "0"
    os.environ["MINDMAP_HYBRID_SEARCH"] = "0"
    for name in ("neo4j", "httpx", "app.knowledge.graph_store"):
        logging.getLogger(name).setLevel(logging.WARNING)

    materials, dataset = _dataset()
    rows: list[dict] = []
    saved_graph = os.environ.get("MINDMAP_GRAPH_SEARCH", "")
    try:
        with ev._id_space(materials, need_library=True) as id_map:
            for index, group in enumerate(dataset.crossdoc, 1):
                query = group["query"]
                per_material = group["per_material"]
                entry: dict = {"index": index, "query": query[:30]}
                os.environ["MINDMAP_GRAPH_SEARCH"] = "1"
                for mode in ("proper", "legacy"):
                    os.environ["MINDMAP_GRAPH_ENTITY_MODE"] = mode
                    names = graph_search.entities_in_query(query)
                    hits = graph_search.search_graph([], query, args.pool)
                    on_span = 0
                    blocks = []
                    for hit in hits:
                        fingerprint = id_map.get(hit.source_id, "")
                        if fingerprint not in per_material:
                            continue
                        blocks.append((fingerprint, hit.start, hit.end))
                        if ev.hit_is_relevant((hit.start, hit.end),
                                              ev._merge(per_material[fingerprint])):
                            on_span += 1
                    entry[mode] = {"names": names, "pool": len(hits),
                                   "on_target_span": on_span, "blocks": blocks}
                # 文本基线（A 组口径）该 query 落到区间的材料集合
                os.environ["MINDMAP_GRAPH_SEARCH"] = "0"
                baseline = search_parent([], query, DEPTH, library=True)
                strict = set()
                for hit in baseline:
                    fingerprint = id_map.get(hit.source_id, "")
                    if fingerprint in per_material and ev.hit_is_relevant(
                            (hit.start, hit.end), ev._merge(per_material[fingerprint])):
                        strict.add(fingerprint)
                entry["text_strict_materials"] = len(strict)
                entry["material_count"] = len(per_material)
                for mode in ("proper", "legacy"):
                    gained = {fingerprint
                              for fingerprint, start, end in entry[mode]["blocks"]
                              if ev.hit_is_relevant((start, end), ev._merge(per_material[fingerprint]))
                              and fingerprint not in strict}
                    entry[mode]["gain_materials"] = sorted(gained)
                entry["gain"] = max(len(entry["proper"]["gain_materials"]),
                                    len(entry["legacy"]["gain_materials"]))
                rows.append(entry)
    finally:
        os.environ["MINDMAP_GRAPH_SEARCH"] = saved_graph

    total = {
        "queries": len(rows),
        "entity_hit_proper": sum(1 for row in rows if row["proper"]["names"]),
        "entity_hit_legacy": sum(1 for row in rows if row["legacy"]["names"]),
        "pool_proper": sum(row["proper"]["pool"] for row in rows),
        "pool_legacy": sum(row["legacy"]["pool"] for row in rows),
        "on_span_proper": sum(row["proper"]["on_target_span"] for row in rows),
        "on_span_legacy": sum(row["legacy"]["on_target_span"] for row in rows),
        "gain_proper": sum(len(row["proper"]["gain_materials"]) for row in rows),
        "gain_legacy": sum(len(row["legacy"]["gain_materials"]) for row in rows),
    }
    print(json.dumps(total, ensure_ascii=False, indent=2))
    print("\n池内命中最多的前十组：")
    for row in sorted(rows, key=lambda item: -item["proper"]["pool"])[:10]:
        print(f"  #{row['index']:<3} 池 {row['proper']['pool']:>3} / 中 "
              f"{row['proper']['on_target_span']:>2} | 实体 {row['proper']['names']} "
              f"| {row['query']}")
    print("\n两种口径都一个实体都没命中的条数：",
          sum(1 for row in rows
              if not row["proper"]["names"] and not row["legacy"]["names"]))

    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"total": total, "rows": rows},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写出：{path}")

    code, line = _pool_verdict(total)
    print(line)
    return code if args.gate else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="图检索这一项的读数：四组 / 分层+变异 / 池内精度")
    parser.add_argument("part", choices=("groups", "strata", "pool"))
    known, rest = parser.parse_known_args(argv)
    if known.part == "groups":
        return cmd_groups(rest)
    if known.part == "strata":
        return cmd_strata(rest)
    return cmd_pool(rest)


if __name__ == "__main__":
    raise SystemExit(main())
