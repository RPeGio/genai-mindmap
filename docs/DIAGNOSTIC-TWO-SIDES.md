# 两套判据：生成时能发现、事后检查看不见 —— 该搬哪些，分界线在哪

位置：`backend/app/optimization/`（事后检查）、`backend/app/agent/tools.py`（生成收尾）。
这一份回答一个问题，不是为了记时间线：

> **"生成时"与"事后"两套判据，用户最终该在哪一处看到问题？**

起因是 `CROSS_BRANCH_DUPLICATE`（跨支逐字同名）：它只在生成链路里报，而用户点
「检查与建议」（`/optimization/suggest` → `check()`）时**一条都看不见**。同一张图，
同一个缺陷，两种时刻两种答案——而那个按钮是用户唯一能主动点的自查入口。

后续两轮各搬了一条：`CROSS_BRANCH_DUPLICATE`、`LABEL_OVERLONG_IN_DELIVERY`。搬完之后
这张表是什么状态、还剩多少没判，见 §五（全量普查）与 §六（结案状态）。

---

## 一、先纠正一个看起来对、其实会判错的二分

"事后那套是用户的（他能主动点），生成时那套是开发者的（只在日志与 data 里）"
——**前半句对，后半句不成立**。

生成收尾产出的诊断**不是日志**：它随 SSE 回传，进 `data["diagnostics"]`，
`AgentPanel` 会渲染给用户看。用户刚生成完的那一刻，看到的正是"生成时那套"。所以
按"谁看得到"分，两边都是给用户看的，这条线拉不开。

真正的差别只有一件事：**判据的输入还在不在。**

    输入是那棵树（+ 用户能提供的 sources）      → 任何时刻都在，两个时刻都该判
    输入是生成过程的状态（重试了几次、大纲
    拿不拿得到、模型自己说了什么）               → 只在那一刻存在，事后搬就是猜

`CROSS_BRANCH_DUPLICATE` 属于第一类，却只在生成侧跑——这是**归属错**，不是取舍。
那一轮修的就是它。

于是分界线是三条闸，而不是一句"该搬的都搬"：

### 闸 1：确定性（纯函数）

`check()` 必须是纯函数，同一个输入永远同样的诊断与顺序。理由写在
`optimization/service.py` 的模块 docstring 里，而且它是**被调用方式决定的**：
生成收尾调它、`/check` 调它、`/repair` 修完还要重跑一次。接上概率模型，同一个接口
两次调用就给出不同诊断，"还剩几条建议"也不再可复现。

→ **要模型才能判的，一律留在生成侧。** 这不是省事，是 `check()` 的性质。

### 闸 2：产物可判

判据的输入必须能从那棵树（加上调用方给的 `sources`）里读出来。读不出来的，硬搬到
`/check` 会变成猜：一条"猜出来的诊断"比没有诊断更糟，它占着同一个面板。

### 闸 3：看得见才算

搬过来的判据得说**用户从画布上看不出来**的事。一眼可见的东西（"这棵树只有两条
一级分支"）搬过来只是给面板加噪音——而面板的注意力是有限资源，`SINGLE_CHILD` 这种
结构常态已经被降成 `info` 就是为了不占那个位置。

### 闸 0（前置，不属于判据而是面）：这个接口收不收这种图

`/optimization/check` 与 `/suggest` **只收树型**（`optimization/router.py::_tree_content`，
非 `MindMapContent` 一律 422）。鱼骨的六根骨是并列类别、流程的阶段是独立命名空间，
"单子节点""分支深度对比"那些判据搬过去是噪声不是错误——所以那不是"泛化一下"，
是"这里不适用"。**鱼骨与流程的形态判据因此连进闸的资格都没有**（见 §五的第四类）。

---

## 二、逐个查：现在的生成侧判据都有谁、事后有没有对应

只列**生成链路产出**的诊断码里，判据落在产物上的那些。`check()` 已有的条码判据
（`SINGLE_CHILD` / `DEPTH_LIMIT` / `DUPLICATE_LABEL` / `NEAR_DUPLICATE_LABEL` /
`SHALLOW_BRANCH` / `HEADING_ONLY_BRANCH` / `MISSING_DETAIL`）两边都有，不在表里。

**判定只写在这张表里，而且一个码只有一份**——`--require-documented` 会查（见 §五
末尾的"门禁"）。这不是格式洁癖：有一轮有两条判定被插进 §4.2 那张"数 / 值 /
管什么"常量表、另有两对是这个表和并行会话各写了一份，而那三次闸都是绿的。

