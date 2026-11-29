#!/usr/bin/env bash
# One harness, staged: import -> recognizer -> VAD -> 60s decode. Reports both
# RSS (what the process actually holds) and cgroup memory.peak (what the kernel saw).
set -uo pipefail
DST=$HOME/asr_models
MD=$DST/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17
export PYTHONIOENCODING=utf-8
cat > "$HOME/probes/stage_probe.py" <<'PY'
import json, sys, time
import numpy as np
def rss():
    return round(int(open("/proc/self/statm").read().split()[1]) * 4096 / 1048576)
cg = open("/proc/self/cgroup").read().strip().split("::")[-1]
def peak():
    return round(int(open(f"/sys/fs/cgroup{cg}/memory.peak").read()) / 1048576)
stages = {}
stages["python"] = (rss(), peak())
import sherpa_onnx, soundfile as sf
stages["import"] = (rss(), peak())
d, vad_model, wav = sys.argv[1:4]
t0 = time.perf_counter()
rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=f"{d}/model.int8.onnx", tokens=f"{d}/tokens.txt",
    num_threads=2, use_itn=True, language="auto", debug=False)
stages["recognizer"] = (rss(), peak())
cfg = sherpa_onnx.VadModelConfig()
cfg.silero_vad = sherpa_onnx.SileroVadModelConfig(
    model=vad_model, threshold=0.5, min_silence_duration=1.2,
    min_speech_duration=0.25, max_speech_duration=20, window_size=512)
cfg.sample_rate = 16000
vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)
stages["vad"] = (rss(), peak())
audio, sr = sf.read(wav, dtype="float32")
for i in range(0, len(audio), 512):
    vad.accept_waveform(audio[i:i + 512])
vad.flush()
n = 0
while not vad.empty():
    s = vad.front
    st = rec.create_stream()
    st.accept_waveform(16000, np.array(s.samples, dtype="float32"))
    rec.decode_stream(st)
    n += 1
    vad.pop()
stages["decode_60s"] = (rss(), peak())
print(json.dumps({k: {"rss_mb": v[0], "cgroup_peak_mb": v[1]} for k, v in stages.items()}))
PY
systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=200% --quiet \
  "$HOME/asrvenv/bin/python" "$HOME/probes/stage_probe.py" "$MD" "$DST/silero_vad.onnx" \
  "$DST/long_8lines.wav" 2>&1 | tail -1
