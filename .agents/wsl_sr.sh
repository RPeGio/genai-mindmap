#!/usr/bin/env bash
# Can sherpa-onnx handle 8k input (asr.py's SUPPORTED_RATES includes 8000)?
#
# 从 WSL 里跑（wsl -d Ubuntu -- bash .agents/wsl_sr.sh）。仓库路径以脚本自身为锚。
set -uo pipefail
W=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
DST=${ASR_MODELS:-$HOME/asr_models}
MD=$DST/${ASR_SENSEVOICE:-sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17}
VAD=${ASR_VAD:-$DST/silero_vad.onnx}
PY=${ASR_PY:-$HOME/asrvenv/bin/python}
P=$HOME/probes
export PYTHONIOENCODING=utf-8
mkdir -p "$P"

cat > "$P/sr_probe.py" <<'PY'
import sys
import sherpa_onnx, soundfile as sf
d, vad_model, wav = sys.argv[1:4]
rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=f"{d}/model.int8.onnx", tokens=f"{d}/tokens.txt",
    num_threads=2, use_itn=True, language="auto", debug=False)
audio, sr = sf.read(wav, dtype="float32")
print("orig sr", sr, "dur", round(len(audio) / sr, 2))
st = rec.create_stream(); st.accept_waveform(16000, audio); rec.decode_stream(st)
print("16k direct   :", st.result.text[:40])
if sr == 16000:
    a8 = audio[::2].copy()                                  # 抽点降到 8k
    st = rec.create_stream(); st.accept_waveform(8000, a8); rec.decode_stream(st)
    print("8k declared  :", st.result.text[:40])
    # 8k 样本错声明成 16k —— 模拟"不做重采样直接按 16k 塞进去"
    st = rec.create_stream(); st.accept_waveform(16000, a8); rec.decode_stream(st)
    print("8k as 16k    :", st.result.text[:40])
PY

SRC="$W/backend/scripts/asr_poc_sample/long_8lines.wav"
DST_WAV=$DST/long_8lines.wav
[ -f "$DST_WAV" ] || cp "$SRC" "$DST_WAV"
"$PY" "$P/sr_probe.py" "$MD" "$VAD" "$DST_WAV" 2>&1 | tail -6
