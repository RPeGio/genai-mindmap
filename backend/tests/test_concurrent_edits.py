"""协作五环第 ③ 环的对照集：**20 组并发编辑，先跑出现状，再实现合并**。

## 判据（`docs/SCOPE.md` §3.1.2 定的那一条，一个字没改）

    两名客户端同时改同一张图 → 合并后两处改动都在、版本单调、无静默丢失。

它的**唯一自变量是「同时」**。①②④ 三环做完了而这一环没做时，两个人能各保存一次
（第 ② 环把 403 改成了成员判据），但先后仍由乐观锁裁决：第二个人的 `PUT` 拿一个
旧 `version`，服务端返回 409，界面上弹出"覆盖 / 放弃 / 另存"——那是**人肉合并**。
多用户成立，协作不成立。

## 实验形状：用两次 `PUT` 造出「同时」，不需要长连接

两个人手里是**同一个 base 版本**（都从 `version=1` 打开），各自改一处，然后各发一次
`PUT`。这不依赖 WebSocket：只要两个请求**携带同一个 `version`**，"同时"在数据上就
已经成立了——服务端收到的第二个请求一定基于一个已经过期的版本，那正是要合并的那一刻。
两个线程 + 一个 `Barrier` 只是让两条请求在传输层也尽量重叠（真并发的顺序由 DB 的
`UPDATE ... WHERE version = ?` 决定，不靠线程调度）。

## 20 组怎么选：覆盖"重叠"的四种形态

| 形态 | 例子 | 期望 |
|---|---|---|
| 同一节点、**不同字段** | A 改 label，B 改 detail | 两处都在（这是 d 档语义的核心用例） |
| **不同节点**（同父 / 不同父） | A 改 b1，B 改 b2 | 两处都在 |
| 同父下的**结构**并发 | A 加 x，B 加 y（同父不同锚点） | 两个新节点都在 |
| 同一字段**都改** | A 改 label，B 也改 label | **只有一处能活**（LWW），另一处必须落在冲突记录里 |

前三类共 17 组，第 4 类 3 组。第 4 类是这一环**唯一做不到「两处都在」**的地方，
而它必须做到的是「不静默」——所以那 3 组的断言是"冲突被记下来"，不是"两处都在"。
把这条差异写成两张期望表，而不是调低全部断言，是为了让读数能分开报：
「17 组两处都在」与「3 组冲突被记」是两句不同的话。

## 现状基线（实现合并之前实测）

    能合：0 / 20        第二个人 409：20 / 20        最终版本停在 base+1：20 / 20

这条读数就是"③ 没做"的定义——它不是"没实现"，是**能测**。
"""
from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Sequence
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app

PASSWORD = "password123"

#: 实现合并之前，这个文件里的每一条都以 `xfail(strict=True)` 跑。
#:
#: `strict=True` 是这条标记的全部价值：实现之后若忘了摘掉它，**通过**会变成失败，
#: 而不是悄悄地把判据作废。基线那一次真正跑过（读数见模块 docstring），所以它不是
#: "先写个红用例"——它是"先量出现状，再动手"。
NOT_YET = pytest.mark.xfail(
    strict=True,
    reason="第 ③ 环未实现：第二个人保存拿到 409（人肉合并），两处改动不可能都在",
)

Edit = Callable[[dict[str, Any]], None]
Check = tuple[Any, ...]


# ---------------------------------------------------------------- 树与断言


def _content(title: str = "共享的图") -> dict[str, Any]:
    """基准树：根 `r`，两支 `b1`（带孙 `g1`）与 `b2`。

    三层的结构是刻意的：只有两层时"移动一支到另一支下面"与"删一支"会长得一样，
    而这两件事在合并里是完全不同的两条判据。
    """
    return {
        "title": title,
        "root": {
            "id": "r",
            "label": title,
            "children": [
                {"id": "b1", "label": "分支一",
                 "children": [{"id": "g1", "label": "孙一", "children": []}]},
                {"id": "b2", "label": "分支二", "children": []},
            ],
        },
    }


def _flatten(content: dict[str, Any]) -> dict[str, tuple[dict[str, Any], str | None]]:
    """`id → (节点, 父 id)`。合并与断言都要按 id 找节点，这是一份最小的索引。"""
    found: dict[str, tuple[dict[str, Any], str | None]] = {}

    def walk(node: dict[str, Any], parent: str | None) -> None:
        found[node["id"]] = (node, parent)
        for child in node.get("children") or []:
            walk(child, node["id"])

    walk(content["root"], None)
    return found


