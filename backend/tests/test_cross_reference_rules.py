"""跨分支关系线（`relations`）**已停用**：生成侧不再产出，画布也不再画。

2026-12 用户裁定去掉那些带「依据」的虚线。这个文件从"钉关系怎么写"改成钉停用之后
必须成立的六件事：

  1. 三段式的结构那一次 system 里**仍然有** `CROSS_REFERENCE_RULES`，而且在最末尾
     ——但它现在承担的是「别把同一件事写两遍」，不再是「怎么连线」；
  2. 那一份里**没有**关系写法的零件（`references` / `part_of` / `why` / 上限数），
     并且明确写着「不要输出 relations」；
  3. 两段式的 `GRAPH_RELATION_RULES` 同样改成「不要输出 relations」，且两份规则仍然
     互斥（两段式不追加第二份）；
  4. 模型**即使写了** `relations`（端点写标题也认），树里也是空的；
  5. 端点写错（dangling）不再让整张图判废——那条硬拒正是「先摘走再丢弃」要防的事；
  6. `data` 里不再有 `cross_reference` / `graph.relations` 这些字段，也不再有
     `CROSS_REFERENCE_DROPPED` / `CROSS_REFERENCE_AT_LIMIT` 两条诊断。

第 4、5 条是"改提示词"之外的第二道闸：提示词是请求，`_generate` 里那次 pop 是保证。
"""
from __future__ import annotations

import asyncio

from unittest.mock import patch

from app.agent import tools as tools_module
from app.agent.contracts import AgentRunRequest, RunBudget, RunContext, ToolCall
from app.agent.tools import (
    CROSS_REFERENCE_RULES,
    DETAIL_ONLY_PROMPT,
    GRAPH_RELATION_RULES,
    PLAN_PROMPT,
    build_registry,
)
from app.contracts.source import Source, SourceKind
from app.knowledge.graph_store import GraphEntity, GraphLink

TOPIC = "操作系统课程大纲"
BRANCHES = ("课程内容与模块", "学时分配", "考核方式")

MATERIAL = (
    "# 操作系统教学大纲\n\n"
    "## 课程内容与模块\n\n"
    "课程分六个部分：概述、进程管理、内存管理、文件系统、设备管理、并发与同步。"
    "概述讲操作系统的定义与作用，进程管理讲调度与通信，内存管理讲分页与虚拟内存，"
    "文件系统讲目录组织与磁盘分配，设备管理讲中断与驱动，并发与同步讲互斥与信号量。"
    "每一部分都配一次实验，实验要求在 Linux 上完成，报告里要写出观察到的时间与次数。"
    "内存管理部分按页表讲解地址转换，进程管理部分按状态图讲解切换，"
    "文件系统部分按 inode 讲解索引，设备管理部分按中断向量讲解响应。\n\n"
    "## 学时分配\n\n"
    "总学时 64，其中概述 4 学时、进程管理 12 学时、内存管理 12 学时，"
    "其余部分各 8 学时，考试 4 学时。学时按周排布，每周一次课，"
    "第 8 周做期中检查，第 16 周结课，结课后两周内安排补考。"
    "实验学时已经算在各部分里，不另加课时；补考只考期末同样的范围。\n\n"
    "## 考核方式\n\n"
    "平时成绩占 30%（作业与实验），期末考试占 70%，实验要求提交实验报告。"
    "作业迟交按每天 10% 扣分，实验报告缺一次扣 5 分，缺三次平时成绩不及格。"
    "期末卷面分低于 50 分时，总评直接按卷面判不及格，补考按同一口径计算。\n"
)


def _request(sources: list[Source] | None = None) -> AgentRunRequest:
    return AgentRunRequest(
        goal=TOPIC, intent="create", thinking_model="default",
        sources=sources or [],
        budget=RunBudget(max_model_calls=20, max_tool_calls=8, max_seconds=60.0,
                         max_output_tokens=8192, max_repairs=1),
    )


def _ctx(sources: list[Source] | None = None) -> RunContext:
    payload = sources or []
    return RunContext(
        request=_request(payload),
        sources_by_id={source.id: source for source in payload},
    )


def _material() -> Source:
    return Source(id="s-os", kind=SourceKind.document, status="parsed",
                  filename="操作系统教学大纲.md", text=MATERIAL)


def _node(node_id: str, label: str, children: list[dict] | None = None) -> dict:
    return {"id": node_id, "label": label, "detail": "", "children": children or []}


