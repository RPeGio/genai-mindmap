"""本地 ASR 子进程入口：读一行 JSON、转写、写一行 JSON。

**为什么是子进程，而不是在 uvicorn 里 `import` 完事**：识别器加载后常驻 363 MB
（`docs/ASR-2C2G-FEASIBILITY.md` 第 6 节的实测），而 ASR 是低频功能。进程外才能
"用完就还"——空闲 `--idle-seconds` 后自行退出，内存全额回到 Docling。这也是唯一
能挂内存看门狗的形态：模型已经加载进本进程，只有本进程能把自己结束掉。

协议（每行一个 JSON，UTF-8，无 BOM）：

    父 → 子：{"id": "req-1", "pcm_b64": "...", "rate": 16000, "want_rss": true}
             {"id": "req-1", "wav_b64": "...", "want_rss": true}   # 未解码的整段 WAV
    子 → 父：{"id": "req-1", "ok": true, "text": "...", "sentences": [...],
              "timings": {...}, "rss_mb": [cur, peak], "load_seconds": 2.58}
             {"id": "req-1", "ok": false, "error": "..."}

`id` 由父进程生成、子进程**原样回填**：两边行是 1:1 的，一条迟到的回复（上一次
超时的残留）靠它对回来，父进程收到对不上的 `id` 会直接报错而不是把别人的结果当成
自己的。`want_rss` 为真才回 `rss_mb`，因为它要读 `/proc` 且只在观测时有用。

启动时**先**往 stderr 写一行 `{"event": "starting"}`、加载完再写 `{"event": "ready",
"load_seconds": ...}`：父进程等的是后者，`Popen` 返回只代表 fork 成功。

**为什么用 stdio 而不是 HTTP**：不开端口、不进 nginx、也不会被
`MINDMAP_EXTERNAL_PROXY` 那条全局代理设置带跑（那是给模型调用用的）。

三重自杀机制，缺一不可：

  1. 空闲超时（`--idle-seconds`）：最后一次请求后 N 秒没有新输入 → 退出。
  2. 内存看门狗（`--min-free-mb`）：`/proc/meminfo` 的 `MemAvailable` 跌破阈值 →
     退出。**必须在这里做**，父进程看不到子进程的"还能吃多少"。
  3. `RLIMIT_AS`：地址空间硬上限。前两条是"礼貌退出"，这一条是"崩也得崩在自己
     家"——模型文件损坏或某段音频触发异常分配时，宁可子进程 `MemoryError`，
     不要拖垮 uvicorn 与 PG。

退出码约定（父进程 `asr_local.AsrSession` 依赖它区分"该重启"与"该报错"）：
  - 0：正常（空闲退出 / 收到 terminate）
  - 3：内存不足主动退出（父进程下一轮可以重启它，但本次请求已失败）
  - 4：模型/依赖缺失（父进程不该重试，报 `AsrError` 让人去装）
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import select
import sys
import threading
import time

# 默认值集中在这里，父进程用 CLI 传参覆盖——两边不共享常量，避免"改了父进程忘了子进程"。
# 模型根目录与父进程 `asr_local.DEFAULT_ASR_ROOT` 是同一个地方：VAD 在根目录，识别器
# 在 `sense-voice/`。父进程每次都会显式传 `--model-dir`/`--vad-model`，这里的默认值
# 只在"人手工跑一次 worker"时生效，但它写错的代价是排查半小时，所以同样跟着改。
DEFAULT_ASR_ROOT = "/var/lib/genai-mindmap/asr-models"
DEFAULT_MODEL_DIR = os.path.join(DEFAULT_ASR_ROOT, "sense-voice")
DEFAULT_VAD_MODEL = os.path.join(DEFAULT_ASR_ROOT, "silero_vad.onnx")
DEFAULT_MIN_FREE_MB = 512
#: 地址空间硬上限。实测峰值 393.6 MB（1 小时流式，`ru_maxrss`），1.2 GB 留 3 倍余量：
#: 太紧会在正常的 malloc 抖动上误杀，太松就失去意义。
ADDRESS_SPACE_LIMIT = 1200 * 1024 * 1024

EXIT_OK = 0
EXIT_MEMORY = 3
EXIT_MISSING = 4


def _mem_available_mb() -> float | None:
    """`/proc/meminfo` 的 MemAvailable，单位 MB；非 Linux 返回 None。

    **读 MemAvailable 而不是 MemFree**：MemFree 不含可回收的 page cache，2C2G 上
    那部分有几百 MB，用它当判据会把"其实还能跑"误判成"内存不够"。
    """
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _set_address_space_limit() -> bool:
    """尽力设 RLIMIT_AS；返回是否设成功（非 Linux / 权限不足时为 False）。"""
    try:
        import resource
    except ImportError:
        return False
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        # 已经有更紧的上限就别放宽——那可能是 systemd 设的，比我们更懂这台机器。
        target = ADDRESS_SPACE_LIMIT if hard == resource.RLIM_INFINITY else min(
            ADDRESS_SPACE_LIMIT, hard)
        resource.setrlimit(resource.RLIMIT_AS, (target, hard))
        return soft == resource.RLIM_INFINITY or soft > target
    except (ValueError, OSError):
        return False


class Watchdog:
    """内存看门狗：跌破阈值就 `os._exit(EXIT_MEMORY)`。

    用 `os._exit` 而不是 `sys.exit`：这是最后一道闸，此刻进程里可能正卡在
    sherpa-onnx 的 C++ 解码中，等 Python 栈展开会拖很久，而这段时间里占着内存
    的正是我们要还回去的那 363 MB。
    """

    def __init__(self, min_free_mb: int, interval_s: float = 5.0) -> None:
        self.min_free_mb = min_free_mb
        self.interval_s = interval_s
        self.warned = False
        self._stop = threading.Event()

    def start(self) -> None:
        if self.min_free_mb <= 0:
            return
        threading.Thread(target=self._loop, name="asr-watchdog", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            free = _mem_available_mb()
            if free is None:
                return  # 非 Linux：没有判据就不装样子
            if free < self.min_free_mb:
                # 先落一行给 journal：父进程只看到子进程没了，原因得留在这里。
                print(json.dumps({"event": "low_memory", "mem_available_mb": round(free, 1),
                                  "min_free_mb": self.min_free_mb}, ensure_ascii=False),
                      file=sys.stderr, flush=True)
                os._exit(EXIT_MEMORY)
            # 还没破线但已经贴近：只报一次，避免每 5 秒刷一条。
            if not self.warned and free < self.min_free_mb * 2:
                self.warned = True
                print(json.dumps({"event": "memory_pressure",
                                  "mem_available_mb": round(free, 1)},
                                 ensure_ascii=False), file=sys.stderr, flush=True)


def _decode(payload: dict) -> tuple[object, int]:
    """把一行请求解成 (float32 16k 单声道, 原始采样率)。

    支持两种投递方式：

      - `wav_b64`：整个 WAV 的 base64。父进程已经校验过格式（`asr.py::_decode_wav`
        同款规则），这里只做解码，不再重复校验——重复校验只会让两条路的错误文案
        分叉。
      - `pcm_b64` + `rate`：已经解好的裸 PCM（父进程拆双声道、重采样之后用这条，
        省一次 WAV 头往返）。

    8 kHz **由父进程插值**到 16 kHz 后再送来（见 `asr_local.transcribe`）：插值属于
    "数据整形"，与引擎无关，放在父进程能留下日志痕迹；这里硬要求 16 kHz。
    """
    from app.ingestion.asr_engine import SAMPLE_RATE, pcm_to_float

    rate = int(payload.get("rate") or SAMPLE_RATE)
    if rate != SAMPLE_RATE:
        raise ValueError(
            f"子进程只接受 {SAMPLE_RATE} Hz；8 kHz 由父进程 resample_to_16k 之后送进来")

    if "pcm_b64" in payload:
        pcm = base64.b64decode(payload["pcm_b64"])
    elif "wav_b64" in payload:
        import io
        import wave

        with wave.open(io.BytesIO(base64.b64decode(payload["wav_b64"])), "rb") as fh:
            if fh.getframerate() != SAMPLE_RATE:
                raise ValueError(f"WAV 是 {fh.getframerate()} Hz，子进程只吃 {SAMPLE_RATE}")
            pcm = fh.readframes(fh.getnframes())
    else:
        raise ValueError("请求里既没有 pcm_b64 也没有 wav_b64")

    return pcm_to_float(pcm), rate


def _load_engine(args: argparse.Namespace):
    """加载引擎。缺依赖/缺模型都走 EXIT_MISSING——父进程据此决定要不要重试。"""
    from app.ingestion.asr_engine import Engine

    engine = Engine(args.model_dir, args.vad_model, args.threads, args.min_silence)
    try:
        engine.load()
    except ImportError as exc:
        print(json.dumps({"event": "missing_dependency", "detail": str(exc)},
                         ensure_ascii=False), file=sys.stderr, flush=True)
        raise SystemExit(EXIT_MISSING) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        print(json.dumps({"event": "missing_model", "detail": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr, flush=True)
        raise SystemExit(EXIT_MISSING) from exc
    return engine


def _readline_ready(timeout_s: float) -> bool:
    """stdin 上是否有整行可读（超时返回 False）。

    POSIX 用 `select`；Windows 没有 `select` 对管道的支持，只能用 `PeekNamedPipe`
    问"缓冲区里有没有数据"。两种情况都**必须真的判**：这里返回 `True` 而实际没有
    一行可读，`sys.stdin.readline()` 就会阻塞到父进程写下一条请求，空闲退出永远轮
    不到——线上是 Linux，但开发机是 Windows，一条"本机能跑、线上才生效"的差异
    比两行 ctypes 难查得多。
    """
    if os.name == "nt":
        return _nt_peek_stdin()
    try:
        ready, _w, _x = select.select([sys.stdin], [], [], timeout_s)
    except (OSError, ValueError):
        time.sleep(min(timeout_s, 0.05))
        return True
    return bool(ready)


def _nt_peek_stdin() -> bool:
    """Windows：管道里有没有还没读走的数据。拿不到就当作"没有"（宁可晚一条）。"""
    try:
        import ctypes
        from ctypes import wintypes

        import msvcrt  # 仅 Windows；POSIX 上走上面的 select，不会到这

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        avail = wintypes.DWORD(0)
        ok = kernel32.PeekNamedPipe(
            wintypes.HANDLE(handle), None, wintypes.DWORD(0), None, None,
            ctypes.byref(avail))
        return bool(ok) and avail.value > 0
    except (OSError, AttributeError, ImportError, ValueError):
        time.sleep(0.05)
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="本地 ASR 子进程（stdio JSON 协议）")
    ap.add_argument("--model-dir", default=os.environ.get("MINDMAP_ASR_MODEL_DIR")
                    or DEFAULT_MODEL_DIR)
    ap.add_argument("--vad-model", default=os.environ.get("MINDMAP_ASR_VAD_MODEL", "")
                    or DEFAULT_VAD_MODEL)
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--min-silence", type=float, default=1.2)
    ap.add_argument("--idle-seconds", type=float, default=120.0)
    ap.add_argument("--min-free-mb", type=int,
                    default=int(os.environ.get("MINDMAP_ASR_MIN_FREE_MB", DEFAULT_MIN_FREE_MB)))
    args = ap.parse_args(argv)
    if not args.vad_model:
        args.vad_model = DEFAULT_VAD_MODEL

    limited = _set_address_space_limit()
    watchdog = Watchdog(args.min_free_mb)
    watchdog.start()

    # 先报"我起来了"，再加载：父进程据此把自己的超时从"spawn"切到"加载中"，
    # 两种等待的合理上限差一个数量级（0.1 s vs 3 s），合成一个数字必然错一头。
    print(json.dumps({"event": "starting", "rlimit_as": limited,
                      "mem_available_mb": _mem_available_mb()},
                     ensure_ascii=False), file=sys.stderr, flush=True)

    engine = _load_engine(args)
    print(json.dumps({"event": "ready", "load_seconds": engine.load_seconds},
                     ensure_ascii=False), file=sys.stderr, flush=True)

    last_activity = time.monotonic()
    while True:
        # 空闲判定与读输入合成一个循环：不能用 `for line in sys.stdin`——那会阻塞到
        # EOF，空闲超时就永远轮不到。
        if not _readline_ready(0.5):
            if (args.idle_seconds > 0
                    and time.monotonic() - last_activity >= args.idle_seconds):
                print(json.dumps({"event": "idle_exit",
                                  "idle_seconds": round(time.monotonic() - last_activity, 1)},
                                 ensure_ascii=False), file=sys.stderr, flush=True)
                return EXIT_OK
            continue
        line = sys.stdin.readline()
        if not line:
            return EXIT_OK  # 父进程关掉了管道
        line = line.strip()
        if not line:
            continue

        req_id = None
        try:
            payload = json.loads(line)
            req_id = payload.get("id")
            audio, rate = _decode(payload)
            result = engine.transcribe(audio, rate)
            out = {"id": req_id, "ok": True, **result,
                   "load_seconds": engine.load_seconds}
            if payload.get("want_rss"):
                from app.ingestion.asr_engine import rss_mb
                out["rss_mb"] = rss_mb()
        except SystemExit:
            raise
        except BaseException as exc:  # noqa: BLE001 - 子进程不能因为一条请求就死
            out = {"id": req_id, "ok": False,
                   "error": f"{type(exc).__name__}: {exc}"}
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        last_activity = time.monotonic()


if __name__ == "__main__":
    raise SystemExit(main())
