"""四种导出的配图承载（`app/export/service.py`）。

三种格式的**能力差别是语言层面的**，所以这里逐种钉住各自的落点，而不是"都要能
出图"这句话：

  - markdown：`![alt](url)` 原生支持，渲染器直接出图——唯一"看得到图"的一种；
  - json：`model_dump` 天然带上 `image` 与 `source_usage[].media_ref`；
  - opml：`url` 属性（OPML 2.0）+ `_imageAlt`（自定义，与 `_note` 同一条先例）；
  - puml：**只写注释行**。`@startmindmap` 里没有关系线也没有图片，`<img:...>` 是
    creole 的写法、不保证被解析，而语法错误的代价是整份文件打不开。

另外两条硬要求：
  - **没有图的图，输出逐字节不变**（`ByteIdenticalTest` 钉的是历史输出，这里补一条
    显式的"挂一张图的前后差异只多出那几行"）；
  - **字节不进导出**。导出的永远是引用 + alt：位图留在媒体仓里，`to_json` 一个
    字节都不复制。
"""
from __future__ import annotations

import json

import pytest

from app.contracts.mindmap import FishboneContent, FlowContent, MindMapContent
from app.export.service import to_json, to_markdown, to_opml, to_puml

IMAGE_ID = "s_img"
DIGEST = "b" * 64 + ".png"
URL = f"/api/ingestion/media/{DIGEST}"
ALT = "手绘的报销流程草图"

USAGE = [{"source_id": IMAGE_ID, "kind": "image", "filename": "草稿.png",
          "char_count": 40, "media_ref": DIGEST}]
USAGE_NO_BYTES = [{"source_id": IMAGE_ID, "kind": "image", "filename": "草稿.png",
                   "char_count": 40}]


def _tree(image: dict | None, usage: list[dict] | None = None) -> MindMapContent:
    root: dict = {"id": "r", "label": "根", "children": [
        {"id": "a", "label": "甲", "children": []},
    ]}
    if image is not None:
        root["children"][0]["image"] = image
    return MindMapContent.model_validate({
        "title": "示例", "root": root,
        "source_usage": usage if usage is not None else USAGE,
    })


def _image(ref: str = IMAGE_ID) -> dict:
    return {"ref": ref, "alt": ALT}


# ---------------------------------------------------------------- 没有图：零差异


@pytest.mark.parametrize("render", [to_puml, to_markdown, to_opml, to_json])
def test_no_image_output_has_no_extra_lines(render):
    """没有配图的图，四种输出里都不许出现任何配图痕迹。"""
    plain = render(_tree(None))
    for marker in ("![", "' 图：", "_imageAlt", "media/"):
        assert marker not in plain


# ---------------------------------------------------------------- markdown


def test_markdown_writes_a_real_image_link():
    text = to_markdown(_tree(_image()))
    assert f"  ![手绘的报销流程草图]({URL})" in text


def test_markdown_image_sits_inside_the_item_with_the_same_indent_as_detail():
    """缩进 = 节点行缩进 + 2，与 `_markdown_quote`（detail 引用块）逐字同一套。

    比它少两层（`+ 0`）会让图片掉到列表外面、变成全图共有的一张；比它多两格
    （`+ 4`）会被 Python-Markdown 当成缩进代码块，`![` 变成字面文本。
    """
    lines = to_markdown(_tree(_image())).splitlines()
    item = next(index for index, line in enumerate(lines) if line.strip().startswith("- 甲"))
    image_line = next(line for line in lines[item + 1:] if "![" in line)
    item_indent = len(lines[item]) - len(lines[item].lstrip())
    image_indent = len(image_line) - len(image_line.lstrip())
    assert image_indent == item_indent + 2


def test_markdown_falls_back_to_alt_when_bytes_are_missing():
    """地址取不到时不写 `![]()`（那是一个破图标）：只留下 alt 那句话。"""
    text = to_markdown(_tree(_image(), usage=USAGE_NO_BYTES))
    assert "![" not in text
    assert "_图：手绘的报销流程草图（这张图的字节不在媒体仓里）_" in text


def test_markdown_external_url_is_used_as_is():
    text = to_markdown(_tree(_image("https://example.com/a.png")))
    assert "![手绘的报销流程草图](https://example.com/a.png)" in text


# ---------------------------------------------------------------- puml


def test_puml_puts_the_image_in_a_comment_line_not_an_img_tag():
    """`@startmindmap` 里不写 `<img:...>`：语法错误的代价是整份文件打不开。"""
    text = to_puml(_tree(_image()))
    assert f"' 图：{ALT} → {URL}" in text
    assert "<img:" not in text
    # 文件仍然只有一对起止标记，且注释行不改变结构。
    assert text.startswith("@startmindmap")
    assert text.rstrip().endswith("@endmindmap")


# ---------------------------------------------------------------- opml


def test_opml_carries_url_and_alt_attributes():
    text = to_opml(_tree(_image()))
    assert f'url="{URL}"' in text
    assert f'_imageAlt="{ALT}"' in text
    # XML 必须仍然可解析（这是 opml 唯一的硬要求）。
    import xml.etree.ElementTree as ET

    ET.fromstring(text)


# ---------------------------------------------------------------- json


def test_json_carries_the_reference_and_the_media_digest():
    payload = json.loads(to_json(_tree(_image())))
    child = payload["root"]["children"][0]
    assert child["image"] == {"ref": IMAGE_ID, "alt": ALT}
    assert payload["source_usage"][0]["media_ref"] == DIGEST


def test_json_embeds_no_bytes():
    """导出的 JSON 里没有 base64、没有 data URI——图是引用，不是载荷。"""
    text = to_json(_tree(_image()))
    assert "base64" not in text
    assert "data:image" not in text


# ---------------------------------------------------------------- 三种形状


def test_fishbone_and_flow_also_carry_the_image():
    bone = FishboneContent.model_validate({
        "title": "鱼", "problem": "为什么慢", "source_usage": USAGE,
        "bones": [{"category": "人", "root": {
            "id": "b1", "label": "人", "children": [], "image": _image()}}],
    })
    assert f"![{ALT}]({URL})" in to_markdown(bone)
    assert f"' 图：{ALT}" in to_puml(bone)
    assert f'url="{URL}"' in to_opml(bone)

    flow = FlowContent.model_validate({
        "title": "流程", "source_usage": USAGE,
        "stages": [{"id": "s1", "root": {
            "id": "n1", "label": "提交", "children": [], "image": _image()}}],
    })
    assert f"![{ALT}]({URL})" in to_markdown(flow)
    assert f"' 图：{ALT}" in to_puml(flow)
    assert f'url="{URL}"' in to_opml(flow)