def _dig(content: dict[str, Any], path: str) -> Any:
    """按点分路径取值（`theme.preset` / `title`）。顶层字段的断言走它。"""
    value: Any = content
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _assert_checks(content: dict[str, Any], checks: tuple[Check, ...],
                   conflicts: Sequence[dict[str, Any]] = ()) -> None:
    """按一张表断言合并结果。表的六种形状就是这一环要回答的六件事。

      - `("eq", 节点, 字段, 值)`：这一处改动在；
      - `("has", 节点)` / `("gone", 节点)`：新增 / 删除的改动在；
      - `("one_of", 节点, 字段, (值…))`：这一处**只能活一个**（两边都改了同一个字段），
        活下来的是哪一个由落库顺序决定，但**另一个必须出现在冲突记录里**；
      - `("top", 点分路径, 值)`：`content` 顶层的字段（主题、图标题那一层）；
      - `("edge", 边 id)` / `("relation", 关系 id)`：边与关系也在合并范围内。

    `one_of` 是这一环唯一不要求"两处都在"的形状，而它比写死一个值硬：写死"B 的版本"
    是对的**一半时间**——谁先落库，另一个就是后写者、就赢。把胜负交给竞态而把断言写成
    定值，得到的是一条会随机器快慢变红的用例。
    """
    index = _flatten(content)
    edge_ids = {edge["id"] for edge in content.get("edges") or []}
    relation_ids = {relation["id"] for relation in content.get("relations") or []}
    for check in checks:
        kind = check[0]
        if kind == "eq":
            _, node_id, field_name, expected = check
            assert node_id in index, f"节点 {node_id} 不在合并结果里：{sorted(index)}"
            actual = index[node_id][0].get(field_name)
            assert actual == expected, (
                f"{node_id}.{field_name} 期望 {expected!r}，实际 {actual!r}")
        elif kind == "has":
            assert check[1] in index, f"节点 {check[1]} 应该存在：{sorted(index)}"
        elif kind == "gone":
            assert check[1] not in index, f"节点 {check[1]} 应该已被删掉：{sorted(index)}"
        elif kind == "one_of":
            _, node_id, field_name, choices = check
            assert node_id in index, f"节点 {node_id} 不在合并结果里"
            actual = index[node_id][0].get(field_name)
            assert actual in choices, (
                f"{node_id}.{field_name} 期望 {' 或 '.join(map(repr, choices))}，实际 {actual!r}")
            losers = [value for value in choices if value != actual]
            recorded = " ".join(
                f"{item.get('kept') or ''} {item.get('lost') or ''}" for item in conflicts)
            for loser in losers:
                assert loser in recorded, (
                    f"{node_id}.{field_name} 的 {loser!r} 既没活下来也没进冲突记录——静默丢失")
        elif kind == "top":
            actual = _dig(content, check[1])
            assert actual == check[2], f"{check[1]} 期望 {check[2]!r}，实际 {actual!r}"
        elif kind == "edge":
            assert check[1] in edge_ids, f"边 {check[1]} 应该存在：{sorted(edge_ids)}"
        elif kind == "relation":
            assert check[1] in relation_ids, (
                f"关系 {check[1]} 应该存在：{sorted(relation_ids)}")
        else:  # pragma: no cover - 拼错 check 形状时立刻可见
            raise AssertionError(f"不认识的断言形状：{check!r}")


# ---------------------------------------------------------------- 编辑动作


def _set(node_id: str, **fields: Any) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        _flatten(content)[node_id][0].update(fields)
    return edit


def _add(parent_id: str, node_id: str, label: str, index: int | None = None) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        parent = _flatten(content)[parent_id][0]
        children = parent.setdefault("children", [])
        children.insert(len(children) if index is None else index,
                        {"id": node_id, "label": label, "children": []})
    return edit


def _remove(node_id: str) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        parent_id = _flatten(content)[node_id][1]
        assert parent_id is not None, "根节点删不掉"
        parent = _flatten(content)[parent_id][0]
        parent["children"] = [c for c in parent["children"] if c["id"] != node_id]
    return edit


