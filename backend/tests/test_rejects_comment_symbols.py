"""`scripts/check_comment_symbols.py --gate` 的 rejects 用例。

这道闸要能在**四种**输入上红，少一种它就会在某一天静默放过：

1. **`cross`**：注释写 `mod.symbol`，而 `mod.py` 里没有那个 symbol（跨载体引用指错）；
2. **`renamed`**：注释里的名字不存在，而本仓定义名里有一个只差前导下划线的近似名
   （改名残留——`_stamp_origin` 与 `stamp_origin` 那一族）；
3. **`case`**：注释指着一条 `def test_*` 今天不存在的用例；
4. **棘轮**：新增不进基线就红、基线条目缺 `reason` 也红（与
   `acc3/find_unwired.py --gate` 同一套语义：棘轮不是绝对零）。

另外两条**正例**钉住"判不了的不许红"——它们是这道闸不变成噪声的保证：

5. 所有符号都在 → 绿（少了它，上面四条可以靠"永远红"过）；
6. 散文、外部名、对象成员（`store.add`）→ 绿。第三条尤其重要：`store` 是调用处的
   形参，静态取不到"这个对象有什么成员"，判红它等于惩罚正确的注释。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_comment_symbols as gate  # noqa: E402

_MOD = '''\
"""被注释指向的那个模块（测试夹具）：有一个函数、一个类、一个常量。"""

STAMP_LIMIT = 3


def stamp_origin() -> None:
    """写一个来源戳。"""


class Ledger:
    """有 `count` 一个字段。"""

    count: int = 0
'''

_GOOD_DOC = '''\
"""注释里提到的符号全都在（正例）。

`stamp_origin` 与 `Ledger.count` 与 `STAMP_LIMIT` 都在 `mod.py` 里；
`--gate` 是 `add_argument` 里真有的开关。
"""

import argparse

_PARSER = argparse.ArgumentParser()
_PARSER.add_argument("--gate", action="store_true")
'''

_CROSS_BAD = '''\
"""跨载体引用指错：`mod.nonexistent_symbol` 在 `mod.py` 里没有。"""
'''

_RENAMED_BAD = '''\
"""改名残留：这里写的是 `_stamp_origin`，而那个函数叫 `stamp_origin`。"""
'''

_CASE_BAD = '''\
"""用例引用：`test_a_case_that_does_not_exist` 钉着这件事。"""
'''

_UNJUDGED_OK = '''\
"""这些**不该红**：散文、SQL 关键字、对象成员。

`TRUNCATE` 是 SQL 关键字（散文），`store.add(...)` 里的 `store` 是调用处的形参
（静态取不到它有什么成员），`config` 是强调。
"""
'''


def _tree(tmp_path: Path) -> Path:
    """一棵最小的被扫树：`app/` + `scripts/` + `tests/`（缺了哪棵就跳过哪棵）。"""
    root = tmp_path / "backend"
    (root / "app").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / "app" / "mod.py").write_text(_MOD, encoding="utf-8")
    return root


def _baseline(tmp_path: Path, entries: dict | None = None) -> Path:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"entries": entries or {}}, ensure_ascii=False),
                    encoding="utf-8")
    return path


def test_rejects_a_cross_reference_to_a_symbol_the_module_does_not_have(
        tmp_path: Path) -> None:
    """① `mod.symbol` 里的 symbol 不在那个模块里——carrier 是现算的，所以有唯一答案。"""
    root = _tree(tmp_path)
    (root / "app" / "uses.py").write_text(_CROSS_BAD, encoding="utf-8")
    assert gate.main(["--gate"], root=root,
                     baseline_path=_baseline(tmp_path)) == 1


def test_rejects_a_renamed_symbol_whose_old_name_survives_in_a_comment(
        tmp_path: Path) -> None:
    """② 改名残留：`_stamp_origin` 不存在，`stamp_origin` 存在（只差前导下划线）。"""
    root = _tree(tmp_path)
    (root / "app" / "uses.py").write_text(_RENAMED_BAD, encoding="utf-8")
    assert gate.main(["--gate"], root=root,
                     baseline_path=_baseline(tmp_path)) == 1


def test_rejects_a_reference_to_a_test_case_that_no_longer_exists(
        tmp_path: Path) -> None:
    """③ 注释指着一条不存在的用例——用例改名之后最常见的腐烂。"""
    root = _tree(tmp_path)
    (root / "app" / "uses.py").write_text(_CASE_BAD, encoding="utf-8")
    assert gate.main(["--gate"], root=root,
                     baseline_path=_baseline(tmp_path)) == 1


def test_rejects_a_baseline_entry_without_a_reason(tmp_path: Path) -> None:
    """④ 棘轮：进了基线但没有 reason —— 说不出为什么它可以不存在，就别放它过去。"""
    root = _tree(tmp_path)
    (root / "app" / "uses.py").write_text(_RENAMED_BAD, encoding="utf-8")
    entries = {"app/uses.py  _stamp_origin": {"ring": "renamed", "status": "todo"}}
    assert gate.main(["--gate"], root=root,
                     baseline_path=_baseline(tmp_path, entries)) == 1


def test_passes_when_every_symbol_it_names_exists(tmp_path: Path) -> None:
    """正例：`stamp_origin` / `Ledger.count` / `STAMP_LIMIT` / `--gate` 全都在。"""
    root = _tree(tmp_path)
    (root / "app" / "good.py").write_text(_GOOD_DOC, encoding="utf-8")
    assert gate.main(["--gate"], root=root,
                     baseline_path=_baseline(tmp_path)) == 0


def test_passes_on_prose_and_object_members(tmp_path: Path) -> None:
    """正例（这一条是这道闸不变成噪声的保证）：判不了的不能红。

    `TRUNCATE` 是散文（SQL 关键字），`store.add` 是对象成员（`store` 是形参），
    `config` 是强调。三种都不该进闸——判红它们等于惩罚正确的注释。
    """
    root = _tree(tmp_path)
    (root / "app" / "ok.py").write_text(_UNJUDGED_OK, encoding="utf-8")
    assert gate.main(["--gate"], root=root,
                     baseline_path=_baseline(tmp_path)) == 0


def test_the_gate_passes_on_the_real_checkout() -> None:
    """真仓库同样要绿：基线里 37 条都是有理由的历史遗留（本轮边界是不改注释）。"""
    assert gate.main(["--gate"]) == 0
