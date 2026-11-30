"""把 logo 位图矢量化，并产出品牌资源（SVG）。

为什么自己 trace 而不用 potrace / vtracer：这一轮只跑一次，装一个二进制工具要多
一道下载与校验，而这个形状（圆角矩形 + 直线 + 圆弧）用"像素边界追踪 + 折线简化"
就够，且结果可复现、无外部依赖。

做法：
  1. 二值化出绿 / 白两层掩码；
  2. 每层做**像素边界追踪**（crack following）：沿前景与背景的分界走一圈，得到
     闭合多边形。洞会自然成为反方向的环，配合 `fill-rule="evenodd"` 得到镂空；
  3. Ramer–Douglas–Peucker 简化，容差 1.2px；
  4. 输出两份：
       - `logo.svg`       应用图标：深色圆角方块底 + 居中图形（给 favicon / og）
       - `logo-mark.svg`  图形本身、透明底（给顶栏字标，避免白底上出现一个深色块）

用法：python docs/previews/trace_logo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "frontend" / "public" / "brand" / "logo-source.png"
OUT = REPO / "frontend" / "public" / "brand"

GREEN = "#99db27"
WHITE = "#f4f4e9"
INK = "#0a1905"

# 应用图标里图形占画布的比例。源图是 860/1254 ≈ 0.686，直接沿用——这个留白不是
# 随意的：再满一点，圆角一裁就贴边；再小一点，16px 下认不出。
GLYPH_RATIO = 860 / 1254
SQUIRCLE_RADIUS = 224  # /1024，接近 iOS 的 squircle 曲率


def masks(rgb: np.ndarray) -> dict[str, np.ndarray]:
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    green = (g > 110) & (g > r + 40) & (g > b + 60)
    white = (r > 170) & (g > 170) & (b > 150) & (np.abs(r.astype(int) - g.astype(int)) < 40)
    return {"green": green, "white": white}


def trace(mask: np.ndarray) -> list[list[tuple[int, int]]]:
    """返回所有闭合环，每个环是像素角点上的 (x, y) 顶点列表。

    顺时针遍历前景：对每个前景像素，把与背景相邻的那条边按固定方向加入边集，
    再顺着"每条边的终点 = 下一条边的起点"串成环。前景与背景的边界天然一致，
    所以不会出现某个顶点有两条同向出边。
    """
    h, w = mask.shape
    padded = np.zeros((h + 2, w + 2), dtype=bool)
    padded[1:-1, 1:-1] = mask

    edges: dict[tuple[int, int], tuple[int, int]] = {}
    ys, xs = np.nonzero(padded)
    for y, x in zip(ys.tolist(), xs.tolist()):
        # 像素 (x, y) 占据 [x, x+1) × [y, y+1)
        if not padded[y - 1, x]:
            edges[(x, y)] = (x + 1, y)
        if not padded[y, x + 1]:
            edges[(x + 1, y)] = (x + 1, y + 1)
        if not padded[y + 1, x]:
            edges[(x + 1, y + 1)] = (x, y + 1)
        if not padded[y, x - 1]:
            edges[(x, y + 1)] = (x, y)

    loops: list[list[tuple[int, int]]] = []
    while edges:
        start = next(iter(edges))
        loop = [start]
        cur = start
        while True:
            nxt = edges.pop(cur)
            if nxt == start:
                break
            loop.append(nxt)
            cur = nxt
            if cur not in edges:
                break
        if len(loop) >= 4:
            loops.append(loop)
    return loops


def _rdp(points: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(points) < 3:
        return points
    (x1, y1), (x2, y2) = points[0], points[-1]
    dx, dy = x2 - x1, y2 - y1
    norm = (dx * dx + dy * dy) ** 0.5
    best_i, best_d = 0, -1.0
    for i in range(1, len(points) - 1):
        px, py = points[i]
        if norm == 0:
            d = ((px - x1) ** 2 + (py - y1) ** 2) ** 0.5
        else:
            d = abs(dy * (px - x1) - dx * (py - y1)) / norm
        if d > best_d:
            best_i, best_d = i, d
    if best_d <= eps:
        return [points[0], points[-1]]
    left = _rdp(points[: best_i + 1], eps)
    right = _rdp(points[best_i:], eps)
    return left[:-1] + right


def simplify(loop: list[tuple[int, int]], eps: float) -> list[tuple[int, int]]:
    closed = loop + [loop[0]]
    return _rdp(closed, eps)[:-1]


def path_d(loops: list[list[tuple[int, int]]], scale: float, ox: float, oy: float) -> str:
    parts = []
    for loop in loops:
        pts = [f"{x * scale + ox:.2f} {y * scale + oy:.2f}" for x, y in loop]
        parts.append("M" + "L".join(pts) + "Z")
    return "".join(parts)


def main() -> int:
    if not SRC.exists():
        print(f"缺源图：{SRC}（先把它放进 frontend/public/brand/）", file=sys.stderr)
        return 2

    rgb = np.asarray(Image.open(SRC).convert("RGB")).astype(np.int16)
    layers = masks(rgb)

    # 内容包围盒：两层合并，正方形化。图标必须在正方形里居中，否则 16px 下会
    # 看起来偏左或偏上。
    ys, xs = np.nonzero(layers["green"] | layers["white"])
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    side = max(x1 - x0, y1 - y0)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2

    bodies = []
    for name in ("green", "white"):
        loops = [simplify(l, 1.2) for l in trace(layers[name])]
        loops = [l for l in loops if len(l) >= 3]
        colour = GREEN if name == "green" else WHITE
        bodies.append(f'  <path fill="{colour}" fill-rule="evenodd" d="{path_d(loops, 1.0, 0.0, 0.0)}"/>')
        print(f"{name}: {len(loops)} 个环")

    mark = "\n".join(bodies)

    # —— 图形本身：透明底，紧贴内容 + 4% 呼吸 ——
    pad = side * 0.04
    vb = (cx - side / 2 - pad, cy - side / 2 - pad, side + pad * 2, side + pad * 2)
    mark_path = OUT / "logo-mark.svg"
    mark_path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb[0]:.1f} {vb[1]:.1f} {vb[2]:.1f} {vb[3]:.1f}" '
        'role="img" aria-label="思维导图">\n'
        '  <g transform="translate(0 0)">\n'
        f"{mark}\n"
        "  </g>\n</svg>\n",
        encoding="utf-8",
    )
    print(f"写出 {mark_path.relative_to(REPO)}（{mark_path.stat().st_size} 字节）")

    # —— 应用图标：1024 正方形 + 深色 squircle 底，图形按 GLYPH_RATIO 居中 ——
    canvas = 1024
    glyph = canvas * GLYPH_RATIO
    scale = glyph / side
    ox = canvas / 2 - cx * scale
    oy = canvas / 2 - cy * scale
    icon_bodies = []
    for name, colour in (("green", GREEN), ("white", WHITE)):
        loops = [simplify(l, 1.2) for l in trace(layers[name])]
        loops = [l for l in loops if len(l) >= 3]
        icon_bodies.append(
            f'  <path fill="{colour}" fill-rule="evenodd" d="{path_d(loops, scale, ox, oy)}"/>'
        )
    icon_path = OUT / "logo.svg"
    icon_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024" '
        'role="img" aria-label="思维导图">\n'
        f'  <rect width="1024" height="1024" rx="{SQUIRCLE_RADIUS}" ry="{SQUIRCLE_RADIUS}" fill="{INK}"/>\n'
        + "\n".join(icon_bodies)
        + "\n</svg>\n",
        encoding="utf-8",
    )
    print(f"写出 {icon_path.relative_to(REPO)}（{icon_path.stat().st_size} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
