"""游客**注册**时偏好过继给新账号，**登录**已有账号时不过继。

口径只有两句话，其余都是它的推论：

  - 注册是"这台机器上的人变成了这个账号"，他刚才调的那些偏好理应还属于他；
  - 登录是"这个账号在别处已经有偏好"，搬过去就是把别人的设置覆盖掉。

所以判断"搬不搬"不看请求体，只看走的是哪个入口。这一份文件钉五件事：

  1. 注册：`guest:<id>` 的两条偏好真的到了 `user:<新 id>` 名下，而且**换一台浏览器
     登录同一个账号也读得到**（证明数据在账号名下，不是 cookie 的错觉）；
  2. 登录：账号原有的两条原封不动，游客那两条**还在游客名下**（登录没有动它们，
     也没有删它们）；
  3. 迁移失败只该是一条 warning：`POST /api/auth/register` 仍然 201，会话照常下发；
  4. 只迁 `user_prefs`：密钥那一行与风格画像那 8 个参数都不跟过去；
  5. 已经登录的人再注册第二个账号时，搬的是**游客**那一行，不是他当前账号的偏好
     ——这是"迁了又被盖"那条路的唯一入口，见 `migrate_guest_prefs` 的注释。

第 5 条不是文档要求的，是走时序时找到的一条：如果源 owner 取 `current_owner()`
而不是 `guest_id`，一个已登录的人注册第二个账号就会把自己的偏好整批改写成新
账号的（第一个账号当场空掉，而且是他看不见的那种空）。
"""
from __future__ import annotations

import logging
from contextlib import closing

from fastapi.testclient import TestClient

from app.main import app
from app.mindmaps import repository
from app.prefs import service as prefs_service
from app.prefs import style as prefs_style

PASSWORD = "password123"

#: 一条 A 类（面板上那个"默认图型"）与一条 C 类（唯一进 prompt 的自由文本）。
#: 两条都要在，因为"偏好丢一半"这句话最常指的就是 A 类那一条没了。
DIAGRAM = ("diagram_type.default", "fishbone")
NOTE = ("note.1", "标题写短一点，不要行话")

#: 游客存下的密钥末四位。它**不该**跟着注册跑到新账号名下。
KEY_TAIL = "9999"
KEY_GUEST = f"sk-guestguestguest-{KEY_TAIL}"


def _guest() -> TestClient:
    """一台新的浏览器：先 `GET /api/auth/me` 拿游客 cookie（全站只在这一处发）。"""
    client = TestClient(app)
    assert client.get("/api/auth/me").status_code == 200
    return client


def _sign_up(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register",
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client


def _set_prefs(client: TestClient) -> None:
    for key, value in (DIAGRAM, NOTE):
        response = client.put(f"/api/prefs/{key}", json={"value": value})
        assert response.status_code == 200, response.text


def _listed(client: TestClient) -> dict[str, str]:
    response = client.get("/api/prefs")
    assert response.status_code == 200, response.text
    return {item["key"]: item["value"] for item in response.json()}


def _rows_owned_by(owner: str) -> int:
    """`user_prefs` 里这个 owner 名下有几行。绕过 API 直查，看的是库里的真相。"""
    with closing(repository.connect()) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS total FROM user_prefs WHERE owner = ?",
            (owner,)).fetchone()
    return int(row["total"])


def _seed_style_profile(owner: str) -> None:
    """直写一行风格画像。

    没有 HTTP 面能造它（`style_profile` 只由 `refresh()` 从 `runs.candidate` 数
    出来），而这一条要验的正是"注册不搬它"。
    """
    with closing(repository.connect()) as conn, conn:
        conn.execute(
            "INSERT INTO style_profile (owner, key, value, samples, confidence, updated_at) "
            "VALUES (?, 'depth', '{\"kind\":\"number\",\"value\":4.0}', 9, 0.75, ?) "
            "ON CONFLICT (owner, key) DO UPDATE SET value = EXCLUDED.value",
            (owner, "2026-11-29T00:00:00.000Z"))


# ---------------------------------------------------------------- 1 注册：搬


def test_a_guest_keeps_its_prefs_after_registering():
    """游客设两条 → 注册 → 新账号名下两条都在，且 guest 行不再留下。

    "用新会话读"这一半是刻意拆成两步的：注册会当场下发会话 cookie，同一个
    client 立刻就能读到——但那只能证明"这次请求的上下文还记得"，证不出数据落在
    账号名下。所以再换一台浏览器登录同一个账号读一次。
    """
    browser = _guest()
    _set_prefs(browser)
    guest_id = browser.get("/api/auth/me").json()["guest_id"]

    response = browser.post("/api/auth/register",
                            json={"username": "handover", "password": PASSWORD})
    assert response.status_code == 201, response.text
    user_id = response.json()["id"]

    assert _listed(browser) == {DIAGRAM[0]: DIAGRAM[1], NOTE[0]: NOTE[1]}

    other = TestClient(app)
    assert other.post("/api/auth/login",
                      json={"username": "handover", "password": PASSWORD}).status_code == 200
    assert _listed(other) == {DIAGRAM[0]: DIAGRAM[1], NOTE[0]: NOTE[1]}

    # `UPDATE` 而不是 `COPY`：guest 那一份不留孤行（注册后 `_owner()` 是 `user:`，
    # 别的浏览器里的 `guest:` 又是另一个 id，留下这份就永远没人读得到它）。
    assert _rows_owned_by(f"guest:{guest_id}") == 0
    assert _rows_owned_by(f"user:{user_id}") == 2


# ---------------------------------------------------------------- 2 登录：不搬


