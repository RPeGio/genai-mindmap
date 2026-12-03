"""本地 ASR 的父进程侧：一个懒加载、会自己退休的子进程。

**为什么不是每请求起一个进程**：加载 2.58 s 占 60 秒录音端到端 9.2 s 的 1/3
（`docs/ASR-2C2G-FEASIBILITY.md`）。每请求都付这笔钱等于白白让用户等三次加载。

**为什么不是进程内常驻**：识别器加载后 363 MB 是**常驻**的，而 ASR 是低频功能。
2C2G 上长期扣着这份内存，Docling 解析 PDF 时就会撞上限。

所以是 D 形态：懒加载 → 连续使用时复用 → 空闲 `MINDMAP_ASR_IDLE_SECONDS` 后退出。
三者合起来是"首次慢、之后快、不用时一分不占"。

与 `asr.py` 的关系：`transcribe_audio` 在开关打开时把请求交给本模块，**关闭时一行
都不走**。双声道的拆分、近似判定与合并直接复用 `asr.py` 里的实现——那三条判据
（`_nearly_identical` / `_merge_lanes`）是云端时代调出来的，本地复制一份只会让两条路
慢慢分叉。
"""
from __future__ import annotations

import atexit
import base64
import glob
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time

from app.contracts.source import AudioSentence, Source, SourceKind
from app.ingestion import asr
from app.ingestion.asr import AsrError

logger = logging.getLogger(__name__)

MODEL_DIR_ENV = "MINDMAP_ASR_MODEL_DIR"
VAD_MODEL_ENV = "MINDMAP_ASR_VAD_MODEL"
IDLE_ENV = "MINDMAP_ASR_IDLE_SECONDS"
MIN_FREE_ENV = "MINDMAP_ASR_MIN_FREE_MB"

#: 模型根目录。识别器与 VAD **不在同一层**，这是被踩过的地方：`fetch-asr-models.sh`
#: 早先原样解包，识别器躺在 `<root>/sherpa-onnx-sense-voice-…-2024-07-17/` 里，
#: 而 VAD 躺在 `<root>/silero_vad.onnx`。代码却把两者都拼成 `model_dir()/文件名`，
#: 于是"按文档装完"的机器 `_missing_reason()` 恒报缺文件、`/api/health` 恒为
#: `missing_dependency`。现在脚本装到固定名字的子目录，代码两头都认（见 `model_dir`）。
DEFAULT_ASR_ROOT = "/var/lib/genai-mindmap/asr-models"
#: 布局一：`fetch-asr-models.sh` 现在的产出。模型升级只换目录里的文件，路径不变。
DEFAULT_MODEL_DIR = os.path.join(DEFAULT_ASR_ROOT, "sense-voice")
#: 布局二：同一个脚本更早的产出（解包目录名里带版本日期）。留着是为了已经装好的
#: 机器不必因为这次修正重下 228 MB——两种布局都能跑，且都在 `_missing_reason` 里。
_BUNDLE_GLOB = "sherpa-onnx-sense-voice-*"
#: VAD 的默认位置：根目录下，不在识别器目录里。
DEFAULT_VAD_MODEL = os.path.join(DEFAULT_ASR_ROOT, "silero_vad.onnx")
DEFAULT_IDLE_SECONDS = 120.0
#: 2C2G 上给 Docling 留的余量。子进程启动前就低于这条线，干脆别启动。
DEFAULT_MIN_FREE_MB = 512

#: 等子进程报 `ready` 的上限。实测加载 2.58 s，冷启动时 page cache 为空会慢一些。
READY_TIMEOUT = 60.0
#: 加载完成后，单次转写的等待上限。按录音时长放宽——10 分钟录音在占核时 RTF 0.308。
BASE_TIMEOUT = 60.0
PER_AUDIO_SECOND = 0.5

#: 子进程里 BLAS / OpenMP 的线程数。**不能让它自己按核数取**：sherpa-onnx 的
#: onnxruntime 带 OpenBLAS，后者按 `nproc` 开线程池，而子进程被 `RLIMIT_AS`
#: 卡在 1200 MB（`asr_worker.ADDRESS_SPACE_LIMIT`）。24 核开发机上实测：
#: 默认线程数下 `OpenBLAS error: Memory allocation still failed after 10 retries,
#: giving up.` → 子进程 `ready` 之后立刻退出码 1，父进程只报"Broken pipe"或
#: "提前退出"，**看起来像模型坏了**。钉成 1 之后同一请求 1.2 s 转完。
#:
#: 1 不是"为了稳而牺牲速度"：`--threads 1` 本来就给了引擎，识别本身是单线程；
#: 这里管的是 BLAS 给矩阵乘开的那一层，语音识别用不到它。
BLAS_THREADS = 1
#: 影响 BLAS / OpenMP 线程池的环境变量。连同 `BLAS_THREADS` 一起写进子进程。
_THREAD_ENVS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")


