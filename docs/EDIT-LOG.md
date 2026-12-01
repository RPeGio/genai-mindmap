# 改动日志：先让"用户最常改什么"变成事实

这一版**只记录、不总结**。

用户的完整设想是"记录修改 → 总结 → 喂给训练模型 → 个性化"。后面几步（DPO 微调）
需要几百条偏好对，而一天几次的生成攒够要几个月。但第 1 步值得马上做，因为很可能的
结论是：改动集中在一两个具体问题上（"80% 的改动是把长标题改短"），那种用规则一天
就能修，不需要训练。

所以这一版的唯一目标：**能回答"用户最常改什么"**。

不做的事，逐条都有理由：不做 LLM 总结（实测同一主题两分钟内出现过两个相反要求，
自动总结会写出互相矛盾的条目）；不做训练数据导出（等有几百条再说）；不做实时上报
（攒到保存）；不做 `sendBeacon` 兜底——"不保存就关页面 → 事件丢失"是可接受的
（那次编辑本来也没保存），用半截方案假装能挽回只会让丢失变得更难查。

---

## 一、diff 怎么算才算有意义

实现在 `frontend/src/mindmap/edit-log.ts`（纯函数）与 `frontend/src/stores/mindmap.ts`
（`pushHistory` / `collectEdits`）。分三份比：节点字段、树结构、边。

三条判断，都直接影响统计怎么读：

**一个字段一条事件。** 改一个节点的 `label` 同时改 `color` 会产生 2 条，不是 1 条。
合并成一条的话，`by_field` 就必须把一条事件同时算进两个桶，`sum(by_field)` 与
`by_kind.update + by_kind.style` 对不上——统计一旦不能自校验，读的人得先怀疑数字再
怀疑结论。代价是"一次操作产生几条事件"只留在 `at` 里：同一次提交内所有事件共享
同一个时刻字符串，`GROUP BY at` 能把它还原成一次操作。

**id 变了就是 remove + add，不做相似度匹配。** 节点 id 由 `newId()`（`n_` + 随机）
或后端分配，"删掉再加一个同名节点"必然是新 id。按 label 或位置去猜"这其实是同一次
修改"会把统计变成一件需要解释算法的事，而它现在只需要读 SQL。

**顺序变化只在"这一层成员没变"时才算 move。** 单纯比 sibling index 会炸：一次
"在 50 个兄弟中间插一个"会让后面每个兄弟的 index 都 +1，于是 1 次真实操作变成 50 条
move。所以 index 变化只有在**该父节点的子 id 集合完全没变**时才上报——那才是重排
（agent 的 `move` op 带 index 就会走到这里）。

## 二、`EditEvent` 的形状

```ts
type EditEvent = {
  actor: 'user' | 'agent'
  kind: 'add' | 'remove' | 'update' | 'move' | 'edge' | 'style' | 'accept'
      | 'generate' | 'repair'
  nodeId?: string          // edge 事件填源节点；title 事件没有节点
  field?: EditField        // 只在 update / style 上有值（repair 里改文字的也带）
  before?: string          // 摘要，不是内容
  after?: string
  depth?: number           // 节点层数，根是 1
  subtreeSize?: number     // remove：这条一共删掉几个节点（含自己）
  changeCount?: number     // accept：这次接受带来几处改动，0 = 一字未改
  runId?: string           // 这次改动动的是哪个 run 的产物
  at: string               // 同一次提交共享同一个值
}
```

`field` 只在 `update` / `style` 上有值，这条规则换来两条恒等式：
`sum(by_field) == by_kind.update + by_kind.style`、`sum(by_actor) == total`。

`repair` 是唯一的例外形状：它的事件**也带 `field`**（规则改文字时），但 `by_field`
只统计 `kind in ('update','style')` 的行——所以上面那条恒等式仍是等式，不是不等式。
理由与 `label_shrunk` 排除 `repair` 相同（见二·七）。

摘要规则：

| 字段 | 存什么 | 为什么 |
|---|---|---|
| `label` / `title` | 全文（≤200 字） | 统计要算长度，截了就没法算 |
| `detail` / `note` | `"1800字"` | 2000 字正文进日志会把表撑成第二个 `mindmaps.content`，而"从 1800 字改成 700 字"本身就是情报 |
| `color` / `icon` | 原值或 `"无"` | 它是键不是内容 |
| `move` | 父标题或 `"第2位"` | id 对统计没用，标题读得懂 |
| `edge` | `"A → B（是）"` | 边只有 id，人对不上 |
| `depth` | 层数，`remove` 填删除前所在层 | `removed_depth` 按它分组（只对零散删除） |
| `subtreeSize` | `remove` 删掉的节点数，含自己 | 一整支被删只该有一条事件 |
| `changeCount` | `accept` 带来的改动条数（**历史列，新数据不写**） | `0` 是"一字未改"的旧写法 |
| `nodeCount` | `generate` 落进画布那棵树的节点数（**分母**） | 在生成完成那一刻定死，保存时不重算 |

`depth` 是这一版最容易被忽略、又最值钱的一个字段：没有它，"删掉的集中在第几层"
就只能靠事后猜。

## 二·五、三处"新增"，都是为了不让结论朝一个方向偏

**① `generate`：补上分母。** `create` 意图落地时 diff 是 0 条，于是"生成完一字
不改直接保存"在 `edit_events` 里是 0 行，与"这个用户从没用过"完全不可区分。10 张图
里 9 张一字未改、1 张改 10 处，只统计改动会得出"标题被普遍改短"，然后去把 16 字上限
压到 12——而那 9 张本来合适的图在表里根本没出现过。**缺的不是样本，是分母**，偏差
方向永远朝"生成质量更差"。

所以每次生成落地（`create` / `expand` / `edit` 三条路）都记**一条** `generate`，
`actor='agent'`、`node_id` / `field` / `depth` 全空，只带两个数：`node_count`（落进
画布的那棵树有几个节点，**在生成完成那一刻定死**）与 `run_id`。

> **换人说明（候选层删掉之后）。** 这条事件的前身是 `accept`：那时生成结果先进
> "候选"，用户点「应用到画布」才记一条 `accept`（`actor='user'`，载荷是
> `change_count`）。候选层删掉之后没有"应用"这个动作了，于是：
>
> - 事件改叫 `generate`，`actor` 变成 `agent`（产出这棵树的是模型）；
> - `change_count` 不再写——"这次生成有没有被改"直接查"有没有同一个 `run_id` 的
>   改动事件"就够，不需要前端算好塞进来；
> - 老数据里的 `accept` 行原样保留，`by_kind` 仍然读得到（所以后端的 `EditKind`
>   里两个字面量都在）。

`node_count` 用**独立的整数列**而不是塞进 `after`：`after` 的语义是"截断后的文本
摘要"，把计数混进去，`CAST(after AS INTEGER)` 会对每一条文字摘要静默返回 0——一个看
起来合理、实际全错的聚合，比报错糟得多。

