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


# ---------------------------------------------------------------- 判据自己的脆性

#: 一份"用例存在"的样本，专门把旧判据的两个方向都摆进去：
#:
#: - 顶层 `def test_direct` —— 唯一被旧判据认得出的那一种；
#: - 三种**动态注册** —— 都是真的会被 pytest 收集的用例，旧判据一个都认不出（假红）；
#: - 类内 `def test_inside` —— **不**被收集（`unittest.TestCase` 除外，而那类锚点本来
#:   就指不到），旧判据把它算成"存在"（假绿）。
_CASES = '''\
import sys


def test_direct():
    assert True


globals()["test_via_globals"] = lambda: None
sys.modules[__name__].test_via_attribute = lambda: None
setattr(sys.modules[__name__], "test_via_setattr", lambda: None)


class TestGroup:
    def test_inside(self):
        assert True
'''


def test_a_dynamically_registered_case_counts_as_evidence(tmp_path: Path) -> None:
    """`file::用例名` 这种锚，判的是"用例真的会被收集"，不是"文件里有 `def 它(`"。"""
    path = tmp_path / "test_sample.py"
    path.write_text(_CASES, encoding="utf-8")

    assert claims.test_names_in(path) == {
        "test_direct", "test_via_globals", "test_via_attribute", "test_via_setattr"}

    #: 换之前的读数（`_TEST_DEF` 现在是解析失败时的兜底，正好可以拿来当对照）：
    #: 三种动态注册全漏（假红），类内那个反而被算成存在（假绿）。
    assert set(claims._TEST_DEF.findall(_CASES)) == {"test_direct", "test_inside"}


def test_evidence_pointing_at_a_dynamic_case_is_not_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端：一条 `contract` 事实背书给动态注册的用例，`check_evidence` 不许报红。"""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_sample.py").write_text(_CASES, encoding="utf-8")
    monkeypatch.setattr(claims, "REPO_DIR", tmp_path)

    rule = claims.Rule(
        name="demo_fact",
        evidence="tests/test_sample.py::test_via_globals",
        kind="contract",
        holds=lambda facts: True,
        expect=lambda facts: "真",
    )
    assert claims.check_evidence([rule]) == []


def test_evidence_pointing_at_a_nested_def_is_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """反方向：缩进在类里的 `def test_*` 不被收集，所以它不算背书（旧判据这里是假绿）。"""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_sample.py").write_text(_CASES, encoding="utf-8")
    monkeypatch.setattr(claims, "REPO_DIR", tmp_path)

    rule = claims.Rule(
        name="demo_fact",
        evidence="tests/test_sample.py::test_inside",
        kind="contract",
        holds=lambda facts: True,
        expect=lambda facts: "真",
    )
    problems = claims.check_evidence([rule])
    assert len(problems) == 1
    assert "test_inside" in problems[0]

