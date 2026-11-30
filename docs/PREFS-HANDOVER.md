# 游客注册时继承偏好，登录时不继承

> 交接文档 `BACKEND-HANDOFF-2026-11-29.md` 第 4 条。四条里唯一一条**新功能**，也是
> 唯一一条用户给了完整口径的。落地：`app/prefs/service.py::migrate_guest_prefs` +
> `app/auth/router.py::_inherit_guest_prefs`。

## 口径

| 动作 | 搬不搬 | 理由（用户原话） |
|---|---|---|
| 游客**注册**一个新账号 | 搬 | "这台机器上的人变成了这个账号"，他刚才调的那些偏好理应还属于他 |
| 游客**登录**一个已有账号 | 不搬 | "这个账号在别处已经有偏好"，搬过去会把别人的设置覆盖掉 |

这两句话合起来决定了一件事：**判据不在请求体里，在走的是哪个入口**。所以实现上不需要
任何"要不要合并"的选项，也不需要问用户——`register` 里调，`login` 里一行都不写。

## 插在哪两步之间

```python
    user = store.create_user(body.username, body.password)
    _inherit_guest_prefs(user)          # ← 插在这里
    _set_session(response, request, user)
```

三步的顺序是有语义的，不是排版：

1. `create_user` 之前**必须**没迁——那时还没有 `user:<id>` 可以当目标；
2. `create_user` 与 `_set_session` 之间是唯一正确的窗口。`_set_session` 只往响应头
   append 一条 `Set-Cookie`、**不动** `ContextVar`，所以在这一版实现里"之前/之后"看
   不出差别——但顺序必须写对：它编码的是"迁移发生在身份还是游客的那一刻"。将来
   `_set_session` 真去改当前身份时，顺序写错会让 `identity.current_identity()` 拿到
   新账号，`guest_id` 变成 None，迁移静默退化成 no-op（guest 行永久留在原地）。
3. `_set_session` 之后不写任何与 owner 有关的逻辑：从那一刻起这个请求对外已经是
   登录态了。

`store.create_user` 在重名时抛 409（`auth_username_taken`），不会返回一个已有账号——
这一点是下一条的前提。

## 源 owner 取 `guest_id`，不取 `current_owner()`

这是一处容易写错、且错得很贵的地方：

```python
source = owner_of(Identity(guest_id=guest_id))     # 对
# source = owner.current_owner()                   # 错
```

`register` 不要求未登录——一个**已经登录**的人可以再注册第二个账号。那种请求里
`current_owner()` 是 `user:<旧 id>`，拿它当源写出来的 SQL 是

```sql
UPDATE user_prefs SET owner = 'user:<新 id>' WHERE owner = 'user:<旧 id>'
```

即"把旧账号的整批偏好改写成新账号的"：旧账号当场空掉，而用户要到下一次打开面板才
发现，且日志里一个字都没有。取 `guest_id` 则天然没有这个问题——它是"这台浏览器注册
前那个游客"，与"当前这个账号"是两件事。

用例 `test_registering_a_second_account_does_not_drain_the_first_one` 钉着它。

## 只迁 `user_prefs`

用户说的是"偏好"，不是"所有数据"。三样东西刻意不动，各有各的理由：

**密钥（`model_settings` 的 `owner` 行）**。同一个 `owner_of()` 口径，但语义不同：
它是"这台机器的模型配置"，不是"我的偏好"。而且它是凭据——把它跟到新账号名下，
等于这条凭据多了一处生效的地方（新账号在任何设备上登录都能用它）。游客要留就留
在游客那一行，新账号在设置面板里自己问一次。

**`runs`**。那是历史记录，属于那一次会话。迁过去等于替新账号伪造一份"他跑过"的
台账，而台账的全部价值就是它记的是真的。

**`style_profile`（`prefs/style.py` 那 8 个参数）**。这一条要写清，因为交接文档第 ③
点专门提了 `style.py:263-276` 那份同形逻辑，容易被当成"还有一处要改 owner 的地方"：

- 它确实是同形的（`UPDATE style_profile SET owner = ? WHERE owner = ?`），但那份
  `_adopt_legacy()` 迁的是**空串**（升级前的无主行），与 `guest:` → `user:` 无关；
