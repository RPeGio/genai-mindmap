"""合并语义（第 ③ 环）的单元判据：**恒等式、d 档的三态、以及 20 组 HTTP 用例盖不到的边角**。

`tests/test_concurrent_edits.py` 是从接口看这一环（20 组真并发、真落库）。这个文件从
`merge_tree` 本身看，因为有几条判据在 HTTP 层造不出来：

  - **`changed == applied + dropped`**（"无静默丢失"的唯一机械判据）：HTTP 层只看得见
    "两处都在"，看不见"我的改动一共几条、其中几条被丢了"。丢了一条却两边都没计数，
    在界面上与"合得很好"完全一样，只有这条恒等式能发现。
  - **不可解的形态**（我的新增挂在被删的父下、边的 id 撞车、两边搬到不同父）：它们在
    HTTP 那 20 组里各占一条，但断言只能检查"没崩"，检查不了"丢的是哪一条、记成了哪一类"。
  - **非树形状**：合并只对树实现。鱼骨与流程在这条路上必须**整批拒绝**，不能合一半。
  - **两处收敛**（`layout` 与 `pos` 的自洽）：它们只在"两边各自合法的树合到一起"时出现。

这些用了直接调 `merge_tree`，不连库、不发请求——所以它们比 HTTP 那 20 组快两个数量级，
可以穷举分支。
"""
from __future__ import annotations

import pytest

from app.contracts.mindmap import (
    Edge,
    FishboneContent,
    LayoutKind,
    MindMapContent,
    Node,
    Position,
)
from app.contracts.source import SourceKind, SourceRef
from app.mindmaps.merge import MergeFailed, merge_tree

#: 默认树：三层。只有两层时"移动一支"与"删一支"在合并里长得一样。
DEFAULT: list[tuple] = [
    ("b1", "分支一", [("g1", "孙一", [])]),
    ("b2", "分支二", []),
]

#: 三个一级分支，专门给"顺序"那一批用例（两个孩子只有两种排列，撞不开）。
THREE: list[tuple] = [
    ("b1", "分支一", [("g1", "孙一", [])]),
    ("b2", "分支二", []),
    ("b3", "分支三", []),
]

SOURCE_KIND = next(iter(SourceKind)).value


# ---------------------------------------------------------------- 构造


def _node(triple: tuple) -> dict:
    node_id, label, children = triple
    return {"id": node_id, "label": label, "children": [_node(child) for child in children]}


def _tree(items: list[tuple] | None = None, *, title: str = "共享的图", **top) -> MindMapContent:
    data = {"title": title,
            "root": _node(("r", title, DEFAULT if items is None else items))}
    data.update(top)
    return MindMapContent.model_validate(data)


def _copy(content: MindMapContent) -> MindMapContent:
    return content.model_copy(deep=True)


def _find(content: MindMapContent, node_id: str) -> Node | None:
    stack = [content.root]
    while stack:
        current = stack.pop()
        if current.id == node_id:
            return current
        stack.extend(current.children)
    return None


def _parent(content: MindMapContent, node_id: str) -> Node | None:
    stack = [content.root]
    while stack:
        current = stack.pop()
        for child in current.children:
            if child.id == node_id:
                return current
            stack.append(child)
    return None


def _set(content: MindMapContent, node_id: str, **fields) -> MindMapContent:
    node = _find(content, node_id)
    assert node is not None, f"{node_id} 不在树里"
    for name, value in fields.items():
        setattr(node, name, value)
    return content


def _add(content: MindMapContent, parent_id: str, node_id: str, label: str,
         index: int | None = None) -> MindMapContent:
    parent = _find(content, parent_id)
    assert parent is not None
    children = list(parent.children)
    children.insert(len(children) if index is None else index,
                    Node(id=node_id, label=label, children=[]))
    parent.children = children
    return content


def _drop(content: MindMapContent, node_id: str) -> MindMapContent:
    parent = _parent(content, node_id)
    assert parent is not None, f"{node_id} 没有父节点（根删不掉）"
    parent.children = [child for child in parent.children if child.id != node_id]
    return content


def _move_node(content: MindMapContent, node_id: str, new_parent_id: str,
               index: int | None = None) -> MindMapContent:
    node = _find(content, node_id)
    old_parent = _parent(content, node_id)
    assert node is not None and old_parent is not None
    old_parent.children = [child for child in old_parent.children if child.id != node_id]
    target = _find(content, new_parent_id)
    assert target is not None
    children = list(target.children)
    children.insert(len(children) if index is None else index, node)
    target.children = children
    return content