统计口径（`GET /mindmaps/{id}/edits/summary`）：

```
分母      generated_nodes  = SUM(node_count) WHERE kind='generate'
分子      changed_events   = COUNT(*) WHERE kind IN CHANGE_KINDS
                           CHANGE_KINDS = ('update','remove','add','move','style','repair')
生成次数  generated_runs   = COUNT(*) WHERE kind='generate'
零改动    untouched_runs   = 那个 run_id 下一条改动事件都没有的 generate 行数
```

`edge` **不进分子**：分母数的是节点，"加了一条关系"算进节点改动会让比例失去意义。
`repair` **进分子**：一键修复确实删了/搬了/改了节点，不算进来，"模型给了 30 个节点、
规则删掉 12 个"会被读成"一字未改"——而 `untouched_runs` 误报的方向恰好是"生成质量
很好"。零改动那边的 kind 集合与分子**用同一个常量**（后端 `CHANGE_KINDS`）——只要
一边多认一种，就会出现"既不算改动、也不算一字未改"的黑洞，而那条恒等式
（`changed_events = 0 ⇒ untouched_runs = generated_runs`）正是读这份统计的前提。
`run_id` 为空的老 generate 行不算零改动：那不是"一字未改"，是"当时没记"。

`label_shrunk` / `removed_depth` / `removed_subtree` 三个指标没变，只是分母换了人。

**② `subtreeSize`：别把"删了一支"读成"每层都在删"。** 以前删一整支会在 depth 2…5
各留几条 `remove`，`removed_depth` 看起来"每层都在被删"，于是"初次生成挖太深"这个
结论**直接不成立**（不是方向偏）。现在一条 `remove` 代表一整棵被删的子树：只有"父节
点还在新树里"的那个节点是子树根，后代不各记一条。数的是**真的消失了**的节点——删除
时子节点被改派到别处活下来，只有根自己算 1。

统计随之分叉：`removed_depth` 只统计 `subtree_size = 1` 的零散删除；`removed_subtree`
是删除规模直方图 `{size_1: 5, size_12: 1, size_unknown: 2}`。加列之前的老数据是
`NULL`，**不做回填**，只进 `size_unknown`，不进 `removed_depth`——否则那次污染还在。

**③ `label_shrunk` 只看 `user`，且不看 `repair`。** `agent` 的改动是"模型自己又改了
一遍"，不是用户的偏好。实测 B 图只有 3 条 user 的缩短，不过滤会读成 4 条（多出来的是
agent 的 13→10）。`repair` 的 `actor` 是 `user`（扳机是用户按的），所以 `actor` 那条
过滤拦不住它——见下一节。

## 二·七、`repair`：一键修复不是"用户改的"，也不是"模型改的"

一键修复（`POST /optimization/repair`）把整棵树替换掉，diff 出来的是 `remove` /
`add` / `move` / `update(label)` 那批动作。整批事件的 `actor` 都曾是 `user`，于是**用户
回看"我改过什么"会看到一堆自己没做过的改动**。

两条路都走不通，所以第三条：

| 记成 | 后果 |
|---|---|
| `actor='user'`（旧） | 用户的账被污染；`label_shrunk` 里混进"不是人写的"样本 |
| `actor='agent'` | 更糟。`agent` 的语义是"模型算的"，而规则修复**一次模型调用都没有**——塞进去等于让"模型改动"这个分母失去意义 |
| `kind='repair'`（现在） | `actor` 仍是 `user`，但这一批事件的 `kind` 全部换成 `repair` |

分工是这四条的一句话：**`actor` 回答"谁有能动性"，`kind` 回答"这是一次什么动作"**。
`generate` 早就证明这套分工撑得住（`actor='agent'`，靠 `kind` 与"它带来的那批节点
改动"分开）。

落地三处，都不大：

| 位置 | 改什么 |
|---|---|
| `backend/app/contracts/edits.py` | `EditKind` 加 `"repair"`（一处 Literal，重导 `openapi.json` + `schema.d.ts`） |
| `frontend/src/mindmap/edit-log.ts` | `DiffOptions.kind`：给了就覆盖每条事件的 `kind`（`emit` 里一行） |
| `frontend/src/stores/mindmap.ts` | `replaceContent()` 里写死 `{ kind: 'repair' }`——它只有 `applyRepair` 一个调用方 |

统计的连带影响，三条，都处理了：

- **`by_kind` 多一个桶**：一次修复就是一条 `repair`，不再按 `add` / `remove` / `move`
  分桶。`sum(by_kind) == total` 照旧成立。**动作粒度没丢**——`field` / `before` /
  `after` / `depth` / `subtreeSize` 都还在事件行上，只是不能再按 `kind` 分组读。
- **`label_shrunk` 补 `kind != 'repair'`**：`SINGLE_CHILD` 那条修法**就是改文字**
  （"外层 / 内层"拼成一个，必然更短）。不过滤，"规则把两层标题拼成一个"会被算成
  "用户把标题改短"——而这个数字唯一的用途是给生成侧定标题长度，拿规则自己造成的
  缩短去论证它，是循环论证。
- **`by_field` / `removed_depth` / `removed_subtree` 自动不受影响**：前者的 SQL 只统计
  `update` / `style`（后端 `FIELD_KINDS`），后两者是 `kind = 'remove'` 的**精确匹配**，
  而修复的删除事件 `kind` 已经是 `repair`，自然不进——这正是要的（"用户嫌哪一层多余"
  与"规则把单子链压掉"不是同一件事）。

> **代价，写在这里**：修复删了多少节点没有专门口径，只能到 `GET /edits` 的明细里按
> `kind='repair'` + `subtree_size` 数。真图上值得补一个 `repaired_nodes`——等"账本
> 到底有没有读者"定下来再说，那是账本清单第 3 件（读路径今天在界面上没有入口），
> 见第七节。

## 二·六、`parent_id`：让"新节点挂在哪"从猜变成可判

`edit_events` 跑了几周，攒下 565 条：`update` 559 / `style` 4 / `remove` 2，而
**`add` 零条**。不是用户从没加过节点，是"加节点"这件事从来没被记成一行——于是
"用户新加的节点挂在哪"没有任何样本，任何"这个新节点与哪条论证线同源"的判断都只能猜。

补的是两处，它们各自解决一个不同的问题：

| 位置 | 补什么 | 为什么在这里 |
|---|---|---|
| 前端 `mindmap/edit-log.ts` | `EditEvent.parentId`，`add` 事件填上 | `indexForest` 的 `Indexed` 里**本来就有** `parentId`（用于判 `move`）。emit 只是没把它带出来，不是缺数据 |
| 后端 `mindmaps/edits.py` | `edit_events.parent_id` 列，值从**保存的那棵树**算 | 树是权威、事件是它的描述；描述跟着权威算，不会出现"父 id 指向不存在的节点"这种要另写校验才拦得住的状态 |

