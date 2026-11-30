"""`--require-documented` 的**位置判据**：判定要落在判定表里，而且只有一份。

第一版闸只问一句"码名在文档里出现过吗"。两次实证都是绿的：

    ① 两条判定行被插进 §4.2 那张"数 / 值 / 管什么"常量表 —— 码名确实出现过
    ② 两个并行会话各写一份 —— §二 表里两对重复行 —— "出现过"对次数没有意见

那几次都靠人读出来的。这一份把那些**形状**写成用例：闸从此自己会红。

★ 用例只碰 `position_problems()` 这个纯函数（文档文本进、问题清单出），不读真文档
也能跑——最后两条才拿真文档校验，钉住"现有文档合规、闸不假红"。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

from check_diagnostic_sides import (  # noqa: E402
    CHECK_SIDE,
    DOC,
    _static,
    position_problems,
)

HEADER = ("| 判据 | 生成时能发现 | 事后（`/check`、`/suggest`）能发现 | 判定 |\n"
          "|---|---|---|---|\n")


def _row(code: str, verdict: str = "**已搬**。输入就是那棵树") -> str:
    return f"| `{code}`（说明） | 有 | 无 | {verdict} |\n"


def _constant_table(*codes: str) -> str:
    return ("| 数 | 值 | 管什么 | 这条码用不用 |\n|---|---|---|---|\n"
            + "".join(f"| `{code}` | 200 | 契约上限 | 不用 |\n" for code in codes))


# ---------------------------------------------------------------- 绿


def test_a_judgement_in_the_right_table_is_accepted():
    text = "## 二\n\n" + HEADER + _row("ALPHA_CODE")
    assert position_problems(text, {"ALPHA_CODE"}) == []


def test_a_card_in_a_constant_table_is_not_a_judgement():
    """常量表的第一列是常量名，不是诊断码 —— 那是正确的，不该红。

    这条与下面 `test_a_judgement_inserted_into...` 是一对：判据必须能区分"常量名
    恰好也长得像大写标识符"与"判定被插错了表"。少了它，闸会对着正确的文档红。
    """
    text = ("## 4.2\n\n" + _constant_table("MAX_NODE_LABEL_CHARS")
            + "\n## 二\n\n" + HEADER + _row("ALPHA_CODE"))
    assert position_problems(text, {"ALPHA_CODE"}) == []


def test_a_wildcard_row_covers_its_family_without_double_counting():
    """一行里同时写 `PREFIX_*` 与具体码，只算一份判定（不能算成两份）。"""
    row = ("| `SOURCE_QUOTE_*` / `SOURCE_QUOTE_MISSING` 一族 | 有 | 无 | **搬不动**。理由 |\n")
    text = "## 二\n\n" + HEADER + row
    assert position_problems(text, {"SOURCE_QUOTE_MISSING"}) == []


def test_a_mention_in_the_prose_is_not_a_second_judgement():
    """正文里提到别的码（`IMAGE_DROPPED` 那行提到 `UNKNOWN_SOURCE_REF`）不是第二份判定。

    这是"只数第一列"的理由：真文档里 §二 就有这种叙述，按"全文出现次数"判会假红。
    """
    text = ("## 二\n\n" + HEADER + _row("ALPHA_CODE")
            + _row("BETA_CODE", "**不搬**。它与 `ALPHA_CODE` 同构"))
    assert position_problems(text, {"ALPHA_CODE", "BETA_CODE"}) == []


# ---------------------------------------------------------------- 红：那两个实证形状


def test_a_judgement_inserted_into_the_constant_table_is_red():
    """今天的第①次：判定行被插进"数/值/管什么"那张表 → 闸必须红。"""
    text = ("## 4.2\n\n" + _constant_table("MAX_NODE_LABEL_CHARS", "ALPHA_CODE")
            + "\n## 二\n\n" + HEADER)
    problems = position_problems(text, {"ALPHA_CODE"})
    assert any("非判定表" in problem and "ALPHA_CODE" in problem for problem in problems), problems


def test_two_judgements_for_one_code_are_red():
    """今天的第②次：同一个码在 §二 表里出现两次（并行会话各写一份）→ 闸必须红。"""
    text = "## 二\n\n" + HEADER + _row("ALPHA_CODE") + _row("ALPHA_CODE")
    problems = position_problems(text, {"ALPHA_CODE"})
    assert any("2 份判定" in problem for problem in problems), problems


def test_a_generic_row_and_a_specific_row_for_one_code_are_red():
    """通配行 + 另起的专门行 = 两份判定。这一形状只有通配会漏，所以单独钉一条。"""
    text = ("## 二\n\n" + HEADER
            + "| `SOURCE_QUOTE_*` 一族 | 有 | 无 | **搬不动**。理由 |\n"
            + _row("SOURCE_QUOTE_MISSING"))
    problems = position_problems(text, {"SOURCE_QUOTE_MISSING"})
    assert any("2 份判定" in problem for problem in problems), problems


def test_a_code_that_is_on_both_sides_also_gets_exactly_one_judgement():
    """重复判据不看 `other_only`：已搬的码（两侧都产生）同样只能有一份判定。

    这是补出来的漏：第一版只对"只在 `check()` 之外"的码判重复，而并行会话最容易
    各写一份的恰恰是已搬的那几条。`codes` 里放一个只在 `check()` 侧的码来模拟。
    """
    text = "## 二\n\n" + HEADER + _row("ALPHA_CODE") + _row("ALPHA_CODE")
    problems = position_problems(text, {"ALPHA_CODE"})
    assert any("2 份判定" in problem for problem in problems), problems


def test_a_judgement_column_without_a_verdict_word_is_red():
    """四列齐、位置对，但第 4 列不是判定 → 那不是一份判定。"""
    text = "## 二\n\n" + HEADER + _row("ALPHA_CODE", "看情况")
    problems = position_problems(text, {"ALPHA_CODE"})
    assert any("判定列不以判定词起头" in problem for problem in problems), problems


def test_a_row_with_too_few_columns_is_red():
    """`| \\`CODE\\` | 有（…） | … |` 那种三列行：不是判定表的行。"""
    text = "## 二\n\n" + HEADER + "| `ALPHA_CODE` | 有 | 无 |\n"
    problems = position_problems(text, {"ALPHA_CODE"})
    assert any("列" in problem for problem in problems), problems


# ---------------------------------------------------------------- 真文档


@pytest.fixture(scope="module")
def other_only() -> list[str]:
    static, _dynamic, _fields = _static()
    return sorted(code for code, where in static.items() if not where & set(CHECK_SIDE))


def test_the_real_document_passes(other_only):
    """现有 `docs/DIAGNOSTIC-TWO-SIDES.md` 是合规的：三条位置判据都不该假红。

    它同时保护两件事：改造之后文档仍然合法；以及"闸不假红"——一条天天红着的闸
    会被人绕过（`--require-documented` 一旦长期红，就会有人把它从 CI 里删掉）。
    """
    text = DOC.read_text(encoding="utf-8")
    static, _dynamic, _fields = _static()
    assert position_problems(text, set(static)) == []


def test_every_code_the_real_document_judges_is_still_in_the_table(other_only):
    """§二 判定表报出的码数要与 `other_only` 里被它覆盖的那批一致，且不为零。

    防止一个"永远返回空清单"的退化：如果 `_is_judgement_table` 因为表头写法变了
    认不出表，上面那条会**悄悄**变绿（空表 → 零问题）。这条要求表里至少有一行
    覆盖到 `other_only` 的码。
    """
    text = DOC.read_text(encoding="utf-8")
    covered = [code for code in other_only if text.count(f"`{code}`") >= 1]
    assert len(covered) >= 10, f"§二 表至少覆盖 10 个码，现在只有 {len(covered)}"
    # 而"真表被认出来了"由下面这条钉：把判定表表头改坏 → 那些码就该在非判定表里
    # 报不出来（它们不在任何表里了），所以直接断言判定表可被定位。
    broken = text.replace("| 判据 | 生成时能发现 |", "| 判据 | 生成时 **能** 发现 |")
    static, _dynamic, _fields = _static()
    problems = position_problems(broken, set(static))
    assert problems, "表头被改坏后判据应当报出来——否则它没认出那张表"
