"""本地 ASR 路径的测试（`MINDMAP_ASR_LOCAL=1`）。

**不和云端混在一个文件里**：`test_asr.py` 那 29 个用例的前提是"没有本地模型、
要走 HTTP"，本地这条的前提正相反。混在一起，每个用例都得先写一行关掉/打开
开关，读者也分不清哪条在测哪条路。

本文件不加载真模型（CI 上没有模型、也不该有）。凡是必须"真的跑一次转写"才能
判的，用替身顶替 `asr_local.session()`；凡是纯函数的（重叠判定、降混、插值、
合并）就直接测，那些才是回归时最容易悄悄变的东西。
"""
from __future__ import annotations

import array
import os
import random
import struct
import threading
import time

import pytest

from app.ingestion import asr, asr_local
from app.ingestion.asr import AsrError, transcribe_audio
from app.ingestion.asr_local import (
    ENVELOPE_CORRELATION,
    OVERLAP_RATIO,
    _SPEECH_ABS,
    _downmix,
    _envelope_similarity,
    _overlap_ratio,
    _resample_lane,
)

RATE = 16000
#: 与 ASR 引擎同源，只是不加载模型。
FRAME = 160


def make_wav(pcm: bytes, rate: int = RATE, channels: int = 1) -> bytes:
    """最小合法 WAV，与 `asr._decode_wav` 要的形状对齐。"""
    block_align = channels * 2
    byte_rate = rate * block_align
    data_size = len(pcm)
    return (
        b"RIFF" + struct.pack("<I", 36 + data_size) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, byte_rate, block_align, 16)
        + b"data" + struct.pack("<I", data_size) + pcm
    )


