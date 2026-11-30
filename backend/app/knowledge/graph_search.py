"""图游走接进检索：query → 图实体 → 两跳路径 → 块级证据 → 与文本路融合。

位置：`service.search_parent` 的两个出口，开关 `MINDMAP_GRAPH_SEARCH`（**默认 0**）。
抽取（`graph_extract`）、消解（`graph_resolve`）、存储（`graph_store`）都不动，这一层
只消费 `neighbors` 已经返回的 `GraphPath`。

    切块 ─→ 子块匹配 ─→ 折父块 ─┐
                                 ├─ fuse_hits ─→ top_k
    query ─→ 实体 ─→ 2 跳路径 ─→ 块 ┘

## 三条硬约束（照 `docs/RAG-DECISIONS.md` 第 11 节的方案）

1. **禁止拼接引文**：一条 `EvidenceHit` 只对应一个连续区间。路径 `甲—乙—丙` 有两条
   边、两个证据区间，那就产出**两条** hit——把三段原文拼成一段「引文」之后，`quote`
   不再是任何位置的原文切片，`verify_source_refs` 的逐字校验会从"证据核验"退化成
   "这段话在别处出现过吗"。
2. **禁止取区间包络**：路径覆盖 A 与 C 但没覆盖 B 时，A.start 到 C.end 这一整段里
   包含 B，而 B 与这条路径无关。包络会把"路径没碰过的段落"当成证据交上去，且它
   同样能通过逐字校验——错得看不出来。
3. **只接受合法区间**：`0 <= start < end <= len(text)`。落库时 `chunk_end < chunk_start`
   会被 `graph_store` 拒掉，但 `chunk_end` 只在 `ON CREATE` 时写入，人手改库或换了
   切块器之后仍可能读到越界值；切出来的 `quote` 为空也要丢掉（空白证据占席位）。

## 版本一致性：为什么这一层**不需要**额外校验

`docs/RAG-DECISIONS.md` 第 11 节把「版本一致性」列成前置条件，担心的是：材料重新
解析后文本变了，旧边还指着老偏移，那时 `neighbors` 会指向一段错的原文位置，而逐字
校验照样通过（区间里确实有字）。

**这个担心在当前的库里不成立**，因为边的证据键与正文之间是双射：

  - `library.ingest` **每次都从 `text` 重算** `sha256`（`knowledge/library.py`），
    `library_sources` 上落的是 `UNIQUE(content_hash)`；
  - 于是"同一 `source_id`"等价于"同一正文"——内容变 ⇒ 指纹变 ⇒ 新行 ⇒ **新
    `source_id`**；旧 `source_id` 那一行的正文一个字节都不会变。
  - 旧边指向旧 id：`library.load(旧 id)` 要么拿到**当初那段正文**（偏移仍然精确，
    与这条边代表的关系也仍然对应），要么在 `prune` 之后拿到 `None`（这条证据丢掉）。

所以这一层不做「拿旧偏移去切新正文」这件事——它切的是**那条边自己的来源**的正文。
校验"当前来源的 content_hash 是否一致"在这里没有可判定的对象：`source_id` 本身就是
内容指纹的代理（`_resolve` 里那次 hash 比对是 id 空间的**别名归一**，不是过期判定，
见下面「两个 id 空间」）。多一道 hash 闸门只会多一个分支和一条永远不会触发的
`GRAPH_STALE_EVIDENCE` 日志，所以没有加。

**仍然残留的一个洞（不在这一层，也不在本轮的边界内）**：同一份正文、换了切块算法时
`content_hash` 不变，边却按旧切点落在新切点之外。`graph_store` 的边 `MERGE` 键是
`(src, dst, relation, source_id, chunk_start)`，`chunk_end` 只 `ON CREATE`——同
`chunk_start` 撞上时旧 `chunk_end` 不会被更新，于是区间可能比实际块长/短。它不会指向
**另一份**材料（那是上面已经排除的情形），只是可能不是当前切法的那个块。要修得给边
加版本列，那是另一轮。

## 两个 id 空间

图上的边存的是 `library.ingest` 给的**持久 id**；检索时调用方手里的 `Source.id` 可能
是本次请求现生成的 `uuid4`。`_resolve` 按三条顺序把边上的 id 落到一个能切正文的来源：

  1. **入参里就有这个 id** → 直接用（`library=True` 那条路的常态，零额外读取）；
  2. 否则 `library.load(持久 id)` → 那一行的正文（**这条边当初切的就是它**）；
  3. 拿到的那份正文若与入参里某份的 `content_hash` 相同 → 把 hit 记在**入参那份的
     id** 上：正文字节相同，偏移天然可互换，而调用方只认识它自己那套 id（把持久 id
     交回去，它会去 `library.load` 一次才知道是哪份材料，或者干脆对不上）。

`library.load` 返回 `None`（被 `prune` 了）就丢掉该条证据——不猜、不回退到"最近那份"。

## 排名与融合

图路的排名是**最短跳数优先**，同跳数按 `(source_id, start, end)` 排：跳数越少，那条
证据与查询里的实体关系越直接；同跳数下按 id 排序只是为了确定性（同一个 query 跑三次
必须给出同一个顺序）。同一个块（同 `(source_id, start, end)`）被多条路径走到时**只投
一票**，取它出现过的最短跳数。

`fuse_hits` 用**名次 RRF**（`1/(RRF_K + 名次)`，与 `service._fuse` 同一套常数）而不是
分数：图命中没有词法分也没有向量分（`score_bm25` / `score_vector` 恒为 `None`），
两种量纲无法相加。**文本路前几名保底占半数席位**——与 `_merge_batches` / `search_multi`
同一条理由：图证据不该把文本证据挤掉，文本路才是这次检索的主证据。

但"保底半数 + 其余按名次竞争"有一个坐标错位：图路的名次是**图路内部**按跳数排出来的位次，
文本路的名次是**两路竞争之后**的位置，把两个名次塞进同一个 `1/(60+名次)`，等于给图路第 1
名发一张 `1/61`、给文本第 6 名发 `1/66`——图命中只要够 5 条就无条件占满剩余席位（实测
proper 口径 79 条命中 / 14 条问法，几乎每条都塞满）。对称化名次之后又变成一条都进不了
top-10。**所以"名次"不是这两条路该竞争的东西**：`admission=True` 那条口径换成按**缺口**
竞争（见 `fuse_hits` / `_fuse_admission`），默认仍是 `legacy`。


文本路内部去重按**坐标粒度**分流（`fuse_hits(..., parent=)`）：块坐标上用重叠率
（同一份证据被切成两块时确实要去重），父块坐标上只用区间全等——父块之间的重叠
来自切块器的句首吸附，按重叠率筛会把两个**不同**父块判成重复、静默少给一条。
图块与已选条目之间无论哪种粒度都按重叠率筛：那是两条路对同一段原文各捞了一次。

**不用 `_fuse` 重筛图块**：`_fuse` 会用 BM25 把图块重新打分并可能与文本块一起截断，
而"桥接证据"（语义相关但用词不同）的词法分恰好是 0——那正是图的唯一价值所在。图块
进融合时只带名次，不带分数。

## 开关与降级

`MINDMAP_GRAPH_SEARCH` 默认 **0**。关着、`graph_store` 没配、图里没有实体命中、
路径为空——四种情况都**原样返回文本路的结果**（同一个列表对象，不是复制一份再改），
所以"开着但图里没东西"与"没开"在输出上逐字节相同。

### 为什么默认仍是 0（两轮实测：2026-11 的第一轮，与本轮的复现 + 前置改造）

**第一轮**（四份 `docs/` 材料，130 块 / 1406 实体 / 993 边 / 267 条别名边，DeepSeek
抽取，165k token；Neo4j 5.26 Community 256m 堆）：配置固定
`hybrid=1 parent=1 library=1 rerank=0`，只切这一个开关——

| 指标 | crossdoc 14 条（28 对）graph=0 → 1 | manual 28 条 graph=0 → 1 |
|---|---|---|
| recall@1/3/5/10 | 25.0 / 42.9 / 50.0 / 57.1 % —— **逐位相同** | 53.6 / 78.6 / 85.7 / 89.3 % —— **逐位相同** |
| mrr@3 | 32.7 % —— 相同 | 65.5 % —— 相同 |
| coverage@10 | 33.1 % → 32.6 %（**−0.5pp**） | 54.6 % —— 相同 |
| 跨文档 bridge@10 | 57.1 % —— 相同 | — |
| 逐条延迟（平均） | +86ms（BM25，1.35×）/ +85ms（hybrid，1.21×） | — |

当时的读法是"实体命中精度不够"：14 条跨文档问法里只有 8 条命中图实体，命中的是
「浏览器」「候选」「agent」这类**泛称**，`GENERIC_TERMS` 挡不住它们（它们确实是材料里
的节点），走出两跳后一共 58 条图命中、**落在标注区间上的是 0 条**。

**本轮的复现与前置改造**（`docs/GRAPH-ENTITY-MATCH.md` 有完整读数）：

  - **复现**：换一张更大的图（4285 实体 / 3655 边）重跑同一组对照，`recall@1/3/5/10` 与
    `mrr@3` 仍然逐位相同，`coverage@10` 掉 2.0pp，逐条 +177ms。**「逐位相同」本身是这套
    指标的必然**：`recall@k` 是二值量，而图证据落区间 0 条——它不可能改变"有没有命中"。
    所以"太整齐"不是"评测没分叉"，是"图给的东西一条都没落对"的指纹。
  - **前置一（本轮做了）**：query→实体从「把图里前 500 个名字往 query 里塞」反过来，改成
    "从 query 切短语 → 精确查图 → 专名优先排序"（`query_terms` / `_rank_proper`，
    开关 `MINDMAP_GRAPH_ENTITY_MODE`，默认 `proper`，`legacy` 保留旧口径以便并排量）。
    机制读数：落区间 **0–2 条 → 7 条**，其中 **4 条是文本路 top-10 没覆盖的增量**；
    命中的实体从「导图」「agent」「pg」变成「向量检索」「rrf」「pgvector」「版本冲突」。
  - **前置二（本轮补了机器可验证的那一半）**：`--graph 0` 这条基线不再只靠"数字相同"
    自证——`tests/test_graph_search.py::test_baseline_off_calls_the_graph_zero_times`
    直接数调用次数，开关关着时图存储的三个读接口**一次都不被调用**。
  - **端到端仍然没有收益，而且原因换了位置**：同一张重建图上三组并报（`--graph 0` /
    `graph=1 legacy` / `graph=1 proper`），`recall@10` 71.4 / 75.0 / **67.9** %，
    `full_bridge@10` 42.9 / 50.0 / **35.7** %。`legacy` 微正、`proper` 微负的差别不是
    "谁匹配得准"，是**席位**：`fuse_hits` 让图名次从 1 起算（`1/61`），而文本竞争者从
    第 6 名起算（`1/66`），于是图命中只要够 5 条就无条件占满剩余 5 席，挤掉文本第 6–10
    名。`proper` 平均 5.6 条命中/问法（79/14），几乎每条问法都塞满；`legacy` 平均 3.5 条
    （49/14），塞不满的场次里文本还能留几条。把图名次对称化之后，`proper` 的读数**回到与
    关闭图时逐位相同**——图证据一条都进不了 top-10。**二选一：要么插队，要么落榜。**

所以默认值仍然是 **0**，但理由更新了：**不是"嵌入这条路没用"，是"图证据在 top-10 这个
预算下没有兑换率"**。

### 融合准入做完了（第三轮），判词是「机制对、兑换率不在」

上一轮留下的那句"二选一：要么插队，要么落榜"，这一轮用**准入口径**（`MINDMAP_GRAPH_FUSION
=admission`，见 `fuse_hits` 的 docstring 与 `_fuse_admission`）把它从"整批二选一"改成
"逐材料二选一"：图证据不参与名次竞争，只在该材料于文本 top-k 里占 0–1 席时补位或换掉一条
**重复席**。四组同刻并报（关闭 / legacy实体+legacy融合 / proper实体+legacy融合 /
proper实体+准入融合）：

| 组 | R@1/3/5 | R@10 | COV@10 | bridge | full_bridge | 图席位 / 其中落区间 |
|---|---|---|---|---|---|---|
| A 关闭 | 32.1 / 60.7 / 67.9 | 75.0 | 37.0 | 75.0 | 50.0 | 0 / 0 |
| B legacy | 同上 | 78.6 | 38.9 | 78.6 | 57.1 | 22 / 2 |
| C proper + legacy 融合 | 同上 | 71.4 | 37.5 | 71.4 | 42.9 | 32 / 3 |
| D proper + 准入 | 同上 | 78.6 | 38.0 | 78.6 | 57.1 | 16 / 1 |

`R@1/3/5` 四组逐位相同，是"保底段不动"那条结构保证的直接结果。准入把图席位从 22 降到 16、
把 C 弄坏的"文本已做对那一半"按住，但**没有把零收益变成收益**：D 与 B 在三个主指标上打平，
都只值 14 条问法里的 1 条。原因不在融合，在精度——**图命中 16 席里只有 1 条落标注区间
（6.3%），文本是 22.1%**。所以这一项的判词是「不做（作为检索主通道），已实现、默认关、
只作补充通道」，完整读数与结案判据见 `docs/GRAPH-ENTITY-MATCH.md` 第七节与
`docs/GRAPH-ZERO-VERDICT.md` 第六节。


复现（**三组必须在同一分钟、同一个库状态下跑完**：`--library 1` 的库批会读全库，
库里多几份无关材料就能让绝对值漂 14pp——见 `docs/GRAPH-ENTITY-MATCH.md` 第三节）：

```
python scripts/evaluate_retrieval.py --suite crossdoc --graph 0 --entity-mode proper \
    --hybrid 0 --parent 1 --library 1 --rerank 0
python scripts/evaluate_retrieval.py --suite crossdoc --graph 1 --entity-mode legacy  ...
python scripts/evaluate_retrieval.py --suite crossdoc --graph 1 --entity-mode proper  ...
```

另有一条坑：`MINDMAP_EVAL_DB_PATH` 要指向建图用的那个库，否则边上的 `source_id` 解不
出正文，"开着图"与"没开"会逐位相同而看不出原因（丢证据是 `logger.debug`）。


Neo4j 抛错时降级成纯文本检索并记 warning，**不让整次检索失败**：`graph_store` 的读
接口本来就把"查不到"和"库坏了"折成同一个空值（见 `graph_store` 模块 docstring 的
「写与读的降级不对称」），这一层再兜一次是为了接住自己的异常（`library.load` 的
`DatabaseError`、区间校验的 `ValueError`）。

**降级还要够快**：库不可达时一次 `entity_degrees` 实测 2.04 秒、一次 `neighbors`
2.04 秒，而一次图检索是 1 + 最多 4 条——十秒级的延迟已经超出"降级"的语义。所以
`search_graph` 进来先问 `graph_store.available()`（熔断状态，不连库），失败过一次
之后按指数退避跳过（30s → 60s → … 上限 300s），一次成功立刻清零。

## 已知边界

  - **只从 top-N 实体出发**（`MAX_ENTITIES`）：`neighbors` 的调用数是实体数，一次
    检索打四条变长路径查询是上限。查询里提到第五个以后的实体时，那条路这一轮不走。
  - **query 侧的简称不做**：query 写「发改委」而图里是「国家发展和改革委员会」时，
    子序列判定两向都不成立（名字比 query 长），所以命不中。要做得枚举 query 的子串
    去比 `_abbreviation_ratio`，复杂度 O(len(query)² × 实体数)，而且 `graph_resolve`
    的实测记录里抽字缩写（央行、双碳）本来就没合上——先不在这里重复那个缺口。
  - **`entity_degrees` 是 top-N 按度数**：一个只出现过一次的实体（度 1）在实体上千
    的图上可能进不了候选表。这与 `graph_resolve` 的候选源同一个取舍，理由也相同。
"""
from __future__ import annotations

