#!/usr/bin/env bash
# Two gaps worth closing before writing the report:
#  1) cold page cache load (a fresh ECS won't have the 231 MB of model files cached)
#  2) ASR while the *other* vCPU is busy (real 2C2G also serves the FastAPI backend)
set -uo pipefail
DST=$HOME/asr_models
PY=$HOME/asrvenv/bin/python
MD=$DST/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17
export PYTHONIOENCODING=utf-8
cat > "$HOME/probes/load_probe.py" <<'PY'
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

echo "--- 1) warm vs cold page cache ---"
systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=200% --quiet \
  "$PY" "$HOME/probes/load_probe.py" "$MD" "$DST/silero_vad.onnx" 2>&1 | tail -1
wsl -u root -- sync 2>/dev/null
wsl -u root -- sh -c 'echo 3 > /proc/sys/vm/drop_caches'
systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=200% --quiet \
  "$PY" "$HOME/probes/load_probe.py" "$MD" "$DST/silero_vad.onnx" 2>&1 | tail -1

echo "--- 2) ASR while the other vCPU is busy (2 CPU hogs inside the 2-vCPU cgroup) ---"
cat > "$HOME/probes/busy_run.sh" <<'SH'
#!/bin/bash
DST=$HOME/asr_models; PY=$HOME/asrvenv/bin/python
MD=$DST/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17
export PYTHONIOENCODING=utf-8
for i in 1 2; do (while :; do :; done) & done
HOG=$!
"$PY" "$HOME/probes/stream_probe.py" "$MD" "$DST/silero_vad.onnx" "$DST/long_648s.wav" 2 0 stream 2>&1 | tail -1
kill %1 %2 2>/dev/null
SH
chmod +x "$HOME/probes/busy_run.sh"
systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=200% --quiet \
  bash "$HOME/probes/busy_run.sh" 2>&1 | tail -1
