# 后端配合交接（2026-11-29）

> 配套文档：[FRONTEND-REWRITE-PLAN.md](FRONTEND-REWRITE-PLAN.md)。
> 前端那边已经按本文的四条假设在写了。**后端就绪之前不阻塞前端施工**——
> 每条都写了"后端未就绪时前端怎么活"，那一段是为了避免下一个人以为要等。

这几件事都不是"重构"，是**新口径**。每条都带现状行号、期望行为、会红的测试。

一个共同的前提：身份现在有三个 `kind`（`anonymous` / `guest` / `user`，见
`backend/app/auth/identity.py`），另有"是不是部署方"这个正交的角色判据
（`owner.is_deployer()`）。而这四条都是"游客能做什么"的边界。现在的门禁
只挡 `anonymous`，游客一路畅通——但游客的图马上就只存在他自己的浏览器里了，
再让它往服务端写，就会出现"服务端有一份没人能看到的图"。

---

## 1 `GET /api/mindmaps` 按 owner 过滤

### 现状

```python
# backend/app/mindmaps/router.py:66
@router.get("", response_model=list[MapRecord])
def list_maps():
    return repository.list_maps()
```

```python
# backend/app/mindmaps/repository.py:89
def list_maps(*, tolerant: bool = False) -> list[MapRecord]:
    ...
    rows = conn.execute("SELECT * FROM mindmaps ORDER BY updated_at DESC, id").fetchall()
```

**没有 WHERE**。实测：任何有身份的人（包括游客）调它，拿到的是**全库所有图**。
归属判据只在写路径上（`repository.py:156 _write_verdict()`），读列表这条路从来没做过过滤。

数据形状也印证了这一点：`MapRecord`（`backend/app/contracts/mindmap.py:1413`）
只有 `id / version / content / updated_at`，**没有 owner 字段**——
所以前端连"这张是不是我的"都无法自己判断。

### 期望行为

1. `list_maps()` 加 `WHERE owner = ?`，owner 取 `owner_module.current_owner()`。
2. 部署方（`owner.is_deployer()`）看到**全部**——这是既有的"部署方能接管无主行"口径的延伸，
   且运维排查需要它。
3. `MapRecord` **不要**加 `owner` 字段。加了就等于把别人的 id 暴露给前端，
   而这个字段对前端唯一的用途是"显示归属"，那是列表分段（本机/账号）已经解决了的事。

### 会红的测试

`backend/tests/test_isolation.py` 里这几条**断言的是"所有人看到同一份列表"**，
它们是这次口径变更的**主要受害者**，要逐条改写而不是删掉：

| 行 | 用例 | 现在断言什么 | 改成 |
|---:|---|---|---|
| 67 | `test_anyone_with_an_identity_can_read_someone_elses_map` | 别人的图**读得到** | 读得到（单张 `GET /{id}` 不变），但**列表里看不到** |
| 76 | `test_the_list_is_the_same_for_everyone` | 列表**一样** | 这条要**改名并反转**：`test_the_list_is_scoped_to_the_owner`，断言两个身份各自的列表只有一个元素 |
| 90 | `test_only_the_creator_may_update_a_map` | 写拒绝 | 不变（写路径已经是 `_write_verdict` 管的） |
| 106 | `test_a_forbidden_update_does_not_leak_the_version` | 403 不带 version | 不变 |
| 121 | `test_a_guest_can_create_and_owns_what_it_creates` | 游客能建、owner 以 `guest:` 开头 | **与第 2 条一起改**（见下） |
| 131 | `test_an_unowned_legacy_row_is_writable_by_the_deployer_only` | 无主行 | 不变，但要补一条"无主行也不出现在普通人的列表里" |

### 后端未就绪时前端怎么活

前端**不做客户端过滤**。理由：现在拿到的记录里没有 owner，前端无法判断归属；
靠"创建时记住 id"在刷新后就失效。所以这一条就绪前，历史抽屉的「账号」段
显示的是全库列表——**这是已知的、临时的、且只影响登录用户的现象**，
在前端计划的阶段 6 之前不会暴露给游客（游客只看「本机」段）。

---

## 2 停收游客对 `mindmaps` 的写入

### 现状

```python
# backend/app/auth/gate.py:83
if ident.kind == "anonymous":
    ... 401 auth_required
```

门禁只挡 `anonymous`。玩家 `kind == "guest"` 是**有身份**的，一路放行到
`create_map` / `update_map` / `delete_map`。路由层没有任何 `kinds` 判据
（`backend/app/mindmaps/router.py:71-75` / `:103-122` / `:125-148`）。

### 期望行为

游客对 `mindmaps` 的三个写方法（POST / PUT / DELETE）返回 **403 `guest_cannot_save`**，
消息一句话，例如：`登录后才能保存到账号。`

