"""PDF 里**嵌图**的提取：把每一张图变成一份独立的图片材料。

## 它补的是哪一处缺口

在此之前，"一份带图的 PDF"在配图链上是**取不到图**的：

    上传 PDF → vision_pdf.extract_pages（整页渲染成 PNG → 模型 → Markdown）
             → 页面里那张图只剩一个文本占位 `[图: 图注]`
             → Source(kind="document", media_ref=None)

位图在 `extract_pages` 里**确实被读到过**（整页 PNG 是它的超集），但那一份字节是
喂给模型的临时件，`images.clear()` 之后就没了；而 `media.save_image` 只在
`kind is SourceKind.image` 那条分支上被调用（`service._parse_unstamped`），
因为那时"用户上传的东西本身就是一张图"。文档分支里没有任何一处把嵌图取出来。

于是"文档里的图"与"图片材料"是两套互不相通的东西：配图链只认
`SourceKind.image`（`agent.tools._image_materials` 与 `contracts.mindmap
._image_source_ids`），而文档材料永远产生不出 image 来源。

这个模块把那条断链接上：**一份带图 PDF → 一份文档材料 + N 张图片材料**。
下游一行都不用改——配图链本来就会处理"独立图片材料"，这是这条路径成立的
全部理由（见 `docs/MULTIMODAL-MIX.md` §七）。

## 为什么不复用整页渲染件

整页 PNG 里"图 + 版式 + 页眉 + 其余正文"混在一起，把它当图片材料会有三个后果：
`alt` 说不清那张图是什么、`<img>` 在画布上钉的是**一整页纸**、同一页的两张图无法
分别引用。所以这里取的是 PDF 里**原本嵌着的那张位图**（`doc.extract_image(xref)`），
与整页渲染是两条互不替代的通道：

    整页渲染 → 给模型读版式与正文（`vision_pdf`）
    嵌图抽取 → 给配图链一份可被单独引用的位图（本模块）

## 为什么位置信息不用 `[图: …]`

`[图: 图注]` 是**视觉模型写出来的文本**，它不含坐标；而 `Source.text` 是把逐页
Markdown 拼起来的（`"\n\n".join`），连"这一行出自第几页"都在拼接处丢了。所以拿
占位符去回填一张位图，是纯猜测。

**位置的真身在 pymupdf 这边**：`page.get_image_rects(xref)` 直接给出这张图在页面上
的 bbox（实测 arXiv 1706.03762 第 3 页的 Figure 1：1520×2239px，落位 219×322pt，
占版面 14.56%），页码由遍历顺序天然给出。所以"哪张图在哪一页的哪个位置"不需要
模型告诉我们，也就不需要动 `PAGE_PROMPT`。

## 三件它不做的事

1. **不抽矢量图**。PDF 里的流程图/曲线图常常是矢量绘制（没有位图对象），
   `get_images` 里看不到它们。这类图只能靠整页渲染那条通道读内容，
   本模块对它们是透明的——不报错，也不产出材料。
2. **不认整页扫描件**。扫描页在 PDF 里就是"一张占满页面的位图"，按面积判据
   （`MAX_PAGE_SHARE`）排除：它属于"文档正文的载体"，不是"文档里的插图"。
   收进来的后果是每一页都多一份图片材料，`alt` 只能写成"这一页的扫描件"。
3. **不为失败的那张图留下字节**。识别失败的图先不落盘——理由与
   `service._parse_unstamped` 的 image 分支逐字相同：媒体仓没有回收策略，
   一份永远没人引用的字节与"这张图被用过了"在磁盘上长得一模一样。
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from app.contracts.source import Source, SourceKind
from app.ingestion import media, vision_pdf

logger = logging.getLogger(__name__)

#: 一份 PDF 最多产出几张图片材料。
#:
#: 不是性能护栏，是**来源预算**：`contracts.mindmap.MAX_SOURCE_USAGE` 与前端
#: `MAX_SOURCES` 都是 50，而一张图就是一份来源。一份 PDF 吃掉的份额必须留得住
#: "用户传了五份材料"这个常见形态——5 份 × 8 张 + 5 份文档 = 45 < 50。
#: 超出的部分按页序截断（先出现的先留），并记一条 warning：静默截断会让
#: "这份材料里的图没配全"变成一件查不出原因的事。
#:
#: 实测参照：arXiv 1706.03762（15 页，3 张位图插图）、上一轮的带图需求说明
#: （1 页 1 张）。8 对常见的研究报告/讲义足够，对图册类文档不够——那是截断存在的原因。
MAX_IMAGES = 8

#: 单边小于这个像素数的位图不当插图。图标、项目符号、分隔线都在 64 以下；
#: 而真正的插图即使落位很小，原图分辨率通常也在 400px 以上（实测那张占版面
#: 1.68% 的注意力可视化图，原图是 445×884）。
MIN_SIDE_PX = 64

#: 面积下限，同一个判据的补充：512×512 以下的一律不收。单边判据挡不住
#: "64×2000 的一条竖线"，面积判据能。
MIN_PIXELS = 256 * 256

#: 占版面超过这个比例的位图当作**整页扫描件**，不是插图。实测整页渲染的
#: 扫描页会落在 95%~100%；而正文里最大的插图（整版 Figure 1）在 40% 上下。
MAX_PAGE_SHARE = 0.85

#: 并发数。与 `vision_pdf.CONCURRENCY` 分开写而不是 import：两处的瓶颈不同
#: （那边是"每页 5~7 秒"的长调用，这边是"每张图 2~4 秒"），调一个不该带动另一个。
#: 4 路足以把 8 张图的往返藏成 2 轮。
CONCURRENCY = 4

#: `doc.extract_image()` 能直接给出的扩展名，与 `media.MEDIA_SUFFIXES` 同一份值域。
#: 不在其中的（JPEG2000 / TIFF / JBIG2 这三种 PDF 里真实存在的流）**重编码成 PNG**：
#: 媒体仓的 digest 带扩展名（`media.digest_of`），不认识的扩展名会直接返回 None，
#: 于是一张图既存不进去、也引用不到。
_KNOWN_SUFFIXES = set(media.MEDIA_SUFFIXES)


@dataclass(frozen=True)
class _Candidate:
    """一张**已经通过判据、但还没被识别过**的嵌图。"""

    page: int          # 1 起
    ordinal: int       # 该页内第几张（1 起，按 `get_images` 的顺序）
    raw: bytes
    suffix: str


def _page_area(page) -> float:
    """页面面积（pt²）。判"占版面多少"用，除零由调用方兜。"""
    rect = page.rect
    return abs(rect.x1 - rect.x0) * abs(rect.y1 - rect.y0)


def _share_of_page(page, xref: int) -> float:
    """这张图落在版面上的比例（同一张图出现多次时取最大的一块）。

    返回 0 表示"文档引用了这个对象，但没有把它画出来"。pymupdf 对此返回空列表，
    而不是报错——这种对象（被模板继承、或被裁剪掉的图层）没有可看的位置，
    也就没有"它是字号多大的插图"可言，一律不收。
    """
    area = _page_area(page)
    if area <= 0:
        return 0.0
    rects = page.get_image_rects(xref)
    if not rects:
        return 0.0
    return max(abs(r) for r in rects) / area


def _bytes_of(doc, xref: int) -> tuple[bytes, str] | None:
    """xref → `(字节, 扩展名)`；取不到返回 `None`。

    优先要**原件**（`extract_image` 直接给出 PDF 里存着的那条流）：它是无损的原始
    字节，体积也最小。只有当中那条流的格式媒体仓不认（JPEG2000 / TIFF / JBIG2）时，
    才退到 `Pixmap(doc, xref)` 重编码成 PNG——那一步会按 PDF 的颜色空间解出真正的
    像素（实测 ICCBased / DeviceRGB 都还原正确），代价是体积变大。
    """
    try:
        info = doc.extract_image(xref)
    except Exception as exc:  # noqa: BLE001 - 单张图坏了不该拖垮整份文档
        logger.warning("内嵌图 xref=%s 读不出来：%s", xref, type(exc).__name__)
        return None
    payload = info.get("image") or b""
    suffix = media.normalize_suffix("." + str(info.get("ext") or ""))
    if payload and suffix is not None:
        return payload, suffix
    try:
        import pymupdf

        pix = pymupdf.Pixmap(doc, xref)
        # 带 alpha 的图（`Pixmap.n` 为 4）转成 PNG 会保留透明通道：视觉模型对
        # 透明底上的深色线条经常判成"看不清"，而白底等价且更好读。
        if pix.alpha:
            pix = pymupdf.Pixmap(pix, 0) if pix.n == 4 else pix
        payload = pix.tobytes("png")
    except Exception as exc:  # noqa: BLE001 - 重编码失败只损失这一张
        logger.warning("内嵌图 xref=%s 重编码失败：%s", xref, type(exc).__name__)
        return None
    return (payload, ".png") if payload else None


def _candidates(doc, limit: int) -> list[_Candidate]:
    """按页序扫出所有够格的嵌图，**按内容去重**，最多 `MAX_IMAGES` 张。

    去重发生在这一步（而不是在落盘之后）：同一张图在文档里出现两次是常态
    （每页的页眉 logo、跨页重复的示意图），而两次识别是两份钱、两条提示词清单项。
    键用 `media.digest_of` 而不是 xref：同一张图被嵌两次时 PDF 里是两个 xref、
    一份字节，digest 才是"是不是同一张图"的那个判据。
    """
    found: list[_Candidate] = []
    seen: set[str] = set()
    for index in range(limit):
        try:
            page = doc[index]
            infos = page.get_images(full=True)
        except Exception as exc:  # noqa: BLE001 - 单页坏了继续看下一页
            logger.warning("第 %d 页的内嵌图列表读不出来：%s", index + 1, type(exc).__name__)
            continue
        ordinal = 0
        for info in infos:
            if not info:
                continue
            xref = info[0]
            # 1 位图是蒙版/线条画，不是插图：它没有灰度层次，认出来也只有字形轮廓。
            if len(info) > 4 and info[4] == 1:
                continue
            width = info[2] if len(info) > 2 else 0
            height = info[3] if len(info) > 3 else 0
            if min(width, height) < MIN_SIDE_PX or width * height < MIN_PIXELS:
                continue
            if _share_of_page(page, xref) > MAX_PAGE_SHARE:
                continue
            got = _bytes_of(doc, xref)
            if got is None:
                continue
            payload, suffix = got
            digest = media.digest_of(payload, suffix)
            if digest is None or digest in seen:
                continue
            seen.add(digest)
            ordinal += 1
            found.append(_Candidate(page=index + 1, ordinal=ordinal,
                                    raw=payload, suffix=suffix))
            if len(found) >= MAX_IMAGES:
                logger.info("PDF 内嵌图已达上限 %d 张，后面的不再提取", MAX_IMAGES)
                return found
    return found


def _label(stem: str, candidate: _Candidate) -> str:
    """这份图片材料的"文件名"。它同时是**提示词清单里那句括号说明**。

    `agent.tools._image_rules` 把 `filename` 原样拼进清单（`- <id>（<名字>）：<描述>`），
    所以这里写"出自哪份文档的第几页第几张"而不是一个 uuid 样的名字：模型据它判断
    "这张图属于文档的哪一部分"，与描述一起构成配图的全部依据。
    """
    return f"{stem}·第{candidate.page}页图{candidate.ordinal}"


def _describe(candidate: _Candidate) -> str:
    """一张嵌图 → 文字描述；失败返回空串（这张图就不成为材料）。"""
    try:
        return vision_pdf.describe_image(candidate.raw)
    except vision_pdf.VisionUnavailable as exc:
        logger.warning("第 %d 页第 %d 张内嵌图识别失败：%s",
                       candidate.page, candidate.ordinal, exc)
        return ""
    except Exception as exc:  # noqa: BLE001 - 一张图失败不该拖垮整份文档
        logger.warning("第 %d 页第 %d 张内嵌图识别异常：%s",
                       candidate.page, candidate.ordinal, type(exc).__name__)
        return ""


def extract(raw: bytes, limit: int, stem: str) -> list[Source]:
    """把一份 PDF 里够格的内嵌图变成图片材料，按页序返回。

    `limit` 是**已经处理过的页数**（`vision_pdf.extract_pages` 的第 3 个返回值），
    不是总页数：被上下文预算截掉的页，正文里没有它们的内容，为它们产出图片材料
    等于给模型一批"正文里没提到、却要求挂到节点上"的图——那正是错配的来源。

    返回空列表是正常结果：纯文字 PDF、扫描件、只有矢量图的 PDF 都走这条路。

    **识别失败的图不返回、也不落盘**（见模块 docstring 第 3 条）。落盘排在识别之后
    这一条与 `service._parse_unstamped` 的 image 分支同源：媒体仓里不该有
    永远没人引用的字节。
    """
    if limit <= 0 or not raw:
        return []

    import pymupdf

    try:
        doc = pymupdf.open(stream=raw, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 - 打不开就当作没有嵌图
        logger.warning("内嵌图提取打不开这份 PDF：%s", type(exc).__name__)
        return []
    try:
        # `limit` 是调用方按上下文预算算出来的处理边界，理论上不会超过页数，但
        # 调用方也可以自己传（探针、将来的切片路径）。不夹这一下，`doc[index]`
        # 会在越界页上抛 IndexError，而它会被下面那条"单页坏了继续看下一页"的
        # 兜底吞成每页一条 warning——日志里全是噪音，真正坏掉的那一页反而看不见。
        limit = min(limit, doc.page_count)
        candidates = _candidates(doc, limit)
    finally:
        doc.close()
    if not candidates:
        return []

    # 并发识别、按索引回填：与 `vision_pdf.extract_pages` 同一条规矩——结果必须按
    # 页序就位，按完成顺序追加会让"第 1 页的图"挂上"第 5 页的描述"，
    # 而这种错位在画布上表现为"图配错了"，没有任何一处会报错。
    texts: list[str] = [""] * len(candidates)
    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        for index, text in enumerate(pool.map(_describe, candidates)):
            texts[index] = text

    sources: list[Source] = []
    for candidate, text in zip(candidates, texts):
        if not text.strip():
            continue
        digest = media.save_image(candidate.raw, candidate.suffix)
        sources.append(Source(
            kind=SourceKind.image,
            filename=_label(stem, candidate),
            text=text,
            # `span` 留空：`SourceSpan.page` 在文档材料上的语义是"整份共几页"
            #（见 `service._parse_pdf_source`），而一份图片材料没有"共几页"。
            # 出处由 `filename` 表达，那是给人看的那一份。
            span=None,
            media_ref=digest,
            status="parsed"))
    return sources
