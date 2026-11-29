#!/usr/bin/env bash
# Streaming vs PoC memory floor across durations. Probe is written here (WSL /tmp is not persistent).
#
# 从 WSL 里跑（wsl -d Ubuntu -- bash .agents/wsl_floor.sh）。仓库路径以脚本自身为锚，
# 不写本机绝对路径；模型与 venv 用 $ASR_MODELS / $ASR_PY 覆盖，默认在 $HOME 下。
set -uo pipefail
W=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
PY=${ASR_PY:-$HOME/asrvenv/bin/python}
DST=${ASR_MODELS:-$HOME/asr_models}
MD=$DST/${ASR_SENSEVOICE:-sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17}
VAD=${ASR_VAD:-$DST/silero_vad.onnx}
export PYTHONIOENCODING=utf-8
cp "$W/backend/scripts/asr_poc_sample/long_8lines.wav" "$DST/long_54s.wav" 2>/dev/null || true
mkdir -p "$HOME/probes"
cat > "$HOME/probes/stream_probe.py" <<'PY'
import json, sys, time
import numpy as np, sherpa_onnx, soundfile as sf
model_dir, vad_model, wav, threads, ballast_mb, mode = sys.argv[1:7]
threads, ballast_mb = int(threads), int(ballast_mb)
blob = bytearray(ballast_mb * 1024 * 1024)
for i in range(0, len(blob), 4096):
    blob[i] = 1
cfg = sherpa_onnx.VadModelConfig()
cfg.silero_vad = sherpa_onnx.SileroVadModelConfig(
    model=vad_model, threshold=0.5, min_silence_duration=1.2,
    min_speech_duration=0.25, max_speech_duration=20, window_size=512)
cfg.sample_rate = 16000
rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=f"{model_dir}/model.int8.onnx", tokens=f"{model_dir}/tokens.txt",
    num_threads=threads, use_itn=True, language="auto", debug=False)
cg = open("/proc/self/cgroup").read().strip().split("::")[-1]
def peak():
    return round(int(open(f"/sys/fs/cgroup{cg}/memory.peak").read()) / 1048576)
floor = peak()
t0 = time.perf_counter()
n_seg = chars = 0
texts = []
if mode == "stream":
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)
    with sf.SoundFile(wav) as fh:
        while True:
            block = fh.read(16000 * 10, dtype="float32", always_2d=False)
            if block.size == 0:
                break
            for i in range(0, len(block), 512):
                vad.accept_waveform(block[i:i + 512])
                while not vad.empty():
                    seg = vad.front
                    st = rec.create_stream()
                    st.accept_waveform(16000, np.array(seg.samples, dtype="float32"))
                    rec.decode_stream(st)
                    texts.append(st.result.text); chars += len(st.result.text); n_seg += 1
                    vad.pop()
        vad.flush()
        while not vad.empty():
            seg = vad.front
            st = rec.create_stream()
            st.accept_waveform(16000, np.array(seg.samples, dtype="float32"))
            rec.decode_stream(st)
            texts.append(st.result.text); chars += len(st.result.text); n_seg += 1
            vad.pop()
else:  # whole-file: load everything, then decode (what the PoC does)
    audio, sr = sf.read(wav, dtype="float32")
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=1800)
    segs = []
    for i in range(0, len(audio), 512):
        vad.accept_waveform(audio[i:i + 512])
        while not vad.empty():
            s = vad.front
            segs.append((s.start / 16000, np.array(s.samples, dtype="float32")))
            vad.pop()
    vad.flush()
    while not vad.empty():
        s = vad.front
        segs.append((s.start / 16000, np.array(s.samples, dtype="float32")))
        vad.pop()
    held = peak()
    for _, samples in segs:
        st = rec.create_stream()
        st.accept_waveform(16000, samples)
        rec.decode_stream(st)
        texts.append(st.result.text); chars += len(st.result.text); n_seg += 1
wall = time.perf_counter() - t0
audio_s = sf.info(wav).duration
print(json.dumps({"mode": mode, "dur_s": round(audio_s), "segments": n_seg,
                  "walls": round(wall, 1), "rtf": round(wall / audio_s, 4),
                  "floor_mb": floor, "peak_mb": peak()}, ensure_ascii=False))
PY

run() { systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=200% --quiet \
  "$PY" "$HOME/probes/stream_probe.py" "$MD" "$VAD" "$1" 2 "$2" "$3" 2>&1 | tail -1; }

for f in long_54s.wav long_648s.wav long_1800s.wav long_3600s.wav; do
  run "$DST/$f" 0 stream
done
for f in long_648s.wav long_1800s.wav long_3600s.wav; do
  run "$DST/$f" 0 whole
done