- 更要紧的是它的每一行都是 `runs` 的**派生统计**（`_observations(owner)` 从名下
  `runs.candidate` 数出来）。`runs` 按上一条不迁，把结论迁过去就成了"证据在别处"的
  画像：`read()` 只读表、照样会把它拼进提示词（`prompt_block()`），而 `provenance()`
  会报 `runs=0` 与 8 个非空参数并存；任何一次 `refresh()` 又会因为样本不足把它
  `DELETE` 掉。那不叫继承，叫一段随时会消失的硬约束。
- 所以这里**不加**第二处迁移，而是让新账号自己去攒那 5 条运行（`style.MIN_SAMPLES`）。
  注册后第一次生成时 `read()` 是空 → `prompt_block()` 返回空串 → 行为退化成"这次
  没有画像"，不是报错、也不是别人的画像。

用例 `test_only_user_prefs_move` 用一把游客密钥 + 一行游客画像钉住这三样都不跟过去。

## `UPDATE`，不是 `COPY`

改写之后 `guest:<id>` 名下不再有这些行。这是唯一自洽的做法：

- **留副本**会留下一份谁也读不到的行。注册后 `_owner()` 是 `user:<id>`；别的浏览器里
  的 `guest:<id>` 是另一个 id。这份旧行既不生效，也不在清理范围（第 3 条清的是
  `mindmaps` 的 guest 行），只会变成一张越长越长的死数据。
- 留副本还会让"再注册一次"把同一批偏好搬进第二个账号——同一个人两份偏好各归一个
  账号，而两份会各自继续演化。

### a 方案的后果（判定）

`UPDATE` 意味着：这台浏览器注册完就**没有** `guest:<id>` 的偏好了。那么

- **同一台浏览器的另一个标签页/另一个浏览器**：另一个浏览器是**另一个 guest id**
  （游客 cookie 是"这台浏览器"的编号），它读的是自己那一行，与这一台无关。所谓
  "原 guest 行已经没了"，没的是**这一台**的，那台从来读不到。
- **这台浏览器再注册一次**：同名 → 409（`create_user` 先抛，迁移根本没执行）；
  异名 → 建 U2，源 `guest:<同一 id>` 此时是 0 行，搬 0 条，U1 的两条原封不动。
- **登出回到游客态**：偏好不会退回 `guest:<id>`。它已经属于 U1 了——这是对的，人
  变成了账号，偏好跟着人走。

判：**不算问题，这是 a 的自然结果**，不需要额外处理。真要"撤回注册并还原游客偏好"，
那是账号删除功能的一部分，与这条迁移无关（本条不加端点）。

## 目标行必须为空（前提断言）

注册出来的账号一定是全新的（见上面 `create_user` 的 409），所以这里是裸
`UPDATE ... WHERE owner = 'guest:<id>'`，不需要 `ON CONFLICT`。但那个前提一旦被打破
（将来做"账号合并"、或某个迁移脚本先写了 `user:` 行），裸 `UPDATE` 会撞
`(owner, pref_key)` 主键、整条失败——而失败被上层吞成 warning，结果是**偏好静默消失**。

所以先数一次目标行数：非空就不动，留一条 warning。那是"不静默"的最小成本，也是交接
文档第 ② 点要求的那句"断言或注释"的运行时版本（注释解释前提，数一下让前提被打破时
有痕迹）。

## 失败不挡注册

```python
    try:
        moved = prefs_service.migrate_guest_prefs(identity.current_identity(), user)
    except Exception:            # noqa: BLE001
        logger.warning("游客偏好过继失败，注册照常成功：user_id=%s", ..., exc_info=True)
        return
```

注册是入口，偏好是次要数据。在入口上因为次要数据失败而拒绝，用户看到的是"注册不了"，
而他没有任何办法绕过——偏好可以下次再设，账号不能。

`test_a_failed_migration_still_registers` 把 `prefs_service._connect` 打成抛错，断言
仍然 201、会话照常下发（注册即登录不能退化成"注册了但要再登一次"）、日志里有一条
warning。打桩打在 `_connect` 而不是整个函数上：要验的是"真跑起来、在中间炸掉"。

## "丢一半"这个词在这一条里指什么

交接文档两处提到"丢一半"（第 ③ 点与第 5 节的表），指的是**同一个**东西，值得说准：

偏好有两层，代价与可见性都不同：

| 层 | 表 | 用户在面板上看得见吗 | 这一条之后 |
|---|---|---|---|
| 显式层：A/B/C 三类（含"我刚设的图型" `diagram_type.default`） | `user_prefs` | 看得见、能改 | **全部保留** |
| 推断层：8 个形状参数 | `style_profile` | 看不见（只进提示词） | **不保留**，新账号攒够 5 次运行后自己长出来 |

