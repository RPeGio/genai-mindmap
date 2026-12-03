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

## 批为什么按**字数**切，以及撞上限时为什么**折半**而不是作废

按条数切是这一件最贵的一个错：契约允许 `label` 200 字、`detail` 400 字，于是"一批
40 条"可以是 40 × 9 字，也可以是 40 × 126 字。后者真跑过——121 节点的图，第三次
撞 `finish_reason=length`，那 40 条整批作废，落成 81/121。更糟的是**再点一次还是
81**：`todo` 只剩那 40 条，按同样的条数切出来仍是同样一批，撞的是同一堵墙。用户
点一百次也没用。

所以有两道闸，方向不同：

1. **输入侧按字数切**（`BATCH_MAX_CHARS`）：一批的 `label` + `detail` 码点数封顶。
   输出 token 与输入字数是近似线性的（中文→英文约 1.6 token/字），字数封住，输出
   就落回 `BATCH_MAX_TOKENS` 之内。条数上限（`BATCH_MAX_ITEMS`）留着，但它只是
   "别在全是九字标题的图上把一批塞成几百条"的护栏。
2. **撞上限时折半重来**（`_shrinkable`）：真撞上了就把这一批劈成两半，各自再试，
   直到一条一批。**最小到 1 条还撞上限才是真失败**——那时确实没有更小的单位了，
   记 `TranslateFailure` 让用户看见。

折半只对"这一次输入装不下 / 没跑通"的错误做：模型没配（`ModelNotConfigured`）、
免费额度用完（`FreeQuotaExhausted`）折半只会把一次失败变成六次白等，直接把整批记
失败。判据写在 `_shrinkable` 里，不靠错误文案。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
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
    TranslateFrame,
    TranslateItem,
    TranslateReport,
    TranslateRequest,
    TranslationView,
)
from app.generation.service import (
    FreeQuotaExhausted,
    GenerationError,
    ModelNotConfigured,
    chat_async,
)
from app.mindmaps import repository as map_repository
from app.translate import detect as detect_module
from app.translate import glossary as glossary_module
from app.translate import store

logger = logging.getLogger(__name__)

#: 一批的**条数**上限。它只是护栏，不是切批的判据（判据是字数，见下一条）：
#: 一张全是九字短标题的图上，40 条一批正好；而一张正文两百字的图上，字数的闸先落下。
BATCH_MAX_ITEMS = 40

#: 一批的**输入字数**上限（`label` + `detail` 的码点数合计）。**这才是切批的判据**。
#:
#: 这个数是量出来的，不是拍的。121 节点那张图的未译部分实测 40 条 / 5055 字（均 126
#: 字），按条数切出来的一批撞 `BATCH_MAX_TOKENS` 被硬切、整批作废。中文译成英文的
#: 输出大致是 1.6 token/字，2000 字 ≈ 3200 token，给 4096 留两成余量；同一批的条数
#: 仍是 12–16 条（这张图的尺度），一次往返没有变慢。
BATCH_MAX_CHARS = 2000

#: 一批的输出上限。与 `BATCH_MAX_CHARS` 一起定的（见上一条）：字数闸负责让输出装得下，
#: 这个数只是服务端请求里的上限。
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


def _batch_chars(item: _Candidate) -> int:
    """这一条占多少"输入字数"。`detail` 为 `None` 时只算标题。

    不含 JSON 骨架与 id：它们是常数级的（每条约 20 个字符，且 id 很短），算进去
    只会让闸门随 id 命名漂移。
    """
    return len(item["label"]) + len(item["detail"] or "")


def split_batches(todo: list[_Candidate]) -> list[list[_Candidate]]:
    """按**字数**切批：`(待译条目, 切出来的批)`。这是这一件最贵的一处判据。

    两道闸：`BATCH_MAX_CHARS`（输入字数，主判据）与 `BATCH_MAX_ITEMS`（条数护栏）。
    单条就超过字数闸时它**独占一批**——一条节点不能劈开，而把它塞进任何一批都只会
    让那一批撞上限。

    顺序即 `iter_nodes` 的顺序（根 → 分支），于是流式推送时画布**从上往下**逐条变
    英文，而不是随机跳。
    """
    chunks: list[list[_Candidate]] = []
    current: list[_Candidate] = []
    width = 0
    for item in todo:
        size = _batch_chars(item)
        if current and (width + size > BATCH_MAX_CHARS or len(current) >= BATCH_MAX_ITEMS):
            chunks.append(current)
            current, width = [], 0
        current.append(item)
        width += size
    if current:
        chunks.append(current)
    return chunks


def _shrinkable(error: GenerationError) -> bool:
    """这个错误"把批次变小一点"有没有用。

    有用的那一类都长一个样：这一次的输入或输出没装下（撞 `max_tokens` 被切、响应
    过大、超时、JSON 被切断）。没用的那一类是**配置与额度**——模型名不对、密钥没
    配、免费额度用完了，劈成一条一批仍然会得到同一个失败，而 40 条劈到底要白等
    六轮。判据按类型，不按文案（文案会改，类型不会）。
    """
    return not isinstance(error, (ModelNotConfigured, FreeQuotaExhausted))


