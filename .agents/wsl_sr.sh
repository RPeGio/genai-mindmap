#!/usr/bin/env bash
# Can sherpa-onnx handle 8k input (asr.py's SUPPORTED_RATES includes 8000)?
set -uo pipefail
DST=$HOME/asr_models
PY=$HOME/asrvenv/bin/python
export PYTHONIOENCODING=utf-8
mkdir -p "$HOME/probes"
cat > "$HOME/probes/sr_probe.py" <<'PY'
import sys, time
import numpy as np, sherpa_onnx, soundfile as sf
d, vad_model, wav = sys.argv[1:4]
rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=f"{d}/model.int8.onnx", tokens=f"{d}/tokens.txt",
    num_threads=2, use_itn=True, language="auto", debug=False)
audio, sr = sf.read(wav, dtype="float32")
print("orig sr", sr, "dur", round(len(audio) / sr, 2))
# 1) feed 16k as-is
st = rec.create_stream(); st.accept_waveform(16000, audio); rec.decode_stream(st)
print("16k direct:", st.result.text[:40])
# 2) downmix to 8k by decimation, then declare 8000
if sr == 16000:
    a8 = audio[::2].copy()
    st = rec.create_stream(); st.accept_waveform(8000, a8); rec.decode_stream(st)
    print("8k declared  :", st.result.text[:40])
    # 3) 8k samples but *wrongly* declared 16k (what happens without resampling)
    st = rec.create_stream(); st.accept_waveform(16000, a8); rec.decode_stream(st)
    print("8k as 16k    :", st.result.text[:40])
PY
cp /mnt/f/RPeGio/Python_Project/genai-mindmap/.agents/worktrees/asr-2c2g-feasibility/backend/scripts/asr_poc_sample/long_8lines.wav "$DST/" 2>/dev/null || true
"$PY" "$HOME/probes/sr_probe.py" "$DST/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17" \
  "$DST/silero_vad.onnx" "$DST/long_8lines.wav" 2>&1 | tail -6
