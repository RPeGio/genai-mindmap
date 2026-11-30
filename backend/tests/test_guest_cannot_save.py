"""游客不能往 `mindmaps` 写（403 `guest_cannot_save`），但**读一点都没少**。

判据只有一处：`app/mindmaps/router.py::_refuse_guest`，以 `dependencies=` 挂在
`POST` / `PUT` / `DELETE` 三个写方法的装饰器上。三个写方法各 403 的那一半在
`tests/test_isolation.py::test_a_guest_cannot_create`（那是"游客曾经能建"那条用例
改写来的）；这个文件钉的是**边界**——它没挡住什么。

## 为什么边界要单独测

"挡住了"是一件事，"没有顺手多挡"是另一件事，而后者只在**别人已经建好的图**上看得见：

- 读的六条路径（列表、单图、`edits/summary`、`edits`、`members`、SSE）：游客点开一个
  老书签必须还能看。他手里那个 id 是真的（`GET /{id}` 对任何有身份的人都 200），
  给他 403 等于让他以为图丢了。
- 成员表的两个**写**方法：它们走的是归属判据，游客在那儿要拿 `map_forbidden`
  （"你不是管理员，去找图主"），不是 `guest_cannot_save`（"去注册"）。两个 `code`
  的下一步不同，糊成一档等于把用户往错误的方向指。
- 账号：同一批路径照旧 201 / 200 / 204。判据是**身份的类别**，不是"有没有 cookie"。

## 与门禁的关系

`auth/gate.py` 一个字没改。它挡的是 `anonymous`（没有身份的人），游客在它那里是
放行的——那是对的，`runs` / `memory` / `prefs` 的游客写入都还合法（那是本机的过程
记录与设置，不是别人要读的团队产物）。所以这里会看到两个**不同**的 401/403：
匿名 401 `auth_required`、游客写 403 `guest_cannot_save`。
"""
from __future__ import annotations

import ast
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from conftest import guest_client, user_client


def _create(client: TestClient, title: str = "一张图") -> dict:
    response = client.post("/api/mindmaps", json={"content": {
        "title": title,
        "root": {"id": "r", "label": title,
                 "children": [{"id": "c", "label": "子", "children": []}]}}})
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------- 挡住的部分


def test_the_three_write_methods_refuse_a_guest():
    """三个写方法一个不漏。**三处装饰器**是这条口径的形态，所以三处都要测。

    只测 `POST` 的话，"漏挂 `PUT`"会一直绿，而那条漏掉的表现是：游客改得动他自己的
    旧图（真库里 5 张 `guest:` 行），于是那批行永远写不干净。
    """
    guest = guest_client()
    for method, path, payload in (
            ("post", "/api/mindmaps", {"content": {"title": "t", "root": {
                "id": "r", "label": "t", "children": []}}}),
            ("put", "/api/mindmaps/whatever", {"version": 1, "content": {
                "title": "t", "root": {"id": "r", "label": "t", "children": []}}}),
            ("delete", "/api/mindmaps/whatever", None)):
        call = getattr(guest, method)
        response = call(path) if payload is None else call(path, json=payload)
        assert response.status_code == 403, f"{method.upper()} {path}：{response.text}"
        body = response.json()
        assert body["code"] == "guest_cannot_save", body
        # 一句话，且指向唯一可行的下一步。不列"也可以找图主开权限"——
        # 游客不是任何一张图的成员，那条路对他不存在。
        assert body["message"] == "登录后才能保存到账号。"


def test_the_write_verdict_comes_before_ownership():
    """`PUT` 一个**不存在**的 id：游客拿 403，不是 404。

    判据挂在装饰器上，先于函数体里那次归属查询。反过来（先查图、后判身份）会得到
    404，而 404 的下一步是"这张图没了"——对游客来说那是**错误的信息**：他本来也写不了。
    """
    guest = guest_client()
    response = guest.put("/api/mindmaps/does-not-exist",
                         json={"version": 1, "content": {
                             "title": "t", "root": {"id": "r", "label": "t", "children": []}}})
    assert response.status_code == 403
    assert response.json()["code"] == "guest_cannot_save"


# ---------------------------------------------------------------- 没挡住的部分


def test_a_guest_can_still_read_every_read_path():
    """读的六条路径一条不少。每一处 403 都会让"打开老书签"变成一个无法解释的失败。"""
    owner = user_client()
    created = _create(owner)
    map_id = created["id"]
    guest = guest_client()

    # 列表：过滤后是空的（不是 403）——游客的「本机」段靠它，空列表是正确答案。
    listed = guest.get("/api/mindmaps")
    assert listed.status_code == 200
    assert listed.json() == []

    assert guest.get(f"/api/mindmaps/{map_id}").status_code == 200
    assert guest.get(f"/api/mindmaps/{map_id}/edits/summary").status_code == 200
    assert guest.get(f"/api/mindmaps/{map_id}/edits").status_code == 200
    assert guest.get(f"/api/mindmaps/{map_id}/members").status_code == 200


