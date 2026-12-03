"""合并冲突的**受众**：那条"你的值没了"到底寄给了谁。

## 这个文件补的那个缺口

`docs/SCOPE.md` §3.1.9 判过一件事，而它是这一整套协作机制里唯一一处"事实算出来了、
但没送给该收的人"：

    回执只回给**触发这次合并的那次保存**。三人同字段时，第一个保存者拿到的是
    `200 + merge: null`（普通覆盖，他以为成功了），他的值随后被第二、第三个人
    覆盖，而那两条 kept/lost 记录寄给了覆盖他的人。
    —— 被覆盖的人永远收不到自己的那一份。

从被覆盖者的视角，那件事长这样：**他改成功了，然后它变了，而没人告诉他为什么。**

成因不是 d 档语义的 bug，是**回执的受众**：`MergeReport` 挂在保存响应上，而"谁该
知道"与"谁触发了合并"不是同一件事。

## 补法的判据（这一组用例钉的就是它们）

1. **被覆盖的人查得到**：`lost_by = 我` 的记录出现在 `GET /conflicts` 里，`role="lost"`。
2. **覆盖别人的人查得到**：`kept_by = 我` 的记录也在，`role="kept"`（措辞不同，两件事）。
3. **没有冲突时不说话**：三人改不同节点时，三个人的 `/conflicts` 都必须是空——否则
   这条提示会变成每次打开图都响一次的噪声，而噪声的下场是被无视。
4. **窗口与 `mindmap_versions` 同一个**：`KEEP_VERSIONS` 之外的记录查不到，因为它
   指代的那一版已经不在了。

## 为什么这一组是**串行**提交

三人并发时谁先落库由数据库决定，而这一组要判的是"每条记录寄给了谁"，不是"谁赢"。
串行让读数唯一：A 覆盖、B 合并、C 合并，于是 kept/lost 的归属是一条确定的链
（`A → B → C`），任何一条记错都能立刻指出来。并发下的恒等式由
`tests/test_three_way_collab.py` 那一组钉着，两件事不重叠。
"""
from __future__ import annotations

import copy
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.mindmaps import repository

PASSWORD = "password123"


# ---------------------------------------------------------------- 树与身份


def _content() -> dict[str, Any]:
    """基准树：根 `r` + 三支。三人同字段时都改 `b1.label`。"""
    return {
        "title": "受众的图",
        "root": {
            "id": "r",
            "label": "受众的图",
            "children": [
                {"id": "b1", "label": "原始", "children": []},
                {"id": "b2", "label": "二号", "children": []},
                {"id": "b3", "label": "三号", "children": []},
            ],
        },
    }


def _node(content: dict[str, Any], node_id: str) -> dict[str, Any]:
    stack = [content["root"]]
    while stack:
        node = stack.pop()
        if node["id"] == node_id:
            return node
        stack.extend(node.get("children") or [])
    raise AssertionError(f"节点 {node_id} 不在树里")


def _with_label(base: dict[str, Any], node_id: str, label: str) -> dict[str, Any]:
    mine = copy.deepcopy(base)
    _node(mine, node_id)["label"] = label
    return mine


