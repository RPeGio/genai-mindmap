"""语言检测：**判文字系统，不判语言**——只在形状真的能分开时才给语言。

## 为什么不用 langdetect / fasttext

节点是**短标题**（契约上限 200 字，生成侧的上限是十几个字），而短文本的语言检测
本身就不成立：统计模型要的 n-gram 在"服务器扩容"这五个字上根本没有足够样本，
两个库都会给出一个**看起来很确定**的答案。它们各自的代价也不小——一个要带几 MB
的模型文件，另一个是 GPL 的 Java 移植；而 CI 的干净 checkout 上既没有模型文件也
不该为了一个旁路功能去下载。

让模型判则更贵：一张图可以有一千个节点，逐节点判就是一千次调用。

所以这里做的是**能机械判的那一半**：Unicode 码点区段 + 一小张功能词表。判据是
"这个判定错了的后果有多重"——而本模块的产出**不喂给模型**（见下面「检测结果不进
提示词」），所以它错了的代价是"白译一次"或"该翻的没翻"，而不是"译错语言"。

## 检测结果不进提示词（这条决定了整个失效形态）

翻译的提示词里**不写**"源语言是中文"。理由是这条链路上唯一真正会毁掉结果的事：
把中文当成了日文，然后让模型"从日语翻成英语"——它会照着这个错误的假设去猜词义，
用户看到的是一片乱码级别的译文。

而**不告诉它源语言**时，模型看的是原文本身，它自己会判断这是什么语言。检测结果
于是只剩下两个用途：

1. **要不要翻**：源语言（可信时）与目标语言相同时跳过，省一次调用；
2. **要不要显示**：用户在界面上看得见"这条被当成了日语"，可以自己改。

于是"把中文当日文"的最坏后果从"译错"降到"多翻一次"，而这是可以接受的代价。

## 中日那一条歧义

纯汉字的短标题（`東京大学`、`服务器扩容`）在形状上**无法**区分中日，而这是真实
存在的一类。这里的判法是：纯汉字 → 中文，但 `confidence` 只给
`HOMOGLYPH_CONFIDENCE`，且 `alternatives` 里带上 `ja`。带假名的日文（`サーバー`）
才有高置信度——假名是日文的独占证据。

这个数**不是概率**，它只表示"形状有多确定"，所以是写死的两档而不是算出来的。
"""
from __future__ import annotations

import unicodedata

#: 码点区段。顺序无关（每一个字符只会落进一处），但**必须覆盖全部区段**：
#: 落不进任何区段的字母记成 `other`，而 `other` 占主导时结论是"判不出来"。
_SCRIPT_RANGES: tuple[tuple[str, tuple[tuple[int, int], ...]], ...] = (
    ("han", ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))),
    ("hiragana", ((0x3040, 0x309F),)),
    ("katakana", ((0x30A0, 0x30FF), (0x31F0, 0x31FF))),
    ("hangul", ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF))),
    ("cyrillic", ((0x0400, 0x04FF),)),
    ("latin", ((0x0041, 0x005A), (0x0061, 0x007A), (0x00C0, 0x024F))),
    ("thai", ((0x0E00, 0x0E7F),)),
    ("arabic", ((0x0600, 0x06FF),)),
)

#: 判不出来。与契约里的 `UNDETERMINED` 同一个字符串，两处各写一份是因为这个模块
#: 只依赖标准库（它要能在不装 pydantic 的场合被单独跑）。
UNDETERMINED = "und"

#: 纯汉字（无假名）时给中文的置信度。中日共用汉字，短标题上这就是**形状的上限**。
HOMOGLYPH_CONFIDENCE = 0.62

#: 带假名的日文。假名是日文独占的证据，但它也可能是"中文里混了一个日文品牌名"，
#: 所以不给 1.0。
KANA_CONFIDENCE = 0.94

#: 谚文（韩语）。同样不是独占证据（朝鲜语文本里会夹汉字），但强得多。
HANGUL_CONFIDENCE = 0.92

#: 西里尔字母。能判"这是西里尔"，判"这是俄语"要靠词频——而目标语言里只有俄语是
#: 西里尔，所以这里给一个高但不封顶的置信度（乌克兰语/保加利亚语也是它）。
CYRILLIC_CONFIDENCE = 0.86

