"""`scripts/check_doc_map.py --gate` 的 rejects 用例。

反例：INDEX 第三节少一行登记（有人手删了、或者加了文档没重生成）→ 闸必须红。
这是它存在的理由（"删一行登记"是这道闸最容易被绕过的方式：删了就不报了）。

## 为什么那条用例不再往真仓库里写临时 md

`check()` 里有一句 `path.relative_to(REPO_DIR)`（入口可达性那一档要打相对路径），
所以"假 INDEX 必须落在仓库内"这个约束曾经看起来是硬的：把 `INDEX` 指到 `tmp_path`
会先炸在 `ValueError` 上。于是那条用例写成"在 `docs/` 下造一个临时文件名，`finally`
删掉"。

那个写法违反的正是本项目今天刚立的那条原则——**"干净 checkout"是三维的**：树对齐、
机器对齐之外，**工作区**是第三维，而所有闸读的都是工作区。

    一个被硬杀的测试（Ctrl-C / OOM / 超时）会留下 `docs/_rejects_check_doc_map.md`
    下一次 `check_doc_map.py --gate` 把它当成"未登记的新文档" → 假红

换法不是把 `REPO_DIR` 改成参数（那会动产品签名，而 `REPO_DIR` 本来就是模块常量、
本来就该被 monkeypatch），也不是"只构造一个假的已读入结构"（那测不到 `REPO_DIR`
相关的真路径逻辑）。而是**造一个迷你 checkout**：`tmp_path` 里放 README、`docs/INDEX.md`
与三份文档，把 `REPO_DIR` / `INDEX` / `README` / `tracked_docs` 一起指过去。走的是
同一条 `main() --gate` 路径、同样八条判据，只是那棵树在临时目录里。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "backend" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_doc_map as doc_map  # noqa: E402


def _mini_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """造一个迷你 checkout 并把 `check_doc_map` 的四个常量指过去。

    判据读的每一样东西都在这棵小树里：`docs/INDEX.md` 的第三节、`git ls-files` 那份
    清单（`tracked_docs` 换成固定值——`tmp_path` 里没有 git，真去跑 `ls-files` 只会
    得到空清单，那会让用例红在"根目录不是仓库"上，而不是"少了登记"上）。
    """
    root = tmp_path
    (root / "docs").mkdir()
    (root / "README.md").write_text("# 迷你仓库\n\n见 [索引](docs/INDEX.md)。\n",
                                   encoding="utf-8")
    (root / "docs" / "INDEX.md").write_text(
        "# 索引\n\n- [a](a.md)\n\n<!-- doc-map:begin -->\n<!-- doc-map:end -->\n",
        encoding="utf-8")
    for name, title in (("a.md", "第一篇"), ("b.md", "第二篇"), ("c.md", "第三篇")):
        (root / "docs" / name).write_text(f"# {title}\n", encoding="utf-8")
    docs = ["README.md", "docs/INDEX.md", "docs/a.md", "docs/b.md", "docs/c.md"]

    monkeypatch.setattr(doc_map, "REPO_DIR", root)
    monkeypatch.setattr(doc_map, "INDEX", root / "docs" / "INDEX.md")
    monkeypatch.setattr(doc_map, "README", root / "README.md")
    monkeypatch.setattr(doc_map, "tracked_docs", lambda: docs)
    return root


def _untracked() -> set[str]:
    """工作区里**未跟踪**的路径（`git status --porcelain -uall` 的 `??` 行）。"""
    done = subprocess.run(["git", "-C", str(_REPO), "status", "--porcelain",
                           "--untracked-files=all"],
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return {line[3:] for line in done.stdout.splitlines() if line.startswith("??")}


def test_the_gate_rejects_a_missing_registration_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INDEX 第三节少一行登记（有人手删了、或者加了文档没重生成）→ 闸必须红。"""
    _mini_repo(tmp_path, monkeypatch)
    index = doc_map.INDEX
    assert doc_map.main(["--write"]) == 0, "第三节生成失败，后面的反例就没得喂"
    # `a.md` 升成 entry：`--write` 一律按 reference 建档，而判据⑧要求 entry 非空。
    generated = index.read_text(encoding="utf-8")
    promoted = generated.replace("| reference | `docs/a.md` |", "| entry | `docs/a.md` |")
    assert promoted != generated, "第三节里没有 a.md 那一行，生成逻辑变了"
    index.write_text(promoted, encoding="utf-8")

    lines = promoted.splitlines(keepends=True)
    #: 第三节里随便挑一行登记删掉。用"最后一条含 docs/ 的表格行"而不是写死文件名：
    #: 这份索引会随文档增删漂，写死一个名字的用例会在别人删文档那天失效。
    candidates = [i for i, line in enumerate(lines)
                  if line.startswith("| ") and "`docs/" in line]
    assert candidates, "生成的第三节里应当有登记行"
    row = candidates[-1]
    removed = lines[row]
    index.write_text("".join(lines[:row] + lines[row + 1:]), encoding="utf-8")

    assert doc_map.main(["--gate"]) == 1
    # 红的理由必须正是"那一份没登记"，而不是副产物（死链、档位、不能到达）。
    text = index.read_text(encoding="utf-8")
    rows, problems = doc_map.parse_section(text)
    assert problems == []
    listed = {row.path for row in rows}
    assert removed.count("`docs/") == 1
    missing = [path for path in doc_map.tracked_docs() if path not in listed]
    assert missing, "删掉的那一行没有被算成遗漏 —— 这条用例就没测到它声称的东西"


def test_the_gate_rejects_a_missing_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INDEX 整个没了 → 非零退出（"缺少 docs/INDEX.md，这条闸门无从判起"）。"""
    monkeypatch.setattr(doc_map, "INDEX", tmp_path / "NOPE.md")
    assert doc_map.main(["--gate"]) == 1


def test_the_gate_passes_on_the_real_checkout() -> None:
    """正例：真仓库是绿的。没有这一条，上面两条可以靠"永远红"过。"""
    assert doc_map.main(["--gate"]) == 0


# ---------------------------------------------------------------- 工作区那一维


def test_the_rejects_case_leaves_no_debris_in_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跑这套反例不许在工作区留下任何未跟踪文件。

    ## 为什么这条要单独存在

    "干净 checkout"是三维的：树对齐、机器对齐，**工作区**是第三维。前两维有闸
    （`git diff` 空、`git ls-files` 对齐），第三维原来一条闸都没有——而我们的闸读的
    恰恰是工作区。那一条在 `docs/` 下写临时 md 的旧用例就是个活例子：正常结束时
    `finally` 删得掉，被硬杀就留一个未跟踪文件，下一次 `--gate` 把那个文件当成
    "未登记的新文档"，于是**红在一个根本不存在的问题上**。

    判据是**差分**而不是"工作区必须为空"：本地改了代码时 `git status` 本来就不空，
    那不是这条用例要管的事。它管的是"跑完这一段之后，有没有多出东西"。
    """
    before = _untracked()
    _mini_repo(tmp_path, monkeypatch)
    doc_map.main(["--write"])
    doc_map.main(["--gate"])
    assert _untracked() - before == set()
