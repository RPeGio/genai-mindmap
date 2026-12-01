"""语言检测：**判文字系统，不判语言**——只在形状真的能分开时给语言。

这份用例钉的不是"识别率"，而是三件在本项目里真的会错的事：

1. **纯汉字的中日歧义必须被承认**。给中文，但置信度只有 `HOMOGLYPH_CONFIDENCE`，
   候选里带 `ja`——把这一档判成"很确定的中文"，就会在日文标题上给出一个高置信度的
   错误答案，而那正是这条链路上最贵的一种错（`translate/detect.py` 的模块 docstring）。
2. **不可信的结果不许用来跳过翻译**。`is_confident` 是那条闸，它必须把
   `LATIN_BARE_CONFIDENCE` 那一档拦在外面——`Node.js` 被"确定地"判成英语而跳过，
   用户看到的是一张英文图里混着几行没译的中文。
3. **检测结果不喂给模型**。这条不是靠一个函数能钉住的，所以下面那条用例钉的是它的
   可见后果：提示词里不出现源语言（见 `test_translate_service.py` 里那一条）。
"""
from __future__ import annotations

from app.translate.detect import (
    CONFIDENCE_FLOOR,
    HOMOGLYPH_CONFIDENCE,
    LATIN_BARE_CONFIDENCE,
    UNDETERMINED,
    detect,
    is_confident,
    script_counts,
)


def test_pure_han_is_chinese_but_admits_japanese():
    """纯汉字 → 中文，但**必须**同时承认它也可能是日文。"""
    script, lang, confidence, alternatives = detect("服务器扩容方案")
    assert (script, lang) == ("han", "zh")
    assert confidence == HOMOGLYPH_CONFIDENCE
    assert alternatives == ["ja"], "纯汉字那一档必须把日语放进候选，否则它在撒谎"


def test_kana_makes_it_japanese_even_under_mostly_han():
    """假名是日文的独占证据，汉字占绝大多数也要判日文。"""
    script, lang, confidence, _alternatives = detect("東京の交通渋滞")
    assert lang == "ja"
    assert confidence > HOMOGLYPH_CONFIDENCE, "带假名的判定必须比纯汉字更确定"
    assert script in ("kana", "han")


def test_katakana_only_title_is_japanese():
    """`サーバー` 这种全片假名的标题（技术材料里很常见）要判日文。"""
    assert detect("サーバー")[1] == "ja"


def test_hangul_is_korean():
    assert detect("서버 확장 계획")[1] == "ko"


def test_cyrillic_is_russian():
    assert detect("План расширения сервера")[1] == "ru"


def test_latin_votes_with_function_words():
    """功能词投票：两个以上命中给 `LATIN_VOTE_CONFIDENCE` 那一档。"""
    _script, lang, confidence, _alternatives = detect("the server is down for the region")
    assert lang == "en"
    assert confidence >= 0.6


def test_latin_without_function_words_is_not_confident_enough_to_skip():
    """`Node.js` / `MCP` 这类没有语种信息的短标题：给 en，但**不许**用来跳过翻译。"""
    _script, lang, confidence, alternatives = detect("Node.js")
    assert lang == "en"
    assert confidence == LATIN_BARE_CONFIDENCE
    assert not is_confident(confidence), "不可信的判定不许关掉翻译"
    assert alternatives == ["en"]


def test_tied_latin_votes_refuse_to_pick_one():
    """平票时不猜：两个语言各一票，结论只能是"低置信 + 两个候选"。"""
    _script, lang, confidence, alternatives = detect("the le")
    assert confidence == LATIN_BARE_CONFIDENCE
    assert len(alternatives) >= 2
    assert not is_confident(confidence)
    assert lang in alternatives


def test_mixed_script_lowers_confidence():
    """`MCP 协议`：汉字仍主导，但混排要扣分——扣分是**证据不足**的可见化。"""
    _script, lang, confidence, _alternatives = detect("MCP 协议")
    assert lang == "zh"
    assert confidence < HOMOGLYPH_CONFIDENCE
    assert is_confident(confidence), "扣了分也还够用：汉字仍是主导"


def test_digits_and_punctuation_are_not_language_evidence():
    """`2024-11-30` / `100%` 全是数字与符号 → 判不出来，而不是"英语"。"""
    assert detect("2024-11-30 100%")[:2] == (UNDETERMINED, UNDETERMINED)
    assert detect("2024-11-30 100%")[2] == 0.0


def test_empty_text_is_undetermined():
    assert detect("")[:2] == (UNDETERMINED, UNDETERMINED)
    assert detect("   ")[1] == UNDETERMINED


def test_script_counts_ignores_non_letters():
    """数字、标点、emoji 都不进计数——`MCP-2024` 里只有三个字母。"""
    assert script_counts("MCP-2024") == {"latin": 3}
    assert script_counts("🎯") == {}


def test_floor_sits_below_the_homoglyph_tier():
    """这条顺序是刻意的：纯汉字的判定**够用**（可以跳过"中文译成中文"），
    而拉丁裸判**不够用**。两个数写反了，这两条行为就一起反了。"""
    assert LATIN_BARE_CONFIDENCE < CONFIDENCE_FLOOR <= HOMOGLYPH_CONFIDENCE
