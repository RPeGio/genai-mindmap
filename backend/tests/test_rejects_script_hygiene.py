"""`scripts/check_script_hygiene.py --gate` 的 rejects 用例。

这道闸有一条真实的反例路径：**拿不到干净 checkout**。它原来会"退回工作树继续判"，
于是在有 `data/` 的机器上说"全部通过"——本地绿、CI 红。上一轮把那条改成报红，但
没人在"脚本会红"这一层钉住它：原有用例断言的是 `report.of("load")` 里有几条，
不是 `main()` 的退出码。

这条用例补的就是那一段：喂进"物化干净树失败"这个反例，断言 `--gate` 退出非零。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_script_hygiene as hygiene  # noqa: E402


def test_the_gate_rejects_when_it_cannot_get_a_clean_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hygiene, "_materialize_clean_tree", lambda: None)
    assert hygiene.main(["--gate", "--only", "load"]) == 1


def test_the_gate_rejects_an_unknown_check_name() -> None:
    """`--only` 里写了个不存在的检查名 → 退出码 2（不是 0，也不是 1：它没判成任何事）。"""
    assert hygiene.main(["--gate", "--only", "not_a_check"]) == 2
