"""合并语义（协作五环的第 ③ 环）：**把"人肉三选"换成一次确定性的三方合并**。

## 判据（`docs/SCOPE.md` §3.1.2，一个字没改）

    两名客户端同时改同一张图 → 合并后两处改动都在、版本单调、无静默丢失。

## 为什么是"三方"而不是"两棵树取并"

只有 `base` / `mine` / `server` 三棵树凑齐，"这一处是谁改的"才有答案。两棵树（我的
与服务端的）之间的差异**在语义上是二义的**：`b1` 在我的树里叫「A 改的标题」、在服务端
的树里叫「分支一」，既可以读成"我改了标题"，也可以读成"对方改回了原标题"。没有共同
祖先就没有判据，而"猜一个"的后果是把一次真实改动静默抹掉——正好是这一环要消灭的那个
故障。`base` 由服务端保存的版本快照给出（`repository._snapshot`），不靠客户端提供：
**基是服务端的事实**，与 `auth/owner.py` 那条"一张表一个 owner 列"同一个取向。

## 语义：d 档（op 级合并），不引 yjs

四个候选都判过（`docs/SCOPE.md` 第 ③ 环）：

  - **a 真 CRDT（Yjs / Automerge）**：`content` 是**结构化树**，映射成 Y.Map / Y.Array
    这一层本身就是新的一层要维护的东西；而映射的结果还要能反序列化回 pydantic 严格
    校验的三种形状（树 / 鱼骨 / 流程），于是库里会同时存在"Y.Doc 里一份"与"JSON 一份"
    两个真相——本仓最贵的故障一直是这个形状。而它的传输层（awareness / 断线恢复）属于
    第 ⑤ 环，本轮没有 WS，引一半等于引一个用不上的依赖。
  - **b 乐观锁 + 操作日志重放**：这是**输入形态**，不是语义。`op` 批次确实是结构化的
    （`contracts/ops.py`），但"重放对方的 op"本身回答不了"两边改了同一个字段怎么办"
    ——那需要一条规则，而规则就是 d。
  - **c 纯 LWW**：最便宜，但"同一字段两次改只有一个活下来"，**且丢了不吭声**。
    判据里的"无静默丢失"直接否掉它。
  - **d op 级合并**：结构按 id 合、字段按 LWW + 记冲突。新增的不同节点都保留、同一
    节点改不同字段都保留、同一字段改两次才算冲突。**只有这一档同时满足判据与代价。**

所以这个模块的语义是 d，输入形态是 b：服务端把 `base → mine` 的结构化差异算成一组
动作，再逐条重放到 `server` 上。两者不是二选一，是同一件事的两层。

## 落地顺序：删 → 字段 → 新增 → 搬家 → 顺序

顺序不是随意的，每一步都依赖前一步的结果：

  1. **删除**先做：我删掉的节点不该再被我的字段改动"复活"一次。
  2. **字段**随后：此时三方都还在的节点才谈得上"谁的字段值留下"。
  3. **新增**再后：插入位置要用"我原来的前一个兄弟在合并结果里还在不在"来锚定，
     而那个兄弟可能刚被我删掉。
  4. **搬家**（换父）在新增之后：新父可能正是我刚加的那个节点。
  5. **顺序**最后：它读的是每一步之后的最终兄弟集合。

## 三条硬边界

  - **只合并树形状**（`MindMapContent`）。鱼骨（`FishboneContent`）与流程
    （`FlowContent`）的形状是"骨列表 / 阶段列表"，合并规则与树不同（一根骨被删与
    一个阶段被删的语义完全不一样），本轮判据只在树上成立。**不做半套合并**：给出
    "合并成功"的假象却丢掉一整根骨，比留一条 409 让人肉选糟得多。
  - **不合并 `origin`**：那是"这个节点是怎么进来的"（自证），不是我改的字段。
  - **`source_usage` 取并集而不是 LWW**：`_scan_tree` 要求每条 `source_refs` 都指向
    `source_usage` 里的一个 `source_id`，所以按字段值覆盖会让"我新增的节点带着一条
    引用、而来源摘要被对方那一份换掉"变成整树 422。多留一条无用的来源摘要是小代价，
    整张图存不回去不是。`image.ref` 指向的图片来源同理。

## 两个刻意的收敛

合并后的树必须在契约上合法，否则整次保存只能 409（那正是这一环要消灭的东西）。有两处
可以由合并结果自己推出的矛盾，它们收敛而不是报错：

  - `layout == manual` 但树里一个 `pos` 都没有（我删掉了对方刚摆过的那一格）→ 收回 `tree`；
  - `layout != manual` 但树里有 `pos`（我删掉了 base 里唯一被摆过的节点、对方 meanwhile
    又摆了另一格）→ 提到 `manual`。

两条都记一条 `top` 冲突说清"档位被收敛过"。这不是猜用户想要什么，是**同一份数据的两半
必须自洽**，而自洽只有一个解（`_settle_layout` 的 docstring 写了它们各自怎么被触发）。
"""
from __future__ import annotations

import json
import logging
from collections import deque
from typing import Any, Iterable, NamedTuple

from pydantic import BaseModel, ValidationError

