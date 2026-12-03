"""生成 17 页项目汇报 PPT：基于生成式 AI 的思维导图系统。

页序与版式照 `6.26 15点.pptx`（英语口语练习 TalkTic，17 张 / 16:9）：
一个编号标题 + 分点（小标题 + 说明）+ 底部一句总结，表格页与选型页同构。

与 `make-report-ppt.py`（10 张精简版，深绿底）的分工：
那份不动，留着；这一份是"照参照物规格"的 17 页版，浅底 + 项目绿。

配色判断（写在 docs/PREVIEW-NOTES 与每页备注里，不占版面）：
  参照物是浅底（白 + 浅紫卡片 + 紫强调）；本项目已有深绿底版本。这里取浅底、
  强调色换成 logo 的深绿 #0B3A16 + 亮黄绿 #6BAE2E —— 理由是 17 页的信息密度
  （两个表格、四页选型、7 行表）在投影仪亮环境下用深底 + 12pt 灰字会糊，
  而 logo 是亮绿+白，压在深绿上才不丢字形；浅底给 logo 加一块深绿底托即可。

数字出处一律写进每页备注栏。凡是"我们没量过"的地方，正文写明没量过，不填估值。

用法：
    python docs/make-report-ppt-full.py                 # → docs/汇报-思维导图-17页.pptx
    python docs/make-report-ppt-full.py --out x.pptx
"""

from __future__ import annotations

import argparse
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_OUT = HERE / '汇报-思维导图-17页.pptx'
LOGO = HERE / 'report-logo.png'
SHOT_CONTEXT = HERE / 'images' / '08-context-highlight.png'

# ── 配色：浅底照参照物，强调色照 logo ────────────────────────────────
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
PAPER = RGBColor(0xF7, 0xF8, 0xF5)      # 页底色（比纯白柔一点）
INK = RGBColor(0x1A, 0x1A, 0x1A)        # 标题
INK2 = RGBColor(0x3F, 0x3F, 0x3F)       # 正文
INK3 = RGBColor(0x5F, 0x63, 0x68)       # 次要
INK4 = RGBColor(0x8A, 0x90, 0x95)       # 极次要
GREEN_D = RGBColor(0x0B, 0x3A, 0x16)    # 深绿：表头 / 总结条底 / 强调
GREEN = RGBColor(0x6B, 0xAE, 0x2E)      # 亮黄绿：数字 / 竖条（取自 logo）
GREEN_L = RGBColor(0xE8, 0xF2, 0xDF)    # 浅绿：总结条底 / 自己那张卡
GREEN_M = RGBColor(0xC9, 0xDF, 0xB4)    # 中绿：分隔线
BD = RGBColor(0xD8, 0xE3, 0xCE)         # 卡片边框
BD_GREY = RGBColor(0xE0, 0xE2, 0xDD)
GREY_BG = RGBColor(0xF4, 0xF5, 0xF2)
WARN = RGBColor(0xA8, 0x5A, 0x0B)       # 「没量过 / 待核实」用的琥珀

FONT = 'Microsoft YaHei'

W, H = 13.333, 7.5
ML = 0.83                                # 左边距（照参照物）
CW = 11.67                               # 内容宽


# ── 基础件 ────────────────────────────────────────────────────────
def _slide(prs):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    fill = s.background.fill
    fill.solid()
    fill.fore_color.rgb = PAPER
    return s


def _box(s, left, top, width, height, anchor=MSO_ANCHOR.TOP):
    tb = s.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    return tf


def _p(tf, segs, size=12.5, color=INK3, bold=False, first=False,
       space_before=0, space_after=0, line=1.18, align=None):
    """segs: str 或 [(text, {size/color/bold}) ...]。"""
    para = tf.paragraphs[0] if first else tf.add_paragraph()
    if space_before:
        para.space_before = Pt(space_before)
    if space_after:
        para.space_after = Pt(space_after)
    if align is not None:
        para.alignment = align
    para.line_spacing = line
    if isinstance(segs, str):
        segs = [(segs, {})]
    for text, opt in segs:
        run = para.add_run()
        run.text = text
        f = run.font
        f.name = FONT
        f.size = Pt(opt.get('size', size))
        f.bold = opt.get('bold', bold)
        f.color.rgb = opt.get('color', color)
    return para


def _shape(s, left, top, width, height, fill, line=None, radius=None,
           shape=MSO_SHAPE.ROUNDED_RECTANGLE):
    sp = s.shapes.add_shape(shape, Inches(left), Inches(top),
                            Inches(width), Inches(height))
    if fill is None:
        sp.fill.background()
    else:
        sp.fill.solid()
        sp.fill.fore_color.rgb = fill
    if line is None:
        sp.line.fill.background()
    else:
        sp.line.color.rgb = line
        sp.line.width = Pt(1)
    sp.shadow.inherit = False
    if radius is not None and shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        try:
            sp.adjustments[0] = radius
        except (IndexError, ValueError):
            pass
    if sp.has_text_frame:
        sp.text_frame.word_wrap = True
        sp.text_frame.margin_left = 0
        sp.text_frame.margin_right = 0
        sp.text_frame.margin_top = 0
        sp.text_frame.margin_bottom = 0
    return sp


def _card(s, left, top, width, height, fill=WHITE, line=BD, radius=0.055):
    return _shape(s, left, top, width, height, fill, line, radius)


def _pill(s, left, top, width, height, text, fill=GREEN, size=11.5,
          color=WHITE, bold=True):
    sp = _shape(s, left, top, width, height, fill, None, 0.5)
    tf = sp.text_frame
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = 0
    tf.margin_right = 0
    _p(tf, text, size=size, color=color, bold=bold, first=True,
       align=PP_ALIGN.CENTER, line=1.0)
    return sp


def head(s, title, tag=''):
    """编号标题（照参照物：L0.83 T0.56，28–30pt）+ 右上角小标签。"""
    tf = _box(s, ML, 0.56, CW, 0.66, MSO_ANCHOR.MIDDLE)
    _p(tf, title, size=28, color=INK, bold=True, first=True, line=1.05)
    if tag:
        tf2 = _box(s, ML + CW - 3.6, 0.66, 3.6, 0.34, MSO_ANCHOR.MIDDLE)
        _p(tf2, tag, size=10.5, color=INK4, bold=False, first=True,
           align=PP_ALIGN.RIGHT, line=1.0)


def foot(s, text, top=6.28, height=0.82, size=12, accent=GREEN_D):
    """底部总结条：浅绿底 + 深绿竖条 + 深绿字（照参照物第 2 页的总结条位）。"""
    _card(s, ML, top, CW, height, fill=GREEN_L, line=BD, radius=0.02)
    _shape(s, ML, top, 0.075, height, accent, None, 0.0,
           shape=MSO_SHAPE.RECTANGLE)
    tf = _box(s, ML + 0.28, top + 0.1, CW - 0.5, height - 0.2,
              MSO_ANCHOR.MIDDLE)
    _p(tf, text, size=size, color=GREEN_D, bold=True, first=True, line=1.14)


def note(s, text):
    s.notes_slide.notes_text_frame.text = text.strip()


def hline(s, left, top, width, color=GREEN_M):
    ln = s.shapes.add_connector(1, Inches(left), Inches(top),
                                Inches(left + width), Inches(top))
    ln.line.color.rgb = color
    ln.line.width = Pt(0.9)


def icon(s, left, top, size, kind, text=None):
    """小图标块：参照物第 6/14 页是 0.33×0.33 的 PICTURE，这里用形状替。"""
    fill = RGBColor(0xFD, 0xF3, 0xE3) if kind == 'warn' else GREEN_L
    sp = _shape(s, left, top, size, size, fill, None, 0.28,
                shape=MSO_SHAPE.ROUNDED_RECTANGLE)
    tf = sp.text_frame
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    glyph = text or {'check': '✓', 'dot': '●', 'num': '#', 'warn': '!',
                     'flow': '⇄', 'db': '▤', 'eye': '◉'}.get(kind, '●')
    _p(tf, glyph, size=size * 30, color=GREEN_D if kind != 'warn' else WARN,
       bold=True, first=True, align=PP_ALIGN.CENTER, line=1.0)
    return sp


def table(s, left, top, width, rows, col_ratios, row_h=0.34,
          head_h=0.38, size=10.5, head_size=10.5, aligns=None):
    """rows: [[c1, c2, ...], ...]，第一行是表头。"""
    nrow, ncol = len(rows), len(rows[0])
    total = head_h + row_h * (nrow - 1)
    gf = s.shapes.add_table(nrow, ncol, Inches(left), Inches(top),
                            Inches(width), Inches(total))
    tbl = gf.table
    tbl.first_row = True
    tbl.horz_banding = False
    for j, ratio in enumerate(col_ratios):
        tbl.columns[j].width = Inches(width * ratio)
    tbl.rows[0].height = Inches(head_h)
    for i in range(1, nrow):
        tbl.rows[i].height = Inches(row_h)
    for i, row in enumerate(rows):
        for j, text in enumerate(row):
            cell = tbl.cell(i, j)
            cell.margin_left = Inches(0.08)
            cell.margin_right = Inches(0.06)
            cell.margin_top = Inches(0.03)
            cell.margin_bottom = Inches(0.03)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = GREEN_D if i == 0 else (
                WHITE if i % 2 else GREY_BG)
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.line_spacing = 1.06
            if aligns and aligns[j] == 'c':
                p.alignment = PP_ALIGN.CENTER
            run = p.add_run()
            run.text = text
            f = run.font
            f.name = FONT
            f.size = Pt(head_size if i == 0 else size)
            f.bold = (i == 0)
            f.color.rgb = WHITE if i == 0 else INK2
    return gf


