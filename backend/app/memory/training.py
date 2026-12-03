"""训练样本管道：把 `edit_events` 折成"模型给的 → 用户改成的"，并回答"够不够"。

## 这个模块为什么存在：判词是"缺的是分母不是样本"，所以它不训模型

`docs/SCOPE.md` §3.3 把「模型微调」判成本期不交付，理由是"缺的是**分母不是样本**"。
那一句要成立得先有一个前提：**样本是能配对的**。而"能配对"不是一个可以直接观测的
东西——它要有人把 `edit_events` 的每一行拉回到"它改的是哪一次生成的哪个字段"，才
知道到底有几条。这一轮把这件事做成管道，答案就在 `Funnel` 里。

所以这里做三件事，一件都不多：

  1. **能持续收集**：`edit_events` → 节点级偏好三元组（`context / rejected / chosen`）；
  2. **能回答够不够**：`Funnel` 报候选漏斗、贡献图数、增速与到阈值的倍数/天数；
  3. **能当基线用**：`min_detectable_delta()` 把"这个评测集能不能分辨出提升"变成
     一个算式——没有它，训出来的东西判不出好坏，训了也白训。

**不在这里做的事**：没有任何训练代码。这个模块的每一行都只读库、只产 JSONL，
它的产物是一个**文件**，不是一次训练。

## 一条样本是什么形状：节点级偏好三元组，不是一条事件

候选有三种口径，判了第一种（另两种写在 `docs/TRAINING-SAMPLES.md` §2）：

    (context, rejected, chosen)

  - `rejected` 是**模型那次写出来的值**，`chosen` 是**用户改成后的值**，两者作用在
    同一个 `(map_id, node_id, field)` 上；
  - `context` 是这个节点在树上的位置（父标题 / 深度 / 兄弟标题）加这次生成的 `goal`。

为什么不取"一个改动 = 一条"：`edit_events` 的一行只答"用户点了什么"。而微调要的是
"**模型该怎么改**"——只有把同一字段的"模型版 / 用户版"配成一对，这条信息才存在。
一行事件里那个 `before` 恰好常常就是模型版（实测：能回溯到候选的那些行里，
`before` 与候选里的值逐字相同），但"常常"不是判据；判据必须是**能验证的来源**，
所以 `rejected_source` 是三个值，报告里分开数：

| `rejected_source` | 含义 | 强度 |
|---|---|---|
| `run_candidate` | 从 `runs.candidate` 里同一个节点的同名字段取出来的 | 强：那是模型当时的输出原文 |
| `event_before` | 取事件自己的 `before` 列（回溯不到生成原文） | 弱：靠"`before` 是模型写的"这个假设 |
| `run_candidate_agrees` | 不是一档，是一个**校验数**：回溯成功且 `before` 与候选逐字相同 | 用来估计 `event_before` 那档的可信度 |

## 关联怎么做的（`edit_events` → 那次生成）

两条路，都不是猜：

  1. **显式**：`edit_events.run_id` → `runs.run_id`。这一列由前端在"生成落到画布"那一
     刻带上，所以它只覆盖**被记了 `generate` 事件**的那些图；
  2. **节点回溯**：`runs.candidate` 是模型输出的整棵 JSON，里面每个节点带 `id`。
     `edit_events.node_id` 与它做等值匹配——同一个 `node_id` 只可能来自一次生成
     （id 是 uuid 派生的）。这一条能救回"有候选、但事件没带 `run_id`"的那些行。

两条路都走不通时**不猜**：`rejected` 退回 `before` 并标 `event_before`，同一行在
报告里单独计数。三条路各有多少条，就是这一轮"关联断没断"的读数。

## "够不够"是两条阈值，缺一条都判不了

  - **训练侧** `TARGET_PAIRS` / `STABLE_PAIRS`（见常量注释里的依据）；
  - **评测侧** `min_detectable_delta()`：固定的 N 条评测样本、基线通过率 p，
    能分辨的最小通过率差是多少。`n=20` 时它是两位数（二十几个百分点），也就是说
    **现在那 20 条验收样本分辨不出"提升 10 个百分点"**——这一条比训练样本数更早
    成为瓶颈，而它现在就能算，不需要任何数据。

两条一起才是判据：训练对不够 → 学不到；评测集不够 → 学到了也看不见。
"""
from __future__ import annotations

import json
import logging
import math
import re
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

from pydantic import TypeAdapter

from app.contracts.mindmap import DiagramContent, migrate_content
from app.db.conn import Connection
from app.mindmaps import repository

logger = logging.getLogger(__name__)

