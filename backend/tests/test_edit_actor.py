"""`edit_events.owner`：**"谁改的"从记不住变成读得出**（协作五环第 ① 环）。

## 这一环的真实缺口不是"没记"，是"没读"

`docs/SCOPE.md` §3.1 的原话是「`edit_events.actor` 只有 `'user' | 'agent'`，多人协作
最基础的那句「谁改了什么」在数据层就不成立」。前半句至今成立——`actor` 只有两个值，
它回答"谁有能动性"（人 / 模型），**永远分不出张三和李四**。

但"哪一个人"这个事实早就在表里了：`edit_events.owner` 这一列从 2026-11 起由
`router._record_edits` 传 `current_owner()` 写入，实测真库里 574 行已有 9 行带
`guest:` 身份。所以这一环补的是读路径：契约把它暴露出来（`owner` / `actor_name` /
`actor_is_me`），界面把它念出来。

这一组用例钉四件事：

  1. **两个人可区分**：A 改的、B 读，读到的 `owner` 是 A、`actor_name` 是 A 的名字、
     `actor_is_me` 是 `False`；A 自己读是 `True`。
  2. **老数据不变成错误**：`owner` 为空的那些行读出来是 `None`（不是空串、不是 500），
     且 `actor_is_me` 为 `False`——"谁都不知道"不等于"就是我"。
  3. **游客是身份，但没有名字**：`guest:<uuid>` 能区分 A 和 B，`actor_name` 是 `None`。
  4. **`users` 里查不到的 id 不让整行消失**：`LEFT JOIN` 不是 `INNER JOIN`。

## 为什么 `owner` 为空时不补猜

拿 `mindmaps.owner`（图的创建者）去填历史事件的 `owner` 是编造：一张图可以被多个
用户改过，"图是谁建的"和"这一条是谁改的"是两件事。SCOPE 里对 `origin` 字段的处理
是同一条取向——**unknown 就写 unknown，不写猜出来的值**。所以历史行一律 `None`，
界面念"未知用户"。这条由 `test_historical_rows_read_as_unknown_not_guessed` 钉着。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.contracts.edits import EditEventIn
from app.main import app
from app.mindmaps import edits

PASSWORD = "password123"

CONTENT = {
    "title": "示例",
    "root": {
        "id": "root",
        "label": "主题",
        "children": [
            {"id": "a", "label": "子节点", "children": []},
        ],
    },
}

EVENT = {
    "actor": "user",
    "kind": "update",
    "field": "label",
    "node_id": "a",
    "before": "很长很长的标题",
    "after": "短标题",
    "depth": 2,
    "at": "2026-11-17T09:31:02.123Z",
}


def _browser() -> TestClient:
    """一个干净的浏览器（不带任何 cookie）。"""
    return TestClient(app)


def _signup(client: TestClient, username: str) -> str:
    """注册并**直接登录**（`POST /auth/register` 返回 201 + 会话 cookie）。"""
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _create(client: TestClient) -> str:
    response = client.post("/api/mindmaps", json={"content": CONTENT, "events": [EVENT]})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _rows(client: TestClient, map_id: str) -> list[dict]:
    response = client.get(f"/api/mindmaps/{map_id}/edits")
    assert response.status_code == 200, response.text
    return response.json()


def _my_id(client: TestClient) -> str:
    """`/auth/me` 里的 user id。从会话读回来，而不是把注册返回的 id 传一圈。"""
    response = client.get("/api/auth/me")
    assert response.status_code == 200, response.text
    return response.json()["user"]["id"]


# ---------------------------------------------------------------- 两个人可区分


def test_two_users_are_told_apart_by_the_ledger():
    """**这一环的验收**：A 改一次，B 读到的是"A 改的"，不是"有人改的"。

    现在还没有成员表（第 ② 环），所以 B 改不了这张图（写限主，403 `map_forbidden`）。
    但**读是共享的**，而"谁改的"正是读侧的问题——所以这一环不需要第 ② 环就能验。
    这也是本文件用两次注册而不是两条直插的原因：走完整条真实链路
    （注册 → cookie → 中间件 → `current_owner()` → INSERT），
    直插只能证明 `record()` 会存，证明不了 `router` 真的把用户传下去了。
    """
    alice = _browser()
    alice_id = _signup(alice, "alice")
    map_id = _create(alice)

    mine = _rows(alice, map_id)
    assert len(mine) == 1
    assert mine[0]["owner"] == f"user:{alice_id}"
    assert mine[0]["actor_name"] == "alice"
    assert mine[0]["actor_is_me"] is True

    bob = _browser()
    _signup(bob, "bob")
    theirs = _rows(bob, map_id)

    # 读共享：bob 看得见这张图与它的账本。
    assert len(theirs) == 1
    # 但同一行在 bob 眼里**不是他改的**，而名字仍然是 alice 的。
    assert theirs[0]["owner"] == f"user:{alice_id}"
    assert theirs[0]["actor_name"] == "alice"
    assert theirs[0]["actor_is_me"] is False


def test_the_same_row_reads_differently_for_different_readers():
    """同一行、两个读者、`owner` 完全相同而 `actor_is_me` 相反。

    单独一条用例的理由：`actor_is_me` 是**读者相关**的量，把它与 `owner` 混在一次
    断言里，将来若有人把它改成"从 owner 前缀推"，上面那条用例仍可能绿——只要那行
    恰好是 alice 自己读。这里把两个读者的读数并排放。
    """
    alice = _browser()
    _signup(alice, "alice")
    map_id = _create(alice)

    bob = _browser()
    _signup(bob, "bob")

    as_alice = _rows(alice, map_id)[0]
    as_bob = _rows(bob, map_id)[0]

    assert as_alice["owner"] == as_bob["owner"]
    assert as_bob["actor_name"] == as_alice["actor_name"]
    assert as_alice["actor_is_me"] is True
    assert as_bob["actor_is_me"] is False


def test_bob_can_read_but_not_write_and_that_is_still_true():
    """第 ② 环（成员表）之前，"两个人改同一张图"**测不了**——这条把它钉成事实。

    它的价值不在断言本身（`test_map_delete` / `test_api` 已经钉过写限主），而在于
    **它和上面那两条放在同一个文件里**：读侧已经能区分两个人，写侧还只有创建者能写。
    将来第 ② 环把成员表做进去时，这条会红——那一刻它就是一个正确的提醒：
    改它的同时该把"两个人各改一次、账本两条 owner 不同"补进来。
    """
    alice = _browser()
    _signup(alice, "alice")
    map_id = _create(alice)

    bob = _browser()
    _signup(bob, "bob")
    response = bob.put(
        f"/api/mindmaps/{map_id}",
        json={"content": {**CONTENT, "title": "bob 想改"}, "version": 1,
              "events": [EVENT]},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "map_forbidden"
    # 拒了就该一条事件都没写进去：账本仍然只有 alice 那一条。
    assert len(_rows(alice, map_id)) == 1


# ---------------------------------------------------------------- 三态


def test_historical_rows_read_as_unknown_not_guessed():
    """老数据（`owner=''`）：读出来是 `None`，**不崩、不猜、也不算成"我"**。

    真库里 574 行有 565 行是空串。它们不是"错误数据"，也不是"某个人改的"——它们是
    "这一条发生在记身份之前"。三件事同时成立才算对：

      - `owner` 是 `None` 而不是 `""`（空串在 JSON 里会读成一个值）；
      - `actor_name` 是 `None`（没有名字可给）；
      - `actor_is_me` 是 `False`——**这条最要紧**：空串与"没有身份的人"的 owner
        相等，若判据只写 `owner == me`，历史行会被念成"你改的"。
    """
    alice = _browser()
    _signup(alice, "alice")
    map_id = _create(alice)

    # 一条身份之前的老行：`record()` 的缺省 owner 就是空串，与历史写入路径同一个值。
    edits.record(map_id, [EditEventIn(**{**EVENT, "at": "2025-01-01T00:00:00.000Z"})])

    rows = _rows(alice, map_id)
    assert len(rows) == 2
    old = next(row for row in rows if row["at"].startswith("2025-"))
    assert old["owner"] is None
    assert old["actor_name"] is None
    assert old["actor_is_me"] is False
    # 新行不受影响：同一次读里两种状态并存，这正是历史数据的样子。
    fresh = next(row for row in rows if row["at"].startswith("2026-"))
    assert fresh["actor_is_me"] is True


def test_a_guest_is_an_identity_without_a_name():
    """`guest:<uuid>` 能区分 A 和 B，但**没有名字**，也不该被当成"我"。

    游客身份是浏览器 cookie 里的 uuid（`auth/identity.py`）。它足以回答"是不是同一个人
    "，回答不了"这个人叫什么"。所以 `actor_name` 是 `None` 而不是编一个"游客1"——
    后者会让两个不同游客看起来像同一个人。
    """
    alice = _browser()
    _signup(alice, "alice")
    map_id = _create(alice)

    edits.record(map_id, [EditEventIn(**{**EVENT, "at": "2026-11-18T00:00:00.000Z"})],
                 owner="guest:0123456789abcdef")

    rows = _rows(alice, map_id)
    guest = next(row for row in rows if row["at"].startswith("2026-11-18"))
    assert guest["owner"] == "guest:0123456789abcdef"
    assert guest["actor_name"] is None
    # 游客不是 alice：读这张图的人是 alice，那一条不是她做的。
    assert guest["actor_is_me"] is False


def test_an_owner_with_no_user_row_does_not_drop_the_event():
    """`LEFT JOIN` 不是 `INNER JOIN`：`users` 里查不到的 id 让整行**不能消失**。

    这个状态真会发生：账号被删、或者从别的库迁来的事件。用 `INNER JOIN` 时这些行会
    从明细里静默消失——"账本少了 200 条"比"有 200 条不知道是谁"糟得多，因为前者
    看起来像"那段时间没人改过"。
    """
    alice = _browser()
    _signup(alice, "alice")
    map_id = _create(alice)

    edits.record(map_id, [EditEventIn(**{**EVENT, "at": "2026-11-19T00:00:00.000Z"})],
                 owner="user:一个不存在的账号")

    rows = _rows(alice, map_id)
    assert len(rows) == 2
    orphan = next(row for row in rows if row["at"].startswith("2026-11-19"))
    assert orphan["owner"] == "user:一个不存在的账号"
    assert orphan["actor_name"] is None
    assert orphan["actor_is_me"] is False


def test_the_agent_bucket_still_says_model_not_a_person():
    """`actor='agent'` 那批的 `owner` 是"谁按的扳机"，不是"谁改的"。

    生成落画布是模型改的，`owner` 记的是发起这次生成的人。两个字段各答一件事，
    混起来会把"模型改的"念成"张三改的"——`contracts/edits.py` 文件头对 `repair`
    那条同样的分工（`actor` 答能动性，`kind` 答动作）。这里只钉数据形状，读法在
    前端 `ledger.ts::whoOf`（`agent` 一律念"模型"，不看 owner）。
    """
    alice = _browser()
    _signup(alice, "alice")
    map_id = _create(alice)

    # 走 HTTP 而不是 `edits.record()`：这条要验的正是"路由把当前用户传下去了"。
    response = alice.put(
        f"/api/mindmaps/{map_id}",
        json={"content": {**CONTENT, "title": "生成过一次"}, "version": 1,
              "events": [{**EVENT, "actor": "agent", "kind": "generate",
                          "field": None, "node_id": None, "node_count": 7,
                          "at": "2026-11-20T00:00:00.000Z"}]},
    )
    assert response.status_code == 200, response.text

    rows = _rows(alice, map_id)
    generated = next(row for row in rows if row["at"].startswith("2026-11-20"))
    assert generated["actor"] == "agent"
    assert generated["owner"] == f"user:{_my_id(alice)}"
    # 数据层上它就是"alice 那次生成"，读法（念"模型"）在前端，见 docstring。
    assert generated["actor_is_me"] is True
