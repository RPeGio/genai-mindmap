"""多语言翻译契约（`docs/SCOPE.md` §3.2 的「三加一」）：语言检测 / 术语表 / 双语存储。

## 为什么译文**不**挂在 `Node` 上

这一条是本模块存在的全部理由，得先说清，因为"给节点加一个 `translations` 字段"
看起来最省事。

`Node` 是**三种图型共用**的内容契约（树 / 鱼骨 / 流程），而它正在参与第 ③ 环的
三方合并：`mindmaps/merge.py` 按字段做三态 LWW。译文一旦长在 `Node` 上，它就成
了"可以合并的内容"——两个人在两个语言上各改一次，后写者会把前一处整条覆盖，
回执里只会说"这个字段被替换了"。而译文**不是这张图的意思**，它是"这张图在另一
种语言里的读法"；让一次语言切换去动合并判据，方向就错了。

更要紧的是 `source_hash`。防漂移的判据只有一句：**这条译文是给哪个版本的源文案
译的**。挂在 `Node` 上就要让每个节点带一个 `{lang: {label, detail, source_hash}}`
的小表，而那张表会进 `content` 的 JSON、进版本快照、进四种导出——为一件旁路的事
把每个节点撑大三倍，且每次保存都要整体比较一遍。

所以译文单独一张表（`node_translations`），粒度是**每节点每语言一行**：

- 粒度不能是整张图（那样改一个节点就要重译整张，而一张图可以有一千个节点）；
- 也不能是"一个语言一份 JSON"（同一个问题换了个形状：任何一处 stale 都要整份重写）。

## 改了源文案之后旧译文怎么办：标 stale，不删、不自动重译

`stale` **不落库，读的时候算**：`source_hash` 记着译那一刻源文案的指纹，读出来与
当前的 `label`/`detail` 对不上就是 stale。这么设计有两条好处：

1. 只有一个真相。"这条译文是不是过期了"不需要维护状态机，也就不存在"状态忘了改"
   这种故障。
2. 源文案改回来，译文自动**复活**——因为它确实又对应上了。

三个候选里选它的理由，与 `Node.expandable` / `Node.origin` 取 `unknown` 同一取向：
**不知道就别猜，但要说出来**。自动重译贵（改一个节点可能触发整图重译），删掉译文
则让用户看到空白——那是把"过期"换成"缺失"，更难解释。而"过期"是能显示的：
界面上一条译文旁边写"源已改，译文待更新"，用户自己决定要不要重译一次。

## 目标语言为什么是白名单而不是自由字符串

`TargetLang` 只有八个值。自由字符串的失效形态很具体：`zh-CN` / `zh_CN` / `zh`
会在库里分裂成**三行互不相认的译文**，而术语表按 `(map_id, lang, source_term)`
建键——语言键一散，术语表跟着散，同一张图上"思维导图"会被三种语言键各译一遍。
八个值覆盖了这个项目实际会遇到的语向，加一种语言是改一个字面量的事，比"事后合并
三份分裂的译文"便宜得多。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.contracts.mindmap import MAX_TREE_NODES

#: 目标语言白名单。**顺序即界面上的顺序**（中文、英文在前：这两向是实测语料里
#: 唯一有真实材料的两向）。
TARGET_LANGS: tuple[str, ...] = ("zh", "en", "ja", "ko", "fr", "de", "es", "ru")

TargetLang = Literal["zh", "en", "ja", "ko", "fr", "de", "es", "ru"]

#: 语言的中文名。**放这里而不是前端**：`TranslateReport` 与 `TranslationView` 都要
#: 在回执里说清"译成了什么语言"，而服务端回一句 `en` 让界面自己去查表，等于在两个
#: 仓库各维护一份名字。
LANG_LABELS: dict[str, str] = {
    "zh": "中文", "en": "英语", "ja": "日语", "ko": "韩语",
    "fr": "法语", "de": "德语", "es": "西班牙语", "ru": "俄语",
}

#: 语言检测**判不出来**时的取值。它不是第四种"语言"，是"不知道"——与
#: `Node.expandable` 的 `unknown` 同一条规矩：三态里必须留一个不知道。
UNDETERMINED = "und"

#: 一个节点的译文。`stale` 是**读时算出来的**（见模块 docstring），落库的只有
#: `source_hash`。
class NodeTranslation(BaseModel):
    """一个节点在一种目标语言下的译文，以及它绑定的那个源版本。"""

    model_config = ConfigDict(extra="forbid")
    #: 节点 id。**不做存在性校验**：节点被删掉之后这条译文就该安静地留着，
    #: 读的时候按 id 查不到就不画（与 `branch_digests` 的键同一条判据）。
    node_id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=400)
    detail: str | None = Field(default=None, max_length=4000)
    #: 译那一刻源文案的指纹（`source_hash_of`）。它是防漂移的全部机制：拿它与
    #: 当前的源文案比，就知道这条译文还作不作数。
    source_hash: str = Field(min_length=1, max_length=64)
    #: 译文对不对得上眼下的源文案。**算出来的**，不是存的。
    stale: bool = False
    #: 检测到的源语言（`TargetLang` 之一或 `UNDETERMINED`）。它有两个读者：
    #: 界面（让用户看见"这条被当成了中文"）与下一次翻译（决定要不要跳过）。
    source_lang: str = ""
    #: 检测的可信度。**它不是概率**：取值只表达"形状有多确定"（一档纯汉字的
    #: 中日歧义与一档带假名的日文，给的数是不同的），见 `translate.detect`。
    confidence: float = 0.0
    updated_at: str = ""


class TranslationView(BaseModel):
    """`GET /mindmaps/{id}/translations` 的响应：这张图在一种语言下的全貌。

    `total` / `stale` / `missing` 三个数在这里而不是让界面自己数：界面要显示的
    恰恰是"还有几条没译、几条过期了"，而它手里那份 `nodes` 可能是旧的（翻译是
    异步长任务，回执与视图之间隔着一次保存）。
    """

    model_config = ConfigDict(extra="forbid")
    map_id: str
    #: 这张图当前的版本号。译文与内容是**两份数据**，所以必须有一个数告诉读者
    #: "这份译文是照着哪一版内容读出来的"——否则"我刚保存完，怎么译文说它没过期"
    #: 这种问题无从判断。
    map_version: int
    lang: TargetLang
    lang_label: str
    nodes: list[NodeTranslation] = Field(default_factory=list)
    total: int = 0
    translated: int = 0
    stale: int = 0
    missing: int = 0
    #: 术语表里这条语向的条目数。界面据此显示"这张图有术语表"。
    glossary_terms: int = 0


class TranslateRequest(BaseModel):
    """`POST /mindmaps/{id}/translations` 的请求体。

    `node_ids` 是**可选子集**：一张图可能有一千个节点，而用户常常只改了一支。
    不给就是"这张图的全部节点"。

    `force` 的语义只有一条：**连没过期的也重译**。它不给 `stale` 开任何后门——
    过期译文本来就是"默认要重译"的那一批。
    """

    model_config = ConfigDict(extra="forbid")
    lang: TargetLang
    #: 上限与树的节点上限同口径（`MAX_TREE_NODES`）：一张图不可能有一千个以上的
    #: 节点，所以一个更长的 `node_ids` 一定是构造错了，而不是"这张图很大"。
    node_ids: list[str] | None = Field(default=None, max_length=MAX_TREE_NODES)
    force: bool = False


class TranslateFailure(BaseModel):
    """一批没译成的原因。**逐批报，不逐条**：模型一次给的是一批，整批不合规时
    "哪几条错了"没有意义（错的是那一次输出，不是某一条源文案）。"""

    model_config = ConfigDict(extra="forbid")
    #: 这一批的节点 id（前若干个，便于回查）。
    node_ids: list[str] = Field(default_factory=list)
    reason: str


class TranslateReport(BaseModel):
    """一次翻译的读数。它是**交付物的一半**：没有它，"这次到底译了什么"只能靠
    界面猜（而界面在下一轮才接）。

    `skipped` 与 `translated` 分开：跳过有两种（已经是目标语言 / 译文没过期），
    合起来报一个数会让"为什么这次一条都没动"读不出来。
    """

    model_config = ConfigDict(extra="forbid")
    map_id: str
    lang: TargetLang
    lang_label: str
    #: 落库的条数（含 `force` 与 stale 重译）。
    translated: int = 0
    #: 已经是目标语言、或译文没过期而没动的条数。
    skipped: int = 0
    #: 选中范围里一共多少条。
    considered: int = 0
    #: 术语表注入的条目数（这次翻译真的用上了几条）。
    glossary_used: int = 0
    #: 译后校验：源文案含这个术语、术语表规定了译法，而译文里没出现那个译法。
    glossary_missed: list[str] = Field(default_factory=list)
    #: 译后校验：源文案里有、而译文里没有原样保留的**标识符形状 token**
    #: （`Node.js` / `mind_map` / `v2.1`）。它是提示词里"不许把标识符也译了"那条
    #: 约束唯一能机械验的部分（见 `translate.service` 的模块 docstring）。
    rewritten_tokens: list[str] = Field(default_factory=list)
    #: 因为太长而只译了标题的条数（`detail` 超过 `DETAIL_LIMIT`）。**报出来而不是
    #: 静默跳过**：用户以为"整条都译完了"，而实际上一段两千字的说明还是中文。
    detail_deferred: int = 0
    failures: list[TranslateFailure] = Field(default_factory=list)
    #: 顶层切批数（按字数切出来的批数，见 `translate.service` 模块 docstring）。
    batches: int = 0
    #: 模型调用次数（一次调用一次钱）。**它会大于 `batches`**：折半重试的每个子批
    #: 都是一次独立调用。两个数分开报，是为了让"这次为什么贵了一倍"读得出来。
    calls: int = 0
    #: 折半重试次数。撞上长度上限（或其它可缩小的错误）时把一批劈成两半的次数。
    #: 它是"这张图曾经离失败有多近"的唯一读数——`failures` 为空不代表没撞过墙。
    retries: int = 0


class TranslateItem(BaseModel):
    """流里的一行译文：**刚落库的那几条**。

    与 `NodeTranslation` 分开是刻意的：那边是"读出来的全貌"（带 `source_hash` /
    `stale` / `updated_at`，这三个数要么是读时算的、要么是库里的时间戳），这边是
    "这一次译完的增量"。流里的每一条都刚写进库，所以它必然是 fresh 的——把
    `stale` 放进来只会给出一个永远是 `false` 的字段，而"永远为假的字段"读起来像
    "忘了算"。
    """

    model_config = ConfigDict(extra="forbid")
    node_id: str
    label: str
    detail: str | None = None


class TranslateFrame(BaseModel):
    """`POST …/translations/stream` 的一帧。

    ## 帧只有四种，用处各不相同

    | `type` | 什么时候 | 带什么 |
    |---|---|---|
    | `start` | 开流，第一帧 | 这张图多大（`total`）、这一轮要译多少（`considered`） |
    | `batch` | **每译完一批** | `items`（这几条译文）+ `done`（累计译完条数） |
    | `done` | 结束（成功或部分失败） | `report` + 读时算的 `stale` / `missing` |
    | `error` | 流内致命错误 | `message` |

    ## 为什么 `done` 要再回一次 `stale` / `missing`

    那两个数是**读时算的**（见 `store` 的模块 docstring），前端算不出来。逐条推送的
    过程中前端手里只有"我收到了几条"，它既不知道有几条过期、也不知道还有几条没译。
    流结束之后后端按库读一次全貌，把这两个数给出去——于是"半成品"那一刻界面上不会
    出现一个自己推导出来的数。
    """

    model_config = ConfigDict(extra="forbid")
    seq: int
    type: Literal["start", "batch", "done", "error"]
    map_id: str
    lang: TargetLang
    lang_label: str = ""
    #: 这张图的节点总数（画布上有多少条）。
    total: int = 0
    #: 这一轮选中要译多少条。**进度条的分母是它，不是 `total`**：一张已经译完的图
    #: 再点一次翻译，`considered` 是 0 而 `total` 是 121——用 `total` 当分母会显示
    #: 一个从 0% 开始、永远到不了 100% 的进度条。
    considered: int = 0
    skipped: int = 0
    #: 这一轮**已经译完并落库**的条数（累计）。
    done: int = 0
    stale: int = 0
    missing: int = 0
    #: `batch` 帧带的那几条。
    items: list[TranslateItem] = Field(default_factory=list)
    #: `done` 帧带的回执。
    report: TranslateReport | None = None
    #: 累计折半重试次数（进度旁边可以说"撞过 2 次上限，已自动缩小批次"）。
    retries: int = 0
    #: `error` 帧的原因。
    message: str = ""


class GlossaryTerm(BaseModel):
    """术语表的一条：源语言的词 → 目标语言里**必须**用的那个词。"""
    model_config = ConfigDict(extra="forbid")
    source_term: str = Field(min_length=1, max_length=100)
    target_term: str = Field(min_length=1, max_length=200)
    #: 给维护者看的备注（"这里的 mind 不译成 brain"）。**不进提示词**：提示词里
    #: 多一句解释就多一分"模型开始解释而不是翻译"的可能。
    note: str | None = Field(default=None, max_length=200)

    @field_validator("source_term", "target_term")
    @classmethod
    def strip_terms(cls, value: str) -> str:
        text = " ".join((value or "").split())
        if not text:
            raise ValueError("术语的源词与译法都不能为空白")
        return text

    @field_validator("note")
    @classmethod
    def blank_note_as_none(cls, value: str | None) -> str | None:
        return value if value and value.strip() else None


class GlossaryRequest(BaseModel):
    """`PUT /mindmaps/{id}/glossary` 的请求体：**整体替换**一种语向的术语表。

    整体替换而不是逐条增删，判据是"术语表是一份声明"：`mind map → 思维导图` 改成
    `mind map → 心智图` 时，用户改的是一件**决议**，不是一条记录。逐条 PUT 会让
    "删掉一条"与"改成另一条"变成两个动作，中间那一刻的术语表是不完整的，而翻译
    可能正好跑在那一刻。

    空的 `terms` 是合法请求，等于**清空**这张图这条语向的术语表（用户会说"这张图
    不需要术语表"）。
    """

    model_config = ConfigDict(extra="forbid")
    lang: TargetLang
    terms: list[GlossaryTerm] = Field(default_factory=list, max_length=200)

    @field_validator("terms")
    @classmethod
    def dedupe_terms(cls, value: list[GlossaryTerm]) -> list[GlossaryTerm]:
        """按 `source_term` 去重，**保留第一条**。

        重复的源词不是"多写了一遍"：同一张图里 `思维导图` 被规定了两个译法时，
        模型看到的是两句互相矛盾的指令——它会挑一句，而挑哪句没有判据。所以这里
        是硬去重而不是报错：报错会让"用户手滑加了两行"整份请求 422，而那时他刚
        整理好的整张术语表会一起丢掉。
        """
        seen: set[str] = set()
        unique: list[GlossaryTerm] = []
        for term in value:
            if term.source_term in seen:
                continue
            seen.add(term.source_term)
            unique.append(term)
        return unique


class GlossaryView(BaseModel):
    """`GET /mindmaps/{id}/glossary` 的响应。一条语向一份，`langs` 里没有的语向
    就是"这张图那条语向没有术语表"。"""

    model_config = ConfigDict(extra="forbid")
    map_id: str
    lang: TargetLang
    lang_label: str
    terms: list[GlossaryTerm] = Field(default_factory=list)


class LanguageGuess(BaseModel):
    """语言检测的单条结果。**它是要显示给用户的**，这是契约的一部分。

    为什么必须能显示：短文本的语言检测本身不可靠（节点是短标题，生成侧的上限
    甚至是十几个字），而它错了的失效形态很具体——把中文当日文，翻出来的东西
    用户一眼看去是一片乱码，却没有任何地方能告诉他"这一条被当成了日文"。
    所以检测结果逐条回，且 `confidence` 低的时候候选里带着另一个可能性。
    """

    model_config = ConfigDict(extra="forbid")
    node_id: str
    #: `TargetLang` 之一或 `UNDETERMINED`。
    lang: str
    #: 文字系统（`han` / `latin` / `cyrillic` / `hangul` / `kana` / `und`）。
    #: 与 `lang` 分开报，因为"这是汉字的文本，但它是中文还是日文"这个问题只有
    #: `lang` + `confidence` 两个数一起才说得清。
    script: str
    confidence: float = 0.0
    #: 另一种可能，按可信度降序。空的表示"没有第二可能"。
    alternatives: list[str] = Field(default_factory=list)


__all__ = [
    "LANG_LABELS",
    "UNDETERMINED",
    "TARGET_LANGS",
    "GlossaryRequest",
    "GlossaryTerm",
    "GlossaryView",
    "LanguageGuess",
    "NodeTranslation",
    "TargetLang",
    "TranslateFailure",
    "TranslateFrame",
    "TranslateItem",
    "TranslateReport",
    "TranslateRequest",
    "TranslationView",
]
