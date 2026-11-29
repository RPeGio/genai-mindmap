"""`scripts/check_doc_map.py --gate` 的 rejects 用例。

反例：INDEX 第三节少一行登记（有人手删了、或者加了文档没重生成）→ 闸必须红。
这是它存在的理由（"删一行登记"是这道闸最容易被绕过的方式：删了就不报了）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "backend" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_doc_map as doc_map  # noqa: E402


def test_the_gate_rejects_a_missing_registration_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INDEX 第三节少一行登记（有人手删了、或者加了文档没重生成）→ 闸必须红。

    假 INDEX 必须**落在仓库内**：`check()` 里有一句
    `path.relative_to(REPO_DIR)`（入口可达性那一档要打相对路径），把它指到
    `tmp_path` 会先炸在 `ValueError` 上——那是"用例造了个不可能的状态"，不是闸的判据。
    所以写成 `docs/` 下的一个临时文件名，`finally` 删掉。
    """
    real_index = doc_map.INDEX
    real = real_index.read_text(encoding="utf-8")
    lines = real.splitlines(keepends=True)
    #: 第三节里随便挑一行登记删掉。用"最后一条含 docs/ 的表格行"而不是写死文件名：
    #: 这份索引会随文档增删漂，写死一个名字的用例会在别人删文档那天失效。
    candidates = [i for i, line in enumerate(lines)
                  if line.startswith("| ") and "`docs/" in line]
    assert candidates, "INDEX 第三节里应当有登记行"
    row = candidates[-1]

    broken = real_index.with_name("_rejects_check_doc_map.md")
    broken.write_text("".join(lines[:row] + lines[row + 1:]), encoding="utf-8")
    monkeypatch.setattr(doc_map, "INDEX", broken)
    try:
        assert doc_map.main(["--gate"]) == 1
    finally:
        broken.unlink(missing_ok=True)


def test_the_gate_rejects_a_missing_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INDEX 整个没了 → 非零退出（"缺少 docs/INDEX.md，这条闸门无从判起"）。"""
    monkeypatch.setattr(doc_map, "INDEX", tmp_path / "NOPE.md")
    assert doc_map.main(["--gate"]) == 1


def test_the_gate_passes_on_the_real_checkout() -> None:
    """正例：真仓库是绿的。没有这一条，上面两条可以靠"永远红"过。"""
    assert doc_map.main(["--gate"]) == 0