import logging
import os
import re
from collections import Counter
from typing import Literal

from app.contracts.source import Source
from app.db.errors import DatabaseError
from app.knowledge import graph_store, library
from app.knowledge.graph_resolve import (
    GENERIC_TERMS,
    _identifier_key,
    _is_ordered_subsequence,
    _longest_common_run,
)
from app.knowledge.service import (
    CANDIDATE_FACTOR,
    RRF_K,
    EvidenceHit,
    SourceFilter,
    _dedupe_exact,
    _near_duplicate,
    _pick_ordered,
    filter_sources,
)

logger = logging.getLogger(__name__)

# 游走深度。2 跳是"跨文档长程关联"与"噪声"的分界：1 跳只是共现实体（文本检索
# 也找得到），3 跳开始大量经过泛称节点。`graph_store.MAX_HOPS` 是硬上限 5。
HOPS = 2

# 从库里取多少个实体名参与"query 里提到了谁"。**只有 `legacy` 模式用它**（见
# `ENTITY_MODE_ENV`）：`proper` 模式按名字精确查，不受这个上限约束。
# 与 `graph_resolve.DEFAULT_LIMIT` 同一个数、同一个取舍：按边数降序取前 N 个，边少的
# 合并/匹配价值低。
ENTITY_CANDIDATES = 500