def _move(node_id: str, new_parent: str, index: int | None = None) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        index_ = _flatten(content)
        old_parent = index_[node_id][1]
        assert old_parent is not None
        node = index_[node_id][0]
        index_[old_parent][0]["children"] = [
            c for c in index_[old_parent][0]["children"] if c["id"] != node_id]
        target = index_[new_parent][0]
        children = target.setdefault("children", [])
        children.insert(len(children) if index is None else index, node)
    return edit


def _place(node_id: str, x: float, y: float) -> Edit:
    """自由摆放落一格。`layout` 必须同时进 `manual`，否则契约层硬拒。"""
    def edit(content: dict[str, Any]) -> None:
        content["layout"] = "manual"
        _flatten(content)[node_id][0]["pos"] = {"x": x, "y": y}
    return edit


def _theme(preset: str | None = None, direction: str | None = None) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        theme = content.setdefault("theme", {})
        if preset is not None:
            theme["preset"] = preset
        if direction is not None:
            theme["direction"] = direction
    return edit


def _edge(edge_id: str) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        content.setdefault("edges", []).append(
            {"id": edge_id, "source": "b1", "target": "b2", "label": "是"})
    return edit


def _relation(relation_id: str) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        content.setdefault("relations", []).append({
            "id": relation_id, "source": "b1", "target": "b2",
            "kind": "causes", "label": "导致"})
    return edit


# ---------------------------------------------------------------- 20 组


@dataclass(frozen=True)
class Case:
    """一组并发编辑。

    `both` 是"两处改动都在"那张表；`tolerated` 是同字段双改那一档的期望——
    能保住的那一处必须在，保不住的那一处必须出现在冲突记录里（见 `_run`）。
    """
    name: str
    a: Edit
    b: Edit
    both: tuple[Check, ...]
    #: 这一组是否**必然**产生冲突记录。3 组同字段/孤儿的判据靠它，
    #: 不允许"实现把冲突丢掉却仍然绿"。
    expects_conflict: bool = False