ROUTER = Path(__file__).resolve().parent.parent / "app" / "mindmaps" / "router.py"


def _declared_guards() -> dict[str, bool]:
    """`router.py` 里每条路由声明是否挂了 `_refuse_guest`。键是 `METHOD 函数名`。

    读源码而不是读 `app.routes`：这一版 FastAPI 把 `include_router` 存成
    `_IncludedRouter` 节点，`app.routes` 里展不开（只有 `/openapi.json` 那几条）。
    与 `tests/test_map_isolation.py::_list_endpoints` 同一个手法、同一个理由：
    "哪几处声明了口径"是源码的形状，问源码最直接。
    """
    tree = ast.parse(ROUTER.read_text(encoding="utf-8"))
    found: dict[str, bool] = {}
    for node in tree.body:
        # `map_events`（SSE）是 `async def`：只看 `FunctionDef` 会**静默漏掉它**，
        # 而它恰好是最需要出现在"不该挂判据"那一侧的端点。
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            target = decorator.func
            if not (isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "router"):
                continue
            guarded = False
            for keyword in decorator.keywords:
                if keyword.arg != "dependencies" or not isinstance(keyword.value, ast.List):
                    continue
                for item in keyword.value.elts:
                    if not (isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
                            and item.func.id == "Depends"):
                        continue
                    if any(isinstance(arg, ast.Name) and arg.id == "_refuse_guest"
                           for arg in item.args):
                        guarded = True
            found[f"{target.attr.upper()} {node.name}"] = guarded
    return found


def test_only_the_three_write_methods_carry_the_guest_verdict():
    """判据**只**挂在三个写方法上——把"没误伤"从"我测了几条"变成"全表核对"。

    两个方向都判：多挂一条（误伤读）与少挂一条（漏收写入口）都会红，而漏挂的表现是
    **静默地继续写**一份没人读得到的图——那正是这一条口径要消灭的东西。

    SSE 的运行时验证在 `tests/test_live_channel.py::
    test_a_guest_can_subscribe_to_someone_elses_map`（`TestClient` 打开长命流会挂住，
    那一侧用自己那个真连接 helper）。
    """
    guards = _declared_guards()
    assert len(guards) >= 10, f"扫不到路由声明：判据本身坏了（{sorted(guards)}）"

    assert {name for name, guarded in guards.items() if guarded} == {
        "POST create_map", "PUT update_map", "DELETE delete_map"}

    # 明确**不该**挂的那些：漏一条在这里，就少一处"以后有人顺手挂上去"的警报。
    for name in ("GET list_maps", "GET get_map", "GET edits_health",
                 "GET map_events", "GET edit_summary", "GET list_edits",
                 "GET list_members", "POST grant_member", "DELETE revoke_member"):
        assert name in guards, f"{name} 不见了（改名了？这条断言要跟着改）"
        assert guards[name] is False, f"{name} 挂上了游客判据——它不是 mindmaps 的写入口"


def test_the_member_endpoints_still_answer_map_forbidden():
    """成员表的两个**写**方法不是 `guest_cannot_save`，是 `map_forbidden`。

    理由在文案的下一步上：`map_forbidden` 说"让创建者把你加成可写"，那是这些端点的
    真话；`guest_cannot_save` 说"登录"，在这里是敷衍——就算他登录了，一张别人的图
    也要等授权。两条口径混起来会让用户按错误的方向折腾。
    """
    owner, other = user_client(), user_client()
    map_id = _create(owner)["id"]
    profile = other.get("/api/auth/me").json()["user"]
    guest = guest_client()

    added = guest.post(f"/api/mindmaps/{map_id}/members",
                       json={"username": profile["username"], "role": "read"})
    assert added.status_code == 403, added.text
    assert added.json()["code"] == "map_forbidden"

    removed = guest.delete(f"/api/mindmaps/{map_id}/members/user:{profile['id']}")
    assert removed.status_code == 403, removed.text
    assert removed.json()["code"] == "map_forbidden"


def test_an_account_can_still_write():
    """同一批路径对账号照旧：201 / 200 / 204。判据是身份类别，不是"有没有 cookie"。"""
    account = user_client()
    created = _create(account)
    map_id = created["id"]

    saved = account.put(f"/api/mindmaps/{map_id}", json={
        "version": created["version"],
        "content": {"title": "改过", "root": {"id": "r", "label": "改过",
                                              "children": []}}})
    assert saved.status_code == 200, saved.text
    assert account.delete(f"/api/mindmaps/{map_id}").status_code == 204


def test_anonymous_still_gets_the_gate_not_the_guest_code():
    """匿名拿的是门禁的 401，不是游客的 403。两个 `code` 分开，前端的下一步才分得开。"""
    response = TestClient(app).post("/api/mindmaps", json={"content": {
        "title": "t", "root": {"id": "r", "label": "t", "children": []}}})
    assert response.status_code == 401
    assert response.json()["code"] == "auth_required"