**不要**改 `gate.py` 的匿名分支——那是另一件事（未识别的人），
两者混在一起会让"门禁到底挡谁"重新变成需要读代码才能回答的问题。
判据放在路由层（`backend/app/mindmaps/router.py` 的写入口），一处收口。

同时要保留游客的**读**能力：`GET /api/mindmaps`（过滤后是空的）与
`GET /api/mindmaps/{id}` 对游客继续可用，否则前端打开老书签会 403。

### 会红的测试（逐条，别一次全改）

| 文件:行 | 用例 |
|---|---|
| `backend/tests/test_isolation.py:121` | `test_a_guest_can_create_and_owns_what_it_creates` |
| `backend/tests/test_gate.py:125` | `test_a_guest_cookie_is_enough` |
| `backend/tests/test_gate.py:184` | `test_the_gate_does_not_swallow_the_body` |
| `backend/tests/test_byok.py:123` | `test_a_guest_key_stays_in_the_browser_that_made_it`（断言 owner 以 `guest:` 开头，`:141-142`） |
| `backend/tests/test_guest_signature.py:101` | `test_a_guest_can_still_use_its_own_identity` |
| `backend/tests/test_isolation.py:172/204/212/224/246` | runs 按 owner 隔离（这批**不受影响**，但会被同一批改动带着跑，别顺手改） |
| `backend/tests/test_edit_actor.py:210-225` | 游客编辑事件的 actor 归属 |

处理原则与前端一致：**改口径，不删断言**。`test_a_guest_can_create_and_owns_what_it_creates`
应该变成 `test_a_guest_cannot_create`（断言 403 与 code），而不是删掉——
它记的是"游客曾经能建"，那是真的历史。

### 后端未就绪时前端怎么活

前端游客分支**根本不发这几个请求**（`save()` 直接走 `saveLocal()`，见前端计划 6.3）。
所以后端晚做不影响前端。但**反过来要注意**：两条都上之后，
如果还有别的客户端（老版本前端、脚本）在发，它们会开始收 403。
这就是下一条为什么要写清理脚本。

---

## 3 旧 `guest:` 行的一次性清理

### 现状

**`mindmaps` 表的 `guest:` 存量没有实测记录。** 全仓能 grep 到的数字只有
`edit_events` 那份：`backend/app/contracts/edits.py:152` 写「库里已有 9 条带 `guest:` 的行」、
`:171` 写「实测真库 574 行：565 行空串（563 条 `user` + 2 条 `agent`）、9 行已带 `guest:`」。

`mindmaps` 表**没有同样的记录**，`docs/API.md:124` 只写了归属口径、没有数字。
所以第一件事是**先量**：

```sql
SELECT count(*) FILTER (WHERE owner LIKE 'guest:%') AS guest_rows,
       count(*) FILTER (WHERE owner = '')           AS unowned_rows,
       count(*)                                     AS total
FROM mindmaps;
```

### 期望行为

写一个一次性脚本（放 `backend/scripts/`，与既有的脚本同规矩：
读库操作放 `main()`、路径以 `__file__` 为锚、可选依赖写 `# requires-optional:`），
**默认 dry-run**，打印"将删除 N 张属于游客的图（共 N 个节点）"，`--apply` 才真删。

三条约束：

1. **不要级联删 `edit_events`。** 那些事件按 `map_id` 关联，图没了它们就成了孤儿行——
   但它们记录的是"谁在什么时候改了什么"，删了就没有任何地方能还原。
   孤儿行由后端决定单独处理（`edits/summary` 会查不到父图，行为要确认）。
2. **`owner = ''` 的无主行不动。** 那是"加账号之前"的数据，归属规则是部署方继承
   （`repository.py:172` 的 `allow_unowned and holder == ""`），与游客行是两回事。
3. 脚本要能**只列出不删**、并且把清单打到 stdout 方便人工核对——
   一次性破坏性脚本的价值全在"跑之前能看清要删什么"。

### 后端未就绪时前端怎么活

前端只为游客显示「本机」段，服务端那批 `guest:` 行**在界面上不可见**（列表按 owner 过滤后
游客拿到空列表；账号用户看不到别人的）。所以清理是纯后端卫生工作，没有 UI 依赖。
**但别把它忘掉**：留着的话，第 2 条上线后它们变成"永远没人能读、也永远没人能写"的行。

---

## 4 偏好：游客**注册新账号**时继承，**登录已有账号**时不继承

这是四条里唯一一条**新功能**，也是唯一一条用户给了完整口径的。

### 口径（用户原话要点）

- 游客**注册**一个新账号 → 把该游客的偏好搬到新账号。
- 游客**登录**到一个已知账号 → **不搬**，沿用那个账号自己的偏好。

