"""外部检索的**查询形状**：词条源只在查询像词条时才打。

这条回归线的起点是 2026-12-04 实测到的两件事：

1. **整句主题当检索词**。用户写"生成式 AI 在思维导图产品里的三个落地场景"，
   整句原样送进六个外部源，抓回 8 份只在词面上沾边的学术/新闻正文；骨架阶段
   直接采用那 8 篇的章节当分支，12 个一级分支成了"政府发展规划与目标 / 游戏与
   强化学习 / 数学与算法"——一棵树写的是维基条目的目录。
   "问句 → 检索词"那一层现在由 `external.plan_terms` 负责（它的用例在
   `tests/test_external_terms.py`），这里不再重复测。
2. **快懂百科每次都 404**。它只能按词条名精确命中（`/wiki/<词条名>`，`/search`
   被 robots 禁了），整句主题在它那里不可能有词条。网络实测是通的
   （`/wiki/蒲公英` 301 到词条页、0.27 秒），所以这不是网络故障，是**查询形状
   与源能力不匹配**；而每次 404 都往日志里记一条"快懂百科失败"，把真正的失败
   淹掉。这一半仍由本文件守着：`looks_like_entry` + `_source_available`。
"""

from __future__ import annotations

from urllib.parse import unquote

import httpx
import pytest

from app.knowledge import external


# ------------------------------------------------- 事故原句不许被当成词条名

#: 2026-12-03 那次事故的输入，以及"有没有空格"的几种变体。
_INCIDENT_SENTENCES = [
    "生成式 AI 在思维导图产品里的三个落地场景",
    "生成式AI在思维导图产品里的三个落地场景",
    "生成式AI 在思维导图产品里的三个落地场景",
    "思维导图产品里生成式 AI 的三个落地场景",
]


@pytest.mark.parametrize("question", _INCIDENT_SENTENCES)
def test_the_incident_sentence_is_not_entry_shaped(question):
    """事故原句不许被当成快懂百科的词条名去打 `/wiki/`。

    旧代码对无空格的那两条给出 `True`（20 字、不 `> 20`、没有空格），于是它会去
    打一个注定 404 的 URL，而那正是这次要消灭的噪音。
    """
    assert external.looks_like_entry(question) is False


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
