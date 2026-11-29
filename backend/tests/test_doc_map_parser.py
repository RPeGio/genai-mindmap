"""`scripts/check_doc_map.py` 里**判据自己**的用例（不是闸的 rejects，是"它读不读得懂"）。

`test_rejects_doc_map.py` 管的是"闸会不会红"；这里管的是"这条正则认的是什么"。

`_ROW` 原来是 `^\\|\\s*([a-z-]+)\\s*\\|\\s*`([^`]+)`…`：**用排版代理"这一行在不在"**。
一行 `| Reference | docs/plain.md | … |` 在表里明明白白，它匹配不上，于是
`parse_section` 报"有一行解析不了"，`check()` 的判据②再报一次"`docs/plain.md`
没有登记"——两处红，真因只是一次大小写笔误。

下面两条是一对：一条证明"排版不同不再假红"，一条证明"档位写错仍然红"。
只有前一条会变成"什么都能过"，只有后一条会变成"改了个寂寞"。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_doc_map as doc_map  # noqa: E402

#: **换之前**那条正则。留在这里不是为了用它，是为了让"换之前会假红"这件事有**可执行
#: 的证据**：下面断言它在同一份输入上给 `None`。写在注释里说"以前会漏"是没人验的。
_OLD_ROW = re.compile(r"^\|\s*([a-z-]+)\s*\|\s*`([^`]+)`\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*$")

_TABLE = (
    "<!-- doc-map:begin -->\n"
    "| 档 | 路径 | 题目 | archive 的替代物 |\n"
    "|---|---|---|---|\n"
    "| Reference | docs/plain.md | 无反引号 | — |\n"
    "| entry | `docs/loud.md` | 正常写法 | — |\n"
    "<!-- doc-map:end -->\n"
)


def test_a_row_that_only_differs_in_layout_still_parses() -> None:
    """档名大写 / 路径不带反引号 → 以前报两处假红，现在两行都读得出来。"""
    rows, problems = doc_map.parse_section(_TABLE)
    assert problems == []
    assert [(row.tier, row.path) for row in rows] == [
        ("Reference", "docs/plain.md"), ("entry", "docs/loud.md")]

    #: 换之前的读数：正常那一行读得出来，另外两种排版都读不出来。
    assert _OLD_ROW.match("| entry | `docs/loud.md` | 正常写法 | — |")
    assert not _OLD_ROW.match("| Reference | docs/plain.md | 无反引号 | — |")
    assert not _OLD_ROW.match("| reference | docs/plain.md | 无反引号 | — |")


def test_a_tier_written_in_the_wrong_case_is_still_reported() -> None:
    """宽化没有放过真错：档名写错**仍然红**，只是红在该红的那一条上。

    原来它会同时报 `[解析不了]` 与 `[遗漏]`：前者是排版判据越权，后者是假红
    （那一行明明在表里）。现在只剩 `[档位]`——那是"档写错了"，是真话。
    """
    rows = [doc_map.Row(tier="Reference", path="docs/plain.md",
                        title="题目", substitute="—")]
    problems = doc_map.check(rows, ["docs/plain.md"], [])
    assert any(item.startswith("[档位]") for item in problems), problems
    assert not any(item.startswith("[遗漏]") for item in problems), problems
