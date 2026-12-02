# requires-optional: soundfile, numpy
"""立体声 A/B：双车道顺序跑 vs 降混单声道。

造两种样本，都来自 `long_8lines.wav` 的 8 句真语音（有真值）：

  alternate  左右交替，两路从不同时说话（真实双麦会议的常见形态）
  overlap    左右同时说话（对抗形态：降混必然互相掩蔽）

每种样本两条路各跑一遍，按真值算 CER，并记录耗时。
读文件全在 main() 里，路径以 __file__ 为锚。
"""
from __future__ import annotations

import array
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE_DIR = HERE / "asr_poc_sample"
RATE = 16000

# 可选依赖只在 `try` 里 import：加载得动不等于跑得动，缺什么由 `main()` 说清。
try:
    import numpy as np
    import soundfile as sf
except ImportError:          # pragma: no cover - 只在不装依赖时走到
    np = None
    sf = None


def _require_optional_deps() -> None:
    missing = [name for name, module in (("numpy", np), ("soundfile", sf)) if module is None]
    if missing:
        names = "、".join(missing)
        print(f"缺依赖：{names}；装它：pip install {' '.join(missing)}", file=sys.stderr)
        raise SystemExit(2)


def load_wav(path: Path) -> array.array:
    data, rate = sf.read(str(path), dtype="int16")
    if rate != RATE:
        raise SystemExit(f"{path.name} 是 {rate} Hz，要 {RATE}")
    return array.array("h", data.tolist())


def write_stereo(path: Path, left: list[int], right: list[int]) -> None:
    frames = np.stack([np.array(left, dtype=np.int16), np.array(right, dtype=np.int16)], axis=1)
    sf.write(str(path), frames, RATE, subtype="PCM_16")


def write_mono(path: Path, pcm: list[int]) -> None:
    sf.write(str(path), np.array(pcm, dtype=np.int16), RATE, subtype="PCM_16")


def cut_clips(pcm: array.array, truth: list[dict]) -> list[array.array]:
    clips = []
    for item in truth:
        begin = int(item["start"] * RATE)
        end = int(item["end"] * RATE)
        clips.append(pcm[begin:end])
    return clips


def build_alternate(clips: list[array.array], gap_s: float = 0.4) -> tuple[list[int], list[int], list[int], list[int]]:
    """真·交替：按时间轴首尾相接，奇偶句分别落左/右，另一路在该时段是静音。

    每个 clip 在时间线上占据自己的区间，只有一路有声——这是"双麦但不同时说"
    的真实形态。降混在这条路上**理论上应当无损**（一路语音 + 一路静音）。
    """
    gap = [0] * int(gap_s * RATE)
    left: list[int] = []
    right: list[int] = []
    left_idx: list[int] = []
    right_idx: list[int] = []
    for index, clip in enumerate(clips):
        target, indices = (left, left_idx) if index % 2 == 0 else (right, right_idx)
        other = right if index % 2 == 0 else left
        # 先补齐到当前时间点，让两路时间轴对齐
        span = max(len(left), len(right))
        target.extend([0] * (span - len(target)))
        other.extend([0] * (span - len(other)))
        target.extend(clip)
        target.extend(gap)
        indices.append(index)
    span = max(len(left), len(right))
    left.extend([0] * (span - len(left)))
    right.extend([0] * (span - len(right)))
    return left, right, left_idx, right_idx


def build_overlap(clips: list[array.array]) -> tuple[list[int], list[int]]:
    """前四句进左、后四句进右，两路从同一时刻起同时说。"""
    left: list[int] = []
    right: list[int] = []
    for clip in clips[:4]:
        left.extend(clip)
    for clip in clips[4:]:
        right.extend(clip)
    span = max(len(left), len(right))
    left.extend([0] * (span - len(left)))
    right.extend([0] * (span - len(right)))
    return left, right


