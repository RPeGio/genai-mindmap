"""`scripts/check_gate_rejects.py --gate` 自己的 rejects 用例。

这条闸的规矩是"每条闸都要有一条喂进反例必须红的用例"——那么它自己也要有一条，
否则它就在违它自己的规矩（而它在自己的清单里，`gates()` 会把它自己算进来）。

反例的造法：一个最小的后端——`scripts/check_demo.py` 有非零退出路径（是闸），
`tests/` 是空的（没有 rejects 用例）→ 必须非零退出。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_gate_rejects as gate  # noqa: E402

_GATE_WITHOUT_TEST = """\
import argparse


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gate", action="store_true")
    args = parser.parse_args(argv)
    return 1 if args.gate else 0
"""

_REJECTS_TEST = """\
import subprocess
import sys

_SCRIPT = "check_demo.py"


def test_a_bad_input_rejects() -> None:
    done = subprocess.run([sys.executable, _SCRIPT, "--gate"], capture_output=True)
    assert done.returncode != 0
"""


def _tree(tmp_path: Path) -> Path:
    backend = tmp_path / "backend"
    (backend / "scripts").mkdir(parents=True)
    (backend / "tests").mkdir()
    (backend / "scripts" / "check_demo.py").write_text(_GATE_WITHOUT_TEST, encoding="utf-8")
    return backend


def test_the_gate_rejects_a_gate_without_a_rejects_case(tmp_path: Path) -> None:
    assert gate.main(["--gate"], root=_tree(tmp_path)) == 1


def test_the_gate_rejects_a_case_that_only_checks_an_inner_function(tmp_path: Path) -> None:
    """用例名里有 reject、也引用了脚本，但断言的是内部函数的返回值 → 仍然红。

    这是这道闸自己的边界：它要求的是"断言脚本会红"，不是"断言判据看得到问题"。
    """
    backend = _tree(tmp_path)
    (backend / "tests" / "test_demo.py").write_text(
        "import check_demo\n\n\ndef test_rejects_the_input() -> None:\n"
        "    assert check_demo.check_input('bad') == 1\n", encoding="utf-8")
    assert gate.main(["--gate"], root=backend) == 1


def test_the_gate_passes_when_a_rejects_case_exists(tmp_path: Path) -> None:
    """正例：同一条闸，补上一条"断言退出码"的用例之后就是绿的。"""
    backend = _tree(tmp_path)
    (backend / "tests" / "test_demo.py").write_text(_REJECTS_TEST, encoding="utf-8")
    assert gate.main(["--gate"], root=backend) == 0


def test_the_gate_rejects_on_the_real_checkout() -> None:
    """真仓库同样要过：少了这条，上面三条可以靠"永远红"过。"""
    assert gate.main(["--gate"]) == 0


@pytest.mark.parametrize("flag", ["--gate", "--require-documented"])
def test_both_flag_spellings_count(flag: str) -> None:
    """`--require-documented` 与 `--gate` 都算闸式开关（不靠"名字叫 gate"认）。"""
    import ast

    tree = ast.parse(f'import argparse\np = argparse.ArgumentParser()\n'
                     f'p.add_argument("{flag}", action="store_true")\n')
    assert gate.store_true_flags(tree) == (flag,)


def test_a_threshold_flag_is_not_a_gate() -> None:
    """`--gate 5.0`（float 阈值）不是闸式开关——`measure_library_relevance.py` 就是它。"""
    import ast

    tree = ast.parse('import argparse\np = argparse.ArgumentParser()\n'
                     'p.add_argument("--gate", type=float, default=5.0)\n')
    assert gate.store_true_flags(tree) == ()


def test_a_bool_return_is_not_a_nonzero_exit() -> None:
    """`return True` 不是退出码（`bool` 是 `int` 的子类，这一条钉住那个坑）。"""
    import ast

    assert not gate.exits_nonzero(ast.parse("def f():\n    return True\n"))
    assert gate.exits_nonzero(ast.parse("def f():\n    return 1\n"))