| 判据 | 生成时能发现 | 事后（`/check`、`/suggest`）能发现 | 判定 |
|---|---|---|---|
| `CROSS_BRANCH_DUPLICATE`（跨支逐字同名） | 有（整树判在修复**之前**、分片判在修复之后） | **已搬进 `check()`**（上一轮） | **已搬**。输入就是那棵树，三条闸全过 |
| `LABEL_OVERLONG_IN_DELIVERY`（交付的树上有标题会被截成半句） | 有（修完之后再量一遍） | **已搬进 `check()`**（本轮） | **已搬**。判据在 `optimization/label_length.py`，两侧同一个函数对象（`is` 断言）；只测量、不给建议，理由见下 |
| `CROSS_BRANCH_UNLINKED`（跨支同核未指认） | 有（`check()` 里，两条生成路都走它） | 有 | 已在，不需要动 |
| `CROSS_REFERENCE_AT_LIMIT`（收下的关系数正好等于**这一次**的上限） | 有（`_generate` 收完 `relations` 之后） | 无 | **搬不动**。闸 2 不过：它读的是这一次生成的上限（走哪条路决定是 8 还是 30），而树上没有这个上下文——一张 8 条关系的图既可能是"顶到三段式上限"，也可能是"两段式随手写了 8 条"。事后拿不到这个数，判它就是猜。它与 `CROSS_REFERENCE_DROPPED` 是两条码：后者说"代码截掉了"，这条说"模型自己停在那个数上、一条没丢" |
| `SOURCE_QUOTE_*` / `SOURCE_QUOTE_AMBIGUOUS` / `UNVERIFIED_SOURCE_REF` / `UNSOURCED_NODE` / `EVIDENCE_UNUSED` 一族 | 有（收尾的 `verify_source_refs`） | **有**：`/suggest` 带 `sources` 就跑第三层，前端「检查与建议」按钮传的是 `sources.readySources` | 已在。**前提是用户给了材料**——没给就静默不判，这是对的 |
| `SELF_CHECK_ISSUES` 四类（跨支重复 / 语义重复 / 内容跑题 / 层级异常） | 有（`MINDMAP_SELF_CHECK`，默认关，+1 次模型调用） | 无 | **不该搬**。闸 1：它是模型判的。另一个理由见 `docs/GENERATE-REPAIR-SELFCHECK.md`——`SuggestionKind` 是**动作**名词，这份清单是**判断** |
| `BRANCHES_BELOW_MIN`（一级分支少于下限） | 有（骨架那一步，重问一次之后仍不足时报） | 无 | **可搬但不值**。闸 2 过，闸 3 **不过**：用户一眼数得出几条分支。而它真正说的话是"模型**两次**都只给了 2 条"——过程事实 |
| `TREE_OVER_READABILITY`（节点数超可读性参考值） | 有（info） | 无 | **不搬**，半接缝。节点数与分支数产物可判，但要报它得知道 `initial_nodes`（这次的口味配额，不在树上）；而"这棵树很大"用户一眼可见（闸 3） |
| `GRAPH_OUTLINE_UNAVAILABLE`（图谱大纲拿不到） | 有（四种原因各一条，`code` 只有一个） | 无 | **搬不动**。闸 2 不过：说的是**输入状态**，产物上没有任何痕迹 |
| `STRUCTURE_AUTO_REPAIRED`（收尾修了几处） | 有（info，带每条的处数） | 无 | 不搬：**过程读数**，事后那棵树已经没有那个状态了 |
| `STRUCTURE_FEW_BRANCHES_AFTER_REPAIR` | 有（修复把分支并到少于下限） | 可判但无对应 | 可搬但不值，闸 3 与 `BRANCHES_BELOW_MIN` 同一条理由。**这一条值得单列**：它说的是"修复自己造出的问题"，而 `/repair` 的 `skipped` 已经报了它没修的 |
| `LABEL_CLIPPED_TO_GENERATED` | 有（模型写了超过 16 字的标题，已截短） | 无 | 不搬：截断**已经发生了**，事后那棵树上没有长标题可判 |
| `UNKNOWN_SOURCE_REF` | 有（ref 指向不在本次输入里的 source，**已随判定移除**） | 无（事后由 `SOURCE_TEXT_UNAVAILABLE` 兜住） | 不搬：那条 ref 已被删掉，产物上没有痕迹；事后拿 `sources` 核，同一个现象换个码说出来 |
| `SOURCE_REF_NLI` / `SOURCE_REF_CONTRADICTED`（语义判定） | 有（`annotate_nli`，默认开） | 无 | 不该搬：闸 1 不过（onnx 推理，几十毫秒/条 × 上限 100 条 = 最多 4.4 秒）。`/suggest` 是个按钮，不是批处理 |
| `IMAGE_ATTACHED`（这棵树上有几个节点配了材料里的图） | 有（info，`_count_images` 数 `node.image` 非空） | **能**：`Node.image` 就在树上，`_count_images(root)` 是只看 root 的纯函数 | **搬得动，本轮没搬**。闸 1 过、闸 2 过（输入就是那棵树），卡的是闸 3 与定位：它是一条 info 读数，而 `/check` 现在报的是**问题**，不是"这棵树的数据面长什么样"。**而事后那条比生成侧那条更准**：生成侧读的是"挂图那一刻"的状态，生成之后的编辑会让两者分叉（用户删掉一个带图的节点，生成侧那条不会变） |
| `IMAGE_DROPPED`（几处配图被丢弃：非对象 / 无 `ref` / 无 `alt` / `ref` 不是本次的图片） | 有（warn，**聚合**成一条：一次 80 节点的生成里模型可能写坏十几条，逐条报会淹掉别的诊断） | **不能** | **搬不动**。闸 2 不过：`_clean_image` 的四种拒绝理由一律 `node.pop("image", None)`，**树上不留任何痕迹**——事后无法区分"这个节点本来就不该配图"与"模型想配但被剔了"。与 `UNKNOWN_SOURCE_REF` 同构（那条也是"随判定移除"）。★ 容易看错的一族：`alt` 缺失**看起来**可判（树上 `image` 在、`alt` 空），但 alt 空时那个 `image` 整个被摘掉，所以树上根本不会出现"有 ref 无 alt"的节点。★ 而这一条**必须**留在生成侧：静默丢一张图，用户看到的是一张"该配图却没配"的导图，而原因（模型写了个不在本次清单里的 id）没有任何地方会显现 |

