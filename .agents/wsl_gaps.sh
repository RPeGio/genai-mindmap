#!/usr/bin/env bash
# Two gaps worth closing before writing the report:
#  1) cold page cache load (a fresh ECS won't have the 231 MB of model files cached)
#  2) ASR while the *other* vCPU is busy (real 2C2G also serves the FastAPI backend)
#
# 从 WSL 里跑（wsl -d Ubuntu -- bash .agents/wsl_gaps.sh）。冷缓存那一档要 root 才能
# drop_caches，没有免密 sudo 时只跑热缓存，并在输出里明说跳过了哪一档 —— 不静默。
set -uo pipefail
W=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
DST=${ASR_MODELS:-$HOME/asr_models}
MD=$DST/${ASR_SENSEVOICE:-sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17}
VAD=${ASR_VAD:-$DST/silero_vad.onnx}
PY=${ASR_PY:-$HOME/asrvenv/bin/python}
P=$HOME/probes
export PYTHONIOENCODING=utf-8
mkdir -p "$P"

cat > "$P/load_probe.py" <<'PY'
import sys, time, json
import sherpa_onnx
d, vad = sys.argv[1:3]
t0 = time.perf_counter()
rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=f"{d}/model.int8.onnx", tokens=f"{d}/tokens.txt",
    num_threads=2, use_itn=True, language="auto", debug=False)
t1 = time.perf_counter()
cfg = sherpa_onnx.VadModelConfig()
cfg.silero_vad = sherpa_onnx.SileroVadModelConfig(model=vad, threshold=0.5, window_size=512)
cfg.sample_rate = 16000
sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)
t2 = time.perf_counter()
cg = open("/proc/self/cgroup").read().strip().split("::")[-1]
peak = int(open(f"/sys/fs/cgroup{cg}/memory.peak").read()) / 1048576
print(json.dumps({"asr_load_s": round(t1 - t0, 2), "vad_load_s": round(t2 - t1, 2),
                  "peak_mb": round(peak)}))
PY

LIMITS=(-p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=200%)

echo "--- 1) warm vs cold page cache ---"
systemd-run --user --scope "${LIMITS[@]}" --quiet "$PY" "$P/load_probe.py" "$MD" "$VAD" 2>&1 | tail -1
if sudo -n true 2>/dev/null; then
  sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'
  systemd-run --user --scope "${LIMITS[@]}" --quiet "$PY" "$P/load_probe.py" "$MD" "$VAD" 2>&1 | tail -1
else
  echo "SKIPPED cold: no passwordless sudo, drop_caches needs root" >&2
fi

echo "--- 2) ASR while the other vCPU is busy (2 CPU hogs inside the 2-vCPU cgroup) ---"
cat > "$P/busy_run.sh" <<SH
#!/bin/bash
MD="$MD"; VAD="$VAD"; PY="$PY"; P="$P"
export PYTHONIOENCODING=utf-8
for i in 1 2; do (while :; do :; done) & done
"\$PY" "\$P/stream_probe.py" "\$MD" "\$VAD" "${ASR_BUSY_WAV:-$DST/long_648s.wav}" 2 0 stream 2>&1 | tail -1
kill %1 %2 2>/dev/null
SH
chmod +x "$P/busy_run.sh"
systemd-run --user --scope "${LIMITS[@]}" --quiet bash "$P/busy_run.sh" 2>&1 | tail -1
