"""列表隔离：`GET /api/mindmaps` 只列**我能读**的图。

## 这一环为什么不是"又一环协作"

协作五环解决的是"两个人怎么在同一张图上不打架"；这里是**多租户**——"一个人的历史
里该出现什么"。两者共用同一份判据（`repository._access_verdict`），但方向不同：
协作让更多人**够到**一张图，隔离让不该够到的人**看不见**它。

## 判据只有一处，这个文件钉的就是那一处

真库里能读一张图的判据只有 `_access_verdict(need="read")` 一个实现。列表如果另写一条
SQL 把"owner = 我 OR 我在成员表里 OR 无主"再拼一遍，两份判据迟早分叉——今天分叉的
表现是"列表里有它、点开 403"，下周是"列表里没有它、直接打 URL 又打得开"。

所以最后一条用例（`test_the_list_is_exactly_what_the_verdict_allows`）**逐张对账**：
把库里的每一行同时喂给列表实现与判据，两边的结论必须一致。这不是"再测一遍列表"，
它测的是"列表没有自己的第二份判据"。

## 无主的历史行怎么处置

`owner = ''` 是迁移前的老行（那时还没有账号这件事），它的语义是**无主**，不是"公开"。
所以这一档只给部署方（这台机器上第一个注册的账号）——与"能改 / 能删 / 能管成员"完全
同一条口径：能接管它的人当然要能看见它。对普通用户不可见，但那不等于丢了：内容还在
库里，部署方可以另存或授权给具体的人；长期答案是迁移脚本给它们编一个 owner。
"""
from __future__ import annotations

import ast
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.mindmaps import repository
from conftest import guest_client

PASSWORD = "password123"

#: `app/` 的绝对路径。闸门以 `__file__` 为锚，不读 cwd——它在 CI 的干净 checkout 上
#: 与本地逐行一致（与 `scripts/check_doc_claims.py` 同一条纪律）。
APP_DIR = Path(__file__).resolve().parent.parent / "app"


def _register(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


def _tree(title: str = "一张图") -> dict:
    return {"title": title,
            "root": {"id": "r", "label": title,
                     "children": [{"id": "c", "label": "子", "children": []}]}}


def _create(client: TestClient, title: str = "一张图") -> dict:
    response = client.post("/api/mindmaps", json={"content": _tree(title)})
    assert response.status_code == 201, response.text
    return response.json()


def _listed(client: TestClient) -> set[str]:
    response = client.get("/api/mindmaps")
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()}


def _grant(client: TestClient, map_id: str, username: str, role: str) -> None:
    response = client.post(f"/api/mindmaps/{map_id}/members",
                           json={"username": username, "role": role})
    assert response.status_code == 200, response.text


def _revoke(client: TestClient, map_id: str, username: str) -> None:
    """按 owner 串收回：先从成员表里读出这个人的 `owner_id`。

    `DELETE` 那条路要的是 owner 串（`user:<uuid>`），不是用户名——收回是"移除一个已知
    身份"，而列表里已经把它给你了（`MapMember.owner_id`）。
    """
    body = client.get(f"/api/mindmaps/{map_id}/members").json()
    owner_id = next(item["owner_id"] for item in body["members"] if item["name"] == username)
    response = client.delete(f"/api/mindmaps/{map_id}/members/{owner_id}")
    assert response.status_code == 200, response.text


def _seed_unowned(map_id: str) -> None:
    """直接写一行 `owner = ''` 的历史图：接口层造不出这种行（创建一定带 owner）。"""
    with closing(repository.connect()) as conn, conn:
        conn.execute(
            "INSERT INTO mindmaps (id, version, content, updated_at) "
            "VALUES (?, 1, ?, '2026-01-01T00:00:00Z')",
            (map_id, '{"title":"旧","root":{"id":"r","label":"旧","children":[]}}'))


def _seed_guest_row(map_id: str, owner: str) -> None:
    """直接写一行游客图。

    接口层已经造不出这种行（游客写 `mindmaps` 是 403），所以它只能直插——而这正是
    真库现在的样子：2026-12 之前游客能建图，于是库里留着 `owner = 'guest:<uuid>'`
    的行。`scripts/clean_guest_maps.py` 处理的就是这批存量。
    """
    with closing(repository.connect()) as conn, conn:
        conn.execute(
            "INSERT INTO mindmaps (id, version, content, updated_at, owner) "
            "VALUES (?, 1, ?, '2026-01-01T00:00:00Z', ?)",
            (map_id, '{"title":"旧","root":{"id":"r","label":"旧","children":[]}}', owner))


# ---------------------------------------------------------------- 游客之间