**§二这张表是"逐行判定过"的那一批：16 行、覆盖 21 个码**（引用类与 NLI 按族合并，
两条配图码各算一行）。
其中 **2 行已搬**（前一轮跨支、本轮超长标题）、**2 行本来就两侧都有**（`CROSS_BRANCH_UNLINKED`、
引用那一族），其余 **12 行不搬**，每行都写着卡在哪条闸上——其中 4 行属于"**搬得动但不值
/ 不该搬**"（`BRANCHES_BELOW_MIN`、`TREE_OVER_READABILITY`、
`STRUCTURE_FEW_BRANCHES_AFTER_REPAIR`、`IMAGE_ATTACHED`），它们的触发条件是**语义变了**
而不是"有空"：`/check` 要开始回答"这棵树的数据面长什么样"（而不只是"有什么问题"）时，
`IMAGE_ATTACHED` 才该搬过去。

★ 这 16 行**不是**"生成侧诊断码"的全量——全量见 §五（现跑
`python scripts/check_diagnostic_sides.py --require-documented`，末行那个数才是当前的）。
两处的差额是"过程读数"与"接口面不覆盖"两类，按类整批判，不按条判。

---

## 三、分界线长什么样

一句话：

> **判据搬进 `/check`，当且仅当它的输入还在（那棵树 / 调用方给的 sources）、它是纯
> 函数、而且它说的是用户从画布上看不出来的事。三条缺一，它就留在生成侧——不是"以后
> 再搬"，是"搬过去会变成猜或者变成噪音"。**

三条闸各自挡掉的是**不同**的失效，所以不能合并成一条：

- 只留闸 1 → `BRANCHES_BELOW_MIN` 会被搬进来，面板多一条用户数一眼就知道的话。
- 只留闸 2 → `SELF_CHECK_ISSUES` 会被搬进来，`check()` 从此不确定。
- 只留闸 3 → `GRAPH_OUTLINE_UNAVAILABLE` 会被搬进来，判据开始猜输入。

而"用户在哪一处看到问题"是这三条闸的**结果**，不是一条独立的判据：产物可判 + 纯函数
的判据，用户在两处都看得到（而且必须是同一条实现，见 §四）；剩下的只在生成完的那
一刻看得到，那就够了——那一刻他本来就在看这张图。

---

## 四、两轮搬完之后，各自落了什么

### 4.1 跨支重复（上一轮）

`CROSS_BRANCH_DUPLICATE` 的判据原先只活在 `agent/tools.py::_cross_branch_duplicates`。
现在它在 `backend/app/optimization/cross_branch.py`，`agent/tools.py` 那一侧是
**同一个函数对象的 import 别名**：

    from app.optimization.cross_branch import cross_branch_duplicates as _cross_branch_duplicates

`is` 断言钉在 `test_cross_branch_judgement_has_exactly_one_implementation`。

三条随之而来的边界（都在 `cross_branch.py` 的模块 docstring 里一次写完）：
**同父不算**、**同一条祖先链不算**、**逐字档让给 `CROSS_BRANCH_DUPLICATE`**、
**剥空退回原文**；另有一条此前没人说过的缝：两条码的"逐字"是两个宽度（一个只折
空白、一个连标点一起抹平），中间那一档——只差标点或全半角的两处——**谁都报**。
那是选出来的静默。

**第二个出口**：`NOT_SUGGESTED` 与 `repair.MANUAL_ONLY` 各加一条。

### 4.2 标题超长（本轮）

判据原先在 `repair.py`，两侧都要用它，而 `repair.py` 依赖 `service.check`——反过来
import 就是循环。所以它单独一处：

    backend/app/optimization/label_length.py    READABLE_LABEL_CHARS + overlong_labels()

`service.py` 与 `repair.py` 都 import **同一个对象**，`repair.overlong_labels` 仍是
import 别名（公开面不变，`scripts/_structure_audit.py` 照旧从那里取数）。
`test_the_overlong_judgement_has_exactly_one_implementation` 用 `is` 钉住。

**生成侧不再自己量一遍**：`tools.py` 收尾那句 `check(content)` 会把它带出来。两处都
量会在同一次生成的诊断列表里出现两条一模一样的码——而 `test_a_delivered_long_label_
is_reported_after_the_repair` 的 `len(reported) == 1` 现在钉的是"没有两份产生处"。

三个数各管一段，搬的时候最容易拿错：