#: 三种图型共用一份联合类型。`agent/runs.py` 与 `prefs/style.py` 各有一份同样的
#: 适配器（都写了为什么不用某个成员类），这里第三份的理由与前两份相同：形状判别
#: 在契约层，读侧只需要"读得回来"。
CONTENT_ADAPTER: TypeAdapter[DiagramContent] = TypeAdapter(DiagramContent)

#: 只有这两个字段的改动才算"模型该怎么写"的偏好。`color` 属 `style`（规则一天就能
#: 修，不是微调的料）；`node_count` / `subtree_size` 是结构统计，不是文本。
TEXT_FIELDS = ("label", "detail")

#: 同一批（`map_id` + `at`）事件数达到多少就判为"批量导入/压测"、不进样本。
#:
#: 判据是**一次保存的动作数**：真人一次保存改 50 个标题不是不可能，但极罕见；而真库
#: 里有一批 550 条、同一毫秒、全部 `owner` 空、`after` 一律是 `before + "（改）"`——
#: 那是脚本灌进去的。阈值取在这里是为了让那种批**被数出来并排除**，而不是让它混进
#: 分母里把"有 574 条"说成事实。报告里会打印被排除批次的样本，人可以自己核。
BULK_BATCH_MIN = 50

#: 灌数据脚本留在 `after` 末尾的机械标记。**这个常量是从
#: `scripts/measure_profile_ab.py::SYNTHETIC_MARK` 抄来的同一件事**，不是新判据：
#: 那一份按"字符串形状"认假数据（`before` 与 `after` 同源、只差一个后缀），
#: 这一份按"批大小"认（同一毫秒 50 条以上）。两条判据互不依赖，所以能互相校验——
#: 报告里两个数一起打，一旦哪天分叉，说明有一处判据不再成立。
SEED_MARK = "（改）"

#: `field="detail"` 的 `before` / `after` 可能是**摘要**而不是原文
#: （`contracts/edits.py` 的取舍：`detail` 只存 `"1800字"`）。摘要不能进样本：
#: 拿"1800字"当模型的输出会让样本从"这句话这么写更好"退化成"该写多长"。
#: `label` 存的是全文（`EDIT-LOG.md` §五 那条"事后还能补查"），所以只有它无条件可用。
SUMMARY_SHAPED = re.compile(r"^\s*\d+\s*字\s*$")

#: **占位符形**：`before` 那一端是系统默认名而不是模型写的一句话。
#:
#: 为什么要单列一条判据：这条不是"改得好不好"，而是"这条改动根本不是一次编辑"。
#: 真库里那两条验收脚本的痕迹（`新节点 → 验收改动-15-21-34`）就落在这里——用户
#: （或脚本）把一个刚建出来的空节点改成一个带时间戳的标记，用来确认保存链路通。
#: 它过得了前面所有判据：`actor="user"`、非摘要、有变化、不重复。而它教给模型的
#: 是"把随便什么词改成一个时间戳"——**噪声不是稀释信号，是反向信号**。
PLACEHOLDER_LABEL = re.compile(r"^\s*(新节点|未命名(节点)?|节点\s*\d*|待补充|new node)\s*$",
                               re.IGNORECASE)

#: **标记形**：`after` 那一端是一个带时间/序号的标记，而不是一段自然语言标题。
#:
#: 判据取"末段是 `-15-21-34` 这种三段数字"的形状，不是取"验收"这个词——取词就等于
#: 把这个仓库自己的脚本名写进判据里，换一批脚本就漏。形状判据能抓住"任何人工埋的
#: 时间戳标记"，而那正是这一类的共同点。
MARKER_SHAPED = re.compile(r"\d{1,2}[-_:.]\d{1,2}[-_:.]\d{1,2}\s*$")


def is_noise_change(rejected: str, chosen: str) -> bool:
    """这次改动是不是"占位符/标记"形的噪声。

    **一处实现，两处调用**：`_build()` 用它决定这条进不进样本，
    `scripts/train_preference_lora.py` 用它决定 `--samples clean` 与 `all` 的差集。
    两边各写一份的话，"什么算干净"会分叉，而分叉之后"多喂两条噪声会怎样"这个
    对照实验就不再成立——因为训练脚本与漏斗对"噪声"的定义已经不是同一件事。

    判据只覆盖**能机械认出来的**那两类。它认不出"用户随手改了个错别字"，也不假装
    能认：`docs/TRAINING-SAMPLES.md` §7 那条"把改了什么变成一次显式反馈"才是那一半
    的正解，而那是产品形态的事，不是这里加一条正则的事。
    """
    return bool(PLACEHOLDER_LABEL.match(rejected or "") or MARKER_SHAPED.search(chosen or ""))

