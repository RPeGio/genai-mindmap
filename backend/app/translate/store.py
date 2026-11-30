"""译文的持久化：`node_translations` 与 `translation_glossary` 两张表。

## 为什么这两张表不并进 `mindmaps.content`

见 `app/contracts/translate.py` 的模块 docstring：译文不是这张图的意思，把它塞进
`content` 会让一次语言切换去动三方合并的判据。这里是那条判定的另一半——它独立成
表，于是它独立参与删除、独立读、独立写。

## `source_hash` 记什么

记**译那一刻的源文案指纹**（`source_hash_of` 的产物）。它是整个防漂移机制的支点：
读出来时与当前的源文案比一次，对不上就是 stale。

指纹只算 `label` 与 `detail` 两个字段。别的字段没有理由进来：`color` / `icon` /
`pos` 是样式与坐标，改它们不需要重译；`note` 是用户自己写的备注，译文里没有它的
位置（译文只覆盖生成侧写的那两个文本槽）。

## 为什么 stale 不落库

落库就会出现"状态忘了改"这一类故障，而它没有任何征兆——一条 stale 被记成 fresh
时，用户看到的是一段与当前标题无关的译文，界面上却写着"已是最新"。算出来则不存在
这个问题，且源文案改回去时译文会自动重新对上（它确实又对应上了）。
"""
from __future__ import annotations

import hashlib
from contextlib import closing
from typing import Any, NamedTuple

from app.contracts.translate import GlossaryTerm
from app.db.conn import Conn
from app.mindmaps import repository as map_repository

#: 指纹取 sha256 的前 32 个十六进制字符。与 `knowledge/vector_cache` 的 `text_hash`
#: 同一档长度：它只用来**比相等**，不做任何密码学保证，128 位足够——而写全长会让
#: 这张表的每一行多 32 字节，一张千节点图乘以语向数就是可观的一笔。
HASH_CHARS = 32

#: 源文案两个槽之间的分隔符。用 NUL 而不是换行或空格：`label` 里可以合法出现任何
#: 空白，而 NUL 不会出现在文本里——用空格拼时 `("a b", "")` 与 `("a", "b")` 会撞成
#: 同一个指纹，那正好是"两条不同的源文案被判成同一条"。
_SEP = "\x00"


class StoredTranslation(NamedTuple):
    """`node_translations` 的一行。`stale` 不在这里——它是读的时候算出来的。"""

    node_id: str
    label: str
    detail: str | None
    source_hash: str
    source_lang: str
    confidence: float
    updated_at: str


def source_hash_of(label: str, detail: str | None) -> str:
    """这条源文案的指纹。`detail` 为 `None` 与空串**必须同值**——契约层已经把纯
    空白的 `detail` 折成 `None`，但调用方手里的可能是刚从 JSON 读出来的原始值。"""
    payload = f"{label or ''}{_SEP}{detail or ''}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:HASH_CHARS]


def load_translations(map_id: str, lang: str) -> dict[str, StoredTranslation]:
    """这张图这条语向的全部译文，按 `node_id` 索引。"""
    with closing(map_repository.connect()) as conn, conn:
        rows = conn.execute(
            """SELECT node_id, label, detail, source_hash, source_lang, confidence, updated_at
                 FROM node_translations WHERE map_id = ? AND lang = ?""",
            (map_id, lang)).fetchall()
    return {
        row["node_id"]: StoredTranslation(
            node_id=row["node_id"], label=row["label"], detail=row["detail"],
            source_hash=row["source_hash"], source_lang=row["source_lang"],
            confidence=float(row["confidence"]), updated_at=row["updated_at"])
        for row in rows
    }


def save_translations(
    map_id: str, lang: str, items: list[dict[str, Any]],
) -> int:
    """写入一批译文（upsert）。返回落库条数。

    一批一个事务：中途任何一条失败就整批不写。理由与 `mindmaps/edits.record` 的
    "写不进就算了"相反——那里写的是统计，这里写的是**用户要看的内容**，写半批会
    让界面显示"一半英文一半中文"，而这比"这一批没译上"难解释得多。

    `updated_at` 每次覆盖都刷：它回答的是"这条译文的译文是什么时候给的"，而那条
    字段随每次重译变化，不该与 `created_at` 共用一列。
    """
    if not items:
        return 0
    with closing(map_repository.connect()) as conn, conn:
        for item in items:
            conn.execute(
                """INSERT INTO node_translations
                       (map_id, node_id, lang, label, detail, source_hash,
                        source_lang, confidence, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, nowstamp(), nowstamp())
                   ON CONFLICT (map_id, node_id, lang) DO UPDATE SET
                       label = EXCLUDED.label,
                       detail = EXCLUDED.detail,
                       source_hash = EXCLUDED.source_hash,
                       source_lang = EXCLUDED.source_lang,
                       confidence = EXCLUDED.confidence,
                       updated_at = nowstamp()""",
                (map_id, item["node_id"], lang, item["label"], item.get("detail"),
                 item["source_hash"], item.get("source_lang", ""),
                 float(item.get("confidence", 0.0))))
    return len(items)


def load_glossary(map_id: str, lang: str) -> list[GlossaryTerm]:
    """这张图这条语向的术语表，按源词排序（同一份数据两次读出来次序相同）。"""
    with closing(map_repository.connect()) as conn, conn:
        rows = conn.execute(
            """SELECT source_term, target_term, note FROM translation_glossary
                WHERE map_id = ? AND lang = ? ORDER BY source_term""",
            (map_id, lang)).fetchall()
    return [GlossaryTerm(source_term=row["source_term"],
                         target_term=row["target_term"], note=row["note"])
            for row in rows]


def replace_glossary(map_id: str, lang: str, terms: list[GlossaryTerm]) -> int:
    """整体替换这张图这条语向的术语表。返回条目数。

    **先删后插，同一个事务**：整体替换的语义就是这个，而"先算出差集再逐条增删"
    会多出一条"删完还没插完"的中间态——翻译正好跑在那一刻时，模型看到的是一份
    残缺的术语表，而它不会报错。
    """
    with closing(map_repository.connect()) as conn, conn:
        conn.execute("DELETE FROM translation_glossary WHERE map_id = ? AND lang = ?",
                     (map_id, lang))
        for term in terms:
            conn.execute(
                """INSERT INTO translation_glossary
                       (map_id, lang, source_term, target_term, note, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, nowstamp(), nowstamp())""",
                (map_id, lang, term.source_term, term.target_term, term.note))
    return len(terms)


def delete_map_translations(conn: Conn, map_id: str) -> None:
    """删掉这张图的全部译文与术语表。**由 `repository.delete_map` 在它的事务里调**。

    不删的后果与成员行/版本快照同一类：哪天同一个 `map_id` 被重新建出来（导入一份
    旧 JSON、从备份恢复），这些行会挂在一张**不属于它们**的图上，而它们通得过所有
    校验、画得出来、看起来完全正常。

    `conn` 由调用方给：删图是一个事务（`repository.delete_map` 里四张表连删），
    自己另开一条连接会变成"图删了、译文还在"或者反过来。
    """
    conn.execute("DELETE FROM node_translations WHERE map_id = ?", (map_id,))
    conn.execute("DELETE FROM translation_glossary WHERE map_id = ?", (map_id,))


__all__ = [
    "HASH_CHARS",
    "StoredTranslation",
    "delete_map_translations",
    "load_glossary",
    "load_translations",
    "replace_glossary",
    "save_translations",
    "source_hash_of",
]