def _order(content: MindMapContent, parent_id: str, order: list[str]) -> MindMapContent:
    parent = _find(content, parent_id)
    assert parent is not None
    by_id = {child.id: child for child in parent.children}
    parent.children = [by_id[node_id] for node_id in order]
    return content


def _usage(source_id: str) -> dict:
    return {"source_id": source_id, "kind": SOURCE_KIND, "char_count": 10}


def _edge(edge_id: str, source: str, target: str, label: str | None = None) -> Edge:
    return Edge(id=edge_id, source=source, target=target, label=label)


def _merge(base: MindMapContent, mine: MindMapContent, server: MindMapContent):
    return merge_tree(base, mine, server, base_version=1, server_version=2)


def _assert_ledger(report) -> None:
    """`changed == applied + dropped`。**这一环唯一的机械判据**，每个用例都过一遍。

    对不上就说明有一条改动既没落地、也没被记成冲突——那正是"静默丢失"。
    """
    assert report.changed == report.applied + report.dropped, (
        f"账不平：changed={report.changed} applied={report.applied} "
        f"dropped={report.dropped}（差额就是静默丢掉的那几条）")
    assert (report.base_version, report.server_version, report.result_version) == (1, 2, 3)


# ---------------------------------------------------------------- 三态


def test_edits_on_different_fields_both_survive():
    """d 档的核心：同一节点、不同字段，两处都在，且**没有冲突**（不是"记一条冲突但保住"）。"""
    base = _tree()
    mine = _set(_copy(base), "b1", label="A 改的标题")
    server = _set(_copy(base), "b1", detail="B 写的说明")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "b1").label == "A 改的标题"
    assert _find(merged, "b1").detail == "B 写的说明"
    assert report.conflicts == []
    _assert_ledger(report)


def test_the_same_field_twice_keeps_the_later_writer_and_says_so():
    """同一字段两边都改：只有一处能活（LWW = 本次请求），另一处**必须在冲突记录里**。

    这一档是 d 档唯一做不到"两处都在"的地方。判据于是从"都在"换成"不静默"：
    `lost` 里有对方那个值。
    """
    base = _tree()
    mine = _set(_copy(base), "b1", label="A 的版本")
    server = _set(_copy(base), "b1", label="B 的版本")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "b1").label == "A 的版本", "后写者（本次请求）应该赢"
    assert len(report.conflicts) == 1
    conflict = report.conflicts[0]
    assert (conflict.kind, conflict.node_id, conflict.field) == ("field", "b1", "label")
    assert conflict.kept == "A 的版本"
    assert conflict.lost == "B 的版本", "对方那一处必须能读回来，否则就是静默丢失"
    assert report.dropped == 0, "我的改动落地了，丢的是对方的"
    _assert_ledger(report)


def test_both_sides_adding_a_child_keeps_both():
    """同父下各加一个：两个新节点都在。锚点法不该把对方的新节点挤掉。"""
    base = _tree()
    mine = _add(_copy(base), "b1", "a1", "A 的子")
    server = _add(_copy(base), "b1", "b1x", "B 的子")

    merged, report = _merge(base, mine, server)

    assert {child.id for child in _find(merged, "b1").children} == {"g1", "a1", "b1x"}
    assert report.conflicts == []
    _assert_ledger(report)


def test_a_new_child_lands_right_after_its_anchor():
    """锚点插入：我新节点挂的位置，是"我原来的前一个兄弟"之后——不是末尾。

    这一条与"两个新节点都在"是两件事：都在但顺序错了，用户看到的是"我明明插在第一行，
    它跑到最后去了"。锚点法是唯一能在对方已经插入之后仍然表达"我原来在哪儿"的做法。
    """
    base = _tree()
    mine = _add(_copy(base), "b1", "a1", "A 的子", index=0)
    server = _add(_copy(base), "b1", "b1x", "B 的子")

    merged, report = _merge(base, mine, server)

    order = [child.id for child in _find(merged, "b1").children]
    assert order[0] == "a1", f"我的新节点该在最前（我插在 index 0）：{order}"
    assert {"b1x", "g1"} <= set(order)
    _assert_ledger(report)