#: 训练侧的"最小可判"阈值：**能跑出一次有意义的 A/B** 所需的偏好对量级。
#:
#: 依据是 [LIMA](https://arxiv.org/abs/2305.11206) 的读数：1000 条**精选监督样本**
#: 足以把一个基座模型的输出风格对齐到可用。取它的量级再往下打折，因为偏好对的信息量
#: 低于一条完整的监督样本——一条 SFT 样本给的是"应该这样写"，一条偏好对只给
#: "A 比 B 好"，而 A/B 都挂在同一个局部上下文上。300 是这个折法的下限。
#:
#: **这是判据不是实测**，可以被推翻：推翻它的方式是"300 条训一版、20 条盲评，
#: 判据区间不跨 0"。在那之前它只是本仓库对着文献给的一个数，`docs/TRAINING-SAMPLES.md`
#: §4 写了为什么不用更漂亮的说法。
TARGET_PAIRS = 300

#: 训练侧的"可判稳"阈值：1000 条。取 LIMA 那个量级本身，理由同上——偏好对比同样是
#: "相对判断"，要覆盖到不止一种改法（缩标题 / 拆句 / 换术语 / 补说明），一千条才够。
STABLE_PAIRS = 1000

#: 评测侧的默认参数：验收用的固定样本数（`scripts/acc_samples.json` 的 `samples`
#: 条数，脚本会现算，不写死）与"不做任何事"时的基线通过率假设。
#:
#: 0.7 是**假设值**，不是实测：真库里没有任何一次盲评记录。它只用来算分辨力，
#: 换一个值只会让结论更保守或更乐观，不会让"20 条分辨不了 10pp"这个结论翻面。
EVAL_BASELINE_PASS = 0.7
Z_95 = 1.96


# ---------------------------------------------------------------- 形状

@dataclass(frozen=True)
class Sample:
    """一条节点级偏好样本。`rejected` / `chosen` 是同一个字段的两个版本。"""

    event_id: int
    map_id: str
    node_id: str
    field: str
    at: str
    rejected: str
    chosen: str
    rejected_source: str
    run_id: str | None
    prompt: dict[str, Any] | None
    model: str | None
    context: dict[str, Any]

    def record(self) -> dict[str, Any]:
        """JSONL 的一行。键名是自解释的，因为读它的是训练脚本，不是这个仓库。"""
        return {
            "schema": "mindmap-preference/1",
            "event_id": self.event_id,
            "map_id": self.map_id,
            "node_id": self.node_id,
            "field": self.field,
            "at": self.at,
            "prompt": self.prompt,
            "context": self.context,
            "rejected": self.rejected,
            "chosen": self.chosen,
            "rejected_source": self.rejected_source,
            "run_id": self.run_id,
            "model": self.model,
        }


