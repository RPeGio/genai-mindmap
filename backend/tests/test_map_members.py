"""成员表：`read` / `write` / `manage` 三档，以及**判据只有一处**。

这一环（协作五环的第 ② 环）之前，`PUT /api/mindmaps/{id}` 对非创建者一律 403
`map_forbidden`，于是"两个人各改一张图"在接口层**发不出去**——它不是一个没做的功能，
是一个让第 ③ 环（CRDT）的实验搭不起来的阻塞点（`docs/SCOPE.md` §3.1.2）。

这些用例钉六件事：

1. **创建者隐式 `manage`**，成员表里没有他那一行（`is_owner=True` 自证）。
2. **`write` 就是这一环的全部产品变化**：被授权的 B 能保存，未授权的 C 仍然 403。
3. **`write` 不等于 `manage`**：B 删不掉这张图，也改不了成员——否则 write 就悄悄
   等于 manage，而"只让他改内容"这件事就没法表达了。
4. **撤销之后立刻回到 403**：不然"收回权限"只是界面上少了一行。
5. **两个人的改动在账本里是两个 owner**——第 ① 环的价值在这里第一次兑现：合并要不要
   紧，取决于事后能不能分清那两处改动分别是谁的。
6. **表与值域对得上**：DDL 的 `CHECK`、契约的 `MEMBER_ROLES`、清场表清单三处说的是
   同一件事。少一处就是"注释说必须同时、而没有判据"那一类。

`read` 一档**没有**对应的行为差异用例：本仓的读本来就是共享的（`GET /mindmaps` 返回
全部图），所以 `read` 记的是意图，行为要等第 ③ 环之后才有。给它编一条"只有成员能读"
的断言，等于把这一环悄悄扩成"收紧读"，那会一次改掉列表页与 7 条既有用例。
"""
from __future__ import annotations

import re
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.contracts.mindmaps import MEMBER_ROLES
from app.db import schema as schema_module
from app.main import app
from app.mindmaps import repository
from conftest import guest_client

PASSWORD = "password123"
SCHEMA_SOURCE = Path(__file__).resolve().parents[1] / "app" / "db" / "schema.py"