### 前端：一个已经算好、却没被带出来的字段

`diffEdits` 的 `indexForest()` 给每个节点建 `{node, parentId, depth, index}`，`parentId`
早在那里——`move` 事件就是靠它判的。`add` 那条 emit 只是没把它写出来：

```ts
emit({ kind: 'add', nodeId: id, after: clip(...), depth: entry.depth,
       parentId: entry.parentId })   // ← 只有这一处是新的
```

**`undefined` 与 `null` 是两件事**：`undefined` 表示这类事件不记父节点
（`update` / `style` / `remove` / `edge` / `title` / `generate`），`null` 表示它就是
某棵子树的根。混成一个值，读的人就分不清"根"和"没记"。

### 后端：为什么不把 `parentId` 塞进请求体

`EditEventIn` 是 `extra="forbid"`，给它加字段就要重导 `openapi.json` 与
`schema.d.ts`——那是另一条线正在改的两个文件。而这一列要回答的事实，在保存那一刻的
**树**上是唯一确定的，不需要谁把它抄一遍：

```
保存 → body.content（整棵树）→ edits.parents_of(content) → node_id → 父 id
     → INSERT ... parent_id
```

三个好处，都不是"省事"：

- **不会不一致**：前端算的 `parentId` 与后端的 `parents_of` 用同一套口径（见下），
  但真正进库的是从落库那棵树算出来的那一份，与 `content` 永远对得上；
- **不动契约**：`openapi.json` / `schema.d.ts` / `EditEventRow` 一个字节没变；
- **两种图型免费**：`agent/shapes.roots` 已经是三型统一的读侧适配层。

口径（三处必须逐条一致，否则同一条挂载关系会读出两个答案）：

| 图型 | 什么叫"根" |
|---|---|
| 树 | 中心主题（`root`） |
| 鱼骨 | **六根骨各自是根**——它在画布上挂在主骨上，但那是 `FishboneBone` 的关系，不是 `Node` 的父子关系 |
| 流程 | **各阶段各自是根**，理由同上（`FlowStage`） |

### 列的语义，一句话

> `parent_id` = **保存那一刻 `node_id` 在树上的父节点**。

所以：`add` 有值（"新节点挂在哪"）；`remove` 一定是 `NULL`（那个节点已经不在树上了
——不是"删除前的父"，要那个得另记一列）；`title` / `generate` 没有节点所以 `NULL`；
`edge` 的 `node_id` 是边的源节点，它在树上，于是有值（如实记它，不因为"这条事件不改
节点"就抹掉一个成立的事实）。

### 列加在哪：为什么不是 `repository.py`

那张表的 DDL 确实在 `mindmaps/repository.py`，而它正在被别人改。补列写在了
`mindmaps/edits.py::ensure_schema`——`edit_events` 从建表到读写全在那个模块（仓储层
只剩建表语句与一个索引），所以"这张表后来加的列"归它的唯一使用方补齐，是职责收口。

形状照 `knowledge/library.py::ensure_schema` 与 `memory/store.py::ensure_schema`
（模块自持 DDL、幂等、拿到连接后立刻调），判据照 `repository._ensure_columns`：
**只吞 `duplicate column name`**，别的错误继续抛——缺列的后果是 `record()` 的 INSERT
抛 "no such column" 被它自己的 `except` 吞掉，**所有事件静默丢失**，`total` 恒为 0，
看着和"没人改过"一模一样。

老行上是 `NULL`，不做回填：`NULL` 在这里有确切含义（"当时没记"），比编出来的空串诚实。

### 读路径：先只服务库内读者

`EditEventRow` 是 `GET /mindmaps/{id}/edits` 的响应模型，给它加字段就要重导
`openapi.json`。所以这一列现在只有一个读入口 `edits.parent_ids(map_id)`，返回
`(kind, node_id, parent_id)`，缺省只取 `add` / `move`（"放置动作"）。

**这不是将就**：`node_count` 当初也是先落库、后有统计口径的。等这些读数证明它有用，
再决定要不要进接口。



`POST` / `PUT /api/mindmaps` 的请求体里带 `events`（可省略）。

决定性的理由：**第一次保存之前根本没有 `map_id`**。一个
`POST /api/mindmaps/{id}/edits` 要么发不出去，要么必须先 create 再补发——于是多出
"内容存了、事件没存"这种半截状态，而统计从此只看见部分改动，且没有任何地方能察觉。

并进保存之后：两者同一次请求、同一次成败；409 冲突时一起拒，重试一次就都补上，不会
出现"事件已写、内容被拒"的统计漂移。

单次最多 500 条。超出的部分**不是丢弃**，而是留在前端队列里等下一次保存（分批），
只把条数上报成一条服务端 warning——不在表里插一条"我截断了"的假事件，因为 `total`
必须是真实改动数。

事件写失败**不让保存失败**（`edits.record` 内部吞掉并记 warning）。为了让统计写进去
而让用户看到"保存失败"、进而重试撞 409，方向完全错了。

## 二·八、谁改的：`owner` 从"只写"变成"也读"

`actor` 只有 `user` / `agent`。它回答"**谁有能动性**"，**永远分不出张三和李四**——
这不是 bug，是分工（`repair` 那条同一条逻辑：`actor` 答能动性，`kind` 答动作）。
"哪一个人"在同表另一列 `owner` 上：`user:<id>` / `guest:<id>` / 空串。

这一列 2026-11 就在写了：`router._record_edits` 传 `current_owner()`。
但 `EditEventRow` 没有它、`recent()` 也不读它——于是"这张图是谁改的"只能连数据库查。
**不是没记，是没读。** 2026-11 的协作第 ① 环补的就是这条读路径：契约加
`owner` / `actor_name` / `actor_is_me`，`recent()` 用 `LEFT JOIN users` 取 `username`。

三态（与 `docs/SCOPE.md` §3.1.1 同一张表，两处写同一件事是因为两边的读者不同）：

| 库里 `owner` | 契约 `EditEventRow` | 界面念 |
|---|---|---|
| `user:<uuid>` | 原串 + `actor_name` | 用户名；是当前读者时念「你」 |
| `guest:<uuid>` | 原串，`actor_name` 为 `null` | 「游客」 |
| `''`（历史行） | `null` | 「未知用户」 |

四条判据，每条挡一种具体的错：

1. **不新增 `actor_user_id` 列。** 同一事实两列是本仓最贵的故障形态（`auth/owner.py`
   开头"一张表一个 owner 列"），而 `memory/summarize.py` 已经在按 `edit_events.owner`
   做归属归纳——它已经是那个真相。加第二列会让"哪一列是真的"变成下一个要判的问题。
2. **历史行读成 `null`，不补猜。** 拿 `mindmaps.owner`（图的创建者）去填历史事件的
   `owner` 是编造：一张图可以被多个人改过。与 `origin` 字段同一取向——unknown 写
   unknown。界面上念「未知用户」，不是「错误」，也不是某个人的名字。
