"""最小数据隔离：导图**列表按成员、单图读共享、写限主**，运行记录**只本人可见**。

口径来自产品决定（不是实现顺手）：
- 导图是团队产物，**拿到 id 就能看**别人的图才谈得上协作（分享链接）；而"我的历史"是
  一个**陈列**，里面出现别人的图是明文的数据问题——所以列表按成员判，单图读不判。
  这条分叉（unlisted 而不是 private）写在 `router.get_map` 与 `router.list_maps` 上。
- 改别人的图则必须是创建者，或者被授了 `write` 档。
- `runs` 是过程记录（还没保存的树、模型的思考、失败原因），属于发起者本人。
  它的可见性口径与导图**刻意不同**，两处放在一起看才不会以为哪个写错了。

这三条合起来的效果：`PUT` 只对创建者/`write` 成员成功、`GET /api/mindmaps` 只列自己的、
`GET /api/mindmaps/{id}` 对任何有身份的人都是 200。**列表隔离的详细用例在
`tests/test_map_isolation.py`**——这里只有"读共享"的那一半，因为它是本文件原有的口径。
"""
from __future__ import annotations

from contextlib import closing

from fastapi.testclient import TestClient

from app.agent import runs as runs_module
from app.main import app
from app.mindmaps import repository

PASSWORD = "password123"