#: 拉丁字母的**功能词**投票表。只收最高频的那几个词——它们出现的概率在短句里
#: 足够高（"the server is down" 里就有两个），而收得越多，误判的机会越大。
#: 每个词只投一票，按词而不是按出现次数计（重复出现的 the 不说明它是英语，
#: 只说明这一段在讲同一个东西）。
_LATIN_VOTES: dict[str, frozenset[str]] = {
    "en": frozenset({"the", "and", "of", "is", "are", "to", "for", "with"}),
    "fr": frozenset({"le", "la", "les", "des", "est", "une", "pour", "avec"}),
    "de": frozenset({"der", "die", "das", "und", "ist", "nicht", "mit", "fur"}),
    "es": frozenset({"el", "los", "las", "una", "para", "con", "que", "es"}),
}

#: 拉丁字母靠功能词投票得到的最好成绩能有多确定。**它比纯汉字那条还低**：一票
#: 定音的短标题（`the server`）与"英文标题里恰好有个 `des`"在形状上一样。
LATIN_VOTE_CONFIDENCE = 0.70

#: 拉丁字母只投到**一票**时的置信度。它必须落在 `CONFIDENCE_FLOOR` 之下——
#: 一个词（`des` 在德语里是属格、在法语里是复数冠词）不足以断定语言，而"判错了还
#: 跳过翻译"的后果是英文图里留着几行没译的中文。
LATIN_SINGLE_VOTE_CONFIDENCE = 0.52

#: 拉丁字母但一个功能词都没有时给 `en` 的置信度。`Node.js`、`PDF 导出`、`MCP`
#: 这类短标题没有语种信息，判成"不知道"但把 `en` 放在候选里。
LATIN_BARE_CONFIDENCE = 0.34

#: 混排惩罚系数。中文标题里带一个英文术语（`MCP 协议`）时，主导文字系统仍然是
#: 汉字，但结论要扣一点——扣多少与次导占比成正比，见 `detect`。
MIX_PENALTY = 0.15

#: **字符数不是权重。** 一个汉字/假名/谚文大致等于一个词，而一个拉丁词要三五个
#: 字母——按原始字符数比较，`MCP 协议`（三个字母 + 两个汉字）会被判成拉丁文本主导，
#: 而这正是技术导图里最常见的形状："中文标题里夹着英文缩写"。
#:
#: 权重只有一档判据：**这种文字平均几个字符表达一个词**。拉丁 3、西里尔 2，
#: CJK 与泰文/阿拉伯文按 1（它们的词没有字母拼接这回事）。
_EQUIV_WEIGHT: dict[str, float] = {
    "latin": 1 / 3,
    "cyrillic": 1 / 2,
}

#: 低于这个数的判定**不用于"跳过翻译"**。判据在模块 docstring 那一段：不确定就翻。
#:
#: 0.55 这个位置是被两侧挤出来的，不是拍的：
#:   - **上面**：混排的汉字标题（`MCP 协议`，扣分之后是 0.57）要够得着，否则一张
#:     中文图上每次"翻成中文"都会白花一次调用；
#:   - **下面**：拉丁的一票判定（`LATIN_SINGLE_VOTE_CONFIDENCE`）要够不着，否则
#:     "恰好有个 des" 就会被当成"这已经是目标语言了"。
CONFIDENCE_FLOOR = 0.55


def _script_of(char: str) -> str:
    code = ord(char)
    for name, ranges in _SCRIPT_RANGES:
        for low, high in ranges:
            if low <= code <= high:
                return name
    return "other"


def script_counts(text: str) -> dict[str, int]:
    """每个文字系统各有多少个**字母类**字符。

    `unicodedata.category` 第一位是 `L` 的才计：数字、标点、空白、emoji 都不是
    语言证据。`MCP-2024` 里只有三个字母，而 `2024` 与 `-` 一个都不算——这正是
    "短标题里塞了版本号"这种真正常见的形状要的处理。
    """
    counts: dict[str, int] = {}
    for char in text or "":
        if unicodedata.category(char)[0] != "L":
            continue
        name = _script_of(char)
        counts[name] = counts.get(name, 0) + 1
    return counts


def equivalent_counts(counts: dict[str, int]) -> dict[str, float]:
    """按 `_EQUIV_WEIGHT` 折算成"等效词数"再比较。

    这一步是 `MCP 协议` 能判中文的全部原因：按字符数是拉丁赢（三比二），按等效词数
    是汉字赢（二比一），而后者才是"这段文本主要在讲哪种语言"。
    """
    return {name: count * _EQUIV_WEIGHT.get(name, 1.0) for name, count in counts.items()}