def test_the_same_new_id_from_both_sides_is_not_overwritten():
    """两边用了同一个新 id：**不覆盖**（一棵树上两个节点共用一个 id 是坏数据），记 `structure`。"""
    base = _tree()
    mine = _add(_copy(base), "b2", "x", "A 的新节点")
    server = _add(_copy(base), "b2", "x", "B 的新节点")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "x").label == "B 的新节点", "对方先占了这个 id，不覆盖"
    assert [conflict.kind for conflict in report.conflicts] == ["structure"]
    assert report.dropped == 1
    assert report.conflicts[0].lost == "A 的新节点"
    _assert_ledger(report)


# ---------------------------------------------------------------- 不可解的形态


def test_my_new_node_under_a_deleted_parent_is_reported_as_orphan():
    """我的新增挂在被删的父下面：树上没有位置 → 丢，且记 `orphan`（不许静默）。"""
    base = _tree()
    mine = _add(_copy(base), "b2", "b2x", "B 的新支")
    server = _drop(_copy(base), "b2")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "b2") is None
    assert _find(merged, "b2x") is None
    assert [conflict.kind for conflict in report.conflicts] == ["orphan"]
    assert report.dropped == 1
    assert report.conflicts[0].node_id == "b2x"
    assert "B 的新支" in report.conflicts[0].lost
    _assert_ledger(report)


def test_deleting_a_node_the_other_side_just_edited_still_deletes_but_says_what():
    """我删掉对方刚改过的节点：删除是意图，仍然删——但必须说清"被删掉的那一处改了什么"。"""
    base = _tree()
    mine = _drop(_copy(base), "b1")
    server = _set(_copy(base), "b1", label="B 刚改的")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "b1") is None
    removed = [conflict for conflict in report.conflicts if conflict.kind == "removed"]
    assert len(removed) == 1
    assert "B 刚改的" in removed[0].lost
    assert report.dropped == 0, "我的删除落地了"
    _assert_ledger(report)


def test_deleting_a_branch_the_other_side_extended_reports_the_orphans():
    """我删的子树里含着对方刚新增的节点：一并删，但记 `orphan` 说清丢了哪几个。"""
    base = _tree()
    mine = _drop(_copy(base), "b1")
    server = _add(_copy(base), "b1", "b1x", "B 刚加的")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "b1") is None
    assert _find(merged, "b1x") is None
    orphan = [conflict for conflict in report.conflicts if conflict.kind == "orphan"]
    assert len(orphan) == 1
    assert "b1x" in orphan[0].lost
    _assert_ledger(report)


def test_two_different_moves_keep_the_other_side_and_record_it():
    """两边搬到不同的父：保留对方那一处（我的能重做，对方的被覆盖他不会知道）。"""
    base = _tree(THREE)
    mine = _move_node(_copy(base), "b1", "b2")
    server = _move_node(_copy(base), "b1", "b3")

    merged, report = _merge(base, mine, server)

    assert [child.id for child in _find(merged, "b3").children] == ["b1"], "保留对方搬去的父"
    assert _find(merged, "b2").children == []
    assert [conflict.kind for conflict in report.conflicts] == ["move"]
    assert report.dropped == 1
    _assert_ledger(report)


def test_moving_a_node_the_other_side_deleted_is_reported():
    """我要搬的节点被对方删了：搬家落地不了，记 `move`。"""
    base = _tree(THREE)
    mine = _move_node(_copy(base), "b1", "b2")
    server = _drop(_copy(base), "b1")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "b1") is None
    assert [conflict.kind for conflict in report.conflicts] == ["move"]
    assert report.dropped == 1
    _assert_ledger(report)


def test_editing_a_node_the_other_side_deleted_is_reported():
    """我改的节点被对方删了：那一处字段改动落不了地，记 `removed` 并带上我写的值。"""
    base = _tree()
    mine = _set(_copy(base), "b1", label="我改的", detail="我写的说明")
    server = _drop(_copy(base), "b1")

    merged, report = _merge(base, mine, server)

    assert _find(merged, "b1") is None
    assert [conflict.kind for conflict in report.conflicts] == ["removed"]
    assert report.dropped == 1, "一个节点的多处字段改动算一条（与删除/新增同一条口径）"
    assert "我改的" in report.conflicts[0].lost
    _assert_ledger(report)