def test_a_guest_row_is_invisible_to_every_guest():
    """**库里已经有的游客图，谁都读不到**——包括造出它的那台浏览器。

    这条用例的前身是 `test_two_guests_do_not_see_each_other`（两个游客各建一张、
    互不可见）。2026-12 起游客不能建图了（403 `guest_cannot_save`），所以它要记的
    事实变了、而且更硬：真库现状（29 张图、5 张 `guest:` 行）里那 5 张**没有任何
    读者**。判据是等值比较——游客的 owner 是 `guest:<自己那个 uuid>`，cookie 换一次
    就换一个 uuid——所以列表对每个游客都是空的。

    这就是"游客能写"为什么会**持续产生坏数据**：写进去的东西从诞生那一刻起就没有
    读者，而服务端还在替它占一行。清理脚本处理的是存量；这条用例钉的是"没有读者"
    这件事本身，不是"暂时看不到"。
    """
    _seed_guest_row("guest-legacy", "guest:" + "a" * 32)
    first, second = guest_client(), guest_client()

    assert _listed(first) == set()
    assert _listed(second) == set()
    # 单图读仍然共享（拿到 id 就看得见，unlisted 而不是 private）：所以上面那两条
    # 空列表**不是**"这张图不存在"。这条断言是这个用例的边界，删了它上面那两条会
    # 被读成"游客什么也看不到"，而那是另一件事。
    assert first.get("/api/mindmaps/guest-legacy").status_code == 200


# ---------------------------------------------------------------- 登录用户之间


def test_each_user_sees_only_its_own_maps():
    alice, bob = _register("iso_list_a"), _register("iso_list_b")
    mine_a = _create(alice, "甲的")
    mine_b = _create(bob, "乙的")

    assert _listed(alice) == {mine_a["id"]}
    assert _listed(bob) == {mine_b["id"]}


def test_a_grant_puts_someone_elses_map_into_my_list():
    """**这是"按成员判"而不是"按 owner 判"的那一条。**

    只看"各看各的"是证明不了按成员判的：一份 `WHERE owner = ?` 的实现也能全绿。
    要证明的是**授权的方向**——A 把 B 加成 `write` 之后，B 的列表里必须出现 A 那张。
    """
    alice, bob = _register("iso_grant_a"), _register("iso_grant_b")
    shared = _create(alice, "共享的")
    assert shared["id"] not in _listed(bob), "授权之前不该出现"

    _grant(alice, shared["id"], "iso_grant_b", "write")

    assert shared["id"] in _listed(bob), "授权之后必须出现"
    # 反方向不成立：A 的列表里没有 B 的任何东西（授权是单向的）。
    assert _listed(alice) == {shared["id"]}


def test_a_read_grant_is_enough_to_list_it():
    """`read` 是最低一档，而列表问的就是"能读吗"——所以它够。"""
    alice, bob = _register("iso_read_a"), _register("iso_read_b")
    shared = _create(alice, "只读的")

    _grant(alice, shared["id"], "iso_read_b", "read")

    assert shared["id"] in _listed(bob)


def test_revoking_the_grant_takes_it_back_out():
    """收回之后列表回到原样：可见性是**算出来的**，不是写进某张表的副本。

    如果哪天有人为了性能把可见集合缓存进一行，这条用例会红——那时该做的是给缓存
    加失效判据，而不是删掉这条用例。
    """
    alice, bob = _register("iso_revoke_a"), _register("iso_revoke_b")
    shared = _create(alice, "会被收回的")
    _grant(alice, shared["id"], "iso_revoke_b", "write")
    assert shared["id"] in _listed(bob)

    _revoke(alice, shared["id"], "iso_revoke_b")

    assert shared["id"] not in _listed(bob)


# ---------------------------------------------------------------- 单图读仍然共享


def test_the_list_is_isolated_but_the_single_map_read_is_not():
    """两条路径的**方向相反**，所以必须一起断言。

    列表隔离之后最容易犯的错是"顺手把单图读也收紧"——那会让分享链接失效，而它是团队
    协作唯一的入口。这条用例把它钉住：列表里看不到，拿着 id 仍然打得开。
    """
    alice, bob = _register("iso_split_a"), _register("iso_split_b")
    created = _create(alice, "没授权但能打开")

    assert created["id"] not in _listed(bob)
    assert bob.get(f"/api/mindmaps/{created['id']}").status_code == 200


# ---------------------------------------------------------------- 无主的历史行