| 数 | 值 | 管什么 | 这条码用不用 |
|---|---|---|---|
| `MAX_NODE_LABEL_CHARS` | 200 | 契约上限（`Field` 硬拒，旧图必须能读） | 不用 |
| `GENERATED_LABEL_MAX_CHARS` | 16 | 生成侧**硬切**：模型写超了就截，截的那一刻报 `LABEL_CLIPPED_TO_GENERATED` | 不用。16 < 24，所以正常生成的标题在画布上**不会被截**；"切点落在半个词上"是那一刻的事，事后树上只剩切短的标题，判不到 |
| `READABLE_LABEL_CHARS` = 前端 `TRUNCATE_CHARS` | 24 | 画布 `line-clamp-2` 的截断口径 | **用它**。超 24 就是"用户看到半句标题" |

**只进诊断，不给建议**（`NOT_SUGGESTED` 与 `repair.MANUAL_ONLY` 各一条理由）：
事后分不出树上那个 `A / B` 是压链拼的还是用户手写的斜杠标题（`LABEL_JOINER` 就是
中文标题里常用的那个斜杠，产物上没有标记），两个修法（把后半句挪进 detail / 拆回
两层）都要改写用户自己的内容。所以它只负责说清"这几个标题会被截成半句，缩一下、
或者把后半句挪进说明"；而压链那一侧的正确修法早就在拼接**之前**做了（`_absorb`
第三档：拼不下先把外层标题降级进 detail）。

**实测**（`check()` 直接跑 `backend/data` 下 72 棵真树）：17 棵报出、23 个节点，
**全部是 ` / ` 拼接形状**；当前 `acc_trees` 一棵都没有——拼接口径改了之后，这条码是
**回归闸**而不是现存缺陷。

---

## 五、全量普查：只在 `check()` 之外产生的那些码（可复算）

§二那张表只覆盖"判据落在产物上"的那批。**全量**用脚本查，不靠记忆：

    cd backend && python scripts/check_diagnostic_sides.py

它给两份互相独立的证据：

1. **静态**：`app/**/*.py` 里所有 `Diagnostic(...)` 构造中 `code` 那个位置上的字面量
   （关键字与位置参数都认，`code` 是第几参从类定义读），按文件分区——
   `optimization/{service,cross_branch,source_refs}.py` 是 `check()` 这一侧，其余是别的
   路径。判不出来的位置（属性访问、`**kwargs`）在 `DYNAMIC_SITES` 里登记理由，否则闸红。
2. **运行期**：`backend/data/acc_trees*` 下所有真树跑一遍 `check()`，收实际产出的码。

**读数不写在这里。** 静态几个码、几个在两侧、几个只在 `check()` 之外、运行期在几棵真树
上产出几个——全都是上面那条命令的**现值**。这张文档只写"怎么读"，不存数字：存过的那些
（曾有"90 → 3 / 12 / 75""72 条""72 棵真树"）每一轮都要人来改，改漏一次就变成一句
看起来精确的假话。

> 读法：`只在 check() 之外产生` 那一节的条数 = **该判定的工作量**；`两侧都产生` 里
> 出现一个新码 = 有人把判据搬进 `check()` 了；`运行期未测量` = 这台机器没有 `data/`
> （干净 checkout 就是这样），此时结论只依赖静态那一半。

### 5.1 这一轮之前，那个"全量"漏了 12 个码

旧的静态判据是 `re.compile(r'code\s*=\s*"([A-Z][A-Z0-9_]*)"')`——**只认关键字写法**。
而同一个语义在源码里有五种写法，四种它认不出：

| 写法 | 在哪 | 旧判据 |
|---|---|---|
| `Diagnostic(code="X", …)` | 大多数 | 认 |
| `_Verdict("X", "…", drop=True)` | `app/optimization/source_refs.py` 10 处 | **静默漏** |
| `Diagnostic(level, "X", …)`（第 2 个位置参） | `app/mindmaps/edges.py` 3 处 | **静默漏** |
| `Diagnostic("A" if cond else "B")` | `app/agent/tools.py` 1 处 | **静默漏** |
| `level, code = …, "X"` + `Diagnostic(code=code)` | `app/agent/tools.py::_graph_ingest_skip_diagnostic` | **静默漏** |

合起来 12 个码从来没进过名单：`SOURCE_QUOTE_MISMATCH` / `SOURCE_QUOTE_AMBIGUOUS` /
`SOURCE_QUOTE_OFFSET_FIXED` / `UNVERIFIED_SOURCE_REF` / `SOURCE_TEXT_UNAVAILABLE` /
`SOURCE_RANGE_OUT_OF_BOUNDS` / `EMPTY_SOURCE_EXCERPT` / `INVALID_SOURCE_PAGE` /
`EDGE_LIMIT` / `EDGE_DANGLING` / `EDGE_CYCLE_TOO_LONG` / `GRAPH_INGEST_SKIPPED`
（外加 `GRAPH_INGEST_UNAVAILABLE` 与 `CROSS_REFERENCE_DROPPED` 的第二个产地）。

**这不是"漏了一个 `=`"，是拿"怎么写"代理"存在"**：判据在看源码的**字面形状**，而它想
回答的是**语义上的存在**。同一族判据在这个仓库里还有好几处，清单在
`docs/SCRIPT-HYGIENE.md`（每条都附"哪种写法会漏"）。