def _child_env() -> dict[str, str]:
    """子进程的环境：父进程的副本 + 钉死的 BLAS 线程数。

    继承而不是替换（`env=` 传整份），因为子进程要 `PATH`/`LD_LIBRARY_PATH`/
    `HF_ENDPOINT` 这些父进程已经从 systemd 拿到的值。
    """
    env = dict(os.environ)
    for name in _THREAD_ENVS:
        env[name] = str(BLAS_THREADS)
    return env

#: 判"两路在同时说话"的门限。以 10 ms 为一帧，两路**都**超过 `_SPEECH_ABS` 的帧
#: 占"至少一路有声"的帧的比例超过它，就判重叠。
#:
#: 这两个数是 `scripts/probe_stereo_ab.py` 量出来的：交替样本 0.0%、重叠样本 59.5%，
#: 中间隔着一整个量级，所以门限放哪儿都不敏感。取 5% 是偏保守——真实会议室里
#: 偶尔的咳嗽、翻页会让两路同时有能量，那种零星重叠降混照样吃得下。
OVERLAP_RATIO = 0.05
#: 帧能量的绝对门限（16 位满幅 32768）。低于它当静音，不参与比例计算。
_SPEECH_ABS = 50.0
#: 一帧多少样本。10 ms @ 16 kHz。
_FRAME_SAMPLES = 160

#: 判"两路在说同一件事"的**能量包络**相关系数下限。与样本级相关系数
#: （`asr._lane_similarity`）是两个不同的判据，别混用：
#:
#:     样本级 corr   同一份内容被 AAC 分别编码 → 0.99；单麦左右各自拾音 → 0.72
#:     包络 corr     同上两类               → 0.998 / 0.88–0.99
#:
#: 样本级那层问的是"是不是同一份字节近似"，包络这层问的是"响度起伏是不是同一
#: 条时间线"。单麦录音的左右两路被独立编码后样本级相关掉到 0.72，但包络相关
#: 仍在 0.88 以上——那种输入降混一分不损（实测 CER 与双车道相同），却会被样本级
#: 判据放进双车道白跑一趟。门限取 0.8：真实"两人分轨"的包络相关实测 −0.22 与
#: 0.05，离它一个量级。
ENVELOPE_CORRELATION = 0.8
#: 包络分析的帧长。20 ms 是语音响度的常用粗糙度：更短会被音节内的爆破音打散，
#: 更长会把相邻字的起伏抹平（实测 corpus 那条 10 ms 帧下 0.8799、20 ms 下 0.9431）。
_ENVELOPE_FRAME = 320
#: 包络的变异系数（std/mean）低于它就算"没有起伏"，_envelope_similarity 不再作答。
#: 语音真实素材实测 0.6–1.4；纯音与稳态底噪在 0.02 以下，它们的包络相关是噪声。
_ENVELOPE_MIN_VARIATION = 0.05


def _has_weights(directory: str) -> bool:
    return os.path.exists(os.path.join(directory, "model.int8.onnx")) and os.path.exists(
        os.path.join(directory, "tokens.txt"))


def model_dir() -> str:
    """识别器目录。

    `MINDMAP_ASR_MODEL_DIR` 是显式 override，指向哪儿就只认哪儿——运维手工挪过
    文件时不该被我们猜。没有 override 时先看新布局（`sense-voice/`），再看老脚本
    解出来的版本化目录，最后回落新布局（让报错文案指向"以后该有的样子"）。
    """
    explicit = os.getenv(MODEL_DIR_ENV, "").strip()
    if explicit:
        return explicit
    if _has_weights(DEFAULT_MODEL_DIR):
        return DEFAULT_MODEL_DIR
    try:
        for candidate in sorted(glob.glob(os.path.join(DEFAULT_ASR_ROOT, _BUNDLE_GLOB))):
            if _has_weights(candidate):
                logger.info("本地 ASR 用旧布局的模型目录：%s", candidate)
                return candidate
    except OSError:
        pass
    return DEFAULT_MODEL_DIR


def vad_model_path() -> str:
    """VAD 的路径。**不拼在 `model_dir()` 下**：它一直是放在根目录的。

    老布局（和这次修正前的代码）会去找 `<model_dir>/silero_vad.onnx`，那条也留着
    兼容，但顺序上新位置优先。
    """
    explicit = os.getenv(VAD_MODEL_ENV, "").strip()
    if explicit:
        return explicit
    if os.path.exists(DEFAULT_VAD_MODEL):
        return DEFAULT_VAD_MODEL
    legacy = os.path.join(model_dir(), "silero_vad.onnx")
    return legacy if os.path.exists(legacy) else DEFAULT_VAD_MODEL