def test_an_unowned_legacy_row_is_listed_for_the_deployer_only():
    """24 张无主历史图：部署方（第一个注册的账号）看得到，后来的人看不到。

    判据与"能改 / 能删无主图"完全同一条（`allow_unowned=_deployer()`）：能接管它的人
    当然要能看见它。对普通用户不可见——把空串当成"公共"会让那 24 张图出现在**每个**
    游客的历史里，那正是这一环要消灭的现象。
    """
    legacy = "legacy-list-iso"
    _seed_unowned(legacy)
    deployer = _register("iso_deployer")       # 这台机器上第一个注册的账号
    late = _register("iso_latecomer")

    assert legacy in _listed(deployer)
    assert legacy not in _listed(late)
    # 游客也看不到。
    assert legacy not in _listed(guest_client())
    # 但它对后来者不是"不存在"：拿着 id 照样读得到（单图读共享）。
    assert late.get(f"/api/mindmaps/{legacy}").status_code == 200


# ---------------------------------------------------------------- 给系统的那一侧不隔离


def test_the_statistics_side_still_reads_every_map():
    """`repository.list_maps()` 仍然是**全量**，而且必须如此。

    "这份材料被几张导图引用"算的是跨图的账：按租户切会让那个数变小且不可解释
    （用户看到的是"被 3 张引用"，而库里其实有 7 张）。判据是"这个列表是给我的还是
    给系统的"——给系统的统计不该隔离。

    这条用例同时是**接线证明**：`list_maps` 与 `list_visible_maps` 是两个函数，不是
    一个带开关的函数；哪天有人把 `list_maps` 也改成按身份过滤，引用计数会静默缩水。
    """
    alice, bob = _register("iso_stat_a"), _register("iso_stat_b")
    _create(alice, "甲的")
    _create(bob, "乙的")

    assert len(repository.list_maps()) == 2
    assert len(repository.list_visible_maps(owner="user:nobody")) == 0


# ---------------------------------------------------------------- 判据只有一处


def test_the_list_is_exactly_what_the_verdict_allows():
    """把库里的**每一行**同时喂给列表实现与判据，两边的结论必须逐张一致。

    这是"列表没有自己的第二份判据"的机器证明。它比"造两个用户看两条断言"强的地方在于：
    它不需要预设哪一份实现是对的——任何一边偷偷改了规则，这一条就红。

    三种身份都过一遍（A / B / 无身份串），因为判据对身份的响应不同（创建者、成员、
    无主行上的部署方是三条不同的分支）。
    """
    alice, bob = _register("iso_parity_a"), _register("iso_parity_b")
    mine = _create(alice, "甲的")
    _create(bob, "乙的")
    _seed_unowned("legacy-parity")
    _grant(alice, mine["id"], "iso_parity_b", "write")

    with closing(repository.connect()) as conn, conn:
        ids = [row["id"] for row in
               conn.execute("SELECT id FROM mindmaps ORDER BY id").fetchall()]
        for who, allow_unowned in (("user:parity-a", False), ("user:parity-b", False),
                                   ("user:ghost", False)):
            allowed = {
                map_id for map_id in ids
                if repository._access_verdict(conn, map_id, who, allow_unowned,
                                              need="read") == "mine"
            }
            listed = {record.id for record in
                      repository.list_visible_maps(owner=who, allow_unowned=allow_unowned)}
            assert listed == allowed, f"列表与判据在 {who or '匿名'} 上不一致"

    # 部署方那一档：`allow_unowned=True` 时无主行也进可见集合——两种实现都得跟着变。
    with closing(repository.connect()) as conn, conn:
        allowed = {
            map_id for map_id in ids
            if repository._access_verdict(conn, map_id, "user:parity-b", True,
                                          need="read") == "mine"
        }
        listed = {record.id for record in
                  repository.list_visible_maps(owner="user:parity-b", allow_unowned=True)}
    assert listed == allowed
    assert "legacy-parity" in listed, "allow_unowned=True 时判据必须放行无主行"


# ---------------------------------------------------------------- 闸门：新列表端点不许漏


