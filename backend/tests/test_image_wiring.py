"""生成侧的配图：模型怎么"配"，以及它配错的三种方式会被怎么处理。

**"多模态混合生成"在这里被收窄成一句话**：模型判断某个节点该配材料里的哪张图，
给出引用 + alt。它不是"模型画一张图"——那条路要文生图，这里没有。收窄成立的三条
依据写在 `agent/tools.py` 的「给节点配图」那一段，这里钉住它们的实现：

  1. 只有**有正文**的图片材料进清单（正文是视觉模型写的描述，"这张图讲什么"的
     唯一文字依据）；
  2. `ref` 必须是清单里的 id，或 http(s) 地址——模型编的 id 过不了校验；
  3. `alt` 必填且会被截到契约上限（没有 alt 的图比没有图更糟）。

另外钉住"提示词不变"这一条：**没有图片材料时，配图那一段一个字符都不拼**。
既有 prompt 用例覆盖的是别的内容，这一条只在这里验。
"""
from __future__ import annotations

from app.agent.tools import (
    _Slot,
    _image_from,
    _image_materials,
    _image_rules,
    _stamp_images,
)
from app.contracts.mindmap import MAX_NODE_IMAGE_ALT_CHARS, MindMapContent
from app.contracts.source import Source, SourceKind
from app.generation.service import validate_generated_content

IMAGE_ID = "s_img"


def _image_source(text: str = "一张手绘的报销流程草图，画了提交、审查、付款三步。",
                  source_id: str = IMAGE_ID) -> Source:
    return Source(id=source_id, kind=SourceKind.image, filename="草稿.png",
                  text=text, status="parsed")


def _tree(*, image: object = None, branches: int = 3) -> dict:
    children = [{"id": f"b{i}", "label": f"分支{i}", "children": []} for i in range(branches)]
    if image is not None:
        children[0]["image"] = image
    return {"title": "示例", "root": {"id": "r", "label": "根", "children": children}}


# ---------------------------------------------------------------- 清单


def test_only_image_sources_with_text_make_it_into_the_list():
    """`kind` 是模态自述；正文非空才是"这张图讲什么"的依据。

    不判 `media_ref`：那个字段为空只说明字节没落盘（磁盘满 / 只读卷），而"这份材料
    是一张图"在那时依然成立——用存储状态当语义判据，会让存储故障升级成"整张图的
    配图引用全被判非法"。
    """
    image = _image_source()
    empty = Source(id="s_empty", kind=SourceKind.image, filename="x.png", text="  ")
    no_bytes = Source(id="s_nobytes", kind=SourceKind.image, filename="y.png",
                      text="一张架构图。", media_ref=None)
    text = Source(id="s_text", kind=SourceKind.text, text="正文", status="parsed")
    listed = _image_materials([image, empty, no_bytes, text])
    assert [source.id for source in listed] == [IMAGE_ID, "s_nobytes"]


def test_no_materials_means_no_prompt_section():
    """**提示词不变**这条的实现点：清单为空时调用方不拼那一段。

    这里只能钉住"清单为空"这一半（另一半是两处 `if image_materials:`），但它是
    全部判断的入口——如果它错了，纯主题生成的每一次调用都会多出一段讲配图的废话。
    """
    assert _image_materials([]) == []
    assert _image_materials([Source(kind=SourceKind.text, text="正文")]) == []


def test_rules_list_the_id_filename_and_description():
    text = _image_rules(_image_materials([_image_source()]))
    assert IMAGE_ID in text
    assert "草稿.png" in text
    assert "手绘的报销流程草图" in text
    # 字段名与契约同名（`ref`），不是 `source`——少一层归一化。
    assert '"ref"' in text


# ---------------------------------------------------------------- 归一化


def test_ref_wins_over_source_and_both_are_accepted():
    assert _image_from({"ref": "a", "alt": "图"}) == {"ref": "a", "alt": "图"}
    # 模型照着"source_id"这个概念写 `source` 是常态，白丢一条正确引用没有意义。
    assert _image_from({"source": "a", "alt": "图"}) == {"ref": "a", "alt": "图"}


def test_missing_alt_drops_the_whole_image():
    """没有 alt 的图在导出里是 `![](...)`——它看起来配了图，比没有图更糟。"""
    assert _image_from({"ref": "a"}) is None
    assert _image_from({"ref": "a", "alt": "   "}) is None
    assert _image_from({"ref": "a", "alt": 42}) is None


def test_non_dict_and_missing_ref_are_dropped():
    assert _image_from("s_img") is None
    assert _image_from(None) is None
    assert _image_from({"alt": "图"}) is None