def _tree(relations: list[dict] | None = None) -> dict:
    tree = {
        "title": TOPIC,
        "root": _node("root", TOPIC, [
            _node("b1", BRANCHES[0], [
                _node("b1-1", "内存管理"), _node("b1-2", "文件系统")]),
            _node("b2", BRANCHES[1], [
                _node("b2-1", "内存管理 12 学时"), _node("b2-2", "总学时 64")]),
            _node("b3", BRANCHES[2], [_node("b3-1", "实验报告")]),
        ]),
    }
    if relations is not None:
        tree["relations"] = relations
    return tree


def _detail_answer() -> dict:
    text = ("这句说明写到八十个字以上，把这个要点是什么、怎么做、有什么条件与数字"
            "都讲清楚，这样第三段交出来的东西才符合长度目标，也才像一份真的说明。")
    ids = ["root", "b1", "b1-1", "b1-2", "b2", "b2-1", "b2-2", "b3", "b3-1"]
    return {node_id: text for node_id in ids}


def _chat(tree: dict, *, seen: list[tuple[str, str]] | None = None):
    async def chat(system: str, user: str, *, max_tokens=None, on_delta=None) -> dict:
        if seen is not None:
            seen.append((system, user))
        if system.startswith(PLAN_PROMPT):
            return {"branches": list(BRANCHES)}
        if system.startswith(DETAIL_ONLY_PROMPT):
            return _detail_answer()
        return tree
    return chat


def _run(ctx: RunContext, chat, *, arguments: dict | None = None):
    args = {"topic": TOPIC, "branches": 3}
    args |= arguments or {}
    registry = build_registry("create", has_sources=bool(ctx.request.sources),
                              has_library=False)
    with patch("app.agent.tools.chat_async", new=chat):
        return asyncio.run(registry.execute(
            ToolCall(call_id="c-gen", name="mindmap_generate", arguments=args), ctx))


def _structure_systems(seen: list[tuple[str, str]]) -> list[str]:
    return [system for system, _ in seen
            if not system.startswith(PLAN_PROMPT)
            and not system.startswith(DETAIL_ONLY_PROMPT)]


def _codes(result) -> list[str]:
    return [item["code"] for item in result.data["diagnostics"]]


# ---------------------------------------------------------------- 1. 规则在哪一段


def test_three_stage_structure_prompt_carries_the_merge_rules():
    """三段式的结构那一次：system 末尾仍是这一段（位置逻辑没有变）。"""
    seen: list[tuple[str, str]] = []
    result = _run(_ctx([_material()]), _chat(_tree(), seen=seen))

    assert result.ok, result.content
    systems = _structure_systems(seen)
    assert len(systems) == 1
    system = systems[0]
    assert CROSS_REFERENCE_RULES in system
    # 位置：紧挨输出位置的那一段。规则离输出越近，模型越会照做——这条位置逻辑
    # 与「关系怎么写」无关，换成「怎么合并」之后它照样成立。
    assert system.endswith(CROSS_REFERENCE_RULES)
    # 两份规则互斥：三段式不该收到图谱那一份。
    assert GRAPH_RELATION_RULES not in system


def test_the_merge_rule_describes_merging_not_a_relation_shape():
    """规则还在，但它说的是**合并**，不再给关系的形状。

    这一条是"删提示词"与"改提示词"的分界：整段删掉会让「别复制节点」失去落点
    （`_SKELETON_BODY` 的原话是"直接指向已有节点"，而指向的写法已经不存在了），
    所以留下的是那条行为规约，去掉的是输出形状。
    """
    assert "合并" in CROSS_REFERENCE_RULES
    assert "同一件事" in CROSS_REFERENCE_RULES
    # 关系统统不写：一句明确的话，而不是"可以写也可以不写"。
    assert "不要输出 `relations`" in CROSS_REFERENCE_RULES
    # 旧的写法零件一个都不该留：留着就是又给了模型一条会把自己炸掉的引线
    # （`_validate_relations` 对 dangling 是硬拒）。
    assert "references" not in CROSS_REFERENCE_RULES
    assert "part_of" not in CROSS_REFERENCE_RULES
    assert "confidence" not in CROSS_REFERENCE_RULES