def tone(milliseconds: int, amplitude: int = 8000, rate: int = RATE,
         period: int = 80) -> bytes:
    """方波"语音"：够响、能过门限，且不依赖任何库。

    `period` 是半周期样本数（默认 80 → 100 Hz）。**必须是成块的方波，不能逐样本
    正负交替**：后者在 16 kHz 下正好是奈奎斯特，拆声道时左右两路会各拿到一条
    直流，`interleave` 造出来的"两路不同内容"就退化成两条常量，判定全部失真。
    """
    count = rate * milliseconds // 1000
    values = array.array(
        "h", [amplitude if (i // period) % 2 == 0 else -amplitude for i in range(count)]
    )
    return values.tobytes()


def silence(milliseconds: int, rate: int = RATE) -> bytes:
    count = rate * milliseconds // 1000
    return array.array("h", [0] * count).tobytes()


def interleave(left: bytes, right: bytes) -> bytes:
    a = array.array("h")
    b = array.array("h")
    a.frombytes(left)
    b.frombytes(right)
    out = array.array("h")
    for index in range(min(len(a), len(b))):
        out.append(a[index])
        out.append(b[index])
    return out.tobytes()


#: 音节节奏：响一段、停一段，响度也换着来。`_envelope_similarity` 看的是这条
#: 起伏线，纯音的包络是平的、会让它拒绝作答（`_ENVELOPE_MIN_VARIATION`）。
_SPEECH_PATTERN = ((120, 9000), (60, 0), (80, 4000), (50, 0), (140, 11000), (90, 0))


def speech_like(milliseconds: int, rate: int = RATE) -> bytes:
    """方波拼出的"有起伏的语音"：毛刺上是方波，包络上有停顿有重音。"""
    count = rate * milliseconds // 1000
    cycle = sum(span for span, _ in _SPEECH_PATTERN)
    values = array.array("h")
    for index in range(count):
        position = (index * 1000 // rate) % cycle
        amplitude = 0
        cursor = 0
        for span, level in _SPEECH_PATTERN:
            if position < cursor + span:
                amplitude = level
                break
            cursor += span
        values.append(amplitude if (index // 80) % 2 == 0 else -amplitude)
    return values.tobytes()


def gain_and_noise(pcm: bytes, gain: float, noise: float, seed: int) -> bytes:
    """缩放后叠一点独立噪声：模拟同一段音频被两路各自编码后的样子。

    噪声**跟信号幅度走**（`uniform(-noise, noise) * |value|`），不是固定幅度的
    白噪声。这是 AAC 在小码率下的真实形态：噪声随子带能量浮动，于是响度包络
    几乎不变、样本却对不上。固定幅度的噪声做不到这一点——它会把静音段也灌满，
    包络被抬平，测出来的就不是"编码噪声"了。

    `noise=0.3` 时样本相关仍有 0.97，`noise=1.5` 才掉到 0.46；后者才是
    `_nearly_identical` 判不掉、必须靠包络判据的那一档。
    """
    source = array.array("h")
    source.frombytes(pcm)
    rng = random.Random(seed)
    out = array.array("h")
    for value in source:
        mixed = value * gain + rng.uniform(-noise, noise) * abs(value)
        out.append(max(-32768, min(32767, int(mixed))))
    return out.tobytes()


# ---------------------------------------------------------------- 开关本身

def test_switch_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(asr.LOCAL_ENV, raising=False)
    assert asr.local_enabled() is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", "y", "t", " On "])
def test_switch_accepts_the_project_truthy_set(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(asr.LOCAL_ENV, value)
    assert asr.local_enabled() is True


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "", "  "])
def test_switch_rejects_everything_else(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(asr.LOCAL_ENV, value)
    assert asr.local_enabled() is False


def test_switch_off_never_touches_the_local_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """关着时 `asr_local.transcribe` 一次都不许被调到。

    这是"关闭时云端路径逐字节不变"那条判据的运行时版本：只要开关走到本地分支，
    云端就会少调一次 `_api_key()`，缺 key 的环境会从"立刻报错"变成"走本地"。
    """
    monkeypatch.delenv(asr.LOCAL_ENV, raising=False)

    def boom(*_args, **_kwargs):
        raise AssertionError("开关关着时不应该进本地路径")

    monkeypatch.setattr(asr_local, "transcribe", boom)
    with pytest.raises(AsrError):
        # 没有 key、又是合法 WAV：只用确认它没被转去本地就够，具体报什么不管。
        transcribe_audio("a.wav", make_wav(tone(200)))


# ------------------------------------------------------------ 开关打到本地

def test_switch_on_routes_to_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(asr.LOCAL_ENV, "1")
    captured: dict = {}

    def fake(filename, raw):
        captured["filename"] = filename
        captured["raw"] = raw
        return "SOURCE"

    monkeypatch.setattr(asr_local, "transcribe", fake)
    assert transcribe_audio("会议.wav", b"payload") == "SOURCE"
    assert captured == {"filename": "会议.wav", "raw": b"payload"}


def test_local_path_does_not_need_the_cloud_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """本地分支不该读 `DASHSCOPE_API_KEY`。"""
    monkeypatch.setenv(asr.LOCAL_ENV, "1")
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setattr(asr_local, "transcribe", lambda *_a: "SOURCE")
    assert transcribe_audio("a.wav", b"payload") == "SOURCE"


# ---------------------------------------------------------------- 纯函数

def test_overlap_ratio_is_zero_for_alternating_lanes() -> None:
    """一路响一路静：不该判成重叠，否则降混永远没机会用上。"""
    left = tone(300) + silence(300)
    right = silence(300) + tone(300)
    assert _overlap_ratio(left, right) < 0.01


def test_overlap_ratio_is_high_for_simultaneous_lanes() -> None:
    left = tone(400)
    right = tone(400)
    assert _overlap_ratio(left, right) > 0.9


def test_overlap_ratio_is_zero_when_both_are_silent() -> None:
    assert _overlap_ratio(silence(400), silence(400)) == 0.0


def test_overlap_ratio_tolerates_very_short_input() -> None:
    """不足一帧时不许除零。"""
    assert _overlap_ratio(b"\x00\x00", b"\x00\x00") == 0.0


def test_overlap_threshold_is_the_measured_gap() -> None:
    """门限必须落在 A/B 实测的两档之间（0% vs 59.5%）。

    写成断言而不是注释：这条数将来被人"顺手调大一点"时，那个改动会在
    这里红，而不是在两段真实录音的效果上悄悄变差。
    """
    assert 0.01 < OVERLAP_RATIO < 0.5


def test_downmix_keeps_the_peak_of_the_loud_lane() -> None:
    """降混必须把幅度拉回来，否则一半音量会骗过 VAD（A/B 实测只识别出 2/9 句）。

    断言的是"**不衰减**"而不是"拉到某个绝对高度"：`(a+b)/2` 把 12000 压成 6000，
    归一化该把它补回 12000 上下。上一版这里写的是 `> 20000`，那是把"峰值归一化
    无上限"这个 bug 固化成了规范——它连 ±5 的底噪都会拉到 30000，于是 VAD 把整段
    噪声当成人声。
    """
    left = tone(100, amplitude=12000)
    right = silence(100)
    mixed = _downmix(left, right)
    values = array.array("h")
    values.frombytes(mixed)
    peak = max(abs(v) for v in values)
    # 补回原幅度，且不许超过输入峰值太多（`_DOWNMIX_MAX_GAIN = 2` 只补那一半）。
    assert 11000 < peak <= 24000


def test_downmix_does_not_amplify_silence_into_speech() -> None:
    """底噪不许被峰值归一化放大到 VAD 的语音门限之上。

    实测过的失控形态：两路各 `randn*5`（峰值 ~20）→ 归一化放大 1500 倍 → 峰值
    30000，`_SPEECH_ABS=50` 的判据下整段都是"有人在说话"，转写结果是一堆幻觉。
    """
    import numpy as np

    rng = np.random.default_rng(0)
    noise = (rng.standard_normal(16000) * 5).astype("<i2").tobytes()
    values = np.frombuffer(_downmix(noise, noise), dtype="<i2")
    peak = int(np.abs(values).max())
    assert peak < _SPEECH_ABS, f"底噪被放大到 {peak}，VAD 会把它当人声"
    # 噪声两路近似无关，重叠率必须是 0——这一条同时钉住 `_SPEECH_ABS` 与增益上限。
    assert _overlap_ratio(_downmix(noise, noise), _downmix(noise, noise)) == 0.0


def test_downmix_clips_instead_of_wrapping() -> None:
    """两路都满幅时不许溢出成反相噪声。"""
    loud = array.array("h", [32000] * 100).tobytes()
    mixed = _downmix(loud, loud)
    values = array.array("h")
    values.frombytes(mixed)
    assert all(v > 0 for v in values)
    assert max(values) <= 32767


def test_downmix_handles_unequal_length() -> None:
    short = array.array("h", [100] * 10).tobytes()
    long_ = array.array("h", [100] * 40).tobytes()
    values = array.array("h")
    values.frombytes(_downmix(short, long_))
    assert len(values) == 10


# ------------------------------------------------------------ 8k → 16k

def test_resample_doubles_8k_to_16k() -> None:
    original = array.array("h", list(range(0, 1000, 10))).tobytes()
    upsampled, rate = _resample_lane(original, 8000)
    assert rate == 16000
    values = array.array("h")
    values.frombytes(upsampled)
    assert len(values) == 2 * 100


def test_resample_is_a_noop_at_16k() -> None:
    original = tone(50)
    assert _resample_lane(original, 16000) == (original, 16000)


def test_resample_refuses_unknown_rates() -> None:
    with pytest.raises(ValueError, match="8000"):
        _resample_lane(tone(10), 44100)


# ------------------------------------------------------------- 合并与输出

def test_local_transcribe_emits_a_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """端到端形状：WAV 进、`Source` 出，句子带毫秒时间戳。"""
    class FakeSession:
        def transcribe(self, pcm, rate, duration):
            return {"text": "你好世界", "sentences": [{"text": "你好世界",
                                                      "begin_ms": 0, "end_ms": 900}],
                    "timings": {"n_vad_segments": 1}}

    monkeypatch.setattr(asr_local, "session", lambda: FakeSession())
    source = asr_local.transcribe("会议.wav", make_wav(tone(500)))
    assert source.kind.value == "audio"
    assert source.filename == "会议.wav"
    assert source.text == "你好世界"
    assert [s.text for s in source.sentences] == ["你好世界"]
    assert source.duration_seconds == pytest.approx(0.5, abs=0.01)


def test_local_transcribe_rejects_empty_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型什么都没听出来时要报错，不能返回空正文（下游会长出一棵空树）。"""
    class FakeSession:
        def transcribe(self, pcm, rate, duration):
            return {"text": "  ", "sentences": [], "timings": {}}

    monkeypatch.setattr(asr_local, "session", lambda: FakeSession())
    with pytest.raises(AsrError, match="没有从音频里识别出语音内容"):
        asr_local.transcribe("a.wav", make_wav(tone(200)))


def test_stereo_identical_lanes_collapse_to_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """单麦被 upmix 成立体声时只跑一趟，别把同一句话听两遍。"""
    calls: list[int] = []

    class FakeSession:
        def transcribe(self, pcm, rate, duration):
            calls.append(len(pcm))
            return {"text": "同一句话", "sentences": [], "timings": {}}

    monkeypatch.setattr(asr_local, "session", lambda: FakeSession())
    mono = tone(400)
    source = asr_local.transcribe("a.wav", make_wav(interleave(mono, mono), channels=2))
    assert len(calls) == 1
    assert source.text == "同一句话"


def test_stereo_alternating_uses_downmix(monkeypatch: pytest.MonkeyPatch) -> None:
    """交替说话走降混：只跑一趟，且内容完整。"""
    calls: list[int] = []

    class FakeSession:
        def transcribe(self, pcm, rate, duration):
            calls.append(len(pcm))
            return {"text": "交替内容", "sentences": [], "timings": {}}

    monkeypatch.setattr(asr_local, "session", lambda: FakeSession())
    left = tone(200) + silence(200)
    right = silence(200) + tone(200)
    asr_local.transcribe("a.wav", make_wav(interleave(left, right), channels=2))
    assert len(calls) == 1


def test_stereo_overlapping_uses_two_lanes(monkeypatch: pytest.MonkeyPatch) -> None:
    """同时说话走双车道：跑两趟，两路文本都留下。

    这条是 `overlap` 场景的回归：降混在这条路上 CER 0.5–0.8，不能退回去。
    """
    calls: list[bytes] = []

    class FakeSession:
        def __init__(self) -> None:
            self.texts = ["左边的人在说今天要交付什么", "右边的人在说明天再讨论"]

        def transcribe(self, pcm, rate, duration):
            calls.append(pcm)
            return {"text": self.texts[len(calls) - 1], "sentences": [], "timings": {}}

    monkeypatch.setattr(asr_local, "session", FakeSession)
    # 两路必须**内容不同**（否则先被"单麦 upmix"那条判掉），但都要持续有声，
    # 这才是"两人同时说话"。
    left = tone(500, amplitude=8000, period=80)
    right = tone(500, amplitude=9000, period=60)
    source = asr_local.transcribe("a.wav", make_wav(interleave(left, right), channels=2))
    assert len(calls) == 2
    # 两段确实不同的内容都要留下：双人分轨里丢任何一路都是信息损失。
    assert "今天要交付" in source.text and "明天再讨论" in source.text


def test_envelope_similarity_separates_one_mic_from_two_people() -> None:
    """包络判据要能把"单麦双声道"和"两人分轨"分开。

    这条钉住的是真实素材上暴露的缺陷：单麦录音的左右两路各自被编码后，样本级
    相关只有 0.72，过不了 `_nearly_identical`，于是白跑一趟双车道。包络（响度
    起伏）对这同一个输入仍在 0.88 以上，而真正两人分轨的包络相关在 0.05 以下。
    """
    # 单麦：两路同一段起伏，只差编码噪声。
    voice = speech_like(600)
    left = gain_and_noise(voice, 1.0, 1.5, seed=7)
    right = gain_and_noise(voice, 0.97, 1.5, seed=9)
    # 这一档正是样本级判据管不了的：两路已经对不上了，但起伏还是同一条。
    assert asr._nearly_identical(left, right) is False  # noqa: SLF001
    assert _envelope_similarity(left, right) > ENVELOPE_CORRELATION

    # 两人分轨：左路先说、右路后说，响度起伏不同步。
    two_left = tone(300) + silence(300)
    two_right = silence(300) + tone(300, amplitude=9000)
    assert _envelope_similarity(two_left, two_right) < ENVELOPE_CORRELATION


def test_envelope_similarity_declines_on_flat_lanes() -> None:
    """稳态长音的包络是一条直线，相关系数是噪声，不许当作"同一条时间线"。"""
    flat = tone(500)
    assert _envelope_similarity(flat, tone(500, amplitude=9000)) == 0.0


def test_envelope_similarity_tolerates_very_short_input() -> None:
    """不足四帧判不出，必须退回重叠率判据，而不是断言"相同"。"""
    assert _envelope_similarity(b"\x00\x00", b"\x00\x00") == 0.0


def test_stereo_one_mic_with_encoding_noise_uses_downmix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实单麦立体声（左右各被编码过）必须降混，别白跑双车道。

    回归的是 `quality_bench_test_corpus(voiced)_5min` 那条素材：样本相关 0.7195
    过不了"逐字节近似"，重叠率恒为 1.0 又过不了交替判据，修之前会走双车道、
    花两倍时间换同一个 CER。
    """
    calls: list[int] = []
    texts = ["降混内容", "第二路"]

    class FakeSession:
        def transcribe(self, pcm, rate, duration):
            calls.append(len(pcm))
            return {"text": texts[len(calls) - 1], "sentences": [], "timings": {}}

    monkeypatch.setattr(asr_local, "session", lambda: FakeSession())
    voice = speech_like(600)
    left = gain_and_noise(voice, 1.0, 1.5, seed=7)
    right = gain_and_noise(voice, 0.97, 1.5, seed=9)
    source = asr_local.transcribe("a.wav", make_wav(interleave(left, right), channels=2))
    assert len(calls) == 1
    assert source.text == "降混内容"


def test_merge_uses_the_cloud_implementation() -> None:
    """合并必须复用 `asr._merge_lanes`，不能本地另写一份。"""
    merged = asr_local._merge_local(
        {"text": "左边", "sentences": [{"text": "左边", "begin_ms": 0, "end_ms": 10}],
         "usage": {}},
        {"text": "右边", "sentences": [{"text": "右边", "begin_ms": 0, "end_ms": 10}],
         "usage": {}},
    )
    assert "左边" in merged["text"] and "右边" in merged["text"]
    assert len(merged["sentences"]) == 2


# --------------------------------------------------- AsrSession 的生命周期
#
# 这一族用例在 PR#36 里一条都没有，而它盖的正是"只在线上才出现"的那几条路径：
# 子进程起不来、回复错位、回收线程撞上正在跑的请求。三条都读过代码，但没有任何
# 东西在改动时变红——所以这里用一个**假的子进程**把它们钉住，不依赖 sherpa-onnx。


class FakeProc:
    """`subprocess.Popen` 的最小替身：stdin 收行、stdout 回行、stderr 报事件。

    `block_stderr=True` 时 stderr 的 `readline` 在 `release()` 之前一直阻塞——用来复现
    "子进程在加载模型、一句话都不吐"那条路径。不这样做的话 `StringIO` 读完就 EOF，
    测出来的是"子进程退出了"，不是"子进程还活着但没就绪"。
    """

    def __init__(self, *, stderr_lines=(), replies=(), exit_code=None, block_stderr=False):
        import io

        self.stdin = io.StringIO()
        self.stdout = io.StringIO("\n".join(replies) + ("\n" if replies else ""))
        self._code = exit_code
        self._block = block_stderr
        self._release = threading.Event()
        self.stderr = _BlockingStderr(
            "\n".join(stderr_lines) + "\n" if stderr_lines else "", self) if block_stderr else io.StringIO(
            "\n".join(stderr_lines) + "\n")

    def release(self):
        self._release.set()

    def poll(self):
        return self._code

    def kill(self):
        self._code = -9

    def terminate(self):
        self._code = -15

    def wait(self, timeout=None):
        return self._code


class _BlockingStderr:
    """只在 `release()` 之后才 EOF 的 stderr：模拟"进程活着、只是不说话"。"""

    def __init__(self, payload: str, owner: FakeProc):
        import io

        self._inner = io.StringIO(payload)
        self._owner = owner

    def readline(self):
        line = self._inner.readline()
        if line:
            return line
        while not self._owner._release.is_set() and self._owner._code is None:
            time.sleep(0.01)
        return ""


def test_request_rejects_a_misaddressed_reply() -> None:
    """回复的 id 对不上就报错，不许把别人的结果当成自己的。

    父进程与子进程的行是 1:1 的；`id` 错位说明有一条迟到的回复混了进来（上一次
    超时的残留、或协议被改过）。那种情况下把它当本次结果返回，是**静默的错误
    数据**——比直接报错难查得多。
    """
    import json as _json

    session = asr_local.AsrSession()
    session._proc = FakeProc(replies=[_json.dumps({"id": "other", "ok": True, "text": "错"})])
    with pytest.raises(AsrError, match="回复错位"):
        session._request({"id": "want", "pcm_b64": ""}, timeout=2)


def test_request_accepts_the_matching_reply() -> None:
    import json as _json

    session = asr_local.AsrSession()
    session._proc = FakeProc(replies=[_json.dumps({"id": "want", "ok": True, "text": "对"})])
    reply = session._request({"id": "want", "pcm_b64": ""}, timeout=2)
    assert reply["text"] == "对"


def test_request_reads_the_captured_process_not_the_attribute() -> None:
    """读线程必须读**捕获的局部 `proc`**。

    超时之后 `_kill()` 会把 `self._proc` 置空、并关掉它的 stdout；旧实现里读线程
    读的是 `self._proc.stdout`，于是下一个请求刚 spawn 出来的新进程的 stdout 会被
    这条迟到线程抢走——两个请求的结果互相串。
    """
    import json as _json

    session = asr_local.AsrSession()
    stale = FakeProc(replies=[_json.dumps({"id": "want", "ok": True, "text": "旧"})])
    session._proc = stale
    session._request({"id": "want", "pcm_b64": ""}, timeout=2)
    # 换一个进程：如果上面那条线程读的是属性，它会来抢这个新进程的首行。
    session._proc = FakeProc(replies=[_json.dumps({"id": "want", "ok": True, "text": "新"})])
    assert session._request({"id": "want", "pcm_b64": ""}, timeout=2)["text"] == "新"


def test_spawn_times_out_when_child_never_reports_ready() -> None:
    """子进程一直不报 `ready` 时必须按 `READY_TIMEOUT` 放弃，不许永远阻塞。

    旧实现 `proc.stderr.readline()` 是阻塞读、`deadline` 只在两行之间判：子进程在
    加载模型时不吐日志，父进程就永久卡在第一次上传语音上。这里用只有一个 `starting`
    事件的假子进程复现，把 `READY_TIMEOUT` 压到 0.5 s。
    """
    import json as _json

    session = asr_local.AsrSession()
    saved_timeout = asr_local.READY_TIMEOUT
    saved_missing = asr_local._missing_reason

    def spawning(*_a, **_kw):
        return FakeProc(stderr_lines=[_json.dumps({"event": "starting"})],
                        exit_code=None, block_stderr=True)

    asr_local.READY_TIMEOUT = 0.5
    asr_local._missing_reason = lambda: None
    # `_spawn` 内部会真的 Popen；把它换掉，直接塞这个假进程。
    saved_popen = asr_local.subprocess.Popen
    asr_local.subprocess.Popen = spawning  # type: ignore[assignment]
    try:
        with pytest.raises(AsrError, match="没有就绪"):
            session._spawn()
    finally:
        asr_local.READY_TIMEOUT = saved_timeout
        asr_local._missing_reason = saved_missing
        asr_local.subprocess.Popen = saved_popen  # type: ignore[assignment]


def test_spawn_reports_missing_model_as_missing_not_as_failure() -> None:
    """退出码 4 要说"缺依赖"，不能报成"启动失败"——两者的修法完全不同。"""
    import json as _json

    session = asr_local.AsrSession()
    saved_missing = asr_local._missing_reason
    saved_popen = asr_local.subprocess.Popen
    asr_local._missing_reason = lambda: None  # 让它走到子进程那一步

    def spawning(*_a, **_kw):
        return FakeProc(stderr_lines=[_json.dumps({"event": "starting"})], exit_code=4)

    asr_local.subprocess.Popen = spawning  # type: ignore[assignment]
    try:
        with pytest.raises(AsrError, match="本地语音转写不可用"):
            session._spawn()
    finally:
        asr_local.subprocess.Popen = saved_popen  # type: ignore[assignment]
        asr_local._missing_reason = saved_missing


def test_reap_refuses_to_kill_a_busy_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_busy` 为真时不许回收。

    后台回收线程刚读到"空闲 121 s"、真正的请求就开始转写，接着 `_kill()` 掐掉正在
    跑的 `_request`——用户看到随机超时，且只在回收窗口撞上时出现。
    """
    session = asr_local.AsrSession()
    session._proc = FakeProc()
    session._last_used = 0.0            # 早该回收了
    session._busy = True                # 但有一个请求在跑
    session.reap_if_idle()
    assert session._proc is not None, "正在转写的会话被回收了"


def test_reap_kills_an_idle_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINDMAP_ASR_IDLE_SECONDS", "1")
    session = asr_local.AsrSession()
    session._proc = FakeProc()
    session._last_used = time.monotonic() - 10
    session.reap_if_idle()
    assert session._proc is None


def test_reap_is_skipped_when_idle_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """`MINDMAP_ASR_IDLE_SECONDS=0` = 永不退出（文档里那条"不推荐但支持"）。"""
    monkeypatch.setenv("MINDMAP_ASR_IDLE_SECONDS", "0")
    session = asr_local.AsrSession()
    session._proc = FakeProc()
    session._last_used = time.monotonic() - 10_000
    session.reap_if_idle()
    assert session._proc is not None


def test_status_is_off_when_the_switch_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINDMAP_ASR_LOCAL", "0")
    assert asr.local_enabled() is False
    assert asr_local.status() == "off"


def test_status_reports_missing_without_touching_the_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`status()` 只查文件与可导入性，**不建引擎**——健康检查不能把 363 MB 常驻起来。"""
    monkeypatch.setenv("MINDMAP_ASR_LOCAL", "1")
    monkeypatch.setattr(asr_local, "_missing_reason", lambda: "模型文件缺失：x")
    assert asr_local.status() == "missing_dependency"


def test_model_dir_env_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINDMAP_ASR_MODEL_DIR", "/custom/dir")
    assert asr_local.model_dir() == "/custom/dir"
    # VAD 不拼在 model_dir 下（它一直在根目录），显式给了 VAD 变量才改它。
    assert asr_local.vad_model_path() == asr_local.DEFAULT_VAD_MODEL
    monkeypatch.setenv("MINDMAP_ASR_VAD_MODEL", "/custom/dir/silero_vad.onnx")
    assert asr_local.vad_model_path() == "/custom/dir/silero_vad.onnx"


def test_vad_env_overrides_the_derived_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINDMAP_ASR_VAD_MODEL", "/custom/vad.onnx")
    assert asr_local.vad_model_path() == "/custom/vad.onnx"


# ------------------------------------------------------- 2b 子进程的环境与死因


def test_blas_threads_are_pinned_in_the_child_environment() -> None:
    """子进程必须拿到钉死的 BLAS 线程数，不能让它按核数开。

    2026-12-02 实测：24 核开发机上默认线程数 + `RLIMIT_AS 1200 MB` → onnxruntime
    里的 OpenBLAS 报 `Memory allocation still failed after 10 retries, giving up.`
    子进程 `ready` 之后立刻退出码 1，父进程只看到"提前退出"，第一反应是模型坏了。
    钉成 1 之后同一个请求 1.2 s 转完。
    """
    saved = {name: os.environ.get(name) for name in asr_local._THREAD_ENVS}
    try:
        env = asr_local._child_env()
        for name in asr_local._THREAD_ENVS:
            assert env[name] == str(asr_local.BLAS_THREADS), f"{name} 没有被钉住"
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_child_env_inherits_instead_of_replacing() -> None:
    """`env=` 传的是整份环境，所以父进程拿到的路径必须在里面。

    换成 `env={"OPENBLAS_NUM_THREADS": "1"}` 这种最小集合，子进程就找不到
    `PATH` 与 `LD_LIBRARY_PATH`，sherpa-onnx 的动态库加载会挂在一个和线程数
    毫无关系的地方。
    """
    monkeypatch_key = "MINDMAP_TEST_INHERIT_MARKER"
    os.environ[monkeypatch_key] = "keep-me"
    try:
        assert asr_local._child_env().get(monkeypatch_key) == "keep-me"
        assert "PATH" in asr_local._child_env()
    finally:
        os.environ.pop(monkeypatch_key, None)


def test_the_threads_argument_matches_the_pinned_count() -> None:
    """`--threads` 与 BLAS 线程数必须同源，否则改一个漏一个。"""
    import inspect

    source = inspect.getsource(asr_local.AsrSession._spawn)
    assert '"--threads", str(BLAS_THREADS)' in source


class _StagedStderr:
    """前几行立刻给，之后一直阻塞到 `release()`——用来把"ready 之后"钉成确定顺序。

    `io.StringIO` 太快：读线程可能在 `drained.set()` 之前就把最后一行也读完了，
    于是"ready 之后还记不记尾巴"这件事测不出来（旧代码上照样绿）。这里让第三行
    必须等主线程看到 ready 之后才放出来。
    """

    def __init__(self, early: list[str], late: str):
        self._early = list(early)
        self._late = late
        self._release = threading.Event()

    def release(self) -> None:
        self._release.set()

    def readline(self) -> str:
        if self._early:
            return self._early.pop(0)
        if not self._release.wait(timeout=5):
            return ""
        if self._late:
            line, self._late = self._late, ""
            return line
        return ""

    def close(self) -> None:  # `_kill()` 会关三个流
        pass


def test_the_stderr_tail_keeps_growing_after_ready() -> None:
    """`ready` 之后 stderr 仍要进尾巴。

    旧实现把"不再往队列堆"写成了"整段丢弃"，于是子进程在 `ready` 之后崩溃时，
    父进程手上只有 `starting`/`ready` 两行——真正的死因（实测是 OpenBLAS 那行）
    被吞掉，报出来的是"退出码 1"，看不出为什么。
    """
    import json as _json

    session = asr_local.AsrSession()
    saved_missing = asr_local._missing_reason
    saved_popen = asr_local.subprocess.Popen
    asr_local._missing_reason = lambda: None
    dead = "OpenBLAS error: Memory allocation still failed after 10 retries, giving up.\n"

    proc = FakeProc()
    staged = _StagedStderr(
        [_json.dumps({"event": "starting"}) + "\n",
         _json.dumps({"event": "ready", "load_seconds": 3.5}) + "\n"],
        dead)
    proc.stderr = staged

    asr_local.subprocess.Popen = lambda *_a, **_kw: proc  # type: ignore[assignment]
    try:
        session._proc = session._spawn()   # ready 已到，这一路算成功
        staged.release()                   # 现在才吐出那行死因
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if any("OpenBLAS" in line for line in session._stderr_tail):
                break
            time.sleep(0.01)
        assert any("OpenBLAS" in line for line in session._stderr_tail), \
            f"ready 之后的 stderr 没进尾巴：{session._stderr_tail}"

        # 子进程死了之后报错要把这行原话带出来。**`poll()` 第一次必须仍报"活着"**：
        # `_request` 开头拿它判要不要重新 `_spawn()`，而 `_spawn` 一进来就
        # `self._stderr_tail = []`——一上来就报死，测到的会是"重启清尾巴"，
        # 不是"死因没被记下来"。所以让它在真正的读取分支里才报退出码。
        import io

        calls = {"n": 0}
        real_poll = proc.poll

        def poll_after_the_first_probe():
            calls["n"] += 1
            return None if calls["n"] == 1 else 1

        proc.poll = poll_after_the_first_probe  # type: ignore[method-assign]
        proc.stdout = io.StringIO("")
        try:
            with pytest.raises(AsrError) as caught:
                session._request({"id": "x", "pcm_b64": ""}, timeout=2)
        finally:
            proc.poll = real_poll  # type: ignore[method-assign]
        assert "OpenBLAS" in str(caught.value), str(caught.value)
        assert "内存" in str(caught.value), str(caught.value)
    finally:
        asr_local.subprocess.Popen = saved_popen  # type: ignore[assignment]
        asr_local._missing_reason = saved_missing


def test_exit_hint_does_not_swallow_the_tail() -> None:
    """提示是**前置**的一句话，原始尾巴要原样留着。"""
    assert "内存" in asr_local._exit_hint(1)
    assert "MINDMAP_ASR_MIN_FREE_MB" in asr_local._exit_hint(3)
    assert "fetch-asr-models" in asr_local._exit_hint(4)
    assert asr_local._exit_hint(0) == ""
    assert asr_local._exit_hint(None) == ""