# 一次检索最多从几个实体出发游走。每个实体一条变长路径查询，4 条是
# "覆盖 query 里提到的全部主要实体"与"不让一次请求多出四条 Cypher"之间的折中。
MAX_ENTITIES = 4

# 单个实体的路径上限。检索一次只拿几十条证据，`graph_store.MAX_LIMIT` 是硬上限 200。
PATH_LIMIT = 50

# 实体名最短字数。与 `graph_extract.MIN_NAME_CHARS` 同值：抽取层丢掉的东西，
# 检索层不该又把它当实体（那种名字一个 bigram 都凑不出，匹配上纯属巧合）。
MIN_ENTITY_CHARS = 2

# query → 实体名的匹配方式（`MINDMAP_GRAPH_ENTITY_MODE`）：
#
#   - `proper`（默认）：从 query 里切候选短语，**精确等于**图里的实体名。见
#     `query_terms` / `_rank_proper`。
#   - `legacy`：旧行为——把 `entity_degrees` 的前 500 个名字挨个判断"它是不是这句
#     话的子序列"。这条路的实测后果写在模块 docstring 的「为什么默认仍是 0」里：
#     一棵 50 字的中文问法里能命中的只有「导图」「agent」「pg」这一档泛称。
#
# 保留 `legacy` 不是为了兼容，是为了**可比**：两种口径要能在同一批 case 上并排量。
ENTITY_MODE_ENV = "MINDMAP_GRAPH_ENTITY_MODE"
ENTITY_MODE_PROPER = "proper"
ENTITY_MODE_LEGACY = "legacy"
ENTITY_MODES = (ENTITY_MODE_PROPER, ENTITY_MODE_LEGACY)

# 候选短语的最长字数。中文专名几乎都落在 6 字以内（再长的机构全称在问句里出现时，
# 它通常已经被缩写）；这个上限同时把"一条 50 字问法的 n-gram 数"从 O(n²) 按到 5n。
MAX_TERM_CHARS = 6

# 一次检索最多查多少个候选短语。实测 14 条跨文档问法平均 165 个、最多约 260 个，
# 400 是"再长的问题也不会溢出"与"一次 UNWIND 的索引查找量"之间的折中。
MAX_TERMS = 400

# 拉丁名字的最短字符数。**比中文的 `MIN_ENTITY_CHARS` 严一格**：两字符的拉丁缩写
# 在本项目的材料里全是泛称（`ai` / `pg` / `op` / `gen`），而它们恰好是旧口径下最常
# 被误命中的那几个；三字符开始才出现真术语（`rrf` / `sse` / `api`——`api` 仍是噪声，
# 由长度排序把它压到后面）。
MIN_LATIN_CHARS = 3

# 中文连续段与拉丁标识符的切分。拉丁那一侧保留 `.` `_` `-` `/` `:`：实体名里有
# `search_parent` / `neo4j 5.26` / `mindmap.ts` / `graph_ingest`，按空格与标点切会
# 把它们拆成两个都不在图里的碎片。**允许数字开头**：图里真有 `409` / `d4` / `2c2g`
# 这一档名字，而 `neo4j 5.26` 这种名字的第二个 token 是 `5.26`——把数字开头挡掉，
# 它就永远拼不出来。
_LATIN_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-/:]*")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")