# ── 1 封面 ────────────────────────────────────────────────────────
def p01_cover(prs):
    s = _slide(prs)
    # logo 底托：浅底上给 logo 一块深绿，保住白色字形
    _shape(s, 1.02, 1.22, 2.30, 2.30, GREEN_D, None, 0.20)
    if LOGO.exists():
        s.shapes.add_picture(str(LOGO), Inches(1.30), Inches(1.50),
                             height=Inches(1.74))

    tf = _box(s, 3.70, 1.55, 8.4, 0.9)
    _p(tf, '大学生创新创业训练计划 · 校级', size=14, color=GREEN, bold=True,
       first=True)
    tf = _box(s, 3.70, 2.10, 8.6, 1.0)
    _p(tf, '基于生成式 AI 的思维导图系统', size=36, color=INK, bold=True,
       first=True, line=1.1)
    _shape(s, 3.72, 3.16, 1.55, 0.045, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
    tf = _box(s, 3.70, 3.40, 8.4, 0.55)
    _p(tf, '粘一份材料进去，出来一棵能改、也能查证的树', size=20,
       color=GREEN_D, bold=True, first=True)

    tf = _box(s, 1.05, 4.10, 11.2, 1.0)
    _p(tf, [('输入文字 / 文档 / 图片 / 录音 → 一张逻辑清晰、结构完整、可继续编辑的思维导图。',
             {'color': INK3, 'size': 15})], first=True, line=1.3)
    _p(tf, [('每个节点都挂着它出自材料哪一段 —— 点角标跳回原文并高亮。',
             {'color': INK3, 'size': 15})], line=1.3)

    tf = _box(s, 1.05, 6.42, 11.2, 0.4)
    _p(tf, '在线跑着  genai-mindmap.rpegio.top  ·  打开即用，不用本地部署',
       size=12.5, color=GREEN_D, first=True, bold=True)

    note(s, '封面。'
            '一句话定位取自 README 首段：「粘一份材料进去，出来一棵能改、也能查证的树。」'
            '\n在线实例：genai-mindmap.rpegio.top（README 首屏）。'
            '\nlogo：docs/report-logo.png（已抠底，512×512），压在深绿底托上 —— '
            '因为它是亮绿 + 白，浅底直接放会丢白色字形。'
            '\n★ 引用 vs 判断：本页全部为项目自述，不含外部数据。')


# ── 2 市场背景 ────────────────────────────────────────────────────
def p02_market(prs):
    s = _slide(prs)
    head(s, '01 市场背景 — 为什么要做？', 'market')

    cols = [
        ('生成式 AI 已经进办公室',
         [],
         [('截至 2024 年 12 月，中国', {}),
          ('3.31 亿人', {'color': GREEN_D, 'bold': True, 'size': 15}),
          ('（23.5%）听说过生成式 AI，', {}),
          ('2.49 亿人', {'color': GREEN_D, 'bold': True, 'size': 15}),
          ('（17.7%）使用过。', {})],
         [('用过的人里 ', {}),
          ('45.5%', {'color': GREEN_D, 'bold': True, 'size': 15}),
          ('拿它当办公助手、', {}),
          ('77.6%', {'color': GREEN_D, 'bold': True, 'size': 15}),
          ('用来回答问题。', {})],
         '来源：CNNIC 第 55 次《互联网络发展状况统计报告》2025-01-17'),
        ('导图市场在稳定增长',
         [],
         [('全球思维导图工具市场 2024 年 ', {}),
          ('14.8 亿美元', {'color': GREEN_D, 'bold': True, 'size': 15}),
          ('，2033 年 ', {}),
          ('24 亿美元', {'color': GREEN_D, 'bold': True, 'size': 15}),
          ('，年复合增长率 ', {}),
          ('5.5%', {'color': GREEN_D, 'bold': True, 'size': 15}),
          ('。', {})],
         [('这是【全球】口径。中国有多少人在用思维导图 —— ', {'color': WARN}),
          ('我们查不到，不写。', {'color': WARN, 'bold': True})],
         '来源：SkyQuest / GII Research（giiresearch.com/report/sky2131029）'),
        ('用户的核心矛盾',
         [],
         [('需求是硬的：把手里的材料变成清晰结构。', {})],
         [('阻碍是：AI 生成的东西', {}),
          ('说不清凭什么', {'color': GREEN_D, 'bold': True}),
          ('，改一个词要', {}),
          ('重新生成一遍', {'color': GREEN_D, 'bold': True}),
          ('。', {})],
         '★ 本栏是本团队的判断，不是市场报告里的结论'),
    ]

    x = ML
    for idx, (title, _, seg_a, seg_b, src) in enumerate(cols, 1):
        _card(s, x, 1.52, 3.75, 4.06)
        icon(s, x + 0.24, 1.74, 0.34, 'dot', text=str(idx))
        tf = _box(s, x + 0.70, 1.72, 2.80, 0.40)
        _p(tf, title, size=15.5, color=INK, bold=True, first=True, line=1.08)
        hline(s, x + 0.24, 2.30, 3.27)
        tf = _box(s, x + 0.24, 2.44, 3.27, 2.20)
        _p(tf, seg_a, size=12, color=INK3, first=True, line=1.26)
        _p(tf, seg_b, size=12, color=INK3, space_before=9, line=1.26)
        tf = _box(s, x + 0.24, 4.80, 3.27, 0.62)
        _p(tf, src, size=9, color=INK4, first=True, line=1.16)
        x += 3.96

    foot(s, '总结：需求侧已经在用生成式 AI 办公，供给侧还停在"给你一张图"——'
            '中间差的是「可核验 + 可改」。', size=12.5)
    note(s, '★ 数字出处（两个数，两个来源，都在正文里点名）：'
            '\n1) CNNIC 第 55 次《中国互联网络发展状况统计报告》，2025-01-17 发布，'
            '数据截至 2024-12：生成式 AI 听说过 3.31 亿 / 23.5%，使用过 2.49 亿 / 17.7%，'
            '使用过的场景里办公助手 45.5%、回答问题 77.6%。'
            '转载链接：https://m.bjnews.com.cn/detail/1737096619129167.html'
            '\n2) SkyQuest《Mind Mapping Tools Market》，经 GII Research 转载：'
            '2024 年 1.48 亿美元… 更正：1.48 Billion = 14.8 亿美元，'
            '2025 年 1.56 亿、2033 年 2.4 亿→24 亿美元，CAGR 5.5%。'
            'https://www.giiresearch.com/report/sky2131029-mind-mapping-tools-market-size-share-growth.html'
            '\n★ 中国市场"多少人用思维导图"没有任何可引来源，本页明确写"查不到，不写"——'
            '不拿全球数冒充中国数。'
            '\n★ 引用 vs 判断：前两栏是引用（已在卡内点名来源）；第三栏是本项目判断，'
            '卡内已标"★ 本栏是本团队的判断"。')


# ── 3 用户痛点 ────────────────────────────────────────────────────
def p03_pain(prs):
    s = _slide(prs)
    head(s, '02 用户痛点 — 做一张思维导图的三大障碍', 'pain')

    blocks = [
        ('01. 手工画：慢，而且会漏',
         '手绘/拖框的代价不是"费时间"，是"结构跟着手走"——同一份材料两个人画，'
         '层级不一样，谁也说不清哪个对。这一条是公开共识，我们没有对它做过量化。',
         '没量过', WARN),
        ('02. 通用 AI：说不清出处',
         '节点要说"这句从原文哪来"，得自己回原文里找。我们量过这件事有多难：'
         '同一份 14,120 字材料、纯 BM25 下材料覆盖率 30.5%；一张 64 节点的图出 20 条诊断，'
         '绝大多数是"节点没有可核验的原文引用"。',
         '30.5%', GREEN_D),
        ('03. 改不动：改一处要重生成',
         '生成一棵完整树实测 31–41 秒（P50 31.3 / P95 41.4），极端组合到 139.5 秒；'
         '耗时近似"节点数 × 0.35 秒"，由模型输出速度决定。'
         '所以"重新生成一遍"不是零成本动作，用户会忍着不改。',
         '31–41 秒', GREEN_D),
    ]

    x = ML
    for title, body, num, num_color in blocks:
        _card(s, x, 1.52, 3.75, 4.06)
        # 顶部色块（参照物第 3 页是整块截图 3.33×2.22，这里换成数字块）
        top = _shape(s, x + 0.24, 1.72, 3.27, 0.86, GREEN_L if num_color == GREEN_D
                     else RGBColor(0xFD, 0xF3, 0xE3), None, 0.06)
        tf = top.text_frame
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        _p(tf, num, size=20, color=num_color, bold=True, first=True,
           align=PP_ALIGN.CENTER, line=1.0)
        tf = _box(s, x + 0.24, 2.70, 3.27, 0.44)
        _p(tf, title, size=14.5, color=INK, bold=True, first=True, line=1.12)
        hline(s, x + 0.24, 3.20, 3.27)
        tf = _box(s, x + 0.24, 3.34, 3.27, 2.10)
        _p(tf, body, size=11, color=INK3, first=True, line=1.32)
        x += 3.96

    foot(s, '总结：三者叠起来就是「生成得出来，但不敢拿去用、也改不动」——'
            '我们要解的是这一句，不是"生成得更快"。', size=12.5)
    note(s, '★ 第 01 条没有数字：手绘慢/会漏是公开共识，本项目没有对它做过任何测量，'
            '所以卡里直接写"没量过"，不填一个看起来合理的数。'
            '\n★ 第 02 条读数出处：'
            '\n · 材料覆盖率 30.5%：README「已知限制与坑」——同一份 14,120 字材料、纯 BM25；'
            '\n · 20 条诊断 / 64 节点：README 同节 + docs/images/09-no-ref.png 那张真截图；'
            '\n · 引用覆盖率 69.6%–86% 见第 6 页（那是"节点带引用的比例"，与"材料被覆盖的比例"'
            '是两个不同分母，本页只引了后者）。'
            '\n★ 第 03 条读数出处：README「技术栈与实测口径」延迟三段表（20 条材料样本、单并发）：'
            'P50 31.3 秒 / P95 41.4 秒；极端组合 139.5 秒；"节点数 × 0.35 秒"同节。'
            '\n★ 引用 vs 判断：三条的"障碍"表述是我们归纳的（判断），'
            '括号里的读数是有出处的（引用）。')


# ── 4 解决方案 ────────────────────────────────────────────────────
def p04_solution(prs):
    s = _slide(prs)
    head(s, '03 解决方案 — 它是什么？', 'solution')

    # 左：真截图（点引用跳回原文并高亮）
    if SHOT_CONTEXT.exists():
        s.shapes.add_picture(str(SHOT_CONTEXT), Inches(0.83), Inches(1.62),
                             width=Inches(6.30))
        _card(s, 0.83, 1.62, 6.30, 3.545, fill=None, line=BD, radius=0.01)
        tf = _box(s, 0.83, 5.24, 6.30, 0.34)
        _p(tf, '真跑截图：左侧画布 64 节点，右侧原文抽屉「第 423–432 字 · 共 1,029 字」，'
               '原文那一段当场高亮', size=9.5, color=INK4, first=True, line=1.2)
    else:
        _card(s, 0.83, 1.62, 6.30, 3.545, fill=GREY_BG, line=BD_GREY)

    # 右上：一句话定位
    _card(s, 7.40, 1.62, 5.10, 1.42, fill=GREEN_L, line=BD, radius=0.04)
    _shape(s, 7.40, 1.62, 0.075, 1.42, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
    tf = _box(s, 7.62, 1.72, 4.74, 1.24)
    _p(tf, [('一句话定位：', {'bold': True, 'color': GREEN_D, 'size': 12}),
            ('粘一份材料（文字 / 文档 / 图片 / 录音）进去，出来一棵逻辑清晰、'
             '结构完整、还能继续编辑的思维导图 —— 而且每个节点都挂着它出自哪一段。',
             {'color': INK2, 'size': 11.5})], first=True, line=1.26)

    # 右：三个能力小卡（竖排）
    caps = [
        ('引用可核验', '节点带 source_refs：来源 + 引文 + 页码或字符区间。'
                       '731 条里带坐标的 729 条逐字等于原文。'),
        ('画布上直接改', '拖动改父子 / 兄弟，Tab 加子、Enter 加兄弟、Delete 删子树，'
                         '撤销重做 50 步。'),
        ('自托管，2C2G 跑得动', '无 GPU、单 worker，PostgreSQL 16 常驻 45 MB；'
                                'Neo4j 可选，不装就降级。'),
    ]
    y = 3.22
    for title, body in caps:
        _card(s, 7.40, y, 5.10, 0.98)
        icon(s, 7.58, y + 0.16, 0.30, 'check')
        tf = _box(s, 7.98, y + 0.12, 4.36, 0.28)
        _p(tf, title, size=13, color=INK, bold=True, first=True, line=1.05)
        tf = _box(s, 7.98, y + 0.42, 4.36, 0.50)
        _p(tf, body, size=10, color=INK3, first=True, line=1.2)
        y += 1.10

    tf = _box(s, 0.83, 6.42, 11.67, 0.5)
    _p(tf, '三种图型（树 / 流程 / 鱼骨）共用同一个 Node 契约 —— 编辑、导出、协作一次覆盖三种图。',
       size=11, color=GREEN_D, bold=True, first=True, line=1.15)

    note(s, '★ 大图是 docs/images/08-context-highlight.png（1600×900 真跑截图，未修图）：'
            '左侧 64 节点树 + 右侧原文抽屉「第 423–432 字 · 共 1,029 字」，'
            '原文「二期把清运改为分线路」被高亮 —— 这一张就是本项目唯一不可替代的那件事。'
            '\n★ 三个能力小卡的数字出处：'
            '\n · 729/731 逐字等于原文：README「三条和别的思维导图工具不一样的地方」第 1 条；'
            '\n · 撤销 50 步 / Tab·Enter·Delete：README 同节第 2 条；'
            '\n · 2C2G / 无 GPU / PG 常驻 45 MB：README 技术栈表 + ARCHITECTURE.md 第 73 行；'
            '\n · 三种图型共用 Node 契约：FEATURES_AND_OWNERS.md F09。'
            '\n★ 引用 vs 判断：定位句是项目自述（引用）；三张卡的读数有出处（引用）；'
            '"唯一不可替代"是判断。')


# ── 5 竞品格局 ────────────────────────────────────────────────────
def p05_competition(prs):
    s = _slide(prs)
    head(s, '04 竞品格局 — 凭什么赢？', 'competition')

    tf = _box(s, ML, 1.36, CW, 0.30)
    _p(tf, [('★ 本页未做竞品实测。', {'color': WARN, 'bold': True, 'size': 10.5}),
            ('以下竞品能力只来自产品公开页面与申报书 §4「国内外研究现状」，'
             '不含本团队的任何量测；"我们更强"这句话本页不主张。',
             {'color': INK4, 'size': 10.5})], first=True, line=1.15)

    cards = [
        ('XMind（含 Copilot）',
         '桌面端起家的老牌导图工具，公开页面已有 AI 生成与 Copilot 入口。'
         '我们把「AI 生成 + 导图编辑」当成它的既有能力来对待，不假设它做不到。'),
        ('幕布 / ProcessOn',
         '在线大纲与在线作图。强在模板库与在线协作画布，'
         '公开定位是"把想法快速排出来"，不是"把材料逐句查证回去"。'),
        ('AI 笔记 / 导图功能',
         'Notion AI、飞书思维笔记这类：生成放进已有办公套件，入口在文档里，用户不必换工具。'
         '这是它们真实的优势，也是我们短期拿不到的。'),
    ]
    x = ML
    for title, body in cards:
        _card(s, x, 1.72, 2.78, 3.34, fill=GREY_BG, line=BD_GREY)
        tf = _box(s, x + 0.22, 1.88, 2.34, 0.40)
        _p(tf, title, size=12.5, color=INK, bold=True, first=True, line=1.14)
        hline(s, x + 0.22, 2.34, 2.34, BD_GREY)
        tf = _box(s, x + 0.22, 2.46, 2.34, 2.50)
        _p(tf, body, size=10, color=INK3, first=True, line=1.30)
        x += 2.96

    # 自己那张（深绿实底，照参照物第 5 页的做法）
    _card(s, 9.72, 1.72, 2.78, 3.34, fill=GREEN_D, line=None)
    tf = _box(s, 9.94, 1.88, 2.34, 0.40)
    _p(tf, '本系统', size=15, color=WHITE, bold=True, first=True, line=1.05)
    tf = _box(s, 9.94, 2.26, 2.34, 0.30)
    _p(tf, '引用可追溯', size=11.5, color=RGBColor(0xC9, 0xDF, 0xB4), bold=True,
       first=True, line=1.05)
    hline(s, 9.94, 2.62, 2.34, RGBColor(0x2E, 0x5C, 0x28))
    tf = _box(s, 9.94, 2.76, 2.34, 2.20)
    _p(tf, '节点带来源 + 引文 + 页码/字符区间；点角标跳回原文并高亮；'
           '引用逐字可核验（729/731）。三种图型与画布编辑都在同一份契约上。',
       size=10, color=RGBColor(0xE8, 0xF2, 0xDF), first=True, line=1.30)

    tf = _box(s, ML, 5.28, CW, 0.60)
    _p(tf, [('差异化只有一条：', {'bold': True, 'size': 12, 'color': GREEN_D}),
            ('别人给一棵"看起来对的树"，我们给一棵"每条都能查回去的树"。',
             {'size': 12, 'color': INK2}),
            ('  其余维度（模板量、协作成熟度、入口便利）不主张领先 —— 没量过。',
             {'size': 12, 'color': WARN})], first=True, line=1.2)

    foot(s, '总结：竞品比的是"谁能做出一张图"，我们比的是"这张图能不能被追问"。'
            '前者已经饱和，后者还没人正面回答。', top=6.24, height=0.80, size=12.5)
    note(s, '★ 这一页最容易写坏，处理方式写在正文顶上那一行：'
            '本团队没有对任何竞品做过实测（没有安装、没有跑分、没有同题对比），'
            '所以：① 不写"某产品在某方面差"，只写它的公开定位；'
            '② 自己的那张卡只主张一件有据的事（节点级引用可核验，729/731 逐字等于原文），'
            '不主张"体验更好""更快""更强"。'
            '\n★ 竞品名单来源：申报书 §4 点名 XMind Copilot；'
            '幕布 / ProcessOn / Notion AI / 飞书思维笔记属于公开产品，未在本仓任何文档中实测。'
            '\n★ 若答辩被问"你怎么证明比别人强"：答题口径是"我们不主张更强，'
            '我们主张这一项别人没有公开做"——并把 729/731 与 69.6%–86% 摆出来。')


# ── 6 核心优势总结 ────────────────────────────────────────────────
def p06_advantages(prs):
    s = _slide(prs)
    head(s, '05 核心优势 — 五个能当场复算的点', 'advantages')

    items = [
        ('引用可核验', '节点引用覆盖率 69.6%–86%（薄批 78–80%、厚批 86%）；'
                       '本机库 731 条引用里带坐标的 729 条逐字等于原文。', 'eye'),
        ('结构在画布上改', '拖到左/右/上/下改建父子与兄弟，断关系、删子树、Tab / Enter / Delete 建树；'
                            '撤销栈 50 步，改动与生成结果走同一条存盘路径。', 'flow'),
        ('一台 2C2G 就跑得动', '无 GPU、单 worker；PostgreSQL 16 常驻 45 MB（预热 67 MB、'
                               '8 线程写压测后 168 MB）。', 'db'),
        ('三种图型一套契约', '树 / 流程 / 鱼骨各自独立几何（tidy-tree / dagre / 手写 60° 主骨），'
                             '共用同一个 Node 契约，编辑与导出一次覆盖三种。', 'num'),
        ('五项交付有账可查', '协作 93 passed、翻译 51 passed 且 80 节点零改写、'
                             '多模态 10 次真跑 28 条配图 0 违规、微调 6/300 条、图谱默认关。', 'check'),
    ]

    # 上三下二（照参照物第 6 页：上排 3×3.75，下排 2×5.76）
    top = items[:3]
    x = ML
    for title, body, kind in top:
        _card(s, x, 1.56, 3.75, 1.94)
        _shape(s, x, 1.56, 0.065, 1.94, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
        icon(s, x + 0.26, 1.74, 0.34, kind)
        tf = _box(s, x + 0.72, 1.72, 2.84, 0.34)
        _p(tf, title, size=14, color=INK, bold=True, first=True, line=1.05)
        tf = _box(s, x + 0.26, 2.20, 3.24, 1.20)
        _p(tf, body, size=10.2, color=INK3, first=True, line=1.32)
        x += 3.96

    bottom = items[3:]
    for (title, body, kind), bx, bw in zip(bottom, (ML, ML + 5.91), (5.76, 5.76)):
        _card(s, bx, 3.66, bw, 1.86)
        _shape(s, bx, 3.66, 0.065, 1.86, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
        icon(s, bx + 0.26, 3.84, 0.34, kind)
        tf = _box(s, bx + 0.72, 3.82, bw - 0.98, 0.34)
        _p(tf, title, size=14, color=INK, bold=True, first=True, line=1.05)
        tf = _box(s, bx + 0.26, 4.28, bw - 0.52, 1.14)
        _p(tf, body, size=10.2, color=INK3, first=True, line=1.32)

    foot(s, '总结：五个点都能用一条命令复算 —— 判据是"跑得出数"，不是"听起来先进"。',
         top=5.86, height=0.84, size=12.5)
    note(s, '★ 五个点的读数出处（每一条都可当场复跑）：'
            '\n1) 引用覆盖率 69.6%–86% + 729/731：README「三条…不一样的地方」第 1 条；'
            '\n2) 画布编辑 + 撤销 50 步：README 同节第 2 条 + FEATURES_AND_OWNERS.md F09；'
            '\n3) 2C2G / 45 MB / 67 MB / 168 MB：ARCHITECTURE.md 第 73 行（PG-MIGRATION-PLAN §1.3）；'
            '\n4) 三种图型三套几何：FEATURES_AND_OWNERS.md F09（tidy.ts / fishbone.ts / flow.ts）；'
            '\n5) 93 passed / 51 passed / 10 次 28 条 / 6/300：docs/DELIVERY-STATUS.md §2.1–§2.5'
            '（每组都带一条复算命令）。'
            '\n★ 引用 vs 判断：全部为引用（读数）；"判据是跑得出数"是判断。')


# ── 7 技术架构 ────────────────────────────────────────────────────
def p07_architecture(prs):
    s = _slide(prs)
    head(s, '06 技术架构 — 从材料到画布的一条主链', 'architecture')

    # 主链 6 段（横向）
    stages = [
        ('材料', '文字 / 文档 /\n图片 / 录音', '2 行'),
        ('解析', 'Docling（结构化）\n视觉模型（PDF 页）\nQwen-Audio-ASR（WAV）', '3 行'),
        ('定骨架', '只定一级分支\n三条路取一', '2 行'),
        ('每支检索', '≤5 万字整份塞\n超了按支切', '2 行'),
        ('结构与说明', '子节点与层级并发\n再差量补每节点一句', '2 行'),
        ('画布', 'Vue Flow\n+ 自研 tidy-tree', '2 行'),
    ]
    bw, gap = 1.72, 0.30
    x = ML
    for i, (name, detail, _) in enumerate(stages):
        _card(s, x, 1.56, bw, 1.34, fill=WHITE, line=BD)
        _shape(s, x, 1.56, bw, 0.34, GREEN_D, None, 0.06,
               shape=MSO_SHAPE.ROUNDED_RECTANGLE)
        tf = _box(s, x, 1.56, bw, 0.34, MSO_ANCHOR.MIDDLE)
        _p(tf, name, size=11.5, color=WHITE, bold=True, first=True,
           align=PP_ALIGN.CENTER, line=1.0)
        tf = _box(s, x + 0.10, 1.98, bw - 0.20, 0.86)
        _p(tf, detail, size=8.5, color=INK3, first=True, line=1.24)
        if i < len(stages) - 1:
            ar = _shape(s, x + bw + 0.045, 2.10, 0.21, 0.22, GREEN, None, 0.0,
                        MSO_SHAPE.ISOSCELES_TRIANGLE)
            ar.rotation = 90
        x += bw + gap

    # 下侧：支撑层两条
    _card(s, ML, 3.30, 5.76, 1.20)
    tf = _box(s, ML + 0.22, 3.42, 5.32, 0.30)
    _p(tf, '模型通道：任意 OpenAI 兼容 /chat/completions', size=12,
       color=GREEN_D, bold=True, first=True, line=1.05)
    tf = _box(s, ML + 0.22, 3.74, 5.32, 0.68)
    _p(tf, '线上跑 deepseek-chat（所有验收读数在它上面采）；换模型不改代码，'
           '但没有换家之后的读数。合计一次生成 3–4 次模型调用。',
       size=10, color=INK3, first=True, line=1.26)

    _card(s, ML + 5.91, 3.30, 5.76, 1.20)
    tf = _box(s, ML + 6.13, 3.42, 5.32, 0.30)
    _p(tf, '存储：PostgreSQL 16（Neo4j 可选，默认关）', size=12,
       color=GREEN_D, bold=True, first=True, line=1.05)
    tf = _box(s, ML + 6.13, 3.74, 5.32, 0.68)
    _p(tf, '导图、改动事件、知识库分块、调用记录都在同一个库；'
           '向量存 bytea + 纯 Python 余弦（全库 3652 节点约 15 ms），不引 pgvector。',
       size=10, color=INK3, first=True, line=1.26)

    # 延迟三段
    _card(s, ML, 4.70, CW, 0.92, fill=GREEN_L, line=BD)
    tf = _box(s, ML + 0.24, 4.78, CW - 0.48, 0.76)
    _p(tf, [('延迟分三段报，不报单一数字（20 条材料样本、单并发）：',
             {'bold': True, 'color': GREEN_D, 'size': 11}),
            ('首帧 ', {'color': INK2, 'size': 11}),
            ('0.09 秒', {'bold': True, 'color': GREEN_D, 'size': 12}),
            ('  ·  中心主题上屏 ', {'color': INK2, 'size': 11}),
            ('5.4 秒', {'bold': True, 'color': GREEN_D, 'size': 12}),
            ('  ·  完整树落地 ', {'color': INK2, 'size': 11}),
            ('31.3 / 41.4 秒', {'bold': True, 'color': GREEN_D, 'size': 12}),
            ('（P50 / P95）', {'color': INK4, 'size': 10})],
       first=True, line=1.22)
    _p(tf, '极端组合（205 节点 + 外部检索冷启动 + 生产开关全开）端到端 139.5 秒；'
           '申报书写的"整图 < 3 秒"是目标值，物理上做不到，口径怎么改的见 PLAN-REWORDING.md 第一节。',
       size=9.5, color=INK3, space_before=3, line=1.2)

    foot(s, '总结：一条主链只有 3–4 次模型往返 —— 慢的不是检索，是输出量。',
         top=6.22, height=0.78, size=12.5)
    note(s, '★ 主链六段来自 README「技术上怎么回事」：骨架 → 结构 → 说明三段，'
            '中间夹一次按支检索，合计 3–4 次模型调用；'
            'FULL_TEXT_MATERIAL_CHARS = 50_000（≤5 万字整份塞，超了按支检索）。'
            '\n★ 解析层：Docling（结构化格式）+ 视觉模型（PDF 逐页渲染，选型实测见'
            'PDF-PARSER-SELECTION.md）+ DashScope Qwen-Audio-ASR（WAV，见 DEPLOY §6）。'
            '\n★ 存储：PostgreSQL 16 + app/db psycopg 兼容层；向量 bytea + 纯 Python，'
            '不引 pgvector；全库 3652 节点单次约 15 ms（README 技术栈表）。'
            '\n★ 延迟三段：README「技术栈与实测口径」，来源 docs/ACCEPTANCE-METRICS.md §4.2。'
            '\n★ 引用 vs 判断：全部为引用（架构与读数）；"慢的不是检索是输出量"是判断，'
            '依据 LATENCY-BREAKDOWN.md（耗时 ≈ 节点数 × 0.35 秒）。')


# ── 8 后端分层 ────────────────────────────────────────────────────
def p08_layers(prs):
    s = _slide(prs)
    head(s, '07 后端分层 — 四层，按真实目录', 'layers')

    tf = _box(s, ML, 1.28, CW, 0.46)
    _p(tf, '★ 这不是 DDD 分层：参照物那页是 Java 的 Interfaces / Application / Domain / '
           'Infrastructure，本仓是 FastAPI 单进程。', size=9.8, color=INK4, first=True,
       line=1.18)
    _p(tf, '下面四层是按真实目录与依赖方向归纳的，类名都取自仓里存在的文件。',
       size=9.8, color=INK4, line=1.18)

    layers = [
        ('接口层', 'Interfaces',
         '12 个 router 统一挂 /api；生成走 SSE（/api/agent/runs/stream），'
         '错误统一 ApiError。不写业务判断，只做参数、鉴权与流',
         'agent/router.py · mindmaps/router.py · translate/router.py · ingestion/router.py',
         RGBColor(0x2E, 0x5C, 0x28)),
        ('应用服务层', 'Application',
         '编排一次生成、一次翻译、一次合并的流程；超时、重试、降级方向在这一层定'
         '（降级一律"放开"而不是"关死"）',
         'generation/service.py · agent/service.py · translate/service.py · mindmaps/service.py',
         RGBColor(0x3F, 0x7A, 0x2E)),
        ('契约层', 'Contracts',
         'pydantic v2 严格校验、extra="forbid"：形状不对在入口就 422，'
         '不留到前端才炸。v1/v2 迁移与 409 冲突三选都在这里',
         'contracts/mindmap.py · contracts/merge.py · contracts/translate.py · contracts/ops.py',
         RGBColor(0x6B, 0xAE, 0x2E)),
        ('基础设施层', 'Infrastructure',
         'PostgreSQL 兼容层（psycopg + 每语句 SAVEPOINT）、检索与重排、'
         '嵌入、设置回落（库 → 环境变量 → 空）',
         'db/conn.py · knowledge/vector_cache.py · knowledge/rerank.py · settings/store.py',
         RGBColor(0x9C, 0xC5, 0x7A)),
    ]

    y = 1.86
    for name, en, duty, demos, color in layers:
        _card(s, ML, y, CW, 1.00)
        _shape(s, ML, y, 0.11, 1.00, color, None, 0.0, MSO_SHAPE.RECTANGLE)
        tf = _box(s, ML + 0.34, y + 0.14, 2.30, 0.32)
        _p(tf, name, size=15, color=color, bold=True, first=True, line=1.02)
        tf = _box(s, ML + 0.34, y + 0.60, 2.30, 0.26)
        _p(tf, en, size=9.5, color=INK4, first=True, line=1.0)
        hline(s, ML + 2.80, y + 0.50, 0.012, BD_GREY)
        tf = _box(s, ML + 3.00, y + 0.12, 3.40, 0.76, MSO_ANCHOR.MIDDLE)
        _p(tf, duty, size=9.8, color=INK3, first=True, line=1.24)
        hline(s, ML + 6.62, y + 0.50, 0.012, BD_GREY)
        tf = _box(s, ML + 6.82, y + 0.12, 4.80, 0.76, MSO_ANCHOR.MIDDLE)
        _p(tf, demos, size=9, color=INK4, first=True, line=1.26)
        y += 1.08

    foot(s, '总结：依赖只有一个方向 —— 上往下；反过来要能力就加接口，不改下层契约。',
         top=6.40, height=0.72, size=12.5)
    note(s, '★ 这一页最容易写假：参照物是 Java + DDD，本仓不是。'
            '所以页面上直接声明"这不是 DDD 分层"，类名一律取自真实文件：'
            '\n · 12 个 router：backend/app/*/router.py（auth / mindmaps / importing / '
            'optimization / export / ingestion / agent / prefs / memory / knowledge / '
            'settings / translate），注册在 backend/app/main.py 的 include_router（prefix="/api"）；'
            '\n · contracts/：diagnostic.py edits.py live.py merge.py mindmap.py mindmaps.py '
            'ops.py source.py translate.py（9 个真实文件）；'
            '\n · db/：conn.py errors.py pool.py schema.py；'
            '\n · knowledge/：embedding.py rerank.py vector_cache.py graph_*.py 等 16 个文件。'
            '\n★ 引用 vs 判断：四层的名称、职责表述、示例文件都是引用（可在仓里逐个核对）；'
            '"降级一律放开"来自 DEPLOY.md 的限速表与配额表（降级方向是放开）。')


# ── 9 限界上下文 ─────────────────────────────────────────────────
def p09_contexts(prs):
    s = _slide(prs)
    head(s, '08 限界上下文 — 七个能各自改坏的区域', 'contexts')

    rows = [
        ['上下文', '负责什么', '关键契约', '落在哪', '状态'],
        ['生成', '材料 → 骨架 → 结构 → 说明，3–4 次模型往返',
         'MindMapContent / source_refs', 'app/generation · app/agent', '已交付'],
        ['画布编辑', '改字、建树、拖动改父子、撤销 50 步',
         'ops / edits（op 批次）', 'contracts/ops.py · frontend/canvas', '已交付'],
        ['检索', 'BM25 + 向量 + RRF + 重排；图谱默认关',
         'Hit / 三档分数', 'app/knowledge（16 个文件）', '部分'],
        ['翻译', '节点级双语、术语表、stale 单条重译',
         'TranslationView / 术语表', 'app/translate · MapTranslate.vue', '已交付'],
        ['协作', '成员三档、三方合并、SSE 推送',
         'merge / live', 'app/mindmaps · contracts/merge.py', '已交付'],
        ['记忆', '会话总结 + 向量检索 + 时间衰减',
         'memory_items / memory_sessions', 'app/memory', '部分'],
        ['账号与偏好', '游客 cookie、注册登录限速、风格画像',
         'auth / prefs', 'app/auth · app/prefs', '已交付'],
    ]
    table(s, ML, 1.44, CW, rows, [0.115, 0.315, 0.235, 0.245, 0.09],
          row_h=0.44, head_h=0.36, size=9.8, head_size=10,
          aligns=['l', 'l', 'l', 'l', 'c'])

    notes_row = [
        ('边界按"能不能各自改坏"切', '翻译单独成表、不进 content，所以它不参与三方合并 —— '
                                    '这正是它能"读时算 stale"的前提。', ),
        ('契约层是唯一强制点', 'pydantic v2 + extra="forbid"；v1 记录能读进 v2，'
                              '但保存之后不能回滚（回滚会撞 extra="forbid"）。', ),
        ('"部分"不是没做完', '图谱那格写"部分"，是因为收益条件化：缺口档 +9.5pp，'
                            '干净池与基线逐位相同 —— 机制成立，收益看池子。', ),
    ]
    x = ML
    for title, body in notes_row:
        _card(s, x, 5.28, 3.75, 0.92)
        _shape(s, x, 5.28, 0.065, 0.92, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
        tf = _box(s, x + 0.26, 5.36, 3.28, 0.28)
        _p(tf, title, size=11.5, color=INK, bold=True, first=True, line=1.05)
        tf = _box(s, x + 0.26, 5.65, 3.28, 0.48)
        _p(tf, body, size=8.8, color=INK3, first=True, line=1.2)
        x += 3.96

    tf = _box(s, ML, 6.34, CW, 0.4)
    _p(tf, [('状态口径：', {'bold': True, 'size': 11, 'color': GREEN_D}),
            ('"已交付"= 有前端真跑与可复算命令；"部分"= 后端成立而某一片没接上（记忆的 recall、'
             '图谱的线上缺口率）。逐条见 docs/DELIVERY-STATUS.md 与 FEATURES_AND_OWNERS.md。',
             {'size': 11, 'color': INK3})], first=True, line=1.15)

    note(s, '★ 七行全部可在仓里核对：'
            '\n · 生成：generation/service.py（骨架 → 结构 → 说明四段）+ README「技术上怎么回事」；'
            '\n · 画布编辑：contracts/ops.py + frontend/src/canvas/layout/{tidy,flow,fishbone}.ts；'
            '\n · 检索：app/knowledge 16 文件（embedding / rerank / vector_cache / graph_*）；'
            '\n · 翻译：app/translate + frontend/src/components/MapTranslate.vue，'
            '真跑读数见 docs/TRANSLATE-CANVAS.md（80 节点、14.0 秒、标识符零改写）；'
            '\n · 协作：五环落地，pytest 93 passed（DELIVERY-STATUS §2.1）；'
            '\n · 记忆：memory store/summarize 已写、router 与 recall 未接（FEATURES F32）；'
            '\n · 账号与偏好：app/auth + app/prefs。'
            '\n★ 三条设计说明：第 1 条来自 TRANSLATE-CANVAS §6 与 SCOPE §3.2；'
            '第 2 条来自 CONTRACT_V2.md 第 159 行的回滚约束；'
            '第 3 条来自 DELIVERY-STATUS §2.4 的四组读数。'
            '\n★ 引用 vs 判断：前两条是引用；"边界按能不能各自改坏切"是本团队的判法（判断）。')


# ── 10–13 模型选型 ───────────────────────────────────────────────
def _sel_page(prs, title, tag, cols, conclusion, warn_line=''):
    """三列选型页骨架：列 = (标题, 副题, 若干条), 结论条在底部。"""
    s = _slide(prs)
    head(s, title, tag)
    if warn_line:
        tf = _box(s, ML, 1.28, CW, 0.34)
        _p(tf, warn_line, size=10, color=WARN, first=True, line=1.15)
        top, card_h, concl = 1.72, 3.86, 5.74
    else:
        top, card_h, concl = 1.58, 3.98, 5.72

    x = ML
    for name, sub, bullets in cols:
        _card(s, x, top, 3.75, card_h)
        tf = _box(s, x + 0.24, top + 0.18, 3.27, 0.36)
        _p(tf, name, size=13.5, color=INK, bold=True, first=True, line=1.08)
        tf = _box(s, x + 0.24, top + 0.58, 3.27, 0.28)
        _p(tf, sub, size=9.5, color=GREEN, bold=True, first=True, line=1.05)
        hline(s, x + 0.24, top + 0.92, 3.27)
        tf = _box(s, x + 0.24, top + 1.04, 3.27, card_h - 1.20)
        first = True
        for segs in bullets:
            _p(tf, segs, size=10.8, color=INK3, first=first, line=1.34,
               space_before=0 if first else 11)
            first = False
        x += 3.96

    _card(s, ML, concl, CW, 0.90, fill=GREEN_L, line=BD, radius=0.03)
    _shape(s, ML, concl, 0.075, 0.90, GREEN_D, None, 0.0, MSO_SHAPE.RECTANGLE)
    tf = _box(s, ML + 0.28, concl + 0.08, CW - 0.5, 0.74, MSO_ANCHOR.MIDDLE)
    _p(tf, conclusion, size=11, color=GREEN_D, bold=True, first=True, line=1.24)
    return s


def p10_model_llm(prs):
    s = _sel_page(
        prs, '09 模型选型 1/4 — 生成模型', 'model / llm',
        [('DeepSeek deepseek-chat', '在用',
          [[('本仓全部验收读数都在它上面采：20 条材料、可交付率 ', {}), ('100%', {'bold': True, 'color': GREEN_D}), ('、结构合规 ', {}), ('85%', {'bold': True, 'color': GREEN_D}), ('、完整树 P50 ', {}), ('31.3 秒', {'bold': True, 'color': GREEN_D}), ('。', {})],
           [('同厂还有 deepseek-reasoner（深度档）：更慢、更贵，', {}), ('我们没有它的对照读数', {'bold': True, 'color': WARN}), ('。', {})],
           [('接口是 OpenAI 兼容的 /chat/completions，所以换掉它不需要改调用代码。', {})]]),
         ('任意 OpenAI 兼容接口', '可换，但没量',
          [[('线上那台部署方填的是 ', {}), ('z-ai/glm-5.3-flash', {'bold': True, 'color': GREEN_D}), ('（README 技术栈表）。', {})],
           [('代码不绑厂商：基址 + 密钥 + 模型名三件都在配置里，页面设置面板也能改。', {})],
           [('换家之后的延迟、成本、引用覆盖率 —— ', {}), ('没测过', {'bold': True, 'color': WARN})]]),
         ('免费档（默认关）', 'Command Code / OpenCode',
          [[('名单会变：平台会上下架 ":free" 模型，下架后同名只返回 400，所以选谁是运行时现问的。', {})],
           [('实测模型列表接口一次 ', {}), ('22.1 / 21.7 秒', {'bold': True, 'color': GREEN_D}), ('；OpenCode 免费聊天模型 10 个。', {})],
           [('默认关的理由：打开等于改"这一次生成花谁的钱"', {})]])],
        [('选型结论：主干用 deepseek-chat，理由不是"比过别家"，是"所有读数都在它上面"。',
          {'bold': True, 'color': GREEN_D, 'size': 11.5}),
         ('  要写"我们对比过 A 和 B"，得先有同题同材料的对照表 —— 现在没有，所以本页不摆对比表。',
          {'size': 10.5, 'color': INK2})],
        warn_line='★ 本页没有 A/B 对比表：我们没有做过两家生成模型的同题对照。下面三栏是"在用 / 可换 / 可选通道"，不是"三个候选的优劣"。')
    note(s, '★ 这一页是四页选型里最没有"对比"的一页，处理方式是老实写"没做过对比"：'
            '\n · deepseek-chat 在用：docs/ACCEPTANCE-METRICS.md 第 4 行「生成模型：deepseek-chat」，'
            '本仓 20 条验收材料、可交付率 100%（20/20）、结构合规 85%（17/20）都在它上面采；'
            '\n · z-ai/glm-5.3-flash：README「技术栈与实测口径」表格最后一行（线上部署方填的值）；'
            '\n · 免费档：docs/FREE-MODELS.md（:free 名单会变、列表接口 22.1/21.7 秒、'
            'OpenCode 10 个免费聊天模型、MINDMAP_FREE_TIER 默认关）；'
            '\n · 深度档：generation/service.py 的 MINDMAP_LLM_MODEL_DEEP 与 MINDMAP_LLM_MODEL_DEEP 回落逻辑。'
            '\n★ 引用 vs 判断：三栏里的事实都是引用；"换家之后的读数没测过"是本轮的实际状态（读数缺失即事实）；'
            '"主干用它的理由是读数在它上面"是判断。')


def p11_model_asr(prs):
    s = _sel_page(
        prs, '10 模型选型 2/4 — 语音转写（这一页有真对比）', 'model / asr',
        [('本地 sherpa-onnx', '已排除',
          [[('paraformer-zh-small（78 MB）在 2C2G 上常驻 ', {}), ('143 MB', {'bold': True, 'color': GREEN_D}), ('、短音频 RTF ', {}), ('0.013', {'bold': True, 'color': GREEN_D}), ('。', {})],
           [('吃不下长输入：', {}), ('33.8 秒整段 CER 86.4%', {'bold': True, 'color': WARN}), ('，60 秒直接返回空串并抛 onnxruntime Reshape 错。', {})],
           [('有效范围只有 10 秒以内的片段 —— 一段课堂录音都用不了。', {})]]),
         ('ISI 一句话识别', '已替换',
          [[('60 秒音频：', {}), ('8.65 秒 / 0.0035 元', {'bold': True, 'color': GREEN_D}), ('。', {})],
           [('单次时长上限 60 秒；超了没有降级，直接报错。', {})],
           [('关键缺口：', {}), ('没有句子/词时间戳', {'bold': True, 'color': WARN}), (' —— 节点无法指回"这句话在第几秒"，引用就无从谈起。', {})]]),
         ('百炼 Qwen-Audio-ASR', '在用',
          [[('60 秒音频：', {}), ('3.1 秒 / 0.00091 元', {'bold': True, 'color': GREEN_D}), ('；单次上限 ', {}), ('300 秒', {'bold': True, 'color': GREEN_D}), ('。', {})],
           [('一次同步调用同时返回文本 + 句级 + 词级时间戳。', {})],
           [('>300 秒返回 400 AUDIO_DURATION_TOO_LONG，明确报错不静默截断；切片由服务层按偏移平移时间戳。', {})]])],
        [('选型结论：快 ', {}), ('2.8 倍', {'bold': True, 'color': GREEN_D, 'size': 12}),
         ('、便宜 ', {}), ('3.9 倍', {'bold': True, 'color': GREEN_D, 'size': 12}),
         ('、时长上限 60 → 300 秒；但真正决定的是"有句级时间戳"——没有它，引用指不回原文，前面两条都用不上。',
          {'bold': True, 'color': GREEN_D, 'size': 11.5})])
    note(s, '★ 这一页是全 17 页里**唯一有完整三方实测对比**的一页，读数全部来自 docs/DEPLOY.md 第 6 节：'
            '\n · 本地 sherpa-onnx paraformer-zh-small：78 MB 模型 / 2C2G 常驻 143 MB / 短音频 RTF 0.013 / '
            '33.8 秒整段 CER 86.4% / 60 秒空串 + onnxruntime Reshape 错 / 只能 10 秒以内；'
            '\n · ISI 一句话识别：60 秒 8.65 s、0.0035 元、上限 60 秒、无时间戳；'
            '\n · Qwen-Audio-ASR（qwen-audio-3.1-asr-flash）：60 秒 3.1 s、0.00091 元、上限 300 秒、'
            '句级+词级时间戳；300 秒音频 12.4 秒返回 / 文本 1074 字 / 与期望差 3 字。'
            '\n · "快 2.8 倍 / 便宜 3.9 倍"由 8.65÷3.1 与 0.0035÷0.00091 直接算出。'
            '\n★ 引用 vs 判断：三列的每个数都是引用（DEPLOY §6 有原表）；'
            '"真正决定的是时间戳"是判断，依据是引用需要指回字符/时间区间（本仓 source_refs 的形状）。')


def p12_model_retrieval(prs):
    s = _slide(prs)
    head(s, '11 模型选型 3/4 — 向量与重排（这一页有一半是真对比）', 'model / retrieval')

    tf = _box(s, ML, 1.28, CW, 0.30)
    _p(tf, [('★ 两件事要分开说：', {'color': WARN, 'bold': True, 'size': 10.5}),
            ('重排是量过的三选一（右下）；嵌入模型没有横向对比，只有"欠费就降级"这条实测过的行为。',
             {'color': INK4, 'size': 10.5})], first=True, line=1.15)

    # 左：embedding（没对比）
    _card(s, ML, 1.66, 5.76, 2.02)
    tf = _box(s, ML + 0.24, 1.78, 5.28, 0.34)
    _p(tf, '嵌入：text-embedding-v3（1024 维）', size=13, color=INK, bold=True,
       first=True, line=1.05)
    tf = _box(s, ML + 0.24, 2.16, 5.28, 1.44)
    _p(tf, [('没做过横向对比。', {'bold': True, 'color': WARN}),
            ('它是随检索链路一起落地的：1024 维、存 bytea、纯 Python 余弦矩阵乘，'
             '全库 3652 节点单次约 15 ms。', {'color': INK3})], first=True, line=1.26)
    _p(tf, [('实测过的只有降级：', {'color': INK3}),
            ('本机接口欠费时自动落到纯 BM25，method 逐条标 lexical / hybrid —— '
             '判据是"向量路有没有真的贡献候选"，不是"有没有 key"。',
             {'color': INK3})], space_before=6, line=1.26)

    # 右：为什么不用独立向量库
    _card(s, ML + 5.91, 1.66, 5.76, 2.02, fill=GREY_BG, line=BD_GREY)
    tf = _box(s, ML + 6.15, 1.78, 5.28, 0.34)
    _p(tf, '为什么不用独立向量库：同规模实测', size=13, color=INK, bold=True,
       first=True, line=1.05)
    tf = _box(s, ML + 6.15, 2.16, 5.28, 1.44)
    _p(tf, [('Milvus Lite 单次 ', {}), ('179 ms', {'bold': True, 'color': GREEN_D}),
            ('、常驻内存 ', {}), ('+119 MB', {'bold': True, 'color': GREEN_D}),
            ('、官方不支持 Windows；本机方案 3652 节点 ', {}),
            ('约 15 ms', {'bold': True, 'color': GREEN_D}),
            ('。复评门槛是历史节点达 50 万条。', {})], first=True, line=1.26)

    # 下：rerank 三选表
    rows = [
        ['重排候选', '噪声 / 边界 / 真相关', '结论'],
        ['qwen3-rerank', '0.798 / 0.379 / 0.157', '三档拉得开 → 线上默认'],
        ['gte-rerank-v2', '0.357 / 0.141 / 0.006', '全挤在低分区 → 留作可选项'],
        ['本地 mmarco（117M）', '+0.0pp，MRR@3 −1.2pp', '本地小模型不划算 → 不采用'],
    ]
    table(s, ML, 3.88, 7.20, rows, [0.30, 0.34, 0.36], row_h=0.38,
          head_h=0.36, size=9.6, head_size=10)

    tf = _box(s, ML + 7.44, 3.88, 4.23, 1.50)
    _p(tf, [('重排的增益是量出来的：', {'bold': True, 'color': GREEN_D, 'size': 10.8})],
       first=True, line=1.2)
    _p(tf, [('· qwen3-rerank 召回 ', {}), ('67.9→82.1%', {'bold': True, 'color': GREEN_D}),
            ('，+14.2pp', {})], line=1.30, space_before=6, size=10.2)
    _p(tf, [('· 本地 mmarco 117M：', {}), ('0.0pp', {'bold': True, 'color': WARN}),
            ('，MRR@3 −1.2pp', {})], line=1.30, space_before=5, size=10.2)
    _p(tf, [('· gte-rerank：官方下线，实测 403', {})],
       line=1.30, space_before=5, size=10.2)

    foot(s, '总结：嵌入那半只有"一个在用 + 一条降级路径"；重排那半有三个候选与一组同题读数 —— '
            '两半的诚实程度不同，页面上分开写。', top=5.62, height=0.86, size=11.5)
    note(s, '★ 左半（嵌入）没有对比表，这是事实：仓里没有任何"换 embedding 模型再测"的记录。'
            '可核对的是 text-embedding-v3 / 1024 维 / 存 bytea / 纯 Python（README 技术栈表、'
            'RAG-DECISIONS.md 五级降级、knowledge/embedding.py）；'
            '欠费降级见 docs/GRAPH-ENTITY-MATCH.md 第 127 行「本机 embedding 接口欠费，hybrid…」。'
            '\n★ 右半（重排）是真对比，读数来自 docs/RETRIEVAL-EVAL.md 第 877–960 行：'
            '\n · qwen3-rerank 0.798 / 0.379 / 0.157（噪声 / 边界 / 真相关三档）；'
            '\n · gte-rerank-v2 0.357 / 0.141 / 0.006；'
            '\n · 召回 67.9% → 82.1%（+14.2pp）；本地 mmarco 117M 给 0.0pp、MRR@3 −1.2pp；'
            '\n · gte-rerank（不带 v2）2026-05-30 下线、实测 403。'
            '\n★ 独立向量库那半：Milvus Lite 179 ms / +119 MB / 不支持 Windows、本机 15 ms、'
            '复评门槛 50 万条 —— README 技术栈表与 OPTIMIZATION-CROSS-MAP.md。'
            '\n★ 引用 vs 判断：全部为引用（读数）；"留作可选项 / 不采用"是判断。')


def p13_model_canvas(prs):
    s = _sel_page(
        prs, '12 模型选型 4/4 — 前端画布渲染', 'model / canvas',
        [('@vue-flow/core + 自研布局', '在用',
          [[('Vue Flow 负责节点与连线交互；坐标全部由自研布局算：树用 tidy-tree、'
             '流程用 dagre 分层、鱼骨手写 60° 主骨。', {})],
           [('选它的第一理由不是性能，是', {}), ('团队只有 Vue 实战经验', {'bold': True, 'color': GREEN_D}),
            ('——考核要求"能讲清代码逻辑"，自己写比沿用不熟的骨架可靠。', {})],
           [('代价：没有现成的布局库兜底，三套几何都是自己维护的。', {})]]),
         ('React Flow', '同一作者的 React 版，没选',
          [[('能力面与 Vue Flow 接近（同属 xyflow 组织）', {})],
           [('没选的原因不是对比输给它，是', {}), ('前端栈从 React 换成了 Vue', {'bold': True, 'color': GREEN_D}),
            ('：申报书原定 React，实际改成 Vue，旧骨架打 tag ', {}),
            ('v0.1.0-react-scaffold', {'bold': True, 'color': GREEN_D}), (' 存档。', {})],
           [('我们', {}), ('没有做过 React Flow vs Vue Flow 的同题对比', {'bold': True, 'color': WARN}), ('。', {})]]),
         ('通用布局库（dagre / elk）', '只用了一层',
          [[('早期文档写"不引入 dagre——2C2G 上少一个依赖比省几行代码重要"。', {})],
           [('后来流程图接了 dagre（', {}), ('frontend/src/canvas/layout/flow.ts', {'bold': True, 'color': GREEN_D}),
            ('），树与鱼骨仍自研。', {})],
           [('这处前后不一致记在这里，不装作一开始就想好了。', {'color': WARN})]])],
        [('选型结论：这一页没有对比表。用 Vue Flow 是"唯一候选 + 团队经验"，'
          '不是"比过三家之后的最优"。', {'bold': True, 'color': GREEN_D, 'size': 11.5}),
         ('  这样的选型在答辩里应该被允许 —— 判据是"说不清为什么选"才算错，而不是"没比过"就算错。',
          {'size': 10.5, 'color': INK2})])
    note(s, '★ 这一页的关键是**不编对比表**：仓里没有任何"画布库 A vs B 跑同一张 200 节点图"的测量。'
            '可核对的是：'
            '\n · Vue Flow 接入：ARCHITECTURE.md 第 62 行（@vue-flow/core，节点坐标由自研 tidy-tree 计算）；'
            '\n · 三套几何：FEATURES_AND_OWNERS.md F09（tidy.ts / flow.ts(dagre 分层 TB) / fishbone.ts）；'
            '\n · React → Vue 的切换理由：ARCHITECTURE.md 第 61 行（团队 Vue 经验 + 旧骨架 tag '
            'v0.1.0-react-scaffold）；'
            '\n · 前后不一致：ARCHITECTURE.md 第 62 行写"不引入 dagre"，而 README 技术栈表与 F09 写'
            '"流程用 dagre" —— 两处都在仓里，本页如实并列。'
            '\n★ 引用 vs 判断：引用三条（文档原话）；"唯一候选 + 团队经验"是判断；'
            '最后一格"不装作一开始就想好了"是自评。')





# ── 14 技术难点 ───────────────────────────────────────────────────
def p14_hard(prs):
    s = _slide(prs)
    head(s, '13 技术难点与解决方案 — 五条，每条都有读数', 'hard')

    left = [
        ('一次生成会漏整条分支',
         '实测在 5 万字材料上整树一次生成会丢掉一条完整分支。改成"骨架 → 结构 → 说明"三段，'
         '中间按一级分支逐条检索（材料 ≤5 万字整份塞，超了才切）。', 'flow'),
        ('慢：31–140 秒',
         '分三段报，不报单一数字；耗时近似"节点数 × 0.35 秒"，由模型输出速度决定。'
         '要快就关 MINDMAP_NODE_SCALE（实测 −43%），代价是树更浅。', 'dot'),
        ('引用会瞎编',
         '三层校验：来源是否存在 / 引文能否在原文里逐字子串匹配 / 可选的 NLI 语义蕴含。'
         '第三层只出诊断、不改引用的有无 —— 概率模型不推翻可复核的机械判据。', 'eye'),
    ]
    right = [
        ('两处同时改会静默丢',
         '三方合并 + 回执：同一字段两边都改时保留后写者，并在回执里列出被替换的那一处；'
         '恒等式 changed == applied + dropped 有用例钉着。没有引 yjs —— 结构化树映射成'
         ' Y.Map 会让库里有两个真相。', 'check'),
        ('只有一台 2C2G',
         '单 worker + 自研布局 + 向量自己算（3652 节点 15 ms）；不引独立向量库、不引'
         ' pgvector、Neo4j 默认关。少一个常驻进程比省几行代码重要。', 'db'),
    ]

    y = 1.52
    for title, body, kind in left:
        _card(s, ML, y, 5.76, 1.34)
        _shape(s, ML, y, 0.065, 1.34, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
        icon(s, ML + 0.26, y + 0.16, 0.34, kind)
        tf = _box(s, ML + 0.74, y + 0.13, 4.72, 0.34)
        _p(tf, title, size=13, color=INK, bold=True, first=True, line=1.05)
        tf = _box(s, ML + 0.26, y + 0.52, 5.24, 0.76)
        _p(tf, body, size=9.3, color=INK3, first=True, line=1.26)
        y += 1.44

    y = 1.52
    for title, body, kind in right:
        _card(s, ML + 5.91, y, 5.76, 2.02)
        _shape(s, ML + 5.91, y, 0.065, 2.02, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
        icon(s, ML + 6.17, y + 0.16, 0.34, kind)
        tf = _box(s, ML + 6.65, y + 0.13, 4.72, 0.34)
        _p(tf, title, size=13, color=INK, bold=True, first=True, line=1.05)
        tf = _box(s, ML + 6.17, y + 0.54, 5.24, 1.42)
        _p(tf, body, size=9.3, color=INK3, first=True, line=1.28)
        y += 2.14

    foot(s, '总结：五条都先有读数再改方案 —— 判据是"能不能当场复算"，不是"听起来先不先进"。',
         top=5.94, height=0.84, size=12.5)
    note(s, '★ 五条的读数出处：'
            '\n1) 漏整条分支 + 三段式 + 按支检索：README「技术上怎么回事」+ docs/ONE-CALL.md；'
            '\n2) 31–140 秒 / 节点 × 0.35 秒 / NODE_SCALE −43%：README「已知限制与坑」与'
            ' LATENCY-BREAKDOWN.md；'
            '\n3) 三层校验（字段关联 / 引文逐字 / 可选 NLI）：DEPLOY.md 第 7 节，'
            '并写明"这一层只产出诊断，绝不改变引用的有无"；'
            '\n4) 三方合并 + changed == applied + dropped + 两处都在 17/20：DELIVERY-STATUS §2.1；'
            '不引 yjs 的理由见 docs/SCOPE.md §3.1.6；'
            '\n5) 2C2G / 单 worker / 15 ms / Milvus Lite 179 ms + 119 MB：README 技术栈表。'
            '\n★ 引用 vs 判断：五条读数都是引用；"少一个常驻进程比省几行代码重要"是文档原话。')


# ── 15 资源与成本（替换参照物的「商业模式」） ────────────────────
def p15_cost(prs):
    s = _slide(prs)
    head(s, '14 资源与成本 — 2C2G 上跑得动吗？', 'cost')

    tf = _box(s, ML, 1.26, CW, 0.30)
    _p(tf, [('★ 参照物那一页是「商业模式：营收、成本与关键指标」。', {'color': WARN, 'bold': True, 'size': 10}),
            ('我们是校内创新训练项目，没有营收模型；这一页换成资源与单位成本 —— '
             '只写量过的，不写推算出来的商业数字。', {'color': INK4, 'size': 10})],
       first=True, line=1.15)

    tf = _box(s, ML, 1.62, 5.76, 0.34)
    _p(tf, 'A · 资源实测（都是量的）', size=14, color=GREEN_D, bold=True,
       first=True, line=1.05)
    rows_a = [
        ['项', '读数', '出处'],
        ['线上规格', '2 核 2G · 无 GPU · 单 worker', 'README 技术栈表'],
        ['PostgreSQL', '常驻 45 MB（预热 67 / 压测 168）', 'PG-MIGRATION §1.3'],
        ['向量检索', '3652 节点单次约 15 ms', 'README（Milvus 179 ms）'],
        ['Neo4j', '可选，默认关（实测零收益）', 'README · F14'],
    ]
    table(s, ML, 2.00, 5.76, rows_a, [0.20, 0.44, 0.36], row_h=0.38,
          head_h=0.34, size=9.2, head_size=9.6)

    tf = _box(s, ML + 5.91, 1.62, 5.76, 0.34)
    _p(tf, 'B · 单位成本（能算的只有两条）', size=14, color=GREEN_D, bold=True,
       first=True, line=1.05)
    rows_b = [
        ['项', '读数', '出处'],
        ['语音转写', '60 秒音频 0.00091 元', 'DEPLOY §6 实测'],
        ['一次生成', '3–4 次调用 · 节点数 × 0.35 秒', 'README'],
        ['LLM 账单', '★ 没记账：没量过每次多少钱', '本仓无此项'],
        ['ECS 月租', '★ 不在本仓口径内（按公开价现查）', '本仓无此项'],
    ]
    table(s, ML + 5.91, 2.00, 5.76, rows_b, [0.20, 0.46, 0.34], row_h=0.38,
          head_h=0.34, size=9.2, head_size=9.6)

    metrics = [
        ('单机部署', '1 台', '无 GPU / 单 worker'),
        ('常驻内存', '< 200 MB', 'PG 峰值 168 MB + 应用'),
        ('语音成本', '1 元 ≈ 18 小时', '按 0.00091 元/60 秒推算'),
        ('营收模型', '无', '校级创新训练项目'),
    ]
    x = ML
    for name, value, sub in metrics:
        _card(s, x, 4.42, 2.83, 0.96, fill=GREEN_L, line=BD, radius=0.04)
        tf = _box(s, x + 0.20, 4.50, 2.44, 0.24)
        _p(tf, name, size=9.5, color=INK3, first=True, line=1.0)
        tf = _box(s, x + 0.20, 4.74, 2.44, 0.30)
        _p(tf, value, size=14.5, color=GREEN_D, bold=True, first=True, line=1.0)
        tf = _box(s, x + 0.20, 5.08, 2.44, 0.24)
        _p(tf, sub, size=8, color=INK4, first=True, line=1.0)
        x += 2.95

    foot(s, '总结：这一页能回答"跑得动"和"语音多少钱"，回答不了"赚多少" —— '
            'LLM 账单与月租都空着，因为没量过；空着比填一个估值诚实。',
         top=5.72, height=0.86, size=12)
    note(s, '★ 为什么把「商业模式」换成「资源与成本」（这是本轮的一个判断，理由写全）：'
            '\n · 本项目的性质是校级大学生创新创业训练计划（申报书首行「☑校级」），'
            '申报书全文没有任何营收 / 定价 / ARPU 内容；'
            '\n · 若照参照物摆一张"套餐 + ARPU + 利润率"的表，表里每一个数都只能编，'
            '而这一页在答辩时最容易被追问"这个数怎么算的"；'
            '\n · 真实存在且量过的替代物是"资源与单位成本"：机器规格、PG 内存、向量检索耗时、'
            'ASR 单价 —— 它们都能当场复算。'
            '\n★ 读数出处：'
            '\n · 2C2G / 无 GPU / 单 worker：README 技术栈表「部署」行；'
            '\n · PG 常驻 45 MB / 预热 67 MB / 8 线程压测 168 MB：ARCHITECTURE.md 第 73 行（引 PG-MIGRATION-PLAN §1.3）；'
            '\n · 3652 节点 15 ms、Milvus Lite 179 ms / +119 MB：README 技术栈表「检索」行；'
            '\n · 60 秒音频 0.00091 元：DEPLOY §6 实测（北京地域原价输入 0.113 / 输出 0.382 美元每百万 token）；'
            '\n · "1 元 ≈ 18 小时"：1 ÷ 0.00091 ≈ 1099 个 60 秒 ≈ 18.3 小时（本页当场可算，已标"推算"）；'
            '\n · 节点数 × 0.35 秒：README + LATENCY-BREAKDOWN.md。'
            '\n★ 表格里两处 ★ 标注的空缺是真的空缺：LLM token 账单本仓没有任何记账代码或数据；'
            'ECS 月租不在仓内（部署文档只写规格不写价）。这两格不填估值。'
            '\n★ 引用 vs 判断：两表里除 ★ 两行外全是引用；"改用资源与成本"是本轮判断（理由如上）。')


# ── 16 未来规划 ───────────────────────────────────────────────────
def p16_plan(prs):
    s = _slide(prs)
    head(s, '15 未来规划 — 短期收口 / 中期增强 / 长期形态', 'plan')

    cols = [
        ('短期 · 收口', GREEN_D,
         ['量线上池子的缺口率 —— 图检索默认开关的唯一未知量，且不用改代码就能测',
          '少样本提示接进生成主链（92.6% 对零样本 50.0%，成本 +150 token/次）',
          '把"能写 / 不能写"那份表与申报书逐条对齐',
          '补前端真跑：多模态与翻译各点一遍']),
        ('中期 · 增强', RGBColor(0x3F, 0x7A, 0x2E),
         ['评测集按类目扩（现在只有 3 类），不按条数扩',
          '协作补 presence（谁在改哪个节点）—— 现在只有一条通道',
          '翻译扩语向：真跑只做过中→英一次、80 节点',
          '记忆的 recall 与 router 接上（store / summarize 已写）']),
        ('长期 · 形态', RGBColor(0x6B, 0xAE, 0x2E),
         ['契约变更：一条引用绑多段证据 —— 图检索收益复活的前提',
          '多 worker 部署（广播换 PG LISTEN / NOTIFY）',
          '微调等样本：现在 6 条 / 门槛 300 条',
          '容器化补齐真机验证（compose 写了，没跑通一次完整构建）']),
    ]

    x = ML
    for title, color, items in cols:
        _card(s, x, 1.58, 3.75, 4.02)
        _shape(s, x, 1.58, 3.75, 0.075, color, None, 0.0, MSO_SHAPE.RECTANGLE)
        tf = _box(s, x + 0.26, 1.76, 3.24, 0.36)
        _p(tf, title, size=15, color=color, bold=True, first=True, line=1.05)
        hline(s, x + 0.26, 2.24, 3.24)
        tf = _box(s, x + 0.26, 2.38, 3.24, 3.10)
        first = True
        for line in items:
            _p(tf, [('· ', {'color': color, 'bold': True}), (line, {})],
               size=10.2, color=INK3, first=first, line=1.34,
               space_before=0 if first else 12)
            first = False
        x += 3.96

    foot(s, '总结：三档都不需要新数据 —— 它们要么是把已经量出来的东西接上，'
            '要么是把"没量过"补成"量过"。', top=5.92, height=0.82, size=12.5)
    note(s, '★ 十二条都取自仓里的待办与缺口，不是凭空排期：'
            '\n · 线上池子缺口率：DELIVERY-STATUS §2.4「线上池子的缺口率还没量过」；'
            '\n · 少样本 92.6% vs 零样本 50.0%、+150 token/次：FINETUNE-VERDICT.md；'
            '\n · 评测集 3 类：ACCEPTANCE-METRICS.md 的类目口径；'
            '\n · 没有 presence：SCOPE §3.1.8「只有一条通道，没有 presence」；'
            '\n · 翻译只中→英一次 80 节点：DELIVERY-STATUS §四 第 ② 行；'
            '\n · 记忆 recall / router 未接：FEATURES_AND_OWNERS.md F32；'
            '\n · 微调 6/300：DELIVERY-STATUS §2.3（现跑 6 条、0.43 条/天、要 686 天）；'
            '\n · docker compose 未真机验证：README 技术栈表「部署」行。'
            '\n★ 引用 vs 判断：每条缺口是引用；"三档怎么分"是判断。')


# ── 17 Q&A ────────────────────────────────────────────────────────
def p17_thanks(prs):
    s = _slide(prs)
    tf = _box(s, ML, 2.30, CW, 0.90)
    _p(tf, 'Q & A', size=46, color=GREEN_D, bold=True, first=True,
       align=PP_ALIGN.CENTER, line=1.0)
    _shape(s, 6.02, 3.42, 1.30, 0.05, GREEN, None, 0.0, MSO_SHAPE.RECTANGLE)
    tf = _box(s, ML, 3.66, CW, 0.56)
    _p(tf, 'THANK YOU', size=26, color=GREEN, bold=True, first=True,
       align=PP_ALIGN.CENTER, line=1.0)

    tf = _box(s, 1.40, 4.62, 10.5, 1.05)
    _p(tf, '现场演示四步：粘一段材料 → 生成 → 点一个引用角标跳回原文 → 在画布上直接改。',
       size=13.5, color=INK3, first=True, align=PP_ALIGN.CENTER, line=1.28)
    _p(tf, 'genai-mindmap.rpegio.top  ·  打开即用', size=13, color=GREEN_D,
       bold=True, space_before=8, align=PP_ALIGN.CENTER, line=1.2)

    tf = _box(s, 1.40, 6.06, 10.5, 0.40)
    _p(tf, '本材料每页的备注栏都写着"这个数从哪来"，以及哪几句是引用、哪几句是我们的判断。',
       size=10, color=INK4, first=True, align=PP_ALIGN.CENTER, line=1.2)

    note(s, '★ 演示顺序是按"不可替代性"排的：先给"点引用跳回原文并高亮"（唯一差异化，'
            '731 条里 729 条逐字对得上），再给"画布上直接改"（说明它不是一次性产物）。'
            '\n★ 被问"和 XMind 比怎么样"：我们不主张更强（没做过实测），'
            '主张的是"节点级引用可核验"这一项别人没有公开做，并把 69.6%–86% 与 729/731 摆出来。'
            '\n★ 被问"申报书写响应 < 5 秒"：那个是目标值，实测完整树 P50 31.3 秒；'
            '口径怎么改的见 PLAN-REWORDING.md 第一节，我们不藏。')


BUILDERS = [p01_cover, p02_market, p03_pain, p04_solution, p05_competition,
            p06_advantages, p07_architecture, p08_layers, p09_contexts,
            p10_model_llm, p11_model_asr, p12_model_retrieval, p13_model_canvas,
            p14_hard, p15_cost, p16_plan, p17_thanks]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=str(DEFAULT_OUT))
    args = ap.parse_args()

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(W), Inches(H)
    for build in BUILDERS:
        build(prs)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(out)
    print('已生成 {}（{} 张 / {} 字节）'.format(out, len(prs.slides),
                                           out.stat().st_size))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
