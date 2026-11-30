# 把语音转写从云端换成本地：接线计划

前置：`docs/ASR-2C2G-FEASIBILITY.md`（真机实测，RTF 0.117、峰值 384 MB、CPU 边际可行）。
本文只回答"怎么接"：改哪几个文件、按什么顺序、每步怎么验证、怎么回滚。

**一句话**：新增 `MINDMAP_ASR_LOCAL`（默认 **关**）。关着时走今天这条云端路，逐字节不变；
打开时走本地 SenseVoice + Silero VAD，与 `_parse_lock` 共用同一把锁，一次只跑一个子进程，
失败**不**静默回落云端。

---

## 0. 不做什么

| 不做 | 为什么 |
|---|---|
| 不换默认值 | 真实会议录音的 CER 与云端 A/B 都还没做（报告 §8）。默认开 = 拿没测过的精度换一个已知的延迟代价 |
| 不把 sherpa-onnx 写进 `requirements.txt` | CI 与 Docker 不需要它；231 MB 模型也不该进镜像。它与 `MINDMAP_NLI_*` 同一档：装了才生效 |
| 不动 `AudioSentence` / `Source` 契约 | 本地产出的形状与云端一致（句级起止、500 字上限、`status="parsed"`）。改契约要同步 `openapi.json` 与 `schema.d.ts`，本计划里没有任何字段需要新增 |
| 不做说话人分离 | SenseVoice 没有 diarization。双声道两路仍然是"两个声道各转一遍再合并"，与今天同义 |
| 不让本地失败回落云端 | `RESEARCH-ASR-LOCAL.md` §7.2 已定：静默回落会让"没跑"和"跑坏了"长得一模一样 |

---

## 1. 形态：懒加载常驻子进程

四个候选，按真机数字选：

| 形态 | 常驻 | 60 s 音频端到端 | 判定 |
|---|---|---|---|
| A. 进程内常驻（uvicorn 里 import 即加载） | +363 MB 永久 | 7.0 s | ❌ 低频功能永久吃掉 363 MB，2C2G 上不划算 |
| B. 独立 systemd sidecar | +363 MB 永久 | 7.0 s | ❌ 内存没省，只隔离崩溃域；多一个 unit / 端口 / 健康检查 |
| C. 每请求短命子进程 | 0 | **9.2 s**（含 2.58 s 加载） | ⚠️ 正确但白付 1/3 的延迟 |
| **D. 懒加载 + 空闲退出（选这个）** | 空闲 363 MB，**默认 120 s 后退出** | 首次 9.2 s，窗口内 **7.0 s** | ✅ 首次的代价与 C 相同，连续上传时退回 A 的速度，不用时全额回收 |

D 的额外收益是它是**唯一能带内存看门狗**的形态：子进程自己盯着 `MemAvailable`，
低于阈值就主动退出，把内存还给 Docling。A 和 B 做不到——它们的模型已经加载进去了。

```
uvicorn worker（1 个）
  └─ _parse_lock ─── 与 Docling 解析共用（不是新加一把）
       └─ AsrSession（模块级单例）
            ├─ _proc: subprocess.Popen  ← 懒创建，空闲 120 s / 内存紧 → terminate
            └─ 协议：stdin 一行 JSON {wav_base64|path, rate, lanes} → stdout 一行 JSON
```

用 stdio 而不是 HTTP：不开端口、不进 nginx、不受 `MINDMAP_EXTERNAL_PROXY` 影响
（`docs/DEPLOY.md:63` 那条代理会把所有 httpx 客户端一起塞进去——别让 ASR 也变成网络依赖）。

---

## 2. 开关与环境变量

| 变量 | 默认 | 含义 |
|---|---|---|
| `MINDMAP_ASR_LOCAL` | `0`（**关**） | 总开关。truthy 语义抄 `knowledge/service.py:1254` 的 `{"1","on","true","yes"}` |
| `MINDMAP_ASR_MODEL_DIR` | `/var/lib/genai-mindmap/asr-models/sense-voice` | 含 `model.int8.onnx` + `tokens.txt` |
| `MINDMAP_ASR_VAD_MODEL` | 同目录 `silero_vad.onnx` | 16 kHz 那版（k2-fsa 导出，629 KB） |
| `MINDMAP_ASR_IDLE_SECONDS` | `120` | 子进程空闲多久退出。`0` = 不退出（等同形态 A，不建议） |
| `MINDMAP_ASR_MIN_FREE_MB` | `512` | 子进程启动前 / 运行中 `MemAvailable` 的硬下限，跌破就退出并让本次请求失败 |

