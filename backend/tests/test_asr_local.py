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
import random
import struct
import sys
from pathlib import Path

import pytest

from app.ingestion import asr, asr_local
from app.ingestion.asr import AsrError, transcribe_audio
from app.ingestion.asr_local import (
    ENVELOPE_CORRELATION,
    OVERLAP_RATIO,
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
    """降混必须把幅度拉回来，否则一半音量会骗过 VAD（A/B 实测只识别出 2/9 句）。"""
    left = tone(100, amplitude=12000)
    right = silence(100)
    mixed = _downmix(left, right)
    values = array.array("h")
    values.frombytes(mixed)
    assert max(abs(v) for v in values) > 20000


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