def _register(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


def _tree(title: str = "共享的图") -> dict:
    return {"title": title,
            "root": {"id": "r", "label": title,
                     "children": [{"id": "c", "label": "子", "children": []}]}}


def _create(client: TestClient, title: str = "共享的图") -> dict:
    response = client.post("/api/mindmaps", json={"content": _tree(title)})
    assert response.status_code == 201, response.text
    return response.json()


def _event(label: str) -> dict:
    return {"actor": "user", "kind": "update", "node_id": "c", "field": "label",
            "before": "子", "after": label, "at": "2026-11-30T10:00:00Z"}


def _grant(client: TestClient, map_id: str, username: str, role: str):
    return client.post(f"/api/mindmaps/{map_id}/members",
                       json={"username": username, "role": role})


def _owner_id_of(client: TestClient, map_id: str, username: str) -> str:
    """成员表里那个人的 owner 串（`user:<uuid>`）。找不到就断言失败。"""
    response = client.get(f"/api/mindmaps/{map_id}/members")
    assert response.status_code == 200, response.text
    for member in response.json()["members"]:
        if member["name"] == username:
            return member["owner_id"]
    raise AssertionError(f"成员表里没有 {username}：{response.json()}")


def _rows(map_id: str) -> list[dict]:
    with closing(repository.connect()) as conn, conn:
        return [dict(row) for row in conn.execute(
            "SELECT owner_id, role FROM map_members WHERE map_id = ? ORDER BY owner_id",
            (map_id,)).fetchall()]


# ---------------------------------------------------------------- 创建者


def test_the_creator_is_implicitly_manage():
    """创建者在名单里，但**不是成员表的一行**：`is_owner=True`、`created_at=None`。

    这是"我的图"这个语义的唯一来源（`mindmaps.owner`）。往表里再写一条 manage 记录
    就等于同一件事两个来源，删掉其中一处之后判据会给出自相矛盾的答案。
    """
    alice = _register("mem_owner_a")
    created = _create(alice)

    response = alice.get(f"/api/mindmaps/{created['id']}/members")

    assert response.status_code == 200
    body = response.json()
    assert [item["role"] for item in body["members"]] == ["manage"]
    owner = body["members"][0]
    assert owner["is_owner"] is True
    assert owner["is_me"] is True
    assert owner["created_at"] is None, "创建者没有'被授权'的时刻"
    assert owner["name"] == "mem_owner_a"
    assert _rows(created["id"]) == [], "创建者不该落成成员表里的一行"


def test_the_members_table_is_empty_right_after_creation():
    """新图没有任何显式授权。这条同时是上面那条的反面判据。"""
    alice = _register("mem_empty_a")
    created = _create(alice)

    assert _rows(created["id"]) == []


# ---------------------------------------------------------------- write 档


def test_a_granted_writer_can_save_the_map():
    """**这一环的核心变化**：B 被授 `write` 之后，`PUT` 从 403 变成 200。"""
    alice, bob = _register("mem_write_a"), _register("mem_write_b")
    created = _create(alice)
    assert bob.put(f"/api/mindmaps/{created['id']}",
                   json={"content": _tree("B 的版本"), "version": 1}).status_code == 403

    grant = _grant(alice, created["id"], "mem_write_b", "write")
    assert grant.status_code == 200, grant.text
    assert [item["role"] for item in grant.json()["members"]
            if not item["is_owner"]] == ["write"]

    saved = bob.put(f"/api/mindmaps/{created['id']}",
                    json={"content": _tree("B 的版本"), "version": 1})

    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 2
    assert saved.json()["content"]["title"] == "B 的版本"


def test_a_stranger_still_gets_403():
    """未被授权的 C 仍然是 403 `map_forbidden`——放开的是"被授权的人"，不是所有人。"""
    alice, carol = _register("mem_stranger_a"), _register("mem_stranger_c")
    created = _create(alice)

    response = carol.put(f"/api/mindmaps/{created['id']}",
                         json={"content": _tree("C 的版本"), "version": 1})

    assert response.status_code == 403
    assert response.json()["code"] == "map_forbidden"
    # 文案审计：只说"没权限、可以另存为"，不再提"成员表/让有权的人加你"这类内部路径
    assert response.json()["message"] == "你没有改的权限，可以另存为"
    assert "成员" not in response.json()["message"]


def test_a_writer_cannot_delete_the_map():
    """`write` 删不掉：写内容与毁掉整张图是两档。"""
    alice, bob = _register("mem_del_a"), _register("mem_del_b")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_del_b", "write").status_code == 200

    response = bob.delete(f"/api/mindmaps/{created['id']}")

    assert response.status_code == 403
    assert response.json()["code"] == "map_forbidden"
    assert repository.get_map(created["id"]) is not None, "被拒的删除不许留副作用"


def test_a_writer_cannot_grant_members():
    """`write` 不能给自己开权限——否则 write 悄悄等于 manage。"""
    alice, bob = _register("mem_grant_a"), _register("mem_grant_b")
    _register("mem_grant_c")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_grant_b", "write").status_code == 200

    response = _grant(bob, created["id"], "mem_grant_c", "write")

    assert response.status_code == 403
    assert response.json()["code"] == "map_forbidden"
    # C 什么都没拿到。
    body = alice.get(f"/api/mindmaps/{created['id']}/members").json()
    assert {item["name"] for item in body["members"]} == {"mem_grant_a", "mem_grant_b"}


def test_read_role_decides_who_sees_the_row_but_not_who_can_open_it():
    """`read` 档现在**有**行为差异：它决定这张图出不出现在你的「我的历史」里。

    单图读仍然共享（B 拿 id 就打得开），所以这一档管的不是"能不能打开"，而是"列不列
    出来"。这条分叉是 2026-11 的列表隔离带来的：在此之前 `read` 与"完全没被授权"在
    任何路径上都一样，那样一张成员表里有一档是空的。

    三件事一起断言，因为它们的方向必须同时成立，只测一条会掩盖另一条：
      ① 被授 `read` → 他的列表里有这张；
      ② 没被授权的游客 → 列表里**没有**，但拿着 id 打 `GET /mindmaps/{id}` 是 200；
      ③ `read` 不能写。
    """
    alice, bob = _register("mem_read_a"), _register("mem_read_b")
    created = _create(alice)

    assert _grant(alice, created["id"], "mem_read_b", "read").status_code == 200

    # ② 没被授权的人：列表里没有它。
    stranger = guest_client()
    assert created["id"] not in {item["id"] for item in stranger.get("/api/mindmaps").json()}
    # 但拿着 id 读得到——单图读共享，这一档没有收紧它。
    assert stranger.get(f"/api/mindmaps/{created['id']}").status_code == 200
    # ① 被授 read 的人：列表里有它。
    assert created["id"] in {item["id"] for item in bob.get("/api/mindmaps").json()}
    assert bob.get(f"/api/mindmaps/{created['id']}").status_code == 200
    # ③ 但 read 不能写。
    assert bob.put(f"/api/mindmaps/{created['id']}",
                   json={"content": _tree("不该成功"), "version": 1}).status_code == 403


# ---------------------------------------------------------------- manage 档


def test_a_granted_manager_can_delete_the_map():
    """`manage` 能删。删完之后成员行一起消失（不留指向不存在图的授权）。"""
    alice, bob = _register("mem_mgr_a"), _register("mem_mgr_b")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_mgr_b", "manage").status_code == 200
    assert len(_rows(created["id"])) == 1, "先证明成员表里真的有东西"

    assert bob.delete(f"/api/mindmaps/{created['id']}").status_code == 204

    assert repository.get_map(created["id"]) is None
    assert _rows(created["id"]) == [], "图没了，指向它的授权也不该留下"


def test_a_granted_manager_can_grant_others():
    """`manage` 能管成员：这是"另一个人也能管这张图"的全部内容。"""
    alice, bob = _register("mem_chain_a"), _register("mem_chain_b")
    _register("mem_chain_c")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_chain_b", "manage").status_code == 200

    response = _grant(bob, created["id"], "mem_chain_c", "write")

    assert response.status_code == 200, response.text
    roles = {item["name"]: item["role"] for item in response.json()["members"]}
    assert roles == {"mem_chain_a": "manage", "mem_chain_b": "manage",
                     "mem_chain_c": "write"}


def test_granting_the_creator_is_refused():
    """创建者本来就是 manage，再写一行只会造出第二个真相 → 400。"""
    alice = _register("mem_self_a")
    created = _create(alice)

    response = _grant(alice, created["id"], "mem_self_a", "read")

    assert response.status_code == 400
    assert response.json()["code"] == "member_is_owner"
    assert _rows(created["id"]) == []


def test_revoking_the_creator_is_refused():
    """创建者的 manage 来自 `mindmaps.owner`，收不掉（要换人就该做"转让"）。"""
    alice = _register("mem_keep_a")
    created = _create(alice)
    owner_id = _owner_id_of(alice, created["id"], "mem_keep_a")

    response = alice.delete(f"/api/mindmaps/{created['id']}/members/{owner_id}")

    assert response.status_code == 400
    assert response.json()["code"] == "member_is_owner"
    # 他还是能写——收不掉这件事必须真的没生效。
    assert alice.put(f"/api/mindmaps/{created['id']}",
                     json={"content": _tree("还是我的"), "version": 1}).status_code == 200


# ---------------------------------------------------------------- 撤销 / 改角色


def test_revoking_takes_the_write_away_immediately():
    """撤销之后立刻回到 403。不然"收回权限"只是界面上少一行。"""
    alice, bob = _register("mem_rev_a"), _register("mem_rev_b")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_rev_b", "write").status_code == 200
    bob_id = _owner_id_of(alice, created["id"], "mem_rev_b")
    assert bob.put(f"/api/mindmaps/{created['id']}",
                   json={"content": _tree("能写"), "version": 1}).status_code == 200

    revoked = alice.delete(f"/api/mindmaps/{created['id']}/members/{bob_id}")

    assert revoked.status_code == 200, revoked.text
    assert [item["name"] for item in revoked.json()["members"]] == ["mem_rev_a"]
    assert bob.put(f"/api/mindmaps/{created['id']}",
                   json={"content": _tree("又不行了"), "version": 2}).status_code == 403


def test_revoking_twice_is_404():
    """第二次撤回是 404 `member_not_found`：报成成功会让"我撤了他怎么还能改"无从排查。"""
    alice = _register("mem_twice_a")
    _register("mem_twice_b")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_twice_b", "write").status_code == 200
    bob_id = _owner_id_of(alice, created["id"], "mem_twice_b")

    assert alice.delete(f"/api/mindmaps/{created['id']}/members/{bob_id}").status_code == 200
    again = alice.delete(f"/api/mindmaps/{created['id']}/members/{bob_id}")

    assert again.status_code == 404
    assert again.json()["code"] == "member_not_found"


def test_granting_twice_updates_the_role_in_place():
    """upsert：一行、角色被改、`created_at` 不动。

    `created_at` 不动是刻意的：它回答"这个人是什么时候被拉进来的"，跟着角色一起刷新
    会让"最近授权了谁"这条问法失去意义。
    """
    alice = _register("mem_up_a")
    _register("mem_up_b")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_up_b", "read").status_code == 200
    with closing(repository.connect()) as conn, conn:
        first = conn.execute(
            "SELECT created_at FROM map_members WHERE map_id = ?", (created["id"],)
        ).fetchone()["created_at"]

    assert _grant(alice, created["id"], "mem_up_b", "manage").status_code == 200

    rows = _rows(created["id"])
    assert len(rows) == 1, f"改角色不该多出一行：{rows}"
    assert rows[0]["role"] == "manage"
    with closing(repository.connect()) as conn, conn:
        again = conn.execute(
            "SELECT created_at FROM map_members WHERE map_id = ?", (created["id"],)
        ).fetchone()["created_at"]
    assert again == first, "改角色不该刷新 created_at"


# ---------------------------------------------------------------- 拒绝的形状


def test_granting_an_unknown_username_is_404():
    """用户名打错了 → 404 `member_unknown_user`，而不是静默加一行匹配不上的授权。"""
    alice = _register("mem_ghost_a")
    created = _create(alice)

    response = _grant(alice, created["id"], "没有人叫这个名", "write")

    assert response.status_code == 404
    assert response.json()["code"] == "member_unknown_user"
    assert _rows(created["id"]) == []


def test_an_invalid_role_is_refused_by_the_contract():
    """角色只有三档，第四个值在契约层就被拒（422），进不到库层。"""
    alice = _register("mem_bad_a")
    _register("mem_bad_b")
    created = _create(alice)

    response = _grant(alice, created["id"], "mem_bad_b", "admin")

    assert response.status_code == 422
    assert _rows(created["id"]) == []


def test_members_of_a_missing_map_is_404():
    alice = _register("mem_404_a")
    assert alice.get("/api/mindmaps/no-such-map/members").status_code == 404
    assert _grant(alice, "no-such-map", "mem_404_a", "write").status_code == 404


def test_anyone_who_can_read_can_see_the_member_list():
    """成员名单对"能读这张图的人"都可见（与"读共享"同一口径），且 `is_me` 由服务端算。

    对非成员隐藏名单会编出一条新的可见性规则（"谁能看谁能管"），而这一环没有那条需求；
    名单本身不含秘密——它说的是"这个人被授权了"，不是"这个人的口令"。
    """
    alice, bob, carol = (_register("mem_vis_a"), _register("mem_vis_b"),
                         _register("mem_vis_c"))
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_vis_b", "write").status_code == 200

    response = carol.get(f"/api/mindmaps/{created['id']}/members")

    assert response.status_code == 200
    body = response.json()
    assert {item["name"] for item in body["members"]} == {"mem_vis_a", "mem_vis_b"}
    assert all(item["is_me"] is False for item in body["members"])
    # 名单里的 is_me 换个人就变了——它是"读的人是谁"的函数，不是数据的属性。
    mine = bob.get(f"/api/mindmaps/{created['id']}/members").json()
    assert [item["name"] for item in mine["members"] if item["is_me"]] == ["mem_vis_b"]


# ---------------------------------------------------------------- 第 ① 环在这里兑现


def test_two_writers_leave_two_different_owners_in_the_ledger():
    """**A 改一次、B 改一次，账本里是两个不同的 owner。**

    这是第 ① 环（`edit_events.owner`）的价值第一次兑现：第 ② 环让"两个人各改一次"发得
    出去，第 ① 环让事后能分清那两处改动分别是谁的。少了后者，第 ③ 环的合并成功/失败
    都归因不了。

    读的是**接口**（`GET /mindmaps/{id}/edits`）而不是 `edits.recent()` 直调：`actor_is_me`
    由服务端按"当前请求是谁"算（`ContextVar`），直调时没有请求上下文，那个字段恒为假——
    用它断言就等于把一条恒真的东西当成证据。
    """
    alice, bob = _register("mem_led_a"), _register("mem_led_b")
    created = _create(alice)
    assert _grant(alice, created["id"], "mem_led_b", "write").status_code == 200
    alice_owner = _owner_id_of(alice, created["id"], "mem_led_a")
    bob_owner = _owner_id_of(alice, created["id"], "mem_led_b")

    first = alice.put(f"/api/mindmaps/{created['id']}",
                      json={"content": _tree("A 改的"), "version": 1,
                            "events": [_event("A 改的")]})
    assert first.status_code == 200, first.text
    second = bob.put(f"/api/mindmaps/{created['id']}",
                     json={"content": _tree("B 改的"), "version": 2,
                           "events": [_event("B 改的")]})
    assert second.status_code == 200, second.text

    rows = alice.get(f"/api/mindmaps/{created['id']}/edits?limit=10").json()

    assert len(rows) == 2, f"两次保存该留两条事件：{rows}"
    assert {row["owner"] for row in rows} == {alice_owner, bob_owner}, \
        "两条事件必须属于不同的 owner——这就是'两个人各改一次'在数据上的样子"
    assert {row["actor_name"] for row in rows} == {"mem_led_a", "mem_led_b"}
    assert [row["actor_is_me"] for row in rows
            if row["actor_name"] == "mem_led_a"] == [True]
    assert all(row["actor_is_me"] is False for row in rows
               if row["actor_name"] == "mem_led_b"), "B 的改动对 A 来说不是'我改的'"


def test_the_same_writer_twice_still_uses_one_owner():
    """同一个人改两次：两条事件、同一个 owner。反面判据，防"每次保存换一个身份"。"""
    alice = _register("mem_same_a")
    created = _create(alice)
    assert alice.put(f"/api/mindmaps/{created['id']}",
                     json={"content": _tree("一"), "version": 1,
                           "events": [_event("一")]}).status_code == 200
    assert alice.put(f"/api/mindmaps/{created['id']}",
                     json={"content": _tree("二"), "version": 2,
                           "events": [_event("二")]}).status_code == 200

    rows = alice.get(f"/api/mindmaps/{created['id']}/edits?limit=10").json()

    assert len(rows) == 2
    assert len({row["owner"] for row in rows}) == 1
    assert all(row["actor_is_me"] is True for row in rows)


# ---------------------------------------------------------------- 三处值域与清场清单


def test_the_three_role_sources_agree():
    """DDL 的 `CHECK`、契约的 `MEMBER_ROLES`、`TABLES_IN_CLEAR_ORDER` 说的是同一件事。

    这是"注释说必须同时、而没有判据"那一类的正解：三份值域在 SQL / Python 契约 / 清场
    清单里各有一份，任何一处单独改动都会让另外两处说谎——而"说谎"的表现是"写错的角色
    落成一行永远不匹配任何档位的授权"或者"图清空了、授权还在"。
    """
    text = SCHEMA_SOURCE.read_text(encoding="utf-8")
    check = re.search(r"CHECK \(role IN \(([^)]*)\)\)", text)
    assert check is not None, "DDL 里找不到 map_members 的 role CHECK"
    declared = tuple(item.strip().strip("'") for item in check.group(1).split(","))

    assert declared == MEMBER_ROLES, f"DDL 的 CHECK {declared} 与契约 {MEMBER_ROLES} 不一致"
    assert "map_members" in schema_module.TABLES_IN_CLEAR_ORDER, \
        "清场清单里没有 map_members：每测试清库会留下上一轮的授权"
    assert "map_members" not in schema_module.INCREMENTAL_COLUMNS, \
        "新表靠 DDL 的 CREATE TABLE IF NOT EXISTS 建，不该进补列清单（那是 ALTER）"


def test_the_members_table_is_created_by_init_schema():
    """表真的建出来了，且主键是 `(map_id, owner_id)`——一个人一张图只能有一个档位。"""
    with closing(repository.connect()) as conn, conn:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'map_members' ORDER BY ordinal_position").fetchall()
        index = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'map_members'").fetchall()
    assert [row["column_name"] for row in rows] == \
        ["map_id", "owner_id", "role", "created_at"]
    # PG 把主键实现成一条唯一索引，`indexdef` 里写的是 `CREATE UNIQUE INDEX ... (map_id,
    # owner_id)`，不含 "PRIMARY KEY" 三个词——所以判据是"有一条 (map_id, owner_id) 的唯一
    # 索引"，不是"索引注释里带那三个词"。
    assert any("UNIQUE INDEX" in row["indexdef"] and "(map_id, owner_id)" in row["indexdef"]
               for row in index), index
