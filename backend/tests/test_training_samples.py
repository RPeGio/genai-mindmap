"""训练样本管道：一条样本的形态、两条回溯路、以及"够不够"那两处算术。

这个文件钉的是**判据**，不是数量。真库读数随业务漂（`docs/TRAINING-SAMPLES.md` 里
那份是某一天的值），而下面六件事在任何一天都必须成立：

  1. **一条样本 = 模型给的 A + 用户改成的 B**，两者作用在同一个 `(node_id, field)`；
  2. **`rejected` 优先取候选原文**（`runs.candidate`），取不到才退回 `before` 列，
     且两档分开计数——"关联断没断"的读数就是这两档的比例；
  3. **脚本灌进来的批量事件不是样本**（真库里那 550 条），它要**被排除并被数出来**；
  4. **同一处改动被复制成两张图时只算一条**（`node_id` 跨图不唯一）；
  5. `actor="agent"` 的改动不是人类偏好；
  6. "够不够"是两个数：到阈值的倍数，和评测集能分辨的最小差。

第 6 条单列一节：`min_detectable_delta` 是这个模块里唯一一条**不依赖库里任何数据**
的结论，它算错不会让任何别的用例变红。
"""
from __future__ import annotations

import json
from contextlib import closing

import pytest

from app.agent import runs
from app.contracts.edits import EditEventIn
from app.contracts.mindmap import MindMapContent
from app.memory import training
from app.mindmaps import edits, repository

#: 一棵最小的树：一个根、一个可改的节点。
TREE = {
    "title": "示例",
    "root": {
        "id": "root",
        "label": "主题",
        "children": [
            {"id": "a", "label": "机器学习是人工智能的子领域", "children": []},
        ],
    },
}

#: 同一个 `node_id` 的另一份候选：用来验"候选优先于 `before` 列"。
OTHER_TREE = {
    "title": "示例",
    "root": {
        "id": "root",
        "label": "主题",
        "children": [
            {"id": "a", "label": "候选里写的是这一句", "children": []},
        ],
    },
}


def _map(content: dict | None = None, *, title: str | None = None) -> str:
    body = dict(content or TREE)
    if title is not None:
        body["title"] = title
    return repository.create_map(MindMapContent.model_validate(body)).id


def _event(**overrides) -> EditEventIn:
    base = {
        "actor": "user",
        "kind": "update",
        "field": "label",
        "node_id": "a",
        "before": "机器学习是人工智能的子领域",
        "after": "AI 的子领域",
        "depth": 2,
        "at": "2026-11-17T12:22:40.636Z",
    }
    base.update(overrides)
    return EditEventIn(**base)


def _run(candidate: dict | None = None, *, goal: str = "机器学习的主要方向",
         run_id: str = "run-1") -> str:
    """一次已完成的生成。`candidate` 缺省就是 `TREE`——那正是"模型给了什么"。"""
    claim = runs.begin(run_id, {"goal": goal, "intent": "create"})
    runs.finish(claim.record.run_id, runs.STATUS_DONE,
                candidate=MindMapContent.model_validate(candidate or TREE), mode="model")
    return claim.record.run_id


def _build(**kwargs) -> training.ExportResult:
    with closing(repository.connect()) as conn:
        return training.build(conn=conn, **kwargs)


# ---------------------------------------------------------------- 形态

def test_one_user_edit_of_a_generated_label_is_one_sample():
    """最短的闭环：模型给了 A、用户改成 B → 一条样本，且 A 来自候选原文。"""
    map_id = _map()
    run_id = _run()
    edits.record(map_id, [_event()], owner="guest:abc")

    result = _build()
    assert len(result.samples) == 1
    sample = result.samples[0]
    assert (sample.rejected, sample.chosen) == ("机器学习是人工智能的子领域", "AI 的子领域")
    assert sample.rejected_source == "run_candidate"
    assert sample.run_id == run_id
    assert sample.prompt["goal"] == "机器学习的主要方向"
    # 上下文是"这个节点在树上的哪儿"，不是整棵树：父标题 + 深度 + 兄弟
    assert sample.context["parent_label"] == "主题"
    assert sample.context["depth"] == 1


def test_the_candidate_wins_over_the_before_column():
    """两处对不上时取候选，并把"对不上"记下来——那正是校验数的来源。

    这一条是管道的全部价值所在：`before` 列是**摘要口径**（`contracts/edits.py` 说
    过 `detail` 只存"1800字"），拿它当"模型当时写了什么"是猜；候选才是原文。
    """
    map_id = _map()
    _run(OTHER_TREE)
    edits.record(map_id, [_event(before="事件里记的是这一句")], owner="guest:abc")

    result = _build()
    assert len(result.samples) == 1
    assert result.samples[0].rejected == "候选里写的是这一句"
    assert result.samples[0].rejected_source == "run_candidate"
    assert result.funnel.candidate_checked == 1
    assert result.funnel.candidate_agrees == 0


