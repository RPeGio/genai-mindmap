"""`scripts/acc3/find_unwired.py --gate` 的 rejects 用例。

这道闸的判据是棘轮：基线之外的**新增**零引用公开函数 → 红。反例就是那件事本身——
喂一个不在基线里的名字进去，`--gate` 必须非零退出。

它上一轮也没被这一层钉住：`test_wiring_gaps_baseline.py` 判的是"三处缺口是接线问题
而不是逻辑问题"，与这道脚本的退出码没有关系。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ACC3 = Path(__file__).resolve().parents[1] / "scripts" / "acc3"
if str(_ACC3) not in sys.path:
    sys.path.insert(0, str(_ACC3))

import find_unwired  # noqa: E402


def _entry(name: str) -> find_unwired.Entry:
    return find_unwired.Entry(name=name, path="app/nowhere.py", line=1)


def test_the_gate_rejects_a_new_unwired_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(find_unwired, "scan", lambda: [_entry("brand_new_helper")])
    assert find_unwired.main(["--gate"]) == 1


def test_the_gate_rejects_a_baseline_entry_whose_evidence_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """基线条目指向的证据文件没了 → 也红（豁免理由不成立就不算豁免）。"""
    monkeypatch.setattr(find_unwired, "scan", lambda: [])
    monkeypatch.setattr(find_unwired, "_load_baseline",
                        lambda: {"some_helper": {"status": "accepted", "reason": "r",
                                                 "evidence": ["docs/NEVER-EXISTED.md"]}})
    assert find_unwired.main(["--gate"]) == 1


def test_the_gate_passes_on_the_real_checkout() -> None:
    """正例：真仓库是绿的（基线覆盖了现存零引用）。"""
    assert find_unwired.main(["--gate"]) == 0
