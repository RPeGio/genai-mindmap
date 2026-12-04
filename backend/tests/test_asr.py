"""语音转写的边界行为。全部离线，不访问阿里云。"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.contracts.source import SourceKind
from app.ingestion import asr, asr_local
from app.ingestion.asr import AsrError, transcribe_audio
from app.ingestion.router import list_supported_formats
from app.ingestion.service import NotSupportedSource, parse_bytes

ENV = {"DASHSCOPE_API_KEY": "sk-test"}


def array_h(values) -> bytes:
    """Python 整数列表 → 16 bit 小端 PCM。"""
    import array

    return array.array("h", values).tobytes()


def make_wav(seconds=1.0, rate=16000, channels=1, width=2):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(b"\x00" * int(seconds * rate * channels * width))
    return buffer.getvalue()


#: 双声道素材用的两路波形。要真的不同（否则会被判成同一份内容、只发一次请求），
#: 但也不能是随机噪声——基线模块与当前模块必须喂同一份字节。
LEFT_TONE = [700, -900, 1200, -400] * 8000
RIGHT_TONE = [-300, 1500, -800, 200] * 8000


def stereo_wav(left, right):
    """把两路样本交叉成双声道 WAV。两路长度不等时按短的截。"""
    frames = min(len(left), len(right))
    interleaved = []
    for index in range(frames):
        interleaved.append(left[index])
        interleaved.append(right[index])
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(array_h(interleaved))
    return buffer.getvalue()


def body(text="识别结果", begin=100, end=900, usage=None):
    return {
        "output": {"output": {"sentence": {
            "text": text, "begin_time": begin, "end_time": end,
            "words": [{"text": text, "begin_time": begin, "end_time": end}],
        }}},
        "usage": usage or {"duration": 1, "input_tokens": 10, "output_tokens": 5},
    }


class FakeHttp:
    """按顺序吐出预设响应的 httpx.Client 替身。"""

    def __init__(self, bodies):
        self.bodies = list(bodies)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, json=None, headers=None):
        self.calls.append({"url": url, "payload": json, "headers": headers})
        data = self.bodies.pop(0) if self.bodies else body()
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = data
        return response


def run_with(bodies, wav):
    fake = FakeHttp(bodies)
    with patch.dict("os.environ", ENV, clear=False), \
         patch("app.ingestion.asr.httpx.Client", return_value=fake):
        source = transcribe_audio("录音.wav", wav)
    return source, fake


class WavSpecTest(unittest.TestCase):
    def test_accepts_16k_mono(self):
        pcm, rate, duration, channels = asr._decode_wav(make_wav(2.0))
        self.assertEqual(rate, 16000)
        self.assertEqual(channels, 1)
        self.assertAlmostEqual(duration, 2.0, places=2)

    def test_accepts_8k(self):
        self.assertEqual(asr._decode_wav(make_wav(1.0, rate=8000))[1], 8000)

    def test_accepts_stereo(self):
        self.assertEqual(asr._decode_wav(make_wav(1.0, channels=2))[3], 2)

    def test_rejects_three_channels(self):
        with self.assertRaises(AsrError) as ctx:
            asr._decode_wav(make_wav(1.0, channels=3))
        self.assertIn("声道", str(ctx.exception))

    def test_rejects_8bit(self):
        with self.assertRaises(AsrError):
            asr._decode_wav(make_wav(1.0, width=1))

    def test_rejects_22k(self):
        with self.assertRaises(AsrError):
            asr._decode_wav(make_wav(1.0, rate=22050))

    def test_rejects_non_wav(self):
        with self.assertRaises(AsrError):
            asr._decode_wav(b"not a wav")


class SliceTest(unittest.TestCase):
    def test_300s_stays_single(self):
        self.assertEqual(len(asr._split(b"\x00" * (300 * 16000 * 2), 16000)), 1)

    def test_301s_becomes_two(self):
        self.assertEqual(len(asr._split(b"\x00" * (301 * 16000 * 2), 16000)), 2)

    def test_pieces_are_valid_wav(self):
        pieces = asr._split(b"\x00" * (301 * 16000 * 2), 16000)
        for piece in pieces:
            with wave.open(io.BytesIO(piece), "rb") as handle:
                self.assertEqual(handle.getframerate(), 16000)
                self.assertEqual(handle.getnchannels(), 1)


class SentenceParseTest(unittest.TestCase):
    """实测响应多包了一层 output.output，官方示例是 output.sentence。"""

    def test_nested_form(self):
        self.assertEqual(asr._parse_sentence(body("甲"))["text"], "甲")

    def test_flat_form(self):
        flat = {"output": {"sentence": {"text": "乙"}}}
        self.assertEqual(asr._parse_sentence(flat)["text"], "乙")

    def test_missing_form(self):
        self.assertEqual(asr._parse_sentence({"output": {}}), {})


class ConfigTest(unittest.TestCase):
    def test_missing_key_names_the_variable(self):
        with patch.dict("os.environ", {}, clear=True), \
             self.assertRaises(AsrError) as ctx:
            transcribe_audio("a.wav", make_wav(1.0))
        self.assertIn("DASHSCOPE_API_KEY", str(ctx.exception))


class TranscribeTest(unittest.TestCase):
    def test_source_fields(self):
        source, _ = run_with([body("识别出来的话", 240, 8480)], make_wav(8.5))
        self.assertEqual(source.kind, SourceKind.audio)
        self.assertEqual(source.text, "识别出来的话")
        self.assertEqual(source.status, "parsed")
        self.assertAlmostEqual(source.duration_seconds, 8.5, places=1)

    def test_sentence_timestamps_are_recorded(self):
        source, _ = run_with([body("第一句", 240, 1200), body("第二句", 1300, 2000)],
                             make_wav(2.0))
        self.assertEqual(len(source.sentences), 1)
        self.assertEqual(source.sentences[0].begin_ms, 240)
        self.assertEqual(source.sentences[0].end_ms, 1200)

    def test_second_slice_timestamps_are_offset(self):
        """301 秒切两片时，第二片的时间必须加上第一片的时长。

        不偏移的话第二段所有时间都从 0 开始，节点会指回错误的位置。
        """
        source, fake = run_with([body("前段", 100, 900), body("后段", 100, 900)],
                                make_wav(301))
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(len(source.sentences), 2)
        self.assertEqual(source.sentences[0].begin_ms, 100)
        # 第二片偏移 300 秒
        self.assertEqual(source.sentences[1].begin_ms, 100 + 300_000)

    def test_request_shape(self):
        _, fake = run_with([body()], make_wav(1.0))
        call = fake.calls[0]
        self.assertEqual(call["payload"]["model"], "qwen-audio-3.1-asr-flash")
        self.assertEqual(call["headers"]["X-DashScope-SSE"], "disable")
        self.assertTrue(call["payload"]["input"]["messages"][0]["content"][0]
                        ["input_audio"]["data"].startswith("data:audio/wav;base64,"))

    def test_empty_text_is_an_error(self):
        with self.assertRaises(AsrError):
            run_with([body("   ", 0, 10)], make_wav(1.0))

    def test_http_error_becomes_asr_error(self):
        fake = MagicMock()
        fake.post.return_value.status_code = 400
        fake.post.return_value.json.return_value = {
            "code": "AUDIO_DURATION_TOO_LONG", "message": "audio too long"}
        with patch.dict("os.environ", ENV, clear=False), \
             patch("app.ingestion.asr.httpx.Client") as client_cls:
            client_cls.return_value.__enter__.return_value = fake
            with self.assertRaises(AsrError) as ctx:
                transcribe_audio("a.wav", make_wav(1.0))
        # 文案审计：供应商的 code/message 不再拼进上屏文案
        self.assertEqual(str(ctx.exception), "语音识别失败")
        self.assertNotIn("AUDIO_DURATION_TOO_LONG", str(ctx.exception))

    def test_network_error_becomes_asr_error(self):
        import httpx

        with patch.dict("os.environ", ENV, clear=False), \
             patch("app.ingestion.asr.httpx.Client") as client_cls:
            client_cls.return_value.__enter__.return_value.post.side_effect = \
                httpx.ReadTimeout("timed out")
            with self.assertRaises(AsrError) as ctx:
                transcribe_audio("a.wav", make_wav(1.0))
        # 文案审计：网络错误与 HTTP 错误现在共用同一句可读文案
        self.assertEqual(str(ctx.exception), "语音识别失败")


class StereoTest(unittest.TestCase):
    def test_split_separates_channels(self):
        import array

        interleaved = array.array("h")
        for left, right in zip([1, 2, 3], [10, 20, 30]):
            interleaved.append(left)
            interleaved.append(right)
        got_left, got_right = asr._split_stereo(interleaved.tobytes())
        self.assertEqual(array.array("h", got_left).tolist(), [1, 2, 3])
        self.assertEqual(array.array("h", got_right).tolist(), [10, 20, 30])

    def test_nearly_identical_detects_upmix(self):
        import array

        same = array.array("h", [100, -200, 300] * 1000)
        self.assertTrue(asr._nearly_identical(same.tobytes(), same.tobytes()))
        different = array.array("h", same)
        different[0::2] = array.array("h", [900] * 1500)
        self.assertFalse(asr._nearly_identical(same.tobytes(), different.tobytes()))

    def test_nearly_identical_survives_per_lane_encoding_noise(self):
        """两路各带独立量化噪声时仍判"相同"。

        真实素材上栽过：AAC 把同一条音轨分别编码进左右声道，`|a-b| / |a|` 被
        量化噪声推到 0.10 上下（实测 0.085–0.116），旧判据阈值 0.01 于是把
        双单声道判成"两路不同内容"，白跑一趟双车道、耗时翻倍而 CER 不变。
        相关系数在同样的噪声下是 0.9935。
        """
        import random

        rng = random.Random(7)
        signal = [1000, -1800, 2200, -600, 0, 1400] * 500
        left = [value + rng.randint(-200, 200) for value in signal]
        right = [value + rng.randint(-200, 200) for value in signal]
        self.assertLess(asr._lane_similarity(
            array_h(left), array_h(right)), 1.0)   # 两路确实不是逐字节相同
        self.assertTrue(asr._nearly_identical(array_h(left), array_h(right)))

    def test_nearly_identical_rejects_single_mic_stereo(self):
        """同一条麦克风但左右确有差异的素材，相关系数 0.72，不该判相同。

        这类输入在本地路上会继续问重叠率，降混之后 CER 与双车道相同——但那是
        另一层判据的事；这里只钉住"别把有差异的两路当成复制品"。
        """
        import random

        rng = random.Random(11)
        left = [value + rng.randint(-300, 300) for value in [900, -1200, 1500] * 800]
        right = [value + rng.randint(-3000, 3000) for value in [900, -1200, 1500] * 800]
        self.assertFalse(asr._nearly_identical(array_h(left), array_h(right)))

    def test_nearly_identical_rejects_one_silent_lane(self):
        """一路静音一路有声，绝不能判"相同"。

        静音那路的方差是 0，相关系数的分母随之为 0。第一版实现在这里退化成
        返回 1.0，而 1.0 的后果是 `transcribe` 只留一路——"左声道铺底噪、
        右声道是主说话人"的输入会把内容整段丢掉。
        """
        loud = array_h([1200, -1500, 900] * 600)
        silent = array_h([0] * 1800)
        self.assertFalse(asr._nearly_identical(loud, silent))
        self.assertFalse(asr._nearly_identical(silent, loud))

    def test_nearly_identical_accepts_doubly_silent(self):
        """两路都静音算"相同"：没有内容可丢，也没必要跑两趟。"""
        silent = array_h([0] * 1800)
        self.assertTrue(asr._nearly_identical(silent, silent))

    def test_merge_identical_keeps_one(self):
        lane = {"text": "同一段话", "sentences": [], "usage": {}}
        self.assertEqual(asr._merge_lanes(lane, dict(lane))["text"], "同一段话")

    def test_merge_falls_back_to_non_empty(self):
        empty = {"text": "", "sentences": [], "usage": {}}
        full = {"text": "有内容", "sentences": [], "usage": {}}
        self.assertEqual(asr._merge_lanes(full, empty)["text"], "有内容")
        self.assertEqual(asr._merge_lanes(empty, full)["text"], "有内容")

    def test_merge_keeps_both_when_different(self):
        left = {"text": "会议决定周三评审", "sentences": [], "usage": {}}
        right = {"text": "思维导图是可视化方法", "sentences": [], "usage": {}}
        merged = asr._merge_lanes(left, right)["text"]
        self.assertIn("会议决定", merged)
        self.assertIn("思维导图", merged)

    def test_stereo_identical_uses_one_request(self):
        wav = make_wav(1.0, channels=2)   # 两路都是零，必然相同
        _, fake = run_with([body()], wav)
        self.assertEqual(len(fake.calls), 1)


class SwitchOffRegressionTest(unittest.TestCase):
    """开关关着时，输出必须与加开关之前那一版**逐字段相同**。

    仓库约定（AGENTS.md）：改开关要拿 `git show <基线>:path` 载旧模块跑同一批输入
    做逐字节比对，而不是"测试还绿"——绿只说明没覆盖到的地方没被碰到。
    CI 已配 `fetch-depth: 0`，基线可达。
    """

    #: 本地 ASR 那串改动之前的提交（`docs: 本地 ASR 接线计划`）。
    BASELINE_REV = "8d49194"

    @classmethod
    def _load_baseline(cls):
        """把基线版本的 `asr.py` 载成模块。读不到就让用例红，不 skip。"""
        repo = Path(__file__).resolve().parents[2]
        completed = subprocess.run(
            ["git", "show", f"{cls.BASELINE_REV}:backend/app/ingestion/asr.py"],
            cwd=repo, capture_output=True, text=True, encoding="utf-8",
        )
        if completed.returncode != 0:
            raise AssertionError(
                f"读不到基线 {cls.BASELINE_REV} 的 asr.py，这条用例不能判："
                f"{completed.stderr.strip()}；CI 需要 actions/checkout 的 fetch-depth: 0")
        name = f"baseline_asr_{cls.BASELINE_REV}"
        if name in sys.modules:
            return sys.modules[name]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"_{name}.py"
            path.write_text(completed.stdout, encoding="utf-8")
            spec = importlib.util.spec_from_file_location(name, path)
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(name, None)
                raise
        return module

    def test_switch_off_is_byte_identical(self):
        baseline = self._load_baseline()
        self.assertFalse(hasattr(baseline, "local_enabled"),
                         "基线里不该有开关，比对才有意义")

        cases = {
            "单声道": (make_wav(2.0, channels=1), [body("会议决定周三评审")]),
            "双声道两路不同": (stereo_wav(left=LEFT_TONE, right=RIGHT_TONE),
                        [body("左路"), body("右路")]),
            "双声道两路相同": (stereo_wav(left=LEFT_TONE, right=LEFT_TONE),
                        [body("同一路")]),
            "两段切片": (make_wav(6.0, channels=1), [body("前半"), body("后半")]),
        }
        for label, (wav, bodies) in cases.items():
            with self.subTest(case=label):
                old_source, old_calls = self._run(baseline, bodies, wav)
                new_source, new_calls = self._run(asr, bodies, wav)
                # `id` 是每次现生成的 uuid4（contracts/source.py:232），逐字段比
                # 之前先摘掉——它不是这条用例要守的东西，留着只会让人以为差在别处。
                self.assertEqual(self._comparable(old_source),
                                 self._comparable(new_source),
                                 f"{label}：Source 形状变了")
                self.assertEqual(
                    [call["payload"] for call in old_calls],
                    [call["payload"] for call in new_calls],
                    f"{label}：发给云端的请求变了")

    @staticmethod
    def _comparable(source):
        dump = source.model_dump()
        dump.pop("id", None)
        return json.dumps(dump, ensure_ascii=False, sort_keys=True)

    def _run(self, module, bodies, wav):
        """用给定模块跑一次 transcribe_audio，返回 (Source, 请求列表)。"""
        fake = FakeHttp(bodies)
        with patch.dict("os.environ", ENV, clear=False), \
             patch.object(module, "httpx") as httpx_module:
            httpx_module.Client.return_value = fake
            source = module.transcribe_audio("录音.wav", wav)
        return source, fake.calls


class ServiceBranchTest(unittest.TestCase):
    def test_asr_error_becomes_not_supported(self):
        with patch("app.ingestion.service.transcribe_audio",
                   side_effect=AsrError("缺少 DASHSCOPE_API_KEY")):
            with self.assertRaises(NotSupportedSource) as ctx:
                parse_bytes(SourceKind.audio, "a.wav", make_wav(1))
        self.assertIn("DASHSCOPE_API_KEY", str(ctx.exception))

    def test_formats_lists_audio(self):
        data = list_supported_formats()
        self.assertIn(".wav", data["audio"])
        self.assertGreater(data["maxAudioBytes"], data["maxUploadBytes"])


class SplitSentencesTest(unittest.TestCase):
    """`asr_engine.split_sentences` 的硬切必须按**字符**而不是 token 数。

    这里一条用例都没有过，而它是真炸过的形态：SenseVoice 的 token 是 BPE 子词，
    499 个 `" word"` 拼出来 2495 个字符，`AudioSentence.text` 的 `max_length=500`
    当场 `ValidationError`——整份录音 500，而错误发生在最末尾的构造上，日志里
    只看得到"契约校验失败"，看不出是哪一段文本。
    """

    def _split(self, tokens, stamps=None, seg_len=None):
        from app.ingestion.asr_engine import split_sentences

        stamps = stamps if stamps is not None else [i * 0.05 for i in range(len(tokens))]
        seg_len = seg_len if seg_len is not None else (max(stamps) + 0.5 if stamps else 0.0)
        return split_sentences(tokens, stamps, 0.0, seg_len)

    def test_long_sentence_is_split_by_characters_not_tokens(self):
        from app.contracts.source import AudioSentence

        tokens = [" word"] * 499 + ["."]
        out = self._split(tokens)
        self.assertGreater(len(out), 1)
        for sentence in out:
            self.assertLessEqual(len(sentence.text), 500)
            # 逐条过一遍真实契约：这才是下游会做的事。
            AudioSentence(text=sentence.text, begin_ms=sentence.begin_ms,
                          end_ms=sentence.end_ms)

    def test_split_keeps_every_character(self):
        """切分不许吞字：拼回去必须与原文逐字节相等。"""
        tokens = [" word"] * 499 + ["."]
        out = self._split(tokens)
        self.assertEqual("".join(s.text for s in out), "".join(tokens))

    def test_split_timeline_is_monotonic_and_continuous(self):
        tokens = [" word"] * 120 + ["."]
        out = self._split(tokens)
        self.assertGreater(len(out), 1)
        for prev, cur in zip(out, out[1:]):
            self.assertLessEqual(prev.end_ms, cur.begin_ms)

    def test_single_oversized_token_does_not_hang(self):
        """一个 token 自己就超预算时至少吐一条，否则 `flush` 死循环。"""
        out = self._split(["x" * 1200])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].text, "x" * 1200)

    def test_short_sentence_is_untouched(self):
        out = self._split(["你好。"], stamps=[0.0], seg_len=1.0)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].text, "你好。")
        self.assertEqual((out[0].begin_ms, out[0].end_ms), (0, 1000))

    def test_empty_tokens_yield_nothing(self):
        self.assertEqual(self._split([]), [])


class ModelLayoutTest(unittest.TestCase):
    """模型目录的两种布局都要认。

    这是 PR#36 里的 P0：`fetch-asr-models.sh` 把识别器解到
    `<root>/sherpa-onnx-sense-voice-…/`、VAD 放在 `<root>/silero_vad.onnx`，而
    代码默认是 `<root>/sense-voice` 且把 VAD 拼进识别器目录——于是"按文档装完"
    的机器 `/api/health` 恒为 `missing_dependency`。文档、env 模板、代码三处
    一致地错，只有那个脚本是对的。
    """

    def setUp(self):
        import tempfile

        self.root = Path(tempfile.mkdtemp())
        self._saved = (
            asr_local.DEFAULT_ASR_ROOT, asr_local.DEFAULT_MODEL_DIR,
            asr_local.DEFAULT_VAD_MODEL,
        )
        asr_local.DEFAULT_ASR_ROOT = str(self.root)
        asr_local.DEFAULT_MODEL_DIR = str(self.root / "sense-voice")
        asr_local.DEFAULT_VAD_MODEL = str(self.root / "silero_vad.onnx")
        os.environ.pop("MINDMAP_ASR_MODEL_DIR", None)
        os.environ.pop("MINDMAP_ASR_VAD_MODEL", None)

    def tearDown(self):
        import shutil

        (asr_local.DEFAULT_ASR_ROOT, asr_local.DEFAULT_MODEL_DIR,
         asr_local.DEFAULT_VAD_MODEL) = self._saved
        shutil.rmtree(self.root, ignore_errors=True)

    def _install(self, directory, *, vad_in_root=True):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "model.int8.onnx").write_bytes(b"")
        (directory / "tokens.txt").write_text("a 0\n", encoding="utf-8")
        if vad_in_root:
            (self.root / "silero_vad.onnx").write_bytes(b"")

    def test_default_layout_after_fetch(self):
        """脚本现在的产出：识别器在 sense-voice/，VAD 在根目录。"""
        self._install(self.root / "sense-voice")
        self.assertEqual(asr_local.model_dir(), str(self.root / "sense-voice"))
        self.assertEqual(asr_local.vad_model_path(), str(self.root / "silero_vad.onnx"))

    def test_legacy_versioned_bundle_is_still_found(self):
        """早期脚本解出来的版本化目录：已经装好的机器不必重下 228 MB。"""
        legacy = self.root / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
        self._install(legacy)
        self.assertEqual(asr_local.model_dir(), str(legacy))
        self.assertEqual(asr_local.vad_model_path(), str(self.root / "silero_vad.onnx"))

    def test_new_layout_wins_over_legacy(self):
        self._install(self.root / "sense-voice")
        self._install(self.root / "sherpa-onnx-sense-voice-old")
        self.assertEqual(asr_local.model_dir(), str(self.root / "sense-voice"))

    def test_explicit_env_points_only_there(self):
        """显式 override 不许被"猜"覆盖——运维手工挪过文件时我们不该自作聪明。"""
        self._install(self.root / "elswhere")
        os.environ["MINDMAP_ASR_MODEL_DIR"] = str(self.root / "elswhere")
        try:
            self.assertEqual(asr_local.model_dir(), str(self.root / "elswhere"))
        finally:
            os.environ.pop("MINDMAP_ASR_MODEL_DIR", None)

    def test_missing_reason_names_the_variable(self):
        """缺 VAD 时要说是 VAD、并指出该改哪个变量。

        只写"模型文件缺失"会让人去改 `MINDMAP_ASR_MODEL_DIR`——VAD 缺的时候改它
        没用，因为 VAD 在根目录。
        """
        self._install(self.root / "sense-voice", vad_in_root=False)
        reason = asr_local._missing_reason()
        self.assertIsNotNone(reason)
        self.assertIn("VAD", reason)
        self.assertIn("MINDMAP_ASR_VAD_MODEL", reason)
        self.assertNotIn("识别器", reason)


if __name__ == "__main__":
    unittest.main()