from app.contracts.merge import (
    MAX_CONFLICTS_REPORTED,
    MAX_CONFLICT_SUMMARY_CHARS,
    MergeConflict,
    MergeReport,
)
from app.contracts.mindmap import MAX_SOURCE_USAGE, LayoutKind, MindMapContent, Node

logger = logging.getLogger(__name__)


class MergeFailed(Exception):
    """这次合并给不出合法的树。

    调用方（`repository.update_map`）把它翻成 409：**保留人肉三选那条兜底路**，而不是
    把一棵不合法的树写进库。合并失败只有两种来源——形状不是树（见模块 docstring），
    或者合出来的树过不了契约校验（那说明本模块有 bug，记 error 日志）。
    """


#: 参与合并的节点字段。**`origin` 不在里面**（见模块 docstring 最后一条）；`children`
#: 也不在——它由结构那几步处理，当成普通字段覆盖会把对方新增的子节点抹掉。
MERGEABLE_NODE_FIELDS: tuple[str, ...] = (
    "label", "note", "detail", "expandable", "color", "icon", "style", "role",
    "collapsed", "image", "source_refs", "pos",
)

#: 顶层标量字段。`theme` / `branch_digests` / `source_usage` 单独处理（前两个逐键，
#: 最后一个求并集）。
TOP_SCALARS: tuple[str, ...] = ("title", "layout", "diagram_type")

#: 主题逐键合并。四个键彼此独立（换预设不该把方向一起换掉），所以不是整体 LWW。
THEME_KEYS: tuple[str, ...] = ("preset", "accent", "font", "direction")

#: 附加边的可合并字段。端点（`source` / `target`）与 id 是身份，不在字段合并里。
EDGE_FIELDS: tuple[str, ...] = ("label", "kind")


class _Entry(NamedTuple):
    """一趟索引里一个节点的位置。`order` 是 BFS 序号（父一定小于子）。"""

    node: Node
    parent_id: str | None
    order: int


def _index(root: Node) -> dict[str, _Entry]:
    """`id → (节点, 父 id, BFS 序号)`。三棵树各建一份，**只在合并开始时建一次**。

    按 BFS 而不是 DFS：新增节点必须"父先于子"被处理，否则把一个新节点挂到一个也刚
    新增的父节点下面时会找不到父（那时父还没被插进合并结果）。两者都保证这一点，
    选 BFS 是与 `canvas/view-collapse.ts` 的可见顺序同一个口径，读两份代码的人不用在
    两套遍历之间切换。
    """
    found: dict[str, _Entry] = {}
    queue: deque[tuple[Node, str | None]] = deque([(root, None)])
    order = 0
    while queue:
        node, parent_id = queue.popleft()
        found[node.id] = _Entry(node, parent_id, order)
        order += 1
        for child in node.children:
            queue.append((child, node.id))
    return found


def _ids_of(node: Node) -> set[str]:
    """这棵子树（含自身）的全部 id。删除要清边、要判孤儿，两处都要它。"""
    ids: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        ids.add(current.id)
        stack.extend(current.children)
    return ids


def _walk(node: Node) -> Iterable[Node]:
    """前序遍历（含自身）。收敛布局档位时要问"树里还有没有 pos"。"""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(current.children)


def _find(root: Node, node_id: str) -> Node | None:
    """按 id 找节点。与 `agent/ops.py::find_node` 同一个判据——这里再写一份，是因为
    合并要在一棵**不断变化**的树上反复找，而那个函数被四百多条用例钉着语义，不该为了
    合并的调用频次去动它。"""
    if root.id == node_id:
        return root
    stack = [root]
    while stack:
        current = stack.pop()
        if current.id == node_id:
            return current
        stack.extend(current.children)
    return None


def _parent_of(root: Node, node_id: str) -> Node | None:
    stack = [root]
    while stack:
        current = stack.pop()
        for child in current.children:
            if child.id == node_id:
                return current
            stack.append(child)
    return None


def _is_descendant(root: Node, ancestor_id: str, candidate_id: str) -> bool:
    """`candidate_id` 是不是 `ancestor_id` 的子孙（**含自己**）。搬家要防环。"""
    ancestor = _find(root, ancestor_id)
    if ancestor is None:
        return False
    return candidate_id in _ids_of(ancestor)


def _clone(value: Any) -> Any:
    """字段值落回合并树时用的深拷贝。可变对象不能与 `mine` 共享引用——那棵树还要
    交给调用方（前端与用例都还在读它），共享列表迟早变成"改了合并结果顺手改了输入"。"""
    if isinstance(value, BaseModel):
        return value.model_copy(deep=True)
    if isinstance(value, list):
        return [_clone(item) for item in value]
    if isinstance(value, dict):
        return {key: _clone(item) for key, item in value.items()}
    return value