def cer(reference: str, hypothesis: str) -> float:
    import re

    def norm(text: str) -> str:
        return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", text.lower())

    ref, hyp = norm(reference), norm(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return _levenshtein(ref, hyp) / len(ref)


def _levenshtein(a: str, b: str) -> int:
    if not a:
        return len(b)
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1,
                               previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def downmix_average(left: list[int], right: list[int]) -> list[int]:
    """朴素的 (a+b)/2。**单路有声时会把音量减半**，VAD 的幅度门限会漏掉它。"""
    return [int((a + b) / 2) for a, b in zip(left, right)]


def downmix_sum_clipped(left: list[int], right: list[int]) -> list[int]:
    """直接相加并截到 16 位。单路有声时音量不变，但两路同时满幅会削顶。"""
    return [max(-32768, min(32767, a + b)) for a, b in zip(left, right)]


def peak_normalize(pcm: list[int], target: int = 30000) -> list[int]:
    peak = max((abs(v) for v in pcm), default=0)
    if peak == 0:
        return pcm
    scale = target / peak
    return [max(-32768, min(32767, int(v * scale))) for v in pcm]


def transcribe(path: Path) -> tuple[dict, float]:
    from app.ingestion import asr_local

    raw = path.read_bytes()
    started = time.perf_counter()
    source = asr_local.transcribe(path.name, raw)
    return {
        "text": source.text,
        "sentences": [s.model_dump() if hasattr(s, "model_dump") else s for s in source.sentences],
    }, time.perf_counter() - started


def main() -> int:
    _require_optional_deps()
    sys.path.insert(0, str(HERE.parent))
    truth = json.loads((SAMPLE_DIR / "long_8lines_truth.json").read_text(encoding="utf-8"))
    pcm = load_wav(SAMPLE_DIR / "long_8lines.wav")
    clips = cut_clips(pcm, truth)
    texts = [item["text"] for item in truth]

    out = HERE / "_stereo_ab"
    out.mkdir(exist_ok=True)

    report: dict = {}

    # ---- 场景一：左右交替（不重叠）
    left, right, l_idx, r_idx = build_alternate(clips)
    alt = out / "alternate.wav"
    write_stereo(alt, left, right)

    # ---- 场景二：左右同时说话（重叠）
    oleft, oright = build_overlap(clips)
    ovl = out / "overlap.wav"
    write_stereo(ovl, oleft, oright)

    mixes = {
        "average": (downmix_average, None),
        "average+norm": (downmix_average, peak_normalize),
        "sum_clipped": (downmix_sum_clipped, None),
        "sum+norm": (downmix_sum_clipped, peak_normalize),
        "max": (max, None),
    }
    cases = [
        # (名字, 立体声文件, 双车道真值, 单声道真值, 左, 右, 帧数)
        # **两条路的真值顺序不同**：双车道先左后右（`_merge_lanes` 左在前），
        # 单声道按时间轴。拿一份真值量两条路，量出来的差异是排序差不是识别差。
        ("alternate", alt, [texts[i] for i in l_idx + r_idx],
         texts, left, right, len(left)),
        ("overlap", ovl, texts, texts, oleft, oright, len(oleft)),
    ]
    for name, stereo, lane_truth, mono_truth, lanes_l, lanes_r, span in cases:
        entry: dict = {"stereo_seconds": round(span / RATE, 2), "mixes": {}}
        print(f"\n=== {name}  时长 {span / RATE:.1f}s ===", flush=True)

        lanes, lane_s = transcribe(stereo)
        entry["lanes"] = {"text": lanes["text"], "seconds": round(lane_s, 2),
                          "n_sentences": len(lanes["sentences"]),
                          "cer": round(cer("\n".join(lane_truth), lanes["text"]), 4)}
        print(f"  双车道   {lane_s:6.2f}s  CER {entry['lanes']['cer']:.4f}  "
              f"句 {entry['lanes']['n_sentences']}", flush=True)

        for key, (mixer, post) in mixes.items():
            mixed = mixer(lanes_l, lanes_r)
            if post is not None:
                mixed = post(mixed)
            path = out / f"{name}_{key.replace('+', '_')}.wav"
            write_mono(path, mixed)
            result, seconds = transcribe(path)
            value = round(cer("\n".join(mono_truth), result["text"]), 4)
            entry["mixes"][key] = {"text": result["text"], "seconds": round(seconds, 2),
                                   "n_sentences": len(result["sentences"]), "cer": value}
            print(f"  {key:12s} {seconds:6.2f}s  CER {value:.4f}  "
                  f"句 {len(result['sentences'])}", flush=True)
        report[name] = entry

    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    print(f"\n写到 {out / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