def _latin_language(text: str) -> tuple[str, float, list[str]]:
    """拉丁字母里靠功能词投票猜语言：`(语言, 置信度, 候选)`。"""
    words = {word.strip("'’").lower() for word in (text or "").split()}
    votes: dict[str, int] = {}
    for lang, vocabulary in _LATIN_VOTES.items():
        hits = len(words & vocabulary)
        if hits:
            votes[lang] = hits
    if not votes:
        return "en", LATIN_BARE_CONFIDENCE, ["en"]
    ranked = sorted(votes.items(), key=lambda item: (-item[1], item[0]))
    best, best_votes = ranked[0]
    # 平票时**不猜**：两个语言的票数一样，说明这段文本的语种信息不足，选一个只是
    # 因为我们恰好先遍历了它。给一个低置信度并把对手放进候选，界面会显示两个可能。
    tied = [lang for lang, count in ranked if count == best_votes]
    if len(tied) > 1:
        return best, LATIN_BARE_CONFIDENCE, tied
    confidence = LATIN_VOTE_CONFIDENCE if best_votes >= 2 else LATIN_SINGLE_VOTE_CONFIDENCE
    return best, confidence, [other for other, _count in ranked[1:]]


def detect(text: str) -> tuple[str, str, float, list[str]]:
    """`(文字系统, 语言, 置信度, 候选)`。判不出来时语言是 `UNDETERMINED`。

    判定顺序是有判据的，不能换：

    1. **假名优先**。有假名就是日文，即使汉字占绝大多数（`東京の交通`）——假名是
       日文独占的证据，而汉字不是。
    2. **谚文次之**。同样的理由。
    3. **汉字但无假名** → 中文 + 低置信度 + 候选日语。这一档就是模块 docstring
       里那条歧义。
    4. 其余按主导文字系统给一个保守的答案。
    """
    counts = script_counts(text)
    if not counts:
        return UNDETERMINED, UNDETERMINED, 0.0, []
    # 主导判定用**等效词数**（见 `equivalent_counts`），假名的存在性判定用原始计数
    # ——"有没有假名"这件事不该被权重打折。
    equivalent = equivalent_counts(counts)
    total = sum(equivalent.values())
    kana = counts.get("hiragana", 0) + counts.get("katakana", 0)
    han = equivalent.get("han", 0.0)
    hangul = equivalent.get("hangul", 0.0)
    latin = equivalent.get("latin", 0.0)
    cyrillic = equivalent.get("cyrillic", 0.0)
    # 次导占比：混排惩罚用它。只有一个文字系统时它是 0，惩罚因此也是 0。
    ordered = sorted(equivalent.values(), reverse=True)
    mix = (ordered[1] / total) if len(ordered) > 1 and total else 0.0

    def _damp(confidence: float) -> float:
        return round(max(0.0, confidence - MIX_PENALTY * mix), 3)

    if kana:
        script = "kana" if not counts.get("han") else "han"
        return script, "ja", _damp(KANA_CONFIDENCE), (["zh"] if counts.get("han") else [])
    if hangul >= max(han, latin, cyrillic, 1):
        return "hangul", "ko", _damp(HANGUL_CONFIDENCE), (["zh"] if counts.get("han") else [])
    if han >= max(latin, cyrillic, 1):
        # 纯汉字。`alternatives` 里带 `ja` 不是保守，是**诚实**：这一档本来就分不开。
        return "han", "zh", _damp(HOMOGLYPH_CONFIDENCE), ["ja"]
    if cyrillic >= max(latin, 1):
        return "cyrillic", "ru", _damp(CYRILLIC_CONFIDENCE), []
    if latin:
        lang, confidence, alternatives = _latin_language(text)
        return "latin", lang, _damp(confidence), alternatives
    # 只剩泰文/阿拉伯文/其它：这些不在目标语言白名单里，如实说"判不出来"。
    dominant = max(counts.items(), key=lambda item: item[1])[0]
    return dominant, UNDETERMINED, 0.0, []


def is_confident(confidence: float) -> bool:
    """这个检测结果够不够用来做"跳过翻译"的决定。见 `CONFIDENCE_FLOOR`。"""
    return confidence >= CONFIDENCE_FLOOR


__all__ = [
    "CONFIDENCE_FLOOR",
    "HOMOGLYPH_CONFIDENCE",
    "UNDETERMINED",
    "detect",
    "equivalent_counts",
    "is_confident",
    "script_counts",
]