def _summary(value: Any) -> str | None:
    """把一个字段值压成 ≤200 字的一句话。冲突记录里两栏（`kept` / `lost`）都用它。

    不存全文的理由与 `contracts/edits.py` 的 `before` / `after` 逐字相同：一份 2000 字
    的正文进冲突记录，它就成了第三个内容副本；而"两边写的开头明显不同"这件事 200 字
    就够判。
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    elif isinstance(value, BaseModel):
        text = value.model_dump_json()
    elif isinstance(value, (list, tuple)):
        text = json.dumps([item.model_dump() if isinstance(item, BaseModel) else item
                           for item in value], ensure_ascii=False, default=str)
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    return " ".join(text.split())[:MAX_CONFLICT_SUMMARY_CHARS]


class _Ledger:
    """这一路都在记的两笔账：**我的改动落了几条、丢了几条**，以及每一处没两全的。

    `changed == applied + dropped` 是这一环最硬的一条恒等式——它把"静默丢失"变成一个
    可以被断言否证的东西。所以每一次计数都必须从 `plain` / `keep` / `lose` 三个入口走，
    不允许在别处 `+= 1`（否则那条恒等式迟早对不上，而对不上的时候没有人会知道漏的是
    哪一类改动）。
    """

    def __init__(self) -> None:
        self.changed = 0
        self.applied = 0
        self.dropped = 0
        self.conflicts: list[MergeConflict] = []

    def plain(self) -> None:
        """一处改动落地，且没有压掉对方任何东西。"""
        self.changed += 1
        self.applied += 1

    def keep(self, kind, detail: str, *, node_id: str | None = None,
             field: str | None = None, kept: Any = None, lost: Any = None) -> None:
        """我的改动落地的**同时**压掉了对方一处。两件事都要报。"""
        self.changed += 1
        self.applied += 1
        self._record(kind, detail, node_id=node_id, field=field, kept=kept, lost=lost)

    def lose(self, kind, detail: str, *, node_id: str | None = None,
             field: str | None = None, kept: Any = None, lost: Any = None) -> None:
        """我的改动**没能落地**（树上无解，或对方先占了位置）。"""
        self.changed += 1
        self.dropped += 1
        self._record(kind, detail, node_id=node_id, field=field, kept=kept, lost=lost)

    def side_effect(self, kind, detail: str, *, node_id: str | None = None,
                    field: str | None = None, kept: Any = None,
                    lost: Any = None) -> None:
        """一处**不属于我方改动**的损失（对方的改动被我这一侧挤掉了，或收敛过档位）。

        不动计数：`changed` 数的是"我改了几处"，而这一条说的是"我这么改让别人丢了
        什么"。混进 `dropped` 会让那条恒等式失去意义（`dropped` 会大于我的改动数）。
        """
        self._record(kind, detail, node_id=node_id, field=field, kept=kept, lost=lost)

    def _record(self, kind, detail: str, *, node_id, field, kept, lost) -> None:
        self.conflicts.append(MergeConflict(
            kind=kind, node_id=node_id, field=field,
            kept=_summary(kept), lost=_summary(lost), detail=detail))


# ---------------------------------------------------------------- 第 1 步：删除


def _apply_removals(working: MindMapContent, base_index: dict[str, _Entry],
                    mine_index: dict[str, _Entry], ledger: _Ledger) -> None:
    """把我删掉的节点从合并结果里摘掉，并记下"顺带挤掉了对方什么"。

    **只数最顶层的删除**：一棵子树被删时它的每个子孙都在 `base - mine` 里，但用户做的
    只是一个动作。跳过"父也在被删集合里"的那些，`changed` 才与用户的动作数一致
    （`edit_events` 的 `subtree_size` 是同一条口径：一条 remove 事件代表一整棵子树）。
    """
    removed = {node_id for node_id in base_index if node_id not in mine_index}
    for node_id, entry in base_index.items():
        if node_id not in removed or entry.parent_id is None:
            continue  # `parent_id is None` = 根：根删不掉，契约层也硬拒
        if entry.parent_id in removed:
            continue  # 父先删，这一条是派生的，不重复计
        target = _find(working.root, node_id)
        if target is None:
            # 对方也删了。我的意图达成，结果一致——算落地，不算冲突。
            ledger.plain()
            continue
        parent = _parent_of(working.root, node_id)
        if parent is None:  # pragma: no cover - 根已经被上面那句挡住
            continue
        base_subtree = _ids_of(entry.node)
        now_subtree = _ids_of(target)
        theirs_new = now_subtree - base_subtree
        touched = [name for name in MERGEABLE_NODE_FIELDS
                   if getattr(target, name) != getattr(entry.node, name)]
        parent.children = [child for child in parent.children if child.id != node_id]
        # 边与关系跟着这棵子树一起清（与 `agent/ops.py::_apply_remove` 同一条判据：
        # 留着悬空的边，下一次整树校验会以"边 X 的起点不在导图中"把整张图打成 422）。
        working.edges = [edge for edge in working.edges
                         if edge.source not in now_subtree and edge.target not in now_subtree]
        working.relations = [relation for relation in working.relations
                             if relation.source not in now_subtree
                             and relation.target not in now_subtree]
        ledger.plain()
        if theirs_new:
            ledger.side_effect(
                "orphan",
                f"你删掉了「{target.label}」，而对方刚在它下面新增了 {len(theirs_new)} 个节点；"
                "那几处在树上没法同时成立（父没了），一并被删掉了。",
                node_id=node_id, lost="、".join(sorted(theirs_new)))
        if touched:
            ledger.side_effect(
                "removed",
                f"你删掉了一个对方刚改过的节点（改的是 {'、'.join(touched)}）；删除生效，"
                "对方那一处改在这里，需要时可以手工恢复。",
                node_id=node_id, field="、".join(touched),
                lost={name: getattr(target, name) for name in touched})


# ---------------------------------------------------------------- 第 2 步：字段


def _apply_fields(working: MindMapContent, base_index: dict[str, _Entry],
                  mine_index: dict[str, _Entry], ledger: _Ledger) -> None:
    """逐字段三态：只有我改 → 应用；两人改成一样 → 无事；两人都改且不同 → LWW + 记录。

    **LWW 的方向是"我"（本次请求）**，不是按时间戳：这个系统里没有可信的全局时钟
    （`EditEventIn.at` 那一段注释写着前端的 `at` 可能漂移），而"后写者"在这个位置有
    一个确定性的定义——**服务端正在处理的那次保存**。它也是用户能理解的那一句：
    "你刚点的那次保存赢了"。
    """
    for node_id, mine_entry in mine_index.items():
        base_entry = base_index.get(node_id)
        if base_entry is None:
            continue  # 我新增的节点：整棵插入时已经带上我的值，不必逐字段重放
        target = _find(working.root, node_id)
        if target is None:
            # `mine_index` 里有它、`working` 里没有 —— 只可能是**对方**删的（我自己删的
            # 那些不在 `mine_index` 里，第 1 步已经计过账）。我的每一处字段改动都落不了
            # 地，必须逐条记进 `lost`，否则就是"我改的东西凭空消失"。
            changed = [name for name in MERGEABLE_NODE_FIELDS
                       if getattr(mine_entry.node, name) != getattr(base_entry.node, name)]
            if changed:
                ledger.lose(
                    "removed",
                    f"你改了「{mine_entry.node.label}」的 {'、'.join(changed)}，而它已经"
                    "被对方删掉了；这些改动没能落地。",
                    node_id=node_id, field="、".join(changed),
                    lost={name: getattr(mine_entry.node, name) for name in changed})
            continue
        for name in MERGEABLE_NODE_FIELDS:
            before = getattr(base_entry.node, name)
            ours = getattr(mine_entry.node, name)
            if ours == before:
                continue  # 我没改这个字段
            theirs = getattr(target, name)
            if theirs == ours:
                ledger.plain()  # 两边改成了一样，或者对方根本没动——结果一致
                continue
            setattr(target, name, _clone(ours))
            if theirs == before:
                ledger.plain()
            else:
                ledger.keep(
                    "field",
                    f"「{mine_entry.node.label}」的 {name} 两边都改了：保留你这一处"
                    "（本次保存是后写者），对方那一处记在这里。",
                    node_id=node_id, field=name, kept=ours, lost=theirs)


# ---------------------------------------------------------------- 第 3 步：新增


def _insert_position(parent: Node, anchor_id: str | None) -> int:
    """锚点之后的位置。`anchor_id` 为空 = 我是第一个可见的兄弟 → 插最前。

    找不到锚点时追加到末尾：说明我原来那个前兄弟已经被删了，此时"我原来在第 0 位"
    这个意图已经没有可依赖的参照。
    """
    if anchor_id is None:
        return 0
    for position, child in enumerate(parent.children):
        if child.id == anchor_id:
            return position + 1
    return len(parent.children)


def _anchor_before(mine_index: dict[str, _Entry], entry: _Entry,
                   working: MindMapContent, *, exclude: str | None = None) -> str | None:
    """我在 `mine` 里的前一个兄弟中，**在合并结果里还活着**的那一个。

    为什么不直接按 `index` 插：对方可能已经在同一个父下面插了几个，我的 `index`
    此时指向的位置已经换了意思（往后挪一格会撞到别人的新节点）。用"前一个活着的兄弟"
    当锚点是唯一与"我看到的顺序"等价的表达——这也正是 `ops.AddOp.index` 的语义在
    并发下唯一站得住的读法。
    """
    parent_id = entry.parent_id
    if parent_id is None:
        return None
    siblings = mine_index[parent_id].node.children
    order = [child.id for child in siblings]
    position = order.index(entry.node.id)
    for previous in reversed(siblings[:position]):
        if previous.id == exclude:
            continue
        if _find(working.root, previous.id) is not None:
            return previous.id
    return None


def _apply_insertions(working: MindMapContent, base_index: dict[str, _Entry],
                      mine_index: dict[str, _Entry], server_ids: set[str],
                      ledger: _Ledger) -> None:
    """把我新增的节点挂进合并结果。**整棵子树一次插入**，子孙不再单独计账。"""
    placed: set[str] = set()
    for node_id, entry in mine_index.items():
        if node_id in base_index or node_id in placed:
            continue
        subtree = _ids_of(entry.node)
        placed |= subtree
        if entry.parent_id is None:
            # 根被换掉了（根 id 不同）。合并**不替换整棵树的根**：那等于换了一张图，
            # 而"两个人各改一处"从来没有包含"换一张图"。
            ledger.lose("structure",
                        "根节点的 id 与对方的不一致：合并不会替换整棵树的根，你这一支"
                        "没能落地。换根请走「另存为」。",
                        node_id=node_id, lost=entry.node.label)
            continue
        if node_id in server_ids:
            ledger.lose("structure",
                        f"对方先建了一个 id 也是 {node_id} 的节点；同一个 id 不覆盖"
                        "（一棵树上两个节点共用一个 id 是坏数据），你这一处没能落地。",
                        node_id=node_id, lost=entry.node.label)
            continue
        parent = _find(working.root, entry.parent_id)
        if parent is None:
            ledger.lose("orphan",
                        f"你的新节点「{entry.node.label}」挂在 {entry.parent_id} 下面，"
                        "而那个父节点已经被删掉了；这一支在树上没有位置。",
                        node_id=node_id, lost=entry.node.label)
            continue
        anchor = _anchor_before(mine_index, entry, working)
        parent.children.insert(_insert_position(parent, anchor),
                               entry.node.model_copy(deep=True))
        ledger.plain()


# ---------------------------------------------------------------- 第 4 步：搬家


def _apply_moves(working: MindMapContent, base_index: dict[str, _Entry],
                 mine_index: dict[str, _Entry], ledger: _Ledger) -> None:
    """换父（连同子树）。三个位置：只在结果里挪、与对方撞车、新父已经没了。

    "两边搬到不同地方"不猜谁对："保留对方那一处"是保守方向——我的搬动**能重做**
    （界面上还能再拖一次），而对方的如果被覆盖，他要先发现"我的东西换位置了"才知道。
    """
    for node_id, mine_entry in mine_index.items():
        base_entry = base_index.get(node_id)
        if base_entry is None:
            continue  # 新增的节点在第 3 步已经挂好
        if mine_entry.parent_id == base_entry.parent_id:
            continue  # 我没搬家
        target = _find(working.root, node_id)
        if target is None:
            # `mine` 里还有它、`working` 里没有了 —— 只可能是对方删了它。这条必须记账：
            # 否则我的搬家既没落地、也没进 `dropped`，恒等式会不平。
            ledger.lose(
                "move",
                f"你要搬「{mine_entry.node.label}」，而它已经被对方删掉了；搬家没能落地。",
                node_id=node_id, field="children", lost=mine_entry.parent_id)
            continue
        current_parent = _parent_of(working.root, node_id)
        if current_parent is None:  # pragma: no cover - 根不会被搬
            continue
        if current_parent.id == mine_entry.parent_id:
            ledger.plain()  # 对方也搬到了同一个父
            continue
        if current_parent.id != base_entry.parent_id:
            ledger.lose(
                "move",
                f"你把「{mine_entry.node.label}」搬到了 {mine_entry.parent_id}，对方把它"
                f"搬到了 {current_parent.id}；保留对方那一处（你要的话再拖一次即可）。",
                node_id=node_id, field="children",
                kept=current_parent.id, lost=mine_entry.parent_id)
            continue
        new_parent = _find(working.root, mine_entry.parent_id)
        if new_parent is None:
            ledger.lose(
                "move",
                f"你要把「{mine_entry.node.label}」搬到 {mine_entry.parent_id}，那个父节点"
                "已经被删掉了；搬家没能落地。",
                node_id=node_id, field="children", lost=mine_entry.parent_id)
            continue
        if _is_descendant(working.root, node_id, mine_entry.parent_id):
            ledger.lose(
                "move",
                f"把「{mine_entry.node.label}」搬到自己的子孙 {mine_entry.parent_id} 下面"
                "会成环；搬家没能落地。",
                node_id=node_id, field="children", lost=mine_entry.parent_id)
            continue
        anchor = _anchor_before(mine_index, mine_entry, working, exclude=node_id)
        current_parent.children = [child for child in current_parent.children
                                   if child.id != node_id]
        new_parent.children.insert(_insert_position(new_parent, anchor), target)
        ledger.plain()


# ---------------------------------------------------------------- 第 5 步：顺序


def _preceding_common_position(server_children: list[Node], node_id: str,
                               ordered: list[Node]) -> int:
    """`node_id` 在最终序列里的落点：它前一个"我这一份顺序里也有"的兄弟之后。

    这个函数只服务一种情形——对方在同一个父下面插了我没有的节点。那几个节点不能被
    按我的顺序重排时挤到末尾（那会让它们离开用户刚刚放下它的位置），也不能消失。
    """
    ids = [child.id for child in server_children]
    kept_ids = [child.id for child in ordered]
    for previous in reversed(ids[:ids.index(node_id)]):
        if previous in kept_ids:
            return kept_ids.index(previous) + 1
    return 0


def _apply_order(working: MindMapContent, base_index: dict[str, _Entry],
                 mine_index: dict[str, _Entry], ledger: _Ledger) -> None:
    """同父内的重排。**只在对方没动过这个父的顺序时才应用**。

    两边都重排时保留对方那一份：重排与字段改动不同——字段冲突的赢家一眼能看出来
    （文字不一样），而顺序冲突在界面上是"看起来完全正常的两棵树"，没人会去比对。
    保守的一边赢是这里唯一能交代得清的规则。
    """
    for parent_id, mine_entry in mine_index.items():
        base_entry = base_index.get(parent_id)
        if base_entry is None:
            continue
        mine_order = [child.id for child in mine_entry.node.children]
        base_order = [child.id for child in base_entry.node.children]
        base_ids = set(base_order)
        mine_ids = set(mine_order)
        # **只比"两边共有的孩子"之间的相对顺序**。我加了一个子节点，`children` 列表
        # 当然与 `base` 不同——但那不是重排。拿整张列表比会把"加了一个孩子"误判成
        # "还顺手重排了"，于是每一次父子并发都白记一条 `order` 冲突。
        if ([node_id for node_id in mine_order if node_id in base_ids]
                == [node_id for node_id in base_order if node_id in mine_ids]):
            continue  # 我没重排
        target = _find(working.root, parent_id)
        if target is None:
            # 同上：这个父是**对方**删的（我自己删的父不在 `mine_index` 里）。
            ledger.lose(
                "order",
                f"「{mine_entry.node.label}」已经被对方删掉了，你在这里的重排没法落地。",
                node_id=parent_id, field="children", lost=mine_order)
            continue
        server_common = [child.id for child in target.children if child.id in base_ids]
        base_common = [node_id for node_id in base_order if node_id in set(server_common)]
        if server_common != base_common:
            ledger.lose(
                "order",
                f"「{mine_entry.node.label}」的孩子顺序两边都动过；保留对方那一份顺序"
                "（顺序冲突在界面上看不出来，保守的一边赢）。",
                node_id=parent_id, field="children",
                kept=[child.id for child in target.children], lost=mine_order)
            continue
        by_id = {child.id: child for child in target.children}
        ordered = [by_id[child_id] for child_id in mine_order if child_id in by_id]
        kept_ids = {child.id for child in ordered}
        for child in target.children:
            if child.id in kept_ids:
                continue
            ordered.insert(_preceding_common_position(target.children, child.id, ordered),
                           child)
        target.children = ordered
        ledger.plain()


# ---------------------------------------------------------------- 边与关系


def _apply_edges(working: MindMapContent, base: MindMapContent, mine: MindMapContent,
                 ledger: _Ledger) -> None:
    """附加边：按 id 合（新增 / 删除），字段走三态 LWW。"""
    base_by_id = {edge.id: edge for edge in base.edges}
    mine_by_id = {edge.id: edge for edge in mine.edges}
    for edge_id, edge in mine_by_id.items():
        if edge_id in base_by_id:
            continue
        if any(current.id == edge_id for current in working.edges):
            ledger.lose("edge",
                        f"边 {edge_id} 的 id 已经被对方用了；这一条没能落地。",
                        node_id=edge_id, lost=f"{edge.source}→{edge.target}")
            continue
        if (_find(working.root, edge.source) is None
                or _find(working.root, edge.target) is None):
            ledger.lose("edge",
                        f"边 {edge_id} 的端点已经被删掉了；这一条没能落地。",
                        node_id=edge_id, lost=f"{edge.source}→{edge.target}")
            continue
        working.edges.append(edge.model_copy(deep=True))
        ledger.plain()
    for edge_id in base_by_id:
        if edge_id in mine_by_id:
            continue
        if not any(current.id == edge_id for current in working.edges):
            ledger.plain()  # 对方也删了，结果一致
            continue
        working.edges = [current for current in working.edges if current.id != edge_id]
        ledger.plain()
    working_by_id = {edge.id: edge for edge in working.edges}
    for edge_id, edge in mine_by_id.items():
        base_edge = base_by_id.get(edge_id)
        if base_edge is None:
            continue
        target = working_by_id.get(edge_id)
        if target is None:
            continue
        for name in EDGE_FIELDS:
            before, ours, theirs = (getattr(base_edge, name), getattr(edge, name),
                                    getattr(target, name))
            if ours == before:
                continue
            setattr(target, name, ours)
            if theirs in (before, ours):
                ledger.plain()
            else:
                ledger.keep("edge",
                            f"边 {edge_id} 的 {name} 两边都改了：保留你这一处。",
                            node_id=edge_id, field=name, kept=ours, lost=theirs)


def _apply_relations(working: MindMapContent, base: MindMapContent, mine: MindMapContent,
                     ledger: _Ledger) -> None:
    """跨节点关系：按 id 合，**整体三态**而不是逐字段。

    逐字段会撞上 `Relation._sync_kind`（`type` 与 `kind` 的单向同步器）：只把 `kind`
    换成新值而留着旧 `type`，会得到一条"两个字段各自说得通、合起来互相矛盾"的关系。
    整个对象替换绕开这一层，代价只是冲突记录里给的是两份 JSON 摘要。
    """
    base_by_id = {relation.id: relation for relation in base.relations}
    mine_by_id = {relation.id: relation for relation in mine.relations}
    for relation_id, relation in mine_by_id.items():
        if relation_id in base_by_id:
            continue
        if any(current.id == relation_id for current in working.relations):
            ledger.lose("relation", f"关系 {relation_id} 的 id 已经被对方用了；这一条没能落地。",
                        node_id=relation_id, lost=relation.label or relation_id)
            continue
        if (_find(working.root, relation.source) is None
                or _find(working.root, relation.target) is None):
            ledger.lose("relation", f"关系 {relation_id} 的端点已经被删掉了；这一条没能落地。",
                        node_id=relation_id, lost=relation.label or relation_id)
            continue
        working.relations.append(relation.model_copy(deep=True))
        ledger.plain()
    for relation_id in base_by_id:
        if relation_id in mine_by_id:
            continue
        if not any(current.id == relation_id for current in working.relations):
            ledger.plain()
            continue
        working.relations = [current for current in working.relations
                             if current.id != relation_id]
        ledger.plain()
    for relation_id, relation in mine_by_id.items():
        base_relation = base_by_id.get(relation_id)
        if base_relation is None or relation == base_relation:
            continue
        ids = [current.id for current in working.relations]
        if relation_id not in ids:
            continue
        position = ids.index(relation_id)
        theirs = working.relations[position]
        if theirs == relation:
            ledger.plain()
            continue
        working.relations[position] = relation.model_copy(deep=True)
        if theirs == base_relation:
            ledger.plain()
        else:
            ledger.keep("relation", f"关系 {relation_id} 两边都改过：保留你这一处。",
                        node_id=relation_id, kept=relation.model_dump_json(),
                        lost=theirs.model_dump_json())


# ---------------------------------------------------------------- 顶层字段


def _apply_top(working: MindMapContent, base: MindMapContent, mine: MindMapContent,
               ledger: _Ledger) -> None:
    """顶层：标量三态、主题逐键三态、来源摘要求并集。"""
    for name in TOP_SCALARS:
        before, ours, theirs = (getattr(base, name), getattr(mine, name),
                                getattr(working, name))
        if ours == before:
            continue
        if theirs == ours:
            ledger.plain()
            continue
        setattr(working, name, ours)
        if theirs == before:
            ledger.plain()
        else:
            ledger.keep("top", f"「{name}」两边都改过：保留你这一处。",
                        field=name, kept=ours, lost=theirs)

    for key in THEME_KEYS:
        before, ours, theirs = (getattr(base.theme, key), getattr(mine.theme, key),
                                getattr(working.theme, key))
        if ours == before:
            continue
        if theirs == ours:
            ledger.plain()
            continue
        setattr(working.theme, key, ours)
        if theirs == before:
            ledger.plain()
        else:
            ledger.keep("top", f"主题的 {key} 两边都改过：保留你这一处。",
                        field=f"theme.{key}", kept=ours, lost=theirs)

    keys = list(base.branch_digests) + [key for key in mine.branch_digests
                                        if key not in base.branch_digests]
    for key in keys:
        before = base.branch_digests.get(key)
        ours = mine.branch_digests.get(key)
        if ours == before:
            continue
        theirs = working.branch_digests.get(key)
        if theirs == ours:
            ledger.plain()
            continue
        if ours is None:
            working.branch_digests.pop(key, None)
        else:
            working.branch_digests[key] = ours
        if theirs == before:
            ledger.plain()
        else:
            ledger.keep("top", f"一级分支概括「{key}」两边都改过：保留你这一处。",
                        field=f"branch_digests.{key}", kept=ours, lost=theirs)

    # 来源摘要求并集：我的排在前面（我的引用一定找得到它的来源），对方多出来的补在后面。
    # **不是 LWW**，理由见模块 docstring 最后一条。
    merged_usage = [item.model_copy(deep=True) for item in mine.source_usage]
    seen = {item.source_id for item in merged_usage}
    added = 0
    for item in working.source_usage:
        if item.source_id in seen:
            continue
        if len(merged_usage) >= MAX_SOURCE_USAGE:
            break
        merged_usage.append(item.model_copy(deep=True))
        seen.add(item.source_id)
        added += 1
    if added:
        working.source_usage = merged_usage
        ledger.side_effect(
            "top",
            f"来源摘要取了两边的并集（多带进 {added} 条）：节点上的引用必须能指回一份"
            "来源，所以这一项不能按字段覆盖。",
            field="source_usage", kept=[item.source_id for item in merged_usage],
            lost=None)


# ---------------------------------------------------------------- 收敛与校验


def _settle_layout(content: MindMapContent, ledger: _Ledger) -> None:
    """让 `layout` 与"树里有没有 pos"自洽。见模块 docstring 的"两个刻意的收敛"。

    两条都**真的可达**，而且都只在"两边各自合法的树合到一起"时才出现：

      - **降 `tree`**：`base.layout == tree`、对方摆了第一格（`server.layout = manual` +
        `pos`）、我同时删掉了那个被摆过的节点。三态合并里"我没改 `layout`"所以它保持
        对方的 `manual`，而坐标随着节点被删光了 → 不收回就是一张过不了校验的图。
      - **升 `manual`**：`base.layout == manual`、我删掉了唯一被摆过的节点（因此我这一份
        必须是 `tree`，否则我自己就 422）、对方 meanwhile 给另一个节点摆了格子。
        三态合并取我的 `tree`，而坐标还在 → 不升回去，那些格子下次换布局就丢了。
    """
    has_position = any(node.pos is not None for node in _walk(content.root))
    if content.layout is LayoutKind.manual and not has_position:
        content.layout = LayoutKind.tree
        ledger.side_effect(
            "top",
            "合并之后没有任何节点带坐标了（唯一被摆过的那一格被删掉），布局档位从"
            "manual 收回 tree——否则这张图会过不了契约校验。",
            field="layout", kept="tree", lost="manual")
    elif content.layout is not LayoutKind.manual and has_position:
        previous = content.layout.value
        content.layout = LayoutKind.manual
        ledger.side_effect(
            "top",
            "合并之后树里有节点带坐标，布局档位提到 manual——否则那些格子会被当成"
            "自动算出来的，下次换布局就丢了。",
            field="layout", kept="manual", lost=previous)


def _note(ledger: _Ledger, conflict_count: int, truncated: int) -> str:
    """一句人话。服务端算，因为"几处冲突"这个数只有它说得出准确值。"""
    if ledger.changed == 0:
        head = "对方的改动已并入，你这次没有改动内容。"
    else:
        head = f"已自动合并：你这次的 {ledger.changed} 处改动里 {ledger.applied} 处落地"
        if ledger.dropped:
            head += f"，{ledger.dropped} 处在树上没有位置（见冲突记录）"
        head += "。"
    if conflict_count:
        head += f"另有 {conflict_count} 处需要你看一眼。"
    else:
        head += "与对方的改动不重叠，两处都在。"
    if truncated:
        head += f"冲突太多，只列出了前 {MAX_CONFLICTS_REPORTED} 条（另有 {truncated} 条）。"
    return head


def merge_tree(base: MindMapContent, mine: MindMapContent, server: MindMapContent, *,
               base_version: int, server_version: int,
               sink: list[MergeConflict] | None = None,
               ) -> tuple[MindMapContent, MergeReport]:
    """三方合并。返回（合并后的树, 回执）。

    三个入参**都不被修改**：`working` 是 `server` 的深拷贝，`mine` / `base` 只读。
    调用方还拿着它们（`mine` 要用来算事件、`base` 是库里的快照）。

    ## `sink`：为什么回执截断之后还要另外交出一份

    `MergeReport.conflicts` 被截到 `MAX_CONFLICTS_REPORTED`（200），那是**给界面**的
    上界：一次合并几千条，屏幕上没人读得完。但"被覆盖的人"这条投递不能截——如果
    只把前 200 条落库，第 201 条被覆盖的那个人**永远收不到任何东西**，而那正是这一
    整套机制要消灭的那个形状。

    所以传进来的列表拿的是**全部** `ledger.conflicts`，与回执里那份是两个读者：
    回执给触发合并的人，`sink` 给所有被覆盖的人（`repository.update_map` 落库用）。
    默认 `None` 时行为与加这个参数之前逐字节相同。
    """
    for name, content in (("base", base), ("mine", mine), ("server", server)):
        if not isinstance(content, MindMapContent):
            raise MergeFailed(
                f"只有树形状的导图能自动合并（{name} 是 {type(content).__name__}）；"
                "鱼骨与流程的合并规则不同，本轮不合并。")

    working = server.model_copy(deep=True)
    base_index = _index(base.root)
    mine_index = _index(mine.root)
    server_ids = set(_index(working.root))
    ledger = _Ledger()

    _apply_removals(working, base_index, mine_index, ledger)
    _apply_fields(working, base_index, mine_index, ledger)
    _apply_insertions(working, base_index, mine_index, server_ids, ledger)
    _apply_moves(working, base_index, mine_index, ledger)
    _apply_order(working, base_index, mine_index, ledger)
    _apply_edges(working, base, mine, ledger)
    _apply_relations(working, base, mine, ledger)
    _apply_top(working, base, mine, ledger)
    _settle_layout(working, ledger)

    try:
        # 走 `model_dump()` 再 `model_validate()`：pydantic v2 默认
        # `revalidate_instances="never"`，直接传实例会**原样返回**，这层兜底等于不存在
        # （与 `agent/ops.py::_validate_tree` 逐字同一条理由）。
        merged = MindMapContent.model_validate(working.model_dump())
    except ValidationError as exc:
        details = "；".join(error["msg"] for error in exc.errors()[:3])
        logger.error("合并结果过不了契约校验，退回人肉三选：%s", details, exc_info=True)
        raise MergeFailed(f"合并结果不合法：{details}") from exc

    conflicts = ledger.conflicts
    if sink is not None:
        # **在截断之前**交出去：投递的读者与回执的读者不是同一批人，见 docstring。
        sink.extend(conflicts)
    truncated = max(0, len(conflicts) - MAX_CONFLICTS_REPORTED)
    report = MergeReport(
        base_version=base_version,
        server_version=server_version,
        result_version=server_version + 1,
        changed=ledger.changed,
        applied=ledger.applied,
        dropped=ledger.dropped,
        conflicts=conflicts[:MAX_CONFLICTS_REPORTED],
        truncated=truncated,
        note=_note(ledger, len(conflicts), truncated),
    )
    return merged, report


__all__ = ["MERGEABLE_NODE_FIELDS", "MergeFailed", "merge_tree"]