CASES: tuple[Case, ...] = (
    # 1 同一节点、不同字段 —— 判据的核心形态
    Case("同节点 label vs detail",
         _set("b1", label="A 改的标题"), _set("b1", detail="B 写的说明"),
         (("eq", "b1", "label", "A 改的标题"), ("eq", "b1", "detail", "B 写的说明"))),
    # 2 同一节点、同一字段 —— 只能活一处，另一处必须进冲突记录
    Case("同节点 label 双改",
         _set("b1", label="A 的版本"), _set("b1", label="B 的版本"),
         (("one_of", "b1", "label", ("A 的版本", "B 的版本")),), expects_conflict=True),
    # 3 不同节点、不同支
    Case("不同支各改标题",
         _set("b1", label="A 改一"), _set("b2", label="B 改二"),
         (("eq", "b1", "label", "A 改一"), ("eq", "b2", "label", "B 改二"))),
    # 4 同父下各加一个子节点
    Case("同父各加一个子",
         _add("b1", "a1", "A 的子"), _add("b1", "b1x", "B 的子"),
         (("has", "a1"), ("has", "b1x"), ("eq", "g1", "label", "孙一"))),
    # 5 一方改字段、一方在另一支加节点
    Case("改字段 + 别支加节点",
         _set("b1", label="A 改一"), _add("b2", "b2x", "B 的新支"),
         (("eq", "b1", "label", "A 改一"), ("has", "b2x"))),
    # 6 根下各加一个节点（同父、不同锚点）
    Case("根下各加一个",
         _add("r", "ra", "A 的枝"), _add("r", "rb", "B 的枝"),
         (("has", "ra"), ("has", "rb"), ("has", "b1"), ("has", "b2"))),
    # 7 一方删孙、一方改另一支
    Case("删孙 + 改别支",
         _remove("g1"), _set("b2", label="B 改二"),
         (("gone", "g1"), ("eq", "b2", "label", "B 改二"))),
    # 8 同一节点、不同视觉字段
    Case("同节点 color vs icon",
         _set("b1", color="blue"), _set("b1", icon="🎯"),
         (("eq", "b1", "color", "blue"), ("eq", "b1", "icon", "🎯"))),
    # 9 一方摆坐标（layout→manual）、一方改标题
    Case("摆坐标 + 改标题",
         _place("b1", 120.0, -40.0), _set("b2", label="B 改二"),
         (("eq", "b1", "pos", {"x": 120.0, "y": -40.0}),
          ("top", "layout", "manual"),
          ("eq", "b2", "label", "B 改二"))),
    # 10 图标题 + 节点正文
    Case("图标题 + 节点正文",
         _set("r", label="A 改的图标题"), _set("b1", detail="B 写的说明"),
         (("eq", "r", "label", "A 改的图标题"), ("eq", "b1", "detail", "B 写的说明"))),
    # 11 一方加边、一方加节点
    Case("加边 + 加节点",
         _edge("e1"), _add("b2", "b2x", "B 的新支"),
         (("edge", "e1"), ("has", "b2x"))),
    # 12 一方加关系、一方改标题
    Case("加关系 + 改标题",
         _relation("rel1"), _set("b2", label="B 改二"),
         (("relation", "rel1"), ("eq", "b2", "label", "B 改二"))),
    # 13 主题的两个键各改一处
    Case("主题 preset vs direction",
         _theme(preset="forest"), _theme(direction="both"),
         (("top", "theme.preset", "forest"), ("top", "theme.direction", "both"))),
    # 14 一方搬支、一方改被搬那支的标题
    Case("搬支 + 改标题",
         _move("b1", "b2"), _set("b1", label="B 改一"),
         (("eq", "b1", "label", "B 改一"),)),
    # 15 一方改一处、一方改两处（不改同一字段）
    Case("一处 vs 两处",
         _set("b1", label="A 改一"),
         lambda content: (_set("b1", detail="B 写的说明")(content),
                          _set("b2", label="B 改二")(content)),
         (("eq", "b1", "label", "A 改一"), ("eq", "b1", "detail", "B 写的说明"),
          ("eq", "b2", "label", "B 改二"))),
    # 16 同父：一方加子、一方删另一个子
    Case("同父加子 + 删子",
         _add("b1", "a1", "A 的子", index=0), _remove("g1"),
         (("has", "a1"), ("gone", "g1"))),
    # 17 同一字段（note）双改
    Case("同节点 note 双改",
         _set("b1", note="A 的备注"), _set("b1", note="B 的备注"),
         (("one_of", "b1", "note", ("A 的备注", "B 的备注")),), expects_conflict=True),
    # 18 同父、相邻锚点各插一个（顺序是这一组唯一的难点）
    Case("同父相邻锚点各插一个",
         _add("b1", "a1", "A 的子", index=0),
         _add("b1", "b1x", "B 的子", index=1),
         (("has", "a1"), ("has", "b1x"), ("has", "g1"))),
    # 19 同节点：标题 vs 收起状态（`collapsed` 是 content 内字段，随合并走）
    Case("标题 vs 收起",
         _set("b1", label="A 改一"), _set("b1", collapsed=True),
         (("eq", "b1", "label", "A 改一"), ("eq", "b1", "collapsed", True))),
    # 20 一方删整支、一方在那一支下加子 —— 唯一"不可解"的形态
    Case("删支 + 往被删的支里加子",
         _remove("b2"), _add("b2", "b2x", "B 的新支"),
         (("gone", "b2"),), expects_conflict=True),
)


# ---------------------------------------------------------------- 跑一组


