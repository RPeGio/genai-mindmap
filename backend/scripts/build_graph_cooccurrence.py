"""离线建图：用**机械 n-gram 共现**代替 LLM 抽取，给图检索一条不依赖外部 API 的语料。

## 为什么需要这个脚本

`scripts/ingest_graph_corpus.py` 那条路要调 LLM（一份 `docs/PLAN.md` 就 110 块、
二十多万 token），而"图检索值不值得开"这件事的**对照实验只需要同一张图**：`--graph 0`
（不用图谱）/ `--graph 1` + `legacy`（泛称匹配）/ `--graph 1` + `proper`（专名匹配）
三组读数之间的差，与图是 LLM 建的还是规则建的无关。没有 LLM 凭证的机器（CI、换台
机器、凭证欠费）也能复现这张表，这一点比"图更接近生产"更重要。

## 它建出来的图与 LLM 图差在哪（别把它当等价物）

  - **实体**：块内通过 doc-freq 过滤的 2–6 字中文子串与 ≥4 字符的拉丁标识符。
    没有类型（`type` 落空串）、没有真正的语义关系。
  - **边**：同一块内两个实体 → 一条 `共现` 边，证据是那个块的区间。LLM 图给的是
    `依赖` / `包含` 这类关系，这里全部退化成一个词。
  - **偏袒方向是刻意的**：每块取实体时按 **doc-freq 降序**（常见的先进图），再把
    长度作为次序。也就是说泛称（`检索`、`方案`、`流程`）比专名更容易进图——这对
    `legacy` 口径（泛称匹配）**更有利**。若在这种图上 `proper` 仍然更好，那结论
    不是"我挑图挑出来的"。

## 用法

    python scripts/build_graph_cooccurrence.py --reset
    python scripts/build_graph_cooccurrence.py --report data/graph-cooccurrence.json

前置：`MINDMAP_NEO4J_*` 与 `MINDMAP_PG_DSN`（材料要先进 `library_sources`，
边上的 `source_id` 才能解回正文——见 `evaluate_retrieval.PERSIST_DB_ENV` 那条坑）。
"""
from __future__ import annotations

import argparse
import os
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.contracts.source import Source, SourceKind  # noqa: E402
from app.knowledge import graph_store, library  # noqa: E402
from app.knowledge.service import _chunk_spans  # noqa: E402

DOCS = ["AGENT_PLAN.md", "PLAN.md", "ARCHITECTURE.md", "RAG-DECISIONS.md"]
DOCS_DIR = BACKEND.parent / "docs"

MIN_CJK = 2
MAX_CJK = 6
MIN_LATIN = 4
MAX_LATIN = 40

#: 一个短语要出现在多少个**块**里才进图。下界挡"只在一处出现的偶发串"（那不是术语，
#: 是一条噪声边）；上界挡"几乎每块都有"的虚词串（`我们`、`这一`）。
MIN_DF = 2
MAX_DF_SHARE = 0.5

#: 每块最多留几个实体。12 个 → 最多 66 条边/块；再多就是块内的全连接噪声。
MAX_ENTITIES_PER_CHUNK = 12

#: 短语首尾不许是这些字：它们几乎只出现在功能词里，抽出来的一律不是术语。
EDGE_STOP = set("的了是在和与或把被对从这那有也就都而及等吗呢吧个上下中里外后前")

_LATIN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.\-/:]*")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


def _phrases(text: str) -> set[str]:
    """一个块里的候选短语（中文 2–6 字子串 + 拉丁标识符）。"""
    found: set[str] = set()
    for segment in _CJK_RUN.findall(text):
        for length in range(MIN_CJK, min(len(segment), MAX_CJK) + 1):
            for start in range(0, len(segment) - length + 1):
                phrase = segment[start:start + length]
                if phrase[0] in EDGE_STOP or phrase[-1] in EDGE_STOP:
                    continue
                found.add(phrase)
    for token in _LATIN_TOKEN.findall(text):
        if MIN_LATIN <= len(token) <= MAX_LATIN:
            found.add(graph_store.normalize_name(token))
    return found


def _doc_sources() -> list[tuple[Source, str]]:
    """`(来源, 持久 source_id)`。先 `library.ingest`——边上的 id 必须能解回正文。"""
    out: list[tuple[Source, str]] = []
    for name in DOCS:
        path = DOCS_DIR / name
        if not path.exists():
            continue
        source = Source(kind=SourceKind.markdown, filename=name,
                        text=path.read_text(encoding="utf-8"))
        out.append((source, library.ingest(source)))
    return out


