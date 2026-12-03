"""本地 ASR sidecar 的最小可跑验证（sherpa-onnx + SenseVoice + Silero VAD）。

**这不是生产代码**，只是用来回答 `docs/RESEARCH-ASR-LOCAL.md` 里那三个硬需求的
一次性验证：句级时间戳、2C2G 上能吃长音频、中文准确率。

引擎本身**已经搬进 `app/ingestion/asr_engine.py`**（第 1 步，见
`docs/ASR-LOCAL-ROLLOUT.md`）。本脚本现在只有三层薄壳：本机专用的 WAV 解码
（`soundfile`，生产那侧用 `asr.py::_decode_wav`）、一个 HTTP 服务、一个 CLI。
**引擎逻辑只有一份**——改句级切分或 VAD 参数请改 `asr_engine.py`，改这里等于
改了个没人读的副本。

为什么是 VAD 切分 + SenseVoice：

  - SenseVoice 裸模型（int8）一次解码整段输入时，`result.timestamps` 是**逐 token
    的起点秒**（中文即逐字），但**没有句子边界**：324 秒整段解码 CER 11.6%，
    而且会在长输入上丢字（见报告第 3 节的实测表）。
  - 加一层 Silero VAD 先把音频切成"有人说话的段"，逐段解码后再把每段的
    起始时间加回去，CER 降到 0.3% 量级，且天然得到段级的 begin_ms/end_ms。
    这正是 `backend/app/contracts/source.py` 的 `AudioSentence` 要的形状。
  - 句级边界从**标点**（逐 token 时间戳 + 标点 token）切出来，`end_ms` 用
    "下一句第一个 token 的起点"推出来——**模型只给 token 起点，end 是推导值**，
    报告里必须如实标这一点。

用法：

    # 一次性转写一个文件，打印 AudioSentence 形状的 JSON + 实测耗时/内存
    python scripts/asr_local_poc.py --audio sample.wav

    # 起一个本地 HTTP 服务（对齐 OpenAI /v1/audio/transcriptions 的请求形状，
    # 但响应是 AudioSentence 而不是 OpenAI 的 segments）
    python scripts/asr_local_poc.py --serve --port 8791
    curl -X POST --data-binary @sample.wav \
         -H 'Content-Type: audio/wav' http://127.0.0.1:8791/transcribe

    # 只体检模型与依赖，不转写
    python scripts/asr_local_poc.py --check

依赖（**不在** `backend/requirements.txt` 里，故意不装进线上 venv）：

    pip install sherpa-onnx soundfile numpy

模型（Apache-2.0，约 228MB int8 + 0.6MB VAD）：

    https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/
      sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2
      silero_vad.onnx   （在 sherpa-onnx 同一 release 的 asr-models 前缀下）

目录用 `--model-dir` 或 `ASR_MODEL_DIR` 指定，脚本只认这两个文件名：
`model.int8.onnx`、`tokens.txt`（VAD 用 `--vad-model`，默认找同级 `silero_vad.onnx`）。

实测环境（这一节必须读，否则会误以为 worktree 里跑过）：

本文件里的数字**不是在 worktree 的 `backend/.venv` 里跑的**。那个 venv 里没有
`sherpa_onnx`——它是线上 FastAPI/docling 的环境，本任务的约束是"不往线上 venv
装新依赖"，所以依赖与模型都放在 worktree **之外**的两处目录：

    F:\\RPeGio\\Python_Project\\_asr_poc_venv\\Scripts\\python.exe   # sherpa_onnx 2.0.2
    F:\\RPeGio\\Python_Project\\_asr_models\\                       # 模型（228MB，不进 git）

第 1 步之后还有一个新选择：`app/ingestion/asr_engine.py` 只依赖 numpy + sherpa_onnx，
所以也可以直接用线上那个 venv 跑（只要装了 sherpa-onnx）。

**测试音频已经在仓库里**了：`backend/scripts/asr_poc_sample/`
（`long_8lines.wav` 54.4s 8 句 + `long_8lines_truth.json` 每句真实起止 + `transcript.txt`）。
这样 clone 下来只需要装依赖 + 下模型，不用自己造音频。

要复现（约 5 分钟，模型 228MB）：

    python -m venv _asr_poc_venv
    _asr_poc_venv\\Scripts\\pip install sherpa-onnx soundfile numpy
    # 下模型到 _asr_models\\（见上面两个 URL），解压
    _asr_poc_venv\\Scripts\\python.exe scripts/asr_local_poc.py \\
        --check --model-dir _asr_models/sherpa-onnx-sense-voice-... \\
        --vad-model _asr_models/silero_vad.onnx
    _asr_poc_venv\\Scripts\\python.exe scripts/asr_local_poc.py \\
        --audio scripts/asr_poc_sample/long_8lines.wav \\
        --model-dir _asr_models/sherpa-onnx-sense-voice-... \\
        --vad-model _asr_models/silero_vad.onnx --threads 2

测试音频是**本机合成**的（`System.Speech` + `Microsoft Huihui Desktop` zh-CN，
16kHz/16bit/mono），**不是真人录音**——参考文本来自合成时喂进去的自报文本，
不是人工转写。这对 CER 的可信度影响很大，报告第 8.3 节专门写了这个偏差。
"""
# requires-optional: sherpa_onnx, soundfile
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time

