"""`scripts/check_diagnostic_sides.py --require-documented` 的 rejects 用例。

**为什么这一族必须存在**：这道闸在第三轮之前有 4 条用例，全都断言
`position_problems(...)` 返回了问题列表——它们钉住的是"判据看得到问题"，而
"判据看到问题 → 脚本以非零退出"这一段没有任何用例走过。于是它有两个码从来没被
判过（`SOURCE_QUOTE_*` 那一族走位置参数，静态判据看不见），闸却一直是绿的。

这里的每一条都是**喂进应当相反的输入、断言 `main()` 以非零退出**：输入是造假
`app/` 与造假判定文档，断言的是退出码，不是某个内部函数的返回值。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_diagnostic_sides as sides  # noqa: E402

_CARRIER = """\
from app.contracts.diagnostic import Diagnostic


def only_outside() -> Diagnostic:
    return Diagnostic(level="warn", code="ONLY_OUTSIDE", message="只在 check() 之外产生")
"""


@pytest.fixture
def fake_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """一棵最小的假后端：`app/` 里有码、`docs/` 里有一份空判定文档、没有 `data/`。"""
    backend = tmp_path / "backend"
    (backend / "app").mkdir(parents=True)
    (backend / "app" / "agent.py").write_text(_CARRIER, encoding="utf-8")
    doc = tmp_path / "docs" / "DIAGNOSTIC-TWO-SIDES.md"
    doc.parent.mkdir()
    doc.write_text("# 空判定文档\n", encoding="utf-8")
    for name, value in (("BACKEND", backend), ("APP", backend / "app"),
                        ("DOC", doc), ("DATA", backend / "data")):
        monkeypatch.setattr(sides, name, value)
    return backend


def test_the_gate_rejects_a_code_that_only_lives_outside_check(fake_tree: Path) -> None:
    """一个新码只在 `check()` 之外产生、文档里一个字没写 → 非零退出。"""
    assert sides.main(["--require-documented"]) == 1


def test_the_gate_rejects_an_unregistered_carrier_class(fake_tree: Path) -> None:
    """多出一个含 `code` 字段的类、两张载体表都没有它 → 非零退出。"""
    (fake_tree / "app" / "models.py").write_text(
        "from dataclasses import dataclass\n\n\n@dataclass\nclass NewDiag:\n"
        "    code: str\n    message: str = ''\n", encoding="utf-8")
    assert sides.main(["--require-documented"]) == 1


def test_the_gate_rejects_a_code_position_it_cannot_read(fake_tree: Path) -> None:
    """码位置静态判不出来（属性访问）且没登记进 `DYNAMIC_SITES` → 非零退出。

    这是"认不出就静默跳过"那一条漏的直接反例：判不出来必须让闸红，不能变成"名单里没有"。
    """
    (fake_tree / "app" / "dynamic.py").write_text(
        "from app.contracts.diagnostic import Diagnostic\n\n\n"
        "def reexport(verdict) -> Diagnostic:\n"
        "    return Diagnostic(level='warn', code=verdict.code, message='m')\n",
        encoding="utf-8")
    assert sides.main(["--require-documented"]) == 1


def test_the_gate_passes_on_the_real_checkout() -> None:
    """正例：真仓库上是绿的。没有这一条，上面三条可以靠"永远红"过。"""
    assert sides.main(["--require-documented"]) == 0
