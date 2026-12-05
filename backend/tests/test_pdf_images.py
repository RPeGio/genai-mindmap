"""PDF 嵌图 → 独立图片材料（`app/ingestion/pdf_images.py`）。

这一层补的缺口是"文档里的图永远进不了配图链"，所以用例要钉住的是**边界**而不是
"能不能抽出图"：

  1. **一张带真插图的 PDF → 一张图片材料**，形状对得上（`kind=image`、有正文、
     `media_ref` 指向媒体仓里的字节、`filename` 说得清它出自哪一页）。
  2. **纯文字 PDF → 零张**。这是接通之后最容易坏的形态：把所有 PDF 都当带图的。
  3. **装饰不成材料**。页眉 logo、项目符号小图标、整页扫描件都不是"文档里的插图"，
     判据分别是面积、单边像素、占版面比例（三条各自有实测依据，见模块常量）。
  4. **同一张图只成一份材料**。每页都有的 logo 会让同一份字节变成 N 份来源，
     而 `source_usage` 里那一 N 份长得一模一样。
  5. **识别失败的那张不落盘**。媒体仓没有回收策略，没人引用的字节与"被用过了"
     在磁盘上长得一模一样。
  6. **视觉不可用（退回文本层）时不产出任何材料**——那时连一张描述都拿不到。
  7. **上限真的在截断**，而且截的是页序靠后的那些。

用例不联网：`describe_image` 一律被 patch 掉，媒体仓落在 `tmp_path`。

**2026-12-05 起多一条边界**：`parse_with_attachments` 这条**解析链**不再调用
`pdf_images.extract`（理由见 `service.py` 调用点的注释）。上面 1–7 条钉的是
`pdf_images` 模块本身的能力，它还在、还能用、还是"要恢复就还原那两行"的落点；
"解析链产出空列表"由 `test_parse_with_attachments_no_longer_emits_images` 单独钉住。
"""
from __future__ import annotations

from unittest.mock import patch

import pymupdf
import pytest

from app.contracts.source import SourceKind
from app.ingestion import media, pdf_images
from app.ingestion.service import NotSupportedSource, parse_with_attachments

#: 一张"真插图"的尺寸：面积 300×300 = 90000 像素，单边 300——两个下限都过。
FIGURE_SIDE = 300
#: 一个"页眉 logo"的尺寸：单边 100 过得了 `MIN_SIDE_PX`，但面积 10000 过不了
#: `MIN_PIXELS`。这样这条用例验的是**面积那条判据**，而不是单边那条。
LOGO_SIDE = 100


@pytest.fixture(autouse=True)
def _isolated_media(tmp_path, monkeypatch):
    """每个用例一个空媒体仓，别写进开发机的 `backend/data/media`。"""
    monkeypatch.setenv(media.MEDIA_DIR_ENV, str(tmp_path / "media"))
    yield


def _pixmap(side: int, gray: int = 180) -> pymupdf.Pixmap:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, side, side), False)
    pix.clear_with(gray)
    return pix


def _pdf(build) -> bytes:
    """按 `build(doc, page)` 的回调造一份 PDF，回它的字节。"""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    build(doc, page)
    raw = doc.tobytes()
    doc.close()
    return raw


def text_only_pdf() -> bytes:
    """纯文字 PDF：有文本层、一个位图都没有。"""
    def build(doc, page):
        page.insert_textbox(pymupdf.Rect(48, 60, 547, 300),
                            "报销流程说明\n提交、审批、打款三步。",
                            fontsize=11, fontname="china-s")
    return _pdf(build)


def figure_pdf(count: int = 1) -> bytes:
    """`count` 张互不相同的真插图，各占一页的一块版面。"""
    def build(doc, page):
        for index in range(count):
            top = 80 + index * 200
            page.insert_image(pymupdf.Rect(48, top, 448, top + 160),
                              pixmap=_pixmap(FIGURE_SIDE, 120 + index * 30))
    return _pdf(build)


def _fake_describe(raw: bytes) -> str:
    """假的多模态识别：返回一段固定描述（用例只关心"有没有正文"）。"""
    return "一张流程图：提交、审批、打款三步依次相连。"


# ---------------------------------------------------------------- 正常路径