口径修正带来两个必须说清的位移：`other_only` **多了 6 条**（`EDGE_*` 三条、
`GRAPH_INGEST_SKIPPED` / `GRAPH_INGEST_UNAVAILABLE`、`CROSS_REFERENCE_DROPPED` 的第二个
产地不增条数），`DUPLICATE_LABEL` 从"两侧都产生"移进"只在 check 侧"——`repair.py` 里
`RepairSkip(code="DUPLICATE_LABEL")` 是**搬运**那个码名（`code=diagnostic.code`），不是
它的产地，把它算成产地是同一个病的反面（假阳性）。

### 5.2 那批码落在四类里

只有前两类需要判定，后两类不需要：

| 类 | 判据的输入是什么 | 判定 |
|---|---|---|
| 过程读数（这次跑成什么样） | 生成过程的局部状态：重试次数、额度、哪一支抛错、模型返回了几条重复 | **不搬**，闸 2 不过——产物上没有痕迹 |
| 半接缝（产物可判、但阈值/参照是过程参数） | `TREE_OVER_READABILITY`：节点数可判，`initial_nodes`（口味配额）不可判 | **不搬**，闸 3：树大一眼可见 |
| **接口面不覆盖**（鱼骨 / 流程） | **判据不纯**：`_fishbone_shape_diagnostics` 读产物 + **环境变量**，`_stamp_flow_roles` 是**变换**，三条损失类读的是 `to_flow` 的返回值 | **搬不动**：`/check` 只收树型（§一 闸 0），产物里没有这个信息。逐条判定见 `docs/CHECK-INTERFACE-GAP.md` |
| 已被自己移除（判完就删掉痕迹） | `UNKNOWN_SOURCE_REF` / `IMAGE_DROPPED` / **`EDGE_DANGLING` / `EDGE_LIMIT` / `EDGE_CYCLE_TOO_LONG`**：那条 ref、那张图、那几条边已经在规范化时丢弃 | 不搬；事后同一现象由别的码说出来（边那三条连"同一现象"都没有——树上根本没有脏边） |

`EDGE_*` 三条是这一轮才进名单的（上一轮它们不在普查里，所以从没被判定过）。它们与
`UNKNOWN_SOURCE_REF` 同构：`normalize_edges` 丢掉脏边、`report_edges` 只报不收——
两条路都不在树型 `check()` 的输入范围里。

**"怎么确认这是全量？"——不能确认，只能复算。** 硬的说法是：全量是脚本给的那份名单
（无需人记）；名单里逐条读过输入来源的是 §二那 16 行，其余按上表整批归类。整批归类的软处
是"码名 + 所在函数 + 输入来源"这三点，不是逐行读——所以本轮抽检了 5 条代表：

    SPARSE_BRANCH      need 是每支要求点数（配额）+ "补调过一次"（过程）→ 判不到
    DUPLICATE_POINT    "模型返回了 N 条重复，已去重"——去重后树上已经没有重复 → 判不到
    SHALLOW_LEVEL      audit.missing 来自层级展开审计（过程）→ 判不到
    FLOW_EDGE_DROPPED  被丢的边已经不在树上（loss.dropped）→ 判不到
    TREE_OVER_READABILITY  节点数可判、阈值不可判 → 半接缝（已列上表）

抽检里唯一推翻"整批一样"的是 `TREE_OVER_READABILITY`：它是**产物可判但闸 3 不过**，
不是过程读数。所以整批归类时留了一句"抽到反例就单列"——它已经单列了。

**门禁**（可选接 CI）：

    python scripts/check_diagnostic_sides.py --require-documented

判据是六条：**第 1 条查"有没有"，2–4 查"在哪、几份、写没写判定"，5–6 查"名单本身全不全"**：

| # | 判据 | 它挡住的形状 |
|---|---|---|
| 1 | 码名在本文档里出现过 | 压根没写判定 |
| 2 | 码名不许出现在**别的表格的第一列**（表按表头认） | 判定被插进"数 / 值 / 管什么"常量表——码名确实"出现过" |
| 3 | 在 §二 判定表的第一列里命中**恰好一次**（通配行算一层） | 并行会话各写一份；§二 表里两对重复行 |
| 4 | 那行第 4 列以一个判定词起头（已搬 / 已在 / 搬不动 / 不该搬 / 不搬 / 可搬但不值 / 搬得动 / 可判但无对应） | 四列齐、位置对，但第 4 列写的是别的事 |
| 5 | `app/` 里每个含 `code` 字段的类都在 `CODE_CARRIERS` / `NOT_CODE_CARRIERS` 里登记过（含理由），且登记过的类还真的存在 | 新出现一个码载体没人判过；或者登记表烂掉了还在绿 |
| 6 | 静态判不出值的**码位置**（属性访问、`**kwargs`、跨函数变量）必须在 `DYNAMIC_SITES` 里登记（文件 + 函数 + 值域从哪来） | 这一轮那 12 个码的漏法：认不出 → 静默跳过 |

第 2、3 条是补上来的：在那之前闸绿过三次**不该绿的**——两条判定进了常量表、
两对在同一张表里重复——而三次都是靠人逐行读出来的。第 5、6 条是第三轮补的：在那一轮
之前，"普查自称全量"这件事本身没有闸，12 个码就是这么消失的（§5.1）。

前 4 条由 `backend/tests/test_diagnostic_gate.py` 钉住，每个形状一条"必须红"的用例；
第 5、6 条各有一条 rejects 用例（`backend/tests/test_rejects_*.py` 那一族，见 §七）。

