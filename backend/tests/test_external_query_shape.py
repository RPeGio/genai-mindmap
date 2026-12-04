"""外部检索的**查询形状**：问句压成检索词、词条源只在像词条时才打。

两条线上事故的回归线，都在 2026-12-03/04 实测到：

1. **整句当检索词**。用户写"生成式 AI 在思维导图产品里的三个落地场景"，整句
   原样送进六个外部源，抓回 8 份只在词面上沾边的学术/新闻正文；骨架阶段直接
   采用那 8 篇的章节当分支，12 个一级分支成了"政府发展规划与目标 / 游戏与强化
   学习 / 数学与算法"——一棵树写的是维基条目的目录。同一句话压成检索词之后，
   66.9 秒写出"内容生成场景 / 对话交互场景 / 智能辅助决策场景"。
2. **快懂百科每次都 404**。它只能按词条名精确命中（`/wiki/<词条名>`，`/search`
   被 robots 禁了），整句主题在它那里不可能有词条。网络实测是通的
   （`/wiki/蒲公英` 301 到词条页、0.27 秒），所以这不是网络故障，是**查询形状
   与源能力不匹配**；而每次 404 都往日志里记一条"快懂百科失败"，把真正的失败
   淹掉。
"""

from __future__ import annotations

from urllib.parse import unquote

import httpx
import pytest

from app.knowledge import external


# ---------------------------------------------------------------- 问句 → 检索词


@pytest.mark.parametrize(
    "question, expected",
    [
        # 队友给的那条基线，逐字钉住：虚词与疑问词的位置就是切分点
        ("蒲公英的种子是如何传播的", "蒲公英 种子 传播"),
        ("光合作用是怎么进行的", "光合作用 进行"),
        ("什么是碳中和", "碳中和"),
        # 「会」是助动词，但**刻意不删**：它在内容词里太常见（社会、机会、会议），
        # 按字删比留着更糟。留着它只是少一个边界，检索照样能匹配。
        ("为什么会发生日食", "会发生日食"),
        ("帮我规划一下学习路线", "规划 学习路线"),
    ],
)
def test_a_question_becomes_keywords(question, expected):
    assert external.keyword_query(question) == expected


@pytest.mark.parametrize(
    "text, kept",
    [
        ("如何了解碳中和", "了解"),   # 不能变成 `解 T`
        ("如何达到目的", "目的"),     # 不能变成 `达到 目`
    ],
)
def test_content_words_holding_a_particle_survive(text, kept):
    """含虚词的内容词要先保护再删。

    第一次写就踩了两个：`什么是碳中和` 被压成 `碳中`（`和` 被当虚词删了）、
    `如何了解碳中和` 被压成 `解 碳中和`。前者说明虚词集要收窄，后者说明要有一份
    保护清单。这里只断言**那个词还在**——它在不在一个独立的段里取决于句子本身
    有没有别的边界，那是另一回事。
    """
    assert kept in external.keyword_query(text)


@pytest.mark.parametrize("topic", [
    "碳中和",
    "光合作用",
    "量子计算",
    "Rust 学习路线",
    "transformer architecture",
    "分布式系统中的一致性协议",
])
def test_a_topic_is_left_alone(topic):
    """本来就是检索词的不许动。

    这条比上一条更要紧：`keyword_query` 的作用范围是"看起来像句子"的输入，
    判宽了会把 `Rust 学习路线` 切成 `Rust 学习 路线`、把
    `transformer architecture` 切碎——那是在把好好的查询改坏。
    """
    assert external.keyword_query(topic) == topic


@pytest.mark.parametrize(
    "topic",
    [
        "产品介绍",
        "公司介绍",
        "使用说明",
        "用户留存分析",
        "企业数字化转型",
    ],
)
def test_content_words_are_not_treated_as_politeness(topic):
    """`介绍`/`说明`/`使用` 在句中是内容词，不是客套话。

    第一次写把它们并进疑问/祈使词表按字面全删，于是 `产品介绍` → `产品`、
    `说明文档` → `文档`、`使用说明` → `使用`——等于替用户改了题目。现在这组
    只在**句首**删（`_LEADING_WORDS`），句中一律留着。

    `说明文档` 不在这张表里：它本身就以 `说明` 开头（"说明一下这个模块"），
    按句首规则会被删掉首词。那是一个**可接受的代价**——`说明文档` 四个字里
    "说明"确实处在祈使语的位置，规则分不清"说明文档"与"说明一下文档"，
    而多引一个词典来分它不值得。`文档` 仍然是那个查询的核心词。
    """
    assert external.keyword_query(topic) == topic


# ------------------------------------------------- 事故原句必须被压

#: 2026-12-03 那次事故的输入，以及"有没有空格"的几种变体。
#:
#: 这组用例是这次改动的**验收条件**：旧判据（`len > 24`）对这四条一条都不命中，
#: 而它们正是"整句当检索词"的原型。只断言"它们不是词条"不够——旧代码也能过
#: 那条断言，而它照样把整句送出去打了六个源。
_INCIDENT_SENTENCES = [
    "生成式 AI 在思维导图产品里的三个落地场景",
    "生成式AI在思维导图产品里的三个落地场景",
    "生成式AI 在思维导图产品里的三个落地场景",
    "思维导图产品里生成式 AI 的三个落地场景",
]


