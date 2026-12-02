"""本地语音识别的引擎层：SenseVoice + Silero VAD。

**这个模块只做"音频数组 → 句级文本"，不认识上传、不认识开关、不碰网络。**
它由 `app/ingestion/asr_local.py`（父进程侧）通过子进程调用，也被
`scripts/asr_local_poc.py` 复用——**只有一份实现**，PoC 是它的薄壳。

为什么单独成模块而不留在 `asr.py` 里：

  - `asr.py` 是云端那条路（httpx + DashScope）。本地路径不该为了一个延迟 import
    让读者在同一个文件里跳两套完全不同的协议。
  - `sherpa_onnx` 只在 `Engine.load()` 里 import，所以**本模块可以无依赖 import**：
    线上没装 sherpa-onnx 时，`import app.ingestion.asr_engine` 不会炸，
    直到真的调用 `load()`。这是开关默认关的前提。

句级时间戳的口径（与云端一致，契约见 `app/contracts/source.py::AudioSentence`）：

  - `begin_ms` = 该句第一个 token 的起点（模型直接给出的值）。
  - `end_ms` = 下一句第一个 token 的起点；最后一句退化到 VAD 段尾。
    **end 是推导值，不是模型输出。** 中位误差 ±0.2 s、p90 1.41 s（实测）。
  - 超过 `_MAX_SENTENCE_CHARS` 的句子按 token 边界硬切，避免契约校验失败。

采样率：`Engine.transcribe` **只吃 16 kHz**。8 kHz 输入由调用方先
`resample_to_16k()`——k2-fsa 导出的 `silero_vad.onnx` 只支持 16 kHz
（Silero v4/v5 才同时支持 8k，见 https://k2-fsa.github.io/sherpa/onnx/vad/silero-vad.html）。
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field

# 句级切分的标点集合。SenseVoice 的 `use_itn=True` 会给出这几个标点，
# 所以句边界只需要看 token 本身，不需要额外的标点模型（ct-punc）。
_SENTENCE_END = "。！？；…!?;"
# AudioSentence.text 的契约上限（backend/app/contracts/source.py）。
_MAX_SENTENCE_CHARS = 500

# 引擎要求的采样率。改这个数字要同时改 VAD 的 window_size——见 `_new_vad`。
SAMPLE_RATE = 16000


@dataclass
class Sentence:
    """与 backend/app/contracts/source.py 的 AudioSentence 同形。"""

    text: str
    begin_ms: int
    end_ms: int

    def as_dict(self) -> dict:
        return {"text": self.text, "begin_ms": self.begin_ms, "end_ms": self.end_ms}


def split_sentences(
    tokens: list[str], timestamps: list[float], seg_start_s: float, seg_len_s: float
) -> list[Sentence]:
    """把「逐 token 起点时间戳」切成句级区间。

    `tokens` / `timestamps` 都是**段内相对秒**（sherpa-onnx 的 `result.timestamps`
    就是相对这次解码输入起点的），本函数负责加上 `seg_start_s` 变成整段录音偏移。

    - `begin_ms` = 该句第一个 token 的起点（模型直接给出的值）。
    - `end_ms` = 下一句第一个 token 的起点；最后一句退化到 VAD 段尾。
      **end 是推导值，不是模型输出**——报告里要这么写。
    - 超过 `_MAX_SENTENCE_CHARS` 的句子按 token 边界硬切，避免契约校验失败。

    **硬切的单位是"字"不是"token"**：下游 `AudioSentence.text` 是
    `Field(min_length=1, max_length=500)`，那个 500 数的是**字符**；而 SenseVoice 的
    token 是 BPE 子词，一个 token 常常 3–5 个字符。按 token 数切过一次，`len(cur)`
    看着只有 500，拼出来 2496 个字符，构造 `AudioSentence` 当场 `ValidationError`，
    整份录音 500。所以这里逐 token 累加 `len(tok)`，budget 到顶就切。
    """
    if not tokens:
        return []
    # 段尾（相对）作为最后一句 end 的兜底。
    stamps = list(timestamps) + [seg_len_s]
    out: list[Sentence] = []
    cur: list[tuple[str, float]] = []

    def emit(part: list[tuple[str, float]], end_s: float) -> None:
        start_s = part[0][1]
        if end_s <= start_s:  # 时间戳偶尔不单调，退化成至少 1 个 token 的跨度
            end_s = start_s
        out.append(Sentence(
            text="".join(t for t, _ in part),
            begin_ms=int(round((seg_start_s + start_s) * 1000)),
            end_ms=int(round((seg_start_s + end_s) * 1000)),
        ))

    def flush(next_start: float) -> None:
        nonlocal cur
        if not cur:
            return
        while cur:
            # 按**字符预算**贪心取一段：`_MAX_SENTENCE_CHARS` 与契约里
            # `AudioSentence.text` 的 max_length 是同一个数，单位也必须是同一个。
            head: list[tuple[str, float]] = []
            chars = 0
            for tok, ts in cur:
                if head and chars + len(tok) > _MAX_SENTENCE_CHARS:
                    break
                head.append((tok, ts))
                chars += len(tok)
            if not head:  # 单个 token 就超限：至少吐一个，否则死循环
                head = cur[:1]
            cur = cur[len(head):]
            # 切出来的中间段：end = 下一段的起点；**最后一段**才用外界给的
            # `next_start`（下一句首个 token 的起点，句尾退化到 VAD 段尾）。
            emit(head, cur[0][1] if cur else next_start)

    for idx, tok in enumerate(tokens):
        cur.append((tok, stamps[idx]))
        if tok and tok[-1] in _SENTENCE_END:
            flush(stamps[idx + 1])
    flush(seg_len_s)
    # VAD 段内只有一句、且末 token 不是标点时，末句仍然是一条合法句。
    return [s for s in out if s.text.strip()]


def pcm_to_float(pcm: bytes) -> "object":
    """16 bit 小端 PCM → float32 单声道，量程 [-1, 1)。

    **不用 soundfile**：生产路径只收 16 kHz / 16 bit / PCM 的 WAV
    （`asr.py::_decode_wav` 已经把其余格式拒掉了），所以 `numpy.frombuffer`
    就够，省掉一个只在 PoC 里需要的可选依赖。
    """
    import numpy as np

    samples = np.frombuffer(pcm, dtype="<i2")
    return samples.astype("float32") / 32768.0


def resample_to_16k(audio: "object", rate: int) -> "object":
    """把 8 kHz 音频线性插值到 16 kHz。

    **只在 rate == 8000 时用**，不写通用重采样：本项目只接受
    `SUPPORTED_RATES = (8000, 16000)`，多一种插值方案就多一处"看起来对、
    实际相位错"的代码。8k→16k 是整数倍，`np.interp` 无混叠问题。

    时间戳口径：调用方在 16 kHz 上算完再除以 2 回到原始毫秒——插值不改变
    "第几秒"这个物理量。
    """
    import numpy as np

    if rate == SAMPLE_RATE:
        return audio
    if rate != 8000:
        raise ValueError(f"只支持 8000 / 16000 Hz，拿到 {rate}")
    old = np.arange(len(audio), dtype="float32") / rate
    new = np.arange(int(len(audio) * 2), dtype="float32") / SAMPLE_RATE
    return np.interp(new, old, audio).astype("float32")


def rss_mb() -> tuple[float, float] | None:
    """(当前, 峰值) RSS，单位 MB；非 Linux 返回 None。

    Linux 读 `/proc/self/status` 的 `VmRSS` / `VmHWM`。**故意不写 Windows 分支**：
    生产只跑 Linux，而 `ctypes.wintypes` 在 Linux 上 import 就失败——那会把这个
    模块变成"只能在 Windows 加载"，与本模块存在的理由正相反。
    """
    try:
        cur = peak = 0.0
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    cur = int(line.split()[1]) / 1024
                elif line.startswith("VmHWM:"):
                    peak = int(line.split()[1]) / 1024
        return round(cur, 1), round(peak, 1)
    except (OSError, ValueError, IndexError):
        return None


@dataclass
class Engine:
    """SenseVoice + Silero VAD。加载一次，之后多线程复用（sherpa-onnx 的
    OfflineRecognizer 内部是 C++ 的，`create_stream` 每次独立，可以跨线程）。"""

    model_dir: str
    vad_model: str
    threads: int = 2
    # VAD 停顿阈值。0.5s 会把一句之内的换气/停顿也切开，导致句级边界多出
    # 一段（实测 8 句音频被切成 9 段，多出的那段让边界误差出现 3.456s 离群）。
    # 1.2s 能把 8 句重新对齐成 8 段，见报告第 3 节。
    min_silence_s: float = 1.2
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _rec: object | None = field(default=None, repr=False)
    _vad: object | None = field(default=None, repr=False)
    load_seconds: float = 0.0

    def load(self) -> None:
        try:
            import sherpa_onnx
        except ImportError as exc:  # 可选依赖：本地 ASR 才要，不在 requirements.txt
            raise ImportError(
                "需要 sherpa_onnx（pip install sherpa-onnx）；"
                "线上用 deploy/install.sh --with-local-asr") from exc

        t0 = time.perf_counter()
        self._rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=os.path.join(self.model_dir, "model.int8.onnx"),
            tokens=os.path.join(self.model_dir, "tokens.txt"),
            num_threads=self.threads,
            use_itn=True,
            # `auto` 而不是 `zh`：这个模型（sense-voice int8 2024-07-17）本身是
            # zh-en-ja-ko-yue 五语种，钉死 `zh` 会让英文/日文段落按中文解码——
            # 现象是"识别出一串相近发音的汉字"，而不是报错。可在部署时用
            # `MINDMAP_ASR_LANGUAGE` 钉回来（线上只收中文时钉 `zh` 略快）。
            language=os.getenv("MINDMAP_ASR_LANGUAGE", "auto").strip() or "auto",
            provider="cpu",
        )
        self._vad = self._new_vad()
        self.load_seconds = round(time.perf_counter() - t0, 3)

    def _new_vad(self):
        """每次请求新建一个 VAD。

        `VoiceActivityDetector` 是有状态的：`segment.start` 是**自 detector 创建
        以来**的采样数，跨请求复用会让第二段音频的时间戳直接偏移第一段的总时长
        （实测第二个请求返回 `begin_ms: 8578`，而音频只有 4.36 秒）。重建
        detector 是唯一能把它归零的公开手段，代价见报告里的 VAD 建立耗时。
        """
        try:
            import sherpa_onnx
        except ImportError as exc:  # 可选依赖：本地 ASR 才要，不在 requirements.txt
            raise ImportError("需要 sherpa_onnx（pip install sherpa-onnx）") from exc

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad = sherpa_onnx.SileroVadModelConfig(
            model=self.vad_model,
            threshold=0.5,
            min_silence_duration=self.min_silence_s,
            min_speech_duration=0.25,
            max_speech_duration=20,  # 单段上限；超过就强制断开，避免大段解码退化
            window_size=512,         # 16 kHz 的合法窗口是 512 / 1024 / 1536
        )
        cfg.sample_rate = SAMPLE_RATE
        return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=600)

    def _segments(self, audio) -> list[tuple[float, object]]:
        import numpy as np

        vad = self._new_vad()
        segs: list[tuple[float, object]] = []
        for i in range(0, len(audio), 512):
            vad.accept_waveform(audio[i:i + 512])
            while not vad.empty():
                s = vad.front
                segs.append((s.start / SAMPLE_RATE, np.array(s.samples, dtype="float32")))
                vad.pop()
        vad.flush()
        while not vad.empty():
            s = vad.front
            segs.append((s.start / SAMPLE_RATE, np.array(s.samples, dtype="float32")))
            vad.pop()
        return segs

    def transcribe(self, audio, sample_rate: int = SAMPLE_RATE) -> dict:
        """返回 {"text", "sentences", "timings"}；sentences 对齐 AudioSentence。"""

        if sample_rate != SAMPLE_RATE:
            raise ValueError(
                f"只支持 {SAMPLE_RATE} Hz 输入，拿到 {sample_rate}；"
                "8 kHz 请先调 resample_to_16k()")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        audio = audio.astype("float32", copy=False)
        duration = len(audio) / SAMPLE_RATE

        t0 = time.perf_counter()
        # 串行的是**识别器**（`create_stream` / `decode_stream`），不是 VAD：`_segments`
        # 每次请求都 `_new_vad()` 自己建一个，VAD 的状态根本不跨请求（见那里的注释）。
        # 早先的注释写成"VAD 的状态是共享的"、锁又只包住 `_segments`，正好把真正共用
        # 的 `self._rec` 留在了锁外——一条注释和一行代码各自都对，合起来是反的。
        # 保留锁而不是删掉：`OfflineRecognizer` 内部虽以 per-stream 为主，但
        # sherpa-onnx 没有为跨线程并发 `create_stream` 出过保证，而 2C2G 上本来
        # 也只跑一条请求（`asr_local.AsrSession` 的锁），这把锁的代价接近零。
        with self._lock:
            segs = self._segments(audio)
            vad_seconds = time.perf_counter() - t0

            t0 = time.perf_counter()
            sentences: list[Sentence] = []
            for seg_start, samples in segs:
                st = self._rec.create_stream()
                st.accept_waveform(SAMPLE_RATE, samples)
                self._rec.decode_stream(st)
                res = st.result
                sentences.extend(
                    split_sentences(
                        list(res.tokens), list(res.timestamps), seg_start,
                        len(samples) / SAMPLE_RATE,
                    )
                )
            asr_seconds = time.perf_counter() - t0

        return {
            "text": "".join(s.text for s in sentences),
            "sentences": [s.as_dict() for s in sentences],
            "timings": {
                "audio_seconds": round(duration, 3),
                "vad_seconds": round(vad_seconds, 3),
                "asr_seconds": round(asr_seconds, 3),
                "rtf_excluding_load": round(
                    (vad_seconds + asr_seconds) / max(duration, 1e-9), 4),
                "n_vad_segments": len(segs),
            },
        }
