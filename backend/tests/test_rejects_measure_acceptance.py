"""`scripts/measure_acceptance.py multimodal` 的 rejects 用例。

这道判据要钉的是一件很具体的事：**"配图 0 条"与"没跑过"必须分开**。所以三档各喂一次
反例，另加一条正例（真台账是绿的）与一条"没有温和模式"（不带开关也红）。

反例全部自造台账（`tmp_path`），不读 `backend/data/`：这条判据在 CI 上本来就没有台账
（它在 gitignore 里），用例要是依赖真台账，CI 与本机会得出不同的结论——那正是这个仓库
最怕的那种不一致。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import measure_acceptance as acc  # noqa: E402


def _ledger(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "multimodal_runs.jsonl"
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
                    encoding="utf-8")
    return path


def _local(monkeypatch: pytest.MonkeyPatch) -> None:
    """把"这台机器是不是 CI"钉成"不是"——CI 上缺台账是 SKIP，这一档要单独测。"""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


def test_the_gate_rejects_a_missing_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """台账不存在 = **没跑过**，不是"0 条配图"。它必须红，而不是打印一个 0。"""
    _local(monkeypatch)
    absent = tmp_path / "nothing.jsonl"
    assert acc.main(["multimodal", "--require-observed", "--ledger", str(absent)]) != 0


def test_the_gate_rejects_too_few_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """采样不足也是 MISSING：1 次跑通可能是运气，"几次"是判据的一部分。"""
    _local(monkeypatch)
    path = _ledger(tmp_path, [{"run_id": "one", "images": 3}])
    assert acc.main(["multimodal", "--require-observed", "--ledger", str(path)]) != 0


def test_the_gate_rejects_zero_images_after_real_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跑了 3 次、一次都没配：那是**读数**（不是缺失），也必须红——否则"0 条"又成了通过。"""
    _local(monkeypatch)
    path = _ledger(tmp_path, [{"run_id": f"r{index}", "images": 0} for index in range(3)])
    assert acc.main(["multimodal", "--require-observed", "--ledger", str(path)]) == 1


def test_a_changed_field_name_is_missing_not_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """台账字段改名 → 报缺失。**绝不能把读不懂当成 0**。"""
    _local(monkeypatch)
    path = tmp_path / "broken.jsonl"
    path.write_text('{"run_id": "a"}\n', encoding="utf-8")
    assert acc.main(["multimodal", "--ledger", str(path)]) != 0


def test_there_is_no_soft_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """不带 `--require-observed` / `--gate` 也红：这道判据没有"温和模式"。

    温和模式就是"0 条配图也能绿"的原形状——那等于把这次事故写成默认值。
    """
    _local(monkeypatch)
    assert acc.main(["multimodal", "--ledger", str(tmp_path / "absent.jsonl")]) == 2


def test_ci_skips_instead_of_going_red(monkeypatch: pytest.MonkeyPatch,
                                       tmp_path: Path) -> None:
    """CI 上没有台账（`backend/data/` 是 gitignore）→ SKIP，不是红。

    判成红等于要求 CI 先真跑一次模型；而静默跳过会让"CI 绿"被读成"本机也绿"，
    所以 `mode_multimodal` 会打印 `SKIP · CI 上没有真跑台账…`。
    """
    monkeypatch.setenv("CI", "true")
    assert acc.main(["multimodal", "--require-observed",
                     "--ledger", str(tmp_path / "absent.jsonl")]) == 0


def test_the_real_ledger_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """正例：真台账（本机跑过的那 6 次）是绿的。没有这一条，上面几条可以靠"永远红"过。"""
    _local(monkeypatch)
    if not acc.LEDGER.exists():
        pytest.skip("本机还没有真跑台账（`measure_multimodal_mix.py --record` 写过才有）")
    assert acc.main(["multimodal", "--require-observed"]) == 0
