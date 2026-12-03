"""统一来源模型（F05–F08）。

无论输入是文本、文档、图片还是语音，解析后都收敛成 Source，
生成流水线只认识 Source，不关心原始模态。
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# 元数据时间的唯一输出形状：UTC、秒级、`Z` 结尾。
# 秒级不是随手定的——混入毫秒会破坏字典序（`...00Z` 的 `Z` 排在 `...00.500Z`
# 的 `.` 之后），而检索前置过滤正是靠字典序比较时间。
ISO_SECONDS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# 引用原文（`SourceRef.quote`）的字数上限 = 300。
#
# 它原本是 `Field(max_length=300)` 里的一个内联字面量，而 `knowledge/service.py`
# 那边另写了一个 `LEAF_MAX_CHARS = 300` 并加注释说"不得超过 `SourceRef.quote` 的
# 300"。两处都是肉眼比对：内联字面量没法被 import，于是"不得超过"这句承诺只能靠
# 读注释的人记着。提到这里，才有第二个地方能引用它。
#
# 为什么两处**必须**相等（不是碰巧同值）：检索把命中的子块整段当 `evidence_quote`
# 回给模型，子块一超过它，这条命中就只能不给偏移——模型随即退回"只抄 quote、不写
# 区间"，逐字校验对这批命中整个失效。账在 `knowledge/service.py`
# 的 `LEAF_MAX_CHARS` 那段长注释里，断言在 `tests/test_shared_constants.py`。
SOURCE_REF_QUOTE_MAX_CHARS = 300


def to_utc_iso(value: str | None) -> str | None:
    """把任意 ISO8601 时间串归一化成 UTC 秒级 `...Z`；解析不了返回 None。

    这是格式化，不是"猜时间"：解不出来就是 None，绝不拿当前时间顶替——顶替
    出来的时间会让时间过滤静默放进错误的来源，比没有时间更难排查。

    归一化是过滤正确的前提：`2024-01-15T10:30:00+08:00` 与
    `2024-01-15T02:30:00Z` 是同一时刻，字典序却差得很远。来源侧与条件侧都先
    过这一道，`since`/`until` 才敢用字符串比较。
    """
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        # 没有时区就按 UTC：与 `MapRecord.updated_at`（SQLite 的 strftime 'now'）
        # 同口径。凭空假设本地时区会让同一份文档在开发机和服务器上差 8 小时。
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).strftime(ISO_SECONDS_FORMAT)


def blank_to_none(value: str | None) -> str | None:
    """空白当 None。

    Office 把没填的字段写成 `<dc:creator></dc:creator>`、PDF 的 `/Author`
    经常是空串、调用方也可能传 `"  "`。三者都该收敛成同一个值——否则"有作者
    但作者是空的"会和"没有作者"在过滤里表现不同（空串能匹配空前缀）。
    """
    if not value:
        return None
    text = value.strip()
    return text or None


def clean_tags(tags: list[str]) -> list[str]:
    """标签清洗：去首尾空白、丢空项、保序去重。

    来源侧（`SourceMetadata`）与条件侧（`knowledge.SourceFilter`）必须用同一套
    规则。任何一边多做或漏做，`" 预算 "` 与 `"预算"` 就比不上，过滤会静默失效
    ——不报错、只是筛不中，这种 bug 在界面上看不出来。
    """
    cleaned = [tag.strip() for tag in tags if tag and tag.strip()]
    return list(dict.fromkeys(cleaned))


def safe_http_url(value: str | None) -> str | None:
    """只留 http/https 的绝对地址，其余折成 None。

    这不是洁癖：`SourceMetadata.url` 会被前端直接塞进 `<a href>`，而 `javascript:`
    与 `data:` 在那里是可执行的。外部检索的地址由我们自己按 API 返回值构造，但
    "我们自己构造的"不是一条可以依赖的保证——`Source` 也能从请求体、库文件、
    模型输出那几条路进来。

    不做 URL 规范化（补斜杠、解 unicode 转义）：换个写法还是同一个地址，而改写
    过的链接如果和用户实际看到的原文不一致，排查引用时会更难对。
    """
    text = blank_to_none(value)
    if text is None:
        return None
    scheme, _, rest = text.partition("://")
    if not rest or scheme.strip().lower() not in ("http", "https"):
        return None
    return text


class SourceKind(str, Enum):
    text = "text"
    markdown = "markdown"
    document = "document"   # PDF / DOCX / PPTX
    image = "image"         # 手绘草图、截图
    audio = "audio"         # 录音、视频音轨
    # 外部检索抓回来的网页正文（维基百科等）。它**不是**用户上传的材料：
    # 内容可信度不同，所以类型也要能分开——界面据此提示"这是外部来源"，
    # 而不是把百科正文混进"我的材料"里。
    web = "web"
    # 学术论文（arXiv）。与 `web` 分开而不是共用一个外部分类：论文的原文地址
    # 通常是 abs 页，网页是条目页，将来要按来源类型做提示或过滤时这个区别有用。
    paper = "paper"


class SourceSpan(BaseModel):
    """来源定位，用于节点溯源。"""
    model_config = ConfigDict(extra="forbid")
    page: int | None = None
    start: int | None = None
    end: int | None = None


class SourceMetadata(BaseModel):
    """来源的描述性元数据：检索前过滤的依据，不参与正文解析。

    两类的来源完全不同，不要混：
      - `author` / `created_at` / `modified_at` **自动提取**。ingestion 层从文件
        自己写的元数据里读（DOCX 的 `docProps/core.xml`、PDF 的文档信息字典），
        确定性、零成本、不喂模型。
      - `category` / `tags` **只由调用方给**。文件里没有可靠出处，本轮也不做
        模型自动推断——推断错的分类会让检索静默漏掉正确来源，比没有分类糟。

    时间一律是 **ISO8601 UTC 秒级字符串**（`2024-01-15T02:30:00Z`），与
    `MapRecord.updated_at` 同口径。不用 `datetime` 对象：跨端传的是 JSON 字符串，
    在这里放 datetime 只会让序列化格式随 pydantic 版本漂移；而过滤靠时间的
    字典序比较，格式一变，比较就错。

    字段全部有默认值，所以旧请求、旧存档不带元数据也照常构造。
    """

    model_config = ConfigDict(extra="forbid")
    # 文档作者。自动提取：DOCX/PPTX/XLSX 取 `dc:creator`（缺失时退回
    # `cp:lastModifiedBy`），PDF 取 `/Author`。为 None 只表示"文件里没写"，
    # 不表示"这份文档没有作者"。
    author: str | None = None
    # 文档创建时间。自动提取：OOXML 的 `dcterms:created`、PDF 的 `creationDate`。
    created_at: str | None = None
    # 最后修改时间。自动提取：OOXML 的 `dcterms:modified`、PDF 的 `modDate`。
    modified_at: str | None = None
    # 业务分类（"财务"、"实验报告"……）。文件里没有可靠出处，只由调用方给。
    category: str | None = None
    # 自由标签。同上，只由调用方给；ingestion 永远不填这两项。
    tags: list[str] = Field(default_factory=list)
    # 原文地址。**外部检索专用**（维基条目页、arXiv 的 abs 页），用户上传的材料
    # 没有"原文地址"这个概念，留 None。
    #
    # 它让"自动填充/验证节点内容"这条链闭环：节点引用的 quote 出自哪篇论文、
    # 哪个百科条目，用户点一下就能自己核对。只接受 http/https（`safe_http_url`），
    # 因为前端会把它渲染成可点击链接。
    url: str | None = None
    # 抓取时的原始字符数。外部正文按 8000 字入库截断（
    # `knowledge.external.TEXT_MAX_CHARS`），没有这个数字，"模型只看了开头"与
    # "这条本来就短"在界面上长得一模一样。
    raw_chars: int | None = Field(default=None, ge=0)
    # 外部搜索源**自己给的**两个排序元数据。只有 DeepSeek Search 会填，其余五源
    # （维基 / 快懂百科 / arXiv / OpenAlex / Crossref）留 None——它们不提供可信的
    # 相关性分（见 `knowledge.external.ExternalHit` 的 docstring）。
    #
    # 两者**都不参与我们的检索打分**：那条路是 BM25 + 向量 + RRF，跨查询不可比的外部
    # 分数混进去只会让名次变成两种口径的混合。它们的用途只有两个——界面上回答"这条
    # 为什么排在前面"，以及排障时区分"我们筛错了"与"源头就给了这一条"。
    #
    # `authority` 是搜索侧对**站点**的权威度评级（实测取值 4，量程未知，所以只校验
    # 非负），`rerank_score` 是它对**这一条与 query** 的相关性分（实测 1.75–2.02，
    # 同一个 query 内可比、跨 query 不可比）。
    authority: int | None = Field(default=None, ge=0)
    rerank_score: float | None = None

    @field_validator("created_at", "modified_at")
    @classmethod
    def _normalize_time(cls, value: str | None) -> str | None:
        """时间一律先归一化成 UTC 秒级；解析不了折成 None。

        这一步不是洁癖。调用方（用户标注、外层模型）常直接写 `2024-01-15`
        或带偏移的 `+08:00`；不在这里折平，检索时的时间比较就会把"同一天"
        判成不等——`"2024-01-15" < "2024-01-15T00:00:00Z"` 是字符串比较的
        必然结果，于是一份 1 月 15 日的文档会被 `since=2024-01-15` 漏掉。

        解析不了就折 None：与自动提取同一条规矩——宁可"没有时间"
        （时间过滤会把它排除），也不要留一个无法比较的脏字符串。
        """
        return to_utc_iso(value)

    @field_validator("author", "category")
    @classmethod
    def _blank_text_is_none(cls, value: str | None) -> str | None:
        return blank_to_none(value)

    @field_validator("url")
    @classmethod
    def _http_url_only(cls, value: str | None) -> str | None:
        return safe_http_url(value)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        return clean_tags(value)


class AudioSentence(BaseModel):
    """音频里的一句话，以及它在**原始录音**中的位置。

    时间是从整段录音开头算的毫秒偏移，不是相对于某个切片。切片识别时
    由服务层按段的起点平移过——否则第二段的所有时间会从 0 重新开始，
    节点会指回错误的位置。

    只保留句级粒度。词级时间戳接口也返回，但节点引用用不到那么细，
    存下来只会让契约和前端都变重。
    """
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)
    begin_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=100)
    kind: SourceKind
    filename: str | None = None
    text: str | None = None          # 抽取后的纯文本；未解析成功时为 None
    span: SourceSpan | None = None
    status: Literal["pending", "parsed", "failed"] = "pending"
    error: str | None = None
    # 实际得到内容的页数。与 span.page（整份文档共几页）不是一回事：
    # 51 页的 PDF 只处理前 50 页时 span.page = 51、parsed_pages = 50；
    # 中间有页识别失败时它还会更小。只有分页格式（PDF）才有意义，其余留 None。
    parsed_pages: int | None = None
    # 是否因 MAX_PAGES 被截断：后半截根本没处理过。
    # 必须显式告诉调用方——否则用户拿到的是一份缺了尾巴的正文，
    # 界面却显示"解析成功"，导图会静默漏掉后面的章节。
    truncated: bool = False
    # 处理过的页里，彻底没拿到内容的页码（1 起）。
    # 与 truncated 语义不同：那个是"没处理到"，这个是"处理了但中间有洞"。
    # 两者对用户的含义不一样，合并成一个布尔值会给出自相矛盾的提示
    # （"共 3 页，仅处理前 3 页"这种）。
    failed_pages: list[int] = Field(default_factory=list)
    # 语音来源的音频时长（秒）。文档用 parsed_pages 表示"处理了多少"，
    # 语音用时长更贴切：转写结果没有页的概念，用户关心的是"这段录音多长"。
    # 其余模态留 None。
    duration_seconds: float | None = None
    # 逐句时间戳。只有语音来源会填，供节点引用指回"这句话在第几秒"。
    # 其余模态为空列表，不要用 None——前端少一个空值判断。
    sentences: list[AudioSentence] = Field(default_factory=list)
    # 描述性元数据（作者/时间/分类/标签）。默认空对象而不是 None：检索前置
    # 过滤要读 `source.metadata.author`，空对象与"全字段 None"在过滤语义上
    # 完全等价，却让调用方少一层 None 判断。
    metadata: SourceMetadata = Field(default_factory=SourceMetadata)
    # 正文指纹（`sha256(text)` 的十六进制），知识库的去重键（`library_sources`
    # 上的 `UNIQUE(content_hash)`）。
    #
    # 写入方只有一个：`ingestion.service.parse_bytes` 的**唯一出口**，时机是正文
    # 定稿之后（`_normalize_markdown` 已跑完、按上下文截断之前）。这两条都不能挪：
    # 早算会得到与正文对不上的指纹，而指纹就是唯一键——对不上会把两份不同的正文
    # 判成同一份（静默丢数据），或者把同一份判成两份（重复入库）。
    #
    # 它仍然**不是权威值**：正文在下游还可能被调用方编辑或截断，所以落库方
    # `knowledge.library.ingest` 对收到的正文重算一次，只有两者不一致时才记一条
    # warning 并以正文为准。
    content_hash: str | None = None
    # **图片材料**的字节在媒体仓里的 digest（`sha256 + 扩展名`，见
    # `ingestion/media.py`）。只有 `kind == "image"` 的来源可能有它，其余一律 `None`。
    #
    # 为什么它必须存在：`Node.image` 存的是引用，而位图得有个地方待着。这份字节
    # 本来就要被读一遍（OCR 成文本），在那个时刻落盘，等于"节点引用的图就是材料里
    # 那张图"，不需要第二份副本。
    #
    # 为什么是 digest 而不是 URL：URL 是**怎么取**（可能换前缀、换域名），digest 是
    # **是什么**。存 URL 会让"改一下部署的路径前缀"变成一次数据迁移。
    media_ref: str | None = None


class SourceIdentity(BaseModel):
    """一份来源**在生成结束之后**的身份：id + 人认得出的那几个字段，**不带正文**。

    为什么需要它：生成链路开流之前会把材料入库，而库给的是另一个持久 id
    （`knowledge/remember.py::remember_sources`）。导图里 `source_refs.source_id`
    记的是持久 id，调用方手里那份"材料清单"（ingestion 的应答）却是请求内 uuid。
    两套 id 并存时，只有一方知道怎么换算——前端从前靠 SSE 的 `mapping` 就地改写；
    不带前端那一层的调用方（脚本、移动端、第三方集成）没有任何地方能看到换算结果，
    于是拿原 id 去 `/optimization/check` 会得到满屏 `SOURCE_TEXT_UNAVAILABLE`。

    所以 SSE 的 `sources` 帧除了 `mapping`（旧 id → 新 id）还带上**这份清单**：
    它就是"最终版本的来源列表"，`id` 逐个等于导图里 `source_refs` 用的那个。
    客户端拿 id 对正文（自己的正文按 `mapping` 换 id，或者直接按顺序对）就闭环了。

    **不带正文**：50 份材料 × 4000 字塞进一个 SSE 帧，既撑大帧也把材料正文
    复制到了事件流里——正文只有调用方自己有，事件只需要给身份。
    """

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    kind: SourceKind
    filename: str | None = None
    status: Literal["pending", "parsed", "failed"] = "pending"
    # 正文长度（码点）。客户端用它核对"这份材料我看过，只是换了个 id"。
    chars: int = Field(default=0, ge=0)

    @classmethod
    def of(cls, source: Source) -> "SourceIdentity":
        """从一份 `Source` 摘出身份。正文不进结果，只留长度。"""
        return cls(
            id=source.id,
            kind=source.kind,
            filename=source.filename,
            status=source.status,
            chars=len(source.text or ""),
        )


class SourceUsage(BaseModel):
    """整张导图使用过的来源摘要；不代表具体节点已建立证据链接。"""
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=100)
    kind: SourceKind
    filename: str | None = None
    char_count: int = Field(ge=1)
    # 原文地址（外部检索的来源才有）。放摘要里而不是只放 `Source.metadata`：
    # 保存的导图**不带** `Source`，重新打开时手里只有这份摘要——只把它留在
    # `Source` 上，等于"这一轮能看到链接、下次打开就没了"。
    #
    # 它不参与任何校验：引用可信与否由 `source_refs` 决定，这个字段只负责"点得开"。
    url: str | None = None
    # **图片材料的字节位置**（媒体仓里的 digest）。与 `url` 放这里的理由逐字相同：
    # 保存的导图不带 `Source`，而 `Node.image.ref` 指向的是 `source_id`——只看摘要
    # 的读者（导出、重开一张图、对齐评估）必须能从这里走完 `source_id → 字节` 这一步。
    #
    # 它不参与校验：一条配图引用合不合法，判的是"这份来源的 `kind` 是不是 image"
    # （`mindmap._image_source_ids`）。`media_ref` 为空只表示"字节没存下来"，那时
    # 引用仍然是结构合法的，只是画不出图——导出会给 `alt` 与一个取不到的地址，
    # 而"图没存下来"该由部署告警，不该让整张图 422。
    media_ref: str | None = None

    @field_validator("url")
    @classmethod
    def _http_url_only(cls, value: str | None) -> str | None:
        return safe_http_url(value)


class SourceRef(BaseModel):
    """节点引用。字符区间以原始 Source.text 为准，使用从零开始的 [start, end)。

    第一层只校验字段；来源关联和原文匹配分别由导图契约与服务层校验。
    """
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=100)
    page: int | None = Field(default=None, ge=1, strict=True)
    start: int | None = Field(default=None, ge=0, strict=True)
    end: int | None = Field(default=None, ge=0, strict=True)
    quote: str | None = Field(default=None, max_length=SOURCE_REF_QUOTE_MAX_CHARS)

    @field_validator("source_id")
    @classmethod
    def source_id_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("引用的来源 ID 不能为空白")
        return value

    @field_validator("quote")
    @classmethod
    def blank_quote_as_none(cls, value: str | None) -> str | None:
        return value if value and value.strip() else None

    @model_validator(mode="after")
    def validate_range(self) -> SourceRef:
        if (self.start is None) != (self.end is None):
            raise ValueError("引用的 start 和 end 必须同时提供")
        if self.start is not None and self.end is not None and self.end <= self.start:
            raise ValueError("引用的 end 必须大于 start")
        return self


class CreateTextSourceRequest(BaseModel):
    """最小可用入口：直接贴文本。"""
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=10000)
    kind: Literal[SourceKind.text, SourceKind.markdown] = SourceKind.text


class CreateTextSourceResponse(BaseModel):
    """上传一份文件的结果：主材料 + 随它一起解析出来的**附带材料**。

    `attachments` 目前只有一个来源：带图 PDF 里那些嵌图（`ingestion/pdf_images.py`）。
    它们各自是一份完整的 `Source`（有自己的 id、正文描述、`media_ref`），按页序
    排列，语义是"这份文档里还有这些东西，请把它们也当成材料送去生成"。

    **为什么是并列的 `Source`，而不是文档 Source 上的一个字段。** 配图链只认
    `kind == "image"` 的**来源**（`agent.tools._image_materials` 与
    `contracts.mindmap._image_source_ids` 用的是同一个判据，后者是机械可验的那一半）。
    把图挂成文档 Source 的子字段，就得同时改这两处判据、以及 `NodeImage.ref` 的寻址
    模型（它现在与 `source_refs` 一样，只是一个 `source_id`）。让每张图成为独立来源，
    则生成侧一行都不用改——这是"图片材料"那条路能被直接复用过来的全部原因。

    客户端**必须把它们一起放进生成请求的 `sources`**：不放的话，某个 `image.ref`
    就指向了本次输入之外的东西，契约会把整棵树判成 `invalid_tree`。

    缺省空列表：纯文字 PDF、扫描件、以及除文档之外的所有上传都返回 `[]`。
    """

    source: Source
    attachments: list[Source] = Field(default_factory=list)


class FetchUrlRequest(BaseModel):
    """按 URL 读一篇网页 → 变成一份材料（`POST /api/knowledge/fetch`）。

    `url` 的上限 2000：实测正常的落地页地址在 100–300 字符，2000 是"带一长串
    query 参数的搜索页"的量级；再长就不是一个能读的地址了。`min_length=1` 让空串
    在契约层 422，而不是穿过校验去发一个必然失败的请求。

    这里**不校验 scheme**：`safe_http_url` 那条规矩是"只往 `<a href>` 里放"，而
    这个字段是**要去请求的地址**——判据在服务层（`external._deepseek_fetch` 只收
    http/https），两处各判一次会让"哪一层负责拒绝"变含糊。
    """
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2000)
