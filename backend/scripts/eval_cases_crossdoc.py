"""跨文档测试集：每条问法都要两份以上材料才能答完。

## 为什么另起一套

`eval_cases_manual.py` 那 28 条里有 26 条只指向**一份**材料（另外 2 条是同一份材料
里的两章）。那个形状测不出图检索的价值：单文档问答里，文本检索（BM25 + 向量）只要
命中那一章就够了，图能补的东西本来就不在这条赛道上。图的唯一卖点是**跨文档桥接**
——问的人手里没有任何一段原文，答案分散在两份材料的两个位置，而这两份材料之间只靠
一个共享的实体连起来。所以这一套把「必须跨文档」写成硬约束：每条 `targets` 至少
两份**不同**材料，一份都不够。

## 与 manual 套共用同一套标注纪律

区间写在**章节前缀**上（唯一匹配），`focus` 是可选锚点（全文唯一、落在该章内、向后
取 `FOCUS_CHARS` 字）。已标注章节的正文一改（`MANUAL_SOURCE_HASHES` 变）这里与
manual 套一起报错——两套钉的是同一批正文，不能一套报错一套静默跑；只追加变更记录、
改没人标注的小节不报错，因为指纹只覆盖两套 case 标注过的章节。

## 词面重合：挡「抄材料」的那道闸

`overlap_ratio` 直接复用 `eval_cases_manual`（query 的中文 bigram 有多少逐字出现在
**目标区间**里，不含全文）。均值落在 `OVERLAP_MEAN_RANGE`（30%–50%），与 manual 套
同一区间、同一个理由：抄来的问法必然 >60%，纯噪声问法 <30% 且失去「人真的会这么问」
这个前提。

**跨文档套有一条 manual 套没有的天然劣势**：一条 query 要同时贴近两份不同材料的
用词，天然比单文档问法更难凑出高重合。反过来也意味着写的时候要刻意留一两个术语，
否则均值会掉到 30% 以下——那是「问得太虚」，不是「问得好」。

## 为什么问法里可以出现文件名

真实用户读过材料，会用「AGENT_PLAN 里那三阶段」这种指代——这是**人**的用法，不是给
检索器定制的写法。所以这里允许出现文件名与材料里的术语，但不许出现「第 2 节第 3 段」
这种只有标注者才知道的坐标：那种问法等于把答案位置编进 query，测出来的不是检索能力。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

# `scripts/` 不是包，而这两个函数（`query_terms` / `overlap_ratio`）的口径必须与
# manual 套**逐字相同**：两套的重合度数字要能并排放进同一张表，各写一份必然分叉。
sys.path.insert(0, str(Path(__file__).resolve().parent))

import eval_cases_manual as manual_cases  # noqa: E402

FOCUS_CHARS = manual_cases.FOCUS_CHARS
"""`passage` 粒度下 relevant 的长度，与 manual 套同值（320 字）。