def _client(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


class Trio:
    """三个身份 + 一张三人都能写的图（与 `test_three_way_collab.py` 同一个形状）。"""

    def __init__(self) -> None:
        tag = uuid4().hex[:8]
        self.a_name = f"aud_a_{tag}"
        self.b_name = f"aud_b_{tag}"
        self.c_name = f"aud_c_{tag}"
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

    def save(self, client: TestClient, content: dict[str, Any], version: int):
        response = client.put(f"/api/mindmaps/{self.map_id}",
                              json={"content": content, "version": version})
        assert response.status_code == 200, response.text
        return response.json()

    def conflicts(self, client: TestClient, *, since: int = 0) -> dict[str, Any]:
        response = client.get(f"/api/mindmaps/{self.map_id}/conflicts",
                              params={"since": since})
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture()
def trio() -> Trio:
    return Trio()


# ---------------------------------------------------------------- 判据 ①②


def test_the_overwritten_person_is_told(trio: Trio) -> None:
    """★ 这个缺口本身：**A 收不到任何回执，但他必须能查到"我的值没了"。**

    形状：三人同一个 base，A 先保存（普通覆盖，回执里 `merge` 是 `null`），B 随后
    保存（合并，B 的值活了、A 的没了），C 再保存（合并，C 活了、B 没了）。

    断言的是**从每个人的视角看到什么**，而不是"库里有什么"：这张表存在的唯一理由
    就是有人会去读它。
    """
    base = trio.base()
    version = trio.record["version"]

    # A：普通覆盖。**他的回执里没有 merge** —— 这正是缺口的那一半，不是 bug。
    receipt_a = trio.save(trio.a, _with_label(base, "b1", "A 的值"), version)
    assert receipt_a["merge"] is None, "A 保存时版本还对得上，不该有合并回执"

    # B：合并。B 的值活了，A 的没了。
    receipt_b = trio.save(trio.b, _with_label(base, "b1", "B 的值"), version)
    assert receipt_b["merge"] is not None, "B 基于旧版本保存，必须走合并"

    # C：再合并。C 的值活了，B 的没了（链式的第二段）。
    receipt_c = trio.save(trio.c, _with_label(base, "b1", "C 的值"), version)
    assert receipt_c["merge"] is not None

    # ---- 从 A 的视角：他被 B 覆盖了，而他手上没有任何回执说过这件事。
    feed_a = trio.conflicts(trio.a)
    lost_a = [item for item in feed_a["notices"] if item["role"] == "lost"]
    assert len(lost_a) == 1, f"A 应该恰好收到一条'被覆盖'：{feed_a['notices']}"
    assert lost_a[0]["node_id"] == "b1"
    assert lost_a[0]["field"] == "label"
    assert lost_a[0]["lost"] == "A 的值", lost_a[0]
    assert lost_a[0]["kept"] == "B 的值", lost_a[0]
    assert lost_a[0]["lost_by"] == feed_a["notices"][0]["lost_by"]

    # A **没有**覆盖过别人，所以不该看到 kept 那一面。
    assert [item for item in feed_a["notices"] if item["role"] == "kept"] == []

    # ---- 从 B 的视角：他覆盖了 A（回执里已经见过），随后又被 C 覆盖（这条是新的）。
    feed_b = trio.conflicts(trio.b)
    kept_b = [item for item in feed_b["notices"] if item["role"] == "kept"]
    lost_b = [item for item in feed_b["notices"] if item["role"] == "lost"]
    assert len(kept_b) == 1, f"B 应该看到'我覆盖了别人'那一条：{feed_b['notices']}"
    assert kept_b[0]["lost"] == "A 的值"
    assert len(lost_b) == 1, f"B 也应该看到自己被 C 覆盖那一条：{feed_b['notices']}"
    assert lost_b[0]["lost"] == "B 的值"
    assert lost_b[0]["kept"] == "C 的值"

    # ---- 从 C 的视角：只覆盖了别人，没被覆盖。
    feed_c = trio.conflicts(trio.c)
    assert [item["role"] for item in feed_c["notices"]] == ["kept"]
    assert feed_c["notices"][0]["lost"] == "B 的值"

    # 读数（`pytest -q -s` 可见）：这三行就是 `docs/SCOPE.md` §3.1.9 那张表的产品侧兑现。
    for who, feed in (("A", feed_a), ("B", feed_b), ("C", feed_c)):
        roles = "、".join(f"{item['role']}={item['lost']}→{item['kept']}"
                         for item in feed["notices"]) or "（空）"
        print(f"[受众] {who} 打开图看到：{roles}")


def test_the_two_roles_are_two_different_sentences(trio: Trio) -> None:
    """`lost` 与 `kept` 是**两件事**，不是同一件事的两种说法。

    一条记录（`kept=B 的值 / lost=A 的值`）对 A 与对 B 意味着相反的东西，所以
    `role` 由**读的人是谁**决定，不是由记录本身决定。这条用例钉的就是那一句：
    同一个 `(node_id, field, kept, lost)` 在两个人的响应里 `role` 不同。
    """
    base = trio.base()
    version = trio.record["version"]
    trio.save(trio.a, _with_label(base, "b1", "A 的值"), version)
    trio.save(trio.b, _with_label(base, "b1", "B 的值"), version)

    a_item = trio.conflicts(trio.a)["notices"][0]
    b_item = trio.conflicts(trio.b)["notices"][0]
    assert a_item["role"] == "lost"
    assert b_item["role"] == "kept"
    # 同一件事的四个字段逐字相同——不同的只有"它跟你什么关系"。
    for name in ("node_id", "field", "kept", "lost"):
        assert a_item[name] == b_item[name], name


# ---------------------------------------------------------------- 判据 ③


def test_silence_when_nothing_was_overwritten(trio: Trio) -> None:
    """★ **没有冲突时一个字都不说。**

    这一条与上面那条同等要紧。缺了它，"你的一处改动被覆盖"会变成每次打开图都响一次
    的噪声——而本项目没有 presence（`contracts/live.py` 判过），噪声的下场是被无视，
    那时真正的那一条也会被无视。

    形状：三人各改**不同**节点，d 档语义下三处都能两全，于是没有任何人被覆盖。
    """
    base = trio.base()
    version = trio.record["version"]
    trio.save(trio.a, _with_label(base, "b1", "A 的值"), version)
    trio.save(trio.b, _with_label(base, "b2", "B 的值"), version)
    trio.save(trio.c, _with_label(base, "b3", "C 的值"), version)

    for who, client in (("A", trio.a), ("B", trio.b), ("C", trio.c)):
        feed = trio.conflicts(client)
        assert feed["notices"] == [], f"{who} 不该收到任何提示：{feed['notices']}"


def test_a_plain_save_without_merge_is_silent(trio: Trio) -> None:
    """单人连续保存（每次都基于当前版本）永远不产生冲突记录。

    这条防的是"把普通覆盖也记一条"那种过度实现：它会让人人都有话说，于是没人听。
    """
    base = trio.base()
    record = trio.record
    for index, label in enumerate(("一", "二", "三")):
        record = trio.save(trio.a, _with_label(base, "b1", label), record["version"])
    assert record["merge"] is None
    assert trio.conflicts(trio.a)["notices"] == []


# ---------------------------------------------------------------- 判据 ④ 与边界


def test_since_cursor_stops_repeating(trio: Trio) -> None:
    """`since` 是"我已经知道到哪一版"，不是服务端的已读标记。

    它要解决的只有一件事：**同一件事别在同一次会话里说两遍**（客户端每收到一帧
    `saved` 就拉一次，而那张图上的旧记录不会自己消失）。
    """
    base = trio.base()
    version = trio.record["version"]
    trio.save(trio.a, _with_label(base, "b1", "A 的值"), version)
    merged = trio.save(trio.b, _with_label(base, "b1", "B 的值"), version)

    feed = trio.conflicts(trio.a)
    assert len(feed["notices"]) == 1
    # A 已经看过第 `merged["version"]` 版之前的一切，再拉一次应当是空的。
    again = trio.conflicts(trio.a, since=merged["version"])
    assert again["notices"] == []
    assert again["since"] == merged["version"]
    # 而"窗口"这个数必须说出来：窗口外查不到与窗口内没有，在界面上是同一句话。
    assert again["window"] == repository.KEEP_VERSIONS


def test_records_outside_the_version_window_are_gone(trio: Trio) -> None:
    """保留窗口与 `mindmap_versions` 同一个（`KEEP_VERSIONS`）。

    判据：一条冲突记录只有在"它提到的那一版还可能被当成 base"时才有用。这里把图
    推过窗口之后，第一条记录必须已经不在——留着它等于告诉用户一件关于**很久以前
    那棵树**的事，而界面上回看不到那一版。
    """
    base = trio.base()
    version = trio.record["version"]
    trio.save(trio.a, _with_label(base, "b1", "A 的值"), version)
    merged = trio.save(trio.b, _with_label(base, "b1", "B 的值"), version)
    assert len(trio.conflicts(trio.a)["notices"]) == 1

    # 把图往前推过整个窗口（每次普通覆盖都在推进窗口，见 `_snapshot`）。
    record = merged
    for index in range(repository.KEEP_VERSIONS + 2):
        record = trio.save(trio.a, _with_label(base, "b1", f"推 {index}"), record["version"])
    assert trio.conflicts(trio.a)["notices"] == []


def test_unknown_map_is_404(trio: Trio) -> None:
    """给一个不存在的 id 查冲突是调用方错了——空列表会被读成"这张图上没有冲突"。"""
    response = trio.a.get(f"/api/mindmaps/{uuid4()}/conflicts")
    assert response.status_code == 404


def test_the_author_of_the_overwritten_version_comes_from_last_owner(trio: Trio) -> None:
    """`lost_by` 的来源是 `mindmaps.last_owner`，**不是** `mindmap_versions.owner`。

    后者记的是墓碑（"这一版被谁顶掉了"），两者恰好差一位。这条用例从库里直接读那一
    列，钉住"它是作者"这个语义——否则某天有人把它改成墓碑语义时，投递会静默地寄给
    错误的人，而所有经过接口的断言仍然是绿的。
    """
    base = trio.base()
    version = trio.record["version"]
    trio.save(trio.a, _with_label(base, "b1", "A 的值"), version)
    trio.save(trio.b, _with_label(base, "b1", "B 的值"), version)

    with repository.connect() as conn:
        row = conn.execute("SELECT last_owner FROM mindmaps WHERE id = ?",
                           (trio.map_id,)).fetchone()
    assert row["last_owner"].startswith("user:"), row
    # 最后一次保存的是 B，所以 `last_owner` 是 B —— 而 A 那条记录里的 `lost_by`
    # 是**当时**的 last_owner（A），两条记录各自带着自己那一刻的归属。
    notices = trio.conflicts(trio.a)["notices"]
    assert notices[0]["lost_by"] != row["last_owner"]