**判据的边界（诚实地小一点）**：第 2 条只看**第一列**。把码名塞进别的表的第二/
三列它看不出来——实际插入的形态是整行，第一列就是码名。它也不判"判定写得对不对"
（那是人的事），只判"有没有一份、在不在对的地方、那一格是不是判定"。

`--require-documented` 仍然只落静态那一半：没有 `data/` 的机器上与有数据的机器上
结论相同、读数相同。它比"我查过了"多一样东西：可复算。

---

## 六、这张表现在的状态

- **已搬 2 条**：`CROSS_BRANCH_DUPLICATE`、`LABEL_OVERLONG_IN_DELIVERY`。
- **判过、不搬 9 条**（§二那 9 行）。
- **其余按类整批归类**：接口面那批（`FISHBONE_*` / `FLOW_*`，逐条判定见
  `docs/CHECK-INTERFACE-GAP.md`）与"过程读数 / 输入状态 / 已被自己移除"三类，理由在 §五。
  **条数不写在这里**——现值是 `check_diagnostic_sides.py` 输出里"只在 check() 之外产生"
  那一节的长度。
- **没有"可搬、值、但还没搬"的条目了。** 上一轮那句"下一轮最值得的一条"本轮已经
  搬完，而搬完之后它掉进了"已搬"，不是"值得但没做"。

结论：**这张表结案了**——不是"没有可搬的了"，而是"剩下的每一条都有一份写下来的
判定（按条或按类），且判定可复算"。它此后只该在三种情况被打开：

1. 有人**新增**一个诊断码（`--require-documented` 会先红一次，逼一次判定）；
2. 有人**改接口面**（`/check` 开始收鱼骨/流程时，`FISHBONE_*` / `FLOW_*` 要按闸 1–3
   重判一遍——其中 10 条的判据读的是"转换时的损失"与"代码做过的动作"，光放开接口
   救不出来，见 `docs/CHECK-INTERFACE-GAP.md` §三）。
3. 有人**换一种写法写码**（§5.1 那张表就是为此而写：位置参数、三元、局部变量、
   `**kwargs` 各有各的漏法。普查现在认得出前四种，第五种会红并逼登记）。

---

## 七、判据脆性的四档，与"这条闸建成之后还剩多少把握"

§五那 6 条门禁判的是**形状**（判定写在哪、几份、名单全不全）。而整张表里真正的脆性
不在形状上，在**判据说的话还成不成立**。按"靠什么发现它不成立"分档：

| 档 | 一句话 | 最小判据 | 本仓的例子 |
|---|---|---|---|
| **A 形状可查** | 错在"写法/位置"上 | 一条 AST 或表格位置判据 | 判定插进常量表、码名只在关键字写法里（§5.1） |
| **B 反例可证** | 错在"判据不判那件事"上 | 喂进应当相反的输入，断言它以非零退出 | 只查码名（`position_problems` 的第 1 条）、locale 相关的 `is` 断言、405 那条 |
| **C 只能人** | 错在"这个判据该不该存在"上 | 没有机器判据；只有"谁在什么时候做什么" | `TREE_OVER_READABILITY` 的阈值是不是口味 |
| **D 同源等价** | 错在"两套实现分叉"上 | **同一份输入喂给两条独立路径，断言输出一致** | `label_length` 的 `is` 断言（两处必须是同一个函数对象）；`docs/` 里的数与脚本现算的数 |

**D 档是这一轮补上的**：它抓的是"同一件事被写了两遍"。判据不需要预知反例（那是 B），
也不需要形状（那是 A）——只需要**知道这两处应该一致**。`test_cross_branch_judgement_has_
exactly_one_implementation` 与 `test_the_overlong_judgement_has_exactly_one_implementation`
用的是最硬的一种 D：`is`（连对象都不许分叉）。最弱的一种 D 是"同一个输入两个输出相等"，
它比 `is` 宽、比"抄一眼"硬，适合"文档里的数 vs 脚本现算的数"那一类。

四档的边界不是靠"难度"划的，是靠**失效时你可以事先知道什么**：

    A：知道形状该怎么写        → 不用懂语义
    B：知道哪种输入应当被拒    → 要懂语义，且能举出反例
    D：知道这两处该一致        → 不用懂语义，但要求存在"两处"
    C：以上都不知道            → 只剩"让懂的人在看的那一刻判"

## 八、B 档那道闸：每条闸必须配一条"喂进反例必须红"的用例

判据在 `backend/scripts/check_gate_rejects.py`（`--gate` 进 CI），三层都由 AST 现算：

1. **谁是闸**（两条入口，都不看开关叫什么名字）：`scripts/check_*.py` 与
   `scripts/acc3/*.py` 里**存在非零退出路径**的（`return 1`、`return 1 if x else 0`、
   `raise SystemExit(1)`；`return True` 不算——`bool` 是 `int` 的子类）；以及
   `scripts/measure_*.py` 里带 `--gate` / `--require-*` 且 `action="store_true"` 的
   （`measure_library_relevance.py --gate` 是 float 阈值，不是开关，不在名单里）。
2. **谁算了反例**：`tests/` 里名字含 `reject` / `red` / `不通过` / `refuse` 的用例，
   且函数体内同时引用那个脚本、并**断言它的入口以非零退出**
   （`assert main([...]) == 1`、`assert done.returncode != 0`、
   `with pytest.raises(SystemExit)`）。
