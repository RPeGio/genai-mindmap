"""翻译的编排层：选哪些节点、拼提示词、校验模型输出、落表。

## 这一件翻的是**图的节点**，不是协作消息

`docs/SCOPE.md` §3.2 原来把它写成"翻译是协作消息的附加层"，于是它被挂上了"前置
条件：协作五环全部满足"。那句话对**申报书里那个产品叙事**是成立的（跨语言协作），
但对这一项要交付的三样东西不成立：语言检测、术语表、双语存储，**没有一样需要
权限、合并或坐标**。协作齐了不改变这一件的任何一个判据，协作没齐也拦不住它。

所以这里的输入是 `DiagramContent` 的节点（`agent/shapes.iter_nodes`，三种图型统一），
输出的是一张独立的译文表。它与 `mindmaps/channel.py` 那条实时通道没有任何调用关系
——译文什么时候给，与"谁正在看这张图"无关。

## 翻完之后：源文案改了呢

见 `app/translate/store.py` 与 `app/contracts/translate.py`：译文绑定 `source_hash`，
读的时候算 stale，不删不自动重译。这里只负责**默认把 stale 的那些重新选中**——
用户点一次"翻译成英文"，预期是"这张图的英文是最新的"，而不是"只补没译过的"。

## 模型输出的四条机械校验（它们是"只译不改写"的落点）

1. **条目 id 必须来自输入**：多出来的丢掉。多出来的 id 说明模型在编节点。
2. **合规的条目照落，缺的记 failure**：不整批否决。缺一条就整批丢掉会让一张图
   反复失败，而缺的那几条下一轮会自动被选中（缺行就是 missing，幂等自愈）。
3. **`label` 非空**。
4. **必须原样保留的 token**：`Node.js` / `mind_map` / `v2.1` / `api.gateway` 这类
   **标识符形状**的 token（含 `.` `_` `-` 且首字符是字母）要逐字出现在译文里。
   这是"不许把标识符也译了"的唯一机械判据，也是提示词里那条约束能被验的那一半。

**刻意不做长度比校验**（译文比原文长三倍就告警那种）：它在短标题上分不出"好的
意译"与"模型改写"——中文十二字译成英文明明经常要二十几个字母。一条会响却不可判的
告警，唯一的效果是训练人忽略告警。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from app.agent.shapes import iter_nodes
from app.contracts.mindmap import DiagramContent, Node
from app.contracts.translate import (
    LANG_LABELS,
    GlossaryTerm,
    GlossaryView,
    LanguageGuess,
    NodeTranslation,
    TranslateFailure,
    TranslateReport,
    TranslateRequest,
    TranslationView,
)
from app.generation.service import GenerationError, chat_async
from app.mindmaps import repository as map_repository
from app.translate import detect as detect_module
from app.translate import glossary as glossary_module
from app.translate import store

logger = logging.getLogger(__name__)

#: 一次调用翻多少个节点。40 是**输出侧**的容量：每行是一条短标题（契约上限 200 字），
#: 40 条在 4096 个输出 token 里放得下还留了余量。更大的批会在长图上撞
#: `finish_reason=length`，而那一次的产出会整批作废——批长与重试代价成正比。
BATCH_SIZE = 40

#: 一批的输出上限。与 `BATCH_SIZE` 一起定的：40 条短标题的译文远到不了这个数，留着
#: 余量是因为 `detail`（≤400 字）也在里面。
BATCH_MAX_TOKENS = 4096

#: `detail` 超过这个字数就**只译标题**。判据：这一件做的是**节点级短标题**的翻译
#: （SCOPE §3.2 原文写的就是"节点 ≤200 字短标题"），而一份两千字的说明属于"整篇
#: 翻译"——那是另一件事，它的成本、术语一致性与分段策略都不同。硬把它塞进这一批
#: 只会让一次调用翻不动，而失败的那批会带上整个节点。
DETAIL_LIMIT = 400

#: 标识符形状的 token：首字符是字母，且含 `.` `_` `-` 里的至少一个。
#: `Node.js` / `mind_map` / `v2.1` / `api.gateway` / `deep-seek`。
#: **不含**纯单词（`Server` 该译成"服务器"）与纯数字（`2024` 不在字母开头这一档）。
_IDENT_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)+")

#: 提示词。两段分开是因为它们回答的问题不同：system 说**怎么译**，user 说**译什么**。
#: 写成一段时，模型会把"待译内容"当成指令的一部分，于是它在 JSON 前后加解释。
SYSTEM_PROMPT = """你是术语级翻译器。把用户给出的导图节点逐条译成目标语言。

