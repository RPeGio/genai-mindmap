"""协作五环的第 ⑥ 次压测：**三个人同时改**，以及**连续多轮**。

## 为什么"两人二十组全绿"还不够

`tests/test_concurrent_edits.py` 证明的是两件事：两个人各改一处时能合，且第二次
保存一定基于"对方刚落库的那一版"。三人及以上有一处两人结构上不存在的形态：

    第三次合并的 `server` 可能**本身就是前一次合并的产物**。

即"合并的输入里含着一个已经合并过的树"。只要 `merge_tree` 的语义是"以 base 为共同
祖先、把 mine 的差异重放到 server 上"，这一点在定义上应当无害——但"应当"不是读数，
所以这一组用例把三条判据（几处都在 / 版本单调 / 无静默丢失）原样搬到三人与多轮上，
跑出来再说话。

## 三条判据在三人下的写法

    三个人各改一处 → 合并后三处都在、版本 = base + 3、每次合并的 changed == applied + dropped

第三条（恒等式）在三人时比两人时更要紧：它检验的是"每一次合并各自把自己那一份差异
数清楚"，与 server 是不是合并出来的无关。恒等式一旦在某一轮不成立，说明有改动既没
落地也没被记成冲突——那正是"静默丢失"。

## 实验形状

与两人那一套同一个取向：**"同时"由"三个人携带同一个 base 版本"造出来**，不靠线程调度。
三线程 + `Barrier(3)` 只是让三条请求在传输层尽量重叠；顺序由数据库的
`UPDATE ... WHERE version = ?` 决定，所以单核 CI 与本机得到同一批读数。

## 读数（`pytest -q -s` 逐条打印在 `test_ledger_of_three_way_collab`）

见文档 `docs/SCOPE.md` §3.1.4 与 `docs/EDIT-LOG.md` 当轮记录。
"""
from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Sequence
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.mindmaps import repository
from app.mindmaps.merge import MergeFailed

PASSWORD = "password123"

#: 三人同 base 同时提交的采样次数。**不写成 1**：一次通过可能只是落库顺序恰好顺手，
#: 而这一组要判的是"无论谁先落库，结论都一样"。
TRIALS = 10

#: 多轮实验的轮数。
ROUNDS = 10

Edit = Callable[[dict[str, Any]], None]
Check = tuple[Any, ...]


# ---------------------------------------------------------------- 树与断言