def _client(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                          json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


def _people() -> tuple[TestClient, TestClient, str]:
    """两个身份。**这一环的实验前提就是第 ② 环的产物**：B 得先被授 `write`。"""
    tag = uuid4().hex[:8]
    alice_name = f"merge_a_{tag}"
    bob_name = f"merge_b_{tag}"
    return _client(alice_name), _client(bob_name), bob_name


def _new_map(alice: TestClient, bob_name: str) -> dict[str, Any]:
    created = alice.post("/api/mindmaps", json={"content": _content()})
    assert created.status_code == 201, created.text
    record = created.json()
    granted = alice.post(f"/api/mindmaps/{record['id']}/members",
                         json={"username": bob_name, "role": "write"})
    assert granted.status_code == 200, granted.text
    return record


def _submit_together(
    alice: TestClient, bob: TestClient, map_id: str, version: int,
    mine: dict[str, Any], theirs: dict[str, Any],
):
    """两个人**同时**提交：同一个 `version`，两条请求在一个 `Barrier` 后面一起出发。

    并发只是让两条请求尽量重叠；真正的"同时"由"两边携带同一个 base 版本"造出来，
    顺序由 DB 的 `UPDATE ... WHERE version = ?` 决定——不靠线程调度，所以这组实验
    在单核 CI 上也得到同一批读数。
    """
    url = f"/api/mindmaps/{map_id}"
    barrier = threading.Barrier(2, timeout=60)

    def submit(client: TestClient, content: dict[str, Any]):
        barrier.wait()
        return client.put(url, json={"content": content, "version": version})

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(submit, alice, mine)
        future_b = pool.submit(submit, bob, theirs)
        return future_a.result(), future_b.result()


def _run(case: Case) -> dict[str, Any]:
    """跑一组并把这一环的三条判据一起断言。

    三件事对 20 组**全部**成立，与"两处改动都在"分开判：

      1. 两边都落库（没有任何一方需要人肉三选）；
      2. 版本单调：两次保存 = 两个版本，最终停在 `base + 2`；
      3. 其中一个响应带合并记录（第二次提交真的走了合并，而不是被当成覆盖）。
    """
    alice, bob, bob_name = _people()
    record = _new_map(alice, bob_name)
    map_id = record["id"]
    base_version = record["version"]
    base = copy.deepcopy(record["content"])

    mine = copy.deepcopy(base)
    theirs = copy.deepcopy(base)
    case.a(mine)
    case.b(theirs)

    response_a, response_b = _submit_together(
        alice, bob, map_id, base_version, mine, theirs)
    final = alice.get(f"/api/mindmaps/{map_id}").json()
    where = (f"[{case.name}] A={response_a.status_code} B={response_b.status_code} "
             f"version={final['version']}")

    assert response_a.status_code == 200, f"{where} A 没落库：{response_a.text[:300]}"
    assert response_b.status_code == 200, f"{where} B 没落库：{response_b.text[:300]}"
    assert final["version"] == base_version + 2, (
        f"{where} 版本不单调：期望停在 {base_version + 2}")

    merged = (response_a.json() or {}).get("merge") or (response_b.json() or {}).get("merge")
    assert merged is not None, f"{where} 两次提交都当成整树覆盖，没走合并"

    # 冲突必须被记下来：d 档语义里唯一做不到"两处都在"的那一档，**它必须不静默**。
    # 判据是"无静默丢失"，不是"零丢失"。
    if case.expects_conflict:
        assert merged["conflicts"], f"{where} 这一组必然有冲突，却是空的"

    _assert_checks(final["content"], case.both, merged["conflicts"])
    return {"case": case.name, "a": response_a.status_code, "b": response_b.status_code,
            "version": final["version"], "merge": merged}


# ---------------------------------------------------------------- 用例


@NOT_YET
@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_both_edits_survive_a_concurrent_save(case: Case):
    """20 组明细。每一组的期望写在 `CASES` 那张表里，不在这个函数里。"""
    _run(case)


@NOT_YET
def test_the_ledger_of_twenty_concurrent_edits():
    """**读数**：20 组里几组"两处改动都在"、几组第二个人拿到 409。

    单独一条而不是只看上面 20 条红绿，因为这一环要回答的一句话是"现在能合几组"——
    一个比例比 20 个堆栈合起来更能说明状态。基线（合并未实现）实测：

        能合：0 / 20        第二个人 409：20 / 20        最终版本停在 base+1：20 / 20
    """
    alice, bob, bob_name = _people()
    readable: list[str] = []
    merged_count = 0
    conflict_count = 0
    for case in CASES:
        record = _new_map(alice, bob_name)
        base_version = record["version"]
        base = copy.deepcopy(record["content"])
        mine = copy.deepcopy(base)
        theirs = copy.deepcopy(base)
        case.a(mine)
        case.b(theirs)

        response_a, response_b = _submit_together(
            alice, bob, record["id"], base_version, mine, theirs)
        final = alice.get(f"/api/mindmaps/{record['id']}").json()
        ok = (response_a.status_code == 200 and response_b.status_code == 200
              and final["version"] == base_version + 2)
        if ok:
            merged_count += 1
        if (final.get("merge") or {}).get("conflicts"):
            conflict_count += 1
        readable.append(
            f"  {case.name}: A={response_a.status_code} B={response_b.status_code} "
            f"version={final['version']}（base {base_version}）")

    ledger = "\n".join(readable)
    assert merged_count == len(CASES), (
        f"20 组并发编辑里只有 {merged_count} 组两边都落库且版本单调；"
        f"其中 {conflict_count} 组记了冲突。逐组读数：\n{ledger}")
