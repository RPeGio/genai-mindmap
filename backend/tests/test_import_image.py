"""导入侧对配图的处置：**丢掉，并报一条 `source_refs_cleared`**。

理由与 `source_refs` / `source_usage` 逐字相同（`importing/normalize.py` 第 ⑤ 条）：
`image.ref` 指向材料的 `source_id`，而导入会把节点 id 全部换新、`source_usage`
清空——带进来的引用是一条指向不存在来源的线，契约层（`_scan_tree`）会硬拒整份
文件。所以它必须在进契约之前消失。

**但它不许静默消失**：用户导出 JSON 再导回来，发现自己配的图全没了而界面上没有
任何提示，那是最难查的一类缺失。所以 `json_import` 数它、`normalize` 念它。
"""
from __future__ import annotations

import json

from app.importing.service import parse_import
from app.importing.normalize import SOURCE_REFS_CLEARED


def _document(**node_extra) -> bytes:
    """一份我们自己的 `to_json` 形状（带 image 与 source_usage.media_ref）。"""
    root = {
        "id": "r", "label": "根", "children": [
            {"id": "a", "label": "甲", "children": [], **node_extra},
            {"id": "b", "label": "乙", "children": []},
            {"id": "c", "label": "丙", "children": []},
        ],
    }
    return json.dumps({
        "title": "带图的图",
        "schema_version": 2,
        "root": root,
        "source_usage": [{
            "source_id": "s_img", "kind": "image", "filename": "草稿.png",
            "char_count": 40, "media_ref": "b" * 64 + ".png",
        }],
    }).encode("utf-8")


def test_image_is_dropped_and_reported():
    result = parse_import("map.json", _document(image={"ref": "s_img", "alt": "草图"}))
    codes = {warning.code for warning in result.warnings}
    assert SOURCE_REFS_CLEARED in codes
    message = next(w.message for w in result.warnings if w.code == SOURCE_REFS_CLEARED)
    # 文案审计：这一句只报"引用清了"，不再数配图张数/来源摘要
    assert message == "导入的引用已清空"
    assert "配图" not in message
    # 树上一个 image 都不许剩：留着它会让整份导入在契约层 422。
    stack = [result.content.root] if hasattr(result.content, "root") else []
    while stack:
        node = stack.pop()
        assert node.image is None
        stack.extend(node.children)


def test_a_document_without_images_gets_no_image_mention():
    """没有配图的文件：那句告警里一个字都不提图（它仍然会因 source_usage 出现）。"""
    result = parse_import("map.json", _document())
    message = next(w.message for w in result.warnings if w.code == SOURCE_REFS_CLEARED)
    assert "配图" not in message
    # 文案审计后三种形状共用一句：不区分是引用、来源摘要还是配图被清掉
    assert message == "导入的引用已清空"