区分的理由：注册是"这台机器上的人变成了这个账号"，他刚才调的那些偏好理应还属于他；
登录是"这个账号在别处已经有偏好"，搬过去会把别人的设置覆盖掉。

### 现状

```python
# backend/app/settings/store.py:374-394
_OWNER_USER = "user:"
_OWNER_GUEST = "guest:"

def owner_of(identity) -> str:
    user = getattr(identity, "user", None)
    if user is not None:
        return f"{_OWNER_USER}{user.id}"
    guest_id = getattr(identity, "guest_id", None)
    if guest_id:
        return f"{_OWNER_GUEST}{guest_id}"
    return INSTANCE_OWNER
```

偏好行按 `owner` 存，游客的是 `guest:<id>`、账号的是 `user:<id>`。
**后端全仓没有 `guest:` → `user:` 的迁移代码**——唯一的"接管"是
`backend/app/prefs/service.py:334 _adopt_legacy()`，它只迁空串（`:351`
`UPDATE user_prefs SET owner = ? WHERE owner = ''`），且只有部署方能触发（`:345`）。
同形的一处在 `backend/app/prefs/style.py:263-276`。

### 期望行为

在 `POST /api/auth/register` 的成功路径上、**在会话 cookie 换成交付之前**，
把当前请求身份（此时仍是 `guest:<id>`）的 `user_prefs` 行改写成 `user:<new_id>`。

四条必须注意的：

1. **只迁 `user_prefs`。** 密钥不迁（`app/settings/` 的 key 行按 owner 存，
   `store.py:378` 同一个 `owner_of()`），`runs` 不迁（那是历史记录，属于那次会话）。
   用户说的是"偏好"，不是"所有数据"。
2. **新账号已有行的冲突**：注册出来的账号是全新的，不会有 `user:` 行，
   所以这里是简单的 `UPDATE ... WHERE owner = 'guest:<id>'`，不需要 `ON CONFLICT`。
   但**要写一句断言或注释说明这个前提**，否则将来支持"账号合并"时这里会静默丢数据。
3. **`prefs/style.py:263-276` 那份同形逻辑也要看一眼**——如果不迁，风格偏好在注册后
   会"丢一半"，表现是"我刚设的图型怎么没了"。这是最容易漏的一处。
4. **失败不能挡住注册。** 迁移失败时记 warning、注册照常成功。理由：注册是入口，
   偏好是次要数据；在入口上因为次要数据失败而拒绝，用户看到的是"注册不了"，
   而他没有任何办法绕过。

### 会红的测试

现在应该**没有**——因为没有这个功能。要新增：

- `backend/tests/test_prefs.py`（或同目录合适的一份）：游客设两个偏好 →
  注册 → 用新会话读 `/prefs`，两条都在；
- 游客设两个偏好 → 登录一个已有账号（它自己已有偏好）→ 读 `/prefs`，
  **只有账号原有的**，游客那两条不在；
- 迁移失败（可以把 `connect()` 打桩抛错）→ 注册仍然 200。

### 后端未就绪时前端怎么活

前端**完全不感知**。它只调 `POST /auth/register`，然后重新 `probe()` 身份。
偏好是否搬过来了，下一次打开设置面板才看得出来。所以这条可以最后做，
但**要做**——不做的话，游客注册后会发现"我刚才调的东西全没了"，
而界面上没有任何解释（按前端计划的"零解释文案"，也不该有解释）。

---

## 5 一张表：谁负责什么

| 项 | 归属 | 阻塞前端吗 | 缺了会怎样 |
|---|---|---|---|
| `list_maps` 按 owner 过滤 | 后端 | 否 | 登录用户的历史抽屉里混着别人的图（只显示标题，点开 403） |
| 停收游客写 | 后端 | 否 | 服务端持续积累没人能看到的游客行 |
| `guest:` 行清理 | 后端 | 否 | 第 2 条上线后这批行永久无主 |
| 游客注册时迁偏好 | 后端 | 否 | 游客注册后偏好"丢一半"，且按文案纪律不能解释 |

四条都不阻塞前端，所以**顺序建议按风险排**：先 2（止血）→ 再 1（口径）→
再 3（清理）→ 最后 4（功能）。

---

## 6 给接手的人

前三条都是"把留着的口子关上"，第四条是"补一件新东西"。

如果只能做一件，做第 2 条——它是唯一一条**会持续产生坏数据**的。
其余三条都只是让已有的数据更难被误用。

改动前后各跑一次：

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -o addopts="" -q
.\.venv\Scripts\python.exe scripts\check_doc_claims.py --gate
```

`-o addopts=""` 必须带（`pytest.ini` 的 `-q` 会把统计数字吞掉）。
跑之前先确认 PG 起着——`pg_isready` 比读代码便宜。