# ---------------------------------------------------------------- 顺序


def test_only_my_reorder_is_applied_when_the_other_side_left_order_alone():
    """对方没动顺序 → 应用我的重排，且不报冲突。"""
    base = _tree(THREE)
    mine = _order(_copy(base), "r", ["b3", "b1", "b2"])
    server = _set(_copy(base), "b2", label="B 改的")

    merged, report = _merge(base, mine, server)

    assert [child.id for child in merged.root.children] == ["b3", "b1", "b2"]
    assert _find(merged, "b2").label == "B 改的"
    assert [conflict.kind for conflict in report.conflicts] == []
    _assert_ledger(report)


def test_two_reorders_keep_the_other_side_and_record_it():
    """两边都重排：保留对方那一份。顺序冲突在界面上看不出来，保守的一边赢。"""
    base = _tree(THREE)
    mine = _order(_copy(base), "r", ["b3", "b2", "b1"])
    server = _order(_copy(base), "r", ["b2", "b1", "b3"])

    merged, report = _merge(base, mine, server)

    assert [child.id for child in merged.root.children] == ["b2", "b1", "b3"]
    assert [conflict.kind for conflict in report.conflicts] == ["order"]
    assert report.dropped == 1
    _assert_ledger(report)


def test_a_new_child_does_not_get_pushed_around_by_my_reorder():
    """我重排 + 对方新加了一个孩子：**对方的新节点留在它原来的位置**（它的前一个兄弟之后）。"""
    base = _tree(THREE)
    mine = _order(_copy(base), "r", ["b3", "b2", "b1"])
    server = _add(_copy(base), "r", "b4", "B 新加的")

    merged, report = _merge(base, mine, server)

    order = [child.id for child in merged.root.children]
    assert order == ["b3", "b4", "b2", "b1"], f"b4 该锚在它的前一个兄弟（b3）之后：{order}"
    _assert_ledger(report)


# ---------------------------------------------------------------- 边、关系、来源


def test_an_edge_id_collision_is_dropped_and_reported():
    """边的 id 撞车：不覆盖，记 `edge`。"""
    base = _tree()
    mine = _copy(base)
    mine.edges = [_edge("e1", "b1", "b2", "是")]
    server = _copy(base)
    server.edges = [_edge("e1", "b1", "b2", "否")]

    merged, report = _merge(base, mine, server)

    assert [edge.label for edge in merged.edges] == ["否"]
    assert [conflict.kind for conflict in report.conflicts] == ["edge"]
    assert report.dropped == 1
    _assert_ledger(report)


def test_an_edge_whose_endpoint_was_deleted_is_dropped():
    """边的端点被对方删了：这条边没有位置，记 `edge`（而不是写一条悬空的边让整树 422）。"""
    base = _tree()
    mine = _copy(base)
    mine.edges = [_edge("e1", "b1", "b2")]
    server = _drop(_copy(base), "b2")

    merged, report = _merge(base, mine, server)

    assert merged.edges == []
    assert [conflict.kind for conflict in report.conflicts] == ["edge"]
    assert report.dropped == 1
    _assert_ledger(report)


def test_deleting_a_node_takes_its_edges_with_it():
    """我删节点时，打在它身上的边一起清——与 `ops._apply_remove` 同一条判据。"""
    base = _tree()
    base.edges = [_edge("e1", "b1", "b2")]
    mine = _drop(_copy(base), "b2")
    server = _set(_copy(base), "b1", label="B 改的")

    merged, report = _merge(base, mine, server)

    assert merged.edges == [], "被删节点身上的边必须一起清，否则整树校验会 422"
    _assert_ledger(report)


def test_source_usage_is_a_union_not_a_lww():
    """来源摘要取并集：两边各自带了引用与它的来源摘要，按字段覆盖会让其中一条悬空。

    这一档不是"更宽容"，是唯一能过契约校验的答案——`_scan_tree` 要求每条 `source_refs`
    的 `source_id` 都出现在 `source_usage` 里。
    """
    base = _tree(source_usage=[_usage("s1")])
    usage = type(base.source_usage[0])
    mine = _copy(base)
    mine.source_usage = [item.model_copy() for item in base.source_usage] + [
        usage.model_validate(_usage("s2"))]
    _find(mine, "b1").source_refs = [SourceRef(source_id="s2")]
    server = _copy(base)
    server.source_usage = [item.model_copy() for item in base.source_usage] + [
        usage.model_validate(_usage("s3"))]
    _find(server, "b2").source_refs = [SourceRef(source_id="s3")]

    merged, report = _merge(base, mine, server)

    assert [item.source_id for item in merged.source_usage] == ["s1", "s2", "s3"]
    _assert_ledger(report)


