"""`scripts/check_doc_claims.py --gate` 的 rejects 用例。

这道闸有 40 多条用例，它们钉的是"每条规则抓得到自己的样例"——也就是"判据看得到
冲突"。**"看得到冲突 → 脚本以非零退出"这一段没有一条用例走过**，所以它一直只是
"看起来有反例覆盖"。

反例在这里是机械生成的，不手写：把某个开关的默认值**反着写**进一份 tmp 文档，
再把 `doc_files()` 换成只含那一份 → `--gate` 必须以非零退出。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_doc_claims as claims  # noqa: E402


def test_the_gate_rejects_a_flipped_switch_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    facts = claims.collect()
    switch_rules = claims._switch_rules(facts)
    assert switch_rules, "开关一族空了，这条反例就没得喂"
    rule = switch_rules[0]
    declared = "关" if rule.holds(facts) else "开"
    env_name = rule.name.split(":", 1)[1]

    document = tmp_path / "FALSE-DEFAULT.md"
    document.write_text(f"`{env_name}` 默认{declared}，部署时不必管它。\n",
                        encoding="utf-8")
    monkeypatch.setattr(claims, "doc_files", lambda: ([document], []))

    assert claims.main(["--gate"]) == 1


def test_the_gate_rejects_a_probe_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """探针本身失败也算红：`facts.problems` 非空时闸不通过（不是"没命中就放行"）。"""
    monkeypatch.setattr(claims, "doc_files", lambda: ([], ["探针读不到那份文件"]))
    assert claims.main(["--gate"]) == 1


def test_the_gate_passes_on_the_real_checkout() -> None:
    """正例：真仓库是绿的。没有这一条，上面两条可以靠"永远红"过。"""
    assert claims.main(["--gate"]) == 0