@dataclass
class Funnel:
    """候选漏斗：从"库里有几行"到"有几条能训"，每一档的差都写明为什么。"""

    events_total: int = 0
    events_by_kind: dict[str, int] = field(default_factory=dict)
    maps_with_events: int = 0
    batches: int = 0
    bulk_batches: int = 0
    events_dropped_bulk: int = 0
    mark_shaped: int = 0
    bulk_samples: list[dict[str, str]] = field(default_factory=list)
    text_updates: int = 0
    dropped_actor: int = 0
    dropped_summary: int = 0
    dropped_placeholder: int = 0
    dropped_marker: int = 0
    dropped_noise: int = 0
    dropped_nochange: int = 0
    dropped_reverted: int = 0
    ambiguous_nodes: int = 0
    duplicates: int = 0
    samples: list[Sample] = field(default_factory=list)
    by_source: dict[str, int] = field(default_factory=dict)
    by_field: dict[str, int] = field(default_factory=dict)
    candidate_checked: int = 0
    candidate_agrees: int = 0
    maps_contributing: int = 0
    owners_contributing: int = 0
    first_at: str | None = None
    last_at: str | None = None
    span_days: int = 0
    days_with_samples: int = 0
    target: int = TARGET_PAIRS
    stable: int = STABLE_PAIRS
    eval_samples: int = 0
    eval_sd: float | None = None

    @property
    def total(self) -> int:
        return len(self.samples)

    @property
    def gap(self) -> int:
        return max(0, self.target - self.total)

    @property
    def factor(self) -> float | None:
        """到"最小可判"还差几倍。0 条时返回 `None`（"差无穷倍"不是个数）。"""
        if self.total <= 0:
            return None
        return self.target / self.total

    @property
    def rate_per_day(self) -> float | None:
        if self.span_days <= 0:
            return None
        return self.total / self.span_days

    @property
    def eta_days(self) -> float | None:
        """按观测窗口内的实际积累速度，到阈值还要多少天。"""
        rate = self.rate_per_day
        if not rate or rate <= 0:
            return None
        return self.gap / rate

    def as_dict(self) -> dict[str, Any]:
        return {
            "events_total": self.events_total,
            "events_by_kind": self.events_by_kind,
            "maps_with_events": self.maps_with_events,
            "batches": self.batches,
            "bulk_batches": self.bulk_batches,
            "events_dropped_bulk": self.events_dropped_bulk,
            "mark_shaped": self.mark_shaped,
            "text_updates": self.text_updates,
            "dropped_actor": self.dropped_actor,
            "dropped_summary": self.dropped_summary,
            "dropped_placeholder": self.dropped_placeholder,
            "dropped_marker": self.dropped_marker,
            "dropped_noise": self.dropped_noise,
            "dropped_nochange": self.dropped_nochange,
            "dropped_reverted": self.dropped_reverted,
            "ambiguous_nodes": self.ambiguous_nodes,
            "duplicates": self.duplicates,
            "samples": self.total,
            "by_source": self.by_source,
            "by_field": self.by_field,
            "candidate_checked": self.candidate_checked,
            "candidate_agrees": self.candidate_agrees,
            "maps_contributing": self.maps_contributing,
            "owners_contributing": self.owners_contributing,
            "first_at": self.first_at,
            "last_at": self.last_at,
            "span_days": self.span_days,
            "days_with_samples": self.days_with_samples,
            "target": self.target,
            "stable": self.stable,
            "gap": self.gap,
            "factor": self.factor,
            "rate_per_day": self.rate_per_day,
            "eta_days": self.eta_days,
            "eval_samples": self.eval_samples,
            "eval_sd": self.eval_sd,
            "eval_min_delta": min_detectable_delta(self.eval_samples) if self.eval_samples else None,
            "eval_min_delta_continuous": (min_detectable_delta_continuous(self.eval_samples,
                                                                         self.eval_sd)
                                          if self.eval_samples and self.eval_sd else None),
            "eval_required_binary": required_samples(0.10, baseline=EVAL_BASELINE_PASS),
            "eval_required_continuous": (required_samples(0.10, sd=self.eval_sd)
                                         if self.eval_sd else None),
        }


@dataclass(frozen=True)
class ExportResult:
    samples: list[Sample]
    funnel: Funnel

    def jsonl(self) -> str:
        """整份导出。空集是**空字符串**：一个 0 字节文件比一句"没有样本"更难被误读。"""
        return "".join(
            json.dumps(s.record(), ensure_ascii=False) + "\n" for s in self.samples
        )


# ---------------------------------------------------------------- 判据

def min_detectable_delta(samples: int, baseline: float = EVAL_BASELINE_PASS,
                         z: float = Z_95) -> float:
    """这个规模的固定评测集，能分辨的最小通过率差。

    用配对比较的近似：两次评估（微调前/后）在同一批样本上做，差值的标准误是
    `sqrt(2·p(1-p)/n)`，于是 95% 下能分辨的差是 `z` 倍它。它是**乐观**的一侧
    （假设两次评估完全配对、没有评估者噪声），所以算出来的数是下限里的下限。

    `n=0` 时返回 1.0（"什么都分辨不了"），而不是抛异常：调用方常在"还没定评测集"
    的状态下问这个数。

    **它有一个隐含前提，而这个前提是可以被推翻的**：`p(1-p)` 是**二值指标**的方差。
    如果评测指标是连续的（`must` 覆盖率 = 命中数/总数、label 平均字长、压缩率），
    方差是实测的 `sd²` 而不是 `p(1-p)`，两者可以差一个数量级——见
    `min_detectable_delta_continuous()` 与 `docs/FINETUNE-VERDICT.md` 的实测读数
    （真库 20 棵树上 must 覆盖率的 `sd = 0.187`，而二值假设给的是 `sqrt(.7·.3) = .458`）。
    """
    if samples <= 0:
        return 1.0
    p = min(max(baseline, 0.0), 1.0)
    return min(1.0, z * math.sqrt(2 * p * (1 - p) / samples))