# query 里的**类型线索**：用于消解"同名不同类"（「苹果」公司 vs 水果）。键是库里
# `graph_extract.ENTITY_TYPES` 的取值，值是这句话里出现就能指认该类型的词。
# 判据只用于**排序与降权**，不用于排除：线索是词表近似，而"图里这个名字确实有多个
# 类型"是事实——拿近似去删事实，正是本仓库反复拒绝的那类做法。
TYPE_HINTS: dict[str, tuple[str, ...]] = {
    "组织": ("公司", "集团", "机构", "管理局", "总局", "部门", "委员会", "办公室",
             "中心", "单位", "大学", "学院", "医院", "银行", "局", "部", "委", "办",
             "厅", "署", "室", "厂", "店"),
    "人物": ("先生", "女士", "教授", "经理", "主任", "董事", "总裁", "老师", "医生",
             "律师", "记者", "作家", "部长", "主席", "厂长", "总监"),
    "地点": ("位于", "省", "市", "县", "区", "国", "路", "街", "园区", "基地"),
    "事件": ("发布", "会议", "事故", "诉讼", "起诉", "招标", "验收"),
    "概念": ("理论", "方法", "算法", "协议", "标准", "规范", "模型", "框架", "机制"),
}


# 图命中的 `origin` 取值。字段在 `service.EvidenceHit` 上，这里是唯一的写入方。
ORIGIN_GRAPH: Literal["graph"] = "graph"


def _rrf(rank: int) -> float:
    """名次 → RRF 分。常数取 `service.RRF_K`，与文本路那套逐字相同。"""
    return 1.0 / (RRF_K + max(int(rank), 1))


#: 融合口径（`MINDMAP_GRAPH_FUSION`）。
#:
#:   - `legacy`：`fuse_hits` 原来的名次 RRF 竞争。图路名次从 1 起算、文本竞争者从
#:     `reserve+1` 起算，于是图命中无条件压过文本第 6 名之后的全部对手。
#:   - `admission`：图证据**不参与名次竞争**，只在"文本席位有空缺"的地方补或换。
#:
#: 默认 `legacy`：这一轮只做并排量，生产行为不变（与 `MINDMAP_GRAPH_SEARCH` 默认 0
#: 同一条纪律——没有正收益就不该让热路径多一种分支）。
FUSION_ENV = "MINDMAP_GRAPH_FUSION"
FUSION_LEGACY = "legacy"
FUSION_ADMISSION = "admission"
FUSION_MODES = (FUSION_LEGACY, FUSION_ADMISSION)

#: 准入分里"缺口"的权重。缺口按**该材料在文本 top-k 里已占几席**算：
#:
#:   - `0` 席 → `GAP_WEIGHT_FULL`：文本一条都没碰这份材料，图证据是唯一来源；
#:   - `1` 席 → `GAP_WEIGHT_HALF`：碰到了但只有一份证据，多一条能加厚；
#:   - `>= 2` 席 → `0`：这份材料已经被文本覆盖住，图证据**不准入**。
#:
#: 前两档是"缺口大小"的序（全缺比半缺更该补），第三档是准入闸门本身——它挡掉的正是
#: 上一轮测出来的那种情形：图证据挤掉文本第 6–10 名，换进来的东西没有任何一份材料
#: 是文本没覆盖的。这两个数是权重不是阈值：**够不够格由 `>= 2` 这个二值事实决定**，
#: 权重只决定多条候选之间谁先补。
GAP_WEIGHT_FULL = 1.0
GAP_WEIGHT_HALF = 0.4


def _fusion_mode() -> str:
    """当前融合口径（`MINDMAP_GRAPH_FUSION`，不认的值退回 `legacy`）。"""
    raw = (os.getenv(FUSION_ENV, "") or "").strip().lower()
    return raw if raw in FUSION_MODES else FUSION_LEGACY


def fusion_admission() -> bool:
    """调用方读一次就往下传的口径（与 `parent` 同一手法，见 `service._with_graph`）。

    在融合函数里自己再读一次环境变量，会让"同一次检索在开关翻转的瞬间换了判据"变成
    可能：文本路用一套、图路用另一套，输出无法归因。
    """
    return _fusion_mode() == FUSION_ADMISSION


def _entity_mode() -> str:
    """query→实体的匹配口径。不认识的值按默认走（写错开关不该让检索失败）。"""
    raw = (os.getenv(ENTITY_MODE_ENV, "") or "").strip().lower()
    return raw if raw in ENTITY_MODES else ENTITY_MODE_PROPER


def _mentions(name: str, query: str) -> bool:
    """query 里提没提到这个实体名。**`legacy` 口径**（见 `ENTITY_MODE_ENV`）。

    复用 `graph_resolve` 的两个现成判定，**不新写匹配逻辑**：

      - `_is_ordered_subsequence(name, query)`：名字按顺序出现在 query 里（可以跳字，
        不可乱序）。子序列而不是子串，是因为 query 是自然语言，实体名可能被"的职责"
        之类的字断开。
      - `2 * _longest_common_run(name, query) > len(name)`：名字里**超过一半**的字是
        **连着**的一整块。这一条挡"子序列巧合"——`谁准` 是 `谁来批准预算` 的子序列，
        但它不是一个实体，只是两个高频字碰巧按序出现。

        **这里比 `graph_resolve._abbreviation_ratio` 的第三闸（`2 * run >= len`）严
        一格**，因为两处判的是不同的东西：那里比两个**名字**（真简称总有一大块字连着，
        `董秘` 的「董」是一半，够用）；这里比"名字 vs 一句话"，而两个字的短名在
        `>=` 下只需要一个连续字就能过关——那正是巧合最密集的一档。实测：`谁准`
        在 `谁来批准预算` 上 `run == 1`，`>=` 放行、`>` 拒绝，而 `财务部` 的 `run == 3`
        两处都过。

    两道额外的前置闸：太短的名字（1 个字）与 `GENERIC_TERMS` 里的泛称（预算、流程、
    风险、数据…）。泛称在库里可能是个真节点（抽取层抽到过），但从它出发的两跳路径
    几乎必然连接两个无关的东西——**图的路由噪声正是从泛称节点长出来的**。

    **不用 `_abbreviation_ratio` 整体**：它的第二闸是 `len(短)/len(长) >= 0.4`，那是
    "两个名字谁是谁的缩写"的度量。拿 query 当长名时这条恒不成立（一个问题通常比
    实体名长得多），会把正常命中的实体全部挡掉。

    ★ **这条路真正的毛病不在判定形状，在方向**：它把图里的名字往 query 里塞，于是
    候选池就是 `entity_degrees` 的 top-500，而"这句话里的专名"未必在那个池子里（实测
    `search_parent` / `rrf` / `batchid` 分别排在第 518 / 516 / 737 名）。`proper` 口径
    反过来：从 query 切短语，问图里有没有。
    """
    if len(name) < MIN_ENTITY_CHARS:
        return False
    if name in GENERIC_TERMS:
        return False
    if not _is_ordered_subsequence(name, query):
        return False
    return 2 * _longest_common_run(name, query) > len(name)