硬约束（违反任何一条，这次输出都算不合格）：
1. 只翻译，不改写：不增删信息、不解释、不总结、不合并、不拆分、不补全省略的内容。
2. 标题是导图上的短标题，译文也要短。不要为了通顺而加词，不要加标点以外的修饰。
3. 专名、版本号、代码标识符、数字与单位原样保留：Node.js、v2.1、35%、MCP、api.gateway
   这些不许翻成中文或别的语言，也不许改大小写。
4. 不加任何前后缀（不要"译文："、不要 Translation:、不要引号包裹整条）。
5. 只输出 JSON，形如：
   {"items":[{"id":"<输入的 id>","label":"<译文>","detail":"<译文或 null>"}]}
   items 的 id 必须与输入逐个对应，不许增删、不许改 id。
6. 输入里 detail 是 null 的，输出里也必须给 null。"""


class _Candidate(dict):
    """一条待译节点。用 `dict` 而不是 `dataclass`：它要被 `json.dumps` 直接发出去，
    多一层属性访问只会在拼请求体时多一次转换。"""


def _source_text(node: Node) -> str:
    """检测与术语命中用的那段文本：``label`` + ``detail``。

    两个槽一起看，因为"这一条是中文还是英文"这件事由整条内容决定，而 `label` 可能
    只有一个词（`扩容`），单看它连文字系统都拿不准。
    """
    return f"{node.label} {node.detail or ''}".strip()


def _kept_tokens(text: str) -> list[str]:
    """这段源文案里**必须原样出现在译文里**的 token（标识符形状的）。"""
    return _IDENT_TOKEN.findall(text or "")


def guesses(content: DiagramContent) -> list[LanguageGuess]:
    """逐节点的语言检测。**不落库、不调模型**：纯码点统计，一张千节点图是毫秒级。

    它是"翻译之前先看一眼"的那只眼睛：检测错了的代价被压到"多翻一次"（见
    `app/translate/detect.py`），但用户仍该看得见"这一条被当成了什么语言"。
    """
    result: list[LanguageGuess] = []
    for node in iter_nodes(content):
        script, lang, confidence, alternatives = detect_module.detect(_source_text(node))
        result.append(LanguageGuess(node_id=node.id, lang=lang, script=script,
                                    confidence=confidence, alternatives=alternatives))
    return result


def _collect(
    content: DiagramContent,
    request: TranslateRequest,
    stored: dict[str, store.StoredTranslation],
) -> tuple[list[_Candidate], int, int]:
    """挑出这一轮要译的节点：`(待译, 跳过数, 只译标题的条数)`。

    三条判据，顺序有意义：

    1. `node_ids` 给了就只看它们（用户常常只改了一支）；
    2. 译文没过期且没 `force` → 跳过（**这是幂等的那一条**：重复点"翻译"不该重复
       付钱）；
    3. 检测可信且源语言**就是**目标语言 → 跳过。不可信时宁可翻一次：漏翻的表现是
       "英文图里混着几行中文"，而用户没有任何办法知道那是检测的锅。
    """
    wanted = set(request.node_ids) if request.node_ids else None
    todo: list[_Candidate] = []
    skipped = 0
    deferred = 0
    for node in iter_nodes(content):
        if wanted is not None and node.id not in wanted:
            continue
        _script, lang, confidence, _alternatives = detect_module.detect(_source_text(node))
        current_hash = store.source_hash_of(node.label, node.detail)
        row = stored.get(node.id)
        if row is not None and row.source_hash == current_hash and not request.force:
            skipped += 1
            continue
        if lang == request.lang and detect_module.is_confident(confidence):
            # 源就是目标语言。`force` 也不翻它：把中文再"译"成中文只会得到一次
            # 无意义的改写，而改写正是这一件要防的事。
            skipped += 1
            continue
        detail = node.detail if node.detail and len(node.detail) <= DETAIL_LIMIT else None
        if detail is None and node.detail:
            deferred += 1
        todo.append(_Candidate(node_id=node.id, label=node.label, detail=detail,
                               source_hash=current_hash, source_lang=lang,
                               confidence=confidence))
    return todo, skipped, deferred


def _batch_prompt(batch: list[_Candidate], request: TranslateRequest,
                  terms: list[GlossaryTerm], lang_label: str) -> str:
    """这一批的 user 消息。**待译内容放在 JSON 里**，不拼成一句句话：那会让模型
    把"待译文本"读成"指令"，于是它在输出里回答而不是翻译。"""
    payload = {
        "target_language": f"{lang_label}（{request.lang}）",
        "items": [{"id": item["node_id"], "label": item["label"],
                   "detail": item["detail"]} for item in batch],
    }
    body = json.dumps(payload, ensure_ascii=False)
    block = glossary_module.prompt_block(terms)
    return f"{block}\n\n{body}" if block else body


def _check_batch(
    batch: list[_Candidate], raw: Any, terms: list[GlossaryTerm],
) -> tuple[list[dict[str, Any]], list[TranslateFailure], list[str], list[str]]:
    """校验一批输出：`(可落库的行, 失败, 漏用的术语, 被改写的标识符)`。

    形状不对（`items` 不是列表）整批记失败——那说明模型没照骨架走，逐条去猜哪条
    还对没有意义。
    """
    sources = {item["node_id"]: item for item in batch}
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return [], [TranslateFailure(node_ids=[item["node_id"] for item in batch],
                                     reason="模型输出里没有 items 列表")], [], []
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    seen: set[str] = set()
    glossary_missed: list[str] = []
    rewritten: list[str] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        node_id = entry.get("id")
        label = entry.get("label")
        if not isinstance(node_id, str) or node_id not in sources:
            # 多出来的 id：模型在编节点。丢掉它，但**不记失败**——这条不是输入的
            # 任何一条，报它只会让回执里出现一个用户不认识的 id。
            continue
        if not isinstance(label, str) or not label.strip():
            missing.append(node_id)
            continue
        source = sources[node_id]
        detail = source["detail"]
        if detail is not None:
            translated_detail = entry.get("detail")
            detail = translated_detail if isinstance(translated_detail, str) and translated_detail.strip() else None
            if detail is None:
                missing.append(node_id)
                continue
        seen.add(node_id)
        rows.append({"node_id": node_id, "label": " ".join(label.split()),
                     "detail": detail, "source_hash": source["source_hash"],
                     "source_lang": source["source_lang"],
                     "confidence": source["confidence"]})
        text = f"{source['label']} {source['detail'] or ''}"
        for term in glossary_module.missed_terms(text, label, terms):
            if term not in glossary_missed:
                glossary_missed.append(term)
        for token in _kept_tokens(source["label"]):
            if token not in label and token not in rewritten:
                rewritten.append(token)
    for node_id in sources:
        if node_id not in seen and node_id not in missing:
            missing.append(node_id)
    failures = ([TranslateFailure(node_ids=missing, reason="模型没有给出这一条的译文")]
                if missing else [])
    return rows, failures, glossary_missed, rewritten


async def translate_map(map_id: str, request: TranslateRequest) -> TranslateReport:
    """把这张图译成 `request.lang`。**写库要 `write` 档**（见 `router.translate_map`）。"""
    record = await asyncio.to_thread(map_repository.get_map, map_id)
    if record is None:
        raise LookupError("导图不存在")
    lang_label = LANG_LABELS.get(request.lang, request.lang)
    stored = await asyncio.to_thread(store.load_translations, map_id, request.lang)
    terms = await asyncio.to_thread(store.load_glossary, map_id, request.lang)
    todo, skipped, deferred = _collect(record.content, request, stored)
    report = TranslateReport(map_id=map_id, lang=request.lang, lang_label=lang_label,
                             considered=len(todo) + skipped, skipped=skipped,
                             glossary_used=len(terms), detail_deferred=deferred)
    for start in range(0, len(todo), BATCH_SIZE):
        batch = todo[start:start + BATCH_SIZE]
        report.batches += 1
        report.calls += 1
        prompt = _batch_prompt(batch, request, terms, lang_label)
        try:
            raw = await chat_async(SYSTEM_PROMPT, prompt, max_tokens=BATCH_MAX_TOKENS)
        except GenerationError as error:
            # 一批失败不连坐其它批：一张大图撞上一次超时就把整轮作废，用户会以为
            # "翻译坏了"，而其实只有一批没成。失败的那批下一轮仍是 missing。
            logger.warning("翻译批次失败：map_id=%s lang=%s 第 %d 批：%s",
                           map_id, request.lang, report.batches, error)
            report.failures.append(TranslateFailure(
                node_ids=[item["node_id"] for item in batch], reason=str(error)))
            continue
        rows, failures, missed, rewritten = _check_batch(batch, raw, terms)
        if rows:
            report.translated += await asyncio.to_thread(
                store.save_translations, map_id, request.lang, rows)
        report.failures.extend(failures)
        for term in missed:
            if term not in report.glossary_missed:
                report.glossary_missed.append(term)
        for token in rewritten:
            if token not in report.rewritten_tokens:
                report.rewritten_tokens.append(token)
    if report.translated:
        # 译完广播一帧版本号会让所有客户端重新 `GET` 一次整棵树——而树没有变
        # （译文是旁路数据，不进 `content`）。所以这里**刻意不广播**：那条通道
        # 的语义是"这张图的内容变了"，用它来通知译文更新等于让每个客户端白读一次。
        logger.info("翻译落地：map_id=%s lang=%s 译 %d 条 / 跳 %d 条 / 术语漏用 %d 条",
                    map_id, request.lang, report.translated, skipped,
                    len(report.glossary_missed))
    return report


def view(map_id: str, lang: str) -> TranslationView:
    """这张图在 `lang` 下的译文全貌（含 stale / missing 三个数）。"""
    record = map_repository.get_map(map_id)
    if record is None:
        raise LookupError("导图不存在")
    stored = store.load_translations(map_id, lang)
    nodes: list[NodeTranslation] = []
    current: dict[str, str] = {}
    for node in iter_nodes(record.content):
        current[node.id] = store.source_hash_of(node.label, node.detail)
    for node_id, row in stored.items():
        # 节点可能已经被删掉（译文不会跟着删，见 `store` 的注释）。`stale` 在那种
        # 情况下是 `True`：这条译文对应的源文案已经不在了，它当然不再作数。
        stale = current.get(node_id) != row.source_hash
        nodes.append(NodeTranslation(
            node_id=node_id, label=row.label, detail=row.detail,
            source_hash=row.source_hash, stale=stale,
            source_lang=row.source_lang, confidence=row.confidence,
            updated_at=row.updated_at))
    nodes.sort(key=lambda item: item.node_id)
    stale_count = sum(1 for item in nodes if item.stale)
    missing = sum(1 for node_id in current if node_id not in stored)
    return TranslationView(
        map_id=map_id, map_version=record.version, lang=lang,
        lang_label=LANG_LABELS.get(lang, lang), nodes=nodes, total=len(current),
        translated=len(nodes), stale=stale_count, missing=missing,
        glossary_terms=len(store.load_glossary(map_id, lang)))


def glossary_view(map_id: str, lang: str) -> GlossaryView:
    """术语表视图。`map_id` 不存在时由路由层判 404（这里只读，不判存在）。"""
    return GlossaryView(map_id=map_id, lang=lang,
                        lang_label=LANG_LABELS.get(lang, lang),
                        terms=store.load_glossary(map_id, lang))


__all__ = [
    "BATCH_SIZE",
    "DETAIL_LIMIT",
    "SYSTEM_PROMPT",
    "glossary_view",
    "guesses",
    "translate_map",
    "view",
]
