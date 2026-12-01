"""`scripts/measure_graph_verdict.py pool --gate` 的 rejects 用例。

## 这条闸为什么需要反例

它守的是本项目栽过三次的那个坑：**图证据一条都没落区间**，而读数上长得像"图没用"。
2026-12-01 查出来是真因是 id 错配——建图走 `read_text()`、评测走 `parse_text()`（会 strip），
同一份 `docs/PLAN.md` 算出两个 `content_hash`（59397 / 59396 字，差结尾那个换行），图边指向
建图那行而评测的 `id_map` 只有评测那行。丢证据只记 `logger.debug`，于是"证据被丢"与
"图真没用"在终端上是同一个形状。

所以这条闸**不许只在真环境上绿**：它必须有两条"喂进应当相反的输入就会红"的用例，一条是
图存储根本没配（MISSING=2，那不是 0 条而是没测过），一条是池内有证据却一条没落区间
（ZERO=1，那正是 id 错配的形状）。第三条正例钉住"判据不是永远红"。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import measure_graph_verdict as gate  # noqa: E402

_MISSING = {"queries": 50, "entity_hit_proper": 43, "entity_hit_legacy": 23,
            "pool_proper": 0, "pool_legacy": 0,
            "on_span_proper": 0, "on_span_legacy": 0,
            "gain_proper": 0, "gain_legacy": 0}

_ID_MISMATCH = {"queries": 50, "entity_hit_proper": 43, "entity_hit_legacy": 23,
                "pool_proper": 223, "pool_legacy": 147,
                "on_span_proper": 0, "on_span_legacy": 0,
                "gain_proper": 0, "gain_legacy": 0}

_DETACHED_EDGES = {"queries": 50, "entity_hit_proper": 43, "entity_hit_legacy": 23,
                   "pool_proper": 0, "pool_legacy": 0,
                   "on_span_proper": 0, "on_span_legacy": 0,
                   "gain_proper": 0, "gain_legacy": 0}

_ALIGNED = {"queries": 50, "entity_hit_proper": 43, "entity_hit_legacy": 23,
            "pool_proper": 223, "pool_legacy": 147,
            "on_span_proper": 46, "on_span_legacy": 23,
            "gain_proper": 8, "gain_legacy": 7}


def _reading(tmp_path: Path, total: dict) -> Path:
    path = tmp_path / "graph-pool.json"
    path.write_text(json.dumps({"total": total, "rows": []}, ensure_ascii=False),
                    encoding="utf-8")
    return path


def test_the_gate_rejects_when_the_graph_store_is_not_configured(monkeypatch) -> None:
    """图存储没配时不是"0 条图证据"，是没测过 —— 必须 MISSING(2)，不许绿。"""
    monkeypatch.delenv("MINDMAP_NEO4J_PASSWORD", raising=False)
    assert gate.main(["pool", "--gate"]) == 2


def test_the_gate_rejects_a_reading_where_no_evidence_landed_on_span(tmp_path: Path) -> None:
    """池内 223 条图证据、落区间 0 条 —— 这正是 id 错配的形状，必须红。"""
    assert gate.main(["pool", "--gate", "--from-json", str(_reading(tmp_path, _ID_MISMATCH))]) == 1


def test_the_gate_rejects_a_reading_with_detached_graph_edges(tmp_path: Path) -> None:
    """命中了 43 条问法的图实体，却一条证据都没出来 —— 边指向另一个库，同样必须红。"""
    assert gate.main(["pool", "--gate",
                      "--from-json", str(_reading(tmp_path, _DETACHED_EDGES))]) == 1


def test_the_gate_rejects_a_reading_with_no_queries(tmp_path: Path) -> None:
    """一条问法都没有时不许报 OK(0)——"没测"与"测了是 0"要分开。"""
    assert gate.main(["pool", "--gate",
                      "--from-json", str(_reading(tmp_path, {"queries": 0}))]) == 2


def test_the_gate_passes_on_an_aligned_reading(tmp_path: Path) -> None:
    """正例：落区间 46 条（id 对齐之后那一轮的真实读数）→ 绿。少了这条，上面四条可以靠永远红过。"""
    assert gate.main(["pool", "--from-json", str(_reading(tmp_path, _ALIGNED))]) == 0


@pytest.mark.parametrize(("total", "expected"), [
    ({"queries": 50, "on_span_proper": 46, "pool_proper": 223}, 0),
    ({"queries": 50, "on_span_proper": 0, "pool_proper": 223}, 1),
    ({"queries": 50}, 1),
    ({"queries": 0, "on_span_proper": 46}, 2),
    ({}, 2),
])
def test_the_three_tiers_are_decided_by_the_reading_not_by_the_environment(
        total: dict, expected: int) -> None:
    """三档判据是纯函数：给定读数就能定档，不读环境、不连库。"""
    assert gate._pool_verdict(total)[0] == expected