同值的理由不是省事：命中判据是「交集 ≥ 命中块长度的 20%」，父块 450–700 字，320 字
的标注段能达到 46%，够窄又可达。换个数字就得重新算这条可达性。
"""

OVERLAP_MEAN_RANGE = manual_cases.OVERLAP_MEAN_RANGE
"""全体 query 的 `overlap_ratio` 均值区间（30%–50%），与 manual 套同一道闸。"""

MAX_OVERLAP = 0.50
"""任何单条超过这个数就是在抄材料。测试里按它挡，不看档位。"""


CROSSDOC_SOURCE_HASHES: dict[str, str] = dict(manual_cases.MANUAL_SOURCE_HASHES)
"""四份材料**已标注章节正文**的 `sha256`（口径见 `eval_cases_manual.MANUAL_SOURCE_HASHES`）。与 manual 套共用一张表：两套标的是同一批正文。"""


@dataclass(frozen=True)
class CrossTarget:
    """一条 case 在**某一份材料**上的标注：章节前缀 + 可选锚点。

    没有距离档：跨文档套的难度不靠「离原话多远」分层（两份材料一起拉低了重合度，分档
    会变成「两份都远 / 一份近一份远」这种没法解释的格子），只有一条硬约束——每条的
    `targets` 至少两份不同材料。
    """

    material: str
    section: str
    focus: str | None = None
    chars: int = FOCUS_CHARS


@dataclass(frozen=True)
class CrossDocCase:
    """一条跨文档问法。

    `why` 回答的不是「为什么难」，而是**为什么必须跨文档**：哪一半信息在哪一份材料
    里、单看一份会缺什么。这一栏是给人工复核用的——它写不出来，说明这条 case 其实
    是单文档的，该退回 manual 套。
    """

    query: str
    targets: tuple[CrossTarget, ...]
    why: str


# ---------------------------------------------------------------- 50 条跨文档问法
#
# 前 14 条是首发那批（2026-11-21），后 36 条是扩容（2026-11-30）：14 条上一格只值
# 1/14 = 7.1pp，`full_bridge` 差一条就是 7.1pp，"B = D 打平"落在不到一条问法上，
# 足以让结论停在"量不出来"。扩到 50 条后一条 = 2.0pp，同一批读数才有分辨力。
# 扩容按桥接类型分（见下），每类至少三条：同一形状的 40 条也只解释得了那一种形状。
#
# 材料路径用全路径，与 `evaluate_retrieval.DEFAULT_MATERIALS` 的 ref 同形：
#   P=docs/PLAN.md  A=docs/AGENT_PLAN.md  R=docs/RAG-DECISIONS.md  X=docs/ARCHITECTURE.md

CASES: tuple[CrossDocCase, ...] = (
    # 1 周验收门（只写了「逐节点长出」）↔ 帧序与终态规则
    CrossDocCase(
        query="第一周要演示浏览器里输入一句话、导图一格一格长出来，那这套流式事件到底按什么顺序发、"
              "最后怎么算真的结束",
        targets=(
            CrossTarget("docs/PLAN.md", "4 四周里程碑"),
            CrossTarget("docs/AGENT_PLAN.md", "SSE 与前端通道"),
        ),
        why="周验收门只说「逐节点长出导图」，帧的种类、顺序与「必须有 done 才算成功」的终态规则"
            "全在 agent 计划里；只看前者不知道要实现什么协议，只看后者不知道这是哪一周的门。",
    ),
    # 2 两个窗口保存冲突（验收门）↔ 候选版本号与保存版本号是两套
    CrossDocCase(
        query="两个窗口改同一张图，后保存的那个会弹版本冲突，这个冲突用的版本号和接受候选时比的"
              "那个计数是同一个吗",
        targets=(
            CrossTarget("docs/PLAN.md", "4 四周里程碑",
                        focus="同一导图在另一窗口打开后保存会提示版本冲突"),
            CrossTarget("docs/AGENT_PLAN.md", "真相、会话与编辑同步"),
        ),
        why="「另一窗口保存提示 409」是 W2 的验收门，而「MapRecord.version 只在保存成功后 +1、"
            "candidateRevision 与 batchId 永不作为数据库版本」只在 agent 计划里；两份各写一半。",
    ),
    # 3 公网 IP 上能不能录音
    CrossDocCase(
        query="现场用 IP:8080 打开页面要录音，浏览器会不会因为不是安全上下文就不给麦克风",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "安全与部署边界"),
            CrossTarget("docs/PLAN.md", "4 四周里程碑"),
        ),
        why="安全上下文（HTTPS 或 localhost 才给 mediaDevices）写在架构文档的部署边界里，"
            "而「W1 只上 IP:8080、不做 TLS、域名推到 W3」写在周排期里；合起来才知道哪一周录音能用。",
    ),
    # 4 规划里的 pgvector ↔ 真实的混合检索
    CrossDocCase(
        query="申报里写 pgvector 做向量检索，实际那一路走的是混合检索里的 BM25 加向量吗，两路用 RRF 怎么合",
        targets=(
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
            CrossTarget("docs/RAG-DECISIONS.md", "1 已经落地的两件事"),
        ),
        why="pgvector 是范围表里的规划（F13），实际实现是 text-embedding-v3 走 MaaS 端点 + "
            "BM25 + RRF k=60；规划与落地分处两份材料，任一份都答不全「到底用了什么」。",
    ),
    # 5 四阶段代理 ↔ 自写工具循环
    CrossDocCase(
        query="申报里承诺的四阶段可见 AI 代理，为什么最后变成后端自己写的工具循环，取舍在哪",
        targets=(
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
            CrossTarget("docs/AGENT_PLAN.md", "循环位置与框架取舍"),
        ),
        why="四阶段可见是范围表 L2 的承诺（F02），而「自写循环 + 三方案取舍表」在 agent 计划里；"
            "改口的理由与代价只有后者写了，前者还留着旧说法。",
    ),
    # 6 agent 的检索工具属于哪种形态
    CrossDocCase(
        query="agent 那个检索工具只翻这次带进来的材料，它到底算哪种检索，能不能当准确性的答案",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "四个工具及复用边界"),
            CrossTarget("docs/RAG-DECISIONS.md", "4 三种检索形态，别混着谈"),
        ),
        why="工具边界（top_k 1–5、只查本轮附件、无 embedding）在 agent 计划，三种形态的定义与"
            "「申报书 3.3.1 要的是扩展型」在 RAG 记录里；两份合起来才能判它属于哪一类。",
    ),
    # 7 2C2G 上再塞一个图库
    CrossDocCase(
        query="2C2G 的机器上再常驻一个图数据库，按当时实测要吃多少内存，预算表还留得下吗",
        targets=(
            CrossTarget("docs/PLAN.md", "3 技术架构定稿"),
            CrossTarget("docs/RAG-DECISIONS.md", "8 图存储选型：Neo4j 还是 SQLite"),
        ),
        why="各容器常驻估算（合计 ≈790MB、余 1.2GB）在 PLAN 第 3 节，Neo4j 五档堆配置的启动与"
            "常驻实测在 RAG 第 8 节；两个数不在同一份材料里，任何一份都算不出「还剩多少」。",
    ),
    # 8 架构图上的 PostgreSQL 为什么还没上
    CrossDocCase(
        query="架构图里画着 PostgreSQL，为什么到现在还是 SQLite 单文件，迁移到底卡在哪",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "模块边界"),
            CrossTarget("docs/PLAN.md", "11 决策记录（Q26–Q36）"),
        ),
        why="模块边界写的是「当前 SQLite、后续 PostgreSQL」（只描述现状与方向），顺延到验收之后的"
            "决定、理由与连带影响在 Q35；只有两份一起看才知道「为什么至今没上」。",
    ),
    # 9 引用为什么用子块区间
    CrossDocCase(
        query="引用为什么非得卡在子块那两百字，父块整章给过去，逐字校验不就形同虚设了吗",
        targets=(
            CrossTarget("docs/RAG-DECISIONS.md", "3 评估后决定不做的"),
            CrossTarget("docs/AGENT_PLAN.md", "op、ID 与整树保存"),
        ),
        why="「父子切块默认关、score 来自子块而 quote 是父块会让逐字校验退化成格式检查」在 RAG "
            "记录里；「quote ≤300 字、start/end 成对且是码点区间」的契约在 agent 计划的 op 与"
            "引用一节；一个说为什么、一个说落成什么字段。",
    ),
    # 10 八次模型调用的上限从哪来
    CrossDocCase(
        query="为什么给模型调用卡八次预算，多轮检索既然会发散，这数是拍脑袋定的吗",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "循环位置与框架取舍"),
            CrossTarget("docs/RAG-DECISIONS.md", "2 实测数据"),
        ),
        why="RunBudget 的数值（8 次模型 / 8 次工具 / 120 秒）在 agent 计划；而「多轮判断跑满 20 轮、"
            "127 次调用里 17 轮纯浪费」的实测在 RAG 第 2 节。数量的依据在一份，数值在另一份。",
    ),
    # 11 测试规模 vs 覆盖率门槛
    CrossDocCase(
        query="后端现在这个测试规模，离验收要求的覆盖率还差多少",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "兼容、测试逐文件迁移与数据库"),
            CrossTarget("docs/PLAN.md", "5 验收门与指标口径"),
        ),
        why="当前实测（488 passed + 19 subtests / 20 个文件）写在 agent 计划第 6 节，覆盖率 ≥60% 与"
            "12 条工程门写在 PLAN 第 5 节；「还差多少」这个判断本身就要两份的数。",
    ),
    # 12 分支标题扩写值不值得做
    CrossDocCase(
        query="分支标题先扩成几个同义问法多搜一遍，到底管不管用",
        targets=(
            CrossTarget("docs/RAG-DECISIONS.md", "10 分支查询扩展：实测零收益"),
            CrossTarget("docs/AGENT_PLAN.md", "可独立上线与回滚的切片"),
        ),
        why="四组对照（A/B0/B/C 的覆盖率与并集段落）与「开关保持 0」的结论在 RAG 第 10 节；"
            "「先 10% 试用、100 次后仍达标再扩大」的放量门槛在 agent 计划阶段 4。要不要开、按什么"
            "标准开，结论与门槛分处两份。",
    ),
    # 13 op 批次上限与整树上限
    CrossDocCase(
        query="一批 op 最多能带多少条，跟整树一千节点、每节点五十个孩子的上限怎么配合",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "op、ID 与整树保存"),
            CrossTarget("docs/ARCHITECTURE.md", "数据与调用约定"),
        ),
        why="每批 0–100 op、整次运行 ≤500 在 op 契约里；1000 节点 / 8 层 / 每节点 50 个孩子的上限"
            "在架构文档的数据约定里。两个上限分处两份材料，而它们的配合关系（validate_tree 兜底）"
            "只在其中一份被点明。",
    ),
    # 14 前端为什么不用 React
    CrossDocCase(
        query="前端从 React 换到 Vue 这个技术选择是谁拍的板，顺手把排期改成了先做 D4 吗",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "技术选择及来源"),
            CrossTarget("docs/PLAN.md", "11 决策记录（Q26–Q36）"),
        ),
        why="技术选择一节给的是理由（负责前端的人只有 Vue 实战经验、旧 React 骨架打 tag 存档），"
            "Q33 给的是决定与连带排期（先做 D4）；理由与决定分处两份材料。",
    ),
    # ------------------------------------------------------------ 15– 扩充：桥接类型交替
    #
    # 14 条那批的选材偏"决定与理由分处两份"。新增这批按桥接类型分开写，每类至少三条：
    #   a 同一件事的两个侧面（约定 / 实测、契约 / 风险、策略 / 错误码）
    #   b 一份给规矩、一份给实例（提交规范 / 提交序列、指标口径 / 实测数字）
    #   c 一份提问题、一份给答案（推断清单 / 实测负结果、承诺 / 现状）
    #   d 三份材料串起来才完整（一条技术线的三次转向）
    # 之所以要分型：图能补的东西恰好是"两份材料之间只靠一个共享实体连着"的那类；
    # 若全部写成同一形状，读数会被那一种形状的解释力卡住，换一批问法就作废。

    # 15（a）语音上限：实现口径「自动切片并发」↔ 风险表里的对外行为「超出返回 400」
    CrossDocCase(
        query="语音转写单次最长能有多久，超过这个长度是自动切片并发下去，还是直接返回 400 报错",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "技术选择及来源"),
            CrossTarget("docs/PLAN.md", "6 风险表"),
        ),
        why="「自动切片并发」写在架构的技术选择里（实现路线），而「超出返回 400」写在风险表的"
            "触发信号里（对外行为）；只看一份会得到相反的预期：一个说会自己切，一个说会报错。",
    ),
    # 16（a）PDF 导入：验收门「导入一份 PDF 出导图」↔ 技术选择「逐页渲染交视觉模型」
    CrossDocCase(
        query="第二周要演示导入一份 PDF 出导图，那种扫描件没有文字层的靠什么读出来",
        targets=(
            CrossTarget("docs/PLAN.md", "4 四周里程碑"),
            CrossTarget("docs/ARCHITECTURE.md", "技术选择及来源"),
        ),
        why="周验收门只说「导入一份 PDF 出导图」，而「扫描件也能读」这条路是技术选择里那句逐页"
            "渲染交给视觉模型；只看排期会以为走文本层，只看技术选择不知道它属于哪一周的门。",
    ),
    # 17（a）错误形状：REST 统一错误体 ↔ SSE 流内的 error 帧
    CrossDocCase(
        query="接口出错时那个带 request_id 的统一错误体，如果流跑到一半才出错，error 帧还是同一个形状吗",
        targets=(
            CrossTarget("docs/PLAN.md", "5 验收门与指标口径"),
            CrossTarget("docs/AGENT_PLAN.md", "SSE 与前端通道"),
        ),
        why="统一错误体是 REST 的工程门（code/message/detail/request_id 四字段），而流里的 error "
            "帧是 code/message/limit（limit 只在预算耗尽时给）——两套字段在两份材料里各写一次，"
            "没有任何一份说它们不是同一个形状。",
    ),
    # 18（a）两个检索入口：生成时的库开关 ↔ agent 工具的附件边界
    CrossDocCase(
        query="知识库检索那个开关线上关掉之后，agent 里那个查资料的工具还查得到东西吗",
        targets=(
            CrossTarget("docs/PLAN.md", "10 配置项"),
            CrossTarget("docs/AGENT_PLAN.md", "四个工具及复用边界"),
        ),
        why="`MINDMAP_LIBRARY_SEARCH=0` 关的是「生成时从本地知识库捞材料」这一路，而 agent 的"
            "rag_query 只查本轮附件、根本不经这个开关；两份各说一半，混起来会以为关掉开关就"
            "把 agent 的检索也关了。",
    ),
    # 19（a）两层预算：日额度 ↔ 单次运行的调用预算
    CrossDocCase(
        query="每人每天两百次那个调用额度，跟一次运行里只准八次模型调用的预算，是同一层的事吗",
        targets=(
            CrossTarget("docs/PLAN.md", "11 决策记录（Q26–Q36）"),
            CrossTarget("docs/AGENT_PLAN.md", "循环位置与框架取舍"),
        ),
        why="200 次/日的配额是 BYOK 的滥用兜底（Q29），8 次模型调用是单次 run 的预算"
            "（RunBudget）；两个数分处两份材料，谁都只写了自己那一层，混起来会算错一个用户"
            "一天最多能跑几次。",
    ),
    # 20（b）测试隔离的规矩 ↔ 现在的表结构
    CrossDocCase(
        query="单测那个每测试清全表的隔离做法，跑一次要多久，业务库现在到底只有几张表",
        targets=(
            CrossTarget("docs/PLAN.md", "3 技术架构定稿"),
            CrossTarget("docs/AGENT_PLAN.md", "兼容、测试逐文件迁移与数据库"),
        ),
        why="清表的成本（终态 17 张表 17.4ms/次，TRUNCATE 332ms 被否）写在第 3 节的技术取舍里，"
            "而「业务库其实只有 mindmaps 一张表」写在 agent 计划的数据库一节；前者说的是终态"
            "表数，后者说的是现在，两份不合起来读会把成本算在错的表数上。",
    ),
    # 21（a）CRDT：谁签房间 token / 快照落哪 ↔ Yjs 还缺哪些能力
    CrossDocCase(
        query="协作那块写着必须真 CRDT，那房间凭证是谁签发的、快照多久落一次盘",
        targets=(
            CrossTarget("docs/PLAN.md", "3 技术架构定稿"),
            CrossTarget("docs/ARCHITECTURE.md", "技术选择及来源"),
        ),
        why="「房间 token 由 api 签发、30 秒一次快照」是 PLAN 第 3 节的取舍，而「权限、房间授权、"
            "持久化、恢复这几件都还要额外实现」写在架构的技术选择里；一份给了机制，一份给了"
            "它缺什么。",
    ),
    # 22（c）风险预案「降级成最后写入者胜」↔ 契约里「不许把版本号当合并方案」
    CrossDocCase(
        query="要是那条映射层赶不上，降级成后写的人赢，这算不算拿版本号当合并方案用了",
        targets=(
            CrossTarget("docs/PLAN.md", "6 风险表"),
            CrossTarget("docs/ARCHITECTURE.md", "数据与调用约定"),
        ),
        why="R7 的预案是把协作降级成「在线状态 + 最后写入者胜 + 冲突提示」，而数据约定第 7 条"
            "明写「不应将当前版本号机制当作实时合并方案」；降级预案到底触不触这条禁令，只有"
            "两份并排看才判得出来。",
    ),
    # 23（a）域名与 CF：风险表的两条 ↔ 部署边界的时间点
    CrossDocCase(
        query="域名备案要拖两三个星期，那这段时间演示是不是就一直用公网 IP，推迟到 W3 再说",
        targets=(
            CrossTarget("docs/PLAN.md", "6 风险表"),
            CrossTarget("docs/ARCHITECTURE.md", "安全与部署边界"),
        ),
        why="备案不可控与 CF 波动是风险表里的 R1/R2（带触发信号与预案），而部署边界只写"
            "「先 IP:8080、域名与 CF 推迟到 W3」这一句结果；预案在两处，时间点只在一处。",
    ),
    # 24（a）模型输出不稳：风险表的「一次修复重试」↔ 循环里的修复额度与 length 例外
    CrossDocCase(
        query="模型吐出的 JSON 校验不过只修一次，那被截断的那种还会原样重试吗",
        targets=(
            CrossTarget("docs/PLAN.md", "6 风险表"),
            CrossTarget("docs/AGENT_PLAN.md", "循环位置与框架取舍"),
        ),
        why="风险表把「一次修复重试」写成预案，而 agent 计划补了两条它没说的边界：额度是全轮共享"
            "一次、且 length 不原样重试（整图修复时节点预算减半）；只看风险表会把重试当成无条件。",
    ),
    # 25（b）提交规范 ↔ 那 18 条提交主题的实例
    CrossDocCase(
        query="提交信息要用中文写清做了什么，这十八条提交主题是按同一套规矩起的吗",
        targets=(
            CrossTarget("docs/PLAN.md", "7 协作流程"),
            CrossTarget("docs/AGENT_PLAN.md", "预计提交序列"),
        ),
        why="「中文 Conventional Commits、单提交 ≤ 半天工作量」是协作流程的规矩，而真正按规矩"
            "开出来的十八条主题在 agent 计划的提交序列里；一份给制度、一份给实例，另有一条只"
            "写在后者里的额外约束（提交信息不出现工具产品名或模型名）。",
    ),
    # 26（c）演示脚本承诺的协作 ↔ 架构里协作还是「待实现」
    CrossDocCase(
        query="五分钟演示里那两个窗口实时协作、@AI 总结，现在到底演得出来还是只是排期",
        targets=(
            CrossTarget("docs/PLAN.md", "8 5 分钟演示脚本"),
            CrossTarget("docs/ARCHITECTURE.md", "模块边界"),
        ),
        why="演示脚本第 2:50–3:30 那一段把「开第二个窗口实时协作 + @AI 总结」写成了既定动作，"
            "而模块边界里协作那一行是「待实现：Yjs + WebSocket 的候选方案」；这份冲突只有并排"
            "看两份材料才暴露。",
    ),
    # 27（a）演示里的知识库提问 ↔ 三种检索形态里它属于哪种
    CrossDocCase(
        query="演示里问知识库一个问题、导图节点带引用，这算定位型还是扩展型检索",
        targets=(
            CrossTarget("docs/PLAN.md", "8 5 分钟演示脚本"),
            CrossTarget("docs/RAG-DECISIONS.md", "4 三种检索形态，别混着谈"),
        ),
        why="演示脚本把「知识库提问 → 节点带引用」当成一条演示链路，而三种形态那一节判定"
            "rag_query 是定位型、申报书要的是扩展型；只看演示会以为这一步就在交付扩展型能力。",
    ),
    # 28（a）考核点的「含数据库及基建」清单 ↔ 部署边界里那台必须起来的服务
    CrossDocCase(
        query="考核要求含数据库及基建，那每日备份、容器自启、swap 这几件在哪一份里落成了清单",
        targets=(
            CrossTarget("docs/PLAN.md", "1 考核点 → 硬门"),
            CrossTarget("docs/ARCHITECTURE.md", "安全与部署边界"),
        ),
        why="「schema_migrations、每日 pg_dump -Fc、Nginx 反代、systemd/compose 自启、swap」是"
            "考核点那一行的落地动作，而部署边界补的是代价（多一个必须起来、必须备份、必须有"
            "磁盘的服务，恢复流程是 pg_dump -Fc / pg_restore）；清单与代价分处两份。",
    ),
    # 29（a）F13 承诺「带引用、不宣称事实验证」↔ 引用校验为什么会退化成格式检查
    CrossDocCase(
        query="范围表里写着带引用但不宣称事实验证，那引用做到什么程度才算够，逐字对上就行吗",
        targets=(
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
            CrossTarget("docs/RAG-DECISIONS.md", "3 评估后决定不做的"),
        ),
        why="范围表给的是承诺边界（带引用、不宣称事实验证），而「父子切块默认开会把"
            "verify_source_refs 从证据核验退化成格式检查」这个机制风险只在 RAG 记录里；"
            "「够不够」要两份一起读才答得出。",
    ),
    # 30（c）F14 被放进「只写文档」那一档 ↔ 图库已经真换成 Neo4j 并踩了三件事
    CrossDocCase(
        query="知识图谱那个嵌入对比实验被压到只写文档，可图存储那一节不是做过五档实测吗",
        targets=(
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
            CrossTarget("docs/RAG-DECISIONS.md", "8 图存储选型：Neo4j 还是 SQLite"),
        ),
        why="范围表把 F14 判成 L3（只在文档与 PPT 出现），而图存储那一节记的是真机上五档堆配置"
            "的实测与「仍然用 SQLite」的结论、第 9 节又记了换成 Neo4j 之后的三个坑；"
            "「这一项到底做了没有」只有两份串起来才判得清。",
    ),
    # 31（b）评估口径的入口 ↔ 检索那一层的测试密度
    CrossDocCase(
        query="验收口径说要看首轮报告，那检索这一块的数字到底由哪些测试撑着",
        targets=(
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
            CrossTarget("docs/RAG-DECISIONS.md", "6 依据来源"),
        ),
        why="范围表只写「F24/F25 评估口径与首轮报告，见第 5 节」（指向指标口径），而检索这一层"
            "可复现的依据（test_knowledge 18 条、test_hybrid_search 18 条、10 个变异全部变红）"
            "在 RAG 记录的来源一节；口径与依据分处两份。",
    ),
    # 32（c）「用了就收进知识库」↔ 图与引用跨请求的两个前置条件
    CrossDocCase(
        query="生成时把用过的材料收进知识库，下次还能按来源把那一段原文找回来吗",
        targets=(
            CrossTarget("docs/PLAN.md", "10 配置项"),
            CrossTarget("docs/RAG-DECISIONS.md", "11 Graph RAG 的接入方案（已设计，未实施）"),
        ),
        why="`MINDMAP_LIBRARY_REMEMBER=1` 承诺「生成时把用到的材料收进知识库」，而图那套要能"
            "回查原文，还缺两个前置条件（Source.id 每次现生成 uuid4 对不上图的边、重复入库不"
            "更新 chunk_end）；开关在一份、缺口在另一份。",
    ),
    # 33（d）三份材料串起来：ASR 那条线的三次转向
    CrossDocCase(
        query="语音转写那个可插拔后端最后是怎么作废的，现在是不是只认一个云端密钥",
        targets=(
            CrossTarget("docs/PLAN.md", "10 配置项"),
            CrossTarget("docs/PLAN.md", "11 决策记录（Q26–Q36）"),
            CrossTarget("docs/ARCHITECTURE.md", "技术选择及来源"),
        ),
        why="三次转向各留在一处：配置项那节把 ASR_BACKEND 一族判成「已作废」并说只剩一个"
            "DASHSCOPE_API_KEY，Q27 记的是推翻 sidecar 与多后端的理由，架构的技术选择记的是"
            "现在接的是百炼、带句级时间戳；三份材料合起来才是这条线的完整来历。",
    ),
    # 34（a）分支下限只在整图生成启用 ↔ 整树校验那一层不设质量门槛
    CrossDocCase(
        query="一级分支下限那条规则，会不会顺手把人工删支和旧图也一起卡住",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "先修三件小事"),
            CrossTarget("docs/ARCHITECTURE.md", "数据与调用约定"),
        ),
        why="0b 说的是「MindMapContent.validate_tree() 不加此质量门槛，旧图与人工删支仍合法」，"
            "而架构的数据约定只说 validate_tree 兜住 1000 节点 / 8 层 / 50 个孩子这三个上限；"
            "「谁管质量、谁管容量」这份分工要两份并排才看得出。",
    ),
    # 35（a）引用 300 字上限 ↔ 切块 450–700 的目标长度
    CrossDocCase(
        query="引用最多三百字这个上限，跟切块那个四百五到七百的目标长度配得上吗",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "op、ID 与整树保存"),
            CrossTarget("docs/RAG-DECISIONS.md", "1 已经落地的两件事"),
        ),
        why="quote ≤300 字、start/end 是码点区间写在 op 契约里，而父块 TARGET=450 / MAX=700 写在"
            "切块的参数里；一条引用只覆盖父块的四到六成，这个比例没有任何一份材料写出来，"
            "要两份的数相除才得到。",
    ),
    # 36（a）流的终态与重放 ↔ 架构里「没有队列、没有可断线重放」
    CrossDocCase(
        query="流断了以后能不能接着收，还是必须整轮重发一次请求",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "SSE 与前端通道"),
            CrossTarget("docs/ARCHITECTURE.md", "数据与调用约定"),
        ),
        why="「[DONE] 或 EOF 本身不算成功、不做自动重连或重发 POST、首版无事件重放」写在帧协议"
            "那一节，而架构的数据约定是从另一侧说同一件事（只有一条 SSE 流、代码里没有队列）；"
            "一条给协议层结论，一条给系统层原因。",
    ),
    # 37（a）后端测试规模 ↔ 检索那两层的用例数
    CrossDocCase(
        query="后端测试现在这个规模，检索与切块这两层各占了多少条",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "兼容、测试逐文件迁移与数据库"),
            CrossTarget("docs/RAG-DECISIONS.md", "6 依据来源"),
        ),
        why="当前实测（488 passed + 19 subtests / 20 个测试文件）在 agent 计划的数据库与迁移一节，"
            "而这两层各自的用例数（test_knowledge 18 条、test_hybrid_search 18 条）只在 RAG 的"
            "依据来源里；总量与分项分处两份。",
    ),
    # 38（a）agent 的端到端延迟门 ↔ 产品的响应时间口径
    CrossDocCase(
        query="局部改一次导图要在六十秒内跑完，对外口径却写首节点三秒、完整导图五秒，两套指标怎么并存",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "可独立上线与回滚的切片"),
            CrossTarget("docs/PLAN.md", "5 验收门与指标口径"),
        ),
        why="阶段 4 的放量门槛是「受控机器端到端 P95 ≤60 秒、token 中位数 ≤ 整图重生的 2 倍」，"
            "而对外指标是首节点与完整导图各报 P50/P95 且要在 3 秒 / 5 秒量级；两条口径衡量的"
            "不是同一件事，只有两份并排才看得出它们不冲突。",
    ),
    # 39（c）「附件词片检索够用」这条推断 ↔ 词法检索零召回的实测
    CrossDocCase(
        query="就靠附件里那点词片检索够不够定位，命中率的目标定得多高",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "推断清单与必须实测的确认动作"),
            CrossTarget("docs/RAG-DECISIONS.md", "2 实测数据"),
        ),
        why="推断清单把「附件词片检索足以支持来源定位」写成待验证项（30 个标注问题 Recall@5"
            "≥90%），而混合检索那一节实测了词法检索的结构性盲区（「谁能批钱」纯 BM25 零召回）；"
            "待验证的假设与反证分处两份。",
    ),
    # 40（a）两端共读 fixtures 钉引用与 ID ↔ 引用链失真的机制
    CrossDocCase(
        query="引用、节点 id 与局部操作关联失真这类错，测试怎么把前后端一起钉死",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "最可能出错的三个地方"),
            CrossTarget("docs/RAG-DECISIONS.md", "3 评估后决定不做的"),
        ),
        why="第三类风险给的是做法（两端共读同一组 JSON 用例、逐项比较错误与结果、再走真实"
            "save/GET/PUT/409 闭环），而「score 来自子块、quote 是父块会让逐字校验退化」给的是"
            "这条链为什么会失真；一份给测法、一份给病因。",
    ),
    # 41（c）修复重试的边界 ↔ 多轮检索发散的实测
    CrossDocCase(
        query="多轮检索既然会发散，那修复重试跟多轮是不是同一回事，也得卡轮数吗",
        targets=(
            CrossTarget("docs/AGENT_PLAN.md", "先修三件小事"),
            CrossTarget("docs/RAG-DECISIONS.md", "2 实测数据"),
        ),
        why="0a 给的是重试的边界（length 不原样重试、整图修复时节点预算减半、全轮共用一次额度），"
            "而多轮发散与「MAX_ROUNDS=2」那条结论在 RAG 的实测里；只看一份会把两者当成同一类"
            "循环控制。",
    ),
    # 42（a）架构的「还是设计」↔ 图库那三件事已经踩完
    CrossDocCase(
        query="架构文档说知识图谱还是设计，可图库踩坑都记下来了，现在的状态到底是哪个",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "目标与当前边界"),
            CrossTarget("docs/RAG-DECISIONS.md", "9 图数据库落地时踩到的三件事"),
        ),
        why="总览写的是「知识库、知识图谱、协作仍是设计；待实现不代表可用」（截至 2026-11-07），"
            "而第 9 节记的是换成 Neo4j 之后的三个坑与熔断；状态陈述与实现进度分处两份，"
            "且前者已经过期——这一点只有并排读才看得出来。",
    ),
    # 43（a）「知识增强只有检索桩」↔ 混合检索已经落地
    CrossDocCase(
        query="知识增强那个模块现在还是桩吗，检索那条路不是早就能用了",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "模块边界"),
            CrossTarget("docs/RAG-DECISIONS.md", "1 已经落地的两件事"),
        ),
        why="模块边界把知识增强写成「当前只有明确标识为未实现的检索桩」，而 RAG 记录列的是"
            "已落地的递归切块与混合检索（BM25 + 向量 + RRF k=60 + 向量缓存）；这是两份材料之间"
            "最硬的一处直接冲突。",
    ),
    # 44（a）导出四种格式 ↔ detail 那两个通道
    CrossDocCase(
        query="导出的几种格式里，那段生成出来的说明分别塞到哪个通道去了",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "数据与调用约定"),
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
        ),
        why="数据约定第 5 条给的是 detail 的分流（markdown 的 > 引用块、puml 的注释、opml 的"
            "_note，不挤进标题行），而范围表只写 F20 是「导出 Markdown / PNG / SVG / PUML、中文"
            "不乱码」；格式清单与通道细节分处两份，且两份的格式名都不完全一致。",
    ),
    # 45（a）密钥只在服务端 ↔ BYOK 怎么加密落库
    CrossDocCase(
        query="用户自带的那种模型密钥，服务端是怎么存的，浏览器会不会留一份",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "数据与调用约定"),
            CrossTarget("docs/PLAN.md", "11 决策记录（Q26–Q36）"),
        ),
        why="「模型密钥只在服务端保存」是数据约定第 4 条的一句结论，而实现是 Q29 的 BYOK"
            "（用户自带 key、服务端 Fernet 加密存库、每用户每日 200 次、前端不落明文）；"
            "结论与做法分处两份。",
    ),
    # 46（d）三份才完整：语音转写到底占不占容器
    CrossDocCase(
        query="部署那五个容器里到底有没有语音转写那一格，还是它走云端根本不占容器",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "安全与部署边界"),
            CrossTarget("docs/PLAN.md", "3 技术架构定稿"),
            CrossTarget("docs/PLAN.md", "4 四周里程碑"),
        ),
        why="三处各写了一段：架构的部署边界说「五个容器、语音走云端不占容器也不需要 sidecar」，"
            "PLAN 第 3 节的架构图里还画着 `api ──► asr (sidecar: moss | aliyun | "
            "faster-whisper)`，而 W3 那一行写「原计划 sidecar，实际走云端 API」；"
            "只看架构图会以为要多跑一个容器，只看周排期不知道另外两份还没改。",
    ),
    # 47（d）三份才完整：文本与视觉各自调哪一家模型
    CrossDocCase(
        query="有的地方写 GLM、有的地方写 DeepSeek，文本和视觉现在到底各自调哪一家",
        targets=(
            CrossTarget("docs/PLAN.md", "10 配置项"),
            CrossTarget("docs/PLAN.md", "3 技术架构定稿"),
            CrossTarget("docs/ARCHITECTURE.md", "技术选择及来源"),
        ),
        why="配置项那节写「当前线上用 z-ai/glm-5.3-flash，此前用 deepseek-flash」，PLAN 第 3 节"
            "的取舍仍写「视觉直接用 deepseek-flash，不引入第二家」，而架构的技术选择把这一条"
            "留成了历史；三处合起来才知道文本换了、视觉那一路的理由是否还成立。",
    ),
    # 48（d）三份不同材料才完整：仓库里到底有几条检索路，各自能查什么
    CrossDocCase(
        query="知识检索这块现在到底有哪几条路，agent 调的那条和生成时用的那条是一回事吗",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "模块边界"),
            CrossTarget("docs/RAG-DECISIONS.md", "1 已经落地的两件事"),
            CrossTarget("docs/AGENT_PLAN.md", "四个工具及复用边界"),
        ),
        why="三条检索路分写在三份材料里：架构的模块边界说知识增强「当前只有检索桩」，RAG 记录"
            "说切块与混合检索（BM25 + 向量 + RRF）已经落地，agent 计划说 rag_query 只查本轮附件、"
            "无 embedding 调用；任何一份单独看都会答错「现在能用哪条」。",
    ),
    # 49（d）三份不同材料：引用的核验强度到底分几层
    CrossDocCase(
        query="引用到底核到什么程度算过关，机械核验、NLI 复核和逐字校验是三层还是一回事",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "模块边界"),
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
            CrossTarget("docs/RAG-DECISIONS.md", "3 评估后决定不做的"),
        ),
        why="架构建模的是两层（机械核验为主、可选中文 NLI 复核，界面看角标与抽屉），范围表给的是"
            "承诺边界（F13 带引用但不宣称事实验证），而 RAG 记录指出第三层（逐字校验）在父子切块"
            "下会退化成格式检查；三份各说一层，缺一份都答成「核过了」这种半对的话。",
    ),
    # 50（d）三份不同材料：扫描件 PDF 到底能不能进来
    CrossDocCase(
        query="扫描件那种没有文字层的 PDF 到底能不能进来，提取层会不会直接把它拦掉",
        targets=(
            CrossTarget("docs/ARCHITECTURE.md", "模块边界"),
            CrossTarget("docs/PLAN.md", "2 范围：L1 / L2 / L3"),
            CrossTarget("docs/RAG-DECISIONS.md", "2 实测数据"),
        ),
        why="三段话看起来互相打架：架构的模块边界说 PDF 逐页渲染交模型视觉识别、扫描件也能读，"
            "范围表 F05 说「不再是只取文本层、视觉不可用时才回落文本层」，而切块实测表里那一行"
            "写「扫描件 PDF 0 字，NotSupportedSource 在提取层拦截」——那是纯文本提取那条路的"
            "结论；三份合起来才看得出「拦的是回退路径，不是拒绝上传」。",
    ),
)


def is_cross_document(case: CrossDocCase) -> bool:
    """这条 case 是否真的跨了两份以上材料。

    判据是**材料路径去重后的个数**，不是 `targets` 的个数：同一份材料写两个章节
    （manual 套的 `cross` 粒度）在图的视角下仍然是单文档——两份材料之间的桥才是这
    一套要测的东西。
    """
    return len({target.material for target in case.targets}) >= 2


def overlap_ratio(query: str, text: str) -> float:
    """query 的中文 bigram 有多少逐字落在 `text` 里；口径与 manual 套逐字相同。"""
    return manual_cases.overlap_ratio(query, text)
