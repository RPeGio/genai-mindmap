#!/usr/bin/env python
"""翻译落地读数：一张图译完之后，`node_translations` 里到底留下了什么。

## 它回答的那个问题

`docs/SCOPE.md` §3.2 给了三样判据（语言检测 / 术语表 / 双语存储），并附了一组真跑
读数（80 节点、术语全遵守、标识符零改写）。那组数字此前只存在于文档里——**没有一条
命令能把它重算出来**。这个脚本就是那条命令：

    cd backend
    python scripts/measure_translate.py                 # 挑译文最多的那张图
    python scripts/measure_translate.py --map-id X --lang en
    python scripts/measure_translate.py --list          # 只列有哪些 (图, 语言) 有译文

## 它读的是**真库**，不建临时库、不调模型、不花钱

与 `export_training_samples.py` 同一个姿态：这里量的是"这个库里真实发生过什么"，
换个空库就永远是 0 条。库由 `MINDMAP_PG_DSN` 指定（与后端同一条）。**它只 SELECT。**

## 四个读数各自对应哪条判据

  - `已译 / 节点`：双语存储有没有落地（缺行就是 missing，幂等自愈）。
  - `stale`：`source_hash` 与当前源文案对得上没有。**读时算，不落库**——这个脚本
    也现算，所以它读出来的数与界面右上角那个"过期 N 条"是同一个口径。
  - `术语漏用`：源文案里出现了术语表的源词、而译文里没有规定译法的那几条
    （`app/translate/glossary.py::missed_terms`，子串、大小写不敏感）。
  - `标识符被改写`：`Node.js` / `mind_map` / `v2.1` 这类标识符形状的 token 有没有
    逐字留在译文里（`app/translate/service.py` 的 `_IDENT_TOKEN`，与译后校验同一
    条正则）。它是"只译不改写"那条约束唯一机械可验的一半。

## 它不做什么

**不判译得好不好。** 术语漏用与标识符改写都是机械判据，它们能回答"这个字符串还在
不在"，回答不了"这句译文读起来对不对"——后者是人评，不是这个脚本能冒充的。
"""
from __future__ import annotations

import argparse
import os
import sys
from contextlib import closing

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.agent.shapes import iter_nodes  # noqa: E402
from app.mindmaps import repository as map_repository  # noqa: E402
from app.translate import detect as detect_module  # noqa: E402
from app.translate import glossary as glossary_module  # noqa: E402
from app.translate import service, store  # noqa: E402


def _pairs() -> list[tuple[str, str, int]]:
    """有哪些 `(map_id, lang)` 有译文，各多少条，按条数降序。"""
    with closing(map_repository.connect()) as conn, conn:
        rows = conn.execute(
            """SELECT map_id, lang, count(*) AS n FROM node_translations
                GROUP BY map_id, lang ORDER BY n DESC, map_id, lang""").fetchall()
    return [(row["map_id"], row["lang"], int(row["n"])) for row in rows]


def _close_pool() -> None:
    """退出前关池。理由与 `export_training_samples.py::_close_pool` 相同。"""
    from app.db import pool as pool_module

    pool_module.close_pool()


def measure(map_id: str, lang: str, *, show_rows: int) -> None:
    """打一张图的译文读数。**恒返回 0 的退出码**：这里的数是读数，不是闸门。

    判"能不能对外写"是人的事（`docs/DELIVERY-STATUS.md` 那张表），这个脚本只负责让
    那句判词背后有一条能重跑的命令。
    """
    view = service.view(map_id, lang)
    record = map_repository.get_map(map_id)
    stored = store.load_translations(map_id, lang)
    terms = store.load_glossary(map_id, lang)
    nodes = list(iter_nodes(record.content))
    print(f"图 {map_id} / 语言 {lang}（{view.lang_label}）/ 图版本 {view.map_version}")
    print(f"节点 {view.total} / 已译 {view.translated} / stale {view.stale} / "
          f"missing {view.missing} / 术语表 {len(terms)} 条")

    rewritten: list[tuple[str, str]] = []
    missed: list[tuple[str, list[str]]] = []
    scripts: dict[str, int] = {}
    low_confidence = 0
    for node in nodes:
        text = f"{node.label} {node.detail or ''}".strip()
        _script, detected, confidence, _alternatives = detect_module.detect(text)
        scripts[detected] = scripts.get(detected, 0) + 1
        if not detect_module.is_confident(confidence):
            low_confidence += 1
        row = stored.get(node.id)
        if row is None:
            continue
        translated = f"{row.label} {row.detail or ''}"
        for token in service._kept_tokens(node.label):
            if token not in translated:
                rewritten.append((node.id, token))
        hit = glossary_module.missed_terms(text, row.label, terms)
        if hit:
            missed.append((node.id, hit))

    print(f"标识符被改写 {len(rewritten)} 个 / 术语漏用 {len(missed)} 条")
    print("语言检测：" + " ".join(f"{k} {v}" for k, v in sorted(scripts.items()))
          + f"（低置信 {low_confidence} 条）")
    if show_rows and stored:
        print("样例（前 %d 条）:" % min(show_rows, len(stored)))
        by_id = {node.id: node for node in nodes}
        for node_id in sorted(stored)[:show_rows]:
            source = by_id.get(node_id)
            source_label = source.label if source else "（节点已删除）"
            print(f"  {source_label}  →  {stored[node_id].label}")
    for node_id, token in rewritten[:show_rows]:
        print(f"  改写：[{node_id}] {token}")
    for node_id, hit in missed[:show_rows]:
        print(f"  漏用：[{node_id}] {'、'.join(hit)}")
    return len(rewritten) + len(missed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="译文落地读数（只读真库，不调模型）")
    parser.add_argument("--map-id", default="", help="导图 id（缺省取译文最多的那张）")
    parser.add_argument("--lang", default="", help="目标语言（缺省取该图条数最多的语言）")
    parser.add_argument("--list", action="store_true", help="只列出有译文的 (图, 语言)")
    parser.add_argument("--rows", type=int, default=6, help="样例条数（缺省 6，0=不打印）")
    args = parser.parse_args(argv)

    pairs = _pairs()
    if args.list:
        if not pairs:
            print("没有任何译文行（node_translations 是空的）")
        for map_id, lang, count in pairs:
            print(f"{map_id}\t{lang}\t{count}")
        _close_pool()
        return 0
    if not pairs:
        print("没有任何译文行：这张库还没落过译文（不是 0 违规，是没测过）")
        _close_pool()
        return 0

    map_id, lang = args.map_id, args.lang
    if not map_id:
        map_id = pairs[0][0]
    if not lang:
        lang = next((row[1] for row in pairs if row[0] == map_id), pairs[0][1])
    measure(map_id, lang, show_rows=args.rows)
    _close_pool()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