3. **不接受的形态**：断言内部函数返回了问题列表（`assert check_x(...) == ["problem"]`）。
   它钉住的是"判据看得到问题"，不是"脚本会红"——中间那一步没人验过。**第一版那 4 条
   用例全是这个形态**，所以那道闸红了 12 个码却从没红过。

跑出来的现状（**这九道**，`python scripts/check_gate_rejects.py` 现算）：

| 闸 | 开关 | rejects 用例在哪 |
|---|---|---|
| `check_diagnostic_sides.py` | `--require-documented` | `tests/test_rejects_diagnostic_sides.py`（3 条：漏判的码 / 未登记的载体类 / 判不出的码位置） |
| `check_doc_claims.py` | `--gate` | `tests/test_rejects_doc_claims.py`（反着写的开关默认值 / 探针失败） |
| `check_doc_map.py` | `--gate` | `tests/test_rejects_doc_map.py`（删一行登记 / INDEX 不见了） |
| `check_no_secrets.py` | `--gate` | `tests/test_no_secrets.py`（4 条，本来就有：新命中 / 基线失效 / 缺理由 / evidence 丢了） |
| `check_schema_columns.py` | `--gate` | `tests/test_rejects_schema_columns.py`（4 条：表名不在 DDL / 列名不在表里 / 建表语句解析不出 / 同名表两处建表列集合不一致；另两条正例） |
| `check_comment_symbols.py` | `--gate` | `tests/test_rejects_comment_symbols.py`（4 条：跨载体指错 / 改名残留 / 用例名不存在 / 基线缺 reason；另两条正例——"判不了的不能红"） |
| `check_script_hygiene.py` | `--gate` | `tests/test_rejects_script_hygiene.py`（拿不到干净树 / 未知检查名） |
| `acc3/find_unwired.py` | `--gate` | `tests/test_rejects_find_unwired.py`（新增零引用 / 证据文件没了） |
| `check_gate_rejects.py` | `--gate` | `tests/test_rejects_gate_rejects.py`（它自己的那一条——否则它在违自己的规矩） |

**这条闸自己的脆性（说在明处）**：它判"有没有一条断言它会红的用例"，判不到"那条用例
喂的输入是不是真相反"。闭环只能靠**变异**（把源码改坏，看那条用例是否红）——那个动作
没有机器判据，记在下面 C 档的那一半里。

## 九、自评：这个仓库现在对"判据脆性"有多少把握

先纠一个数：本文档前几轮写的"判过、不搬 9 条"与 §二 那张 16 行的表对不上（"不搬"
实为 11 行，另有 2 行"已搬"、2 行"已在"、1 行"搬得动没搬"）。**别拿"9"当真**——它是
上一轮把某个更小的清单搬进来时的数，没有跟着表长。下面按 §二 那 16 行（覆盖 21 个码）
数，并说明每一档覆盖哪几行。

16 行里：**A 档覆盖 16/16**（位置与唯一性判据是整表的，不按行）；**B 档能证 9 行**；
**D 档只覆盖 2 处**（那两个 `is` 断言）；**C 档只剩 3 行**。

按"几分之几靠机器"给分数（分母是 B 档能证的那 9 行 + C 档那 3 行 = 12 行判定理由）：

    自动（A/B/D 任一档有闸）      7 / 12
    半自动（B 档有闸，但反例本身要人写、且不保证覆盖全部反例）  3 / 12
    只能人（C 档，没有机器判据）  2 / 12

那 2 行只能靠人，具体是**谁在什么时候做什么**（不是"review"）：

1. `TREE_OVER_READABILITY`（节点数超可读性参考值）——**改 `initial_nodes` 默认值或
   加一个新口味的人**，在他改的那一次，跑 `backend/scripts/measure_scale.py --probe`，把
   "这个配额下真树的节点数"记进 §二 `TREE_OVER_READABILITY` 那行的括号里。机器能查
   "这个数变了没有"（A 档），查不出"变了之后这条码还该不该存在"。
2. `CROSS_REFERENCE_AT_LIMIT`（收下的关系数正好等于**这一次**的上限）——**加第三条
   生成路径（或改 relations 上限常量）的人**，在同一 PR 里把"这条路的上限是几"写进
   §二那一行。这条码的判据依赖"这一次走的是哪条路"，而路径清单在代码里、判定在文档里，
   两处没有任何东西会互相提醒（这是 D 档该管、但现在没管的形状）。

**更硬的一问：B 档闸建成之后，把握是多少？** 诚实答案：**它把"闸从不自证"这一类
关掉了，但没有把"判据脆性"关掉**。三条理由：

- 它证明的是"存在一条用例断言这道闸会红"，不是"那道闸的判据对了"。反例可以喂偏
  （喂一个问题列表而不是一个真反例），这条闸看不出来。
- 它覆盖的是 9 道闸，而 §二 里 12 行判定理由**大多不在闸里**——它们在人的判断里。
  把闸修得再好，也不会让"这条码该不该搬"变得可判。
- 剩下的 2 行（上面那两条）是**判据的输入本身在漂**（口味配额、这次走哪条路）。
  机器只能查漂没漂，查不出漂了之后判定还成不成立。