# 以 __file__ 为锚把 backend/ 塞进 sys.path：脚本可能从仓库根目录被调用
# （`python backend/scripts/asr_local_poc.py`），那时 `app` 不在路径上。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.ingestion.asr_engine import (  # noqa: E402 - 必须先补 sys.path
    SAMPLE_RATE,
    Engine,
    rss_mb,
)


def _require_optional_deps() -> None:
    """缺依赖时说清楚缺什么、装什么，然后 exit 2。

    `asr_engine` 自己也会抛 `ImportError`，但那条消息在 traceback 中间，读者得
    往下翻才知道"这是缺包不是代码坏"。这里在入口处先问一遍，按 AGENTS.md 的
    探针规矩 exit 2（**不是 0**：exit 0 在终端上与"跑过了、没异常"没有区别）。

    写法是三条字面 `try: import`，不是 `importlib.import_module`——`--gate` 的
    `deps` 档用 AST 找 `try` 里的 import 语句，动态导入它看不见，那三条
    `# requires-optional:` 就会被判成过期声明。
    """
    missing: list[str] = []
    try:
        import sherpa_onnx  # noqa: F401 - 只为探测可导入性
    except ImportError:
        missing.append("sherpa_onnx（pip install sherpa-onnx）")
    try:
        import soundfile  # noqa: F401
    except ImportError:
        missing.append("soundfile（pip install soundfile）")
    try:
        import numpy  # noqa: F401
    except ImportError:
        missing.append("numpy（pip install numpy）")
    if missing:
        print("这个脚本要的可选依赖没装齐：\n  " + "\n  ".join(missing), file=sys.stderr)
        raise SystemExit(2)


def read_wav_bytes(raw: bytes) -> tuple[object, int, int]:
    """(float32 单声道, sample_rate, channels)。

    **本机专用**：生产路径只收 16 kHz/16 bit/PCM 的 WAV，由 `asr.py::_decode_wav`
    校验；PoC 要能读任意 WAV（含 24 bit、立体声、8 kHz），所以用 soundfile。
    """
    try:
        import soundfile as sf
    except ImportError as exc:  # 可选依赖：本地 ASR PoC 才要，不在 requirements.txt
        raise ImportError("需要 soundfile（pip install soundfile）") from exc

    audio, sr = sf.read(io.BytesIO(raw), dtype="float32")
    channels = 1 if audio.ndim == 1 else audio.shape[1]
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    return audio, sr, channels


