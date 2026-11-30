"""译文的存储：`source_hash` 是防漂移的支点，`stale` 是**算出来的**。

这份用例钉四件事：

1. **指纹只认 `label` 与 `detail`**，且 `None` 与空串同值——否则"保存一次"里契约
   把空格子折成 `None` 这一步会造出一批假 stale。
2. **一个语言一个键**：同一节点两种语言是两行，互不覆盖；同一节点同一语言重译是
   upsert，不是第二行（否则界面要自己挑哪一行是新的，而挑法没有判据）。
3. **术语表整体替换**：重复 PUT 同一份内容，两次之后表里还是那么多行。
4. **删图要带走译文与术语表**：`map_id` 被重新建出来时（导入旧 JSON、恢复备份），
   留下来的行会挂在一张不属于它们的图上，且它们通得过所有校验。
"""
from __future__ import annotations

from app.contracts.mindmap import MindMapContent
from app.contracts.translate import GlossaryTerm
from app.mindmaps import repository
from app.translate import store


def _content(*labels: str, detail: str | None = None) -> MindMapContent:
    return MindMapContent.model_validate({
        "title": "图",
        "root": {"id": "r", "label": "根", "children": [
            {"id": f"n{index}", "label": label, "detail": detail}
            for index, label in enumerate(labels)]},
    })


def _row(node_id: str, label: str, detail: str | None = None) -> dict:
    return {"node_id": node_id, "label": label, "detail": detail,
            "source_hash": store.source_hash_of(label, detail),
            "source_lang": "zh", "confidence": 0.62}


def test_none_and_blank_detail_hash_the_same():
    """空字符串与 `None` 必须同指纹：契约把纯空白折成 `None`，而这条链上两种值都会
    出现（库里的老行、刚构造的对象）。"""
    assert store.source_hash_of("标题", None) == store.source_hash_of("标题", "")


def test_hash_separates_the_two_slots():
    """两个槽用 NUL 拼，不是空格：用空格时 `("a b", "")` 与 `("a", "b")` 会撞。"""
    assert store.source_hash_of("a b", None) != store.source_hash_of("a", "b")


def test_hash_is_short_and_stable():
    digest = store.source_hash_of("服务器扩容", None)
    assert len(digest) == store.HASH_CHARS
    assert digest == store.source_hash_of("服务器扩容", None)


def test_translations_round_trip_per_language():
    """两种语言是两行，互不覆盖。"""
    record = repository.create_map(_content("服务器扩容"), owner="user:t1")
    store.save_translations(record.id, "en", [_row("n0", "Server scale-out")])
    store.save_translations(record.id, "ja", [_row("n0", "サーバーの拡張")])
    english = store.load_translations(record.id, "en")
    japanese = store.load_translations(record.id, "ja")
    assert english["n0"].label == "Server scale-out"
    assert japanese["n0"].label == "サーバーの拡張"


def test_saving_the_same_node_twice_updates_in_place():
    """同一节点同一语言重译是 upsert：一行，且指纹跟着换。"""
    record = repository.create_map(_content("旧标题"), owner="user:t1")
    store.save_translations(record.id, "en", [_row("n0", "Old title")])
    store.save_translations(record.id, "en", [_row("n0", "New title")])
    rows = store.load_translations(record.id, "en")
    assert len(rows) == 1
    assert rows["n0"].label == "New title"


def test_glossary_replace_is_idempotent():
    """整体替换：同一份内容 PUT 两次，表里还是那几条。

    顺序**不按输入**，按 `source_term` 排（`ORDER BY`）：同一份术语表两次读出来必须
    同序，而"输入什么顺序就读出什么顺序"要求一个 `seq` 列，而它没有任何读者。
    """
    record = repository.create_map(_content("图"), owner="user:t1")
    terms = [GlossaryTerm(source_term="思维导图", target_term="mind map"),
             GlossaryTerm(source_term="节点", target_term="node", note="不要译成 point")]
    store.replace_glossary(record.id, "en", terms)
    store.replace_glossary(record.id, "en", terms)
    loaded = store.load_glossary(record.id, "en")
    assert {term.source_term for term in loaded} == {"思维导图", "节点"}
    assert len(loaded) == 2
    assert loaded == store.load_glossary(record.id, "en"), "两次读出来必须同序"
    assert store.load_glossary(record.id, "ja") == [], "语向之间不能串"


def test_replacing_with_empty_list_clears_the_glossary():
    record = repository.create_map(_content("图"), owner="user:t1")
    store.replace_glossary(record.id, "en", [GlossaryTerm(source_term="图", target_term="diagram")])
    store.replace_glossary(record.id, "en", [])
    assert store.load_glossary(record.id, "en") == []


def test_deleting_a_map_takes_its_translations_and_glossary():
    """删图连带删译文，否则同一个 `map_id` 被重新建出来时会挂在别人的图上。"""
    record = repository.create_map(_content("图"), owner="user:t1")
    store.save_translations(record.id, "en", [_row("n0", "Diagram")])
    store.replace_glossary(record.id, "en", [GlossaryTerm(source_term="图", target_term="diagram")])
    assert repository.delete_map(record.id, owner="user:t1") == "deleted"
    assert store.load_translations(record.id, "en") == {}
    assert store.load_glossary(record.id, "en") == []


def test_translation_of_another_map_is_not_visible():
    """译文按 `map_id` 隔离：两张图各有自己的 `n0`。"""
    first = repository.create_map(_content("甲"), owner="user:t1")
    second = repository.create_map(_content("乙"), owner="user:t1")
    store.save_translations(first.id, "en", [_row("n0", "Alpha")])
    assert store.load_translations(second.id, "en") == {}
