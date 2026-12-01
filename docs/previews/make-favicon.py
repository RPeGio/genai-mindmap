"""从 logo-512.png 生成一份 64×64 的 favicon.ico。

## 这份脚本的定位：备用，不是主路径

favicon 由**你手动转**，那份是准的。这个脚本只在两种情况下用：

1. 你还没把手转的那份放进来，需要先有个能跑的东西；
2. 换 logo 之后要重新转一份。

**它不参与 CI，也没有闸门盯着它跑**——因为跑了就会覆盖你手转的那份。代码里的
`--force` 就是这个意思：不加它、目标已存在时不写，直接退出 1 并说清楚原因。

## 为什么是 64×64 单档

你手转的那份就是 64×64 单档（实测 Pillow 回读 `info["sizes"] == [(64, 64)]`）。
单档在小尺寸上会被浏览器硬缩，不如多档；但那是可以接受的取舍，而**与你手上那份
保持一致**更重要——否则"我看到的和我转的"之间又多一层差异。要改成多档的话，
把 ICO_SIZES 改成 (16, 32, 48, 64) 即可，容器代码本来就是按档循环的。

用法：

    python docs/previews/make-favicon.py            # 目标存在则拒绝写
    python docs/previews/make-favicon.py --force    # 明确要覆盖
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[2]
BRAND = REPO / "frontend" / "public" / "brand"
SRC = BRAND / "logo-512.png"
DST = BRAND / "favicon.ico"
ICO_SIZES = (64,)


def dib_frame(img: Image.Image) -> bytes:
    """一张 RGBA 图 → ICO 里的一项：BITMAPINFOHEADER + BGRA + AND 掩码。

    为什么手写容器：Pillow 的 ICO 写入器会**静默忽略** `append_images`，只写出第一档
    （实测 `save(format="ICO", sizes=[…三档…])` 回读 `info["sizes"]` 只有一档）。
    """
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

    # 像素从下往上存，行内是 BGRA
    xor = bytearray()
    for y in range(h - 1, -1, -1):
        for x in range(w):
            r, g, b, a = px[x, y]
            xor += bytes((b, g, r, a))

    # AND 掩码：1 位 = 透明。32 位图里 alpha 已说了算，这里全 0，行尾补到 4 字节对齐。
    row_bytes = ((w + 31) // 32) * 4
    return header + bytes(xor) + bytes(row_bytes * h)


def main() -> int:
    force = "--force" in sys.argv[1:]

    if not SRC.exists():
        print(f"缺输入：{SRC.relative_to(REPO)}", file=sys.stderr)
        return 2

    if DST.exists() and not force:
        print(
            f"{DST.relative_to(REPO)} 已存在（{DST.stat().st_size} B），没有覆盖。\n"
            "那份是你手转的，比这个脚本准。确实要重生就加 --force。",
            file=sys.stderr,
        )
        return 1

    src = Image.open(SRC).convert("RGBA")
    frames = [(s, dib_frame(src.resize((s, s), Image.LANCZOS))) for s in ICO_SIZES]

    out = bytearray(struct.pack("<HHH", 0, 1, len(frames)))  # 保留 0、类型 1、张数
    offset = 6 + 16 * len(frames)
    for s, data in frames:
        out += struct.pack(
            "<BBBBHHII",
            s, s, 0, 0,   # 宽、高（256 记作 0）、调色板色数、保留
            1, 32,        # 平面数、位深
            len(data),    # 数据长度
            offset,
        )
        offset += len(data)
    for _, data in frames:
        out += data

    DST.write_bytes(bytes(out))
    print(f"写出 {DST.relative_to(REPO)}（{len(out)} B，{len(frames)} 档）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