3. **`LEFT JOIN` 不是 `INNER JOIN`。** `users` 里查不到的 id（账号被删、跨库迁来的
   行）用内连接会让那些行从明细里**静默消失**——"账本少 200 条"比"200 条不知道是
   谁"糟得多，因为前者看起来像"那段时间没人改过"。
4. **`actor_is_me` 由服务端算。** 游客身份是 HttpOnly cookie 里的 uuid，前端拿不到
   也没法可靠比对；让它猜就会把"别人改的"念成"你改的"。而 `owner` 为空时它恒为
   `false`——空串与"还没有身份的人"相等，只写 `owner == me` 会把历史行念成"你"。

**单人场景仍念「你」**：绝大多数图只有一个人改过，念用户名会把语气从"你看你改的"
变成"你看张三改的"，而那个人就是正在看屏幕的人。多人协作时（`actor_is_me` 为假）
才念名字——**同一个界面，两种场景各说自己的话**，不需要一个开关。

## 四、刻意不记的三件事

| 不记 | 理由 |
|---|---|
| 撤销 / 重做 | 一次被撤销的编辑不是用户的最终意图。记了它，`label_shrunk` 会同时收到"18→9"和"9→18"，平均值被拉回中性、次数却翻倍——比不记更糟。"用户反复撤销"该是另一个指标，这一版不做。 |
| `create` 落地的**整棵树** | 整棵树都是"新增"，那不是 diff，是把整棵树重念一遍。与 `diffCandidate` 对空基线返回 `null` 同一条判断。注意这条只否掉了"整棵树"这个载荷，**没有否掉"生成"这个动作**——动作记成一条 `generate`（见二·五）。 |
| 换朝向 / 换布局 | 它写在 `content` 里，但回答不了"生成侧该改什么"，记下来只是噪音。 |

## 四·五、死表探测器：一张永远 0 行的表不会自己喊

`user_prefs` 有"尚未生效"这种标记，`edit_events` 原本没有——于是"永远是 0 行"这种
故障能静默存在很久。实测有过 40 分钟：8000 跑着旧代码，前端在发事件、后端在丢，而每
一张图的 `summary.total` 都是 0，看起来和"没人改过"一模一样。

两条读数：

- 单图：`summary` 多了 `last_event_at`（最近一条事件的**入库**时刻，空表是 `null`）。
  `total=0` 与"这张图没人改过"长得一样，`last_event_at=null` 说的是另一件事——这张
  图从来没有过任何事件。
- 跨图：`GET /api/mindmaps/edits/health` 给昨日编辑过的图数 / 昨日保存的图数。
  **判据："保存了但没有任何事件"在正常情况下不该发生**（每次生成落地都记一条
  `generate`，连一处没改也记），所以 `saved > 0 且 edited == 0` 就是链路断了。

两个方向不对称，这很重要：链路真断时它**一定**报警；反过来只会漏报（`saved_maps`
是下界：`mindmaps` 只留最后一次保存时刻），不会因为"数据少"就报成健康。唯一的误报
窗口是跨零点那一次保存——`updated_at` 写在事件之前几毫秒，可能落进相邻两天。

## 四·六、父图没了之后：孤儿行

`edit_events` 里存着 `map_id`，而 `mindmaps` 没有外键指向它（建表注释写了理由）。所以
"图没了、事件还在"这个状态**是**可发生的，它有两条来路：

- **用户删图**：不走这条。`repository.delete_map` 在同一个事务里把账本一起删掉（三条
  理由见那边的 docstring：坐标失去意义、`edited_maps` 的分母被污染、"删了还想看改了
  什么"救不回来）。
- **一次性清理**（2026-12，`scripts/clean_guest_maps.py`）：**刻意不删**。那批图属于
  游客、写入口已经关掉、没有任何读者（见 `API.md` 的「游客能读不能写」一节），而账本
  记的是"谁在什么时候改了什么"——删了没有任何地方能还原。所以先保住证据。

那批孤儿行的读行为**实测过**（`tests/test_clean_guest_maps.py` 三条用例钉着）：

| 入口 | 答什么 | 为什么 |
|---|---|---|
| `GET /mindmaps/{id}/edits` | **404** `not_found` | 路由第一行 `repository.get_map(map_id)` |
| `GET /mindmaps/{id}/edits/summary` | **404** `not_found` | 同上；不是"全零统计" |
| `edits.summary(id)` / `edits.recent(id)`（库层） | 照旧返回，不抛 | 它们只查 `edit_events`，与 `mindmaps` 没有 JOIN |
| `GET /mindmaps/edits/health` | 200，但 `edited_maps` **把孤儿算进去** | 它是 `COUNT(DISTINCT map_id) ON edit_events` |

最后一行是保留账本的**代价**，也是这批孤儿唯一会反咬的地方：那个数回答的是"这张表还
在工作吗"，而在孤儿行落进昨日窗口时，它会把一张已经删掉的图算成"昨天有人改过"。
`saved_maps` 查的是 `mindmaps`，所以 `chain_suspect` 不会被它触发成假警报——被污染的
只有 `edited_maps` 这个分子。

### 那份 29 张的实测是**同形状造的**，不是真库

必须先说清：本机 `mindmaps` 库现在是空的，而它**不是本来就没有数据**——
2026-11-30 有一次误跑：`MINDMAP_TEST_DSN` 指到了 `mindmaps`，`fresh_db` 每用例
`DELETE FROM` 全部表，574 条 `edit_events` 与 29 张图被清空。`conftest.py` 的
`_refuse_non_test_database()`（库名不以 `_test` 结尾就 `pytest.exit(2)`）就是那天补的，
判据与现场在提交 `506d21b` 的消息里。

所以"真库读数"只能引交接文档记的那份（29 张 / 5 张 `guest:` / 24 张无主），而下面这份
实测是**按同一个形状造出来的**（5 张 `guest:` 各 6 节点 + 24 张无主 + 5 条事件），跑的是
真脚本、读的是真接口：

```
删前：guest=5  unowned=24  total=29  events=5
删后：guest=0  unowned=24  total=24  events=5  orphan_events=5
health：edited_maps=5  saved_maps=0  chain_suspect=false
```

所以清理脚本的输出里有一行"保留 N 条改动人事件（不级联删）"——那是这批孤儿在操作者
眼前唯一的一次露头，清理之后他就再也看不到它们了（列表不陈列、读路径 404）。

### 能不能只上线"停收游客写"、把清理留到以后

**代码上能，发布上不能。** 两条改动互不依赖（各自的用例都能单独跑），但停收写这件事
**自己会把"孤岛"变成"孤儿"**：

- 停收之前，那批 `guest:` 行还有**唯一的读者**——写它的那台浏览器。cookie 里的 uuid
  就是 `owner`，所以"他还能打开、还能改"，只是别人读不到。它是孤岛，不是孤儿。
