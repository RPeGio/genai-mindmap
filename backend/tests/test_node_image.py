"""节点配图的契约（`NodeImage` + `Node.image` + `_scan_tree` 的来源判据）。

这里钉住五件事，每一件都对应一种"改了会静默出错"的方式：

  1. **旧图零迁移**。库里所有记录都没有 `image`，缺省必须是 `None`——多一个必填
     字段就等于"下次保存 422"（`note` / `detail` / `color` / `role` 各踩过一次）。
  2. **`alt` 必填**。一张没有 alt 的图在导出里是 `![](...)`，那比没有图更糟：它
     看起来配了图。
  3. **材料引用必须是本次的一张图片**。这是"跨模态对齐"里唯一机械可验的那一半：
     模型编一个不存在的 `source_id`、或把一份文本文档的 id 写成图，都在契约层被拒。
  4. **外部 http(s) 地址放行**。它不依赖我们的来源体系，所以不参与第 3 条。
  5. **三种形状共用 `Node`**，所以树 / 鱼骨 / 流程都必须能挂图——改一个类就足够的
     前提是这里真的验了三处。
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.contracts.mindmap import (
    MAX_NODE_IMAGE_ALT_CHARS,
    FishboneContent,
    FlowContent,
    MindMapContent,
    NodeImage,
    is_external_image_ref,
)
from app.contracts.source import SourceKind, SourceUsage

IMAGE_ID = "s_img"


def _usage(*items: tuple[str, str]) -> list[dict]:
    """`(source_id, kind)` → `source_usage` 的字典列表。"""
    return [
        {"source_id": source_id, "kind": kind, "filename": None, "char_count": 10}
        for source_id, kind in items
    ]


def _tree(image: object = None, *, usage: list[dict] | None = None) -> dict:
    """一棵最小的树；`image` 挂在根上（`None` 表示不写这个键）。"""
    root: dict = {"id": "r", "label": "根", "children": []}
    if image is not None:
        root["image"] = image
    body: dict = {"title": "配图", "root": root}
    if usage is not None:
        body["source_usage"] = usage
    return body


IMAGE_USAGE = _usage((IMAGE_ID, "image"))


# ---------------------------------------------------------------- ① 零迁移


def test_image_is_optional_and_defaults_to_none():
    """旧图（没有 `image` 键）照常读进来，字段缺省是 `None`。"""
    content = MindMapContent.model_validate(_tree())
    assert content.root.image is None
    # 显式 null 与省略这个键必须是同一条路（前端会发 null）。
    explicit = MindMapContent.model_validate(_tree(None))
    assert explicit.root.image is None


def test_blank_image_is_not_silently_accepted():
    """`extra="forbid"` + 两个必填字段：一条畸形的配图不许静默变成"没有图"。

    静默变成 `None` 会让"模型写了但写坏了"和"模型没写"在数据里长得一样，
    而这两件事对用户的意思不同（后者不需要修）。
    """
    with pytest.raises(ValidationError):
        NodeImage(ref=IMAGE_ID)
    with pytest.raises(ValidationError):
        NodeImage(ref=IMAGE_ID, alt="   ")
    with pytest.raises(ValidationError):
        NodeImage(ref="   ", alt="一张图")
    with pytest.raises(ValidationError):
        NodeImage(ref=IMAGE_ID, alt="一张图", width=100)


# ---------------------------------------------------------------- ② alt


def test_alt_is_folded_and_capped_by_the_contract():
    """换行折成空格、超长按契约上限截断由调用方做；契约只拒空与超长。"""
    image = NodeImage(ref=IMAGE_ID, alt="一张\n手绘的流程图")
    assert image.alt == "一张 手绘的流程图"
    assert len(NodeImage(ref=IMAGE_ID, alt="字" * MAX_NODE_IMAGE_ALT_CHARS).alt) == \
        MAX_NODE_IMAGE_ALT_CHARS
    with pytest.raises(ValidationError):
        NodeImage(ref=IMAGE_ID, alt="字" * (MAX_NODE_IMAGE_ALT_CHARS + 1))


def test_ref_is_stripped():
    assert NodeImage(ref=f"  {IMAGE_ID}  ", alt="图").ref == IMAGE_ID


# ---------------------------------------------------------------- ③ 结构判


def test_material_image_must_be_an_image_source_in_source_usage():
    """材料引用要同时满足两条：在 `source_usage` 里，且那份来源是 image。"""
    ok = MindMapContent.model_validate(
        _tree({"ref": IMAGE_ID, "alt": "草图"}, usage=IMAGE_USAGE))
    assert ok.root.image is not None
    assert ok.root.image.ref == IMAGE_ID


def test_a_text_source_cannot_be_used_as_an_image():
    """把一份文本文档的 id 写成图——画布上那张图与这一支讲的事毫无关系。

    这条判据是"张冠李戴"的机械防线：不需要任何语义比较，也拦得住模型最常犯的
    那种错（把 source_refs 里的第一个 id 抄到 image 上）。
    """
    usage = _usage((IMAGE_ID, "text"))
    with pytest.raises(ValidationError, match="不是本次输入里的图片材料"):
        MindMapContent.model_validate(_tree({"ref": IMAGE_ID, "alt": "草图"}, usage=usage))


def test_unknown_source_id_is_rejected():
    with pytest.raises(ValidationError, match="不是本次输入里的图片材料"):
        MindMapContent.model_validate(
            _tree({"ref": "s_made_up", "alt": "草图"}, usage=IMAGE_USAGE))


def test_image_requires_source_usage_to_exist_at_all():
    """没有任何来源时，材料引用一律拒——这正是"缺省全部放行"要避免的形态。"""
    with pytest.raises(ValidationError, match="不是本次输入里的图片材料"):
        MindMapContent.model_validate(_tree({"ref": IMAGE_ID, "alt": "草图"}))
    # 而外部地址在同一张图上照常放行。
    external = MindMapContent.model_validate(
        _tree({"ref": "https://example.com/a.png", "alt": "草图"}))
    assert external.root.image is not None


# ---------------------------------------------------------------- ④ 外部地址


@pytest.mark.parametrize("ref", ["http://example.com/a.png",
                                 "HTTPS://example.com/a.png",
                                 " https://example.com/a.png "])
def test_external_http_refs_are_recognised(ref):
    assert is_external_image_ref(ref)


@pytest.mark.parametrize("ref", ["s_img", "data:image/png;base64,AAAA",
                                 "javascript:alert(1)", "file:///c:/a.png", ""])
def test_non_http_refs_are_not_external(ref):
    """`data:` / `javascript:` 不是外部图片——它们进 `<img src>` 与 `![]()` 都能执行。"""
    assert not is_external_image_ref(ref)


def test_external_ref_needs_alt_too():
    with pytest.raises(ValidationError):
        NodeImage(ref="https://example.com/a.png", alt="")


# ---------------------------------------------------------------- ⑤ 三种形状


def test_fishbone_bone_can_carry_an_image():
    content = FishboneContent.model_validate({
        "title": "鱼",
        "problem": "为什么慢",
        "source_usage": IMAGE_USAGE,
        "bones": [{"category": "人", "root": {
            "id": "b1", "label": "人", "children": [],
            "image": {"ref": IMAGE_ID, "alt": "现场照片"},
        }}],
    })
    assert content.bones[0].root.image is not None
    with pytest.raises(ValidationError, match="不是本次输入里的图片材料"):
        FishboneContent.model_validate({
            "title": "鱼",
            "problem": "为什么慢",
            "source_usage": _usage((IMAGE_ID, "text")),
            "bones": [{"category": "人", "root": {
                "id": "b1", "label": "人", "children": [],
                "image": {"ref": IMAGE_ID, "alt": "现场照片"},
            }}],
        })


def test_flow_stage_step_can_carry_an_image():
    content = FlowContent.model_validate({
        "title": "流程",
        "source_usage": IMAGE_USAGE,
        "stages": [{"id": "s1", "root": {
            "id": "n1", "label": "提交", "children": [],
            "image": {"ref": IMAGE_ID, "alt": "截图"},
        }}],
    })
    assert content.stages[0].root.image is not None


def test_image_survives_the_json_round_trip():
    """`model_dump` / `model_validate` 必须保住它——导出 JSON 走的就是这条路。"""
    content = MindMapContent.model_validate(
        _tree({"ref": IMAGE_ID, "alt": "草图"}, usage=IMAGE_USAGE))
    again = MindMapContent.model_validate(content.model_dump(mode="json"))
    assert again.root.image == content.root.image


def test_media_ref_is_carried_on_the_source_summary():
    """摘要必须能走完 `source_id → 字节`：那是重新打开一张图之后唯一的线索。"""
    usage = SourceUsage(source_id=IMAGE_ID, kind=SourceKind.image, char_count=3,
                        media_ref="a" * 64 + ".png")
    assert usage.model_dump()["media_ref"] == "a" * 64 + ".png"
    # 缺省 None：非图片来源与旧摘要都不带这个键。
    assert SourceUsage(source_id="s", kind=SourceKind.text, char_count=3).media_ref is None