def _register(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


def _guest() -> TestClient:
    client = TestClient(app)
    assert client.get("/api/auth/me").status_code == 200
    return client


def _owner_key(client: TestClient) -> str:
    """这个已登录客户端的 owner 串（`runs.owner` 那一列的口径）。

    登录之后 `runs.owner` 存的是 `user:<id>`，而 `_seed_run` 要的正是这个串。

    为什么要有这个 helper：这个文件里原来直接写 `_seed_run("x", "user:1")` 之类的
    假值，于是"这行属于谁"与"谁在发请求"是两件互不相干的事 —— 陌生人拿 404 只能
    说明"owner 不是他"，证明不了过滤按 owner 走。要断言**主人自己拿得到**（那是
    404 而不是 403 这条结论的另一半），种行用的必须是发起者真实的 owner 串。
    """
    me = client.get("/api/auth/me").json()
    assert me["kind"] == "user", "先 _register 再取 owner"
    return f"user:{me['user']['id']}"


def _tree(title: str = "共享的图") -> dict:
    return {"title": title,
            "root": {"id": "r", "label": title,
                     "children": [{"id": "c", "label": "子", "children": []}]}}


def _create(client: TestClient, title: str = "共享的图") -> dict:
    response = client.post("/api/mindmaps", json={"content": _tree(title)})
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------- 单图读共享


def test_anyone_with_an_identity_can_read_someone_elses_map_by_id():
    """单图读共享：B **拿着 id** 能打开 A 的图。团队协作/分享链接的前提。

    它与"列表按成员过滤"不矛盾：列表是陈列，寻址是"我知道这个 id"。把这条也收紧，
    "把链接发给同事看一眼"就不成立了——那是 unlisted 变成 private 的差别。
    列表那一侧见 `tests/test_map_isolation.py`。
    """
    alice, bob = _register("iso_alice"), _register("iso_bob")
    created = _create(alice)
    response = bob.get(f"/api/mindmaps/{created['id']}")
    assert response.status_code == 200
    assert response.json()["content"]["title"] == "共享的图"


def test_the_list_shows_only_what_i_can_read():
    """列表按成员判：A 与 B 各建一张，各自的「我的历史」里只有自己那张。

    这条用例原来的断言方向是**反的**（"两个人拿到同一份 id 集合"），2026-11 的隔离把
    它翻掉了：真库实测 29 张图 / 6 个 owner，一个游客打开抽屉能看到 24 张无主 + 5 张
    别人的游客图。列表隔离的详细用例在 `tests/test_map_isolation.py`。
    """
    alice, bob = _register("list_alice"), _register("list_bob")
    mine_a = _create(alice, "甲")
    mine_b = _create(bob, "乙")
    assert {item["id"] for item in alice.get("/api/mindmaps").json()} == {mine_a["id"]}
    assert {item["id"] for item in bob.get("/api/mindmaps").json()} == {mine_b["id"]}


# ---------------------------------------------------------------- 写限主


def test_only_the_creator_may_update_a_map():
    """写限主：B 的 `PUT` 是 403 `map_forbidden`，A 的照常成功。"""
    alice, bob = _register("edit_alice"), _register("edit_bob")
    created = _create(alice)
    response = bob.put(f"/api/mindmaps/{created['id']}",
                       json={"version": 1, "content": _tree("B 想改")})
    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "map_forbidden"
    # 文案要给出**下一步**：读是共享的，所以"另存为"是真实可行的出路。
    # 文案审计：不再点名"创建者"，只保留动作本身
    assert body["message"] == "你没有改的权限，可以另存为"
    # A 自己改还是好的。
    assert alice.put(f"/api/mindmaps/{created['id']}",
                     json={"version": 1, "content": _tree("A 改的")}).status_code == 200


def test_a_forbidden_update_does_not_leak_the_version():
    """403 不能顺带告诉对方"真实版本号是多少"——那是创建者的信息。

    `update_map` 的判据顺序刻意是"先存在、再归属、最后才比版本"：反过来的话
    猜测版本号的请求会拿到 409 而不是 403，等于把版本位泄露给任何人。
    """
    alice, bob = _register("ver_alice"), _register("ver_bob")
    created = _create(alice)
    # A 先改一次，版本变成 2；B 拿一个过期的版本号去写。
    alice.put(f"/api/mindmaps/{created['id']}", json={"version": 1, "content": _tree("v2")})
    stale = bob.put(f"/api/mindmaps/{created['id']}",
                    json={"version": 1, "content": _tree("B")})
    assert stale.status_code == 403


def test_a_guest_cannot_create():
    """游客**不能**建图：三个写方法一律 403 `guest_cannot_save`。

    这条用例的前身是 `test_a_guest_can_create_and_owns_what_it_creates`——那个断言
    曾经是真的（游客能建、owner 以 `guest:` 开头、换个游客就改不了），**那一段历史
    留在真库里**：29 张图里有 5 张 `guest:` 行。2026-12 把写入口关了，理由见
    `mindmaps/router.py::_refuse_guest`：那些行没有任何读者。

    断言保留"三个写方法"的形状而不是只测 POST，因为判据是**三处装饰器**而不是一个
    中间件——只测一个的话，另外两处漏挂会一直绿。`PUT` 打一个**不存在**的 id 仍然
    是 403（而不是 404）也很关键：它证明判据在写入口最前面，不是靠归属判据兜底。
    """
    first, second = _guest(), _guest()
    attempts = (
        ("POST /api/mindmaps", first.post, "/api/mindmaps",
         {"content": _tree("游客的图")}),
        ("PUT /api/mindmaps/{id}", first.put, "/api/mindmaps/does-not-exist",
         {"version": 1, "content": _tree("改过")}),
        ("DELETE /api/mindmaps/{id}", first.delete, "/api/mindmaps/does-not-exist", None),
    )
    for label, call, path, payload in attempts:
        response = call(path) if payload is None else call(path, json=payload)
        assert response.status_code == 403, f"{label} 没有拒绝游客：{response.text}"
        body = response.json()
        assert body["code"] == "guest_cannot_save", f"{label} 的 code 不对：{body}"
        # 文案只说一件事：下一步是登录（不是"找图主开权限"，也不是"刷新"）。
        assert body["message"] == "登录后才能保存到账号。"
    # 换个游客也一样（这条口径是身份的类别，不是某个 uuid 的例外）。
    assert second.post("/api/mindmaps",
                       json={"content": _tree("另一个游客")}).status_code == 403


def test_an_unowned_legacy_row_is_writable_by_the_deployer_only():
    """`owner=''` 的历史行只有部署方能接管。

    迁移不编 owner（那等于假装知道是谁创建的），空串语义是"无主"。放开给所有人
    会让任何注册的人都能改历史数据；完全锁死则老用户自己再也动不了它——所以
    给"第一个注册的账号"这一个出口。
    """
    legacy_id = "legacy-iso"
    with closing(repository.connect()) as conn, conn:
        conn.execute("INSERT INTO mindmaps (id, version, content, updated_at) "
                     "VALUES (?, 1, ?, '2026-01-01T00:00:00Z')",
                     (legacy_id, '{"title":"旧","root":{"id":"r","label":"旧","children":[]}}'))
    nobody = _register("iso_first")  # 这台机器上第一个注册的账号 = 部署方
    assert nobody.put(f"/api/mindmaps/{legacy_id}",
                      json={"version": 1, "content": _tree("接管")}).status_code == 200
    late = _register("iso_late")
    assert late.put(f"/api/mindmaps/{legacy_id}",
                    json={"version": 2, "content": _tree("也想接管")}).status_code == 403


# ---------------------------------------------------------------- runs 只本人可见


def _seed_run(run_id: str, owner: str, *, candidate: str | None = None) -> None:
    """直接写一行 `runs`：接口层怎么产生它（模型调用）不在这个文件的范围里。

    `pending()` 的默认筛选里有 `candidate IS NOT NULL`（"没产出结果的运行不值得
    捡回来"），所以想要它出现就必须给一个候选。这里给一颗最小的合法树。
    """
    import json

    request = {"goal": "隔离用例", "intent": "create"}
    if candidate is None:
        candidate = json.dumps(_tree("候选"), ensure_ascii=False)
    with closing(runs_module._connect()) as conn, conn:
        conn.execute(
            "INSERT INTO runs (run_id, status, request, candidate, created_at, updated_at, owner) "
            "VALUES (?, 'done', ?, ?, nowstamp(), nowstamp(), ?)",
            (run_id, json.dumps(request, ensure_ascii=False), candidate, owner))


def test_a_run_is_only_visible_to_its_owner():
    """`GET /runs/{id}` 对别人是 404 而不是 403。

    `run_id` 是随机串，"这条记录存在但不属于你"本身就是不该给的信息——
    403 等于确认了这个 id 有效。

    **两侧都要测**：只断言"陌生人 404"证明的是"owner 不是他"，而那与"过滤按
    owner 走"是两件事——一份完全不按 owner 过滤的实现，只要那行的 owner 恰好
    不是他，也会返回 404。所以同一行还要断言主人自己拿得到 200。
    """
    owner = _register("run_owner")
    stranger = _register("run_stranger")
    mine_key = _owner_key(owner)
    _seed_run("run-presence-check", mine_key)
    assert stranger.get("/api/agent/runs/run-presence-check").status_code == 404
    assert owner.get("/api/agent/runs/run-presence-check").status_code == 200
    # 同一条路由，主人自己拿得到；而"这次请求用的身份"确实是 `mine_key`——
    # 库里的行归属与请求身份是同一口径，否则上面两条断言互不相干。
    from app.auth import identity as identity_module  # noqa: PLC0415

    with closing(runs_module._connect()) as conn, conn:
        seeded = conn.execute("SELECT owner FROM runs WHERE run_id = ?",
                              ("run-presence-check",)).fetchone()["owner"]
    assert seeded == mine_key
    mine = identity_module.current_identity()
    assert mine.kind == "anonymous", "测试里不该有残留身份"
    # 直接在 owner 语境下建一行并读回来：`get_for` 的 owner 参数是这条用例的主角。
    _seed_run("run-mine", "user:1")
    assert runs_module.get_for("run-mine", "user:1") is not None
    assert runs_module.get_for("run-mine", "user:2") is None


def test_pending_filters_by_owner():
    """「上次的结果」只捞自己的：否则刷新页面会看到别人没保存的树。"""
    _seed_run("run-a", "user:a")
    _seed_run("run-b", "user:b")
    mine = {record.run_id for record in runs_module.pending(owner="user:a")}
    assert mine == {"run-a"}


def test_marking_applied_cannot_be_done_by_someone_else():
    """知道别人 `run_id` 的人不能替他标掉 `applied_at`。

    那一标之后，那条记录再也不会出现在他的「上次的结果」里——一条安静的数据丢失。
    """
    _seed_run("run-apply", "user:owner")
    assert runs_module.mark_applied("run-apply", owner="user:other") is False
    assert runs_module.mark_applied("run-apply", owner="user:owner") is True


# ---------------------------------------------------------------- 流接口的归属

def test_streaming_someone_elses_finished_run_is_404():
    """`POST /runs/stream` 带别人的 `run_id` 必须是 404，不能把树重放出来。

    这条路是审查时实测到的（P1-1）：`GET /runs/{id}` 已经按 owner 过滤了，但
    stream 走的是 `runs.begin()` → `_replay()`，中间没有任何归属检查。B 拿 A 的
    done 行打一次流，流里就是 A 的整棵树。`run_id` 由前端生成（时间戳 + 随机 6 位），
    猜中的成本比看上去低，而代价是别人的未保存草稿。
    """
    alice, bob = _register("stream_alice"), _register("stream_bob")
    # 这行必须真的属于 alice：否则 bob 拿 404 只说明"owner 不是他"，
    # 而那与"流接口按 owner 过滤"是两件事。
    _seed_run("run-stream-done", _owner_key(alice))

    response = bob.post("/api/agent/runs/stream",
                        json={"goal": "偷看一下", "intent": "create",
                              "run_id": "run-stream-done"})
    assert response.status_code == 404
    assert response.json()["code"] == "run_not_found"
    # 流里一个字节都不该有 A 的内容。404 走的是错误响应，不是流。
    assert "候选" not in response.text


def test_streaming_an_abandoned_run_of_someone_else_does_not_steal_it():
    """用别人 `failed` 的 `run_id` 打流 → 404，**而且那行不能改归自己**。

    这是审查里更隐蔽的那一半：光拒绝请求还不够。原来的重开 SQL 是
    `UPDATE ... SET owner = ?`，所以 B 打一次流之后那行就变成 B 的了，A 之后连
    自己的 `GET /runs/{id}` 都是 404——一次"请求被允许"变成了数据归属的静默转移。
    """
    alice, bob = _register("steal_alice"), _register("steal_bob")
    alice_key = _owner_key(alice)
    with closing(runs_module._connect()) as conn, conn:
        conn.execute(
            "INSERT INTO runs (run_id, status, request, created_at, updated_at, owner) "
            "VALUES ('run-steal', 'failed', '{}', "
            "nowstamp(), nowstamp(), "
            "?)", (alice_key,))

    response = bob.post("/api/agent/runs/stream",
                        json={"goal": "接着跑", "intent": "create",
                              "run_id": "run-steal"})
    assert response.status_code == 404
    assert response.json()["code"] == "run_not_found"

    with closing(runs_module._connect()) as conn:
        owner = conn.execute(
            "SELECT owner FROM runs WHERE run_id = 'run-steal'").fetchone()["owner"]
        status = conn.execute(
            "SELECT status FROM runs WHERE run_id = 'run-steal'").fetchone()["status"]
    assert owner == alice_key, "别人的行不能被重开成自己的"
    assert status == "failed", "被拒绝的请求也不该把状态改成 running"