- 停收之后，403 的文案是「登录后才能保存到账号。」，于是他**会去注册**，注册出来的是
  `user:<id>`——与那张 `guest:<uuid>` 行没有任何关系。而他一旦换设备、清 cookie、
  或者只是换了浏览器，那个 uuid 就没了：**连唯一的读者也不存在了**。
- 所以停收上线的那一刻起，"还有人能读"这件事开始按时间单向消失，不可逆。留着不清理，
  等于把一批"决策已经做完、但执行没做"的行钉在库里——下一个人看到 5 张 `guest:` 行，
  而没有任何代码解释它们为什么还在。

判据因此不是"哪条先上"，而是**发布单元**：停收与清理必须同一次发布（先清后关也行，
那只是同一次发布里的两个动作），并且把 dry-run 的输出留档——它是那批行存在过的唯一
记录。`scripts/clean_guest_maps.py` 的默认 dry-run 就是为这件事准备的。

## 五、局限：不要让日志看起来能回答所有问题

一次真实跑批（20 节点的旧图，用户改 12 条标题、上 3 个色、写 2 条备注、挪 1 个节点、
加 4 个、零散删 7 个、把一支 4 个节点的整支删掉，再让 agent 生成一轮）得到：

```
total 37   by_actor {user:31, agent:6}
by_kind {update:20, remove:8, add:4, style:3, move:1, generate:1}
by_field {label:16, color:3, detail:2, note:2}
label_shrunk {count:13, avg_before:14.4, avg_after:6.0}   ← 只算 user
removed_depth {3:2, 4:4, 5:1}                             ← 只算零散删除（7 条）
removed_subtree {size_1:7, size_4:1}                      ← 另有一支 4 个节点整支被删
generated_runs 1   generated_nodes 22   changed_events 36   untouched_runs 0
last_event_at "2026-11-17T09:35:11.208Z"
```

（`by_kind` 里 `generate` 的位置在过去是 `accept`：候选层删掉之前，那一轮是"用户点了
应用"才记的。老图上的历史行仍然显示 `accept`，口径见二·五。）

看起来能直接推导出三条处方：**标题太长了**（13 条缩短，14.4 → 6.0 字）、**生成挖得
太深**（零散删掉的 7 个里 4 个在第 4 层）、**有一整支不该生成**（4 个节点被一次删掉）。
这三条推论**都可能是错的**，而且错法各不相同：

- **缩短 ≠ 太长。** 用户也可能只是在压缩视觉密度，或者这张图本来就要放进一页 PPT。
  工具有个"画布 24 字截断"，用户把 14 字改成 6 字也可能是在给节点框留白。
  要区分这两种，需要**同一个节点上没有其它改动**的样本，以及"缩短后图的总节点数
  变没变"——这一版都没记。
- **删在第 4 层 ≠ 初次太深。** 也可能是因为第 4 层的内容质量最差（模型在深层只会写
  "进一步细化"这种废话），那该改的是提示词而不是深度参数。日志只有 `depth`，没有
  "被删的那句话写了什么"——按这一版的取舍，`label` 存了全文，所以**这一条其实能查**：
  `GET /edits` 里 `kind='remove'` 的 `before` 就是那些标题。这是设计里少有的"事后
  还能补查"的地方。
- **整支被删 ≠ 某一层被嫌弃。** `size_4` 那条说的是"这一支整体没用"，它可能很浅也
  可能很深；`removed_depth` 现在只数零散删除，正是为了让这两件事别混成一条。
- **`by_actor` 里 `agent` 那 6 条是生成一次性落地的**，不代表用户认同每一处——用户
  可能只想改 1 条，落地带来了 6 条。判断"用户是不是根本没动"看的是
  `untouched_runs` / 同一个 `run_id` 下有没有改动事件，而不是看某一条事件。
- **"一次生成改了几处"与"这次生成有没有被改"是两个问题。** 前者是 `changed_events`
  与 `generated_nodes` 的比，后者是 `untouched_runs`。只看前者会得出"每节点被改 0.8
  次"这种看不出方向的数；加上后者才知道那是"普遍改了 0.8 次"还是"9 次一字未改、
  1 次改了 8 处"——两种情况的处方完全相反。
- **"改了又改回去"会被记成两次改动。** 撤销重做刻意不记，但用户手工把 9 字改回 18
  字是一次真实的 `label` 改动：`label_shrunk` 收到 18→9，也收到 9→18（后者不计入
  `count`，因为没变短）；两条都留在 `by_field` 里。要判"这个用户改来改去"需要按
  `node_id` 串时间线，这一版没有这个视图。
- **"用户删了自己刚加的节点"与"删了模型生成的节点"分不开。** 两者都是
  `kind='remove'`。要分开必须顺着 `nodeId` 回溯"它是这棵树里本来就有的、还是本次
  会话里 `add` 出来的"——可行，但要一次跨事件的关联查询，这一版不做。
- **样本量。** 一次手工跑批是 37 条（见 §五），但**那不是一个可引用的样本量**：
  2026-11-30 按真库量过（`docs/TRAINING-SAMPLES.md`），`mindmaps` 里 574 条
  `edit_events` 中 **550 条是脚本灌的**（一张 561 节点图的同一毫秒、`owner` 空、
  `after` 一律 `before + "（改）"`），真人事件 24 条，去噪去重后**可配对成训练样本的
  只有 5 条**。所以"37 条来自一张图"这个说法**别再当样本量引用**——它量的是那一次
  跑批里的行数，不是"有多少可学的改动"。而这个区别是实质的：550 条假数据能让任何
  "事件总数"好看十倍，而它们一条都配不成 `(context, rejected, chosen)`。
  一张图的改动分布与"这个人怎么用这个工具"仍是两件事，而这张表只按 `map_id` 存。
  要回答后者，得跨图聚合（`GROUP BY map_id` 再平均），
  这一版没有这个接口（`/edits/health` 只回答"链路还活着吗"）。

一句话：**这张表能告诉你"改动集中在哪"，不能告诉你"为什么"。** 前者已经够砍掉一
大半的猜测（不用再开会讨论"用户到底嫌哪里不好"），后者仍然得靠看具体的那几十条
`before` / `after`——所以 `GET /edits` 明细那条路径不是附属品，它是把分布翻译回
人话的唯一入口。

## 六、代码位置