def test_logging_into_an_existing_account_keeps_that_accounts_own_prefs():
    """账号自己有两张牌，游客手里也有两张 → 登录后读到的**只有账号的**。

    游客那两条不是"被删了"，是"没被搬"：它们还在 `guest:<id>` 名下。这个区别要紧
    ——它决定"登出之后还是原来那个游客"，而不是"我的设置被登录吃掉了"。
    """
    account = _sign_up("has_own_prefs")
    account.put(f"/api/prefs/{DIAGRAM[0]}", json={"value": "tree"})
    account.put(f"/api/prefs/{NOTE[0]}", json={"value": "账号原有的备注"})
    account_id = account.get("/api/auth/me").json()["user"]["id"]
    assert account.post("/api/auth/logout").status_code == 204

    browser = _guest()
    _set_prefs(browser)
    guest_id = browser.get("/api/auth/me").json()["guest_id"]

    assert browser.post("/api/auth/login",
                        json={"username": "has_own_prefs",
                              "password": PASSWORD}).status_code == 200

    assert _listed(browser) == {DIAGRAM[0]: "tree", NOTE[0]: "账号原有的备注"}
    assert _rows_owned_by(f"guest:{guest_id}") == 2
    assert _rows_owned_by(f"user:{account_id}") == 2


# ---------------------------------------------------------------- 3 失败不挡注册


def test_a_failed_migration_still_registers(monkeypatch, caplog):
    """迁移炸了（库不可用）→ 注册仍然 201，会话照常下发，日志里有一条 warning。

    正例是"注册是入口，偏好是次要数据"。反过来（因为偏好而拒绝）用户看到的是
    "注册不了"，而他没有任何办法绕过——偏好可以下次再设，账号不能。

    打桩打在 `_connect` 上而不是 `migrate_guest_prefs` 整体上：要验的正是"迁移
    真跑起来、在中间炸掉"的那条路，而不是"它没被调用"。
    """
    browser = _guest()
    browser.put(f"/api/prefs/{NOTE[0]}", json={"value": "这条搬不过去了"})

    def broken():
        raise RuntimeError("库不可用（用例打桩）")

    monkeypatch.setattr(prefs_service, "_connect", broken)

    with caplog.at_level(logging.WARNING, logger="app.auth.router"):
        response = browser.post("/api/auth/register",
                                json={"username": "still_registers",
                                      "password": PASSWORD})

    assert response.status_code == 201, response.text
    assert response.json()["username"] == "still_registers"
    # 注册即登录这件事不能退化成"注册了但要再登一次"
    assert browser.get("/api/auth/me").json()["kind"] == "user"
    assert any("偏好过继失败" in record.getMessage() for record in caplog.records)


# ---------------------------------------------------------------- 4 只迁 user_prefs


def test_only_user_prefs_move():
    """密钥与风格画像都留在游客名下：迁的是"偏好"，不是"所有数据"。

    密钥那一行属于"这台机器的配置"（同一个 `owner_of()`，但语义不同）；风格画像
    是 `runs` 的派生统计，而 `runs` 按口径不迁——把结论迁过去会造出一份"证据在
    别处"的画像，下一次 `refresh()` 又会把它删掉。
    """
    browser = _guest()
    _set_prefs(browser)
    guest_id = browser.get("/api/auth/me").json()["guest_id"]
    assert browser.put("/api/settings/model", json={
        "base_url": "https://guest.example/v1", "api_key": KEY_GUEST,
        "model": "guest-model"}).status_code == 200
    _seed_style_profile(f"guest:{guest_id}")

    response = browser.post("/api/auth/register",
                            json={"username": "prefs_only", "password": PASSWORD})
    assert response.status_code == 201, response.text
    user_id = response.json()["id"]

    # 偏好：两条都在新账号名下
    assert _listed(browser) == {DIAGRAM[0]: DIAGRAM[1], NOTE[0]: NOTE[1]}

    # 密钥：新账号名下没有那一行，响应里也不该出现游客那把的末四位
    settings = browser.get("/api/settings/model")
    assert settings.status_code == 200
    assert settings.json()["api_key_set"] is False
    assert settings.json()["api_key_masked"] == ""
    assert KEY_TAIL not in settings.text

    # 风格画像：新账号读不到，游客那份**原样还在**（没被改 owner，也没被删）
    assert prefs_style.read(owner=f"user:{user_id}") == {}
    assert "depth" in prefs_style.read(owner=f"guest:{guest_id}")


# ---------------------------------------------------------------- 5 已登录再注册


def test_registering_a_second_account_does_not_drain_the_first_one():
    """已登录的人再注册一个账号：搬的是**游客**那一行，第一个账号的偏好不受影响。

    这条钉的是"源 owner 取 `guest_id` 而不是 `current_owner()`"。取后者的话，
    已登录请求里它是 `user:<旧 id>`，`UPDATE ... WHERE owner = 'user:<旧 id>'`
    会把旧账号的整批偏好改写成新账号的——旧账号当场空掉，而用户只会在下一次
    打开面板时发现"我的设置没了"，且没有任何日志。
    """
    first = _sign_up("first_account")
    _set_prefs(first)
    first_id = first.get("/api/auth/me").json()["user"]["id"]

    response = first.post("/api/auth/register",
                          json={"username": "second_account", "password": PASSWORD})
    assert response.status_code == 201, response.text
    second_id = response.json()["id"]

    # 第一个账号的两条原封不动
    assert _rows_owned_by(f"user:{first_id}") == 2
    # 新账号名下一条都没有：这台浏览器注册第一个账号时，guest 行就已经被搬空了
    assert _rows_owned_by(f"user:{second_id}") == 0
    assert _listed(first) == {}