所以对这个仓库的把握，我给：**"判据写在哪、有几份、名单全不全"≈ 90% 机器化；
"判据真在判那件事"≈ 一半有反例、一半靠人；"这条判据该不该存在"≈ 全靠人**。
第三句话没有变好的迹象——它变好的唯一方式是**把判定理由写成可执行的最小判据**
（每行问一句"我凭什么，能被写成什么断言"），那件事这一轮没做。

---

## 附录：只在 `check()` 之外产生的码（按类分组，**不是全量凭证**）

`scripts/check_diagnostic_sides.py --require-documented` 查的是"码名在本文档里出现过"，
所以下面逐个列出（分组只是给人读的归类，不是判定粒度）。**这份名单的条数不写在标题里**：
全量由脚本给，标题写死一个数就是又一处会过期的手写数（上一轮写的是"72 个"，而那一轮
的判据本身就漏了 12 个码——标题比内容还自信）。

**分支 / 要点展开的过程读数**：`BRANCH_DIGEST_INCOMPLETE`、`BRANCH_DIGEST_SKIPPED`、
`BRANCH_FAILED`、`BRANCH_NO_EVIDENCE`、`BRANCH_RETRIEVAL_FAILED`、
`BRANCH_RETRIEVAL_FALLBACK`、`BRANCH_SKIPPED_BUDGET`、`BRANCH_SUPPLEMENTARY_EMPTY`、
`BRANCH_SUPPLEMENTARY_HITS`、`DETAIL_CALL_FAILED`、`DETAIL_ROUND_EMPTY`、
`DETAIL_ROUND_INCOMPLETE`、`DETAIL_SCALE_APPLIED`、`DETAIL_SENTENCES_OPEN`、
`DETAIL_SKIPPED_NO_BUDGET`、`DUPLICATE_POINT`、`EXPAND_FLAG_IGNORED`、`LEVEL_FAILED`、
`LEVEL_SKIPPED_BUDGET`、`NODE_BUDGET_CUT`、`NO_PROGRESS`、`OUTPUT_TRUNCATED_RECOVERED`、
`SHALLOW_LEVEL`、`SPARSE_BRANCH`

**骨架与形态整形**：`FISHBONE_CATEGORIES_INCOMPLETE`、`FISHBONE_CATEGORIES_UNFIXED`、
`FISHBONE_EXTRA_BRANCH`、`FISHBONE_PROBLEM_ECHOES_TITLE`、`FISHBONE_PROBLEM_MISSING`、
`FLOW_BRANCH_UNRESOLVED`、`FLOW_EDGE_DEMOTED`、`FLOW_EDGE_DROPPED`、
`FLOW_ROLE_END_DEFAULTED`、`FLOW_ROLE_END_MOVED_UP`、`FLOW_ROLE_END_OVERRIDES_DATA`、
`FLOW_ROLE_START_DEFAULTED`、`SKELETON_GROUPS_APPLIED`、`SKELETON_SIZE_OFF`、
`TREE_OVER_READABILITY`

**材料 / 检索 / 图谱 / 切片的输入状态**：`EVIDENCE_UNUSED`、`GENERATION_EXTERNAL_DISABLED`、
`GENERATION_FROM_EXTERNAL`、`GENERATION_VERIFIED`、`GENERATION_WITHOUT_EVIDENCE`、
`GENERATION_WITHOUT_EXTERNAL`、`GRAPH_INGEST_DONE`、`GRAPH_INGEST_FAILED`、
`GRAPH_INGEST_SKIPPED`、`GRAPH_INGEST_UNAVAILABLE`、`GRAPH_OUTLINE_UNAVAILABLE`、
`GRAPH_OUTLINE_USED`、`GRAPH_RELATION_DROPPED`、`GRAPH_SKELETON_UNAVAILABLE`、
`INPUT_EXTRACT_UNAVAILABLE`、`LIBRARY_SUPPLEMENT`、`LIBRARY_SUPPLEMENT_SKIPPED`、
`MATERIAL_TOO_SHORT`、`MATERIAL_UNUSED`、`SECTION_SLICE_BRANCH_DROPPED`、
`SECTION_SLICE_CALL_FAILED`、`SECTION_SLICE_NO_BUDGET`、`SECTION_SLICE_PARTIAL_COVERAGE`、
`SECTION_SLICE_REF_DROPPED`、`SECTION_SLICE_UNAVAILABLE`、`SOURCE_NOT_PARSED`、
`SOURCE_REFS_DROPPED`、`VERIFY_SKIPPED_NO_BUDGET`

**已被自己移除（脏东西在规范化时消失，树上不留痕迹）**：`EDGE_DANGLING`、`EDGE_LIMIT`、
`EDGE_CYCLE_TOO_LONG`、`IMAGE_DROPPED`、`UNKNOWN_SOURCE_REF`

**结构 / 自检 / 生成入口**：`BRANCHES_BELOW_MIN`、`LABEL_CLIPPED_TO_GENERATED`、
`SELF_CHECK_ISSUES`、`SELF_CHECK_SKIPPED`、`STRUCTURE_AUTO_REPAIRED`、
`STRUCTURE_FEW_BRANCHES_AFTER_REPAIR`