| 位置 | 内容 |
|---|---|
| `frontend/src/mindmap/edit-log.ts` | 类型 + `diffEdits` / `acceptEvent` 纯函数（三条判断与两处"分母"都在这里） |
| `frontend/src/stores/mindmap.ts` | `pendingEdits` / `pushHistory(origin)` / `collectEdits`；`save()` 里分批提交、成功才清；`replaceContent()` 是 `kind='repair'` 的唯一产地 |
| `frontend/src/api/client.ts` | `saveBody`（空数组不发字段）、`getEditSummary`、`listEditEvents`、`getEditHealth` |
| `frontend/src/stores/ledger.ts` | 账本 store + 纯函数：`foldEvents`（一键修复折叠）、`headlineOf` / `notesOf`（摘要读数）、`healthWarning` |
| `frontend/src/components/EditLedger.vue` | 右抽屉里那一块「改动记录」，收起时不发请求 |
| `backend/app/contracts/edits.py` | `EditEventIn` / `EditEventRow` / `EditSummary` / `EditHealth` |
| `backend/app/mindmaps/edits.py` | `record` / `summary` / `health` / `recent` / `clear` |
| `backend/app/mindmaps/repository.py` | `edit_events` 表、索引与幂等补列（`_ensure_columns`） |
| `backend/tests/test_edit_events.py` | 45 条：落库、统计、三个关键指标（含 `repair` 三条过滤）、两处分母、旧表补列、五个边界 |
| `frontend/tests/edit-log.spec.ts` | 33 条：diff 正确性、actor 区分、子树规模、accept 三条路、只存长度、500 上限、清空时机、撤销不记 |
| `frontend/tests/repair-ledger.spec.ts` | 3 条：`repair` 覆盖只动 `kind`、保存请求体里就是 `repair`、手工编辑仍是 `update` |
| `frontend/tests/ledger.spec.ts` | 11 条：真事件形状读成四行、修复折叠与明细反推、摘要三条读数、健康只在异常时说、只看选中节点、换图清空、读不到时说原因 |

## 七、这个账本今天谁在读

加 `repair` 之前先问一句：**加第 9 种 `kind`，价值在哪？** 三条读路径
（`GET /edits` 明细、`/edits/summary`、`/edits/health`）当时**在界面上没有入口**——
`api/client.ts` 里那三个函数零引用。也就是说，这些事件记了但没人看。

（**第 3 件已经把这个缺口补上了**：三条都有了界面入口，见七·五。下面这张表记的是
当时的查实结果，留着是因为"谁在读"这件事每加一种 `kind` 都要重新查一遍。）

把"谁在读"查实（不是照 docstring 抄），只有三类，而且与注释里的说法不完全一样：

| 消费者 | 读什么 | 现在成立吗 |
|---|---|---|
| `scripts/` 的三个报告脚本（`memory_corpus_report.py`、`measure_profile_ab.py`、`build_propositions.py`） | **裸 SQL 直读表**：前者 `GROUP BY kind, actor`，中者数 `kind='remove'`，后者用 `edit_events.id` 回指观测 | **成立**。加 `repair` 之后前者会多出一个正确的桶（而不是把规则干的事混进 `(update, user)`），中者的精确匹配天然不受影响 |
| `GET /mindmaps/{id}/edits/summary`（`edits.summary()`） | 分母、`label_shrunk`、`removed_*` | **成立**（第 3 件接上）：`EditLedger.vue` 展开时读，标题行那句摘要 + "标题平均从 18.3 字改到 9.1 字"三条读数就是它的全部内容 |
| `GET /mindmaps/{id}/edits`（`edits.recent()`） | 明细：那 42 条具体是什么 | **成立**（第 3 件接上）：同一个面板的列表，逐条念成人话 |
| `GET /mindmaps/edits/health`（`edits.health()`） | 跨图的链路读数 | **成立，但只在异常时露面**：`chain_suspect` 为真才显示一行，正常时一个字都没有（理由见七·五） |
| `edits.parent_ids()` | `add` / `move` 的父样本 | **零产品引用（仍是）**：`tests=6`、`scripts=0`、`app` 内只在注释里出现。第 3 件判的是"不接 `link.py`、改注释"——那半句"服务 link.py 的候选"已删，理由与保留依据都写在函数 docstring 里 |

所以这一轮改的不是"让一个没人看的东西更准"。准的对象是三个裸 SQL 报告脚本：它们
按 `(kind, actor)` 分组读表，修复事件混成 `(update, user)` 之后，那些报告会把"规则干的"
读成"用户改的"——而 `docs/` 里几处结论正是从这些报告来的。至于 `summary()` 那两条恒等
式：今天没有程序化读者，但它是"人 curl 一下"与**以后接界面**的唯一自校验入口。

**"第 3 件（接界面/接消费者）该不该排在这一件之前？"——不该。** 三个理由：

1. **成本差一个量级**：这一轮是"一个枚举值 + 一条过滤 + 一个常量"（十行量级），
   第 3 件是接线（以天计）。
2. **记账口径不可回溯**：今天错记成 `user` 的行，界面接上之后没法从历史里分辨"这条是
   用户改的还是规则改的"——只能靠同一个 `at` 里混着 `remove` 去猜。补一条过滤只要一行，
   改历史要一次数据手术。
3. **接线之后第一屏就会读 `label_shrunk`。** 先接界面、后修口径，等于先给用户看一份
   已知偏高的数字。

顺带说清 `parent_ids` 的结局（清单第 3 件）：docstring 与事实不符（说服务 `link.py`，
而 `link.py` 的两条父来源都读树、不读事件表），**处理方式是改注释，不是接线**。改完
之后这一列的身份是"唯一的具名读路径 + 零产品调用方"，保留依据写在函数 docstring 里
（这一列每次保存都在写；删掉读路径会让它只剩"写"和"测试直查库"两件事）。

## 七·五、界面接上之后：账本回答哪个问题

清单第 3 件把三条读路径接到屏幕上，落点是右抽屉里一块可折叠的「改动记录」
（`components/EditLedger.vue` + `stores/ledger.ts`）。它是**整图视角**的列表，不是
节点详情的一部分——判据是数据形状：三条读路径全部以 `map_id` 为键，`summary` 里每
一个数字（`label_shrunk` / `removed_depth` / `untouched_runs`）都是整图口径。

### 三个用户问题，界面答了哪个

| 问题 | 答了吗 | 在哪 |
|---|---|---|
| ① 这张图改过什么（整图审计） | **答了**，这是它唯一的主语 | 列表逐条 + 标题行那句"模型给了 47 个节点 · 图上 6 处改动 · 1 / 2 次生成一字未改" |
| ② 这个节点为什么变成这样 | **答了一半，而且刻意只答一半** | "改过几次、改成了什么" = 选中节点后勾「只看选中节点」；"为什么"不在账本里（它只有 diff，没有理由），那是 `StructureCheck` 的活 |
| ③ 模型和规则各改了多少（信任判断） | **答了**，但没做成饼图 | 三种颜色 + 三句人话：`模型生成 · 32 个节点`、`你改短了标题：…`、`规则整理 · 38 处`（下一行：`删了 12 个节点（其中 3 整支）· 改了 21 处文字`） |

② 没答的那一半不是"不需要"，是**账本没有那个数据**。要答"为什么"，缺的是"改之前
那句话是谁的产物"——`before` 有（`label` 存全文），产物来源没有（`MindNode` 没有
手动/生成标记，见五、局限）。所以它是"该另做"，落点在诊断与来源引用，不在这块面板：
把半截答案摆进节点详情，会让人以为那里能归因。

