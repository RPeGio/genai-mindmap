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


__all__ = [
    "ConflictKind",
    "MAX_CONFLICTS_REPORTED",
    "MAX_CONFLICT_SUMMARY_CHARS",
    "MergeConflict",
    "MergeReport",
    "SaveReceipt",
]