def _count() -> int:
    """先数一遍再删。清空过的实例里这个数是 0，于是"要不要确认"能区分。"""
    with graph_store._session() as session:
        record = session.run(
            f"MATCH (n:{graph_store.ENTITY_LABEL}) RETURN count(n) AS n").single()
    return int(record["n"] if record else 0)


def _uri_is_local() -> bool:
    """只对本机图默认允许清空。

    2026-11-29 的教训：`tests/test_graph_neo4j.py` 的 fixture 只保护非 loopback，
    于是在本机这个**有真实数据**的实例上把 4285 实体 / 3655 边清成了 0。
    那条防线问的是"是不是远程"，而真正的风险是"这个实例里有没有别人要的东西"。
    """
    uri = (os.environ.get("MINDMAP_NEO4J_URI") or "").lower()
    return "127.0.0.1" in uri or "localhost" in uri or "://" not in uri


def _reset(*, confirmed: bool) -> int:
    existing = _count()
    if existing and not confirmed:
        print(
            f"这个图里有 {existing} 个实体，看起来不像空库。\n"
            f"  真要在 {os.environ.get('MINDMAP_NEO4J_URI', '(默认)')} 上清空，加 --yes。\n"
            "  不确认就是不动它。",
            file=sys.stderr,
        )
        return -1
    with graph_store._session() as session:
        record = session.run(
            f"MATCH (n:{graph_store.ENTITY_LABEL}) DETACH DELETE n "
            "RETURN count(n) AS removed").single()
    return int(record["removed"] if record else 0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="先清空整张图")
    parser.add_argument("--yes", action="store_true",
                        help="配合 --reset：跳过「这个实例里已有 N 个实体」的确认")
    parser.add_argument("--force-nonempty-nonlocal", action="store_true",
                        help="连非本机的图也允许清（默认只清 127.0.0.1/本机）")
    parser.add_argument("--report", default="", help="统计写到哪个 JSON")
    args = parser.parse_args()

    if not graph_store.configured():
        print("没配 MINDMAP_NEO4J_PASSWORD：图存储未配置")
        return 2
    if args.reset:
        if not _uri_is_local() and not args.force_nonempty_nonlocal:
            print("目标不是本机图（MINDMAP_NEO4J_URI）。要清远程图请加 "
                  "--force-nonempty-nonlocal，并且先想清楚谁在用那个库。",
                  file=sys.stderr)
            return 2
        removed = _reset(confirmed=args.yes)
        if removed < 0:
            return 2
        print(f"已清空图：{removed} 个节点")

    materials = _doc_sources()
    if not materials:
        print("没有材料：检查 docs/ 下的四份 md")
        return 2

    chunks: list[tuple[str, int, int, set[str]]] = []
    df: Counter[str] = Counter()
    for source, source_id in materials:
        text = source.text or ""
        for start, end in _chunk_spans(text):
            phrases = _phrases(text[start:end])
            chunks.append((source_id, start, end, phrases))
            df.update(phrases)

    total = len(chunks)
    allowed = {phrase for phrase, count in df.items()
               if count >= MIN_DF and count <= MAX_DF_SHARE * total}
    print(f"块 {total} / 候选短语 {len(df)} / 通过 doc-freq 过滤 {len(allowed)}")

    edges: list[graph_store.EdgeInput] = []
    linked: dict[str, set[str]] = defaultdict(set)
    for source_id, start, end, phrases in chunks:
        kept = sorted((p for p in phrases if p in allowed),
                      key=lambda p: (-df[p], -len(p), p))[:MAX_ENTITIES_PER_CHUNK]
        for index, left in enumerate(kept):
            for right in kept[index + 1:]:
                edges.append(graph_store.EdgeInput(
                    src=left, dst=right, relation="共现", source_id=source_id,
                    chunk_start=start, chunk_end=end))
                linked[source_id].add(left)
                linked[source_id].add(right)

    written = graph_store.add_edges_bulk(edges)
    lonely = sorted({p for p in allowed} - {name for names in linked.values() for name in names})
    for name in lonely:
        graph_store.upsert_entity(name, None)

    report = {
        "materials": [source.filename for source, _sid in materials],
        "source_ids": {source.filename: sid for source, sid in materials},
        "chunks": total,
        "phrases": len(df),
        "entities": len(allowed),
        "lonely_entities": len(lonely),
        "edges_planned": len(edges),
        "edges_written": written,
        "graph": graph_store.stats(),
        "df_top": df.most_common(40),
    }
    print(json.dumps({key: value for key, value in report.items() if key != "df_top"},
                     ensure_ascii=False, indent=2))
    if args.report:
        path = Path(args.report)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"报告已写入：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