#: 每一个"声明的响应形状是列表"的 GET 端点，以及**它凭什么不（或怎么样）判可见性**。
#:
#: 这张表是这一件的闸门，不是文档：`list_maps` 那条 SQL 不过滤 owner，而在 2026-11 之前
#: **没有任何东西钉着"列表必须按读权限过滤"**——于是它静静地错了很久，直到有人手动翻库
#: 才发现"一个游客能看到 29 张图"。补一条实现不会让下一个人不犯同样的错；补一条**闸**会。
#:
#: 判据只有一句：**这个列表是给我的，还是给系统的？**
#:   给我的 → 按 `_access_verdict` / owner 判；给系统的（统计、别名、格式常量）→ 不隔离。
LIST_ENDPOINTS: dict[str, str] = {
    "app/agent/router.py::list_runs":
        "按 owner 过滤：`runs.pending(owner=…)` 的 WHERE 里就有 owner（别人的 run 是过程记录）",
    "app/knowledge/router.py::list_aliases":
        "系统的：别名表回答的是「这个术语在库里指什么」，不是谁的数据",
    "app/knowledge/router.py::list_library":
        "**刻意共享**：材料库是单库部署假设（`docs/DEPLOY.md` 有原文），按租户切会让"
        "「一共几份材料」对每个人给出不同答案",
    "app/memory/router.py::list_memories":
        "按 owner 过滤：`store.items(…, owner=current_owner())`——记忆是「关于这个人的推断」",
    "app/mindmaps/router.py::list_edits":
        "寻址路径：先判存在再读，可见性与单图读同一口径（共享）",
    "app/mindmaps/router.py::list_maps":
        "**已隔离**：`repository.list_visible_maps(need=\"read\")` 逐张判，见本文件其余用例",
    "app/prefs/router.py::list_prefs":
        "按 owner 过滤：`service.rows()` 的 WHERE 里有 owner",
    "app/prefs/router.py::list_suggestions":
        "按 owner 过滤：`service.suggestions()` 读的是自己那几行的历史运行",
    "app/translate/router.py::list_languages":
        "系统的：它回答的是「这张图的每个节点被检测成什么语言」，而那是**这张图的属性**，"
        "不是某个人的数据——与 `list_edits` 同一条口径（寻址路径：先判存在，可见性与单图读"
        "相同）。**它连 `read` 档都不查**，因为检测结果里没有任何比单图内容更多的信息："
        "整棵树本来就凭 id 可读，检测只是对它的一次纯函数换算",
}


def _is_list_shaped(model: str) -> bool:
    """这个 `response_model` 源码文本是不是"一个列表"。

    两种形状都算：`list[X]`（最常见）与 `XxxList` / `XxxListing`（包装成对象再带 `total`
    或 `items` 的那种——`LibraryList` 与 `AliasListing` 就靠这一条被抓住）。只认前一种会
    漏掉"包装型列表"，而那正是最容易在新端点上被写出来的形状。
    """
    head = model.split("[", 1)[0].rsplit(".", 1)[-1]
    return model.startswith("list[") or head.endswith(("List", "Listing"))


def _list_endpoints() -> dict[str, str]:
    """扫 `app/**/router.py`：`{相对路径::函数名: response_model 源码}`，只收列表形状的 GET。"""
    found: dict[str, str] = {}
    for path in sorted(APP_DIR.rglob("router.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                target = decorator.func
                if not (isinstance(target, ast.Attribute) and target.attr == "get"):
                    continue
                model = next((ast.unparse(keyword.value) for keyword in decorator.keywords
                              if keyword.arg == "response_model"), None)
                if model is None or not _is_list_shaped(model):
                    continue
                key = f"{path.relative_to(APP_DIR.parent).as_posix()}::{node.name}"
                found[key] = model
    return found


def test_every_list_endpoint_declares_who_decides_visibility():
    """**每一条"返回列表"的 GET 端点都必须回答"谁判可见性"。**

    新加一个 `list_*` 端点而忘了过滤时，这条用例会红并指名道姓。这正是 `list_maps` 那条
    缺口当时缺的东西：SQL 里少一个 `WHERE`，没有任何东西会响。

    两个方向都判：新端点没登记（漏了）、登记了但端点改名/删了（表烂了）。后者与
    `scripts/acc3/find_unwired.py` 的基线同一个取向——只判前者的表会烂成一张"别查我"。
    """
    found = _list_endpoints()
    assert found, "扫不到任何列表端点：判据本身坏了（`APP_DIR` 指错了？）"

    missing = sorted(set(found) - set(LIST_ENDPOINTS))
    assert not missing, (
        "新加的列表端点没有回答「谁判可见性」：" f"{missing}。"
        "要么按 `_access_verdict` / owner 过滤，要么在 `LIST_ENDPOINTS` 里写清为什么它是"
        "「给系统的」——两张嘴都不能不说。")

    stale = sorted(set(LIST_ENDPOINTS) - set(found))
    assert not stale, (
        "`LIST_ENDPOINTS` 里这些条目已经对不上任何端点（改名或删了？）：" f"{stale}。"
        "表过期会让人以为那一处已经判过。")

    # 已隔离的那一条必须真的还在用逐张判据：它是最容易被"优化成一条 SQL"的一处。
    source = (APP_DIR / "mindmaps" / "router.py").read_text(encoding="utf-8")
    assert "list_visible_maps" in source, "`GET /mindmaps` 不再用逐张判据了"