def query_terms(query: str) -> list[str]:
    """从 query 里切出"可能是实体名"的候选短语（已归一化、去重，最多 `MAX_TERMS` 个）。

    两类来源，分开处理是因为它们的构词法不同：

      - **拉丁标识符**（`search_parent` / `neo4j 5.26` / `rrf`）：按 token 切，并把
        **相邻两个 token 用一个空格连起来**也当候选——库里的名字就是这样存的
        （`normalize_name` 只折叠空白、不删空格），而问句里「Neo4j 5.26」正好是两个
        token。两字符及以下的拉丁缩写直接丢掉（`ai` / `pg` / `op` / `gen`）。
      - **中文**：对每个连续汉字段取 2–`MAX_TERM_CHARS` 字的全部子串。中文没有分词
        依赖（见 `graph_store` 的「中文不拆词」），而实体名就是"材料里连着的那几个
        字"——用子串而不是分词，让"专名在句中被虚词断开"不妨碍匹配。超过
        `MAX_TERM_CHARS` 的长名（`国家市场监督管理总局`）不收：它出现在问句里时通常
        已经是简称，而按全称收会让 n-gram 的数量再涨一个量级。

    归一化交给 `graph_store.normalize_name`（全角折平、折叠空白、英文小写），与库里的
    存储形态**同一个函数**——两边各写一份归一化，迟早一处在 `ＡＢＣ` 上过得去、
    另一处过不去。

    这不产生"实体"，只是候选：图里没有就等于没命中（`_name_index`）。
    """
    question = query or ""
    if not question.strip():
        return []
    seen: set[str] = set()
    terms: list[str] = []

    def add(raw: str) -> None:
        key = graph_store.normalize_name(raw)
        if len(key) < MIN_ENTITY_CHARS or key in seen:
            return
        if _identifier_key(key) is not None and len(key) < MIN_LATIN_CHARS:
            return
        seen.add(key)
        terms.append(key)

    tokens = _LATIN_TOKEN.findall(question)
    for index, token in enumerate(tokens):
        add(token)
        if index + 1 < len(tokens):
            add(f"{token} {tokens[index + 1]}")
    for segment in _CJK_RUN.findall(question):
        limit = min(len(segment), MAX_TERM_CHARS)
        for length in range(MIN_ENTITY_CHARS, limit + 1):
            for start in range(0, len(segment) - length + 1):
                add(segment[start:start + length])
                if len(terms) >= MAX_TERMS:
                    return terms
    return terms


def _name_index(terms: list[str]) -> dict[str, tuple[int, tuple[str, ...]]]:
    """候选短语 → 图里真实存在的那些名字的 `(度数, 类型)`。

    `graph_store.existing_names` 一次 `UNWIND`（走 `(name, type)` 索引前缀，**不受
    top-N 限制**）。它读不到库（没配 / 刚失败）时返回空，这里再退回 `entity_degrees`
    的枚举加精确匹配：那条路只能看见度数前 `ENTITY_CANDIDATES` 个名字，但"能不能用图"
    不该因为一次读失败而变——两种失败在 `graph_store` 的读接口里本来就被折成同一个
    空值（见那个模块 docstring 的「写与读的降级不对称」）。
    """
    if not terms:
        return {}
    try:
        found = graph_store.existing_names(terms)
    except (DatabaseError, OSError) as exc:
        logger.debug("图实体精确查询失败，退回按度数枚举：%s", type(exc).__name__)
        found = {}
    if found:
        return found
    wanted = set(terms)
    return {name: (degree, ())
            for name, degree in graph_store.entity_degrees(limit=ENTITY_CANDIDATES)
            if name in wanted}


def _type_clues(query: str) -> set[str]:
    """query 里出现过的类型线索（「公司」「教授」→ 组织 / 人物）。

    只用来给"同名不同类"定排序权重（见 `_rank_proper`），不排除任何名字：「苹果」在
    这份材料里到底是公司还是水果，靠一张词表猜是错误的来源；而"这个名字有歧义"是
    事实。所以歧义名保留，只在还有别的候选时沉到最后。
    """
    return {kind for kind, words in TYPE_HINTS.items()
            if any(word in query for word in words)}


def _rank_proper(index: dict[str, tuple[int, tuple[str, ...]]],
                 query: str) -> list[str]:
    """把"图里真有、且这句话里出现了"的名字排成专名优先的顺序。

    四道闸，每一道挡一类实测噪声（本机图上是 4016 个实体名、3210 个带边实体）：

      1. **泛称与太短**：`GENERIC_TERMS` 里的词（预算/流程/数据…），以及两字符的拉丁
         缩写（`ai` / `pg` / `op` / `gen`——它们在旧口径下是最常被误命中的几个）。
         中文两字名**不排除**：`中国` / `欧盟` / `关羽` 都是真专名，用长度一刀切会把
         它们一起切掉；它们由下面的长度排序自然沉底。
      2. **长名覆盖短名**：命中的 `检索` / `向量` 是 `向量检索` 的子串时丢掉短的。
         同一句里这两个词指同一个东西，而长名给出的两跳邻域才是那句问句要的那一块。
      3. **歧义降权**：同名多类型（`types` 两种以上）且 query 里的类型线索指不明时
         排到最后——它仍然参选（`neighbors` 是名字级的，无从按类型走），只是不占前
         `MAX_ENTITIES` 个席位。
      4. **长度优先，度数其次，名字兜底**：长度是"具体程度"的代理
         （`candidaterevision` 比 `候选` 具体得多），度数是"这个名字在图上有多中心"，
         最后一项只为确定性——同一个 query 跑三次必须给出同一个顺序。

    排序键是全序，所以同一张图、同一个 query 的结果逐次相同；确定性从这里一直传到
    `_evidence_blocks` 的排序键。
    """
    clues = _type_clues(query)
    ranked: list[tuple[bool, int, int, str]] = []
    for name, (degree, types) in index.items():
        if len(name) < MIN_ENTITY_CHARS:
            continue
        if name in GENERIC_TERMS:
            continue
        key = _identifier_key(name)
        if key is not None and len(key) < MIN_LATIN_CHARS:
            continue
        ambiguous = len(types) > 1 and not (set(types) & clues)
        ranked.append((ambiguous, -len(name), -int(degree), name))
    ranked.sort()
    ordered = [item[3] for item in ranked]
    # 长名覆盖短名。只在**同一批命中**里比：库里别的名字与该不该用这个名字无关。
    return [name for name in ordered
            if not any(name != other and name in other for other in ordered)]


def _generic_entities(question: str) -> list[str]:
    """`legacy` 口径：图里 top-N 度数名字里，哪些"像"是这句话的子序列。"""
    names: list[str] = []
    for name, _degree in graph_store.entity_degrees(limit=ENTITY_CANDIDATES):
        if _mentions(name, question):
            names.append(name)
            if len(names) >= MAX_ENTITIES:
                break
    return names


