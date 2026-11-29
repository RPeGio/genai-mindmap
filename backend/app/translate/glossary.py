"""术语表怎么用：**塞进提示词**，而且**译后逐条查**。

## 为什么是塞提示词，不是译后替换

译后替换看起来更可靠（一段字符串替换，机械可验），但它会破坏上下文：`图`
在这张图里可能是"导图"也可能是"图形"，把译好的英文里那个词无差别换掉，句子会
在语法上散架；而中文源术语在英文译文里通常**根本不出现**（源词是中文），所以替换
要找的是"模型用的那个近似词"，而那需要一份同义词表——等于把术语表变成第二份模型。

塞进提示词的成本是几十个 token，而它换来的是模型在写这一句时就知道该用哪个词。
它**不保证**遵守（模型会漏），所以还有下半条：译后逐条查。

## 译后查什么（这条必须能被机械判，否则它只是一个说法）

判据只有一条，且它是真的：

    源文案里出现了术语表的源词  →  译文里必须出现术语表规定的译法

查的是**子串**（大小写不敏感）。它有两个边界，两个都写在这里而不是留着让人猜：

- **会误报**：用户规定 `mind map`，模型写 `mindmap` 会被报成漏用。这是有意的——
  提示词里给的是一串确定的字符，让模型逐字用它不是苛求；而若为此做模糊匹配，
  "报漏了"就变成"猜它算不算用了"，那条判据立刻不可审。
- **会漏报**：模型用了那个词但用错了地方（`系统` 规定译成 `system`，模型写成
  `systematic`）不会被抓到。子串判据只能回答"这个字符串出现过吗"，而"用对了没有"
  属于人评——它本来就不该被一条静态判据冒充。

所以这份产出是**回执上的一条清单**，不是一次硬拒：`TranslateReport.glossary_missed`
把漏用的源词列出来，用户决定是重译一次还是改术语表。
"""
from __future__ import annotations

from app.contracts.translate import GlossaryTerm

#: 提示词里术语表那一段的抬头。**逐字固定**：换一句话就等于换了一套指令，而
#: `tests/test_translate_glossary.py` 按它找那一段、断言术语确实被拼进去了。
GLOSSARY_HEADER = "术语表（这些词的译法必须逐字采用，不许换同义词、不许改大小写以外的形式）："


def matched_terms(text: str, terms: list[GlossaryTerm]) -> list[GlossaryTerm]:
    """这段源文案命中了哪几条术语。空文本命中零条。"""
    if not text:
        return []
    return [term for term in terms if term.source_term in text]


def prompt_block(terms: list[GlossaryTerm]) -> str:
    """把术语表拼成提示词的一段。**没有术语时返回空串**（不是一段空抬头）。

    返回空串而不是"术语表：（无）"，是因为那一段的每一行都在告诉模型"这个词必须
    这么译"；一句"（无）"会让它以为这里有一条它没读到的约束。
    """
    if not terms:
        return ""
    lines = [GLOSSARY_HEADER]
    lines.extend(f"- {term.source_term} → {term.target_term}" for term in terms)
    return "\n".join(lines)


def missed_terms(
    source_text: str, translated_text: str, terms: list[GlossaryTerm],
) -> list[str]:
    """源文案命中了、而译文里没出现规定译法的那几条（返回源词，按术语表顺序）。"""
    if not translated_text:
        return [term.source_term for term in matched_terms(source_text, terms)]
    folded = translated_text.casefold()
    return [term.source_term for term in matched_terms(source_text, terms)
            if term.target_term.casefold() not in folded]


__all__ = ["GLOSSARY_HEADER", "matched_terms", "missed_terms", "prompt_block"]
