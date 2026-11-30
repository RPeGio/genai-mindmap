"""版本快照表（`mindmap_versions`）：**三方合并的那个共同祖先**，以及它的两处边界。

第 ③ 环的合并需要 `base`（"你基于的那一版"），而它是**服务端的事实**——客户端说自己
基于哪一版是自证，伪造/发错的后果是把对方真实的改动静默抹掉。所以每次保存成功时，
被覆盖掉的那一版会落进这张表。

这个文件钉四件事，每一件都是一条"错了就静默出错"的判据：

1. **保存一次之后，表里有 `version = 1`**。没有它，第二次保存就合不了（409），而界面上
   看起来与"合并不支持"完全一样。
2. **基于两版之前的 `base` 仍然能合**。这证明 `base` 是"客户端报的那个版本"而不是"最新
   的上一版"——两者的差别在"一个人存了三次、另一个才存一次"时才会暴露，而那时拿错了
   基的合并会静默丢掉中间那两次改动。
3. **`KEEP_VERSIONS` 之外的快照会被清掉，被清之后那次保存退回 409**。这是自动合并的
   适用窗口；窗口外不是"合得差一点"，是"不猜"。
4. **删图连快照一起删**。留着的话，同 id 的图被重新建出来（导入旧 JSON）之后，下一次
   保存会拿一棵**不属于这张图**的树当共同祖先，合出来的东西既不是旧图也不是新图，而
   它通得过契约校验。
"""
from __future__ import annotations

from contextlib import closing

from fastapi.testclient import TestClient

from app.main import app
from app.mindmaps import repository

PASSWORD = "password123"


def _register(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


def _tree(label: str = "共享的图") -> dict:
    return {"title": label,
            "root": {"id": "r", "label": label,
                     "children": [{"id": "c", "label": "子", "children": []}]}}


def _create(client: TestClient) -> dict:
    response = client.post("/api/mindmaps", json={"content": _tree()})
    assert response.status_code == 201, response.text
    return response.json()


def _with_label(content: dict, label: str) -> dict:
    """同一棵树，换掉标题与 `c` 的 label —— "改了一处"的最小形状。"""
    copy = {"title": label, "root": {"id": "r", "label": label, "children": [
        {"id": "c", "label": label, "children": []}]}}
    assert content  # 参数只用来说明"基于上一份"
    return copy


def _snapshot_versions(map_id: str) -> list[int]:
    with closing(repository.connect()) as conn, conn:
        rows = conn.execute(
            "SELECT version FROM mindmap_versions WHERE map_id = ? ORDER BY version",
            (map_id,)).fetchall()
    return [int(row["version"]) for row in rows]


def test_the_first_save_leaves_the_base_behind():
    """保存一次之后，表里有 `version = 1`：那是下一次保存（如果过期）要用的基。"""
    alice = _register("ver_first")
    record = _create(alice)

    assert _snapshot_versions(record["id"]) == [], "建图时不存快照（第一次保存时才被覆盖）"

    response = alice.put(f"/api/mindmaps/{record['id']}",
                         json={"version": 1, "content": _with_label(record["content"], "第二版")})
    assert response.status_code == 200, response.text

    assert _snapshot_versions(record["id"]) == [1]


def test_a_base_two_versions_old_still_merges():
    """基于两版之前的 `base` 仍然能合：`base` 是"客户端报的那一版"，不是"上一版"。"""
    alice = _register("ver_old_base")
    record = _create(alice)
    map_id = record["id"]
    version_1_content = record["content"]

    # 第 2、3 次保存由 Alice 连续做完（模拟"她存了三次，B 才存一次"）。
    for label in ("第二版", "第三版"):
        response = alice.put(f"/api/mindmaps/{map_id}",
                             json={"version": alice.get(f"/api/mindmaps/{map_id}").json()["version"],
                                   "content": _with_label(version_1_content, label)})
        assert response.status_code == 200, response.text

    # B 手里还是 `version = 1` 那一份，改的是另一个地方。
    stale = _with_label(version_1_content, "共享的图")
    stale["root"]["children"][0]["label"] = "B 改的子"
    merged = alice.put(f"/api/mindmaps/{map_id}", json={"version": 1, "content": stale})

    assert merged.status_code == 200, merged.text
    assert merged.json()["merge"] is not None, "基于旧版本却走了覆盖，基线被用错了"
    final = alice.get(f"/api/mindmaps/{map_id}").json()["content"]
    assert final["root"]["label"] == "第三版", "Alice 后来那几次改动必须还在"
    assert final["root"]["children"][0]["label"] == "B 改的子", "B 的改动也必须落地"


def test_snapshots_older_than_the_window_are_dropped_and_that_save_falls_back(monkeypatch):
    """`KEEP_VERSIONS` 之外的基会被清掉，那时那次保存退回 409 —— **窗口外不猜**。

    窗口把 `KEEP_VERSIONS` 调成 1 造出来（真实值是 20，靠 20 次保存来测太慢，而那 20 次的
    行为与这里的 2 次完全同形）。
    """
    monkeypatch.setattr(repository, "KEEP_VERSIONS", 1)
    alice = _register("ver_window")
    record = _create(alice)
    map_id = record["id"]
    original = record["content"]

    for label in ("第二版", "第三版"):
        current = alice.get(f"/api/mindmaps/{map_id}").json()
        response = alice.put(f"/api/mindmaps/{map_id}",
                             json={"version": current["version"],
                                   "content": _with_label(current["content"], label)})
        assert response.status_code == 200, response.text

    assert _snapshot_versions(map_id) == [2], "只留最近 1 版：version 1 的快照该被清掉"

    stale = alice.put(f"/api/mindmaps/{map_id}",
                      json={"version": 1, "content": _with_label(original, "基于第一版")})
    assert stale.status_code == 409, "基线不在了就该退回人肉三选，不许猜"
    assert stale.json()["code"] == "version_conflict"


def test_deleting_a_map_takes_its_snapshots_with_it():
    """删图连快照一起删——留着的话，同 id 的图被重建之后会拿别人的树当基。"""
    alice = _register("ver_delete")
    record = _create(alice)
    map_id = record["id"]
    alice.put(f"/api/mindmaps/{map_id}",
              json={"version": 1, "content": _with_label(record["content"], "第二版")})
    assert _snapshot_versions(map_id) == [1]

    assert alice.delete(f"/api/mindmaps/{map_id}").status_code == 204
    assert _snapshot_versions(map_id) == []