def min_detectable_delta_continuous(samples: int, sd: float, z: float = Z_95) -> float:
    """连续指标在同一批样本上的分辨力：`z·sqrt(2·sd²/n)`。

    `sd` 必须是**实测**的标准差（同一条命令能重算），不是假设值。这一条与
    `min_detectable_delta()` 的分工是：那个答"二值通过率判据需要多大的集"，这个答
    "我手上有这个指标、这个方差，多大的集够用"。**两个都成立，选哪个取决于指标是
    二值还是连续**——而指标是可以自己定的，所以这一条不是"另一个算法"，是"另一个
    可选项"。
    """
    if samples <= 0:
        return 1.0
    return min(1.0, z * math.sqrt(2 * (max(sd, 0.0) ** 2) / samples))


def required_samples(target_delta: float, *, baseline: float | None = None,
                     sd: float | None = None, z: float = Z_95) -> int | None:
    """反解：要分辨 `target_delta` 这么大的差，固定评测集要多少条。

    `baseline` 与 `sd` 二选一：给 `baseline` 走二值公式（方差取 `p(1-p)`），给 `sd`
    走连续公式（方差取 `sd²`）。两个都不给返回 `None`——不替调用方选一个假设。
    """
    if target_delta <= 0:
        return None
    if sd is not None:
        variance = max(sd, 0.0) ** 2
    elif baseline is not None:
        p = min(max(baseline, 0.0), 1.0)
        variance = p * (1 - p)
    else:
        return None
    if variance <= 0:
        return 0
    return int(math.ceil(2 * (z ** 2) * variance / (target_delta ** 2)))


def _content(text: str | None) -> DiagramContent | None:
    """库里那串 JSON → 契约对象。读不回来就是 `None`，不猜一棵树出来。"""
    if not text:
        return None
    try:
        raw = json.loads(text)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return CONTENT_ADAPTER.validate_python(migrate_content(raw))
    except ValueError:
        return None


def _node_index(content: DiagramContent) -> dict[str, dict[str, Any]]:
    """`node_id` → 它在树上的位置与两个可改字段的值。

    遍历口径复用 `agent/shapes.roots()`（三种图型统一），与 `edits.parents_of`
    同一个来源——两份各写一遍的话，鱼骨/流程的节点迟早在一处漏掉。
    """
    from app.agent import shapes

    index: dict[str, dict[str, Any]] = {}

    def walk(node, parent_label: str | None, depth: int, siblings: list[str]) -> None:
        index[node.id] = {
            "label": node.label,
            "detail": node.detail,
            "parent": parent_label,
            "depth": depth,
            "siblings": siblings,
        }
        labels = [child.label for child in node.children]
        for child in node.children:
            walk(child, node.label, depth + 1, [name for name in labels if name != child.label])

    for root in shapes.roots(content):
        walk(root, None, 0, [])
    return index


def _field_value(node: Mapping[str, Any] | None, field: str) -> str | None:
    if not node:
        return None
    value = node.get(field)
    return value if isinstance(value, str) else None


@dataclass
class _RunFacts:
    """一次生成里对样本有用的三件东西：指令、模型名、以及候选树上的字段值。"""

    prompt: dict[str, Any]
    model: str | None
    nodes: dict[str, dict[str, Any]]


def _runs(conn: Connection) -> tuple[dict[str, _RunFacts], dict[str, list[str]]]:
    """读全部有候选的 run，建两张索引：按 `run_id`、按 `node_id`。

    只认 `candidate` 非空的行：没有候选就没有"模型当时给了什么"，这种 run 对
    偏好对没有贡献（它对 `untouched_runs` 那类统计有用，但那不是这里的事）。
    """
    by_run: dict[str, _RunFacts] = {}
    by_node: dict[str, list[str]] = {}
    rows = conn.execute(
        "SELECT run_id, request, candidate, model FROM runs WHERE candidate IS NOT NULL"
    ).fetchall()
    for row in rows:
        content = _content(row["candidate"])
        if content is None:
            logger.debug("候选读不回来，跳过：run_id=%s", row["run_id"])
            continue
        request: dict[str, Any] = {}
        try:
            raw = json.loads(row["request"] or "{}")
            if isinstance(raw, dict):
                request = raw
        except ValueError:
            request = {}
        nodes = _node_index(content)
        by_run[row["run_id"]] = _RunFacts(
            prompt={
                "goal": request.get("goal"),
                "intent": request.get("intent"),
                "diagram_type": request.get("diagram_type"),
            },
            model=row.get("model"),
            nodes=nodes,
        )
        for node_id in nodes:
            by_node.setdefault(node_id, []).append(row["run_id"])
    return by_run, by_node


# ---------------------------------------------------------------- 主路径