### 三个硬约束

1. **不许出现 `kind` 码。** 文案只从事件行上真有的字段拼：`move` 只有父标签或位次，
   所以写"换了父节点：主题 → 风险"，不写"把「某节点」移到了「风险」下面"（事件里
   没有那个节点的名字，硬写就只能从 `node_id` 猜）。认不出的 `kind` 原样显示，与
   `mindmap/diagnostics.ts` 对未知诊断码的做法一致。
2. **一次修复折成一条。** 分组键是 `at`（整批替换只取一次时刻），列表按
   `at DESC, id ASC` 排，所以"同一批"必然相邻。折叠行的摘要从载荷反推
   （`subtree_size` → 删了子树；有 `field` → 改了那个字段；`"第N位"` → 重排；无
   `before` 有 `after` → 新增），因为这一批的 `kind` 全被 `repair` 覆盖了——**动作名
   丢了，载荷还在**，所以能反推，但不能假装读 `kind`。
3. **`getEditHealth` 只在异常时说话。** `edited_maps` / `saved_maps` 两个跨图数字对
   "这张图改过什么"没有任何帮助，正常时摆出来只会让人在两个与自己无关的量之间找
   意义。而 `chain_suspect` 一旦为真，它就是用户唯一能看见的"账本可能没在记"——这张
   表静默坏过 40 分钟，期间每张图的 `total` 都是 0，看着和"没人改过"一模一样。
   所以：正常零字，异常一行琥珀。

### 折完之后一张图几行

用五、那组真实跑批换算（37 条事件：`generate` 1 + `update` 20 + `remove` 8 + `add` 4
+ `style` 3 + `move` 1）：**没跑过修复就是 37 行**——一次手工动作一条，本来就该逐条
读。跑过一次一键修复之后，那一次写进来的几十条折成 **1 行**；一张正常使用的图落在
10~20 行量级，最上面三行通常是"生成 / 你改了什么 / 规则整理"。

### 那三个裸 SQL 报告该不该也搬上来

`memory_corpus_report.py`（`GROUP BY kind, actor`）、`measure_profile_ab.py`（数
`kind='remove'`）、`build_propositions.py`（用 `edit_events.id` 回指）——**不搬。
理由不是"数据同源不该分两处"，而是消费者不在屏幕前**：

- 前两个的产物是**数据集 / 读数文件**，消费者是训练与评测流程；`build_propositions`
  的产物是命题语料，消费者是另一条构建流水线。界面上没有"我要这份语料"这个动作的
  位置，搬上来只会多一个点了不知道去哪找产物的导出按钮。
- 但 `docs/` 里几处结论确实来自它们，所以**它们依赖的那几个数必须能在界面上复算到
  单图这一层**。这就是 `summary` 那四个字段上界面的原因：`generated_nodes`（分母）、
  `changed_events`（分子）、`untouched_runs`（"一字未改"）、`label_shrunk`（缩短）；
  `measure_profile_ab` 那个"删了多少"更已经进了界面（`removed_depth` 那一行）。
- 差的只有**跨图**那一层（脚本 = 全库之和，界面 = 这张图）。它该有的形态不是"搬
  脚本"，而是"一个把所有图的 `summary` 求和 / 求分布的只读面板"。它的真消费者现在
  只有写 docs 的人，频率一周一次——所以判**"该另做，但现在不做"**：等有人第二次要
  在屏幕前问那个跨图的数，再动。在那之前脚本留在 `scripts/`，输出接 `docs/`。

## 七·六、三人并发：账本记不记得住三个不同的人（2026-11）

判据两条：

1. 三个人**同时**保存，三条事件都在；
2. 三条的 `owner` 互不相同。

为什么这条要单独测：`edits.record` 写失败只记 warning（"为了统计丢掉一次真实保存，代价方向
完全错了"，见 `router._record_edits`），所以"少记一条"在界面上完全看不出来；而
`current_owner()` 读的是 contextvar，如果哪一天它被缓存成模块级变量，三个人会记成同一个人，
**而"记录成功了 3 条"仍然成立**——分母对了、归属全错。

读数（`backend/tests/test_three_way_collab.py::test_three_people_are_all_recorded_in_the_ledger`）：

```
三人并发保存 → 3/3 落库 → 账本 3 条 → owner 3 个不同值 → actor_name = {A, B, C}
```

`actor` 仍然是 `user`（它只分"人 / 模型"），"哪一个人"只长在 `owner` 上——与
`auth/owner.py` 那句"一张表一个 owner 列"同一条取向，这一轮没有再添加第二个归属字段。

**409 那次不写账本**：内容没落库，事件就没有归属（`_record_edits` 的注释写着"一起拒"，
重试一次两者都补上）。实测三人混合情形（陈旧 409 / 新鲜 200 / 新鲜 200）之后，账本里只有
两条，且没有那条被拒的改动——所以"我按了保存"与"我做了一次改动"在账本上仍然分得开。

**这份账本回答不了的一件事**（**2026-11 已补，见下一节**）：谁的通知。合并回执
（`MergeReport`）挂在**触发合并的那次保存**上，所以"你的值被谁覆盖了"只寄给覆盖你的人，
被覆盖的那位收不到。三人同字段时这条缺口一定出现（第一个保存者拿到 200 + `merge: null`）。
当时的判决是：补它需要把最近一次冲突持久化到图上、并在读的时候按 `owner` 过滤——那属于
另一环，那一轮只把事实写清在 §3.1.9。

## 七·七、回执的受众：那条"你的值没了"该寄给谁（2026-11）

§3.1.9 判红的那一条在这里补齐。缺口的原文是：

    回执只回给**触发这次合并的那次保存**。三人同字段时，第一个保存者拿到的是
    `200 + merge: null`（普通覆盖，他以为成功了），他的值随后被第二、第三个人覆盖，
    而那两条 kept/lost 记录寄给了覆盖他的人。**被覆盖的人永远收不到自己的那一份。**

### 四条候选，逐条判

| 候选 | 判 | 理由 |
|---|---|---|
| **a** 冲突持久化到图上、按 owner 过滤读 | **选它** | 唯一能回答"这条记录是给谁的"。而且它不改任何现有通道的形状。 |
| b 在 `saved` 帧里带"谁被覆盖了" | 否决 | 与 `contracts/live.py` 的判决正面冲突：帧里只有一个版本号，**不带身份、不带内容**。加"谁被覆盖了"同时破坏两条（身份 + 内容摘要），还会把 presence 从后门带进来。 |
| c 客户端 refetch 之后比对"我的值还在不在" | 否决 | 判据本身不成立：我写 `Y`、对方也写 `Y`，refetch 后 `Y` 在——那是谁的 `Y`？不可分。而且它答不出"为什么变了"，只能答"变了"。 |
| d 不做，只写进文档 | 否决 | 缺口会伤人：A 以为成功、值消失、无人告知。那不是"已知限制"，是缺陷。 |

