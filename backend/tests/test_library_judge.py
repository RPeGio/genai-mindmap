"""相关性判官覆盖**库检索**那一路（`_library_supplement` 之后接判官）。

这一轮修的是一个"只排除了另一半"的缺陷：线上实测 `蒲公英的传播` 里外部检索那 6 份
被判官全丢、真的没进提示词，而**库补进来的 4 段照样进了提示词**——判官当时只接在
外部那一路。于是「材料被排除」这句话只对了一半。

六组用例：

  1. 共用开关：`MINDMAP_EXTERNAL_JUDGE` 关着时一次调用都不发，块与来源原样；
  2. 全判无关：`hits` 与 `sources` 一起清空、`skip="judged"`、`ctx.evidence` 里
     没有那些块（这是最容易踩的坑：证据里留着被丢块的坐标，收尾校验会要求模型
     引用一段它看不见的原文）；
  3. 部分保留：两个列表同步裁、留下的按原序、`sources` 只留还被用到的整份原文，
     `verify_source_refs` 对着裁后的那一批仍然过得去；
  4. 读数按裁后算：`chars` / 诊断 / 日志里的段数都是裁后的，裁前读数在
     `raw_chunks` / `raw_chars`；
  5. 降级：抛异常 / 非法 JSON / 超时 → 一段都不裁（与没有这个功能逐字节相同）；
  6. 判词：库那一路的 user 带**正文摘录**（父块没有标题可判），且与外部那一路共用
     同一份 `JUDGE_SYSTEM` / `JUDGE_KEEP_SCORE` / `JUDGE_ZERO_GENRES`。
"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

from app.agent import tools as agent_tools
from app.agent.contracts import AgentRunRequest, RunBudget, RunContext, ToolCall
from app.agent.tools import (
    LIBRARY_IN_GENERATE_ENV,
    LIBRARY_MIN_HITS,
    LIBRARY_SKIP_FEW_HITS,
    LIBRARY_SKIP_JUDGED,
    _intake,
    _library_supplement_diagnostic,
    build_registry,
)
from app.contracts.mindmap import MindMapContent, Node, SourceRef, SourceUsage
from app.contracts.source import Source, SourceKind
from app.knowledge import external, library
from app.knowledge.service import EvidenceHit
from app.optimization.source_refs import verify_source_refs

TOPIC = "蒲公英的传播"

#: 库里那份文档：四段**都不是**蒲公英，与线上那 4 段开发记录同一个形状
#: （讲部署、讲验收、讲检索、讲计费）。分段用 `\n\n` 切，偏移由 `_spans` 现算；
#: 四段而不是五段是为了与线上那条日志的读数（库补 4 段）对得上。
DOC = (
    "部署这一节说的是 ECS 上怎么整目录同步 backend/app、怎么重启 uvicorn、"
    "怎么用 health 接口确认进程起来了。回滚保留上一份目录快照，失败时按快照还原，"
    "不要让半份新代码留在线上。\n\n"
    "验收记录这一节写的是每次改动跑完哪些闸：pytest 全量、ruff、脚本卫生、"
    "文档断言、以及推之后等 CI 结论。读数要贴进报告，不能只写一句“都过了”。\n\n"
    "检索这一节讲的是混合召回：BM25 与向量各取一批，融合之后按 rerank 分过门。"
    "这里的关键词是传播、分布、扩散，因为它们描述的是分数在语料上的形状，"
    "与植物种子的传播方式没有关系。\n\n"
    "计费这一节讲的是每次模型调用怎么记账：入口只有一个，超出预算就中止，"
    "并把消耗写进这次运行的 data。免费额度用光之后要换注册账号再压测。\n"
)


def _spans(text: str = DOC) -> list[tuple[int, int]]:
    """按空行切段，返回每段在原文里的 `(start, end)`。"""
    spans: list[tuple[int, int]] = []
    cursor = 0
    for paragraph in text.split("\n\n"):
        start = text.index(paragraph, cursor)
        end = start + len(paragraph)
        spans.append((start, end))
        cursor = end
    return spans


def _stored(text: str = DOC, *, filename: str = "验收记录.md") -> Source:
    return Source(kind=SourceKind.text, status="parsed", text=text, filename=filename)


def _hits(source_id: str, text: str = DOC, *, spans=None) -> list[EvidenceHit]:
    """四段父块（真偏移、真正文、注入了重排分）。`conftest` 把 RERANK 置 0，真跑
    不会给这个分，而 `LIBRARY_RELEVANCE_GATE` 要它。"""
    picked = spans or _spans(text)
    return [
        EvidenceHit(source_id=source_id, start=start, end=end,
                    quote=text[start:end], score=1.0, rerank_score=0.9)
        for start, end in picked
    ]


def _request(*, max_model_calls: int = 20) -> AgentRunRequest:
    return AgentRunRequest(
        goal=TOPIC, intent="create", thinking_model="default", sources=[],
        budget=RunBudget(max_model_calls=max_model_calls, max_tool_calls=8,
                         max_seconds=60.0, max_output_tokens=8192, max_repairs=1),
    )


def _ctx() -> RunContext:
    return RunContext(request=_request(), sources_by_id={})


def _enable_library(monkeypatch) -> None:
    monkeypatch.setenv(LIBRARY_IN_GENERATE_ENV, "1")
    monkeypatch.setenv("MINDMAP_EXTERNAL_KNOWLEDGE", "0")


def _enable_judge(monkeypatch) -> None:
    monkeypatch.setenv(external.JUDGE_ENV, "1")


def _verdict(*rows: tuple[float, str, str]) -> dict:
    """`(score, genre, why)` → 判官那一段 JSON（id 按 `m1..mN` 自动编号）。"""
    return {"items": [
        {"id": f"m{index}", "score": score, "genre": genre, "why": why}
        for index, (score, genre, why) in enumerate(rows, start=1)
    ]}


def _judge_chat(verdict, *, seen: list | None = None, raises: Exception | None = None):
    """模型替身：只接判官那一次调用（本文件的链路里没有别的模型调用）。"""

    async def chat(system: str, user: str, **kwargs):
        if seen is not None:
            seen.append((system, user, kwargs))
        if raises is not None:
            raise raises
        return verdict

    return chat


def _run_intake(ctx: RunContext, hits, *, chat):
    with patch("app.agent.tools.search_parent", return_value=hits), \
            patch("app.agent.tools.chat_async", new=chat):
        return asyncio.run(_intake(TOPIC, ctx))


def _prepared() -> tuple[RunContext, str, list[EvidenceHit]]:
    """把那份文档入库，返回 `(ctx, source_id, 四段命中)`。"""
    source_id = library.ingest(_stored())
    return _ctx(), source_id, _hits(source_id)


#: 四段全判无关：四份开发文档讲的是部署 / 验收 / 检索 / 计费，没有一份讲蒲公英。
_ALL_DROP = _verdict(
    (0.0, "工具文档", "讲部署同步"),
    (0.0, "工具文档", "讲验收流程"),
    (0.1, "工具文档", "关键词共现"),
    (0.0, "工具文档", "讲计费额度"),
)


# ---------------------------------------------------------------- 1 共用开关


def test_the_switch_is_the_external_one(monkeypatch):
    """库那一路与外部那一路**共用** `MINDMAP_EXTERNAL_JUDGE`：关着时零调用。

    共用是一个判断（理由见 `external.judge_enabled` 的 docstring）：那个开关表达的
    是"要不要判相关性"，不是"判哪条来源"。另开一个库专用开关会造出"判外部、不判库"
    这个组合，而它正好是这一轮要修的缺陷态。
    """
    _enable_library(monkeypatch)
    monkeypatch.setenv(external.JUDGE_ENV, "0")
    ctx, _source_id, hits = _prepared()
    seen: list = []

    intake = _run_intake(ctx, hits, chat=_judge_chat(_ALL_DROP, seen=seen))

    assert seen == [], "开关关着时不该发任何一次判官调用"
    supplement = intake.library
    assert supplement is not None
    assert supplement.skip == ""
    assert len(supplement.hits) == len(hits)
    assert supplement.judged is None
    assert supplement.raw_chunks == 0


# ---------------------------------------------------------------- 2 全判无关


def test_irrelevant_blocks_take_their_sources_with_them(monkeypatch):
    """★ 这一轮的核心用例：四段全判无关 → 块与来源一起清空，证据里也不留坐标。

    「蒲公英的传播」在线上就是这个读数：库补了 4 段，判官说它与蒲公英无关，于是
    **真正的 0 份**——树退化成纯主题生成，那是天经地义的那条分支。
    """
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, source_id, hits = _prepared()

    intake = _run_intake(ctx, hits, chat=_judge_chat(_ALL_DROP))

    supplement = intake.library
    assert supplement is not None
    assert supplement.skip == LIBRARY_SKIP_JUDGED
    assert supplement.hits == [] and supplement.sources == []
    # 裁前读数留着（日志与诊断要说清"补了 4 段、裁掉 4 段"）
    assert supplement.raw_chunks == 4
    assert supplement.raw_chars == sum(hit.end - hit.start for hit in hits)
    # **证据里不许留被丢块的坐标**：留着它们，收尾校验会要求模型引用一段它看不见的
    # 原文（引不出来，而且日志里看不出为什么）
    assert ctx.evidence == []
    # 整份来源也退掉：`_verify_sources` 只问"有没有原文"，不问"给没给模型看"
    assert source_id not in ctx.library_sources
    # 库不参与生成 ⇒ 材料入口仍是"没有材料"
    assert intake.sources == [] and intake.full_text_chars == 0
    assert supplement.judged is not None and supplement.judged["dropped"] == 4
    assert supplement.judged["threshold"] == external.JUDGE_KEEP_SCORE


def test_the_all_dropped_case_is_not_reported_as_no_hit(monkeypatch):
    """`judged` 与 `no_hit` 必须分得开：前者该看库的语料构成，后者该补语料。"""
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, _source_id, hits = _prepared()

    intake = _run_intake(ctx, hits, chat=_judge_chat(_ALL_DROP))
    diagnostic = _library_supplement_diagnostic(intake.library)

    assert diagnostic is not None and diagnostic.code == "LIBRARY_SUPPLEMENT_SKIPPED"
    assert "4 段命中" in diagnostic.message and "无关" in diagnostic.message
    # 理由要跟着走：复核"丢得对不对"靠的就是这几句
    assert "讲部署同步" in diagnostic.message


# ---------------------------------------------------------------- 3 部分保留


def test_kept_blocks_and_sources_are_trimmed_together(monkeypatch):
    """留两段丢两段：`hits` 按原序留、`sources` 只留还被用到的整份原文。

    ★ 两个列表必须同时裁。只裁 `hits` 会让 `sources` 里留着一段"prompt 里看不到、
    校验时却认"的原文；只裁 `sources` 更糟——`_library_evidence_section` 还在拼那些
    块的正文，而收尾校验已经查不到它们的全文。
    """
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, source_id, hits = _prepared()
    verdict = _verdict(
        (0.0, "工具文档", "讲部署同步"),
        (0.8, "工具文档", "讲验收口径"),      # 留
        (0.9, "工具文档", "讲检索融合"),      # 留
        (0.2, "工具文档", "讲计费额度"),
    )

    intake = _run_intake(ctx, hits, chat=_judge_chat(verdict))

    supplement = intake.library
    assert supplement is not None and supplement.skip == ""
    assert [(hit.start, hit.end) for hit in supplement.hits] == [
        (hits[1].start, hits[1].end), (hits[2].start, hits[2].end)]
    assert [source.id for source in supplement.sources] == [source_id]
    # 表头与证据都按裁后的那一批说话
    assert supplement.chars == sum(hit.end - hit.start for hit in supplement.hits)
    assert supplement.chars < supplement.raw_chars
    assert len(ctx.evidence) == 2
    assert {span.start for span in ctx.evidence} == {hits[1].start, hits[2].start}


def test_a_source_whose_every_block_is_dropped_is_dropped_too(monkeypatch):
    """同一份来源被整批丢掉时，`sources` 里也不留它（读数与校验口径都跟着走）。"""
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx = _ctx()
    keep_id = library.ingest(_stored(filename="检索纪要.md"))
    drop_id = library.ingest(_stored(
        text=DOC.replace("检索这一节", "计费这一节"), filename="部署手册.md"))
    hits = _hits(keep_id)[:2] + _hits(drop_id)[2:]
    verdict = _verdict(
        (0.9, "工具文档", "讲主题"),
        (0.8, "工具文档", "讲主题"),
        (0.0, "工具文档", "讲计费"),
        (0.1, "工具文档", "讲部署"),
    )

    intake = _run_intake(ctx, hits, chat=_judge_chat(verdict))

    supplement = intake.library
    assert supplement is not None and supplement.skip == ""
    assert [source.id for source in supplement.sources] == [keep_id]
    assert drop_id not in ctx.library_sources
    assert keep_id in ctx.library_sources


def test_a_source_already_in_this_run_is_still_usable(monkeypatch):
    """★ 库命中的来源**已经在本轮池子里**（外部检索刚入库的同一份）时也必须能用。

    线上实测（「注意力机制」）：外部补 1 份维基，库又命中这同一份的 2 段。旧代码用
    "调用前后 `ctx.library_sources` 的差集"当 `sources`，而 `_remember_library_hits`
    对"已经在池子里"的来源只会跳过——差集为空 → 整段库证据被当成"来源取不回来"丢掉，
    日志是 `skip=no_library` 却写着 `hits` 有 2 段，看起来像库坏了。

    判据：`sources` 的语义是"命中涉及的整份原文"，从 `sources_by_id` 与
    `library_sources` 两个池子里取，不取差集。
    """
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    source_id = library.ingest(_stored())
    source = library.load(source_id)
    assert source is not None
    ctx = _ctx()
    # 模拟"这份来源是这次外部检索刚入库的"
    ctx.record_library_sources([source])
    hits = _hits(source_id)
    verdict = _verdict(
        (0.8, "工具文档", "讲主题"),
        (0.7, "工具文档", "讲主题"),
        (0.8, "工具文档", "讲主题"),
        (0.7, "工具文档", "讲主题"),
    )

    intake = _run_intake(ctx, hits, chat=_judge_chat(verdict))

    supplement = intake.library
    assert supplement is not None
    assert supplement.skip == "", "已在池子里的来源不该被判成'取不回来'"
    assert [src.id for src in supplement.sources] == [source_id]
    assert len(supplement.hits) == len(hits)


def test_the_trimmed_batch_still_passes_reference_verification(monkeypatch):
    """裁完之后**保留下来的**块仍然引用得过校验（持久 id 与整份原文都还在）。

    这是"裁剪不能把校验搞坏"的那条回归：裁掉一半之后，`sources` 里那一份必须还能
    用 `library.load()` 取回来，引用必须还能过 `verify_source_refs`。
    """
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, source_id, hits = _prepared()
    verdict = _verdict(
        (0.0, "工具文档", "讲部署"),
        (0.7, "工具文档", "讲验收"),
        (0.0, "工具文档", "讲检索"),
        (0.0, "工具文档", "讲计费"),
    )

    intake = _run_intake(ctx, hits, chat=_judge_chat(verdict))

    supplement = intake.library
    assert supplement is not None and len(supplement.hits) < LIBRARY_MIN_HITS
    # 只剩一段 ⇒ 按 `LIBRARY_MIN_HITS` 退化（孤证撑不起一节证据），来源不上桌
    assert supplement.skip == LIBRARY_SKIP_FEW_HITS and supplement.sources == []
    assert supplement.judged is not None and supplement.judged["dropped"] == 3

    # 对照臂：留两段时才真的补上，那时引用必须过得去
    ctx2, _sid, hits2 = _prepared()
    verdict2 = _verdict(
        (0.0, "工具文档", "讲部署"),
        (0.7, "工具文档", "讲验收"),
        (0.6, "工具文档", "讲检索"),
        (0.0, "工具文档", "讲计费"),
    )
    intake2 = _run_intake(ctx2, hits2, chat=_judge_chat(verdict2))
    supplement2 = intake2.library
    assert supplement2 is not None and supplement2.skip == ""
    hit = supplement2.hits[0]
    source = library.load(hit.source_id)
    assert source is not None
    content = MindMapContent(
        title=TOPIC,
        source_usage=[SourceUsage(source_id=hit.source_id, kind=source.kind,
                                  filename=source.filename,
                                  char_count=len(source.text))],
        root=Node(id="root", label=TOPIC, children=[
            Node(id="n1", label="检索", source_refs=[
                SourceRef(source_id=hit.source_id, start=hit.start, end=hit.end,
                          quote=hit.quote[:300])]),
        ]),
    )
    diagnostics = verify_source_refs(
        content, agent_tools._verify_sources(ctx2), remove_invalid=True)
    assert content.root.children[0].source_refs
    assert "SOURCE_TEXT_UNAVAILABLE" not in [item.code for item in diagnostics]


# ---------------------------------------------------------------- 4 读数按裁后算


def test_the_reported_numbers_are_post_judgement(monkeypatch):
    """★ 诊断里的段数与字数必须按**裁后**算，裁前的读数单独标注。

    拿判之前的数报账就是骗人：那 4 段里有 2 段根本没进 prompt。
    """
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, _source_id, hits = _prepared()
    verdict = _verdict(
        (0.0, "工具文档", "讲部署"),
        (0.9, "工具文档", "讲验收"),
        (0.8, "工具文档", "讲检索"),
        (0.1, "工具文档", "讲计费"),
    )

    intake = _run_intake(ctx, hits, chat=_judge_chat(verdict))
    supplement = intake.library
    assert supplement is not None and supplement.skip == ""
    diagnostic = _library_supplement_diagnostic(supplement)

    assert diagnostic is not None
    assert f"补了 {len(supplement.hits)} 段材料" in diagnostic.message
    assert f"判相关性前 {supplement.raw_chunks} 段" in diagnostic.message
    assert supplement.raw_chunks == 4 and len(supplement.hits) == 2


def test_chars_is_a_live_property_of_the_trimmed_blocks(monkeypatch):
    """`chars` 是 property：裁完 `hits` 它自己就是裁后的数，没有第二份快照。"""
    supplement = agent_tools._LibrarySupplement(
        hits=[_hits("s-1")[0]], sources=[_stored()], raw_chunks=4, raw_chars=9999)
    assert supplement.chars == supplement.hits[0].end - supplement.hits[0].start
    assert supplement.raw_chars == 9999


# ---------------------------------------------------------------- 5 降级


def test_a_raising_judge_keeps_every_block(monkeypatch):
    """判定调用失败 → 一段都不裁（与没有这个功能逐字节相同）。"""
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, source_id, hits = _prepared()

    intake = _run_intake(ctx, hits, chat=_judge_chat(None, raises=RuntimeError("boom")))

    supplement = intake.library
    assert supplement is not None and supplement.skip == ""
    assert [(hit.start, hit.end) for hit in supplement.hits] == [
        (hit.start, hit.end) for hit in hits]
    assert [source.id for source in supplement.sources] == [source_id]
    assert supplement.judged is not None and supplement.judged["dropped"] == 0
    assert supplement.raw_chunks == 4
    assert len(ctx.evidence) == 4


def test_an_illegal_answer_keeps_every_block(monkeypatch):
    """JSON 不合法（漏项 / 体裁不在清单）→ 整批不裁，不是"按部分采纳"。"""
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, _source_id, hits = _prepared()

    intake = _run_intake(ctx, hits, chat=_judge_chat(_verdict((0.0, "教案与教学设计", "x"))))

    supplement = intake.library
    assert supplement is not None
    assert len(supplement.hits) == 4 and supplement.skip == ""
    assert supplement.judged is not None and supplement.judged["dropped"] == 0


def test_a_timeout_keeps_every_block(monkeypatch):
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    monkeypatch.setattr(external, "JUDGE_TIMEOUT_SECONDS", 0.01)
    ctx, _source_id, hits = _prepared()

    async def slow(system: str, user: str, **kwargs):
        await asyncio.sleep(0.2)
        return _ALL_DROP

    intake = _run_intake(ctx, hits, chat=slow)

    supplement = intake.library
    assert supplement is not None and len(supplement.hits) == 4


# ---------------------------------------------------------------- 6 判词与共用的判据


def test_the_library_prompt_carries_the_block_text(monkeypatch):
    """库那一路的 user **带正文摘录**：父块没有标题，判据全在正文里。"""
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, _source_id, hits = _prepared()
    seen: list = []

    _run_intake(ctx, hits, chat=_judge_chat(_ALL_DROP, seen=seen))

    assert len(seen) == 1
    system, user, _kwargs = seen[0]
    assert system == external.JUDGE_SYSTEM, "两条路必须共用同一份判词"
    assert TOPIC in user
    assert "本地知识库" in user
    for index in range(1, 5):
        assert f"m{index} " in user
    assert user.count("摘录：") == 4
    # 摘录是块正文的开头若干字（判官自己截），不是文件名
    assert "部署这一节" in user


def test_the_library_route_shares_the_threshold_and_the_genre_gate(monkeypatch):
    """阈值与体裁闸都是**同一份常量**：分数 0.4 丢、0.5 留，教案给 0.9 也丢。"""
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, _source_id, hits = _prepared()
    below = external.JUDGE_KEEP_SCORE - 0.1
    verdict = _verdict(
        (below, "工具文档", "差分内"),
        (external.JUDGE_KEEP_SCORE, "工具文档", "刚好够"),
        (0.9, "教案与教学设计", "体裁清零"),
        (0.8, "工具文档", "相关"),
    )

    intake = _run_intake(ctx, hits, chat=_judge_chat(verdict))

    supplement = intake.library
    assert supplement is not None and supplement.skip == ""
    assert [(hit.start, hit.end) for hit in supplement.hits] == [
        (hits[1].start, hits[1].end), (hits[3].start, hits[3].end)]
    dropped = [item[1] for item in supplement.judged["items"]]
    assert "差分内" in dropped and "体裁清零" in dropped


def test_the_prompt_is_unchanged_for_the_external_route():
    """外部那一路的 user **逐字节不变**：通用化不许改动已经在线上跑出读数的那条。

    `snippet` 留空是刻意的——外部标题本身就带判据，而给它加正文摘录会同时改掉
    `docs/EXTERNAL-RELEVANCE.md` 那批读数，属于另一轮。
    """
    hit = external.ExternalHit(
        title="第一册《蒲公英的种子》微型教案", text="认识蒲公英的种子。",
        url="https://example.invalid/x", source_name="openalex",
        fetched_at="2026-01-01T00:00:00Z", language="zh", raw_chars=11)
    user = external.judge_ask("蒲公英的传播", [external._external_candidate(1, hit)])
    assert user == (
        "主题：蒲公英的传播\n\n"
        "下面 1 份材料是外部检索按字面搜回来的。\n\n"
        "材料：\n"
        "m1 第一册《蒲公英的种子》微型教案\n\n"
        "请对每一份材料给出 score（0..1）与 genre，并写一句 why。\n"
        "只输出 JSON。")


# ---------------------------------------------------------------- 7 消费侧


def _generate(ctx: RunContext, chat):
    registry = build_registry("create", has_sources=False, has_library=False)
    with patch("app.agent.tools.chat_async", new=chat):
        return asyncio.run(registry.execute(
            ToolCall(call_id="c-gen", name="mindmap_generate",
                     arguments={"topic": TOPIC, "branches": 3}), ctx))


def test_the_prompt_has_no_library_section_when_every_block_is_dropped(monkeypatch):
    """全裁之后**提示词里没有库那一节**，system 也回到"没有可标出处材料"。

    这是"0 段 = 真的 0 份"的消费侧证据：裁了却没从 prompt 里拿掉，等于白裁。
    """
    _enable_library(monkeypatch)
    _enable_judge(monkeypatch)
    ctx, _source_id, hits = _prepared()
    intake = _run_intake(ctx, hits, chat=_judge_chat(_ALL_DROP))
    seen: list[tuple[str, str]] = []

    async def chat(system: str, user: str, *, max_tokens=None, on_delta=None) -> dict:
        seen.append((system, user))
        if agent_tools.PLAN_PROMPT in system:
            return {"branches": ["种子", "风力", "落地"]}
        if agent_tools.DETAIL_ONLY_PROMPT in system:
            ids = [line.split("id=", 1)[1].split("｜", 1)[0]
                   for line in user.splitlines() if "id=" in line]
            return {node_id: "一句说明。" for node_id in ids}
        return {"title": TOPIC, "root": {
            "id": "root", "label": TOPIC, "detail": "中心主题", "children": [
                {"id": f"b{index}", "label": label, "children": [
                    {"id": f"b{index}-1", "label": f"{label}·一", "detail": "一句说明。"}]}
                for index, label in enumerate(["种子", "风力", "落地"])]}}

    with patch("app.agent.tools._intake", return_value=intake):
        result = _generate(ctx, chat)

    assert result.ok, result.content
    for _system, user in seen:
        assert "知识库检索到的相关原文" not in user
    structure = [(system, user) for system, user in seen
                 if agent_tools.PLAN_PROMPT not in system
                 and agent_tools.DETAIL_ONLY_PROMPT not in system]
    assert agent_tools.DETAIL_NO_SOURCE_RULES in structure[-1][0]


def test_a_skipped_library_still_reports_the_reason(monkeypatch):
    """`judged` 那条诊断带理由；它不报"知识库还是空的"（那是另一种来路）。"""
    supplement = agent_tools._LibrarySupplement(
        hits=[], sources=[], skip=LIBRARY_SKIP_JUDGED, seconds=0.4,
        judged={"candidates": 4, "kept": 0, "dropped": 4, "threshold": 0.5,
                "reason": None, "verdicts": (),
                "items": (("m1", "讲部署同步", "验收记录.md｜第 12–96 字"),)},
        raw_chunks=4, raw_chars=1200)
    diagnostic = _library_supplement_diagnostic(supplement)
    assert diagnostic is not None
    assert "4 段命中" in diagnostic.message
    assert "讲部署同步" in diagnostic.message
    assert "空的" not in diagnostic.message