def test_a_figure_becomes_one_image_material():
    raw = figure_pdf(1)
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe):
        materials = pdf_images.extract(raw, 1, "报销流程说明")

    assert len(materials) == 1
    material = materials[0]
    assert material.kind.value == "image"
    assert material.text == _fake_describe(b"")
    assert material.status == "parsed"
    # 字节真的进了媒体仓，而且能取回来——`Node.image.ref` 最终要落到这份字节上。
    assert material.media_ref is not None
    found = media.read_image(material.media_ref)
    assert found is not None
    # `filename` 是提示词清单里那句括号说明，必须说得清"出自哪一页第几张"。
    assert "报销流程说明" in material.filename
    assert "第1页" in material.filename


def test_several_figures_keep_page_order():
    raw = figure_pdf(3)
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe):
        materials = pdf_images.extract(raw, 1, "文档")
    assert len(materials) == 3
    assert [m.filename.split("图")[-1] for m in materials] == ["1", "2", "3"]
    # 三张图是不同字节，不该合成一个 digest
    assert len({m.media_ref for m in materials}) == 3


# ---------------------------------------------------------------- 负例


def test_a_text_only_pdf_yields_nothing():
    """**负例**：纯文字 PDF 一张都不能产出，否则接通之后每个 PDF 都会被当成带图的。"""
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe) as describe:
        materials = pdf_images.extract(text_only_pdf(), 1, "考勤制度")
    assert materials == []
    # 一张候选都没有，所以连识别都不该发生（省一次网络往返）
    describe.assert_not_called()
    assert list(media.media_dir().iterdir()) == []


# ---------------------------------------------------------------- 装饰不是插图


def test_a_small_logo_is_not_a_figure():
    """页眉 logo（100×100）过得了单边判据，但过不了面积判据。"""
    def build(doc, page):
        page.insert_image(pymupdf.Rect(430, 24, 550, 69), pixmap=_pixmap(LOGO_SIDE))
        page.insert_textbox(pymupdf.Rect(48, 200, 500, 300), "正文", fontsize=11)
    raw = _pdf(build)
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe) as describe:
        materials = pdf_images.extract(raw, 1, "带 logo 的报告")
    assert materials == []
    describe.assert_not_called()


def test_a_full_page_scan_is_not_a_figure():
    """整页扫描件占满版面：它是"正文的载体"，不是"文档里的插图"。"""
    def build(doc, page):
        page.insert_image(page.rect, pixmap=_pixmap(600))
    raw = _pdf(build)
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe):
        materials = pdf_images.extract(raw, 1, "扫描件")
    assert materials == []


def test_a_decorated_document_keeps_only_the_real_figure():
    """一份同时有 logo、小图标、整页扫描和一张真插图的文档：只认那张真插图。"""
    def build(doc, page):
        page.insert_image(pymupdf.Rect(430, 24, 550, 69), pixmap=_pixmap(LOGO_SIDE))
        page.insert_image(pymupdf.Rect(48, 120, 88, 160), pixmap=_pixmap(40))
        page.insert_image(pymupdf.Rect(48, 200, 448, 360), pixmap=_pixmap(FIGURE_SIDE))
    raw = _pdf(build)
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe):
        materials = pdf_images.extract(raw, 1, "混合文档")
    assert len(materials) == 1
    assert "第1页" in materials[0].filename


# ---------------------------------------------------------------- 去重与上限


def test_the_same_bitmap_inside_two_pages_becomes_one_material():
    """每页都有的同一张图：两处引用、一份字节，只该成一份材料。

    判据是 `media.digest_of`（内容），不是 xref：同一张图被嵌两次时 PDF 里是
    两个 xref、一份字节。
    """
    doc = pymupdf.open()
    pix = _pixmap(FIGURE_SIDE)
    for _ in range(2):
        page = doc.new_page(width=595, height=842)
        page.insert_image(pymupdf.Rect(48, 80, 448, 240), pixmap=pix)
    raw = doc.tobytes()
    doc.close()
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe) as describe:
        materials = pdf_images.extract(raw, 2, "重复图")
    assert len(materials) == 1
    assert describe.call_count == 1, "同一张图识别两次是两倍的钱"


def test_the_cap_really_truncates():
    raw = figure_pdf(pdf_images.MAX_IMAGES + 3)
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe):
        materials = pdf_images.extract(raw, 1, "图册")
    assert len(materials) == pdf_images.MAX_IMAGES