def _row_items(rows: list[dict[str, Any]]) -> list[TranslateItem]:
    """落库的那些行 → 流里的一条。**只给库里有、且刚写进去的那三条字段。**"""
    return [TranslateItem(node_id=row["node_id"], label=row["label"], detail=row["detail"])
            for row in rows]


async def _translate_batch(
    batch: list[_Candidate],
    request: TranslateRequest,
    terms: list[GlossaryTerm],
    lang_label: str,
    report: TranslateReport,
) -> AsyncIterator[list[dict[str, Any]]]:
    """译一批，**撞上限就折半重来**；每落库一批产出一次那批的行。

    折半的终止条件是"一条一批还失败"：那时确实没有更小的单位了，记 failure 让人
    看得见。这条判据是"用户点一百次也没用"那个缺陷的反面——上一版的作废是**整批**
    作废，而 todo 只剩那 40 条时切出来仍是同样一批，撞的是同一堵墙。
    """
    report.calls += 1
    prompt = _batch_prompt(batch, request, terms, lang_label)
    try:
        raw = await chat_async(SYSTEM_PROMPT, prompt, max_tokens=BATCH_MAX_TOKENS)
    except GenerationError as error:
        node_ids = [item["node_id"] for item in batch]
        if len(batch) > 1 and _shrinkable(error):
            report.retries += 1
            half = len(batch) // 2
            logger.warning(
                "翻译撞上限，折半重来：map_id=%s lang=%s 第 %d 批 %d 条 → %d + %d：%s",
                report.map_id, request.lang, report.batches,
                len(batch), half, len(batch) - half, error)
            for part in (batch[:half], batch[half:]):
                async for rows in _translate_batch(part, request, terms, lang_label, report):
                    yield rows
            return
        # 一条一批也没成：这是真失败。别的批不连坐（一张大图撞上一次超时就把整轮
        # 作废，用户会以为"翻译坏了"，而其实只有一批没成；失败的那批下一轮仍是 missing）。
        logger.warning("翻译批次失败：map_id=%s lang=%s 第 %d 批 %d 条：%s",
                       report.map_id, request.lang, report.batches, len(batch), error)
        report.failures.append(TranslateFailure(node_ids=node_ids, reason=str(error)))
        return

    rows, failures, missed, rewritten = _check_batch(batch, raw, terms)
    if rows:
        report.translated += await asyncio.to_thread(
            store.save_translations, report.map_id, request.lang, rows)
    for term in missed:
        if term not in report.glossary_missed:
            report.glossary_missed.append(term)
    for token in rewritten:
        if token not in report.rewritten_tokens:
            report.rewritten_tokens.append(token)
    if rows:
        yield rows

    if getattr(raw, "partial", False) and len(batch) > 1:
        # 输出被长度上限切过、但回收出了前几条：**已回收的照落**，剩下那一半再折半
        # 重来。不记 failure——这一批的失败形态是"还没译完"，不是"模型没给"。
        got = {row["node_id"] for row in rows}
        left = [item for item in batch if item["node_id"] not in got]
        if left and len(left) < len(batch):
            report.retries += 1
            logger.warning("翻译输出被截断，已回收 %d 条，剩下的 %d 条折半重来：map_id=%s",
                           len(got), len(left), report.map_id)
            # 只剩一条时不再"折半"（`left[:0]` 会发出一个空批次）：直接重试它。
            parts = [left] if len(left) == 1 else [left[:len(left) // 2], left[len(left) // 2:]]
            for part in parts:
                async for inner in _translate_batch(part, request, terms, lang_label, report):
                    yield inner
            return
    report.failures.extend(failures)


async def _translate_pieces(
    pieces: list[list[_Candidate]],
    request: TranslateRequest,
    terms: list[GlossaryTerm],
    lang_label: str,
    report: TranslateReport,
) -> AsyncIterator[list[dict[str, Any]]]:
    """逐批译完这一轮选中的全部条目，每落库一批产出一次那批的行。

    **同步接口与流式接口走的都是它**：两条路各写一份分批/重试的结果，是同一次翻译
    在"点一下等 40 秒"与"看着它一条条变"两种界面下有不同的成败——其中一种会静默
    漏掉撞上限的那批。
    """
    for batch in pieces:
        report.batches += 1
        async for rows in _translate_batch(batch, request, terms, lang_label, report):
            yield rows


async def _prepare(
    map_id: str, request: TranslateRequest,
) -> tuple[int, list[list[_Candidate]], TranslateReport, list[GlossaryTerm], str]:
    """读库、选条目、切批：返回 `(节点总数, 批, 回执, 术语表, 语言名)`。"""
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
    return len(list(iter_nodes(record.content))), split_batches(todo), report, terms, lang_label


async def translate_map(map_id: str, request: TranslateRequest) -> TranslateReport:
    """把这张图译成 `request.lang`，译完一次性回执。**写库要 `write` 档**。

    它现在只是 `_translate_pieces` 的一个"不要增量"的消费者：分批、折半重试、落库
    全在同一条实现里，与流式那条一字不差（见 `stream_map`）。
    """
    _total, pieces, report, terms, lang_label = await _prepare(map_id, request)
    async for _rows in _translate_pieces(pieces, request, terms, lang_label, report):
        pass
    _log_done(report)
    return report


def _frame(seq: int, frame: TranslateFrame) -> str:
    """一帧 SSE。形状与 `agent/runs/stream` 逐字节同源：`data: {json}\\n\\n`。

    空行是帧边界，前端 `readSse` 按它切；不写它就是"一个 200 的响应，界面上一条
    都不动"。
    """
    payload = frame.model_dump(mode="json")
    payload["seq"] = seq
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _log_done(report: TranslateReport) -> None:
    """译完的日志。**刻意不广播版本号**：译文是旁路数据，不进 `content`；用那条
    "这张图的内容变了"的通道通知译文更新，等于让每个客户端白读一次整棵树。"""
    if report.translated:
        logger.info(
            "翻译落地：map_id=%s lang=%s 译 %d 条 / 跳 %d 条 / 批 %d / 调用 %d / "
            "折半 %d / 术语漏用 %d 条",
            report.map_id, report.lang, report.translated, report.skipped,
            report.batches, report.calls, report.retries, len(report.glossary_missed))


async def stream_map(map_id: str, request: TranslateRequest) -> AsyncIterator[str]:
    """把这张图译成 `request.lang`，**每落库一批就推一帧**。

    ## 为什么是 SSE 而不是轮询

    轮询最便宜（零后端改动），但"逐步呈现"要的粒度是**每一条**，而轮询给的粒度是
    它的间隔：一张 121 节点的图，2000 字一批约 3 批、每批 12–16 条，轮询只会看到
    "0 → 16 → 32 → 全好"三次跳变，且每跳一次都要重读全表。SSE 的基础设施这个仓库
    已经有了（`agent/runs/stream` 与协作通道共用同一份帧解析），这里只是多一条流。

    ## 失败时已经画上去的那半张图

    逐条推 = 中途失败时画布上是"一半英文一半中文"。**这个状态保留**，不回滚：已经
    落库的那些是真译文（`save_translations` 一批一个事务，写进去的就是完整的几条），
    回滚等于把用户已经看见的东西再抹掉一次；而"还剩几条没译"在 `done` 帧与下一次
    `GET` 里都读得出来，界面只需要说实话。
    """
    seq = 0
    try:
        total, pieces, report, terms, lang_label = await _prepare(map_id, request)
    except LookupError:
        # 路由层已经 404 过了；走到这里说明图在开流的那一刻被删了。
        yield _frame(0, TranslateFrame(
            seq=0, type="error", map_id=map_id, lang=request.lang,
            message="导图不存在"))
        return
    seq += 1
    yield _frame(seq, TranslateFrame(
        seq=seq, type="start", map_id=map_id, lang=request.lang, lang_label=lang_label,
        total=total, considered=report.considered, skipped=report.skipped))
    done = 0
    try:
        async for rows in _translate_pieces(pieces, request, terms, lang_label, report):
            if not rows:
                continue
            done += len(rows)
            seq += 1
            yield _frame(seq, TranslateFrame(
                seq=seq, type="batch", map_id=map_id, lang=request.lang,
                lang_label=lang_label, total=total, considered=report.considered,
                skipped=report.skipped, done=done, retries=report.retries,
                items=_row_items(rows)))
    except Exception as error:  # noqa: BLE001 — 流内的任何异常都得变成一帧，否则前端只看到断线
        logger.exception("翻译流出错：map_id=%s lang=%s", map_id, request.lang)
        seq += 1
        yield _frame(seq, TranslateFrame(
            seq=seq, type="error", map_id=map_id, lang=request.lang,
            lang_label=lang_label, total=total, considered=report.considered,
            done=done, retries=report.retries, report=report,
            message=str(error) or "翻译中断"))
        return
    _log_done(report)
    # `stale` / `missing` 只有读一次全貌才知道（读时算）。放在 `done` 帧里回，
    # 而不是让前端拿"我收到了几条"去减。
    try:
        snapshot = await asyncio.to_thread(view, map_id, request.lang)
        stale, missing = snapshot.stale, snapshot.missing
    except LookupError:
        stale, missing = 0, 0
    seq += 1
    yield _frame(seq, TranslateFrame(
        seq=seq, type="done", map_id=map_id, lang=request.lang, lang_label=lang_label,
        total=total, considered=report.considered, skipped=report.skipped, done=done,
        retries=report.retries, stale=stale, missing=missing, report=report))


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
    "BATCH_MAX_CHARS",
    "BATCH_MAX_ITEMS",
    "BATCH_MAX_TOKENS",
    "DETAIL_LIMIT",
    "SYSTEM_PROMPT",
    "glossary_view",
    "guesses",
    "split_batches",
    "stream_map",
    "translate_map",
    "view",
]