def build(*, conn: Connection | None = None, bulk_batch_min: int = BULK_BATCH_MIN,
          target: int = TARGET_PAIRS, stable: int = STABLE_PAIRS,
          eval_samples: int = 0, eval_sd: float | None = None) -> ExportResult:
    """把真库里的 `edit_events` 折成样本 + 漏斗。只读，不写库。

    `conn` 缺省时自己从池里取一条（`repository.connect()`）。传进来是为了让脚本能
    复用同一条连接、也让用例能在测试库上跑同一份代码——两条路径共用一个实现，
    才不会出现"脚本量出来的数与应用量出来的数不是一回事"。
    """
    if conn is not None:
        # 连接由调用方持有（脚本、用例）：**这里不关它**——`closing()` 关掉的连接
        # 会被下一次 `getconn()` 当成活的还回池里，那是这个仓库反复踩过的坑
        # （`db/conn.py` 文件头那一段）。
        return _build(conn, bulk_batch_min=bulk_batch_min, target=target,
                      stable=stable, eval_samples=eval_samples, eval_sd=eval_sd)
    with closing(repository.connect()) as link:
        return _build(link, bulk_batch_min=bulk_batch_min, target=target,
                      stable=stable, eval_samples=eval_samples, eval_sd=eval_sd)


def _build(conn: Connection, *, bulk_batch_min: int, target: int, stable: int,
           eval_samples: int, eval_sd: float | None = None) -> ExportResult:
    funnel = Funnel(target=target, stable=stable, eval_samples=eval_samples,
                    eval_sd=eval_sd)
    rows = conn.execute(
        """SELECT id, map_id, run_id, owner, actor, kind, node_id, field,
                  before, after, depth, at
           FROM edit_events
           ORDER BY map_id, at, id"""
    ).fetchall()
    funnel.events_total = len(rows)
    if not rows:
        return ExportResult(samples=[], funnel=funnel)

    kinds: dict[str, int] = {}
    batches: dict[tuple[str, str], int] = {}
    for row in rows:
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
        key = (row["map_id"], row["at"])
        batches[key] = batches.get(key, 0) + 1
    funnel.events_by_kind = dict(sorted(kinds.items(), key=lambda kv: -kv[1]))
    funnel.batches = len(batches)
    funnel.maps_with_events = len({row["map_id"] for row in rows})
    bulk_keys = {key for key, n in batches.items() if n >= bulk_batch_min}
    funnel.bulk_batches = len(bulk_keys)
    funnel.events_dropped_bulk = sum(batches[key] for key in bulk_keys)

    by_run, by_node = _runs(conn)

    map_ids = {row["map_id"] for row in rows}
    maps: dict[str, dict[str, Any]] = {}
    for map_id in map_ids:
        record = repository.get_map(map_id)
        if record is None:
            # 事件还在、图已经被删了（`repository.delete_map` 会连账本一起删，但
            # 老数据与手工清理不保证）。样本仍能产出——`context` 只是缺位置信息，
            # 那比"整张图的事件静默消失"好。
            maps[map_id] = {"title": None, "diagram_type": None, "nodes": {}}
            continue
        maps[map_id] = {
            "title": record.content.title,
            "diagram_type": getattr(record.content, "diagram_type", None),
            "nodes": _node_index(record.content),
        }

    per_map: dict[str, int] = {}
    owners: set[str] = set()
    days: set[str] = set()
    stamps: list[str] = []
    seen: set[tuple[str, str, str, str]] = set()

    for row in rows:
        if row["kind"] != "update" or row["field"] not in TEXT_FIELDS:
            continue
        funnel.text_updates += 1
        if (row["after"] or "").rstrip().endswith(SEED_MARK):
            funnel.mark_shaped += 1
        key = (row["map_id"], row["at"])
        if key in bulk_keys:
            if len(funnel.bulk_samples) < 3:
                funnel.bulk_samples.append({
                    "map_id": row["map_id"], "at": row["at"],
                    "before": (row["before"] or "")[:40],
                    "after": (row["after"] or "")[:40],
                })
            continue
        if row["actor"] != "user":
            funnel.dropped_actor += 1
            continue
        before = row["before"] or ""
        after = row["after"] or ""
        if SUMMARY_SHAPED.match(before) or SUMMARY_SHAPED.match(after):
            funnel.dropped_summary += 1
            continue
        if not before.strip() or not after.strip():
            funnel.dropped_nochange += 1
            continue
        if before.strip() == after.strip():
            funnel.dropped_nochange += 1
            continue
        if not row["node_id"]:
            funnel.dropped_nochange += 1
            continue

        node_id = row["node_id"]
        run_ids = by_node.get(node_id) or []
        chosen_run: str | None = None
        own_run = row["run_id"] if row["run_id"] in by_run else None
        if own_run:
            chosen_run = own_run
        elif run_ids:
            # `node_id` 只在**一次生成内部**唯一，跨图不唯一：同一棵内容被复制成两张图
            # （另存为、合并实验）时，同一个 id 会出现在两份候选里。所以没有显式
            # `run_id` 时只在"所有候选给出同一个值"的情况下认它——值一样，归因给谁
            # 都不影响这一条样本；值不一样就退回 `before` 并计数，不猜是哪一次。
            values = {
                _field_value((by_run[rid].nodes or {}).get(node_id), row["field"])
                for rid in run_ids if rid in by_run
            }
            values.discard(None)
            if len(values) == 1:
                chosen_run = run_ids[0]
            elif len(values) > 1:
                funnel.ambiguous_nodes += 1

        facts = by_run.get(chosen_run) if chosen_run else None
        candidate = _field_value(facts.nodes.get(node_id) if facts else None, row["field"])
        if candidate is not None:
            rejected = candidate
            source = "run_candidate"
            funnel.candidate_checked += 1
            if candidate.strip() == before.strip():
                funnel.candidate_agrees += 1
        else:
            rejected = before
            source = "event_before"
        # 噪声判据（占位符形 / 标记形）在 `rejected` 定下来**之后**拦：它判的不是
        # "这句改得好不好"，而是"这次改动是不是一次编辑"。放在候选回溯之前的话，
        # 判的是事件自己的 `before`，而样本里那一端可能是 `runs.candidate`——两处
        # 会对同一条给出不同答案，而 `scripts/train_preference_lora.py` 用的是
        # `is_noise_change(record["rejected"], record["chosen"])`，必须与这里同源。
        # 一条同时命中两档时两档各计一次，`dropped_noise` 记去重后的条数。
        if is_noise_change(rejected, after):
            funnel.dropped_placeholder += int(bool(PLACEHOLDER_LABEL.match(rejected)))
            funnel.dropped_marker += int(bool(MARKER_SHAPED.search(after)))
            funnel.dropped_noise += 1
            continue
        if rejected.strip() == after.strip():
            funnel.dropped_reverted += 1
            continue

        # **去重**：同一个 `(node_id, field, rejected, chosen)` 只算一条。
        # 为什么必须有这一步：`node_id` 只在一次生成内部唯一，而"另存为 / 合并实验"
        # 会把同一棵树复制成两张图（真库里就是这样一对：同一批 id、同一批标题、
        # 图片标题不一样）。不去重的话，一次真实改动会被数成两条样本——样本数虚高一倍
        # 正是这一项最容易被糊过去的地方。
        fingerprint = (node_id, row["field"], rejected, after)
        if fingerprint in seen:
            funnel.duplicates += 1
            continue
        seen.add(fingerprint)

        info = maps.get(row["map_id"]) or {"title": None, "diagram_type": None, "nodes": {}}
        node = info["nodes"].get(node_id) or {}
        sample = Sample(
            event_id=int(row["id"]),
            map_id=row["map_id"],
            node_id=node_id,
            field=row["field"],
            at=row["at"],
            rejected=rejected,
            chosen=after,
            rejected_source=source,
            run_id=chosen_run,
            prompt=facts.prompt if facts else None,
            model=facts.model if facts else None,
            context={
                "map_title": info["title"],
                "diagram_type": info["diagram_type"],
                "depth": node.get("depth", row["depth"]),
                "parent_label": node.get("parent"),
                "siblings": (node.get("siblings") or [])[:5],
            },
        )
        funnel.samples.append(sample)
        funnel.by_source[source] = funnel.by_source.get(source, 0) + 1
        funnel.by_field[row["field"]] = funnel.by_field.get(row["field"], 0) + 1
        per_map[row["map_id"]] = per_map.get(row["map_id"], 0) + 1
        if row["owner"]:
            owners.add(row["owner"])
        days.add(row["at"][:10])
        stamps.append(row["at"])

    funnel.maps_contributing = len(per_map)
    funnel.owners_contributing = len(owners)
    if stamps:
        stamps.sort()
        funnel.first_at, funnel.last_at = stamps[0], stamps[-1]
        funnel.span_days = _span_days(stamps[0], stamps[-1])
        funnel.days_with_samples = len(days)
    return ExportResult(samples=funnel.samples, funnel=funnel)