**默认关是硬要求**：没装 sherpa-onnx 的线上 venv 一旦默认开，第一次上传音频就炸。
关着时 `asr.py` 的云端路径一行不改——这条要用"与上一个提交逐字节一致"的测试钉住（§6）。

---

## 3. 代码改动清单

### 3.1 新文件

| 文件 | 内容 |
|---|---|
| `backend/app/ingestion/asr_engine.py` | **从 `scripts/asr_local_poc.py` 搬过来**的 `Sentence` / `split_sentences` / `Engine` / `read_wav_bytes`，一字不改语义。`import sherpa_onnx` 仍在 `Engine.load()` 里（延迟到调用时），所以模块本身可以无依赖 import |
| `backend/app/ingestion/asr_worker.py` | 子进程入口（`python -m app.ingestion.asr_worker`）：读 stdin 的 JSON、解码 WAV、`Engine.load()`、`Engine.transcribe()`、写 stdout。含 `resource.setrlimit(RLIMIT_AS, 1.2 GB)`、内存看门狗线程、`--idle-seconds` 自退 |
| `backend/app/ingestion/asr_local.py` | 父进程侧 `AsrSession`：懒 spawn、一次一个、空闲回收、超时 kill、错误映射成 `AsrError` |

**为什么搬而不是 import PoC**：`backend/scripts/` 不是包（`app/` 之外的路径不进
`sys.path`），从生产代码 import 它等于把 `scripts/` 变成隐式依赖。而复制一份
`split_sentences` 会立刻长出第二个真相——`split_sentences` 的 `end_ms` 是推导值、
500 字硬切、标点集合这三件事任何一处改动漏了一边，两条路就会在句边界上分叉。
所以：**搬过去，PoC 改成薄壳**（`from app.ingestion.asr_engine import ...`），
这样 `asr_switch_check.py` 与文档里引的 PoC 仍能跑，代码只有一份。

### 3.2 改 `backend/app/ingestion/asr.py`

```
+ ASR_LOCAL_ENV = "MINDMAP_ASR_LOCAL"
+ _LOCAL_TRUTHY = {"1", "on", "true", "yes"}
+ def local_enabled() -> bool: ...            # 默认 "0"
```

`transcribe_audio`（asr.py:293）第一行分叉：

```python
def transcribe_audio(filename, raw):
    if local_enabled():
        from app.ingestion import asr_local     # 延迟 import：关着时不多加载一个模块
        return asr_local.transcribe(filename, raw)
    ...                                          # 以下原样不动
```

`_api_key()` 的预检**必须留在云端分支里**（asr.py:299 那行 `_api_key()`）：本地路径不需要
`DASHSCOPE_API_KEY`，否则"没配阿里云 key"会拦住一个根本不用阿里云的功能。

### 3.3 改 `backend/app/ingestion/service.py`

只在 audio 分支（service.py:516）加锁，**不动别处**：

```python
    if kind is SourceKind.audio:
        try:
            # 与 Docling 共用同一把锁：Docling 版面模型峰值 1.6–2.8 GB，
            # 本地 ASR 363 MB，1870 MiB 上并发必定 OOM。代价是排队。
            with _parse_lock:
                return transcribe_audio(filename, raw)
        except AsrError as exc:
            raise NotSupportedSource(str(exc)) from exc
```

注意这把锁**只在本地模式需要**——云端转写是纯网络等待，锁住它会让一份 docx 白等 3 秒。
但"有时加锁有时不加"是更坏的形状（同一条路两种行为）。取舍：**两种模式都加**，
并在云端模式下把等待写进日志。理由：这把锁的语义是"解析串行"，音频解析也是解析；
按模式分叉只会让下一个人以为音频那条路是并行的。

### 3.4 8 kHz 输入

