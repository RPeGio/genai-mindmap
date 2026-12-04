"""检索相关性判定（`external.filter_by_relevance`）：判一批、丢不相关的、失败即不裁。

这一层的失败方向与前面两道闸**相反**：它扔的不是"看起来相关的东西"，而是**用户
真正需要的材料**。所以每条用例都在钉两件事——判对了谁被丢，以及**判不出来时一条
都不许丢**。

七组：

  1. 开关：默认开、显式关；
  2. 解析：合法裁决、以及五种"不合法"（未知 id / 漏 id / 重复 / 交叠 / 形状错）；
  3. 裁剪：丢无关、保原序、理由跟着走；
  4. 全判无关：一份不留（0 份材料），材料入口不崩、日志写清"判掉了"；
  5. 降级：抛异常 / 超时 / 非法 JSON → 原列表、原顺序、同一批对象；
  6. 接线：判定排在转 `Source` / 入库**之前**，且吃的是检索那一路的原话；
  7. 日志：`材料入口` 那一行追加的三种说法，以及关着时逐字不变。
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from app.agent import tools as tools_module
from app.agent.contracts import AgentRunRequest, RunContext
from app.knowledge import external


def _hit(
    title: str,
    text: str = "",
    *,
    source_name: str = "openalex",
    url: str = "https://example.invalid/x",
) -> external.ExternalHit:
    return external.ExternalHit(
        title=title, text=text, url=url, source_name=source_name,
        fetched_at="2026-01-01T00:00:00Z", language="zh", raw_chars=len(text),
    )


#: 线上那一轮的原样：6 份里 3 份是另一个"蒲公英"（散文 / 教案 / 医药年会）。
_PUGONGYING = [
    _hit("因风飞扬 落地即生——我心中的“蒲公英”", "蒲公英飘走了，像一段回不去的时光。"),
    _hit("第一册《蒲公英的种子》微型教案", "认识蒲公英的种子，了解种子靠风传播。"),
    _hit("文化IP在高校心理健康教育中的赋能作用", "以蒲公英文化IP为例谈心理育人。"),
    _hit("在观察想象中发展思维和语言——《蒲公英》教学", "语文课文《蒲公英》的教学设计。"),
    _hit("蒲公英第八届（天津）年会召开医药行业", "蒲公英医药公司第八届年会日前召开。"),
    _hit("在志愿服务中传播中医药文化的探索", "蒲公英志愿服务品牌的传播路径。"),
]

#: 线上实测的那份裁决：只留 m2，其余五条各带一句理由。
_VERDICT = {
    "relevant": ["m2"],
    "irrelevant": [
        {"id": "m1", "why": "抒情散文，非讲种子传播"},
        {"id": "m3", "why": "讲文化IP心理教育"},
        {"id": "m4", "why": "课文教学，非植物传播"},
        {"id": "m5", "why": "医药公司年会"},
        {"id": "m6", "why": "志愿服务品牌传播"},
    ],
}


def _sender(verdict, *, seen: list | None = None, raises: Exception | None = None):
    """假模型出口：记下每一次 (system, user)，返回给定裁决。"""

    async def chat(system: str, user: str, **kwargs):
        if seen is not None:
            seen.append((system, user, kwargs))
        if raises is not None:
            raise raises
        return verdict

    return chat


@pytest.fixture(autouse=True)
def _judge_switched_on(monkeypatch):
    """本文件的默认前提是"判定开着"。

    `tests/conftest.py` 把 `MINDMAP_EXTERNAL_JUDGE` 置 0（它会让既有那些按三段回放
    模型替身的用例多发一次调用），所以这里显式打开——否则每条用例都在测"关着"。
    """
    monkeypatch.setenv(external.JUDGE_ENV, "1")


def _filter(hits, *, goal: str = "蒲公英的传播", chat=None):
    return asyncio.run(
        external.filter_by_relevance(goal, hits, chat=chat))


# ---------------------------------------------------------------- 1 开关


def test_the_judge_is_on_by_default(monkeypatch):
    """线上默认**开**：它是那道缺陷的修复本身，关掉等于让线上继续长出别的蒲公英。"""
    monkeypatch.delenv(external.JUDGE_ENV, raising=False)
    assert external.judge_enabled() is True


@pytest.mark.parametrize("value", ["0", "off", "no", "false"])
def test_an_explicit_off_switch_is_off(monkeypatch, value):
    monkeypatch.setenv(external.JUDGE_ENV, value)
    assert external.judge_enabled() is False


def test_switched_off_makes_zero_model_calls(monkeypatch):
    """关着时一次调用都不发：这是"关掉 = 改动前"的第一条可执行证据。"""
    monkeypatch.setenv(external.JUDGE_ENV, "0")
    seen: list = []
    hits, report = _filter(_PUGONGYING, chat=_sender(_VERDICT, seen=seen))
    assert seen == []
    assert hits == list(_PUGONGYING) and report is None


# ---------------------------------------------------------------- 2 解析


def test_a_full_verdict_parses():
    judgement = external.parse_judgement(_VERDICT, len(_PUGONGYING))
    assert judgement is not None
    assert judgement.relevant == ("m2",)
    assert [key for key, _why in judgement.irrelevant] == ["m1", "m3", "m4", "m5", "m6"]
    assert judgement.irrelevant[0] == ("m1", "抒情散文，非讲种子传播")


def test_a_fenced_json_string_parses():
    """注入缝给的可能是原文（带 ``` 围栏）：与 `parse_model_json` 同一条容忍度。"""
    raw = "```json\n{\"relevant\": [\"m2\"], \"irrelevant\": [" + ", ".join(
        f'{{"id": "m{index}", "why": "无关"}}' for index in (1, 3, 4, 5, 6)) + "]}\n```"
    judgement = external.parse_judgement(raw, len(_PUGONGYING))
    assert judgement is not None and judgement.relevant == ("m2",)


@pytest.mark.parametrize(
    "raw",
    [
        # 未知 id：说明编号错位，按它对号入座等于随机裁几条。
        {"relevant": ["m9"], "irrelevant": []},
        # 漏 id：剩下那几条既不能默认算相关，也不能默认算无关。
        {"relevant": ["m2"], "irrelevant": [{"id": "m1", "why": "x"}]},
        # 同一条两边都有。
        {"relevant": ["m2"], "irrelevant": [{"id": "m2", "why": "x"}]},
        # 形状错。
        {"relevant": "m2", "irrelevant": []},
        {"relevant": ["m2"], "irrelevant": [{"why": "没有 id"}]},
        ["m2"],
        "",
    ],
)
def test_an_illegal_verdict_is_refused(raw):
    assert external.parse_judgement(raw, len(_PUGONGYING)) is None


def test_a_verdict_without_reasons_still_parses():
    """缺理由不作废整批：判定本身可用，日志里退回标题（见 `_judge_note`）。"""
    raw = {"relevant": ["m2"], "irrelevant": [
        {"id": key} for key in ("m1", "m3", "m4", "m5", "m6")]}
    judgement = external.parse_judgement(raw, len(_PUGONGYING))
    assert judgement is not None and judgement.irrelevant[0] == ("m1", "")


# ---------------------------------------------------------------- 3 裁剪


def test_irrelevant_ones_are_dropped_in_the_original_order():
    judgement = external.parse_judgement(_VERDICT, len(_PUGONGYING))
    assert judgement is not None
    kept, report = external.apply_judgement(_PUGONGYING, judgement)

    assert [hit.title for hit in kept] == ["第一册《蒲公英的种子》微型教案"]
    assert report["dropped"] == 5 and report["kept"] == 1
    assert [key for key, _why, _title in report["items"]] == ["m1", "m3", "m4", "m5", "m6"]


# ---------------------------------------------------------------- 4 全判无关


def test_all_irrelevant_drops_everything():
    """**判无关就一份不留，哪怕 0 份**（2026-12 用户裁定，删掉了原来的"留最高分两份"）。

    留下来的两份"判官说它无关"的材料会把噪声原样送进树里——那条跑题分支就是这么长
    出来的；而 0 份材料只是退化到"按主题生成"，那是材料入口**已有**的一条分支。
    """
    hits = [
        _hit("蒲公英第八届（天津）年会召开", "蒲公英医药公司年会。"),
        _hit("蒲公英 种子 传播", "蒲公英的种子靠风传播，冠毛带着种子飞。"),
        _hit("在志愿服务中传播中医药文化", "蒲公英志愿服务品牌。"),
    ]
    raw = {"relevant": [], "irrelevant": [
        {"id": "m1", "why": "医药年会"}, {"id": "m2", "why": "散文"},
        {"id": "m3", "why": "志愿品牌"}]}
    judgement = external.parse_judgement(raw, len(hits))
    assert judgement is not None
    kept, report = external.apply_judgement(hits, judgement)

    assert kept == []
    assert report == {"candidates": 3, "kept": 0, "dropped": 3,
                      "items": (("m1", "医药年会", hits[0].title),
                                ("m2", "散文", hits[1].title),
                                ("m3", "志愿品牌", hits[2].title)),
                      "reason": None}


def test_zero_materials_do_not_break_the_intake(monkeypatch):
    """全判无关 → 材料入口拿到 0 份，**不抛异常**，且日志写清"丢掉了几份"。"""
    monkeypatch.setenv("MINDMAP_EXTERNAL_KNOWLEDGE", "1")
    monkeypatch.setattr(
        tools_module.external_knowledge, "search_external",
        lambda query, *, limit=8: list(_PUGONGYING))
    monkeypatch.setattr(tools_module.knowledge_library, "ingest",
                        lambda source: "id")   # 一份都不该入库
    raw = {"relevant": [], "irrelevant": [
        {"id": f"m{index}", "why": "无关"} for index in range(1, len(_PUGONGYING) + 1)]}
    monkeypatch.setattr(tools_module, "chat_async", _sender(raw))

    ctx = RunContext(request=AgentRunRequest(goal="蒲公英的传播"))
    intake = asyncio.run(tools_module._intake("蒲公英的传播", ctx))

    assert intake.sources == [] and intake.full_text_chars == 0
    assert intake.full_text is False
    assert intake.external is not None
    assert intake.external.hits == len(_PUGONGYING)      # 抓取数仍在
    assert intake.external.judge["dropped"] == len(_PUGONGYING)
    assert "丢 6 份" in tools_module._judge_note(intake.external.judge)


def test_the_stage_text_says_they_were_all_irrelevant():
    """三种"空"必须分开说：没有搜到 / 没能入库 / 全判无关。"""
    fetch = tools_module._ExternalFetch([], 6, 1.0, None, False,
                                        {"candidates": 6, "kept": 0, "dropped": 6,
                                         "items": (), "reason": None})
    assert tools_module._external_stage_text(fetch) == \
        "找到 6 条外部资料，均与本主题无关，未采用"
    # 没判过的那种空仍然是老话（"没能存进资料库"）。
    assert tools_module._external_stage_text(
        tools_module._ExternalFetch([], 6, 1.0, None, False)) == \
        "找到 6 条外部资料，但没能存进资料库"


def test_a_single_candidate_is_judged_too():
    """一份候选也判：一份材料同样可能跑题（单独回来的「蒲公英年会」就是）。"""
    seen: list = []
    hits = [_hit("蒲公英第八届（天津）年会召开", "蒲公英医药公司年会。")]
    raw = {"relevant": [], "irrelevant": [{"id": "m1", "why": "医药年会"}]}
    kept, report = _filter(hits, chat=_sender(raw, seen=seen))
    assert seen and report is not None and report["dropped"] == 1
    assert kept == []


def test_too_many_candidates_are_not_judged():
    """超过 `JUDGE_MAX_ITEMS` 份不判：prompt 会线性变长，而"一份没裁"是安全的失效方向。"""
    hits = [_hit(f"蒲公英 {index}", "蒲公英。") for index in range(external.JUDGE_MAX_ITEMS + 1)]
    seen: list = []
    _, report = _filter(hits, chat=_sender(_VERDICT, seen=seen))
    assert seen == [] and report is None


# ---------------------------------------------------------------- 5 降级


def _same_batch(left, right) -> bool:
    """两批命中是不是**同一批对象、同一顺序**（"逐字节相同"的可执行版本）。"""
    return len(left) == len(right) and all(a is b for a, b in zip(left, right))


def test_a_failed_call_keeps_every_hit():
    hits, report = _filter(_PUGONGYING, chat=_sender(None, raises=RuntimeError("401")))
    assert _same_batch(hits, _PUGONGYING)
    assert report is not None and report["dropped"] == 0 and report["reason"]


def test_a_timeout_keeps_every_hit():
    hits, report = _filter(_PUGONGYING, chat=_sender(None, raises=asyncio.TimeoutError()))
    assert _same_batch(hits, _PUGONGYING)
    assert report is not None and report["dropped"] == 0


def test_an_illegal_answer_keeps_every_hit():
    hits, report = _filter(_PUGONGYING, chat=_sender("我不知道"))
    assert _same_batch(hits, _PUGONGYING)
    assert report is not None and report["reason"]


# ---------------------------------------------------------------- 6 接线


def test_the_verdict_reason_is_the_model_s():
    """理由原样进报告：日志里那句"为什么丢"必须是判官说的，不是我们编的。"""
    _, report = _filter(_PUGONGYING, chat=_sender(_VERDICT))
    assert report is not None
    assert report["items"][0][1] == "抒情散文，非讲种子传播"


def test_judging_happens_before_anything_is_ingested(monkeypatch):
    """判定在**转 `Source` / 入库之前**：被丢掉的材料不进库、也不付入图的抽取成本。"""
    monkeypatch.setenv(external.JUDGE_ENV, "1")
    monkeypatch.setattr(
        tools_module.external_knowledge, "search_external",
        lambda query, *, limit=8: list(_PUGONGYING))
    ingested: list[str] = []

    def fake_ingest(source):
        ingested.append(source.filename)
        return f"id-{len(ingested)}"

    monkeypatch.setattr(tools_module.knowledge_library, "ingest", fake_ingest)
    monkeypatch.setattr(
        tools_module, "chat_async", _sender(_VERDICT))

    ctx = RunContext(request=AgentRunRequest(goal="蒲公英的传播"))
    fetch = asyncio.run(tools_module._external_sources("蒲公英 传播", ctx))

    assert ingested == ["openalex: 第一册《蒲公英的种子》微型教案"]
    assert fetch.hits == len(_PUGONGYING)      # 抓取数不变
    assert len(fetch.sources) == 1             # 入库/入图的只有留下的
    assert fetch.judge is not None and fetch.judge["dropped"] == 5


def test_a_failed_judge_ingests_exactly_what_it_would_have(monkeypatch):
    """开着而调用失败时，入库的那批与关着时**逐条相同**。"""
    monkeypatch.setattr(
        tools_module.external_knowledge, "search_external",
        lambda query, *, limit=8: list(_PUGONGYING))

    def run(judge_value: str, sender) -> list[str]:
        monkeypatch.setenv(external.JUDGE_ENV, judge_value)
        ingested: list[str] = []
        monkeypatch.setattr(tools_module.knowledge_library, "ingest",
                            lambda source: (ingested.append(source.filename), "id")[1])
        monkeypatch.setattr(tools_module, "chat_async", sender)
        ctx = RunContext(request=AgentRunRequest(goal="蒲公英的传播"))
        asyncio.run(tools_module._external_sources("蒲公英 传播", ctx))
        return ingested

    off = run("0", _sender(None, raises=RuntimeError("不该被调用")))
    broken = run("1", _sender(None, raises=RuntimeError("boom")))
    assert off == broken == [f"openalex: {hit.title}" for hit in _PUGONGYING]


def test_the_judge_reads_the_same_text_as_retrieval(monkeypatch):
    """★ 判定与检索吃**同一句话**（`_intake` 的 `query_text`），不是压缩后的 `topic`。

    上一轮修过这个错位（`_retrieval_topic`）：检索吃原话、`主题：` 那一行吃名词短语。
    判定这一层必须跟检索同源，否则"按原话搜回来一批，按名词短语判它们相不相关"。
    """
    monkeypatch.setenv("MINDMAP_EXTERNAL_KNOWLEDGE", "1")
    seen: dict[str, str] = {}

    async def fake_external(topic, ctx, *, judge_goal=""):
        seen["query"], seen["judge_goal"] = topic, judge_goal
        return tools_module._ExternalFetch([], 0, 0.0)

    monkeypatch.setattr(tools_module, "_external_sources", fake_external)
    ctx = RunContext(request=AgentRunRequest(goal="蒲公英的传播"))
    asyncio.run(tools_module._intake("蒲公英", ctx, retrieval_topic="蒲公英的传播"))

    assert seen["judge_goal"] == "蒲公英的传播"
    # 压缩后的 `topic`（"蒲公英"，三个字）不能是判定的输入：那样"按原话搜回来一批、
    # 按名词短语判它们"，两处问的就不是同一件事。
    assert seen["judge_goal"] != "蒲公英"


def test_the_report_is_none_when_the_switch_is_off(monkeypatch):
    """关着时 `_ExternalFetch.judge` 是 None：`data["external"]["judge"]` 因此不出现，
    `data` 的键集与改动前逐字节相同（既有那批"比键集"的用例靠这一条不红）。"""
    monkeypatch.setenv(external.JUDGE_ENV, "0")
    monkeypatch.setattr(
        tools_module.external_knowledge, "search_external",
        lambda query, *, limit=8: list(_PUGONGYING))
    monkeypatch.setattr(tools_module.knowledge_library, "ingest", lambda source: "id")

    ctx = RunContext(request=AgentRunRequest(goal="蒲公英的传播"))
    fetch = asyncio.run(tools_module._external_sources("蒲公英 传播", ctx))
    assert fetch.judge is None
    assert len(fetch.sources) == len(_PUGONGYING)


# ---------------------------------------------------------------- 7 日志


def _note(report) -> str:
    return tools_module._judge_note(report)


def test_the_log_names_every_dropped_item_with_its_reason():
    _, report = _filter(_PUGONGYING, chat=_sender(_VERDICT))
    note = _note(report)
    assert note == ("｜判相关性：丢 5 份（m1 抒情散文，非讲种子传播 / m3 讲文化IP心理教育 / "
                    "m4 课文教学，非植物传播 / m5 医药公司年会 / m6 志愿服务品牌传播）")


def test_the_log_says_so_when_nothing_was_dropped():
    """判过、全留也要说：它与"没判"是两件事，混成一句话就没人知道判定跑过。"""
    raw = {"relevant": ["m1", "m2", "m3"], "irrelevant": []}
    kept, report = _filter([_hit(f"蒲公英 {i}", "蒲公英。") for i in range(3)],
                           chat=_sender(raw))
    assert len(kept) == 3
    assert _note(report) == "｜判相关性：全留 3 份"


def test_the_log_says_zero_left_means_judged_not_missing():
    """全判无关时那句话必须是 `丢 N 份`，不是空、也不是"没搜到"。"""
    raw = {"relevant": [], "irrelevant": [
        {"id": "m1", "why": "散文"}, {"id": "m2", "why": "年会"}]}
    kept, report = _filter([_hit("蒲公英 散文", "蒲公英。"), _hit("蒲公英 年会", "蒲公英年会。")],
                           chat=_sender(raw))
    assert kept == []
    assert _note(report) == "｜判相关性：丢 2 份（m1 散文 / m2 年会）"


def test_the_log_is_untouched_when_the_feature_is_off():
    """关着时这一行必须与改动前**逐字相同**（`_judge_note` 返回空串）。"""
    assert _note(None) == ""


def test_the_intake_log_carries_the_verdict(monkeypatch, caplog):
    """`材料入口` 那一行后面追加判定——同一处，不用去翻第二行。"""
    monkeypatch.setenv(external.JUDGE_ENV, "1")
    monkeypatch.setenv("MINDMAP_EXTERNAL_KNOWLEDGE", "1")
    monkeypatch.setattr(
        tools_module.external_knowledge, "search_external",
        lambda query, *, limit=8: list(_PUGONGYING))
    monkeypatch.setattr(tools_module.knowledge_library, "ingest", lambda source: "id")
    monkeypatch.setattr(tools_module, "chat_async", _sender(_VERDICT))

    ctx = RunContext(request=AgentRunRequest(goal="蒲公英的传播"))
    caplog.set_level(logging.WARNING)
    asyncio.run(tools_module._intake("蒲公英的传播", ctx))

    lines = [record.getMessage() for record in caplog.records
             if record.getMessage().startswith("材料入口：")]
    assert len(lines) == 1
    assert "判相关性：丢 5 份" in lines[0]
    assert "材料入口：1 份" in lines[0]