**为什么 a 比 b/c 强，一句话**：只有 a 能回答"**这条记录是给谁的**"。b 在广播里猜，
c 在客户端猜，而服务端在合并那一刻**知道答案的一半**（另一半见下）。

### a 的三个落点，以及那个差点做错的地方

1. **`mindmaps.last_owner`（新列）**——当前这一版是谁写进去的。
   ★ 这里差点做错：`mindmap_versions.owner` 看起来就是现成的答案，但它记的是**墓碑**
   （"这一版被谁顶掉了"），与"这一版是谁写的"恰好差一位。它在整个仓库里**零消费者**
   （只写不读），也就是说随时可能被人当成"作者"去改——把归属押在它上面是错的。
   所以新加一列，语义单一、写入点只有两处 `UPDATE`，漏不掉。空串是**诚实值**：加这一列
   之前的老数据没人知道作者，那时不投递（与"拿不到 base 快照就回 409"同一条原则：
   不知道就不猜）。
2. **`merge_conflicts`（新表）**——每条记录带 `kept_by` / `lost_by`，**落全量不截断**。
   回执那份截到 `MAX_CONFLICTS_REPORTED = 200` 是给界面的；投递也截断的话，第 201 条被
   覆盖的那个人永远收不到——那正是这一整套机制要消灭的形状。为此 `merge_tree` 加了一个
   `sink` 出参（默认 `None`，行为逐字节不变），交出**截断前**的全量。
3. **`GET /mindmaps/{id}/conflicts?since=version`**——按当前身份过滤。

### 保留窗口：跟 `KEEP_VERSIONS` 一致（20 版）

判据不是"用户多久回来看一次"，而是更硬的一条：**一条冲突记录只有在"它提到的那一版还
可能被当成 base"时才有用**。`mindmap_versions` 留 `[current-19, current]`，所以任何一次
**还能成功合并**的提交，其 `base ≥ current-19`；窗口之外的那一段，保存已经退化成 409
人肉三选，那时界面上给的是三选而不是"你上次被覆盖了"。

两个窗口用同一个数还有一个好处：用户在 `HistoryDrawer` 里能回看到的那一段，与他能被告知
的那一段，是同一条。删除点在 `repository._snapshot`——它本来就是"保留窗口的推进器"，
而且**普通覆盖也会推进它**，否则一张只做覆盖的图会攒着老记录永远不清。

### "跟谁有关"是两条查询，措辞不同

一条记录（`node X 的 label，kept = B 的值，lost = A 的值`）对两个人意味着**相反的两件事**，
所以 `role` 由**读的人是谁**决定，不是由记录本身决定：

- `lost_by = 我` → `role = "lost"` → **"你的一处改动被覆盖"**（要不要改回来，他得知道原值与现值）
- `kept_by = 我` → `role = "kept"` → **"你的一处改动覆盖了别人"**（他得知道该跟谁说一句）

两条都返回。`kept` 那一面在触发者的保存回执里已经出现过一次（`MergeReport.conflicts`），
这里再给一遍不是为了提醒，而是"**我覆盖了谁**"只有服务端知道——d 档语义下"我赢了"是一个
对方会察觉的事实。

同一个人可以既是 `kept_by` 又是 `lost_by`（连着保存两次、第二次基于旧版本）。这时判 `lost`：
"你的改动被覆盖了"是更要紧的那条信息，而"你覆盖了你自己"没有信息量。SQL 里那个
`CASE WHEN lost_by = ? THEN 'lost' ELSE 'kept' END` 就是这一句。

### 形态：拉，不是推；说在 `status` 一行，不弹窗

帧里仍只有一个版本号（`contracts/live.py` 一个字没改）。打开图（`loadMap` 末尾）与收到
`saved` 帧（走 `syncFromChannel` → `loadMap`，所以一处就够）各拉一次。**没有冲突时一个字
都不说**——这一条与"被覆盖的人要被告知"同等要紧：本项目没有 presence，节点级的"被别人改过"
会变成常噪声，而噪声的下场是被无视。

会话内用一个 `Set` 去重（键含 `map_id` / `version` / `role` / 两个 owner）：同一条记录在
一次会话里只说一遍。刷新页面之后它是空的，于是会再念一次——**可接受**，它不假，且落在状态
行上不挡任何操作；做一张服务端的每人每图已读表只为省这句话，不值得。

### 真跑读数（`backend/tests/test_conflict_audience.py`，串行 A → B → C 改同一个 `b1.label`）

```
[受众] A 打开图看到：lost=A 的值→B 的值
[受众] B 打开图看到：kept=A 的值→B 的值、lost=B 的值→C 的值
[受众] C 打开图看到：kept=B 的值→C 的值
```

A 那一条正是原来判红的那一条：**他没有任何回执，但他现在查得到**。B 那两条是链式的第二段
——他先覆盖了 A，随后又被 C 覆盖。

### 代价（说清楚，因为这确实是一笔开销）

打开图与每次收到 `saved` 帧各多一次 `GET /conflicts`。它读的是一张有 `(map_id, version)`
索引的表、窗口内行数有界。三条既有前端用例的"发了几次请求"断言因此改了判据（从"数所有
请求"变成"数**内容**请求"）——那不是为了让红灯变绿：`/conflicts` 不读那棵树、也不改它，
而**那些断言本来就是抓"多拉了一次内容"的**，把它算进去反而会让一条真实的多余内容请求被
一个合法的冲突查询掩盖过去。

### 这一件的性质：补投递，还是加能力

**补投递。** "谁的值被覆盖了"在合并那一刻**已经算出来了**（`merge_tree` 的 `kept` / `lost`
就是它）。缺的只有"该寄给谁"。

★ 但最初那句"kept/lost 在合并那一刻是已知的"只对了一半：已知的是**丢了什么**，不知道的是
**该寄给谁**——`merge_tree` 看不到 owner。所以这一件补的是两样东西：一条投递通道（新表 +
读端点），以及**一个本来就该记着、却没记的归属**（`last_owner`）。后者是这轮唯一真正新增
的状态，性质是"补记一个当时没记的事实"，不是"新算一个结论"。

### 收口：那两句话能合成一句吗

**叙述上能，判据上不能。**

> 每一处没能两全的改动，都在同一次合并里被记下来，并且寄给了那个失去它的人。

但这两半不能被合成一条断言，因为失效模式不同、各自可否证：

- **记账失效** = 恒等式不成立（`changed ≠ applied + dropped`），一次合并的计数就能否证；
- **投递失效** = 记录在、但 `lost_by` 错/空/没人读。**恒等式对这条完全不敏感**——补之前
  它就是绿的。

合并成一条的后果很具体：投递坏掉时没有任何一条会红。所以 §3.1.9 的写法是主句合成一句、
断言仍留两条。