def _span_days(first: str, last: str) -> int:
    """观测窗口的天数（含首尾）。解析不了就退回 0——不猜一个窗口出来。"""
    def parse(stamp: str) -> datetime | None:
        try:
            return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return None

    a, b = parse(first), parse(last)
    if a is None or b is None:
        return 0
    return max(0, (b - a).days) + 1


def report(result: ExportResult) -> list[str]:
    """人读的读数。**每一条都是一个能被第三方重跑的数**，没有形容词。"""
    f = result.funnel
    lines = [
        f"事件总数 {f.events_total}（{f.maps_with_events} 张图 / {f.batches} 批）",
        f"按 kind {f.events_by_kind}",
        f"批量批次 {f.bulk_batches} 批 / {f.events_dropped_bulk} 条被排除"
        f"（同一 (map_id, at) ≥ {BULK_BATCH_MIN} 条，判为脚本灌入）；"
        f"另一条独立判据（`after` 以 {SEED_MARK} 结尾）数到 {f.mark_shaped} 条",
    ]
    for sample in f.bulk_samples:
        lines.append(
            f"  排除样本 {sample['map_id'][:8]} at={sample['at']} "
            f"before={sample['before']!r} after={sample['after']!r}"
        )
    lines += [
        f"文本改动事件 {f.text_updates} 条 → 排除：非 user {f.dropped_actor} / "
        f"摘要形 {f.dropped_summary} / 占位符形或标记形 {f.dropped_noise} / "
        f"无变化 {f.dropped_nochange} / "
        f"改回原值 {f.dropped_reverted} / 候选冲突 {f.ambiguous_nodes} / "
        f"同一改动重复计入 {f.duplicates}",
        f"**样本 {f.total} 条**：按来源 {f.by_source or '{}'}，按字段 {f.by_field or '{}'}",
        f"噪声两档（按各自判据各数一遍，同一条可能同时命中）：占位符形 "
        f"{f.dropped_placeholder} 条 / 标记形 {f.dropped_marker} 条 → 去重后 "
        f"{f.dropped_noise} 条不进样本",
        f"候选校验：能取到候选 {f.candidate_checked} 条，其中 before 与候选逐字相同 "
        f"{f.candidate_agrees} 条",
        f"贡献 {f.maps_contributing} 张图 / {f.owners_contributing} 个 owner；"
        f"窗口 {f.first_at} → {f.last_at}（{f.span_days} 天，{f.days_with_samples} 天有样本）",
    ]
    if f.total == 0:
        lines.append(f"够不够：0 条，离最小可判（{f.target} 条）还差无穷倍")
    else:
        rate = f.rate_per_day or 0.0
        eta = f.eta_days
        lines.append(
            f"够不够：{f.total} / {f.target}（最小可判），差 {f.gap} 条 = "
            f"{f.factor:.1f} 倍；按 {rate:.2f} 条/天还要 "
            f"{'∞' if eta is None else f'{eta:.0f}'} 天；"
            f"到可判稳（{f.stable}）差 {max(0, f.stable - f.total)} 条"
        )
    if f.eval_samples:
        delta = min_detectable_delta(f.eval_samples)
        lines.append(
            f"评测侧：{f.eval_samples} 条固定样本，基线通过率 {EVAL_BASELINE_PASS}，"
            f"能分辨的最小差 ≈ {delta * 100:.0f} 个百分点"
            f"（二值通过率口径；要判 10pp 需 {required_samples(0.10, baseline=EVAL_BASELINE_PASS)} 条）"
        )
        if f.eval_sd:
            continuous = min_detectable_delta_continuous(f.eval_samples, f.eval_sd)
            lines.append(
                f"评测侧（连续指标，实测 sd = {f.eval_sd}）："
                f"能分辨的最小差 ≈ {continuous * 100:.1f} 个百分点"
                f"（要判 10pp 需 {required_samples(0.10, sd=f.eval_sd)} 条）"
                "——同一批样本、换指标就把分辨力换了，所以"
                "「要扩到多少条」这个问题取决于指标是二值还是连续"
            )
    return lines

#: 落盘那一行**不在这里**：写文件是脚本的事，不是应用层的事。放进 `app/` 的代价很具体
#: ——`scripts/acc3/find_unwired.py` 会把"只在脚本里被调用的公开函数"判成
#: 「用例绿、产品没接上」，而那一条是真的：应用里没有任何一条路径需要"把训练样本写成
#: 文件"。所以这里只给 `ExportResult.jsonl()`（一个纯字符串变换），写文件在
#: `scripts/export_training_samples.py::write_jsonl`。