`SUPPORTED_RATES = (8000, 16000)`（asr.py:51）是现有能力，不能因为换本地就丢掉。
但 `Engine.transcribe` 硬要求 16 kHz（`asr_local_poc.py:295`），而 k2-fsa 导出的
`silero_vad.onnx` **只支持 16 kHz**——Silero v4/v5 才同时吃 8k
（窗口 16k 用 512/1024/1536，8k 用 256/512/768，见
[silero-vad 文档](https://k2-fsa.github.io/sherpa/onnx/vad/silero-vad.html)）。

报告 §6 "不用重采样"那句对 **SenseVoice 成立、对 VAD 不成立**，这条要在实现时改口。
做法：父进程里 `numpy.interp` 线性插值 8k→16k（numpy 已是 `requirements.txt:20` 的直接依赖），
时间戳按 16k 算完再除以 2 回到原始毫秒。**必须留痕**：日志里写
`原始 8 kHz，已插值到 16 kHz 后识别`——降过级要看得见。

### 3.5 双声道

保留两条 lane 的语义（`_merge_lanes` 照用），但**顺序**跑：`MAX_WORKERS=2`（asr.py:61）
是云端时代的并发参数，本地照抄等于两个 363 MB 模型抢一颗物理核。顺序跑的输出与今天
完全一致，只有墙钟变成两倍——这个代价写进日志与前端的时长估算里。

### 3.6 前端：超时

`frontend/src/api/client.ts:537 UPLOAD_TIMEOUT_MS = 180_000` 对音频是不够的：
10 分钟录音在后端被占核时 RTF 0.308 → 约 185 s，必然误杀。

改成按时长估算（对云端同样成立——云端是按 300 s 切片串行）：

```
预计秒数 ≈ size / 32000            # 16 kHz / 16 bit / 单声道
音频超时 = 60 + 预计秒数 × 0.5      # 0.308 实测 + 余量；10 分钟 → 360 s
文档超时 = 180_000 不变
```

`frontend/src/stores/sources.ts:306` 的泳道不变，但音频泳道并发 2 路在本地模式下**没有意义**
（后端只有一把锁）。前端不知道后端开关，所以不改泳道，只在文档里写明"第二个音频会排队"。

### 3.7 前端：录制上限

`VoicePress.vue:35` / `RecordButton.vue:19` 的 `HARD_LIMIT_SECONDS = 600` 不动。
本地 10 分钟 ≈ 185 s（核被占时），在 360 s 的新超时之内。

---

## 4. 部署改动

| 文件 | 改什么 |
|---|---|
| `deploy/fetch-asr-models.sh`（新） | 下 `sherpa-onnx-sense-voice-...-int8-2024-07-17.tar.bz2` + `silero_vad.onnx` 到 `/var/lib/genai-mindmap/asr-models/`，**核对 md5** `0e8e550411d3589be9f0af06f1c8fec3`，不符就删掉并 exit 1。支持 `ASR_MODEL_MIRROR` 前缀（GitHub 直连在国内常被 reset——本轮实测就断过一次） |
| `deploy/install.sh` | 新增 `--with-local-asr`：调 `fetch-asr-models.sh`、`pip_install sherpa-onnx soundfile`、往 env 文件**幂等追加** `MINDMAP_ASR_LOCAL=0`（与 `MINDMAP_PG_DSN` 那段同一条写法：缺才追加，绝不覆盖手填值，见 install.sh:178-182） |
| `deploy/genai-mindmap.service` | 无需改。`ReadWritePaths=/var/lib/genai-mindmap` 覆盖模型目录；`PrivateTmp=true` 覆盖临时 WAV |
| `docs/DEPLOY.md:213` | 旧账：语音转写峰值 250 MB → **390 MB**，并补"与 Docling 解析互斥（同一把 `_parse_lock`）" |
| `docs/DEPLOY.md:51-68` | 环境变量表加 §2 那五个 |
| `backend/.env.example:34` | 加 `MINDMAP_ASR_LOCAL=` 与模型目录两行 |
| `docs/OPTIONAL-DEPS.md:39` | `sherpa_onnx` 的"哪些脚本要它"加上 `app/ingestion/asr_engine.py`。**注意 `check_script_hygiene.py` 的 deps 档只扫 `scripts/`**，所以这条靠人守，不是靠闸 |

**venv 重建会静默丢 sherpa-onnx**：`setup-python.sh:80` 在 Python 版本变化时
`rm -rf "$VENV"` 重建，只装 `requirements.txt`。于是本地模式表现为
`ImportError: 需要 sherpa_onnx`。这是**必须让它响亮**的失败：子进程把 ImportError
原样回报，父进程转成 422，文案点名"重跑 `install.sh --with-local-asr`"。

---

## 5. 实施顺序（每步单独提交，可单步回滚）

| 步 | 改什么 | 验证 |
|---|---|---|
| 1 | 搬 `asr_engine.py`，PoC 改薄壳 | `python scripts/asr_local_poc.py --check` 仍 exit 0；`python scripts/asr_switch_check.py` 三处落点仍 OK |
| 2 | 加 `MINDMAP_ASR_LOCAL` + `local_enabled()`（分支先只抛"未实现"） | 关着时跑 `pytest tests/test_asr.py`（29 条全绿） |
| 3 | `asr_worker.py` + `asr_local.py`，接通开关 | 手动：开关开、喂 `scripts/asr_poc_sample/long_8lines.wav`，比 CER 与句数 |
| 4 | `service.py` 加 `_parse_lock` | 并发上传一份 docx + 一段音频，确认不 OOM、确认 docx 只排队不失败 |
| 5 | 8 kHz 插值 + 双声道顺序 | 补 8k 用例；双声道样本确认文本与云端一致 |
| 6 | 前端超时按时长估算 | `npm test` + `npm run type-check` |
| 7 | 部署脚本 + 文档 | 在 ECS 上 `--with-local-asr` 跑一遍，再 `systemctl restart` 验 `/api/health` |

前两步不改任何行为，可以先进 `dev`；3–6 各自独立可回滚；第 7 步是唯一需要碰机器的。

---

## 6. 测试

现有 29 条全部针对云端（`tests/test_asr.py`），一条都不能松。新增：

| 用例 | 判什么 |
|---|---|
| `test_switch_off_is_byte_identical` | `MINDMAP_ASR_LOCAL` 未设/为 `0` 时，`transcribe_audio` 的返回值 `model_dump()` 与改动前**逐字段相等**（用 `git show <基线>:backend/app/ingestion/asr.py` 载入旧模块跑同一输入——仓库既有约定，见 AGENTS.md） |
| `test_switch_off_never_imports_sherpa` | 关着时 `sys.modules` 里没有 `sherpa_onnx`、`app.ingestion.asr_engine` 未被 import |
| `test_local_missing_dependency_names_the_fix` | 子进程 ImportError → 422，文案含 `install.sh --with-local-asr` |
| `test_local_timeout_kills_child` | 假子进程睡过头 → `AsrError`，且进程被 kill、下一请求能重新拉起 |
| `test_local_8k_is_upsampled_and_logged` | 8k 输入 → 时间戳仍以原始毫秒计；日志含"已插值" |
| `test_local_stereo_runs_sequentially` | 双 lane 时子进程只被调用 2 次且不并发（用一个记录 `max_concurrent` 的假实现） |
| `test_local_memory_guard_rejects` | `MemAvailable` 低于阈值 → 明确报错，不 spawn |
| `test_parse_lock_is_shared_with_docling` | 音频分支持锁期间，Docling 分支进不去（静态 + 运行时各一条） |

不依赖真模型：全部用假子进程 / 假 `Engine`。真模型只在 ECS 上手工验，结果写回
`docs/ASR-2C2G-FEASIBILITY.md` 的"复现"一节。

---

## 7. 风险与对策

| 风险 | 对策 |
|---|---|
| 转写期间后端只剩半个核 | 已知且接受（报告 §3.4）。日志记 `wall_seconds`，超过 `duration × 0.5` 告警一行 |
| 音频转写占锁 3 分钟，期间 docx 上传排在后面并被前端 180 s 超时 | ①音频超时改按时长算（§3.6）；②文档超单独上调到 300 s；③等待超过 60 s 时日志写明"在等语音转写" |
| 子进程被杀后残留 | 父进程 `atexit` + `try/finally` terminate，`asr_worker` 自己也在 `SIGTERM` 上清理 |
| 模型文件缺失 / md5 不符 | `fetch-asr-models.sh` 核对 md5；运行期缺文件 → 422 并给出下载命令 |
| 真实录音 CER 未知 | **这就是默认关的理由**。A/B 做完再谈默认值 |
| 换 Python 版本重建 venv 丢依赖 | §4 的 422 文案 + 部署后自检（`/api/health` 里加一行 `asr_local` 状态：`off` / `ready` / `missing_dependency`）。这是唯一一处**建议**动契约的地方，因为它让"开关开了但其实跑不了"在页面上可见 |

---

## 8. 需要拍板的三件事

1. **要不要 `/api/health` 多一个 `asr_local` 字段**（`off` / `ready` / `missing_dependency`）？
   要多改 `openapi.json` + `schema.d.ts`；不要则"开关开了但模型没装"只能去翻日志。
2. **双声道顺序跑（2 倍墙钟）还是降混成单声道（快一倍、丢"两个声道各转一遍"的语义）？**
   计划选前者，因为后者是静默的行为变化。
3. **要不要一个显式的 `MINDMAP_ASR_FALLBACK_CLOUD=1`**（默认关）？
   默认没有回落；加了它，本地失败时可以退回云端，但必须在 `Source.error` 或日志里
   写清"本次走了降级路径"。不加则失败即失败。
