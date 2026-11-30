"""把 16 / 32 / 48 三张 favicon PNG 打包成一个多尺寸 ICO。

为什么不用 `Pillow.save(format="ICO", sizes=..., append_images=...)`：Pillow 的 ICO
写入器只认 `sizes`，`append_images` 会被忽略——实测写出来的文件只有一档 16×16，
目录项里只有一个条目。所以这里自己写容器。

为什么每档用 DIB 而不是 PNG 压缩：ICO 规范允许把 PNG 直接塞进目录项，但 Windows
的经典路径只对 256×256 稳定支持 PNG 压缩项；16/32/48 用 DIB（32 位 BGRA + 1 位
AND 掩码）是兼容性最好的形态，代价只是文件大几百字节。

用法：python docs/previews/pack_ico.py
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[2]
BRAND = REPO / "frontend" / "public" / "brand"
SIZES = (16, 32, 48)


def dib_frame(img: Image.Image) -> bytes:
    """把一张 RGBA 图编成 ICO 里的一项：BITMAPINFOHEADER + BGRA + AND 掩码。"""
    w, h = img.size
    px = img.convert("RGBA").load()

    header = struct.pack(
        "<IiiHHIIiiII",
        40,          # biSize
        w,           # biWidth
        h * 2,       # biHeight：ICO 的 DIB 把 XOR 与 AND 两张图叠在一起算高度
        1,           # biPlanes
        32,          # biBitCount
        0,           # biCompression = BI_RGB
        w * h * 4,   # biSizeImage
        0, 0, 0, 0,
    )

    # 像素从**下往上**存，行内是 BGRA
    xor = bytearray()
    for y in range(h - 1, -1, -1):
        for x in range(w):
            r, g, b, a = px[x, y]
            xor += bytes((b, g, r, a))

    # AND 掩码：1 位 = 透明。32 位图里 alpha 已经说了算，这里全填 0（不透明），
    # 行尾补到 4 字节对齐。
    row_bytes = ((w + 31) // 32) * 4
    and_mask = bytes(row_bytes * h)

    return header + bytes(xor) + and_mask


def main() -> int:
    frames = []
    for s in SIZES:
        p = BRAND / f"favicon-{s}.png"
        if not p.exists():
            print(f"缺 {p.name}：先跑 node docs/previews/make-brand.mjs", file=sys.stderr)
            return 2
        img = Image.open(p).convert("RGBA")
        if img.size != (s, s):
            print(f"{p.name} 是 {img.size}，应为 ({s}, {s})", file=sys.stderr)
            return 1
        frames.append((s, dib_frame(img)))

    # ICONDIR：保留 0、类型 1（图标）、张数
    out = bytearray(struct.pack("<HHH", 0, 1, len(frames)))
    offset = 6 + 16 * len(frames)
    for s, data in frames:
        # 宽高字节里 256 记作 0；我们的三档都 <256，直接写
        out += struct.pack(
            "<BBBBHHII",
            s, s, 0, 0,   # 宽、高、调色板色数、保留
            1, 32,        # 平面数、位深
            len(data),    # 数据长度
            offset,       # 数据偏移
        )
        offset += len(data)
    for _, data in frames:
        out += data

    path = BRAND / "favicon.ico"
    path.write_bytes(bytes(out))
    print(f"写出 {path.relative_to(REPO)}（{len(out)} 字节，{len(frames)} 档）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