# ---------------------------------------------------------------- 边界


def test_a_fishbone_is_rejected_whole():
    """鱼骨（非树）→ `MergeFailed`。**不做半套合并**：那是"合并成功"的假话。"""
    base = _tree()
    fishbone = FishboneContent.model_validate({
        "diagram_type": "fishbone", "title": "报销慢", "problem": "为什么报销要 11 天",
        "bones": [{"category": "人", "root": {"id": "f1", "label": "审批人不在",
                                              "children": []}}]})

    with pytest.raises(MergeFailed):
        _merge(base, fishbone, base)  # type: ignore[arg-type]


def test_a_layout_without_positions_falls_back_to_tree():
    """我删掉了对方刚摆过的那一格 → `manual` 收回 `tree`，并记一条 `top`。

    触发条件（`_settle_layout` 的 docstring 逐条写着）：`base` 是 `tree`、对方摆了第一格
    把档位提到 `manual`、我同时删掉了那个被摆过的节点。三态合并里"我没改 `layout`"，
    所以它保持对方的 `manual`，而坐标随着节点一起没了。
    """
    base = _tree()
    mine = _drop(_copy(base), "b1")
    server = _copy(base)
    server.layout = LayoutKind.manual
    _set(server, "b1", pos=Position(x=10.0, y=20.0))

    merged, report = _merge(base, mine, server)

    assert merged.layout.value == "tree"
    # 两条记录：对方在 `pos` 上刚改过（`removed`，说清被删掉的是什么）、以及档位收敛。
    assert [(conflict.kind, conflict.field) for conflict in report.conflicts] == [
        ("removed", "pos"), ("top", "layout")]
    _assert_ledger(report)


def test_a_layout_rises_to_manual_when_positions_survive_my_edit():
    """反过来那一半：我删掉了原档位带来坐标的那个节点，对方 meanwhile 摆了另一格。

    三态合并取我的 `tree`（我删了唯一带坐标的节点，所以我自己那一份必须是 `tree`），
    而坐标还在——不升回 `manual`，那些格子下次换布局就被当成"算出来的"丢掉。
    """
    base = _tree()
    base.layout = LayoutKind.manual
    _set(base, "b1", pos=Position(x=10.0, y=20.0))
    mine = _drop(_copy(base), "b1")
    mine.layout = LayoutKind.tree  # 删掉唯一带坐标的节点之后，我这一份必须是 tree
    server = _set(_copy(base), "b2", pos=Position(x=-5.0, y=8.0))

    merged, report = _merge(base, mine, server)

    assert merged.layout.value == "manual"
    assert _find(merged, "b1") is None
    assert _find(merged, "b2").pos == Position(x=-5.0, y=8.0)
    assert [(conflict.kind, conflict.field) for conflict in report.conflicts] == [
        ("top", "layout")]
    _assert_ledger(report)


def test_merge_does_not_touch_its_inputs():
    """三个入参一个字节都不许动：调用方还拿着 `mine` 去算事件、拿着 `base` 当快照。"""
    base = _tree()
    mine = _set(_copy(base), "b1", label="A 改的标题")
    server = _set(_copy(base), "b1", detail="B 写的说明")
    before = [content.model_dump() for content in (base, mine, server)]

    merged, _ = _merge(base, mine, server)
    _set(merged, "b1", label="合并之后再改一下结果")

    assert [content.model_dump() for content in (base, mine, server)] == before


def test_the_note_says_whether_anything_needs_attention():
    """回执上那句人话必须能分开说两件事：有没有冲突、有没有丢。界面直接显示它。"""
    base = _tree()
    _, quiet_report = _merge(base, _set(_copy(base), "b1", label="A 改的"), _copy(base))
    assert "不重叠" in quiet_report.note

    _, loud_report = _merge(base, _set(_copy(base), "b1", label="A 的"),
                            _set(_copy(base), "b1", label="B 的"))
    assert "看一眼" in loud_report.note