def _content(title: str = "三人的图") -> dict[str, Any]:
    """基准树：根 `r`，三支 `b1`（带孙 `g1`）/ `b2` / `b3`。

    三支而不是两支：三人各改一处时，如果只有两支，必然有两个人落在同一个节点上——
    而"不同节点"那一组的前提是三个人各有一块互不重叠的地盘。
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
                {"id": "b3", "label": "分支三", "children": []},
            ],
        },
    }


def _flatten(content: dict[str, Any]) -> dict[str, tuple[dict[str, Any], str | None]]:
    found: dict[str, tuple[dict[str, Any], str | None]] = {}

    def walk(node: dict[str, Any], parent: str | None) -> None:
        found[node["id"]] = (node, parent)
        for child in node.get("children") or []:
            walk(child, node["id"])

    walk(content["root"], None)
    return found


def _dig(content: dict[str, Any], path: str) -> Any:
    value: Any = content
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _assert_checks(content: dict[str, Any], checks: tuple[Check, ...],
                   conflicts: Sequence[dict[str, Any]] = ()) -> None:
    """断言表。形状与两人那一套一致，只是 `one_of` 的候选可以是三个人。

    `one_of` 的判据是这一环最要紧的一条：三人同字段时只有一处能活，**另外两处
    每一个**都必须出现在冲突记录的 `kept` / `lost` 里。三人与两人的区别就在这里——
    两人时"没活下来"只有一个值，三人时有两条，而它们可能被记在**两次不同的合并**里
    （第一份合并把 A 记下来，第二份把 B 记下来）。
    """
    index = _flatten(content)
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
                f"{node_id}.{field_name} 期望 {' 或 '.join(map(repr, choices))}，"
                f"实际 {actual!r}")
            recorded = " ".join(
                f"{item.get('kept') or ''} {item.get('lost') or ''}" for item in conflicts)
            for loser in choices:
                if loser == actual:
                    continue
                assert loser in recorded, (
                    f"{node_id}.{field_name} 的 {loser!r} 既没活下来也没进冲突记录——静默丢失")
        elif kind == "top":
            actual = _dig(content, check[1])
            assert actual == check[2], f"{check[1]} 期望 {check[2]!r}，实际 {actual!r}"
        else:  # pragma: no cover - 拼错 check 形状时立刻可见
            raise AssertionError(f"不认识的断言形状：{check!r}")


# ---------------------------------------------------------------- 编辑动作


def _set(node_id: str, **fields: Any) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        _flatten(content)[node_id][0].update(fields)
    return edit


def _add(parent_id: str, node_id: str, label: str) -> Edit:
    def edit(content: dict[str, Any]) -> None:
        parent = _flatten(content)[parent_id][0]
        parent.setdefault("children", []).append(
            {"id": node_id, "label": label, "children": []})
    return edit


def _edited(base: dict[str, Any], *edits: Edit) -> dict[str, Any]:
    mine = copy.deepcopy(base)
    for edit in edits:
        edit(mine)
    return mine


# ---------------------------------------------------------------- 三人的身份与提交


def _client(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


class Trio:
    """三个身份 + 一张三人都能写的图。

    `a` 是创建者（隐式 manage），`b` / `c` 走第 ② 环的授权路径被加成 `write`。
    **三人都是 write 而不是"两个 write 一个 read"**：这一组用例量的是并发写，
    不是权限矩阵（那一档在 `test_map_members.py`）。
    """

    def __init__(self) -> None:
        tag = uuid4().hex[:8]
        self.a_name = f"trio_a_{tag}"
        self.b_name = f"trio_b_{tag}"
        self.c_name = f"trio_c_{tag}"
        self.a = _client(self.a_name)
        self.b = _client(self.b_name)
        self.c = _client(self.c_name)
        created = self.a.post("/api/mindmaps", json={"content": _content()})
        assert created.status_code == 201, created.text
        self.record = created.json()
        for name in (self.b_name, self.c_name):
            granted = self.a.post(f"/api/mindmaps/{self.record['id']}/members",
                                  json={"username": name, "role": "write"})
            assert granted.status_code == 200, granted.text

    @property
    def map_id(self) -> str:
        return self.record["id"]

    def base(self) -> dict[str, Any]:
        return copy.deepcopy(self.record["content"])

    def url(self) -> str:
        return f"/api/mindmaps/{self.map_id}"

    def submit(self, version: int, contents: Sequence[dict[str, Any]],
               *, delay_last: float = 0.0,
               events: Sequence[Sequence[dict[str, Any]]] | None = None):
        """三个人**同时**提交：同一个 `version`，三条请求在一个 `Barrier` 后面一起出发。

        `delay_last` 只给"落后两轮的那个客户端"用：它的请求在屏障之后多等一会儿，
        于是另外两个人**已经落库**，它面对的是一个比自己 base 新两版的 `server`。
        这正是真实协作里最难的那一种（某个人上一次同步之后就没再收到帧）。

        `events` 是三条请求各自的改动账本批次（缺省不带）。这一项只给
        `test_three_people_are_all_recorded_in_the_ledger` 用：那一组量的是
        "三个人同时改，账本记不记得住三个不同的人"。
        """
        url = self.url()
        barrier = threading.Barrier(3, timeout=60)

        def send(client: TestClient, content: dict[str, Any], delay: float, batch):
            barrier.wait()
            if delay:
                threading.Event().wait(delay)
            body: dict[str, Any] = {"content": content, "version": version}
            if batch is not None:
                body["events"] = list(batch)
            return client.put(url, json=body)

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [
                pool.submit(send, self.a, contents[0], 0.0,
                            events[0] if events else None),
                pool.submit(send, self.b, contents[1], 0.0,
                            events[1] if events else None),
                pool.submit(send, self.c, contents[2], delay_last,
                            events[2] if events else None),
            ]
            return [future.result() for future in futures]

    def fetch(self) -> dict[str, Any]:
        response = self.a.get(self.url())
        assert response.status_code == 200, response.text
        return response.json()


def _reports(responses) -> list[dict[str, Any]]:
    """这次并发里所有**合并回执**。普通覆盖的那一次没有 `merge`。"""
    return [r.json()["merge"] for r in responses
            if r.status_code == 200 and r.json().get("merge")]


def _require_three_landed(responses, final: dict[str, Any], base_version: int,
                          where: str) -> None:
    """三人并发的三条判据。**抽出来是为了让变异用例能直接断言它会红**。

    变异用例（`test_mutation_without_merge_...`）把自动合并关掉之后调用的就是它：
    如果它在关掉合并之后仍然是绿的，说明这一组用例并没有真的在测合并。
    """
    codes = [r.status_code for r in responses]
    assert codes == [200, 200, 200], f"{where} 三人没全部落库：{codes}"
    assert final["version"] == base_version + 3, (
        f"{where} 版本不单调：期望停在 {base_version + 3}，实际 {final['version']}")
    reports = _reports(responses)
    assert len(reports) == 2, f"{where} 后两次提交应当都走合并，实际 {len(reports)} 次"
    # 三个人带的是**同一个** `version`，所以两份回执的 `base_version` 都该是它；
    # 而它们落地的 `server_version` 必须恰好是 base+1 与 base+2（各涨一版）。
    # 这条把"版本单调"钉成逐版可数，而不只是"最后等于 base+3"。
    ordered = sorted(reports, key=lambda report: report["server_version"])
    assert [report["base_version"] for report in ordered] == [base_version, base_version], (
        f"{where} 三人都基于同一版，两份回执的 base 都该是 {base_version}："
        f"{[report['base_version'] for report in ordered]}")
    assert [report["server_version"] for report in ordered] == [
        base_version + 1, base_version + 2], (
        f"{where} 两次合并没有逐版落地："
        f"{[report['server_version'] for report in ordered]}")
    assert ordered[1]["result_version"] == final["version"], where


# ---------------------------------------------------------------- 三组


def test_three_people_change_different_nodes():
    """① 三个人改**不同节点** —— 最简单的一组，三处都在、零冲突。"""
    trio = Trio()
    base_version = trio.record["version"]
    base = trio.base()
    contents = [
        _edited(base, _set("b1", label="A 改一")),
        _edited(base, _set("b2", label="B 改二")),
        _edited(base, _set("b3", label="C 改三")),
    ]
    responses = trio.submit(base_version, contents)
    final = trio.fetch()

    _require_three_landed(responses, final, base_version, "[不同节点]")
    conflicts = [c for report in _reports(responses) for c in report["conflicts"]]
    assert conflicts == [], f"[不同节点] 不该有冲突：{conflicts}"
    for report in _reports(responses):
        assert report["changed"] == report["applied"] + report["dropped"], report

    _assert_checks(final["content"], (
        ("eq", "b1", "label", "A 改一"),
        ("eq", "b2", "label", "B 改二"),
        ("eq", "b3", "label", "C 改三"),
    ))


def test_three_people_change_different_fields_of_one_node():
    """② 三个人改**同一节点的不同字段**（label / detail / color）—— d 档语义的核心。

    这一组没有一个人碰别人改的字段，所以合并必须给出"一处冲突都没有"的结果。
    任何一条冲突记录都说明合并把"不同字段"读成了"同一处"。
    """
    trio = Trio()
    base_version = trio.record["version"]
    base = trio.base()
    contents = [
        _edited(base, _set("b1", label="A 改的标题")),
        _edited(base, _set("b1", detail="B 写的说明")),
        _edited(base, _set("b1", color="blue")),
    ]
    responses = trio.submit(base_version, contents)
    final = trio.fetch()

    _require_three_landed(responses, final, base_version, "[同节点不同字段]")
    conflicts = [c for report in _reports(responses) for c in report["conflicts"]]
    assert conflicts == [], f"[同节点不同字段] 不该有冲突：{conflicts}"

    _assert_checks(final["content"], (
        ("eq", "b1", "label", "A 改的标题"),
        ("eq", "b1", "detail", "B 写的说明"),
        ("eq", "b1", "color", "blue"),
    ))


@pytest.mark.parametrize("round_index", range(TRIALS))
def test_three_people_change_the_same_field(round_index: int):
    """③ 三个人改**同一节点的同一字段** —— 一个活、两个进冲突。

    判据不是"三处都在"（d 档做不到，也不需要），而是：

      1. 最终只有一个值活下来；
      2. 另外两个值**每一个**都出现在冲突记录里（`lost`）；
      3. 每次合并的恒等式成立；
      4. 版本停在 base + 3。

    **跑十次而不是一次**：谁活下来由落库顺序决定，而"哪个顺序"不该影响"另外两个
    都被记下来"。一次通过可能只是运气好。`round_index` 只进 id 与打印，不进断言。
    """
    trio = Trio()
    base_version = trio.record["version"]
    base = trio.base()
    values = ("A 的版本", "B 的版本", "C 的版本")
    contents = [_edited(base, _set("b1", label=value)) for value in values]

    responses = trio.submit(base_version, contents)
    final = trio.fetch()

    _require_three_landed(responses, final, base_version, f"[同字段 第{round_index}次]")
    reports = _reports(responses)
    for report in reports:
        assert report["changed"] == report["applied"] + report["dropped"], report
    conflicts = [c for report in reports for c in report["conflicts"]]

    _assert_checks(final["content"], (("one_of", "b1", "label", values),), conflicts)

    # 三个值里恰好一个活下来 → 另外两个都必须被记下来（可能分散在两次合并里）。
    recorded = " ".join(f"{c.get('kept') or ''} {c.get('lost') or ''}" for c in conflicts)
    alive = _flatten(final["content"])["b1"][0]["label"]
    missing = [value for value in values if value != alive and value not in recorded]
    assert not missing, (
        f"第 {round_index} 次：{missing} 既没活也没被记下来——静默丢失")


# ---------------------------------------------------------------- 三出口逐情形


def test_three_simultaneous_submissions_one_cover_two_merges():
    """④ 三人同一 base 同时提交，**逐种情形跑出来**并判对错。

    三条出口（`repository.update_map`）在三人并发下只有三种组合：

      a) 一个覆盖 + 两个合并（`updated` / `merged` / `merged`）—— **正确**。
         第一下拿到 `version = base`，走覆盖；另外两下读到新版本，拿 base 快照合并。
      b) 两个覆盖 + 一个合并 —— **不可能**，也**绝不允许**：两个 `UPDATE ... WHERE
         version = ?` 同时成功就是丢了其中一个人的改动，且是静默的。
      c) 任何一个 409 —— **只在"拿不到 base 快照"时才对**：同一 base 的三人并发
         不该出现（重试三次仍被抢的情况本轮实测为 0）。

    采样 `TRIALS` 次，每一次都断言 a 且**断言 b 不可能**（b 的表现是版本只涨 2 或
    有一个 200 但没有 merge）。
    """
    combos: list[tuple[str, ...]] = []
    for trial in range(TRIALS):
        trio = Trio()
        base_version = trio.record["version"]
        base = trio.base()
        contents = [
            _edited(base, _set("b1", label=f"A{trial}")),
            _edited(base, _set("b2", label=f"B{trial}")),
            _edited(base, _set("b3", label=f"C{trial}")),
        ]
        responses = trio.submit(base_version, contents)
        final = trio.fetch()
        verdicts = tuple(sorted(
            "conflict" if r.status_code == 409
            else ("merged" if r.json().get("merge") else "updated")
            for r in responses))
        combos.append(verdicts)

        where = f"[三出口 第{trial}次] {verdicts}"
        _require_three_landed(responses, final, base_version, where)
        assert verdicts == ("merged", "merged", "updated"), (
            f"{where} 同 base 的三人并发只该有一种组合；"
            "两个 updated 会静默丢掉一个人的改动")
        _assert_checks(final["content"], (
            ("eq", "b1", "label", f"A{trial}"),
            ("eq", "b2", "label", f"B{trial}"),
            ("eq", "b3", "label", f"C{trial}"),
        ))

    assert set(combos) == {("merged", "merged", "updated")}


def test_a_stale_base_is_refused_with_409_and_nothing_is_lost():
    """④-c 唯一**该**出现的 409：`version` 那一版的快照已经不在。

    造法是真的：串行推 21 版（`KEEP_VERSIONS = 20`，推到第 22 版时 v1、v2 已被清），
    然后拿 v1 提交。这叫"一个人开着标签页去开了个会，回来按保存"——它不是理论情形，
    而是这一环唯一会把人挡回"人肉三选"的那条路。

    判据三条：
      1. 409 且错误码是 `version_conflict`（不是 500、不是 422）；
      2. **内容一个字节都没动**：版本不涨，树不变（拒绝就是拒绝，不许半套写入）；
      3. 同一张图上拿当前版本提交仍然 200 —— 409 只针对过期的那个客户端。
    """
    trio = Trio()
    base = trio.base()
    version = trio.record["version"]
    for _ in range(21):
        response = trio.a.put(trio.url(), json={"content": base, "version": version})
        assert response.status_code == 200, response.text
        version = response.json()["version"]
    assert version == 22, version

    before = trio.fetch()
    stale = trio.a.put(trio.url(), json={"content": base, "version": 1})
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "version_conflict", stale.text

    after = trio.fetch()
    assert after["version"] == before["version"] == 22
    assert after["content"] == before["content"]

    fresh = trio.b.put(trio.url(), json={"content": base, "version": version})
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["version"] == 23


def test_one_stale_client_does_not_block_the_other_two():
    """④-c 的更真实形状：三个人同时按保存，**只有那个陈旧的那个**被挡。

    陈旧的那个拿到 409（明确、可恢复：重新打开就拿到新版本），另外两个人照常合并，
    三处改动里"新鲜的这两处"都在。判据是"一个人掉队不该拖住别人"。

    顺带钉住账本的一条边界：**409 那次不写 `edit_events`**（内容没落库，事件无处归属）。
    所以那个陈旧客户端不会在账本里留下一条"我改过"的假记录——三个人的请求里只有两个
    人的两条进了账本。这条在 `_record_edits` 的注释里写着（"一起拒"），这里是它的读数。
    """
    trio = Trio()
    base = trio.base()
    version = trio.record["version"]
    for _ in range(21):
        response = trio.a.put(trio.url(), json={"content": base, "version": version})
        assert response.status_code == 200, response.text
        version = response.json()["version"]

    stale_content = _edited(base, _set("b1", label="陈旧的人写的"))
    fresh_b = _edited(base, _set("b2", label="B 的新改动"))
    fresh_c = _edited(base, _set("b3", label="C 的新改动"))
    url = trio.url()
    barrier = threading.Barrier(3, timeout=60)

    def send(client, content, at_version, node_id, after):
        barrier.wait()
        return client.put(url, json={
            "content": content, "version": at_version,
            "events": [{"actor": "user", "kind": "update", "node_id": node_id,
                        "field": "label", "before": "旧", "after": after, "depth": 2}],
        })

    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = [f.result() for f in [
            pool.submit(send, trio.a, stale_content, 1, "b1", "陈旧的人写的"),
            pool.submit(send, trio.b, fresh_b, version, "b2", "B 的新改动"),
            pool.submit(send, trio.c, fresh_c, version, "b3", "C 的新改动"),
        ]]

    codes = [r.status_code for r in responses]
    assert codes[0] == 409, f"陈旧的那一个应当 409：{codes}"
    assert codes[1] == 200 and codes[2] == 200, f"另外两个应当落库：{codes}"

    final = trio.fetch()
    assert final["version"] == version + 2
    _assert_checks(final["content"], (
        ("eq", "b2", "label", "B 的新改动"),
        ("eq", "b3", "label", "C 的新改动"),
        # 陈旧那一处**没有**落地：它被明确拒绝了，而不是被静默应用。
        ("eq", "b1", "label", "分支一"),
    ))

    ledger = trio.a.get(f"/api/mindmaps/{trio.map_id}/edits?limit=20").json()
    assert len(ledger) == 2, f"409 那次不该进账本：{ledger}"
    assert {row["actor_name"] for row in ledger} == {trio.b_name, trio.c_name}, ledger
    assert all(row["after"] != "陈旧的人写的" for row in ledger), ledger


# ---------------------------------------------------------------- 多轮


def test_ten_rounds_of_three_people_keep_every_change():
    """⑤ 多轮 10 轮：三人各改一处 → 都提交 → 重复，**上一轮的改动不许被下一轮吃掉**。

    每轮的形状固定、但改的是**不同领域**：A 改 `b1.label`、B 改 `b2.detail`、
    C 在 `b3` 下新增一个节点。于是每一轮的痕迹在后续轮次里都还查得到：

      - 版本：每轮 +3，最终 base + 30；
      - A / B：值是**本轮**的（同一个人又改了自己的字段，覆盖是预期）；
      - C：`b3` 的孩子必须是 `c1..c{k}` 的累积，**一个都不许少**；
      - 每一轮的合并回执恒等式成立，冲突 0 条（三人碰的是不同领域）。

    最后一条是这一组存在的理由：单轮测试看不出"上一轮的改动在下一轮被吃掉"，
    因为那个缺陷需要至少两轮才显形（第 k 轮的新增节点，第 k+1 轮按 id 合并时被当成
    "对方多出来的"抹掉）。**版本号单调**同时钉着：任何一次合并把版本回退或跳号，
    这里都会留下 `base + 3k` 对不上的痕迹。
    """
    trio = Trio()
    base = trio.base()
    version = trio.record["version"]
    rounds: list[dict[str, Any]] = []

    for round_index in range(1, ROUNDS + 1):
        contents = [
            _edited(base, _set("b1", label=f"A{round_index}")),
            _edited(base, _set("b2", detail=f"B{round_index}")),
            _edited(base, _add("b3", f"c{round_index}", f"C 的第 {round_index} 处")),
        ]
        responses = trio.submit(version, contents)
        codes = [r.status_code for r in responses]
        assert codes == [200, 200, 200], f"第 {round_index} 轮没全落库：{codes}"

        final = trio.fetch()
        assert final["version"] == version + 3, (
            f"第 {round_index} 轮版本不单调：{version} → {final['version']}")
        version = final["version"]
        rounds.append({"round": round_index, "version": version,
                       "codes": codes,
                       "conflicts": [c for report in _reports(responses)
                                     for c in report["conflicts"]]})

        flat = _flatten(final["content"])
        assert flat["b1"][0]["label"] == f"A{round_index}", f"第 {round_index} 轮 A 的改动没落地"
        assert flat["b2"][0]["detail"] == f"B{round_index}", f"第 {round_index} 轮 B 的改动没落地"
        children = [child["id"] for child in flat["b3"][0]["children"]]
        expected = [f"c{k}" for k in range(1, round_index + 1)]
        assert children == expected, (
            f"第 {round_index} 轮：b3 的孩子是 {children}，期望 {expected}——"
            "某一轮新增的节点被吃掉了")

        base = copy.deepcopy(final["content"])

    # 每一轮的恒等式与"不该有的冲突"单独汇总，失败信息比逐条 assert 更可读。
    for item in rounds:
        assert item["conflicts"] == [], (
            f"第 {item['round']} 轮不该有冲突：{item['conflicts']}")
    for report in _reports(responses):
        assert report["changed"] == report["applied"] + report["dropped"], report

    assert [item["version"] for item in rounds] == [
        trio.record["version"] + 3 * k for k in range(1, ROUNDS + 1)]


def test_a_client_two_rounds_behind_still_merges():
    """⑥ 一个客户端**落后两轮**再保存：合并的 base 与 server 之间隔着两轮合并。

    这是"合并的输入本身被合并过"的最硬形态：它的 `base` 快照是两轮前那一版，
    `server` 是另外两个人连着合了两轮之后的树。它自己的那一处必须落地，而另外两人
    这两轮的改动也一个都不许被它抹掉（它不是"删掉"，只是"没见过"）。

    形状刻意用**串行的两轮**而不是三人同时：这里量的是"合并叠着合并"，不是并发。
    三个人同时提交那一档在 `test_three_simultaneous_submissions_...` 里，两件事分开测。
    """
    trio = Trio()
    base = trio.base()
    base_version = trio.record["version"]

    def put(client, version: int, content: dict[str, Any]):
        return client.put(trio.url(), json={"content": content, "version": version})

    # 第 1 轮：A 覆盖到 v2；B 基于 v1 合并到 v3（此时 server 已经是"合过一次"的树）。
    first = put(trio.a, base_version, _edited(base, _set("b1", label="A1")))
    assert first.status_code == 200, first.text
    assert first.json()["version"] == base_version + 1
    merged = put(trio.b, base_version, _edited(base, _set("b2", label="B1")))
    assert merged.status_code == 200, merged.text
    assert merged.json()["merge"] is not None
    after_first = trio.fetch()
    assert after_first["version"] == base_version + 2

    # 第 2 轮：两人都基于合过一次的那棵树，再各改一处（A 覆盖、B 合并）。
    second_a = put(trio.a, after_first["version"],
                   _edited(after_first["content"], _set("b1", label="A2")))
    assert second_a.status_code == 200, second_a.text
    second_b = put(trio.b, after_first["version"],
                   _edited(after_first["content"], _set("b2", label="B2")))
    assert second_b.status_code == 200, second_b.text
    assert second_b.json()["merge"] is not None
    after_second = trio.fetch()

    # 第 3 轮：C 终于按保存——他的 base 还是最初那一版，落后 4 个版本。
    stale = put(trio.c, base_version, _edited(base, _set("b3", label="C 补上的")))
    assert stale.status_code == 200, stale.text
    report = stale.json()["merge"]
    assert report is not None, "落后两轮的保存必须走合并，而不是被当成覆盖"
    assert report["base_version"] == base_version
    assert report["server_version"] == after_second["version"]
    assert report["changed"] == report["applied"] + report["dropped"], report

    final = trio.fetch()
    assert final["version"] == after_second["version"] + 1
    _assert_checks(final["content"], (
        ("eq", "b1", "label", "A2"),
        ("eq", "b2", "label", "B2"),
        ("eq", "b3", "label", "C 补上的"),
    ))


# ---------------------------------------------------------------- 账本


def test_three_people_are_all_recorded_in_the_ledger():
    """⑧ 三个人同时改，**改动账本记了三个人**（这一环接的是协作第 ① 环）。

    `edit_events.owner` 是"哪一个人"的唯一来源（`actor` 只分人/模型）。三人并发保存时
    三条 `_record_edits` 同时落库，要判两件事：

      1. 三条都在 —— 并发没有把谁的账吞掉（`edits.record` 内部失败只记 warning，
         所以"少一条"在界面上是完全看不出来的）；
      2. 三条的 `owner` 互不相同 —— 记的是**这一次请求的人**，不是"最后一个写的人"
         或者某处缓存的当前用户。

    第二条比第一条更容易错：`current_owner()` 读的是 contextvar，如果它在服务端被
    缓存成模块级变量，三个人会记成同一个人，而"记录成功了 3 条"仍然成立。
    """
    trio = Trio()
    base = trio.base()
    base_version = trio.record["version"]
    contents = [
        _edited(base, _set("b1", label="A 改一")),
        _edited(base, _set("b2", label="B 改二")),
        _edited(base, _set("b3", label="C 改三")),
    ]
    events = [
        [{"actor": "user", "kind": "update", "node_id": "b1", "field": "label",
          "before": "分支一", "after": "A 改一", "depth": 2}],
        [{"actor": "user", "kind": "update", "node_id": "b2", "field": "label",
          "before": "分支二", "after": "B 改二", "depth": 2}],
        [{"actor": "user", "kind": "update", "node_id": "b3", "field": "label",
          "before": "分支三", "after": "C 改三", "depth": 2}],
    ]
    responses = trio.submit(base_version, contents, events=events)
    assert [r.status_code for r in responses] == [200, 200, 200], (
        f"三人并发保存没全落库：{[r.status_code for r in responses]}")

    ledger = trio.a.get(f"/api/mindmaps/{trio.map_id}/edits?limit=20")
    assert ledger.status_code == 200, ledger.text
    rows = ledger.json()
    assert len(rows) == 3, f"账本应当有 3 条（三个人各一条），实际 {len(rows)}：{rows}"

    owners = {row["owner"] for row in rows}
    assert len(owners) == 3, f"三条事件应当属于三个不同的人，实际 owner={owners}"
    names = {row["actor_name"] for row in rows}
    assert names == {trio.b_name, trio.c_name} | {trio.a_name}, (
        f"三个人名应当各出现一次，实际 {names}")


# ---------------------------------------------------------------- 变异


def test_mutation_without_merge_the_three_way_assertions_go_red(monkeypatch):
    """⑦ **变异验证**：把自动合并关掉，三人并发的核心断言必须红。

    关法是真实的：`repository.update_map` 在"版本更旧"那条出口上调 `merge_tree`，
    让它抛 `MergeFailed` 就是"第 ③ 环不存在"的状态——路由层把 `MergeFailed` 翻成
    409，界面上弹出人肉三选。这条用例证明前六条**真的在测合并**，而不是在测
    "三个人碰巧各存了一次"。

    断言分两半，缺一不可：

      1. `_require_three_landed` 在变异下**必须**抛 `AssertionError`（它红）；
      2. 后两个人的响应确实是 409（红的原因就是合并被关掉了，不是别的东西碰巧坏了）。
    """
    def boom(*args: Any, **kwargs: Any):
        raise MergeFailed("变异：关掉自动合并")

    monkeypatch.setattr(repository, "merge_tree", boom)

    trio = Trio()
    base_version = trio.record["version"]
    base = trio.base()
    contents = [
        _edited(base, _set("b1", label="A 改一")),
        _edited(base, _set("b2", label="B 改二")),
        _edited(base, _set("b3", label="C 改三")),
    ]
    responses = trio.submit(base_version, contents)
    final = trio.fetch()

    with pytest.raises(AssertionError):
        _require_three_landed(responses, final, base_version, "[变异：无合并]")

    codes = [r.status_code for r in responses]
    assert codes.count(409) == 2, f"关掉合并之后后两个人应当 409，实际 {codes}"
    assert final["version"] == base_version + 1, (
        "关掉合并之后只该有第一个人落地；版本涨了说明还有别的路径在合并")


# ---------------------------------------------------------------- 读数


def test_ledger_of_three_way_collab(capsys):
    """把这一轮的读数打成一行（`pytest -q -s` 可见），失败时断言会带上它。

    读数不是装饰：这一环的一句话结论是"三人也能合，且每一轮都数得清"，
    而它只能由**真跑**给出。数字写在这里会过期，所以这里现算。
    """
    trio = Trio()
    base_version = trio.record["version"]
    base = trio.base()
    contents = [
        _edited(base, _set("b1", label="A 改一")),
        _edited(base, _set("b2", label="B 改二")),
        _edited(base, _set("b3", label="C 改三")),
    ]
    responses = trio.submit(base_version, contents)
    final = trio.fetch()
    reports = _reports(responses)
    applied = sum(report["applied"] for report in reports)
    dropped = sum(report["dropped"] for report in reports)
    changed = sum(report["changed"] for report in reports)
    print(f"\n[三人读数] 状态={[r.status_code for r in responses]} "
          f"版本={base_version}→{final['version']} "
          f"合并次数={len(reports)} changed={changed} applied={applied} dropped={dropped} "
          f"冲突={sum(len(report['conflicts']) for report in reports)}")

    assert changed == applied + dropped
    assert final["version"] == base_version + 3
    assert len(reports) == 2