def entities_in_query(query: str) -> list[str]:
    """query 里提到的、图里确实存在的实体名（专名优先，最多 `MAX_ENTITIES` 个）。

    `proper` 口径（默认）：`query_terms` 切候选短语 → `graph_store.existing_names` 精确
    查图 → `_rank_proper` 排序。**一个专名都没命中就返回 `[]`**，不回退泛称：回退等于
    把"图里恰好有『导图』这个节点"当成"这句话在问这张图"。实测旧口径下 71 条图命中里
    落在标注区间的是 **0 条**，而它们照样占掉融合的席位（`fuse_hits` 的竞争者段），
    所以"宁可空"不是保守，是这一轮量出来的结论。

    `legacy` 口径（`MINDMAP_GRAPH_ENTITY_MODE=legacy`）：旧行为——把 `entity_degrees`
    的前 500 个名字挨个判断"它是不是这句话的子序列"。保留它是为了让两种口径能在同一
    批 case 上并排量（见 `docs/GRAPH-ENTITY-MATCH.md`）。

    别名自然包含在内：两个口径都按名字聚合、不区分主名与别名，而
    `graph_store.neighbors` 起点会换成整个别名组（`_alias_group`），所以从别名问、
    从主名问拿到的是同一批路径。
    """
    question = (query or "").strip()
    if not question:
        return []
    if _entity_mode() == ENTITY_MODE_LEGACY:
        return _generic_entities(question)
    index = _name_index(query_terms(question))
    if not index:
        logger.debug("图检索：query 没有精确命中任何图实体")
        return []
    return _rank_proper(index, question)[:MAX_ENTITIES]


def _evidence_blocks(paths) -> list[tuple[str, int, int]]:
    """把多条路径展开成去重的块列表，**最短跳数优先**，同跳数按 `(id, start, end)`。

    展开的粒度是**边**，不是路径：一条两跳路径贡献两个块，各自独立成一条命中
    （禁止拼接、禁止包络，见模块 docstring）。

    同一个块被多条路径走到时只保留**最短**的那次（`hops` 越小，它离 query 里的实体
    越近）；这既是"同一个块只投一票"，也让排名不受路径枚举顺序影响。
    """
    best: dict[tuple[str, int, int], int] = {}
    for path in paths:
        hops = path.hops
        for triple in path.evidence:
            try:
                key = (str(triple[0]), int(triple[1]), int(triple[2]))
            except (TypeError, ValueError, IndexError):
                # `GraphPath.evidence` 的形状由 `graph_store._parse_path` 保证，这里是
                # 防御：手工构造的路径（测试或将来的旁路）不该让整次检索抛。
                logger.warning("图证据三元组格式异常，跳过一条")
                continue
            known = best.get(key)
            if known is None or hops < known:
                best[key] = hops
    ordered = sorted(best.items(),
                     key=lambda item: (item[1], item[0][0], item[0][1], item[0][2]))
    return [key for key, _hops in ordered]


class _Resolver:
    """把边上的 `source_id` 落到一个能切正文的 `Source`（见模块 docstring 的两个 id 空间）。

    逐个 `library.load` 的开销要摊掉：一次检索里同一条路径的两条边常常指向同一份
    材料，而 `load` 读的是整份正文。所以按 id 缓存一次调用内的结果。
    """

    def __init__(self, sources: list[Source], filters: SourceFilter | None) -> None:
        self._by_id = {source.id: source for source in sources}
        # 正文字节相同 ⇒ 偏移可互换。哈希只用来**归一 id**，不用来判过期
        # （见模块 docstring 的「版本一致性」）。
        self._by_hash: dict[str, Source] = {}
        for source in sources:
            digest = library.content_hash(source.text or "")
            self._by_hash.setdefault(digest, source)
        self._filters = filters
        self._loaded: dict[str, Source | None] = {}

    def resolve(self, source_id: str) -> Source | None:
        if source_id in self._by_id:
            return self._by_id[source_id]
        if source_id in self._loaded:
            return self._loaded[source_id]
        source = self._load(source_id)
        self._loaded[source_id] = source
        return source

    def _load(self, source_id: str) -> Source | None:
        try:
            stored = library.load(source_id)
        except (DatabaseError, OSError) as exc:
            # 库不可用是一种"这批证据拿不到"，不是"整次检索失败"。
            logger.warning("图证据的来源读取失败：%s", type(exc).__name__)
            return None
        if stored is None:
            # 被 `prune` 掉了（或这个 id 从来不在库里）。丢掉该条证据，不回退。
            logger.debug("图证据的来源已不在库里，丢弃")
            return None
        if self._filters is not None and not filter_sources([stored], self._filters):
            # 过滤条件作用在**元数据**上，从库里捞出来的来源也要过这一关：图不是
            # 绕过 `filters` 的后门。
            logger.debug("图证据的来源被过滤条件排除")
            return None
        digest = library.content_hash(stored.text or "")
        return self._by_hash.get(digest, stored)


def _hit_of(source: Source, start: int, end: int, *, rank: int) -> EvidenceHit | None:
    """一条块 → 一条 `EvidenceHit`。区间不合法或切出空白就返回 `None`。

    `quote` 严格取 `text[start:end]`（码点切片，与 `EvidenceHit` 的 `start`/`end` 同
    口径）：这是整条图路唯一被允许产出引文的地方，也是"逐字校验能成立"的原因。
    """
    text = source.text or ""
    if not (0 <= start < end <= len(text)):
        logger.debug("图证据区间越界，丢弃：%d–%d / %d 字", start, end, len(text))
        return None
    quote = text[start:end]
    if not quote.strip():
        logger.debug("图证据切出空白，丢弃：%d–%d", start, end)
        return None
    return EvidenceHit(
        source_id=source.id,
        start=start,
        end=end,
        quote=quote,
        score=round(_rrf(rank), 6),
        # 图命中没有词法分也没有向量分：`None` 是"这条根本没走那一路"，
        # 而 0.0 会被读成"走了但得了 0 分"。
        score_bm25=None,
        score_vector=None,
        # `method` 的语义是"哪条路支撑"，这里是纯图路——沿用兼容值 `lexical`，
        # 见 `docs/RAG-DECISIONS.md` 第 11 节的代价第 4 条（`method` 表达不了图）。
        # "这条来自图"由 `origin` 表达，不污染 `method`。
        method="lexical",
        origin=ORIGIN_GRAPH,
    )


