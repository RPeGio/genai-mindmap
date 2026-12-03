"""合并语义（协作五环的第 ③ 环）的契约：**一次自动合并要能自证它做了什么**。

## 为什么单独一个文件

`contracts/mindmap.py` 是内容契约（`Node` / `DiagramContent`，1400 行），
`contracts/mindmaps.py` 是权限契约（成员三档）。这一份是**合并契约**，读者是
"两个人同时改之后，谁的那一处没保住"——它既不是内容也不是权限。三份文件混在
一起的直接后果是同时在改这三件事的人在同一个文件上撞车。

## 判据（`docs/SCOPE.md` §3.1.2，一个字没改）

    两名客户端同时改同一张图 → 合并后两处改动都在、版本单调、无静默丢失。

第三条是**无静默丢失**，不是零丢失。这一环选的语义是 d 档（op 级合并：结构按 id、
字段按 LWW + 记冲突），它天然做不到"同一字段两人各改一次、两处都在"——那需要一
个字符粒度的文本 CRDT，而 `content` 是**结构化树**不是文本。所以 d 档把那一档变成
一条**必须被说出来的事实**：谁的值活了、谁的值没了、没了的是谁写的。

`MergeConflict` 就是那个"说出来"的出口。没有它，d 档与 c 档（纯 LWW，静默覆盖）
在用户眼里一模一样——而 c 档不满足判据（`docs/SCOPE.md` 里那条"c 不满足"不是我
的推测，是这一环开始时写下的判决）。

## 三个数字，互相校验

`applied + dropped == 我方改动条数`。对不上就说明有一条改动既没落地、也没被记成
冲突——那正是"静默丢失"，这一环最不能出的错。这条恒等式写在用例里
（`tests/test_merge_semantics.py`），不靠文档记。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.contracts.mindmap import MapRecord

#: 冲突的种类。**每一种的下一步不同**，所以不合并成一个 `conflict`：
#:
#:   - `field`    ：同一节点的同一字段两边都改了。活的是后写者（本次请求），
#:                  丢的那一处在 `lost` 里。这是 d 档唯一"做不到两处都在"的一档。
#:   - `structure`：新增的节点 id 在服务端树上**已经存在**（对方先用了同一个 id）。
#:                  不覆盖——同一棵树上两个节点共用一个 id 是坏数据。
#:   - `order`    ：同一个父的孩子顺序两边都动过。保守保服务端那一份顺序
#:                  （重排比字段改动更容易"看起来对、实际全错"）。
#:   - `move`     ：两边把同一个节点搬去了不同的父，或者搬去的新父已经被对方删掉。
#:   - `removed`  ：我删掉了一个**对方刚改过**的节点。删除是意图，仍然删；
#:                  这条记录说清"被删掉的那一处对方改了什么"。
#:   - `orphan`   ：我的改动挂在一个**对方已经删掉**的父下面（或反过来：
#:                  我删的子树里含着对方刚新增的节点）。这一档在树上是不可解的，
#:                  只能丢 —— 但必须留下"丢了哪几个"。
#:   - `edge` / `relation`：附加边与跨节点关系的 id 撞车或端点已消失。
#:   - `top`      ：顶层字段（`title` / `theme` / `layout` / `source_usage`）两边都改。
ConflictKind = Literal["field", "structure", "order", "move", "removed", "orphan",
                       "edge", "relation", "top"]

#: 单条冲突记录里 `kept` / `lost` 摘要的字数上限。与 `EditEventIn.before` 同口径：
#: 这是一句话，不是第二个 `content`。一份 2000 字的正文进冲突记录，它就成了第三个
#: 内容副本，而"两边写的开头明显不同"这件事 200 字就够判。
MAX_CONFLICT_SUMMARY_CHARS = 200

#: 一次合并最多回报多少条冲突。上限存在是因为一棵 1000 节点的树两边全改会产出几千条
#: 记录，而界面上没人读得完——但**截断本身必须说出来**（`MergeReport.truncated`），
#: 否则"只报了 200 条"会被读成"只有 200 处冲突"。
MAX_CONFLICTS_REPORTED = 200

#: 一次 `GET /conflicts` 最多带回多少条**与我有关**的记录。
#:
#: 比 `MAX_CONFLICTS_REPORTED` 小一个量级，因为读者只有一个：一次合并里"跟某一个人
#: 有关"的条数通常是个位数，而界面上那一行（`status`）连三条都放不下。这个上限不是
#: 为了界面——它是**响应的边界**：没有它，一棵两边全改的千节点树会让一次打开图带回
#: 几千条。截掉的条数走 `MergeConflictFeed.truncated` 说出来。
MAX_NOTICES_REPORTED = 50


class MergeConflict(BaseModel):
    """一处**没能两全**的改动。三样东西缺一不可：哪儿、活了谁的、没了谁的。"""

    model_config = ConfigDict(extra="forbid")

    kind: ConflictKind
    #: 出事的节点 id。`edge` / `relation` 那一档填的是边或关系自己的 id（它们与节点
    #: 是两套命名空间，`ops.AddEdgeOp` 的注释写着这条）。顶层字段是 `None`。
    node_id: str | None = None
    #: 出事的字段名（`label` / `detail` / `pos` / `children` / `theme.preset` …）。
    #: 结构类冲突是 `None`：它出在"这个节点在不在"上，不在某个字段上。
    field: str | None = None
    #: **活下来的那一处**（摘要，≤200 字）。
    kept: str | None = Field(default=None, max_length=MAX_CONFLICT_SUMMARY_CHARS)
    #: **没保住的那一处**（摘要，≤200 字）。这一栏是这一整个契约的存在理由：
    #: 没有它，一次自动合并与一次静默覆盖在用户眼里没有任何区别。
    lost: str | None = Field(default=None, max_length=MAX_CONFLICT_SUMMARY_CHARS)
    #: 一句话说清发生了什么，界面可直接显示（不用它自己拼文案——拼出来的两句会漂）。
    detail: str


class MergeReport(BaseModel):
    """一次自动合并的读数。挂在保存回执上（`SaveReceipt.merge`），只在**真的合并过**
    的那一次出现；版本没冲突的普通保存没有它。

    ## 为什么要回给前端，而不是只写日志

    合并是**服务端的判断**，用户手上那份内容与合并结果可能不同（他改的是自己看到的
    旧树）。不回传的话，界面上就是"保存成功了，但画布上的东西和服务端的不一样"——
    而那正是这一环要消灭的那种"两个人各改各的"。
    """

    model_config = ConfigDict(extra="forbid")

    #: 我方这次保存**所依据的版本**（请求体里的 `version`）。
    base_version: int
    #: 合并发生时服务端在哪个版本上（= 另一个人保存之后停在的那一版）。
    server_version: int
    #: 合并结果落在哪一版（`server_version + 1`）。前端据此刷新本地 `version`。
    result_version: int
    #: 我方的改动一共几条、其中几条落地、几条没落地。
    #:
    #: 三者满足 `applied + dropped == changed`，而 `changed` 是服务端在现场数出来的
    #: （它手上有 base 与我的树，不需要我报数）。这条恒等式让"静默丢失"变成一个
    #: 可以被断言否证的东西：丢了一条而既没进 `applied` 也没进 `dropped`，用例就红。
    changed: int = 0
    applied: int = 0
    dropped: int = 0
    #: 每一处没能两全的改动。**空列表是好事**：说明两人的改动完全不重叠。
    conflicts: list[MergeConflict] = Field(default_factory=list)
    #: 冲突条数超过 `MAX_CONFLICTS_REPORTED` 时被截掉了多少条。只影响**回报**，
    #: 那几处改动本身按同一条规则处理过（该保的保、该丢的丢）。
    truncated: int = 0
    #: 一句人话，界面直接显示。服务端算，因为"几处冲突"这句话只有它说得出准确数。
    note: str


class SaveReceipt(MapRecord):
    """`PUT /mindmaps/{id}` 的响应：一条落库的导图 + **这一次是不是合并出来的**。

    `merge` 缺省 `None`，所以"没有冲突的普通保存"这条响应与加这一环之前**逐字段
    相同**（前端老版本读到 `merge: null` 不会误判成冲突）。而 `GET /mindmaps/{id}`
    仍然返回 `MapRecord`——读一次图不该带一份"上次保存怎么合的"。

    为什么不是"新建一个 `POST /mindmaps/{id}/merge` 端点"：客户端**不知道自己
    赶不赶得上**，它只有一个 `version` 与一棵树。判定在服务端，所以在原来的保存
    路径上分叉，而不是让前端先猜一次该调哪个端点——它猜错的形态是"该合并的时候
    走了覆盖，把对方改动抹了"。
    """

    merge: MergeReport | None = None


#: 一条冲突记录**对这个读它的人**意味着什么。
#:
#:   - `lost`：**你的一处改动被覆盖了**。这是这一整套契约存在的理由——补上之前，
#:            这个人永远收不到任何东西（他的保存回执是 `200 + merge: null`，因为
#:            他保存时版本还对得上，触发合并的是别人）。
#:   - `kept`：**你的一处改动覆盖了别人**。他在自己的保存回执里已经见过一次
#:            （`MergeReport.conflicts`），这里再给一遍的理由不是提醒，而是**让他
#:            知道该跟谁说一句**：d 档语义下"我赢了"是一个真实发生的、对方会察觉
#:            的事实，而"我覆盖了谁"只有服务端知道。
ConflictRole = Literal["lost", "kept"]


class MergeConflictNotice(MergeConflict):
    """一条**寄给具体某个人**的冲突记录。

    与 `MergeConflict` 的差别只有一件事：那一条说的是"这次合并里哪儿没能两全"，
    不知道读者是谁；这一条说的是"**这件事跟你有关系，以及是什么关系**"。

    ## 为什么继承而不是复制一份

    字段（`kind` / `node_id` / `field` / `kept` / `lost` / `detail`）逐字相同，抄一遍
    等于两处维护同一件事：`merge.py` 里加一个冲突种类时，总有一份会被忘掉。继承
    之后"界面上怎么念一条冲突"那段文案（`MergeNotice.vue` 的 `CONFLICT_LABELS`）
    对两种形态同时成立。
    """

    #: 这条记录对这个读者意味着什么。见 `ConflictRole`。
    role: ConflictRole
    #: 这次合并**产出的版本**（= `MergeReport.result_version`）。客户端拿它当
    #: `since` 的游标：已经看过的那一版不必再说一遍。
    version: int
    #: 落库时刻（`nowstamp()` 的字符串，与 `mindmap_versions.saved_at` 同口径）。
    at: str
    #: 活下来那一处的作者、以及没了那一处的作者（owner 串，`user:<id>` / `guest:<...>`）。
    #: **`role` 说的就是"我是这两个里的哪一个"**，两栏都给出来是为了让界面能写出
    #: "被谁覆盖"，而不只是"被覆盖了"。
    kept_by: str
    lost_by: str


class MergeConflictFeed(BaseModel):
    """`GET /mindmaps/{id}/conflicts` 的响应：**窗口内、与我有关**的那些冲突。

    ## 为什么它是"拉"的，不是"推"的

    帧里只推版本号（`contracts/live.py` 的模块 docstring 判过这条），而且本项目
    **没有 presence**——没有在场状态时，"实时通知"会变成常噪声：谁在这张图上待过
    就收到一堆"有人改了这个"。所以形态是"打开图 / 收到 `saved` 帧时拉一次"，说话
    落在既有的 `status` 一行，不弹窗（`docs/SCOPE.md` §3.1.9 第四点）。

    ## `since` 的语义

    `version > since` 的那些。它不是一个服务端的"已读"标记——那需要每人每图一行
    状态与一套清理规则，而它要解决的只是"同一件事说两遍"。客户端在本次会话里记住
    自己已经知道到哪一版，刷新页面就从 0 重来（**重说一遍是可接受的**：它不是假的，
    而且落在状态行上不挡任何操作）。
    """

    map_id: str
    #: 这次请求带上的游标（原样回显，缺省 0）。
    since: int
    #: 这张图**当前**的版本。客户端可以顺手用它判断自己落后多少。
    version: int
    #: 保留窗口（`repository.KEEP_VERSIONS`）。**说出来**是因为"窗口外的东西查不到"
    #: 与"窗口内没有"在界面上是同一句话，而它们的含义完全不同。
    window: int
    notices: list[MergeConflictNotice]
    #: 超过 `MAX_NOTICES_REPORTED` 被截掉的条数。与 `MergeReport.truncated` 同一条
    #: 取向：截断本身必须说出来，否则"只报了 50 条"会被读成"只有 50 条"。
    truncated: int = 0


__all__ = [
    "ConflictKind",
    "ConflictRole",
    "MAX_CONFLICTS_REPORTED",
    "MAX_CONFLICT_SUMMARY_CHARS",
    "MAX_NOTICES_REPORTED",
    "MergeConflict",
    "MergeConflictFeed",
    "MergeConflictNotice",
    "MergeReport",
    "SaveReceipt",
]
