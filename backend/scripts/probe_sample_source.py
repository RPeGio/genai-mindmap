# requires-optional: soundfile
"""检查样本源：long_8lines.wav 到底是单声道 upmix 还是真立体声。

如果左右两路逐样本相等，那"左右声道各放独立语音"的造样思路就得换个源，
否则我造出来的东西会带上源本身的伪影。
"""
from __future__ import annotations

import array
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE_DIR = HERE / "asr_poc_sample"

try:
    import soundfile as sf
except ImportError:          # pragma: no cover - 只在不装依赖时走到
    sf = None


def _require_optional_deps() -> None:
    """缺依赖时由 `main()` 说清楚缺什么，不要打印"跳过"然后 exit 0。"""
    if sf is None:
        print("缺依赖：soundfile；装它：pip install soundfile", file=sys.stderr)
        raise SystemExit(2)


def main() -> int:
    _require_optional_deps()

    data, rate = sf.read(str(SAMPLE_DIR / "long_8lines.wav"), dtype="int16")
    print("shape:", data.shape, "rate:", rate)
    if data.ndim == 1:
        print("单声道源")
        return 0
    left = data[:, 0]
    right = data[:, 1]
    diff = int(abs(left.astype("int32") - right.astype("int32")).max())
    print("左右最大样本差:", diff)
    print("结论:", "左右完全相同（upmix）" if diff == 0 else "真立体声/有差异")
    print("左声道峰值:", int(abs(left.astype('int32')).max()))
    print("右声道峰值:", int(abs(right.astype('int32')).max()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
