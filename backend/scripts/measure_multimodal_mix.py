"""跨模态对齐的评估：**结构判（机械可验）+ 人评抽样（10 条）**，不建模型判。

## 它量的是什么

"这个节点配的图对不对"有三条可能的路，这个脚本只做前两条里的第一条 + 抽样：

  1. **结构判**——图必须出自本次输入里的一份**图片材料**，且（更强的一档）必须与
     这个节点自己的 `source_refs` 同源。这是**机械可验**的：一次集合查表，不需要
     任何语义比较，结论只有"过/不过"。它防的是**张冠李戴**（模型把第一份材料的
     id 抄到每个 image 上）和**凭空编造**（`source_id` 根本不存在）。
     它防不住的只有一件事：图确实出自正确的那份材料，但**它讲的事与这个节点无关**。
  2. **人评抽样**——第 1 条防不住的那件事，只有人判得了。脚本按固定步长抽 10 条，
     输出一张待评表（`节点标题 + 详情 + alt + 材料文件名`），打在 markdown 里。
     为什么是 10 条：它是"能不能看出系统性错误"的最小样本量，而人评的边际成本
     全在"读上下文"，加量只加时间。10 条里错 3 条以上就该去改提示词，不是改脚本。
  3. **模型判（拿 label+detail 与 alt/OCR 文本比语义相似度）——不做。** 理由写在
     `docs/MULTIMODAL-MIX.md` 的第三节，最硬的一条是：**它没有基线**。这个仓库
     没有任何一份"人已经判过的配图对/错"的标注集，于是模型判输出的分数无法校准
     ——一个 0.62 到底是"还行"还是"明显错"没人知道。而结构判的判据是集合成员关系，
     对错是二值的，不需要校准。先有标注集，再谈模型判；顺序反了会得到一个
     看起来很科学、实际不可解释的数字。

## 用法

    python scripts/measure_multimodal_mix.py backend/data/maps.json
    python scripts/measure_multimodal_mix.py --json a.json --json b.json --human 10
    python scripts/measure_multimodal_mix.py --out report.md a.json

输入是**一份或多份 `MindMapContent` / `FishboneContent` / `FlowContent` 的 JSON**
（`app/export/service.to_json` 的产物，或 `/api/mindmaps/{id}` 应答里的 `content`）。
脚本不连库、不调模型、不读网络：喂什么就量什么，同一个文件跑两次结果逐字节相同。

退出码：结构判有违规时返回 1（可以当闸用），否则 0。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: 一条配图的判定。只有前两个是"错"，`external` 不在判据内（外部地址不依赖我们的
#: 来源体系，见 `contracts.mindmap.is_external_image_ref`）。
OK = "ok"                # 指回一份图片材料
OK_SOURCED = "ok_sourced"  # 指回一份图片材料，且该材料在这个节点的 source_refs 里
EXTERNAL = "external"    # http(s) 地址
DANGLING = "dangling"    # source_id 不在 source_usage 里
WRONG_KIND = "wrong_kind"  # 在 source_usage 里，但那份来源不是图片

#: 人评表的默认抽样条数。见模块 docstring 第 2 条。
HUMAN_SAMPLE = 10

#: `alt` 与 `detail` 在表格里各留多少字。表格是给人扫的：超过两行的单元格会让人
#: 放弃读它，而"放弃读"正是这条评估失效的方式。
CELL_CHARS = 80


@dataclass
class NodeImageRow:
    """一条配图 + 它的判定。`where` 是节点在图里的位置（一级分支 / 骨 / 阶段）。"""

    node_id: str
    label: str
    detail: str
    alt: str
    ref: str
    verdict: str
    source_name: str = ""


@dataclass
class DocumentReport:
    """一份导图的读数。"""

    path: str
    title: str
    nodes: int = 0
    image_sources: int = 0
    rows: list[NodeImageRow] = field(default_factory=list)

    @property
    def verdicts(self) -> dict[str, int]:
        tally: dict[str, int] = {}
        for row in self.rows:
            tally[row.verdict] = tally.get(row.verdict, 0) + 1
        return tally

    @property
    def violations(self) -> list[NodeImageRow]:
        return [row for row in self.rows if row.verdict in (DANGLING, WRONG_KIND)]


def _walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        children = current.get("children")
        if isinstance(children, list):
            stack.extend(child for child in children if isinstance(child, dict))


def _roots(content: dict[str, Any]) -> list[dict[str, Any]]:
    """三种形状的**顶层节点**：树一个根、鱼骨每根骨一个、流程每个阶段一个。

    配图挂在 `Node` 上，而三种形状共用这个类——所以这里只需要知道"从哪几个节点
    开始走"，不需要知道图型。
    """
    if isinstance(content.get("root"), dict):
        return [content["root"]]
    roots: list[dict[str, Any]] = []
    for key in ("bones", "stages"):
        items = content.get(key)
        if isinstance(items, list):
            roots.extend(item["root"] for item in items
                         if isinstance(item, dict) and isinstance(item.get("root"), dict))
    return roots


def _source_index(content: dict[str, Any]) -> dict[str, dict[str, Any]]:
    usage = content.get("source_usage")
    if not isinstance(usage, list):
        return {}
    return {item["source_id"]: item for item in usage
            if isinstance(item, dict) and isinstance(item.get("source_id"), str)}


def analyse(content: dict[str, Any], path: str = "") -> DocumentReport:
    """一份导图 → 结构判的读数。**纯函数**：同样的输入永远同样的输出。"""
    report = DocumentReport(path=path, title=str(content.get("title") or "（无标题）"))
    sources = _source_index(content)
    report.image_sources = sum(1 for item in sources.values() if item.get("kind") == "image")
    for root in _roots(content):
        for node in _walk(root):
            report.nodes += 1
            image = node.get("image")
            if not isinstance(image, dict):
                continue
            ref = image.get("ref")
            alt = image.get("alt")
            if not isinstance(ref, str) or not isinstance(alt, str):
                # 契约层不可能放过这种数据；真拿到了就当成悬空，而不是崩溃。
                ref, alt = str(ref or ""), str(alt or "")
            row = NodeImageRow(
                node_id=str(node.get("id") or ""),
                label=str(node.get("label") or ""),
                detail=str(node.get("detail") or ""),
                alt=alt, ref=ref, verdict=DANGLING,
            )
            if ref.lower().startswith(("http://", "https://")):
                row.verdict = EXTERNAL
                row.source_name = "（外部地址）"
            else:
                usage = sources.get(ref)
                if usage is None:
                    row.verdict = DANGLING
                elif usage.get("kind") != "image":
                    row.verdict = WRONG_KIND
                    row.source_name = str(usage.get("filename") or usage.get("kind"))
                else:
                    row.source_name = str(usage.get("filename") or ref)
                    sourced = {item.get("source_id")
                               for item in node.get("source_refs") or []
                               if isinstance(item, dict)}
                    row.verdict = OK_SOURCED if ref in sourced else OK
            report.rows.append(row)
    return report


def _cell(text: str) -> str:
    """表格单元格：折成一行、截断、把 `|` 换成 `/`（它会截断 markdown 表格）。"""
    folded = " ".join(text.split()).replace("|", "/")
    return folded if len(folded) <= CELL_CHARS else folded[:CELL_CHARS] + "…"


def _sample(rows: list[NodeImageRow], count: int) -> list[NodeImageRow]:
    """等步长抽样，**不做随机**：同一个输入两次跑出同一张表，人评才可复现。"""
    if count <= 0 or not rows:
        return []
    if len(rows) <= count:
        return list(rows)
    step = len(rows) / count
    return [rows[int(index * step)] for index in range(count)]


def render(reports: list[DocumentReport], *, human: int = HUMAN_SAMPLE) -> str:
    """读数 → markdown。四块：总量、结构判、违规明细、人评抽样表。"""
    lines: list[str] = ["# 跨模态对齐读数（结构判 + 人评抽样）", ""]
    lines.append("| 文件 | 标题 | 节点 | 图片材料 | 配图 | 结构判通过 | 违规 | 配图/材料 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for report in reports:
        tally = report.verdicts
        passed = tally.get(OK, 0) + tally.get(OK_SOURCED, 0) + tally.get(EXTERNAL, 0)
        bad = tally.get(DANGLING, 0) + tally.get(WRONG_KIND, 0)
        # **不是"覆盖率"**：一张图挂在两个节点上是契约允许的（同一张架构图可以同时
        # 解释两支），所以这个比值可以 >1。它回答的是"每份图片材料被用了几次"，
        # 0 才是"材料里有图但一个节点都没配"。
        cover = (f"{len(report.rows)}/{report.image_sources}"
                 if report.image_sources else "—（没有图片材料）")
        lines.append(
            f"| {report.path or '(stdin)'} | {_cell(report.title)} | {report.nodes} | "
            f"{report.image_sources} | {len(report.rows)} | {passed} | {bad} | {cover} |")
    lines.append("")

    total_rows = sum(len(report.rows) for report in reports)
    total_bad = sum(len(report.violations) for report in reports)
    lines.append("## 一、结构判（机械可验）")
    lines.append("")
    lines.append(
        f"配图共 {total_rows} 条，违规 {total_bad} 条。判据只有两条：`ref` 必须在"
        "`source_usage` 里，且那份来源的 `kind` 必须是 `image`。"
        "**这两条判不动「图讲的事和节点讲的事对不对」**——那是第二节的事。")
    lines.append("")
    if total_bad:
        lines.append("| 文件 | 节点 | 标题 | ref | 判定 |")
        lines.append("|---|---|---|---|---|")
        for report in reports:
            for row in report.violations:
                lines.append(f"| {report.path} | {row.node_id} | {_cell(row.label)} | "
                             f"{_cell(row.ref)} | {row.verdict} |")
        lines.append("")
    else:
        lines.append("没有违规：每一条配图都指回本次输入里的一份图片材料。")
        lines.append("")

    rows = [row for report in reports for row in _sample(report.rows, human)]
    lines.append(f"## 二、人评抽样（{len(rows)} 条）")
    lines.append("")
    if not rows:
        lines.append("这份图上没有任何配图，抽样表是空的——"
                     "**这不是「全部正确」，是「没有可评的对象」**。")
    else:
        lines.append("判据只有一句：**这张图讲的事，与这个节点讲的事是不是同一件？**")
        lines.append("每行填 `对` / `错` / `说不清`；`说不清` 也要记，它是提示词的边界。")
        lines.append("")
        lines.append("| # | 节点 | 详情 | 图（alt） | 材料 | 判定 |")
        lines.append("|---|---|---|---|---|---|")
        for index, row in enumerate(rows, start=1):
            lines.append(f"| {index} | {_cell(row.label)} | {_cell(row.detail)} | "
                         f"{_cell(row.alt)} | {_cell(row.source_name)} |  |")
    lines.append("")
    return "\n".join(lines) + "\n"


def _load(path: str) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    # `MapRecord` / `/api/mindmaps/{id}` 的外壳：`{id, version, content, …}`。
    inner = raw.get("content")
    if isinstance(inner, dict):
        return inner
    return raw


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="跨模态对齐：结构判 + 人评抽样")
    parser.add_argument("paths", nargs="*", help="一份或多份导图 JSON")
    parser.add_argument("--json", action="append", default=[], dest="extra",
                        help="同上（可重复；与位置参数等价）")
    parser.add_argument("--human", type=int, default=HUMAN_SAMPLE,
                        help=f"人评抽样条数（默认 {HUMAN_SAMPLE}）")
    parser.add_argument("--out", default="", help="把 markdown 写到这个文件；缺省打到 stdout")
    args = parser.parse_args(list(argv) if argv is not None else None)

    paths = [*args.paths, *args.extra]
    if not paths:
        parser.print_help()
        return 2
    reports = [analyse(_load(path), path) for path in paths]
    text = render(reports, human=args.human)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {args.out}")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)
    return 1 if any(report.violations for report in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
