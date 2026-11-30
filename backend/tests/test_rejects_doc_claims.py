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


# ---------------------------------------------------------------- E 族：缺 key 的反例
#
# 2026-11-30 那次事故的形状：文档写"本机没有可用 LLM key"，而 `MINDMAP_LLM_API_KEY`
# 就躺在 `run-backend.bat` 里。这两条用例钉的正是那个形状。

def _fake_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """造一套"环境里有值"的 env 来源，并让探针只看它。

    为什么不读真仓库：这条判据在 CI 与本机读到的 env 来源不同（`run-backend.bat` 是
    gitignore 的本机文件），用例要是依赖真文件，两边会得出不同结论。
    """
    (tmp_path / "backend").mkdir(exist_ok=True)
    (tmp_path / "backend" / ".env.example").write_text("DEMO_GATE_KEY=\n", encoding="utf-8")
    bat = tmp_path / "run-backend.bat"
    bat.write_text("set DEMO_GATE_KEY=sk-demo-value\n", encoding="utf-8")
    monkeypatch.setattr(claims, "ENV_SOURCES",
                        (("backend/.env.example", "tracked"), ("run-backend.bat", "local")))
    monkeypatch.setattr(claims, "REPO_DIR", tmp_path)
    return bat


def test_the_gate_rejects_a_doc_claiming_a_key_the_environment_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """判据本身：文档说"未验，缺 X"，而 X 在 env 来源里有值 → 必须命中且是硬命中。

    这是**最便宜**的一条反例，也正是这次事故的成因：那句话从来没有技术阻塞，只是没人
    去确认前提。
    """
    _fake_env(tmp_path, monkeypatch)
    document = tmp_path / "MISSING.md"
    document.write_text("语音这一项未验：缺 `DEMO_GATE_KEY`，等有 key 再测。\n",
                        encoding="utf-8")

    facts = claims.Facts()
    claims.probe_env_values(facts)          # 只看 `_fake_env` 造的那两处
    assert facts.env_values == {"DEMO_GATE_KEY": ("run-backend.bat",)}

    rules = claims._env_claim_rules(facts)
    assert [rule.name for rule in rules] == ["env_claim:DEMO_GATE_KEY"]

    violations = [item for item in claims.scan(facts, rules, [document]) if not item.excused]
    assert len(violations) == 1
    assert violations[0].rule.name == "env_claim:DEMO_GATE_KEY"
    assert "DEMO_GATE_KEY" in violations[0].sentence


def test_the_gate_rejects_that_doc_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端：同一条反例喂给 `--gate`，它必须以非零退出。

    这里用的是**两个环境都有值**的变量（`MINDMAP_LLM_MODE` 在两份模板里都有值），
    所以 CI 与本机的结论一致；上一条用例负责证明"是 E 族抓到的"，这一条只负责退出码。
    """
    document = tmp_path / "MISSING.md"
    document.write_text("本项未验：环境里缺 `MINDMAP_LLM_MODE`，所以没有真跑。\n",
                        encoding="utf-8")
    monkeypatch.setattr(claims, "doc_files", lambda: ([document], []))

    assert claims.main(["--gate"]) == 1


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

