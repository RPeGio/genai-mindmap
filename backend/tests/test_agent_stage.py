"""检索期间的进度信号（`stage` 帧）：通道类型、转发、时序与"关掉就一个字都不多"。

五组，各自钉一件事：

  1. `_emit_stage` 在通道为 None 时**一次 await 都不发**——没有 SSE 消费者的路径
     （直接调工具的用例、库内调用）不该因为界面需要而多出任何行为；
  2. 有通道时帧形状固定：`{type, stage, detail}`，结束帧多一个 `count`；
  3. `service._stage_frame` / `_tool_frame`：认得出、认不出的都不抛，seq 只在
     校验通过之后才取号；
  4. 端到端：外部检索真的慢的时候，开始帧**在检索结束之前**就到消费者手里——
     这正是这条功能存在的理由（原先 4–6 秒静默）；结束帧带命中条数；
  5. 关掉外部检索时一帧都没有（与 `202a7bd` 的行为一致）；
  6. 整树生成里定框架、按支找证据、写结构三段各有一对帧，且夹在各自的调用前后。

全部离线：假 provider 出工具调用、假 `chat_async` 出树、假 `search_external` 出
命中并可控地慢。真 HTTP 由 `conftest.no_real_http` 拦。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any
from unittest.mock import patch

import pytest

from app.agent import service as agent_service
from app.agent import tools as agent_tools
from app.agent.contracts import (
    AgentRunRequest,
    Completion,
    NodeGrowEvent,
    RunBudget,
    RunContext,
    StageEvent,
    ToolCall,
)
from app.agent.service import run
from app.agent.stream import encode_event
from app.contracts.source import Source, SourceKind
from app.knowledge import external
from app.knowledge.service import EvidenceHit

TOPIC = "碳排放交易"


# ---------------------------------------------------------------- 公共夹具


def _run(coro):
    return asyncio.run(coro)


def _ctx(emit=None) -> RunContext:
    return RunContext(
        request=AgentRunRequest(
            goal=TOPIC, intent="create",
            budget=RunBudget(max_model_calls=10, max_tool_calls=5, max_seconds=60.0,
                             max_output_tokens=4096, max_repairs=1),
        ),
        emit=emit,
    )


def _collector() -> tuple[list[dict], Any]:
    frames: list[dict] = []

    async def emit(payload: dict) -> None:
        frames.append(dict(payload))

    return frames, emit


def _hit() -> external.ExternalHit:
    return external.ExternalHit(
        title="碳排放交易", text="碳排放交易是用市场机制减排的政策工具。",
        url="https://example.invalid/ets", source_name="wikipedia",
        fetched_at="2026-01-01T00:00:00Z", language="zh",
        raw_chars=20,
    )


def _tree() -> dict[str, Any]:
    return {
        "title": TOPIC,
        "root": {"id": "root", "label": TOPIC, "children": [
            {"id": "a", "label": "总量控制", "children": []},
            {"id": "b", "label": "配额分配", "children": []},
            {"id": "c", "label": "价格机制", "children": []},
        ]},
    }


async def _deep_chat(system: str, user: str, **kwargs: Any) -> Any:
    """分片生成的模型替身：骨架三条、每支一个要点。

    这些用例测的是**外部检索的进度帧**（`_generate_deep` 里那两帧），所以替身只要
    让流程跑完、让外部命中真的进入检索即可。分支标题与 `_hit()` 的正文有共同词项，
    于是按支检索会命中——这也是"外部来源真的成了依据"的前提。
    """
    if system.startswith(agent_tools.PLAN_PROMPT):
        return {"branches": ["总量控制", "配额分配", "价格机制"]}
    return {"children": [{"label": "要点一", "expandable": False}]}


def _tool_completion(call: ToolCall) -> Completion:
    return Completion(
        message={
            "role": "assistant", "content": "",
            "tool_calls": [{
                "id": call.call_id, "type": "function",
                "function": {"name": call.name,
                             "arguments": json.dumps(call.arguments, ensure_ascii=False)},
            }],
        },
        tool_calls=[call], finish_reason="tool_calls",
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    )


def _stop_completion() -> Completion:
    return Completion(message={"role": "assistant", "content": "好了"}, finish_reason="stop")


class _ScriptedProvider:
    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls = 0

    async def complete_tools(self, messages, tools, *, budget):
        self.calls += 1
        if not self._script:
            raise AssertionError("脚本已用完，循环比预期多调了一次模型")
        return self._script.pop(0)


def _generate_once(ctx: RunContext) -> Any:
    async def chat(system: str, user: str, **kwargs: Any) -> Any:
        return await _deep_chat(system, user)

    with patch.object(agent_tools, "chat_async", chat):
        return _run(agent_tools.build_registry("create_deep").execute(
            ToolCall(call_id="c-gen", name="mindmap_generate_deep",
                     arguments={"topic": TOPIC, "branches": 3,
                                "points_per_branch": 2, "max_depth": 2}), ctx))


# ---------------------------------------------------------------- 1 通道为 None


def test_emit_stage_is_a_no_op_without_a_channel():
    """通道为 None：不取帧、不 await、不产生任何东西。"""
    ctx = _ctx(emit=None)
    _run(agent_tools._emit_stage(ctx, "external_search", "正在检索外部资料…"))
    _run(agent_tools._emit_stage(ctx, "external_search", "已找到 1 条外部资料", count=1))
    assert ctx.emit is None


def test_generation_without_channel_produces_no_frames(monkeypatch):
    """没有消费者的 `mindmap_generate`：外部检索照跑，但一帧都不推。

    这条钉的是"通道关掉时行为与加这个功能之前逐字相同"——不是"少一帧"，是
    连一次 `await emit` 都不多。
    """
    monkeypatch.setenv(agent_tools.EXTERNAL_KNOWLEDGE_ENV, "1")
    monkeypatch.setattr(agent_tools.external_knowledge, "search_external",
                        lambda *args, **kwargs: [_hit()])

    result = _generate_once(_ctx(emit=None))

    assert result.ok, result.content
    assert result.data["external"]["sources"] == 1


# ---------------------------------------------------------------- 2 帧形状


def test_emit_stage_sends_start_frame_without_count():
    frames, emit = _collector()
    _run(agent_tools._emit_stage(_ctx(emit), agent_tools.EXTERNAL_SEARCH_STAGE,
                                 "正在检索外部资料…"))

    assert frames == [{"type": "stage", "stage": "external_search",
                       "detail": "正在检索外部资料…"}]
    # 开始帧**不带** count 键：前端靠"有没有这个字段"区分开始与结束
    assert "count" not in frames[0]


def test_emit_stage_sends_end_frame_with_count_including_zero():
    frames, emit = _collector()
    ctx = _ctx(emit)
    _run(agent_tools._emit_stage(ctx, "external_search", "已找到 0 条外部资料", count=0))

    assert frames[0]["count"] == 0
    assert frames[0]["detail"] == "已找到 0 条外部资料"


def test_stage_text_separates_the_three_empty_cases():
    """四种结果四句话：把"找到了却没能入库"说成"没搜到"是谎报。"""
    fetch = agent_tools._ExternalFetch
    source = agent_tools._external_source(_hit())
    assert agent_tools._external_stage_text(fetch([source], 1, 0.1)) == "已找到 1 条外部资料"
    assert agent_tools._external_stage_text(fetch([], 2, 0.1)) == "找到 2 条外部资料，但没能存进资料库"
    assert agent_tools._external_stage_text(fetch([], 0, 0.1, "ConnectError")) == "外部检索没成功，按主题生成"
    assert agent_tools._external_stage_text(fetch([], 0, 0.1)) == "联网检索没有找到相关资料，按主题生成"


# ---------------------------------------------------------------- 3 分派与校验


def _seq():
    import itertools
    return itertools.count(1)


def test_stage_frame_assigns_seq_only_after_validation():
    """校验失败的帧不占号：前端"seq 连续"这条判断不能被一串缺号误导成丢帧。"""
    seq = _seq()
    assert agent_service._stage_frame({"type": "stage"}, seq) is None       # 没有 stage
    assert agent_service._stage_frame({"type": "stage", "stage": ""}, seq) is None
    assert agent_service._stage_frame(
        {"type": "stage", "stage": "x", "count": "3"}, seq) is None          # 类型不对
    assert agent_service._stage_frame(
        {"type": "stage", "stage": "x", "count": True}, seq) is None         # bool 不是 count
    assert agent_service._stage_frame(
        {"type": "stage", "stage": "x", "count": -1}, seq) is None           # 负数
    # `model_facing` 只认真正的布尔：字符串 "false" 是真值，放进去会把给用户看的
    # 帧标成"说给模型听"，用户就再也看不到这条进度了——而且没人会收到报错。
    assert agent_service._stage_frame(
        {"type": "stage", "stage": "x", "model_facing": "false"}, seq) is None
    assert agent_service._stage_frame(
        {"type": "stage", "stage": "x", "model_facing": 1}, seq) is None
    event = agent_service._stage_frame({"type": "stage", "stage": "x"}, seq)
    assert isinstance(event, StageEvent) and event.seq == 1


def test_stage_frame_carries_model_facing():
    """`model_facing` 透传到帧上：前端靠这个位决定念不念 `detail`。"""
    seq = _seq()
    facing = agent_service._stage_frame(
        {"type": "stage", "stage": "no_progress", "detail": "…", "model_facing": True}, seq)
    plain = agent_service._stage_frame({"type": "stage", "stage": "skeleton"}, seq)

    assert isinstance(facing, StageEvent) and facing.model_facing is True
    assert isinstance(plain, StageEvent) and plain.model_facing is None


def test_tool_frame_dispatches_both_kinds():
    seq = _seq()
    grow = agent_service._tool_frame({"type": "node_grow", "path": None, "label": "主题"}, seq)
    stage = agent_service._tool_frame(
        {"type": "stage", "stage": "external_search", "detail": "…", "count": 0}, seq)
    unknown = agent_service._tool_frame({"type": "其它"}, _seq())

    assert isinstance(grow, NodeGrowEvent) and grow.seq == 1
    assert isinstance(stage, StageEvent) and stage.seq == 2 and stage.count == 0
    assert unknown is None


def test_stage_frame_is_encoded_on_the_existing_envelope():
    """沿用 `data: {JSON}` 信封与 `exclude_none`：开始帧里不该出现 count。"""
    frame = encode_event(StageEvent(seq=1, stage="external_search", detail="正在检索外部资料…"))
    payload = json.loads(frame[6:].strip())

    assert payload == {"seq": 1, "type": "stage", "stage": "external_search",
                       "detail": "正在检索外部资料…"}
    assert "count" not in payload


def test_model_facing_frame_encodes_the_flag_but_not_an_absent_one():
    """`model_facing=True` 要进线上帧；缺席时整条键不出现（旧客户端不认它也不炸）。"""
    facing = json.loads(encode_event(
        StageEvent(seq=1, stage="no_progress", detail="…", model_facing=True))[6:].strip())
    plain = json.loads(encode_event(
        StageEvent(seq=2, stage="skeleton", detail="…"))[6:].strip())

    assert facing["model_facing"] is True
    assert "model_facing" not in plain


# ---------------------------------------------------------------- 4 端到端时序


def _drain_with_stamps(monkeypatch, search: Any, *, external_on: bool = True) -> list[tuple]:
    """跑一次完整 run，记录每帧到达的时刻（相对开始）。

    返回 `[(类型, 阶段, 到达秒, 事件), ...]`。`search` 若要记自己的起止时刻，用
    `_CLOCK["origin"]` 作零点——两边的秒数才是可比的。
    """
    monkeypatch.setenv(agent_tools.EXTERNAL_KNOWLEDGE_ENV, "1" if external_on else "0")
    monkeypatch.setattr(agent_tools.external_knowledge, "search_external", search)

    async def chat(system: str, user: str, **kwargs: Any) -> Any:
        return await _deep_chat(system, user)

    call = ToolCall(call_id="c-gen", name="mindmap_generate_deep",
                    arguments={"topic": TOPIC, "branches": 3,
                               "points_per_branch": 2, "max_depth": 2})
    provider = _ScriptedProvider([_tool_completion(call), _stop_completion()])
    request = AgentRunRequest(goal=TOPIC, intent="create",
                              budget=RunBudget(max_model_calls=10, max_tool_calls=5,
                                               max_seconds=60.0, max_output_tokens=4096))

    async def drain():
        stamps = []
        _CLOCK["origin"] = time.monotonic()
        with patch.object(agent_tools, "chat_async", chat):
            async for event in run(request, provider=provider,
                                   tools=agent_tools.build_registry("create_deep")):
                stamps.append((event.type, getattr(event, "stage", ""),
                               time.monotonic() - _CLOCK["origin"], event))
        return stamps

    return _run(drain())


# 零点是"这次 run 开始的时刻"，由 `_drain_with_stamps` 写入，假 search 用它换算。
_CLOCK: dict[str, float] = {}


def test_start_frame_arrives_before_the_search_finishes(monkeypatch):
    """检索要 0.2 秒：开始帧必须在它**结束之前**到消费者手里。

    这正是这条功能存在的理由——原先这 4–6 秒里界面上什么都不动。断言比较的是
    "帧到达时刻"与"真假检索的结束时刻"，不是"帧序靠前"：帧序靠前也可能是一起
    憋到最后才发。
    """
    marks: dict[str, float] = {}

    def slow_search(query: str, *, limit: int = 3):
        marks["start"] = time.monotonic() - _CLOCK["origin"]
        time.sleep(0.2)
        marks["end"] = time.monotonic() - _CLOCK["origin"]
        return [_hit()]

    stamps = _drain_with_stamps(monkeypatch, slow_search)
    begins = [stamp for stamp in stamps if stamp[1] == "external_search"
              and "count" not in stamp[3].model_dump(exclude_none=True)]
    ends = [stamp for stamp in stamps if stamp[1] == "external_search"
            and "count" in stamp[3].model_dump(exclude_none=True)]

    assert len(begins) == 1 and len(ends) == 1
    # 开始帧带上这次拿去搜的词
    assert begins[0][3].detail == "正在检索外部资料：碳排放交易"
    assert ends[0][3].count == 1
    assert ends[0][3].detail == "已找到 1 条外部资料"
    # 开始帧在检索**结束之前**到达，且不晚于检索开始太久（这才是"边等边报"）
    assert begins[0][2] < marks["end"]
    assert begins[0][2] <= marks["start"] + 0.05
    # 结束帧在检索之后
    assert ends[0][2] >= marks["end"]


def test_frames_keep_the_shared_seq_counter(monkeypatch):
    """stage 帧与其它帧共用 seq：另起一套编号会让前端把正常帧当成丢帧。"""
    stamps = _drain_with_stamps(monkeypatch, lambda *a, **k: [_hit()])
    events = [stamp[3] for stamp in stamps]

    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    kinds = [stamp[0] for stamp in stamps]
    assert kinds[0] == "stage"                      # 准备
    # 检索帧都夹在这一次工具调用里（tool_start 之后、tool_end 之前）
    search_indexes = [index for index, stamp in enumerate(stamps)
                      if stamp[1] == "external_search"]
    assert kinds.index("tool_start") < min(search_indexes)
    assert max(search_indexes) < kinds.index("tool_end")


def test_search_failure_still_sends_the_end_frame(monkeypatch):
    """检索抛错也要收尾：留下的开始帧会让界面永远停在"正在检索外部资料…"。"""

    def boom(*args, **kwargs):
        raise RuntimeError("代理没开")

    stamps = _drain_with_stamps(monkeypatch, boom)
    stages = [stamp[3] for stamp in stamps if stamp[1] == "external_search"]

    # 开始帧（无 count）+ 结束帧（count=0），一个都不能少
    assert [stage.count for stage in stages] == [None, 0]
    assert stages[-1].detail == "外部检索没成功，按主题生成"


def test_no_frames_when_external_search_is_off(monkeypatch):
    """关掉外部检索：一帧 stage 都没有（与 `202a7bd` 的行为一致）。"""
    called: list[str] = []

    def forbidden(*args, **kwargs):
        called.append("called")
        return []

    stamps = _drain_with_stamps(monkeypatch, forbidden, external_on=False)

    assert called == [], "开关关着时一次外部请求都不该发"
    assert [stamp[3] for stamp in stamps if stamp[1] == "external_search"] == []


@pytest.mark.parametrize("intent", ["create_deep"])
def test_stage_frames_do_not_leak_into_tool_result(monkeypatch, intent):
    """进度信号只走事件通道，不进 `ToolResult.data`：契约里没有它的位置。"""
    monkeypatch.setenv(agent_tools.EXTERNAL_KNOWLEDGE_ENV, "1")
    monkeypatch.setattr(agent_tools.external_knowledge, "search_external",
                        lambda *args, **kwargs: [_hit()])
    frames, emit = _collector()
    ctx = _ctx(emit)

    async def chat(system: str, user: str, **kwargs: Any) -> Any:
        return await _deep_chat(system, user)

    with patch.object(agent_tools, "chat_async", chat):
        result = _run(agent_tools.build_registry(intent).execute(
            ToolCall(call_id="c-gen", name="mindmap_generate_deep",
                     arguments={"topic": TOPIC, "branches": 3,
                                "points_per_branch": 2, "max_depth": 2}), ctx))

    assert result.ok
    assert "stage" not in json.dumps(result.data, ensure_ascii=False)
    assert [frame["stage"] for frame in frames if frame["type"] == "stage"] == [
        "external_search", "external_search", "skeleton", "skeleton"]


# ---------------------------------------------------------------- 6 整树生成的三段帧

#: 超过短材料门槛（`SHORT_MATERIAL_CHARS`）的一份材料，三节分别对应骨架的三个分支。
_MATERIAL = (
    "# 碳排放交易讲义\n\n## 总量控制\n\n" + "总量控制设定排放上限，配额在上限之下分配。" * 8
    + "\n\n## 配额分配\n\n" + "配额分配有免费发放与拍卖两种基本方式。" * 8
    + "\n\n## 价格机制\n\n" + "价格机制通过市场交易发现减排的真实成本。" * 8
)
_LONG = ("这是一段写到八十个字以上的具体说明：它讲清这个节点是什么、在什么条件下成立，"
         "并给出可以核对的判断标准，而不是把标题换个说法再重复一遍。")


def _material() -> Source:
    return Source(id="s-ets", kind=SourceKind.document, status="parsed",
                  filename="讲义.md", text=_MATERIAL)


def _generate_tree_once(ctx: RunContext, chat: Any) -> Any:
    """跑一次整树生成（`mindmap_generate`），模型出口换成 `chat`。"""
    with patch.object(agent_tools, "chat_async", chat):
        return _run(agent_tools.build_registry(
            "create", has_sources=bool(ctx.request.sources),
            has_library=False).execute(
            ToolCall(call_id="c-gen", name="mindmap_generate",
                     arguments={"topic": TOPIC, "branches": 3}), ctx))


def _tree_chat(order: list[str]) -> Any:
    """整树生成的模型替身：骨架三条、结构一棵树、说明按 id 回。

    每次调用往 `order` 里记一笔，用来和帧的到达顺序对齐。
    """
    async def chat(system: str, user: str, **kwargs: Any) -> Any:
        if system.startswith(agent_tools.PLAN_PROMPT):
            order.append("call:skeleton")
            return {"branches": ["总量控制", "配额分配", "价格机制"]}
        if system.startswith(agent_tools.DETAIL_ONLY_PROMPT):
            order.append("call:detail")
            return {node_id: _LONG for node_id in re.findall(r"id=(\S+?)｜", user)}
        order.append("call:structure")
        return _tree()
    return chat


def _no_expansion(order: list[str]) -> Any:
    async def expand(sources, titles) -> dict:
        order.append("call:expand")
        return {}
    return expand


def _hits_for_two(order: list[str]) -> Any:
    """按支检索的替身：三支里两支有命中。"""
    async def retrieve(sources, titles, *, expansions=None):
        order.append("call:retrieval")

        def hit() -> EvidenceHit:
            body = sources[0].text
            return EvidenceHit(source_id=sources[0].id, start=0, end=60, quote=body[:60],
                               score=1.0, leaf_start=0, leaf_end=60)
        return [[hit()], None, [hit()]]
    return retrieve


def _stages(frames: list[dict]) -> list[tuple[str, str, int | None]]:
    return [(frame["stage"], frame["detail"], frame.get("count"))
            for frame in frames if frame.get("type") == "stage"]


def test_generate_brackets_skeleton_retrieval_and_structure(monkeypatch):
    """定框架、按支找证据、写结构三段各有一对帧，夹在各自的调用前后。

    这三段此前只有心跳：定框架与写结构各是一次完整的模型调用，界面上分不清
    "在写"与"卡住"。开始帧不带 `count`，结束帧带数量。
    """
    order: list[str] = []
    frames, emit = _collector()

    async def log(payload: dict) -> None:
        await emit(payload)
        if payload.get("type") == "stage":
            order.append(f"frame:{payload['stage']}:{'end' if 'count' in payload else 'start'}")

    material = _material()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create", sources=[material],
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=log, sources_by_id={material.id: material})
    # 测试环境默认把"材料整份进提示词"关着（`conftest.full_text_material_off`），
    # 所以这份材料会走按支检索；检索本身换成替身，这里只看帧。
    monkeypatch.setattr(agent_tools, "_expand_branches", _no_expansion(order))
    monkeypatch.setattr(agent_tools, "_retrieve_branches", _hits_for_two(order))

    result = _generate_tree_once(ctx, _tree_chat(order))

    assert result.ok, result.content
    assert [item for item in _stages(frames) if item[0] != agent_tools.DETAIL_STAGE] == [
        (agent_tools.SKELETON_STAGE, "正在定一级分支…", None),
        (agent_tools.SKELETON_STAGE, "已定 3 个一级分支", 3),
        (agent_tools.BRANCH_RETRIEVAL_STAGE, "正在给 3 个分支找证据…", None),
        (agent_tools.BRANCH_RETRIEVAL_STAGE, "2/3 个分支找到了证据", 2),
        (agent_tools.STRUCTURE_STAGE, "正在写整棵树的结构…", None),
        (agent_tools.STRUCTURE_STAGE, "结构写完，共 4 个节点", 4),
    ]
    # 每段的开始帧在它的调用之前、结束帧在调用之后；三段依次排开
    def pos(mark: str) -> int:
        return order.index(mark)

    assert pos("frame:skeleton:start") < pos("call:skeleton") < pos("frame:skeleton:end")
    assert (pos("frame:branch_retrieval:start") < pos("call:retrieval")
            < pos("frame:branch_retrieval:end"))
    assert pos("frame:structure:start") < pos("call:structure") < pos("frame:structure:end")
    assert (pos("frame:skeleton:end") < pos("frame:branch_retrieval:start")
            < pos("frame:structure:start") < pos("call:detail"))


def test_retrieval_frames_are_absent_when_the_material_fits_whole(monkeypatch):
    """材料整份进提示词时不做按支检索，也就没有这一对帧。"""
    order: list[str] = []
    frames, emit = _collector()
    material = _material()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create", sources=[material],
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit, sources_by_id={material.id: material})
    # 测试环境默认关着这条路（见 `conftest.full_text_material_off`），这里要它开着。
    monkeypatch.setattr(agent_tools, "FULL_TEXT_MATERIAL_CHARS", 50_000)
    monkeypatch.setattr(agent_tools, "_expand_branches", _no_expansion(order))
    monkeypatch.setattr(agent_tools, "_retrieve_branches", _hits_for_two(order))

    result = _generate_tree_once(ctx, _tree_chat(order))

    assert result.ok, result.content
    assert [item for item in _stages(frames) if item[0] == agent_tools.BRANCH_RETRIEVAL_STAGE] == []
    assert "call:retrieval" not in order


def test_the_new_frames_are_no_ops_without_a_channel():
    """没有事件通道时，新加的三段帧一次 `emit` 都不多，生成照常成功。"""
    result = _generate_tree_once(_ctx(emit=None), _tree_chat([]))

    assert result.ok, result.content


# ---------------------------------------------------------------- 7 入图那一步的帧


def _graph_stub(monkeypatch, *, configured: bool = True, available: bool = True,
                count: int = 0, cooldown: float = 0.0) -> None:
    """把图存储换成最便宜的替身：连接在、查实体数给 `count`、熔断读 `cooldown`。

    `cooldown` 是**熔断状态**（`graph_store.cooldown_remaining()`），它与
    `available` 是同一件事的两种读法（`available() == cooldown_remaining() <= 0`），
    但入图那一步只用得着它：`scoped_entity_count` 把"库坏了"折成 0，前后两次
    `cooldown_remaining()` 的差是唯一能把"刚连不上"与"图里真没有"分开的信号。
    """
    monkeypatch.setattr(agent_tools.graph_store, "configured", lambda: configured)
    monkeypatch.setattr(agent_tools.graph_store, "available", lambda: available)
    monkeypatch.setattr(agent_tools.graph_store, "scoped_entity_count",
                        lambda scope=None: count)
    monkeypatch.setattr(agent_tools.graph_store, "cooldown_remaining",
                        lambda: cooldown)


def _ingest_stub(monkeypatch, *, fail: bool = False) -> None:
    """把 `graph_ingest.ingest_graph` 换成固定产出（或必抛）的替身。"""
    async def fake(source: Any, *, max_chunks: int = 20, source_id: Any = None) -> dict:
        if fail:
            raise OSError("写不进去")
        return {"chunks": 2, "entities": 5, "edges": 4, "failed": 0, "aborted": False}
    monkeypatch.setattr(agent_tools.graph_ingest, "ingest_graph", fake)


def _web_material() -> Source:
    """没有章节目录的一份检索材料（`_outline_entries` 抽不出标题，第五道闸放行）。"""
    return Source(id="s-web", kind=SourceKind.web, status="parsed",
                  filename="wikipedia: 碳中和",
                  text="碳中和是一场跨行业的能源与产业结构调整。" * 12)


def _run_ingest(ctx: RunContext, material: Source) -> Any:
    return _run(agent_tools._ingest_external_graph([material], ctx=ctx))


def test_ingest_brackets_the_step_with_frames(monkeypatch):
    """入图一对帧：开始帧在抽取之前，结束帧带实体数。"""
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    _graph_stub(monkeypatch)
    _ingest_stub(monkeypatch)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)
    material = _web_material()

    result = _run_ingest(ctx, material)

    assert result is not None and result["entities"] == 5
    assert _stages(frames) == [
        (agent_tools.GRAPH_INGEST_STAGE, "正在把 1 份检索材料收进图谱…", None),
        (agent_tools.GRAPH_INGEST_STAGE, "已收进图谱：5 个实体 / 4 条关系", 5),
    ]


def test_ingest_frames_are_absent_when_the_switch_is_off(monkeypatch):
    monkeypatch.delenv(agent_tools.GRAPH_INGEST_ENV, raising=False)
    _graph_stub(monkeypatch)
    _ingest_stub(monkeypatch)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)

    result = _run_ingest(ctx, _web_material())

    assert result is None
    assert frames == []


def test_ingest_frames_are_absent_when_the_graph_is_not_configured(monkeypatch):
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    _graph_stub(monkeypatch, configured=False)
    _ingest_stub(monkeypatch)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)

    result = _run_ingest(ctx, _web_material())

    assert result is None
    assert frames == []


def test_ingest_end_frame_is_zero_when_everything_fails(monkeypatch):
    """一份都没写进去时 0 是结论：开始帧不能悬着，verdict 由诊断说。"""
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    _graph_stub(monkeypatch)
    _ingest_stub(monkeypatch, fail=True)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)

    result = _run_ingest(ctx, _web_material())

    assert result is not None and result["entities"] == 0 and result["failed"] == 1
    stages = _stages(frames)
    assert stages[0] == (agent_tools.GRAPH_INGEST_STAGE, "正在把 1 份检索材料收进图谱…", None)
    assert stages[1][0] == agent_tools.GRAPH_INGEST_STAGE and stages[1][2] == 0


def test_ingest_skip_frame_when_everything_is_already_ingested(monkeypatch):
    """全都入过了：**只有结束帧**，没有"正在把 0 份…"那句自相矛盾的开始帧。"""
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    _graph_stub(monkeypatch, count=1)
    _ingest_stub(monkeypatch)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)

    result = _run_ingest(ctx, _web_material())

    assert result is not None
    assert _stages(frames) == [
        (agent_tools.GRAPH_INGEST_STAGE, "1 份检索材料都已在图谱里，这次跳过", 0),
    ]


def test_ingest_frames_are_absent_when_the_breaker_is_open(monkeypatch):
    """熔断冷却里：一帧都不发，理由由诊断说。"""
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    _graph_stub(monkeypatch, available=False, cooldown=25.0)
    _ingest_stub(monkeypatch)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)

    assert _run_ingest(ctx, _web_material()) is None
    assert frames == []


def test_ingest_frames_are_absent_when_material_has_an_outline(monkeypatch):
    """第五道闸（材料自带目录）：入图的产物没人读，一帧都不发。"""
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    _graph_stub(monkeypatch)
    _ingest_stub(monkeypatch)
    monkeypatch.setattr(agent_tools, "_outline_entries", lambda sources: ["一章"])
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)

    assert _run_ingest(ctx, _web_material()) is None
    assert frames == []


def test_ingest_frames_are_absent_when_the_query_trips_the_breaker(monkeypatch):
    """查询把熔断点亮 = 刚连不上：不能先发一句"正在收进图谱…"再悄悄放弃。

    这是开始帧必须排在查询**之后**的原因：`scoped_entity_count` 把"库坏了"折成 0，
    帧先发的话，用户看到的是"正在把 1 份材料收进图谱…"，然后什么都没有。
    """
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    state = {"cooldown": 0.0}
    monkeypatch.setattr(agent_tools.graph_store, "configured", lambda: True)
    monkeypatch.setattr(agent_tools.graph_store, "available", lambda: True)
    monkeypatch.setattr(agent_tools.graph_store, "cooldown_remaining",
                        lambda: state["cooldown"])

    def trip(scope=None):
        state["cooldown"] = agent_tools.graph_store.FAILURE_COOLDOWN_SECONDS
        return 0

    monkeypatch.setattr(agent_tools.graph_store, "scoped_entity_count", trip)
    _ingest_stub(monkeypatch)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)

    assert _run_ingest(ctx, _web_material()) is None
    assert frames == []


def test_ingest_treats_an_unreadable_prefs_store_as_a_skip_not_a_crash(monkeypatch):
    """偏好库读不到：跳过这一步，理由记 `prefs_unreadable`（不是"你关掉了"）。"""
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    _graph_stub(monkeypatch)
    _ingest_stub(monkeypatch)

    def boom():
        raise RuntimeError("库挂了")

    monkeypatch.setattr(agent_tools.prefs, "graph_ingest_enabled", boom)
    frames, emit = _collector()
    ctx = RunContext(
        request=AgentRunRequest(goal=TOPIC, intent="create",
                                budget=RunBudget(max_model_calls=20, max_tool_calls=5,
                                                 max_seconds=60.0, max_output_tokens=4096)),
        emit=emit)
    skip: list[str] = []

    result = _run(agent_tools._ingest_external_graph(
        [_web_material()], ctx=ctx, skip_sink=skip))

    assert result is None
    assert frames == []
    # 故障要留痕：这一条会被换成 `GRAPH_INGEST_UNAVAILABLE` 的 warn 诊断，
    # 否则"库坏了"与"他自己关掉了"在界面上长得一样。
    assert skip == [agent_tools.GRAPH_SKIP_PREFS]


def test_graph_ingest_deploy_flag_is_read_from_the_environment(monkeypatch):
    """`/api/health` 那一半：部署闸只读环境变量，不碰偏好库。"""
    monkeypatch.delenv(agent_tools.GRAPH_INGEST_ENV, raising=False)
    assert agent_tools.graph_ingest_deploy_enabled() is False
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "1")
    assert agent_tools.graph_ingest_deploy_enabled() is True
    monkeypatch.setenv(agent_tools.GRAPH_INGEST_ENV, "0")
    assert agent_tools.graph_ingest_deploy_enabled() is False