def search_graph(
    sources: list[Source], query: str, top_k: int, *,
    filters: SourceFilter | None = None,
) -> list[EvidenceHit]:
    """query 里的实体在图上的两跳邻居，展开成**块级**证据，按最短跳数排序。

    返回最多 `top_k` 条，每条一个连续区间；`score` 是它在**图路内**的 RRF 分
    （`1/(60+名次)`），`score_bm25` / `score_vector` 恒为 `None`，`origin="graph"`。

    `filters` 在**游走之前**作用于入参来源（与 `search_parent` 同一条约定：被筛掉的
    来源不参与任何计算），并且在从库里捞证据来源时**再过一遍**——图不是绕过过滤的
    后门。

    任何一步拿不到东西都返回 `[]`（图没配、没实体命中、没有路径、全部区间不合法），
    与"这两份材料确实无关"同形：调用方看到空就退回纯文本检索，不需要第二个分支。
    """
    if top_k <= 0:
        return []
    question = (query or "").strip()
    if not question:
        return []
    if not graph_store.available():
        # 刚连失败过一次（见 `graph_store.available` 的「可用性熔断」）。这里必须提前
        # 返回：实测库不可达时 `entity_degrees` 2.04 秒、`neighbors` 2.04 秒，一次图
        # 检索（1 + 最多 4 条）就是十秒——那不算降级，算让检索不可用。
        logger.debug("图检索跳过：图存储刚失败过，处于冷却期")
        return []

    pool = list(sources)
    if filters is not None:
        pool = filter_sources(pool, filters)

    names = entities_in_query(question)
    if not names:
        logger.debug("图检索：query 没有命中任何图实体")
        return []

    paths = []
    for name in names:
        paths.extend(graph_store.neighbors(name, hops=HOPS, limit=PATH_LIMIT))
    if not paths:
        return []
    logger.debug("图检索：实体 %d 个 / 路径 %d 条", len(names), len(paths))

    resolver = _Resolver(pool, filters)
    hits: list[EvidenceHit] = []
    for source_id, start, end in _evidence_blocks(paths):
        source = resolver.resolve(source_id)
        if source is None:
            continue
        hit = _hit_of(source, start, end, rank=len(hits) + 1)
        if hit is None:
            continue
        hits.append(hit)
        if len(hits) >= top_k:
            break
    return hits


def _dedupe(hits: list[EvidenceHit]) -> list[EvidenceHit]:
    """按 `(source_id, start, end)` 去重，保留第一次出现（= 名次最高的那次）。

    "同一个块只投一票"的最后一处闸：`search_graph` 已经按三元组去过重，但调用方
    （测试、将来的旁路）可能直接递一批带重复的命中进来。
    """
    seen: set[tuple[str, int, int]] = set()
    kept: list[EvidenceHit] = []
    for hit in hits:
        key = (hit.source_id, hit.start, hit.end)
        if key in seen:
            continue
        seen.add(key)
        kept.append(hit)
    return kept