def read_wav_file(path: str) -> tuple[object, int]:
    try:
        import soundfile as sf
    except ImportError as exc:  # 可选依赖：本地 ASR PoC 才要，不在 requirements.txt
        raise ImportError("需要 soundfile（pip install soundfile）") from exc

    audio, sr = sf.read(path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    return audio, sr


# --------------------------------------------------------------------------- HTTP

def _multipart_body(ctype: str, body: bytes) -> bytes:
    """极简 multipart 解析：取第一个文件的 payload。只为 PoC。"""
    marker = "boundary="
    pos = ctype.find(marker)
    if pos < 0:
        return body
    boundary = ctype[pos + len(marker):].split(";")[0].strip().strip('"').encode()
    sep = b"--" + boundary
    for part in body.split(sep):
        head_end = part.find(b"\r\n\r\n")
        if head_end < 0:
            continue
        head = part[:head_end].lower()
        if b"filename=" in head:
            payload = part[head_end + 4:]
            if payload.endswith(b"\r\n"):
                payload = payload[:-2]
            return payload
    return body


def serve(engine: Engine, port: int, host: str) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _json(self, code: int, payload: dict) -> None:
            blob = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

        def do_GET(self) -> None:  # noqa: N802 - http.server 的约定
            if self.path.rstrip("/") in ("/health", "/healthz"):
                self._json(200, {"ok": True, "load_seconds": engine.load_seconds,
                                 "rss_mb": rss_mb()})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.rstrip("/") not in ("/transcribe", "/v1/audio/transcriptions"):
                self._json(404, {"error": "not found"})
                return
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            ctype = self.headers.get("Content-Type", "")
            if ctype.startswith("multipart/form-data"):
                body = _multipart_body(ctype, body)
            if not body:
                self._json(400, {"error": "empty body"})
                return
            t0 = time.perf_counter()
            try:
                audio, sr, channels = read_wav_bytes(body)
            except Exception as exc:  # noqa: BLE001 - 请求体是用户数据
                self._json(400, {"error": f"cannot decode audio: {exc}"})
                return
            if sr != SAMPLE_RATE:
                self._json(400, {"error": f"only {SAMPLE_RATE} mono supported, got {sr}Hz"})
                return
            try:
                result = engine.transcribe(audio, sr)
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            result["wall_seconds"] = round(time.perf_counter() - t0, 3)
            result["channels"] = channels
            result["rss_mb"] = rss_mb()
            self._json(200, result)

    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"listening on http://{host}:{port}  (POST /transcribe)", flush=True)
    srv.serve_forever()


# --------------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="本地 ASR sidecar PoC（SenseVoice + VAD）")
    ap.add_argument("--model-dir", default=os.environ.get("ASR_MODEL_DIR", ""),
                    help="含 model.int8.onnx 与 tokens.txt 的目录")
    ap.add_argument("--vad-model", default=os.environ.get("ASR_VAD_MODEL", ""),
                    help="silero_vad.onnx 路径")
    ap.add_argument("--threads", type=int, default=2,
                    help="默认 2：真机 4 线程比 2 线程慢 2.2 倍（见报告第 6 节）")
    ap.add_argument("--min-silence", type=float, default=1.2,
                    help="VAD 判定一句结束所需的静音秒数；0.5 会把句内停顿切成两句")
    ap.add_argument("--audio", help="转写这个 wav，打印 JSON")
    ap.add_argument("--serve", action="store_true", help="起本地 HTTP 服务")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--check", action="store_true", help="只检查依赖与模型文件")
    args = ap.parse_args(argv)

    if not args.model_dir:
        ap.error("需要 --model-dir 或 ASR_MODEL_DIR")
    vad_model = args.vad_model or os.path.join(args.model_dir, "silero_vad.onnx")
    if not args.check:
        _require_optional_deps()

    if args.check:
        missing = [
            p for p in (
                os.path.join(args.model_dir, "model.int8.onnx"),
                os.path.join(args.model_dir, "tokens.txt"),
                vad_model,
            ) if not os.path.exists(p)
        ]
        deps = {}
        for mod in ("sherpa_onnx", "soundfile", "numpy"):
            try:
                __import__(mod)
                deps[mod] = "ok"
            except ImportError as exc:
                deps[mod] = f"missing ({exc})"
        print(json.dumps({"missing_files": missing, "deps": deps}, ensure_ascii=False))
        return 0 if not missing and all(v == "ok" for v in deps.values()) else 1
    engine = Engine(args.model_dir, vad_model, args.threads, args.min_silence)
    engine.load()
    print(json.dumps({"loaded": True, "load_seconds": engine.load_seconds,
                      "rss_mb": rss_mb()}, ensure_ascii=False), file=sys.stderr)

    if args.serve:
        serve(engine, args.port, args.host)
        return 0
    if not args.audio:
        ap.error("需要 --audio 或 --serve")
    audio, sr = read_wav_file(args.audio)
    if sr != SAMPLE_RATE:
        ap.error(f"{SAMPLE_RATE} Hz only, got {sr}Hz")
    result = engine.transcribe(audio, sr)
    result["rss_mb"] = rss_mb()
    result["load_seconds"] = engine.load_seconds
    result["source"] = args.audio
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