def idle_seconds() -> float:
    raw = os.getenv(IDLE_ENV, "").strip()
    if not raw:
        return DEFAULT_IDLE_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_IDLE_SECONDS
    return max(0.0, value)


def min_free_mb() -> int:
    raw = os.getenv(MIN_FREE_ENV, "").strip()
    try:
        return int(raw) if raw else DEFAULT_MIN_FREE_MB
    except ValueError:
        return DEFAULT_MIN_FREE_MB


def _missing_reason() -> str | None:
    """缺什么，缺就返回一句人话，齐了返回 None。

    **只看文件与可导入性，不建引擎**：`/api/health` 每次都可能调它，建一个 363 MB
    的识别器只为回答"装没装"是荒谬的。

    报错文案里带上**是哪一项、该改哪个变量**：识别器与 VAD 不在同一层，只写
    "模型文件缺失"会让人去改 `MINDMAP_ASR_MODEL_DIR`——而 VAD 缺的时候改它没用。
    """
    wanted = (
        ("识别器", MODEL_DIR_ENV, os.path.join(model_dir(), "model.int8.onnx")),
        ("词表", MODEL_DIR_ENV, os.path.join(model_dir(), "tokens.txt")),
        ("VAD", VAD_MODEL_ENV, vad_model_path()),
    )
    missing = [f"{label} {path}（{env}）"
               for label, env, path in wanted if not os.path.exists(path)]
    if missing:
        return "模型文件缺失：" + "、".join(missing) + \
            "；先跑 sudo bash deploy/fetch-asr-models.sh"
    try:
        import sherpa_onnx  # noqa: F401 - 只为探测可导入性
    except ImportError:
        return ("缺少 sherpa-onnx（线上用 deploy/install.sh --with-local-asr 安装）")
    return None


def status() -> str:
    """给 `/api/health` 用：`off` / `ready` / `missing_dependency`。

    刻意**不跑一次真实转写**：健康检查被打得比转写频繁得多，让它触发一次 2.58 s
    的模型加载，等于用健康检查把 363 MB 常驻起来——正好是这套设计要避免的。
    """
    if not asr.local_enabled():
        return "off"
    return "missing_dependency" if _missing_reason() else "ready"


def _exit_hint(code: int | None) -> str:
    """退出码翻成人话。**接在原始 stderr 尾巴前面**，不改动尾巴。

    2026-12-02 实测的真事：`ready` 之后 OpenBLAS 分配失败 → 退出码 1，尾巴里
    只有 `starting`/`ready` 两行，界面上看到的是"子进程提前退出（退出码 1）"，
    第一反应是"模型坏了"。有这一行提示才知道该去查 BLAS 线程数 / 内存上限。
    """
    return {
        1: "（子进程在加载之后崩了，常见原因是内存上限或 BLAS 线程数；看下面的原话）",
        3: "（子进程因内存不足主动退出，可调大 MINDMAP_ASR_MIN_FREE_MB 或换更小的模型）",
        4: "（缺模型或缺 sherpa-onnx，先跑 deploy/fetch-asr-models.sh 与 install.sh --with-local-asr）",
    }.get(code or 0, "")


def _mem_available_mb() -> float | None:
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