def test_only_processed_pages_are_scanned():
    """`limit` 是处理边界，不是总页数：截掉的页不产出材料。

    `figure_pdf(3)` 把三张图放在**同一页**上，所以这里另造一份"一页一张图"的文档。
    """
    doc = pymupdf.open()
    for index in range(3):
        page = doc.new_page(width=595, height=842)
        page.insert_image(pymupdf.Rect(48, 80, 448, 240), pixmap=_pixmap(FIGURE_SIDE, 100 + index * 40))
    raw = doc.tobytes()
    doc.close()
    with patch("app.ingestion.pdf_images.vision_pdf.describe_image",
               side_effect=_fake_describe):
        materials = pdf_images.extract(raw, 2, "只处理前两页")
    assert len(materials) == 2


# ---------------------------------------------------------------- 失败与不落盘


def test_a_failed_description_leaves_no_bytes_behind():
    """识别失败的那张既不成为材料，也不在媒体仓里留下字节。"""
    raw = figure_pdf(1)

    def broken(_raw: bytes) -> str:
        raise pdf_images.vision_pdf.VisionUnavailable("识别失败")

    with patch("app.ingestion.pdf_images.vision_pdf.describe_image", side_effect=broken):
        materials = pdf_images.extract(raw, 1, "文档")
    assert materials == []
    assert list(media.media_dir().iterdir()) == []


def test_one_broken_image_does_not_lose_the_others():
    raw = figure_pdf(3)
    calls: list[bytes] = []

    def flaky(payload: bytes) -> str:
        calls.append(payload)
        if len(calls) == 2:
            raise pdf_images.vision_pdf.VisionUnavailable("这一张失败了")
        return _fake_describe(payload)

    with patch("app.ingestion.pdf_images.vision_pdf.describe_image", side_effect=flaky):
        materials = pdf_images.extract(raw, 1, "文档")
    assert len(materials) == 2
    assert list(media.media_dir().iterdir()) != []


def test_an_unreadable_pdf_is_not_an_exception():
    """打不开就当没有嵌图：嵌图是加分项，不能让它把整份文档解析打断。"""
    assert pdf_images.extract(b"%PDF-not-really", 1, "坏文件") == []


# ---------------------------------------------------------------- 接进解析链


def test_parse_with_attachments_no_longer_emits_images():
    """解析链**不再**产出图片材料（2026-12-05 改，旧期望钉的是被停用的那条路）。

    这里原来断言「2 张嵌图 → 2 份 `kind=image` 材料 + 三份各自盖指纹」。那条链现在在
    调用点停用了，旧期望钉的正是被改掉的行为，所以这里改成断言**空列表**，而不是把
    断言放宽成"有几个都行"。

    停用的理由（三条都在 `service.py` 那个调用点的注释里）：抹图会抢"只给材料时的
    主题"（线上实测 goal 变成「用材料标题「1706.03762v1·第4页图1」当主题」）、每张图
    要单独跑一次视觉识别（401 时正文为空却被界面挂着）、以及用户明确要求「材料的图片
    不用单独提取出来，混进文档里面」。
    """
    raw = figure_pdf(2)
    with patch("app.ingestion.vision_pdf.extract_pages") as extract, \
            patch("app.ingestion.pdf_images.vision_pdf.describe_image",
                  side_effect=_fake_describe):
        extract.return_value = (["# 第一章\n\n正文"], 1, 1, [])
        source, attachments = parse_with_attachments(
            SourceKind.document, "带图说明.pdf", raw)

    assert source.kind.value == "document"
    # 主材料照旧：正文、指纹、状态都不受影响
    assert source.content_hash
    assert source.status == "parsed"
    # 附带材料恒为空；媒体仓也不该因为"反正要抽"而多出字节
    assert attachments == []
    assert list(media.media_dir().iterdir()) == []


def test_the_fallback_path_has_no_attachments():
    """视觉不可用 → 退回文本层 → **没有任何图片材料**，媒体仓也是空的。"""
    from app.ingestion.vision_pdf import VisionUnavailable

    raw = figure_pdf(1)
    with patch("app.ingestion.vision_pdf.extract_pages") as extract:
        extract.side_effect = VisionUnavailable("没有配置模型")
        with pytest.raises(NotSupportedSource):
            # 这份 PDF 没有文本层（只有位图），兜底也拿不到正文 → 明确报错
            parse_with_attachments(SourceKind.document, "扫描件.pdf", raw)
    assert list(media.media_dir().iterdir()) == []