def test_alt_is_folded_and_capped():
    assert _image_from({"ref": "a", "alt": "一张\n图"}) == {"ref": "a", "alt": "一张 图"}
    long = _image_from({"ref": "a", "alt": "字" * (MAX_NODE_IMAGE_ALT_CHARS + 50)})
    assert long is not None and len(long["alt"]) == MAX_NODE_IMAGE_ALT_CHARS


# ---------------------------------------------------------------- 落树


def test_stamp_images_writes_only_the_nodes_it_knows():
    content = MindMapContent.model_validate(_tree() | {
        "source_usage": [{"source_id": IMAGE_ID, "kind": "image",
                          "filename": None, "char_count": 10}],
    })
    attached = _stamp_images(content, {"b1": {"ref": IMAGE_ID, "alt": "草图"}})
    assert attached == 1
    assert content.root.children[1].image is not None
    assert content.root.children[0].image is None
    # 空表：一次遍历都不做，树一个字节不动。
    assert _stamp_images(content, {}) == 0


def test_stamp_images_skips_a_stamp_that_does_not_fit_the_contract():
    """`alt` 为空的一条 stamp 不该让整棵树在 `model_validate` 时炸掉。"""
    content = MindMapContent.model_validate(_tree())
    assert _stamp_images(content, {"b0": {"ref": "a", "alt": "  "}}) == 0
    assert content.root.children[0].image is None


# ---------------------------------------------------------------- 整树路


def test_valid_generate_keeps_a_good_image_and_reports_it():
    content, diagnostics = validate_generated_content(
        _tree(image={"ref": IMAGE_ID, "alt": "草图"}),
        sources=[_image_source()],
    )
    assert content.root.children[0].image is not None
    codes = {item.code for item in diagnostics}
    assert "IMAGE_ATTACHED" in codes
    assert "IMAGE_DROPPED" not in codes


def test_valid_generate_drops_a_made_up_reference_instead_of_failing_the_tree():
    """**不整树判废**：为一个配图字段把已经花掉的全部调用判失败，代价方向错了。"""
    content, diagnostics = validate_generated_content(
        _tree(image={"ref": "s_made_up", "alt": "草图"}),
        sources=[_image_source()],
    )
    assert content.root.children[0].image is None
    codes = {item.code for item in diagnostics}
    assert "IMAGE_DROPPED" in codes


def test_valid_generate_drops_an_image_aimed_at_a_text_source():
    """张冠李戴：把文本文档的 id 写成图。与上面同一条判据（是不是图片材料）。"""
    text = Source(id="s_text", kind=SourceKind.text, text="正文", status="parsed")
    content, diagnostics = validate_generated_content(
        _tree(image={"ref": "s_text", "alt": "草图"}), sources=[text])
    assert content.root.children[0].image is None
    assert "IMAGE_DROPPED" in {item.code for item in diagnostics}


def test_valid_generate_normalises_source_key_and_caps_alt():
    content, _ = validate_generated_content(
        _tree(image={"source": IMAGE_ID, "alt": "字" * (MAX_NODE_IMAGE_ALT_CHARS + 9)}),
        sources=[_image_source()],
    )
    image = content.root.children[0].image
    assert image is not None
    assert image.ref == IMAGE_ID
    assert len(image.alt) == MAX_NODE_IMAGE_ALT_CHARS


def test_valid_generate_without_sources_keeps_external_urls_only():
    """这一轮没有材料：外部地址仍然成立，材料引用不可能成立。"""
    content, _ = validate_generated_content(
        _tree(image={"ref": "https://example.com/a.png", "alt": "图"}), sources=None)
    assert content.root.children[0].image is not None
    content2, diagnostics2 = validate_generated_content(
        _tree(image={"ref": IMAGE_ID, "alt": "图"}), sources=None)
    assert content2.root.children[0].image is None
    assert "IMAGE_DROPPED" in {item.code for item in diagnostics2}


# ---------------------------------------------------------------- slot 形状


def test_slot_carries_the_image_from_the_model_response():
    """分片路的入口：`_slot_from` 只清洗形状，归属由 `emit` 按本次来源筛。"""
    from app.agent.tools import _slot_from

    slot = _slot_from({"label": "要点", "image": {"ref": IMAGE_ID, "alt": "草图"}}, 5, 0, False)
    assert isinstance(slot, _Slot)
    assert slot.image == {"ref": IMAGE_ID, "alt": "草图"}
    # 没有 image 键的节点：`None`，与加这个字段之前逐字相同。
    assert _slot_from({"label": "要点"}, 5, 0, False).image is None