class AsrSession:
    """子进程的句柄。模块级单例 `_SESSION` 由 `session()` 提供。

    锁的语义是"一次一个请求"：子进程的 VAD 是有状态的，协议也是单行问答，
    并发写会把两条请求的字串搅在一起。这与 `MAX_WORKERS=2` 的云端并发**不同**，
    是故意的——2C2G 上两个识别器抢一颗物理核（SMT），内存与延迟双输。
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        #: 有请求正在跑（持有锁的那条路走完之前为 True）。`reap_if_idle` 用它挡
        #: "回收线程撞上刚起来的请求"，见那里的注释。
        self._busy = False
        self._load_seconds = 0.0
        self._last_used = 0.0
        self._last_error = ""
        self._stderr_tail: list[str] = []

    # ----------------------------------------------------------------- 生命周期

    def _spawn(self) -> subprocess.Popen:
        """起一个子进程并等它报 `ready`。

        等 `ready` 而不是"起完就当好了"：`Popen` 返回只代表 fork 成功，模型加载
        失败会在几百毫秒后以退出码 4 结束。那时如果已经写进了第一条请求，父进程
        会以为"请求超时"，把"没装依赖"报成"转写失败"——正是仓库规矩里说的
        "坏了和本来就没有长得一样"。
        """
        reason = _missing_reason()
        if reason:
            raise AsrError(reason)
        free = _mem_available_mb()
        if free is not None and free < min_free_mb():
            raise AsrError(
                f"内存不足：当前可用 {free:.0f} MB，本地语音转写要求至少 "
                f"{min_free_mb()} MB（调 MINDMAP_ASR_MIN_FREE_MB 可放宽）")

        cmd = [
            sys.executable, "-m", "app.ingestion.asr_worker",
            "--model-dir", model_dir(),
            "--vad-model", vad_model_path(),
            "--threads", str(BLAS_THREADS),
            "--idle-seconds", str(idle_seconds()),
            "--min-free-mb", str(min_free_mb()),
        ]
        logger.info("启动本地 ASR 子进程：%s", " ".join(cmd))
        started = time.perf_counter()
        proc = subprocess.Popen(  # noqa: S603 - 参数是常量与本地路径，无 shell
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,          # 行缓冲：协议是"一行一问一行一答"
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),  # backend/，容器里 app 包的父目录
            env=_child_env(),
        )
        deadline = time.monotonic() + READY_TIMEOUT
        self._stderr_tail = []
        # **不能 `proc.stderr.readline()`**：它是阻塞的，`deadline` 只在两行之间判，
        # 子进程一旦在加载模型时不吐日志，父进程就永久卡在这里——`READY_TIMEOUT`
        # 形同虚设，而这条路径正好在"第一次上传语音"上。也不能用 `select`：管道
        # 在 Windows 上没法 select（只有 socket 可以），而开发机就是 Windows。
        # 所以交给一条读线程，主线程只带超时地从队列取。
        stderr = proc.stderr
        if stderr is None:  # 理论上不会（stderr=PIPE），但别让它变成 AttributeError
            proc.kill()
            raise AsrError("本地 ASR 子进程没有 stderr 管道")
        lines: queue.Queue[str | None] = queue.Queue()
        # `ready` 之后读线程仍然要活着、继续把 stderr 读走：管道写满子进程会阻塞在
        # 日志输出上。只是不再往队列里堆（否则长会话下队列无限长）。
        #
        # **但尾巴要一直记**：`_stderr_tail` 是子进程崩溃时唯一能说明"为什么"的
        # 东西。2026-12-02 实测，`ready` 之后 OpenBLAS 报的
        # `Memory allocation still failed` 落在被丢弃的那段里，父进程只报
        # "提前退出（退出码 1）"+ 两行 ready 之前的日志，看起来像模型坏了。
        # 队列与尾巴是两件事：队列怕长（只在 ready 之前堆），尾巴固定 20 行。
        drained = threading.Event()

        def _tail() -> None:
            try:
                for raw in iter(stderr.readline, ""):
                    self._stderr_tail = (self._stderr_tail + [raw])[-20:]
                    if drained.is_set():
                        continue
                    lines.put(raw)
            except (OSError, ValueError):
                pass
            finally:
                if not drained.is_set():
                    lines.put(None)

        threading.Thread(target=_tail, name="asr-stderr", daemon=True).start()

        def _fail_on_exit(code: int) -> None:
            tail = "".join(self._stderr_tail[-5:]).strip()
            if code == 4:
                raise AsrError("本地语音转写不可用：" + (tail or "缺少模型或 sherpa-onnx"))
            raise AsrError(f"本地 ASR 子进程启动失败（退出码 {code}）：{_exit_hint(code)}{tail}")

        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=0.2)
            except queue.Empty:
                code = proc.poll()
                if code is not None:
                    _fail_on_exit(code)
                continue
            if line is None:  # stderr 关了：进程要么死了、要么在退出的路上
                time.sleep(0.05)  # 给 poll() 一点收尸时间
                _fail_on_exit(proc.poll() if proc.poll() is not None else -1)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue  # sherpa-onnx 自己的日志也走 stderr，不干扰事件行
            if event.get("event") == "ready":
                drained.set()
                self._load_seconds = float(event.get("load_seconds") or 0.0)
                logger.info("本地 ASR 就绪：加载 %.2f s（含 spawn 共 %.2f s）",
                            self._load_seconds, time.perf_counter() - started)
                return proc
            if event.get("event") in ("missing_dependency", "missing_model", "low_memory"):
                detail = event.get("detail") or event.get("event")
                drained.set()
                proc.kill()
                raise AsrError(f"本地语音转写不可用：{detail}")
        drained.set()
        proc.kill()
        raise AsrError(f"本地 ASR 子进程 {READY_TIMEOUT:.0f} s 内没有就绪（模型加载太慢？）")

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        except OSError:
            pass
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except OSError:
                    pass

    def close(self) -> None:
        with self._lock:
            self._kill()

    def reap_if_idle(self) -> None:
        """空闲够久就结束子进程，把 363 MB 还回去。

        由 `transcribe` 的入口与本模块的一个后台线程一起调：只在请求入口调的话，
        "上传一次之后再没人用"这个最常见的场景永远轮不到回收。

        **`_alive()` + `_last_used` 这两步必须在锁里复查**。锁外那两步是为了少抢锁
        的快速路径，但它们不能当判据：后台线程刚读到"空闲 121 s"、真正的请求就
        开始转写，接着 `_kill()` 会掐掉正在跑的 `_request`——用户看到的是随机超时，
        而且只在高频使用 + 回收窗口撞上时出现。`_busy` 是给"转写进行中"这件事一个
        显式标记，比"锁被占着"可靠：`transcribe` 持有的锁跨了整个 `_request`，
        而读线程退出后锁已经放了、进程却还在收尾。
        """
        limit = idle_seconds()
        if limit <= 0 or self._busy or not self._alive():
            return
        if time.monotonic() - self._last_used < limit:
            return
        if not self._lock.acquire(blocking=False):
            return  # 正在转写，别碰
        try:
            if (not self._busy and self._alive()
                    and time.monotonic() - self._last_used >= limit):
                logger.info("本地 ASR 子进程空闲 %.0f s，退出并释放内存", limit)
                self._kill()
        finally:
            self._lock.release()

    # ----------------------------------------------------------------- 一次调用

    def _request(self, payload: dict, timeout: float) -> dict:
        """写一行、读一行。超时或子进程崩了都清掉进程（下一个请求重新 spawn）。"""
        if not self._alive():
            self._proc = self._spawn()
        proc = self._proc  # 捕获局部：读线程**不能**在超时 kill 之后再去读 self._proc
        assert proc is not None and proc.stdin and proc.stdout
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            self._kill()
            raise AsrError(f"本地 ASR 子进程写入失败：{exc}") from exc

        # 读 stdout 必须有超时，而 `readline()` 不能超时——用一条读线程把行推进队列。
        # 线程是 daemon：超时后我们 kill 进程、关闭管道，线程随之退出。
        lines: queue.Queue[str | None] = queue.Queue(maxsize=1)

        def _pump() -> None:
            try:
                stdout = proc.stdout
                if stdout is None:  # 被 _kill 关掉了
                    lines.put(None)
                    return
                lines.put(stdout.readline())
            except (OSError, ValueError):
                lines.put(None)

        threading.Thread(target=_pump, name="asr-reader", daemon=True).start()
        try:
            line = lines.get(timeout=timeout)
        except queue.Empty:
            # 超时：进程状态未知（可能卡在解码里），杀掉是唯一安全的收场。
            self._kill()
            raise AsrError(
                f"本地语音转写超时（{timeout:.0f} s）；子进程已结束，下次请求会重新加载") from None
        if not line:
            code = proc.poll()
            tail = "".join(self._stderr_tail[-5:]).strip()
            self._kill()
            raise AsrError(f"本地 ASR 子进程提前退出（退出码 {code}）：{_exit_hint(code)}{tail}")
        try:
            reply = json.loads(line)
        except json.JSONDecodeError as exc:
            self._kill()
            raise AsrError(f"本地 ASR 返回了非 JSON 的一行：{line[:200]}") from exc
        # 答非所问也是坏消息：父进程与子进程的行是 1:1 的，`id` 对不上说明有一条
        # 迟到的回复混了进来（上一次超时的残留、或者协议被改了），此时把它的结果
        # 当成这次请求的结果，是静默的错误数据——比报错难查得多。
        if reply.get("id") not in (None, payload.get("id")):
            self._kill()
            raise AsrError(
                f"本地 ASR 回复错位：期望 id={payload.get('id')!r}，"
                f"收到 id={reply.get('id')!r}")
        if not reply.get("ok"):
            # 单条请求失败不杀进程：模型还在，下一条可能就好了（例如空音频）。
            raise AsrError(f"本地语音转写失败：{reply.get('error') or '未知错误'}")
        return reply

    # ----------------------------------------------------------------- 对外

    def transcribe(self, pcm: bytes, rate: int, duration: float) -> dict:
        """把一段 16 bit PCM 交给子进程。返回子进程的原始结果。"""
        with self._lock:
            if not self._alive():
                self._proc = self._spawn()
            self._busy = True
            self._last_used = time.monotonic()
            try:
                payload = {
                    "id": f"{os.getpid()}-{int(self._last_used * 1000)}",
                    "pcm_b64": base64.b64encode(pcm).decode(),
                    "rate": rate,
                    "want_rss": True,
                }
                timeout = BASE_TIMEOUT + duration * PER_AUDIO_SECOND + self._load_seconds
                result = self._request(payload, timeout=timeout)
            finally:
                self._busy = False
                self._last_used = time.monotonic()
            return result


_SESSION: AsrSession | None = None
_SESSION_LOCK = threading.Lock()
_REAPER: threading.Thread | None = None


def session() -> AsrSession:
    """模块级单例。uvicorn 只有 1 个 worker（`deploy/genai-mindmap.service`），
    所以一个进程一个会话就够——多 worker 会有多份 363 MB，那是部署层要拦的事。"""
    global _SESSION, _REAPER
    with _SESSION_LOCK:
        if _SESSION is None:
            _SESSION = AsrSession()
        if _REAPER is None:
            interval = max(5.0, min(30.0, idle_seconds() / 4 if idle_seconds() else 30.0))
            _REAPER = threading.Thread(target=_reap_loop, args=(interval,),
                                       name="asr-reaper", daemon=True)
            _REAPER.start()
        return _SESSION


def _reap_loop(interval: float) -> None:
    while True:
        time.sleep(interval)
        try:
            if _SESSION is not None:
                _SESSION.reap_if_idle()
        except Exception:  # noqa: BLE001 - 回收线程不能因为一次异常就死掉
            logger.exception("本地 ASR 空闲回收失败")


@atexit.register
def _close_on_exit() -> None:
    if _SESSION is not None:
        _SESSION.close()


# --------------------------------------------------------------------- 转写入口


def _resample_lane(pcm: bytes, rate: int, *, quiet: bool = False) -> tuple[bytes, int]:
    """8 kHz → 16 kHz。**必须留痕**：降过级要看得见。

    **必须在拆完声道之后逐 lane 做**：交错立体声按单声道插值会把 L/R 搅在一起，
    得到的既是错的采样率，也是错的声道——两个错叠在一起，听不出来但转写会变差。
    """
    if rate == 16000:
        return pcm, rate
    import numpy as np

    from app.ingestion.asr_engine import pcm_to_float, resample_to_16k

    audio = resample_to_16k(pcm_to_float(pcm), rate)
    if not quiet:
        logger.info("语音输入原始 %d kHz，已插值到 16 kHz 后识别", rate // 1000)
    return (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes(), 16000


def _overlap_ratio(left: bytes, right: bytes) -> float:
    """两路"同时在说话"的帧占比。

    只读 PCM，不建模型，成本是一遍线性扫描——比多跑一趟 ASR 便宜两个数量级，
    所以值得在每次双声道转写前先问一句。

    为什么需要这个判据：A/B 实测（`scripts/probe_stereo_ab.py`，样本在
    `scripts/_stereo_ab/`）显示两条路各有各的适用面——

        交替（两路不同时说话）  双车道 CER 0.0000 / 降混 CER 0.0000
        重叠（两人同时说话）    双车道 CER 0.0116 / 降混 CER 0.5000–0.8000

    降混在重叠场景崩掉不是实现问题，是物理问题：两路信号在时域上叠加后互相掩蔽，
    任何线性组合都无法把混在一起的两句话分开。反过来，交替场景降混**一分不损且
    省一半时间**，那就没有理由走双车道。

    `(a+b)/2` 在单路有声时会把音量减半、骗过 VAD 的幅度门限——这是纯降混真的会
    丢内容的情形，所以降混那一支要配一次峰值归一化（`_downmix` 里那一段）。
    """
    import numpy as np

    lanes = [np.frombuffer(chunk, dtype="<i2").astype(np.float32) for chunk in (left, right)]
    count = min(len(lanes[0]), len(lanes[1]))
    if count < _FRAME_SAMPLES:
        return 0.0
    frame_count = count // _FRAME_SAMPLES
    trimmed = [lane[:frame_count * _FRAME_SAMPLES].reshape(frame_count, _FRAME_SAMPLES)
               for lane in lanes]
    energy = [np.sqrt(np.mean(frames ** 2, axis=1)) for frames in trimmed]
    loud_left = energy[0] > _SPEECH_ABS
    loud_right = energy[1] > _SPEECH_ABS
    either = int(np.count_nonzero(loud_left | loud_right))
    if either == 0:
        return 0.0
    return int(np.count_nonzero(loud_left & loud_right)) / either


def _envelope_similarity(left: bytes, right: bytes) -> float:
    """两路响度包络的相关系数：问的是"是不是同一条语音时间线"。

    与 `asr._lane_similarity` 分工不同：那层比样本，问"是不是同一份字节近似"；
    这层比 20 ms 帧的 RMS，问"响度起伏是否同步"。对单麦录音的左右两路（各自
    被 AAC 编码过）样本级只有 0.72，包络级仍有 0.88–0.99——这种输入降混一分
    不损，用样本级判据会白跑一趟双车道。

    增益不影响结论（相关系数对线性缩放免疫），所以左右麦克风灵敏度不同也不怕。

    **起伏太小就答"判不出"**：两路都是平稳长音（测试里的纯音、真实里的空调
    底噪）时包络是一条直线，减去均值后基本是零，相关系数会退化到 ±1 的假象。
    这种情况返回 0.0 —— 让上层退到重叠率判据，而不是凭空断言"同一条时间线"。
    """
    import numpy as np

    lanes = [np.frombuffer(chunk, dtype="<i2") for chunk in (left, right)]
    count = min(len(lanes[0]), len(lanes[1]))
    if count < _ENVELOPE_FRAME * 4:
        return 0.0      # 不足 4 帧，判不出；退到重叠率判据（宁可慢，不可静默丢内容）
    frames = count // _ENVELOPE_FRAME
    # 按秒分块算 RMS：整段 float32 的中间数组在 20 MB 上传上限下是几十 MB，
    # 这台机器只有 2 GB，能省的中间量就省。分块后峰值只与块大小有关。
    block = max(1, 16000 // _ENVELOPE_FRAME)
    env = [np.empty(frames, dtype=np.float64) for _ in range(2)]
    for start in range(0, frames, block):
        stop = min(start + block, frames)
        span = slice(start * _ENVELOPE_FRAME, stop * _ENVELOPE_FRAME)
        for target, lane in zip(env, lanes):
            window = lane[span].astype(np.float32).reshape(stop - start, _ENVELOPE_FRAME)
            target[start:stop] = np.sqrt(np.mean(window * window, axis=1))
    # 变异系数低于这个值就当"没有起伏"。语音的 RMS 起伏远超它（实测真实素材
    # 0.6–1.4），而纯音/底噪在 0.02 以下。
    for values in env:
        mean = float(values.mean())
        if mean <= 0 or float(values.std()) / mean < _ENVELOPE_MIN_VARIATION:
            return 0.0
    a = env[0] - env[0].mean()
    b = env[1] - env[1].mean()
    denom = float(np.sqrt(float((a * a).sum()) * float((b * b).sum())))
    return float((a * b).sum()) / denom if denom else 0.0


#: 峰值归一化的**最小**放大倍数。低于它就别放大——见 `_downmix`。
#:
#: 2 这个数覆盖了归一化唯一要解决的那个问题：一路静音时 `(a+b)/2` 把语音压掉
#: 约 6 dB（一半幅度）。超过 2 倍说明"峰值低"不是因为混音，而是因为**输入本身
#: 就没有语音**——底噪、空调声、断了线的麦。那种素材放大只会把噪声灌到满幅，
#: 而 VAD 的判据是绝对能量（`_SPEECH_ABS = 50`），一旦被灌到 30000，整段噪声
#: 都会被当成"有人在说话"，转写结果是一堆幻觉文本。
_DOWNMIX_MAX_GAIN = 2.0


def _downmix(left: bytes, right: bytes) -> bytes:
    """降混单声道，并峰值归一化。

    归一化不是锦上添花：`(a+b)/2` 在一路静音时把语音压到一半幅度，实测会让 VAD
    整段漏掉（`scripts/_stereo_ab/alternate_average.wav` 只识别出 2 句 / 应 9 句）。
    直接相加（`sum_clipped`）幅度对了，但两路同时满幅时会削顶。先平均再拉回峰值
    是唯一两个毛病都不带的组合。

    **放大有上限**（`_DOWNMIX_MAX_GAIN`）：没有上限的峰值归一化是个放大器，输入
    多安静就放大多少倍——两路各只有 ±5 的底噪时它放大 6000 倍，于是"有没有人
    说话"这个判断被它自己抹掉了。要求的是"把被除以 2 的语音补回来"，不是"把任何
    输入都变成满幅"。
    """
    import numpy as np

    count = min(len(left), len(right)) // 2
    a = np.frombuffer(left[:count * 2], dtype="<i2").astype(np.int32)
    b = np.frombuffer(right[:count * 2], dtype="<i2").astype(np.int32)
    mixed = (a + b) // 2
    peak = int(np.abs(mixed).max()) if mixed.size else 0
    if peak > 0:
        gain = min(30000.0 / peak, _DOWNMIX_MAX_GAIN)
        if gain > 1.0:
            mixed = (mixed * gain).astype(np.int32)
    return np.clip(mixed, -32768, 32767).astype("<i2").tobytes()


def transcribe(filename: str | None, raw: bytes) -> Source:
    """本地路径的 `transcribe_audio`。

    与云端那条路的输出契约完全一致（`Source(kind=audio, sentences=...)`），
    差别只有四处，且**每处都要在日志里留名**：

      1. 双声道先判两路是不是同一条语音时间线，三层判据由便宜到贵：
         样本级相关（逐字节近似）→ 包络相关（响度起伏同步）→ 重叠率。
         前两层为真都降混跑一次（省一半时间，实测 CER 不变）；重叠才顺序转写两路
         （降混会崩）。
      2. 顺序跑，不并发（`MAX_WORKERS=2` 是云端的并发参数）。
      3. 8 kHz 先插值到 16 kHz（k2-fsa 的 silero_vad 只吃 16k）。
      4. 不需要 `DASHSCOPE_API_KEY`。
    """
    pcm, rate, duration, channels = asr._decode_wav(raw)   # noqa: SLF001 - 同一份校验

    if channels == 1:
        pcm, rate = _resample_lane(pcm, rate)
        lanes = [pcm]
        lane_count = 1
        mode = "单声道"
    else:
        # 先拆再插值：交错 PCM 上做插值是错的（见 `_resample_lane` 的说明）。
        left, right = asr._split_stereo(pcm)              # noqa: SLF001
        left, rate = _resample_lane(left, rate)
        right, _ = _resample_lane(right, rate, quiet=True)
        if asr._nearly_identical(left, right):            # noqa: SLF001
            logger.info("双声道内容相同，按单声道处理")
            lanes = [left]
            lane_count = 1
            mode = "单声道"
        elif _envelope_similarity(left, right) >= ENVELOPE_CORRELATION:
            logger.info("双声道响度同步（样本相关 %.2f 但包络相关 ≥ %.2f）：降混跑一次",
                        asr._lane_similarity(left, right),      # noqa: SLF001
                        ENVELOPE_CORRELATION)
            lanes = [_downmix(left, right)]
            lane_count = 1
            mode = "降混"
        else:
            ratio = _overlap_ratio(left, right)
            if ratio <= OVERLAP_RATIO:
                logger.info("双声道交替说话（重叠 %.1f%% ≤ %.0f%%）：降混跑一次",
                            ratio * 100, OVERLAP_RATIO * 100)
                lanes = [_downmix(left, right)]
                lane_count = 1
                mode = "降混"
            else:
                logger.info("双声道同时说话（重叠 %.1f%% > %.0f%%）：顺序转写两路",
                            ratio * 100, OVERLAP_RATIO * 100)
                lanes = [left, right]
                lane_count = 2
                mode = "双车道"

    started = time.perf_counter()
    results = [session().transcribe(lane, rate, duration) for lane in lanes]
    elapsed = time.perf_counter() - started

    merged = results[0] if len(results) == 1 else _merge_local(results[0], results[1])
    text = merged["text"].strip()
    if not asr._normalize(text):                          # noqa: SLF001
        raise AsrError("没有从音频里识别出语音内容")

    segments = sum(int(r.get("timings", {}).get("n_vad_segments") or 0) for r in results)
    logger.info("本地语音转写完成：%.1f 秒 / %s（%d 路 / %d 段）→ %d 字，耗时 %.2fs",
                duration, mode, lane_count, segments, len(text), elapsed)

    sentences = [
        AudioSentence(text=item["text"], begin_ms=item["begin_ms"], end_ms=item["end_ms"])
        for item in merged["sentences"] if item.get("text")
    ]
    return Source(
        kind=SourceKind.audio,
        filename=filename,
        text=text,
        duration_seconds=round(duration, 2),
        sentences=sentences,
        status="parsed",
    )


def _merge_local(left: dict, right: dict) -> dict:
    """两路合并，复用云端的 `_merge_lanes`。

    与云端唯一的差别是输入形状：云端那边 lane 是 `{text, sentences, usage}` 的列表，
    这里两条结果各自还带 `timings` / `rss_mb`，所以先裁成同一个形状再交给它。
    `usage` 必须给 `{}` 而不是 `None`：`_merge_lanes` 在"两路内容确实不同"那条分支里
    会对它做 `.get()` 累加——本地没有用量可言，给个空字典比给它加一条 `if` 干净。
    """
    return asr._merge_lanes(  # noqa: SLF001
        {"text": left["text"], "sentences": left["sentences"], "usage": {}},
        {"text": right["text"], "sentences": right["sentences"], "usage": {}},
    )