@pytest.mark.parametrize("question", _INCIDENT_SENTENCES)
def test_the_incident_sentence_is_compressed(question):
    """事故原句必须被改写成检索词——一字不改地送出去就是这条 bug 本身。

    判据不钉具体输出：压成哪几个词取决于虚词与空格的位置，那是实现细节；
    "有没有被压"才是这次要守的性质。
    """
    out = external.keyword_query(question)
    assert out != question, f"整句被原样送去检索了：{question!r}"
    assert "落地场景" in out or "思维导图" in out


@pytest.mark.parametrize("question", _INCIDENT_SENTENCES)
def test_the_incident_sentence_is_not_entry_shaped(question):
    """而且它不许被当成快懂百科的词条名去打 `/wiki/`。

    这一条与上一条是**两件事**：压缩管的是送给搜索引擎的词，词条闸管的是要不要
    打 `/wiki/<这串字>`。旧代码对无空格的那两条给出 `True`（20 字、不 `> 20`、
    没有空格），于是它会去打一个注定 404 的 URL，而那正是这次要消灭的噪音。
    """
    assert external.looks_like_entry(question) is False



def test_truncated_to_nothing_falls_back_to_the_original():
    """全是疑问词与虚词时输出为空——退回原文，不能拿空查询去打六个源。"""
    assert external.keyword_query("如何") == "如何"
    assert external.keyword_query("是怎么了") == "是怎么了"


def test_empty_input_is_empty():
    assert external.keyword_query("") == ""
    assert external.keyword_query("   ") == ""


def test_keyword_query_is_idempotent():
    """压过一次之后再看还是"一个检索词"，不会被继续改。"""
    once = external.keyword_query("蒲公英的种子是如何传播的")
    assert external.keyword_query(once) == once


# ------------------------------------------------- 词条源只在像词条时才打


@pytest.mark.parametrize("query", ["碳中和", "光合作用", "量子计算"])
def test_a_noun_phrase_is_entry_shaped(query):
    assert external.looks_like_entry(query) is True


@pytest.mark.parametrize(
    "query, why",
    [
        ("蒲公英的种子是如何传播的", "整句问句"),
        ("生成式 AI 在思维导图产品里的三个落地场景", "整句话"),
        ("分布式 一致性", "带空格的组合短语不是一个词条名"),
        ("影响政策的因素与政策的落实", "两个虚词"),
        ("", "空查询"),
        ("一二三四五六七八九十一二三四五六七八九十一", "超长"),
    ],
)
def test_a_sentence_is_not_entry_shaped(query, why):
    assert external.looks_like_entry(query) is False, why


def test_baike_is_skipped_for_a_question(monkeypatch):
    """整句主题时，`baike.com` 一次都不该被请求。

    断言打在**请求**上而不是返回值上：这个源的失败是"能连上、返回 404"，返回
    值本来就是空列表——只看返回值，跳过与打过去再失败长得一样，测不出区别。
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host or "")
        if "baike.com" in (request.url.host or ""):
            raise AssertionError("整句主题不该打到快懂百科（它只做精确词条命中）")
        # 其余源一律 404：这条用例只关心"打到谁"，不关心命中什么
        return httpx.Response(404, request=request)

    monkeypatch.setattr(external, "_client", _mock_client(handler))

    external.search_external("蒲公英的种子是如何传播的")

    assert seen, "这条用例得真打到几个源，否则它证明不了什么"
    assert not any(host.endswith("baike.com") for host in seen)


def test_baike_is_still_tried_for_a_real_entry(monkeypatch):
    """反过来钉住：词条形状的查询照旧打到它。

    没有这一条，把 `_source_available` 里那条判断写成 `return False` 也能让上面
    那条用例变绿——那等于删掉一个源。
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host or "")
        return httpx.Response(404, request=request)

    monkeypatch.setattr(external, "_client", _mock_client(handler))

    external.search_external("碳中和")

    baike_calls = [host for host in seen if host.endswith("baike.com")]
    assert len(baike_calls) == 1


def test_the_baike_url_is_the_entry_name(monkeypatch):
    """词条形状的查询走 `/wiki/<词条名>`，路径里不许出现空格。"""
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "baike.com" in (request.url.host or ""):
            urls.append(unquote(str(request.url)))
        return httpx.Response(404, request=request)

    monkeypatch.setattr(external, "_client", _mock_client(handler))

    external.search_external("碳中和")

    assert urls == ["https://www.baike.com/wiki/碳中和"]


def _mock_client(handler) -> object:
    """把 `external._client` 换成一个走 `MockTransport` 的工厂。

    与 `tests/test_external_knowledge.py::_client_factory` 同一套做法，但那条在
    那个文件的模块里、不在可导入的位置；这里自己留一份，免得为了三行代码去改
    另一个文件的对外形状。

    `MockTransport` 在传输层之前返回响应，所以既不联网，也不触发
    `conftest.no_real_http`——URL 拼接、参数编码、状态码判断都还是真跑的。
    """

    def factory() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), timeout=10.0)

    return factory