def fuse_hits(
    text_hits: list[EvidenceHit], graph_hits: list[EvidenceHit], top_k: int, *,
    parent: bool = False, admission: bool = False,
) -> list[EvidenceHit]:
    """把文本路与图路的命中融合。两套口径，由 `admission` 选（默认 `legacy`）。

    ### `admission=False`：名次 RRF 竞争（原来的行为，逐字节不变）

    结构与 `service._merge_batches`（本次请求的那批 vs 库那批）逐条同构，理由也相同：

      - `reserve = ceil(top_k/2)` 条文本命中先占位。没有这一层时，图路的四条桥接
        证据各贡献一个 `1/61`，会把文本路的第 1 名顶到第 5 名——而文本路才是这次
        检索的主证据，图只在"文本找不到"的地方补。
      - 其余名额由两路按 RRF 分竞争；同分时短块优先，再按 `(source_id, start)` 定序
        ——**排序必须是全序**，否则同一批输入在不同进程里可能给出不同的顺序。
      - 返回的 `score` 一律是 RRF 分：两条路的原始分不可比（文本路是 BM25/余弦，
        随本次切出的块集合变；图路根本没有分数）。`score_bm25` / `score_vector`
        保留各自原值，它们回答的是"这条在它自己那路里怎么被打出来的"。

    ### `admission=True`：图证据只在缺口上补位（`MINDMAP_GRAPH_FUSION=admission`）

    这条口径来自**名次不可比的实测**：图路的名次是"图路内部按跳数排出来的位次"，
    文本路的名次是"两路竞争之后的位置"，把两个名次直接塞进同一个 `1/(60+名次)`
    里，等于给图路的第 1 名发了一张 `1/61` 的票——它压过文本第 6 名（`1/66`），
    于是图命中只要够 5 条就无条件占满剩余席位（见 `docs/GRAPH-ENTITY-MATCH.md`
    第四节的 79/14 条）。对称化名次之后又变成一条都进不了 top-10。两条路都不对，
    因为问题不在名次上，在**"图证据该竞争什么"**上。

    准入口径把这件事换成一个结构问题：图证据要竞争的不是"第几名"，而是
    **"文本 top-k 里还空着的缺口"**（`_admission_score` + `_gap_weight`）：

      - 缺口 = 该条图命中所在材料在文本 top-k 里占了几席：`0` 全缺、`1` 半缺、
        `>=2` 不算缺口（**不准入**）。
      - 准入分 = `缺口的权重 × 1/(RRF_K + 图内名次)`。图内名次已经是"跳数优先"的
        排序位（`_evidence_blocks` 干的），所以这一项就是"图路自己给的置信"。这个分
        只**排序**，不设阈值——够不够格由缺口那一档的二值事实决定。
      - 席位不够时换掉的是**重复席**（该材料还有第二席的末位），不是任意一条：
        "以重复换空缺"。保底段（前 `ceil(top_k/2)` 名）永远不动，所以 `recall@1/3/5`
        与纯文本路逐位相同——"没把前排弄坏"是可验证的，不是承诺。
      - 文本路本身不足 `top_k` 条时直接补足（`admission` 口径下"图兜底"那一半）。

    `graph_hits` **为空时两套口径都原样返回** `text_hits[:top_k]`：开关关着、图不可
    用、图里没实体命中，三种情况在输出上必须与"没接图"逐字段相同——这是接线本身
    唯一的回归契约，由 `tests/test_graph_search.py` 钉着。

    `parent` 决定**文本路内部的去重判据**，由调用方按
    `MINDMAP_PARENT_RETRIEVAL` 给出：

      - `parent=False`（块坐标）：沿用 `_pick_ordered` 的重叠率筛。同一份证据被切成
        两块时，那里确实要去重。
      - `parent=True`（父块坐标）：文本路内部按 `(source_id, start, end)` 全等去重。
        父块之间的重叠来自切块器的句首吸附（`_overlap_start`），不是重复证据；按
        重叠率筛会把两个**不同**父块判成重复，静默少给一条。**图块与已选条目之间
        仍按重叠率筛**——那是两条路对同一段原文各捞了一次，重叠就是重复。

    ⚠ `score` 是名次倒数而排序是"保底段 + 竞争段"，所以**分数不单调**：保底段最后
    一条的分可能低于竞争段第一条。与 `_merge_batches` 同一条告警——`score` 只用于
    同一次检索内比较大小，不要拿它反推名次。

    不跑 `_fuse` 重筛（见模块 docstring）：图块进融合只带名次。这里也不做词法/向量
    打分的任何调用。
    """
    if top_k <= 0:
        return []
    graph = _dedupe(graph_hits)
    if not graph:
        return list(text_hits[:top_k])
    if not text_hits:
        return [
            hit.model_copy(update={"score": round(_rrf(rank), 6)})
            for rank, hit in enumerate(graph[:top_k], 1)
        ]
    if admission:
        return _fuse_admission(text_hits, graph, top_k, parent=parent)

    reserve = min(max(1, (top_k + 1) // 2), len(text_hits))
    kept = list(text_hits[:reserve])

    # 第三项标出"这条来自图路"：两路的去重判据在父块坐标上不同（见 docstring）。
    contenders: list[tuple[float, EvidenceHit, bool]] = []
    for rank, hit in enumerate(text_hits[reserve:], reserve + 1):
        contenders.append((_rrf(rank), hit, False))
    for rank, hit in enumerate(graph, 1):
        contenders.append((_rrf(rank), hit, True))
    contenders.sort(key=lambda item: (-item[0], item[1].end - item[1].start,
                                      item[1].source_id, item[1].start))

    fused: list[EvidenceHit] = [
        hit.model_copy(update={"score": round(_rrf(rank), 6)})
        for rank, hit in enumerate(kept, 1)
    ]
    if not parent:
        for score, hit, _from_graph in contenders:
            fused.append(hit.model_copy(update={"score": round(score, 6)}))
        # `_pick_ordered` 不排序（顺序就是保底段在前），只做近重复筛与截断。
        return _pick_ordered(fused, top_k)

    picked = _dedupe_exact(fused, top_k)
    seen = {(hit.source_id, hit.start, hit.end) for hit in picked}
    for score, hit, from_graph in contenders:
        if from_graph:
            # 跨路重叠是同一份证据被两条路各捞了一次 → 仍然按重叠率筛。
            if any(_near_duplicate(hit, chosen) for chosen in picked):
                continue
        else:
            key = (hit.source_id, hit.start, hit.end)
            if key in seen:
                continue
            seen.add(key)
        picked.append(hit.model_copy(update={"score": round(score, 6)}))
        if len(picked) >= top_k:
            break
    return picked


def _gap_weight(seats: int) -> float:
    """该材料在文本 top-k 里已占几席 → 缺口权重（见 `GAP_WEIGHT_FULL`）。"""
    if seats <= 0:
        return GAP_WEIGHT_FULL
    if seats == 1:
        return GAP_WEIGHT_HALF
    return 0.0


def _admission_score(seats: int, graph_rank: int) -> float:
    """准入分 = 缺口权重 × 图路置信（`1/(RRF_K + 图内名次)`）。

    `graph_rank` 是图路自己的位次，而图路的位次是**跳数优先**排出来的
    （`_evidence_blocks`：跳数少在前，同跳数按 `(source_id, start, end)`）——所以这一项
    就是"这条证据离 query 里的实体有多近"的单调代理，不需要再另造一个距离。

    返回 `0` 就是"不准入"（该材料已被文本占到 2 席以上）。**这个分只排序，不设阈值**：
    够不够格由缺口那一档的二值事实决定，分数只在"多处缺口同时出现时先补哪一处"上有
    意义——这正是"别为了指标好看调参"的那条纪律。
    """
    return _gap_weight(seats) * _rrf(graph_rank)


def _seat_to_give_up(
    selected: list[EvidenceHit], seats: Counter[str], floor: int,
) -> int | None:
    """找一条可以安全换掉的席位：所在材料还有第二席，且不在保底段。

    从末尾往前找（末尾那席是本次检索里最弱的一条，换它的破坏面最小），并且要求该席
    所在材料在已选集合里 **≥ 2 席**——换掉它不会让任何一份材料从"被文本覆盖"退回
    "没被覆盖"。两条合起来就是"以重复换空缺"。

    返回 `None` 表示没有这样的席位：此时**宁可让图证据落榜，也不挤掉唯一那一席**。
    上一轮的负收益正是从这里来的——图证据换掉的往往是某份材料的唯一命中。
    """
    for index in range(len(selected) - 1, floor - 1, -1):
        if seats.get(selected[index].source_id, 0) >= 2:
            return index
    return None


def _fuse_admission(
    text_hits: list[EvidenceHit], graph: list[EvidenceHit], top_k: int, *,
    parent: bool = False,
) -> list[EvidenceHit]:
    """准入融合：文本 top-k 原样占位，图证据只在"缺口 + 重复席"上补或换。

    每一步都按当前席位分布重算缺口分（同一份材料被补进一条之后，它的缺口就少一格，
    第二条候选的分随之下降），所以不存在"一口气把某个缺口塞满"。

    `parent` 只影响跨路去重之外的语义：这里不重排、不重筛文本命中（顺序即名次），
    父块与块坐标的差别在文本路进融合之前就已经定了（见 `fuse_hits` 的 `parent`）。
    `parent` 保留在签名里是为了与 `fuse_hits` 同一个调用形状，同时把"跨路重叠仍按
    重叠率筛"这条判据写明：两条路对同一段原文各捞了一次，父块坐标上也还是重复。
    """
    floor = min(max(1, (top_k + 1) // 2), top_k)
    selected = list(text_hits[:top_k])
    seats: Counter[str] = Counter(hit.source_id for hit in selected)
    covered = 0  # 准入动作的计数，收尾一条 debug 里报——它是"这次融合到底做了什么"的唯一读数
    blocked: set[int] = set()  # 因"该材料已被文本占到 2 席以上"被拒的图候选

    taken: set[int] = set()
    while True:
        best: tuple[tuple[float, int, str, int], int, EvidenceHit] | None = None
        for index, hit in enumerate(graph):
            if index in taken:
                continue
            score = _admission_score(seats.get(hit.source_id, 0), index + 1)
            if score <= 0:
                blocked.add(index)
                continue
            if any(_near_duplicate(hit, chosen) for chosen in selected):
                # 两条路对同一段原文各捞了一次：不是新证据，占席位也没意义。
                continue
            key = (-score, hit.start, hit.source_id, hit.end)
            if best is None or key < best[0]:
                best = (key, index, hit)
        if best is None:
            break
        _, index, hit = best
        if len(selected) < top_k:
            selected.append(hit)
            seats[hit.source_id] += 1
            taken.add(index)
            covered += 1
            continue
        victim = _seat_to_give_up(selected, seats, floor)
        if victim is None:
            break
        seats[selected[victim].source_id] -= 1
        selected[victim] = hit
        seats[hit.source_id] += 1
        taken.add(index)
        covered += 1

    logger.debug("准入融合：图候选 %d 条 → 准入 %d 条（缺口不足被拒 %d 条），"
                 "文本席 %d → 结果 %d", len(graph), covered, len(blocked - taken),
                 len(text_hits[:top_k]), len(selected))
    return [
        hit.model_copy(update={"score": round(_rrf(rank), 6)})
        for rank, hit in enumerate(selected, 1)
    ]


# 扩池倍数从 `service` 借常量：图路的候选池与文本路同一个放大规则，两处各写一份
# 迟早会有一处"图取 2 倍、文本取 3 倍"的不一致，而那种不一致没有信号。
POOL_FACTOR = CANDIDATE_FACTOR


def graph_pool(top_k: int) -> int:
    """`search_graph` 该取多少条候选（给融合留竞争者）。与文本路的池子同口径。"""
    return max(int(top_k) * POOL_FACTOR, int(top_k))