def test_the_graph_rule_asks_for_no_relations_too():
    """两段式那份改成"不要输出 relations"。

    两处必须一起改：`_GRAPH_ASK_TAIL` 里那句「最后在 root 同级给出 relations 数组」
    与这一份是一对。只改一处时模型收到"必须给"与"不要给"两条相反的话，实测那种
    矛盾会把它推向"塞进 root"——而 `Node` 是 `extra="forbid"`，整图判废。
    """
    assert "不要输出 `relations`" in GRAPH_RELATION_RULES
    assert "depends_on" not in GRAPH_RELATION_RULES
    assert "confidence" not in GRAPH_RELATION_RULES


# ---------------------------------------------------------------- 2. 写了也不进树


def _graph_mode(monkeypatch) -> None:
    monkeypatch.setattr(tools_module, "graph_skeleton_enabled", lambda: True)
    entities = [GraphEntity(name=label, type="concept", degree=10 - index)
                for index, label in enumerate(BRANCHES)]
    links = [GraphLink(src=BRANCHES[0], dst=BRANCHES[1], relation="包含",
                       source_id="s-none", start=0, end=2, weight=1.0)]
    monkeypatch.setattr(tools_module.graph_store, "subgraph",
                        lambda **kwargs: (entities, links))


def test_relations_written_by_the_three_stage_path_are_dropped(monkeypatch):
    """模型不听话、真写了 relations：树里就是空的，而且**图照旧成立**。

    端点写**标题**也认（三段式的 id 是模型自己编的，它经常直接抄标题）——这是
    `_relations_from` 那套端点解析的活；现在它不用来收线，只用来保证"抄错的端点
    不会顺手把整棵树带走"。
    """
    relations = [{"source": "内存管理", "target": "内存管理 12 学时",
                  "kind": "references", "why": "学时分配表里的这一项就是内容里的那个模块"}]
    ctx = _ctx([_material()])
    result = _run(ctx, _chat(_tree(relations)))

    assert result.ok, result.content
    assert ctx.candidate.relations == []


def test_dangling_relations_do_not_kill_the_tree(monkeypatch):
    """端点写错不再判废：这正是"先摘走"那道 pop 存在的唯一理由。"""
    relations = [
        {"source": "b1-1", "target": "b2-1", "kind": "references", "why": "两处是同一件事"},
        {"source": "不存在的节点", "target": "b2-1", "kind": "part_of", "why": "写错了端点"},
        {"source": "b1-1", "target": "b2-2", "kind": "见第 3 章", "why": "kind 认不出"},
    ]
    ctx = _ctx([_material()])
    result = _run(ctx, _chat(_tree(relations)))

    assert result.ok, result.content
    assert ctx.candidate.relations == []


def test_graph_mode_also_drops_them(monkeypatch):
    """两段式：规则换成"不要写"，但模型写了也一样进不了树。"""
    _graph_mode(monkeypatch)
    two_stage = _tree([
        {"source": "b1-1", "target": "b2-1", "kind": "references",
         "why": "两处说的是同一个内存管理模块", "confidence": 0.8},
    ])
    seen: list[tuple[str, str]] = []
    ctx = _ctx()
    result = _run(ctx, _chat(two_stage, seen=seen))

    assert result.ok, result.content
    systems = _structure_systems(seen)
    assert systems, "两段式的结构调用没有发生"
    system = systems[0]
    assert GRAPH_RELATION_RULES in system
    assert CROSS_REFERENCE_RULES not in system
    assert ctx.candidate.relations == []


# ---------------------------------------------------------------- 3. data 与诊断


def test_no_relation_account_in_data():
    """`data` 里不再有关系账：恒为 0 的键会让"这次没写"与"这条路没有"看起来一样。"""
    relations = [{"source": "b1-1", "target": "b2-1", "kind": "references", "why": "同一件事"}]
    ctx = _ctx([_material()])
    result = _run(ctx, _chat(_tree(relations)))

    assert result.ok, result.content
    assert "cross_reference" not in result.data
    assert "graph" not in result.data


def test_no_relation_diagnostics():
    """三条关系诊断（DROPPED / AT_LIMIT / 收下账）都不该再出现：特性没有了，噪声也不该有。"""
    relations = [{"source": "b1-1", "target": "b2-1", "kind": "references", "why": "同一件事"}]
    ctx = _ctx([_material()])
    result = _run(ctx, _chat(_tree(relations)))

    codes = _codes(result)
    assert "CROSS_REFERENCE_DROPPED" not in codes
    assert "CROSS_REFERENCE_AT_LIMIT" not in codes
    assert "GRAPH_RELATION_DROPPED" not in codes