def test_without_a_candidate_the_before_column_is_used_and_labelled():
    """回溯不到生成原文时不猜：用 `before`，并标成弱来源。"""
    map_id = _map()
    edits.record(map_id, [_event()], owner="guest:abc")

    result = _build()
    assert len(result.samples) == 1
    assert result.samples[0].rejected_source == "event_before"
    assert result.samples[0].run_id is None
    assert result.samples[0].prompt is None
    assert result.funnel.candidate_checked == 0


def test_an_agent_edit_is_not_a_human_preference():
    """`repair` / 自动改写的 `actor` 是 `agent`。那是规则在改，不是人在选。"""
    map_id = _map()
    _run()
    edits.record(map_id, [_event(actor="agent")], owner="guest:abc")

    result = _build()
    assert result.samples == []
    assert result.funnel.dropped_actor == 1


def test_a_summary_shaped_detail_is_dropped():
    """"80字 → 1800字"是长度摘要，不是内容。拿它训会把任务换成"该写多长"。"""
    map_id = _map()
    _run()
    edits.record(map_id, [
        _event(field="detail", before="80字", after="1800字"),
    ], owner="guest:abc")

    result = _build()
    assert result.samples == []
    assert result.funnel.dropped_summary == 1


def test_an_edit_back_to_the_same_value_is_not_a_preference():
    map_id = _map()
    _run()
    edits.record(map_id, [_event(after="机器学习是人工智能的子领域　")], owner="guest:abc")

    result = _build()
    assert result.samples == []
    assert result.funnel.dropped_nochange == 1


# ---------------------------------------------------------------- 假数据与去重

def test_a_bulk_batch_is_excluded_and_counted():
    """同一毫秒 50 条以上判为脚本灌入：不计入样本，但要数出来给人看。"""
    map_id = _map()
    _run()
    events = [
        _event(node_id=f"n{i}", before=f"原标题{i}", after=f"原标题{i}（改）")
        for i in range(training.BULK_BATCH_MIN)
    ]
    edits.record(map_id, events, owner="")

    result = _build()
    assert result.samples == []
    assert result.funnel.bulk_batches == 1
    assert result.funnel.events_dropped_bulk == training.BULK_BATCH_MIN
    assert result.funnel.mark_shaped == training.BULK_BATCH_MIN
    # 两条独立判据（批大小 / `（改）` 后缀）在这批上必须一致，否则说明有一条不再成立
    assert result.funnel.bulk_samples


def test_the_same_edit_on_two_copies_counts_once():
    """`node_id` 跨图不唯一：另存为会复制出同一批 id，一次改动不能被数成两条。"""
    first = _map()
    second = _map(title="副本")
    _run()
    edits.record(first, [_event()], owner="guest:abc")
    edits.record(second, [_event()], owner="guest:abc")

    result = _build()
    assert len(result.samples) == 1
    assert result.funnel.duplicates == 1
    assert result.funnel.maps_with_events == 2
    assert result.funnel.maps_contributing == 1


# ---------------------------------------------------------------- 够不够

def test_an_empty_db_reports_no_factor_rather_than_zero():
    """0 条时"差几倍"不是个数。返回 0 或 1 都会让报告读起来像"差一点点"。"""
    result = _build(target=300)
    assert result.samples == []
    assert result.funnel.factor is None
    assert result.funnel.eta_days is None
    assert "无穷倍" in "\n".join(training.report(result))


def test_the_gap_arithmetic_follows_the_threshold():
    map_id = _map()
    _run()
    edits.record(map_id, [_event()], owner="guest:abc")

    result = _build(target=10, stable=100)
    assert result.funnel.total == 1
    assert result.funnel.gap == 9
    assert result.funnel.factor == 10
    # 只有一天、只有一条：速度是 1 条/天，到 10 条还要 9 天
    assert result.funnel.span_days == 1
    assert result.funnel.eta_days == pytest.approx(9.0)


def test_min_detectable_delta_shrinks_with_more_samples():
    """二十条样本分辨不了十个百分点——这条是"训了也判不出好坏"的那一半。"""
    twenty = training.min_detectable_delta(20)
    hundred = training.min_detectable_delta(100)
    assert twenty > 0.25, "20 条能分辨的最小差应在二十几个百分点量级"
    assert twenty > hundred > training.min_detectable_delta(400)
    assert training.min_detectable_delta(0) == 1.0


def test_the_jsonl_line_is_self_describing():
    map_id = _map()
    _run()
    edits.record(map_id, [_event()], owner="guest:abc")

    line = _build().jsonl()
    assert line.count("\n") == 1
    record = json.loads(line)
    assert record["schema"] == "mindmap-preference/1"
    assert set(record) >= {"prompt", "context", "rejected", "chosen",
                           "rejected_source", "run_id", "model", "field"}


def test_an_empty_result_is_an_empty_text_not_a_comment():
    """0 条 → 空串（写出来就是 0 字节）。文件比一句"没有样本"更难被误读。"""
    result = _build()
    assert result.samples == []
    assert result.jsonl() == ""