所以"丢一半"指的是**这两层里少了一层**，不是"两条偏好丢了一条"。第 ③ 点说"如果不迁，
风格偏好在注册后会丢一半，表现是'我刚设的图型怎么没了'"——那句话里的现象（面板上那个
图型下拉回到默认）对应的其实是**显式层**的 `diagram_type.default`；它由本条的
`UPDATE user_prefs` 覆盖。而 `style.py` 那一层（推断）不迁是**决定**，不是遗漏。

③ 处理完之后，"丢一半"**剩的是推断层那一半**，且它：

- 不是永久丢失，是"这个账号还没攒够样本"；
- 只影响提示词里那一段形状描述，不影响任何显式偏好；
- 与多设备无关（见下）。

## 多设备：另一台设备的 `guest:<id>` 不会被迁

判：**不算"丢一半"，也不算缺陷。**

`guest:<id>` 的语义是"**这台浏览器**"，不是"这个人"。两台设备上的游客是两个不同的
身份，系统没有任何依据把它们认成同一个人——唯一的依据是"他后来注册了同一个账号"，
而那时已经是"登录"了（按口径不搬），或者两台各自注册成两个账号（各自搬各自那台的）。

所以多设备语境下的现象是"另一台设备的游客偏好没有被合并进来"，而不是"数据丢了一半"。
合并需要"登录时把本机游客偏好并入账号"的策略，而那正是口径明确否掉的那条（会覆盖
账号已有的设置）。

唯一让人不舒服的组合是：设备 A 注册了 U（A 的偏好迁走），设备 B 仍是游客（偏好留在
`guest:B`），之后在 B 上登录 U → 不迁 → B 那两条留在 `guest:B`，界面上看不到。
这与"登录不搬"是同一件事，代价是用户要在 B 上重设一遍。真要做，方向是登录后给一个
显式的"要把这台机器的游客偏好带过来吗"——那是新交互、会改契约，不在这一条里。

## 时序自评：有没有"迁了又被盖"的路

逐条走一遍（游客 G、账号 U1、账号 U2）：

| # | 动作 | 结果 |
|---|---|---|
| 1 | G 设 2 条 → 注册 U1 | 迁：`guest:G` 清空，`user:U1` 得 2 条 |
| 2 | 同浏览器再 `POST /register`（同名） | 409，`create_user` 先抛，迁移**没执行** |
| 3 | 同浏览器再 `register`（异名 U2） | 源 `guest:G` 已 0 行，搬 0 条；U1 不受影响 |
| 4 | `logout` → 再 `login` U1 | 不迁；读到 U1 的 2 条（就是迁来的） |
| 5 | 已登录 U1 时再 `register` U2 | 源取 `guest_id`（不是 `current_owner()`），U1 的 2 条**不当源** |
| 6 | 任何 `login` | 无迁移代码，不存在覆盖 |

第 5 行是唯一能把"迁"与"盖"接起来的入口，已经由"源取 `guest_id`" + 用例钉死。其余
各行要么不触发迁移，要么源是空的。

## 用例

`tests/test_prefs_handover.py`，五条：

1. `test_a_guest_keeps_its_prefs_after_registering`：游客设两条 → 注册 → 两条都在；
   换一台浏览器登录同一个账号再读一次（证明数据在账号名下）；同时断言
   `guest:<id>` 名下 0 行（`UPDATE` 而非 `COPY`）。
2. `test_logging_into_an_existing_account_keeps_that_accounts_own_prefs`：账号自己有
   两条、游客也有两条 → 登录后只读到账号的；游客那两条**还在游客名下**（登录没动
   它们）。
3. `test_a_failed_migration_still_registers`：`_connect` 打桩抛错 → 201、会话照常、
   日志有 warning。
4. `test_only_user_prefs_move`：密钥与风格画像都不跟过去（游客那份画像原样还在）。
5. `test_registering_a_second_account_does_not_drain_the_first_one`：已登录再注册，
   旧账号的偏好不被搬走。

## 回滚

这次只改了 `owner` 列的值，没有改结构、没有删行。要手工回退一条：

```sql
UPDATE user_prefs SET owner = 'guest:<id>' WHERE owner = 'user:<id>';
```

前提是 `guest:<id>` 名下没有同 `pref_key` 的行（`(owner, pref_key)` 是主键，撞了整条
失败）——这和处理"目标行必须为空"是同一个道理。
