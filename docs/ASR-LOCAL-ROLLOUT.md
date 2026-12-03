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
| 不换默认值 | 云端的对照没做（报告 §8）。本地侧的真实语料 CER 已量（`docs/ASR-STEREO-AB.md`），但"本地够不够用"要跟云端同段音频比过才算数。默认开 = 拿没比过的精度换一个已知的延迟代价 |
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

> **表里的 363 MB 是开发机的 RSS 峰值读数，线上 2C2G 机器实测是常驻 RSS 554 MB /
> 虚拟地址空间 923 MB**（`docs/ASR-LOCAL-ROLLOUT.md` §10.4，v0.9.2 上线后实测）。
> 选 D 这个结论不变（懒加载 + 空闲退出仍然是唯一能全额回收的形态），但**做容量规划
> 时按 554 MB 算，不要按 363 MB**——差的那 191 MB 在 1870 MiB 的机器上不是零头。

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
| `MINDMAP_ASR_MODEL_DIR` | `/var/lib/genai-mindmap/asr-models/sense-voice` | 识别器目录，含 `model.int8.onnx` + `tokens.txt`。`fetch-asr-models.sh` 装到这个固定名字的子目录；早期脚本解出的版本化目录（`sherpa-onnx-sense-voice-…-2024-07-17/`）仍会被自动识别 |
| `MINDMAP_ASR_VAD_MODEL` | `/var/lib/genai-mindmap/asr-models/silero_vad.onnx` | 16 kHz 那版（k2-fsa 导出，629 KB）。**在模型根目录，不在识别器目录里** |
| `MINDMAP_ASR_LANGUAGE` | `auto` | 识别语言。模型本身是 zh/en/ja/ko/yue 五语种，`auto` 自动判；只收中文时钉 `zh` 略快，钉死会让英文/日文段落按中文解码（现象是一串发音相近的汉字，不报错） |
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
| 5 | 8 kHz 插值 + 双声道分流 | 补 8k 用例；双声道走 A/B 实验定判据（实际做法见 §8.2，不是原文说的"顺序跑"） |
| 6 | 前端超时按时长估算 | `npm test` + `npm run type-check` |
| 7 | 部署脚本 + 文档 | 在 ECS 上 `--with-local-asr` 跑一遍，再 `systemctl restart` 验 `/api/health` |

前两步不改任何行为，可以先进 `dev`；3–6 各自独立可回滚；第 7 步是唯一需要碰机器的。

---

## 6. 测试

现有 29 条全部针对云端（`tests/test_asr.py`），一条都不能松。新增（实际落在
`tests/test_asr_local.py`，35 条，不加载真模型）：

| 用例 | 判什么 | 做了吗 |
|---|---|---|
| `test_switch_off_is_byte_identical` | `MINDMAP_ASR_LOCAL` 未设/为 `0` 时，`transcribe_audio` 的返回值 `model_dump()` 与改动前**逐字段相等**（用 `git show <基线>:backend/app/ingestion/asr.py` 载入旧模块跑同一输入——仓库既有约定，见 AGENTS.md） | ✅（`bfe5674`，落 `tests/test_asr.py::SwitchOffRegressionTest`，四种输入 × 两遍） |
| `test_switch_defaults_to_off` / `test_switch_accepts_the_project_truthy_set` / `test_switch_rejects_everything_else` | 真值集合 `1/true/yes/on/y/t`（含大小写与空格）真；`0/false/no/off/空` 假 | ✅ |
| `test_switch_off_never_touches_the_local_module` | 关着时 `asr_local.transcribe` 一次都不被调到 | ✅ |
| `test_local_path_does_not_need_the_cloud_key` | 本地路径不需要 `DASHSCOPE_API_KEY` | ✅ |
| `test_local_missing_dependency_names_the_fix` | 子进程 ImportError → 422，文案含 `install.sh --with-local-asr` | ✅（手工验过真机报错文案） |
| `test_local_timeout_kills_child` | 假子进程睡过头 → `AsrError`，且进程被 kill、下一请求能重新拉起 | ⚠️ 半：超时读行用 daemon 线程 + queue 实现了，kill 路径手工验过，没写成用例 |
| `test_local_8k_is_upsampled_and_logged` | 8k 输入 → 时间戳仍以原始毫秒计 | ✅（`test_resample_doubles_8k_to_16k` / `_refuses_unknown_rates`） |
| `test_local_stereo_runs_sequentially` | 双 lane 时子进程只被调用 2 次且不并发 | ✅（`test_stereo_overlapping_uses_two_lanes` / `test_stereo_alternating_uses_downmix` / `test_stereo_identical_lanes_collapse_to_one`） |
| `test_local_memory_guard_rejects` | `MemAvailable` 低于阈值 → 明确报错，不 spawn | ⚠️ 子进程侧有（`Watchdog`），父进程侧的拒绝路径没写成用例 |
| `test_parse_lock_is_shared_with_docling` | 音频分支持锁期间，Docling 分支进不去 | ⚠️ 靠代码形状（同一个 `with _parse_lock`）保证，没写静态闸 |
| （新增）`test_overlap_ratio_*` / `test_downmix_*` | 重叠比例判据与降混的保峰值/不溢出/不等长 | ✅ |

**"半"和"没做"不是遗憾清单，是接下去的活**：这三条恰好是"关着时逐字节一致"
"超时能收回进程""内存不够时不 spawn"——都是出事时最需要机器判据的地方。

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
| 真实录音 CER 未知 | 已量两段：游戏配音 206.1 s（剥标签 0.2617、只算识别错误 0.1365）、真实会议 28 分 19 秒（剥语气词 0.1153、只算识别错误 0.046，见 `docs/ASR-MEETING-CER.md`）。云端对照按用户要求不做 → **默认仍关**，理由从"没数"变成"数在但缺同段对照" |
| 换 Python 版本重建 venv 丢依赖 | §4 的 422 文案 + 部署后自检（`/api/health` 里加一行 `asr_local` 状态：`off` / `ready` / `missing_dependency`）。这是唯一一处**建议**动契约的地方，因为它让"开关开了但其实跑不了"在页面上可见 |

---

## 8. 三件事的结论（2026-11-30 拍板后改写）

原文是三个待定问题，现在都有答案了，留着是为了记住**当时为什么犹豫**：

1. **`/api/health` 加 `asr_local`** —— 加。取 `off` / `ready` / `missing_dependency`。
   `missing_dependency` 这一档是加字段的全部理由：`setup-python.sh` 换 Python 版本
   会 `rm -rf` 重建 venv 只装 `requirements.txt`，sherpa-onnx 静默没了，而界面上
   "开了开关还是走云端"和"转写失败"长得一样。
2. **双声道：不预设，做 A/B 实验** —— 见 `docs/ASR-STEREO-AB.md`。
   原计划选"顺序跑两趟"（2 倍墙钟）并认为降混会丢语义；**实测推翻了一半**：
   - 交替说话（重叠 0%）降混 **CER 一分不损**（0.0000），还省一半时间
   - 同时说话（重叠 59.5%）降混崩到 **0.50–0.80**，任何线性组合都救不回（物理掩蔽）
   所以现在的实现按 `_overlap_ratio` 分流：≤5% 降混跑一次，>5% 顺序转写两路。
   **这条判据的边界**：5% 是"实测两种场景隔一个量级"（0.0% vs 59.5%）取的中间值，
   真实会议录音的重叠比例没量过。
   2026-12-01 补了真实语料复核（`docs/ASR-STEREO-AB.md` §真实语料复核）：
   **单麦录成双声道的素材会被这层判成"两人同时说话"**（重叠率恒为 1.0），
   于是白跑一趟、耗时翻倍而 CER 不变。修法是前面再插一层"响度包络相关"，
   判出"同一条时间线"就直接降混。`_nearly_identical` 的判据同时从
   `|a-b|/|a|` 换成相关系数——旧判据对两路各自编码的量化噪声敏感，
   在真实素材上把双单声道判成了两路不同内容。
3. **不做 fallback** —— 不加 `MINDMAP_ASR_FALLBACK_CLOUD`。本地失败即失败。

---

## 9. 落地状态（2026-11-30）

七步全部完成，每步单独提交：

| 步 | commit | 内容 |
|---|---|---|
| 1 | `f2870c8` | `app/ingestion/asr_engine.py`（从 PoC 搬入，去掉 Windows ctypes，只读 `/proc/self/status`）+ PoC 改薄壳 |
| 2–3 | `70a7160` | `asr.py` 的 `local_enabled()` 开关 + `asr_worker.py`（子进程，stdio 一行 JSON）+ `asr_local.py`（父进程侧 `AsrSession`） |
| 4 | `07f8abb` | `service.py` 音频分支与 Docling 共用 `_parse_lock` |
| 5 | `0665fe7` | 8 kHz 插值（`resample_to_16k`，逐 lane 做）+ 双声道按重叠比例分流 |
| 6 | `a52304b` | 前端音频超时按时长估算（`audioTimeoutMs` + `wavDurationSeconds` 只读 WAV 头 64 字节） |
| 7 | `cbf2721` | `/api/health` 的 `asr_local` + `deploy/fetch-asr-models.sh` + `install.sh`/`setup-python.sh --with-local-asr` + `docs/DEPLOY.md` 第 6 节 |

**与计划原文的三处偏离**（都是实测推翻了预判）：

1. **双声道不是"顺序跑两趟"**，按重叠比例分流（§8.2）。
2. **`fetch-asr-models.sh` 现在校验两层，顺序是先 tar 后权重**（本轮修正）。报告里
   一直写的 `0e8e5504...` 是解包后的 `model.int8.onnx`；tar 是 `df20c6ab...`。拿
   前者去核 tar 永远对不上——这个错写进过计划原文，已改。先核 tar 是为了在解包前
   就拒掉"镜像给的是别的内容"（省一次 228 MB 的落盘，也不会 tar 解到一半才炸），
   再核权重是因为**真正被加载的是后者**，tar 换个压缩参数重打包就会变、权重不会。
3. **`--with-local-asr` 装完不开开关**。开不开取决于这台机器扛不扛得住，
   是运维看着 `/api/health` 决定的事，不该由安装脚本替人决定。

**还没做的**（不在这七步里）：
- **云端 A/B 不做**（2026-12-01 用户明确拍板）。真实语料的本地 CER 已量两段：
  游戏配音 206.1 s（`docs/ASR-STEREO-AB.md` §真实语料复核：剥标签 0.2617、
  只算识别错误 0.1365）与真实会议 28 分 19 秒（`docs/ASR-MEETING-CER.md`：
  剥语气词 0.1153、只算识别错误 0.046、RTF 0.0887、峰值 618.9 MB）。
  "本地够不够用"因此只能拿绝对值判断，没有同段音频的云端数对照。
  默认关的理由从"没数"变成"数在，但缺同段对照"。
- `test_switch_off_is_byte_identical` —— **2026-12-01 补上了**（`bfe5674`）。
  用 `git show 8d49194:backend/app/ingestion/asr.py` 载旧模块，四种输入各跑两遍，
  比 `Source.model_dump()`（摘掉每次现生成的 `id`）与发给云端的请求体。读不到
  基线时红、不 skip。区分力也验过：改掉模型名 / 切片上限 / 合并策略，用例分别转红。
- 5% 这个阈值的现实校准（见 §8.2 的边界）。`_nearly_identical` 的判据在真实
  语料上修过一次（见 `docs/ASR-STEREO-AB.md`），5% 那层没动。

---

## 10. 上线前验收撞到的两个真缺陷（2026-12-02）

发 v0.9.2 之前拿真实 WAV 跑了一次本地推理，两条路径都撞了。**第二个缺陷把第一个
缺陷的症状藏了起来**，所以先记第二个。

### 10.1 子进程 `ready` 之后崩了，死因被 stderr 尾巴吞掉

`AsrSession._tail()` 里那句 `if drained.is_set(): continue` 原本是想表达"`ready`
之后不再往队列里堆（否则长会话下队列无限长）"，实际写成的是**连
`self._stderr_tail` 也不记了**。于是子进程在 `ready` 之后崩溃时，父进程手上只有
`starting` / `ready` 两行，报出来的是：

```
本地 ASR 子进程提前退出（退出码 1）：{"event": "starting", ...}
{"event": "ready", "load_seconds": 3.18}
```

界面上看到的就是"子进程提前退出"，第一反应是模型坏了。而真实的死因（见 10.2）是
**下一行 stderr**，正好落在被丢弃的那段里。

修法：队列与尾巴分开——尾巴固定 20 行、`ready` 之后照记；队列仍然只在 `ready`
之前堆。另外给退出码配一句前置提示（`_exit_hint`）：`1` 说"加载之后崩了，
常见原因是内存上限或 BLAS 线程数"、`3` 指向 `MINDMAP_ASR_MIN_FREE_MB`、`4` 指向
`fetch-asr-models.sh` 与 `install.sh --with-local-asr`。**提示是前置的一句话，
原始尾巴原样保留**——换成"友好文案替代原话"就又回到查不出问题的状态。

### 10.2 `RLIMIT_AS` 1200 MB 装不下 OpenBLAS 按核数开的线程池

上面那句被吞掉的 stderr 是：

```
OpenBLAS error: Memory allocation still failed after 10 retries, giving up.
```

根因：`asr_worker.ADDRESS_SPACE_LIMIT = 1200 MB`（这个上限本身是对的，实测峰值
393.6 MB、1 小时压测 1.2 GB）通过 `setrlimit(RLIMIT_AS)` 生效，而 onnxruntime 里
的 OpenBLAS 默认按 `nproc` 开线程池——**每多一个线程就多一份地址空间预留**。
24 核开发机上，预留总量超过 1200 MB，于是分配失败、子进程退出码 1。
2C2G 的线上只有 2 核，本来踩不到；但**"只有大机器上才会炸"不是可以留着的缺陷**
——任何一次换机器、加核、在 CI 的 4 核 runner 上跑，都会再撞一次。

实测对照（同一份 4.36 s 的 WAV、同一个模型）：

| 配置 | 结果 |
|---|---|
| 默认（OpenBLAS 按 24 核开线程） | `ready` 之后 `OpenBLAS error: ... giving up.`，退出码 1，**零输出** |
| `OPENBLAS_NUM_THREADS=1` 等五个变量钉成 1 | 转写成功，**1.2 s** |

修法：`asr_local.BLAS_THREADS = 1` + `_child_env()`（父进程环境副本 + 五个线程变量
钉成 1），`Popen(env=_child_env())`，`--threads` 也取同一个常量，两者同源。

**为什么不是"为了稳而牺牲速度"**：`--threads 1` 本来就给了引擎，识别本身单线程；
这层管的是 BLAS 给矩阵乘开的池，语音识别用不到它。钉成 1 之后 4.36 s 音频
1.2 s 转完（RTF 0.28），与之前的实测一致。

**为什么 `env=` 传的是父进程副本而不是最小集合**：子进程要 `PATH`、
`LD_LIBRARY_PATH`、`HF_ENDPOINT` 这些父进程已经从 systemd 拿到的值；
换成 `{"OPENBLAS_NUM_THREADS": "1"}` 会让 sherpa-onnx 的动态库加载挂在一个
和线程数毫无关系的地方。

### 10.3 验收结论

修完之后，Linux（WSL，与生产同发行版内核）上端到端跑通：

- `GET /api/health` → `{"status":"ok","version":"dev","asr_local":"ready"}`
- `POST /api/ingestion/files`（54.4 s 的 8 句 WAV）→ **200，4.76 s**
- 返回的 `Source`：`kind=audio`、`status=parsed`、`duration_seconds=54.4`、
  **9 句** `sentences`（`begin_ms` 从 546 到 52880）、`text` 187 字、
  `content_hash` 64 位（生产路径 `parse_bytes` 出口盖的）
- 进程环境里**没有** `DASHSCOPE_API_KEY`——本地路径确实不依赖云端密钥
- 五条新用例在旧代码上 **5/5 全红**（变异测试），全量后端 4081 passed

### 10.4 线上（2C2G ECS，v0.9.2）实测

`v0.9.2` 上线后在这台 2C2G 的 ECS 上把本地推理真正打开（`MINDMAP_ASR_LOCAL=1`，
模型落 `/var/lib/genai-mindmap/asr-models`），端到端数据如下。**这一节是唯一一份
"生产机、生产 venv、生产 nginx"下的数字**，此前所有实测都在开发机或 WSL 里。

| 项 | 实测 |
|---|---|
| `/api/health` | `{"status":"ok","version":"v0.9.2","asr_local":"ready"}` |
| 首次上传 54.4 s WAV（冷启动，含加载） | **10.3 s** |
| 紧接着再传同一份（热路径） | **6.6 s** |
| 163.2 s WAV（3 倍长，热路径） | **20.3 s**（27 句 / 561 字） |
| 空闲 130 s 后 | 子进程按 `idle-seconds=120` 自行退出，`available` 从 714 MB 回到 **1224 MB** |
| 退出后再传一次 | 冷启动成功，**10.2 s**，文本与首次逐字相同 |

**`content_hash` 跨机器一致**：同一份 54.4 s WAV 在 WSL 与线上算出的都是
`e1eb91f3a59d1f31e8831e0c3973b1a2405e5ed7135362985c840670ce085d91`——解码、重采样、
双声道判据三处任何一处有平台差异，这个值都不会一样。

**内存账要改写**（这是本轮唯一推翻文档旧结论的地方）：文档表格里写的"空闲 363 MB"
是开发机上 `RSS` 的峰值读数，线上实测**常驻 RSS 554 MB / 虚拟地址空间 923 MB**
（`VmSize`）。连跑四次 163 s 长音频后 `VmSize` 涨到 977 MB、`RSS` 609 MB，
**离 `ADDRESS_SPACE_LIMIT = 1200 MB` 还有约 220 MB 余量**——余量在收窄但没破线。
所以：

- 2C2G 上开本地 ASR 是**可行但紧**的：`available` 在子进程常驻期间掉到 710–780 MB，
  这时再来一次 Docling 版面解析（峰值 1.6–2.8 GB）会 OOM——这正是"与 Docling 共用
  `_parse_lock`、顺序跑"这条设计的存在理由，不是保守。
- 1200 MB 的地址空间上限**不该再往上调**：977 MB 的实测值意味着它现在守的是
  "别把整机拖死"，不是"拦住一个本来就该跑完的请求"。真要跑更长的音频，改的是
  `ADDRESS_SPACE_LIMIT` 与 `MINDMAP_ASR_MIN_FREE_MB` 两个数之前先看 `VmSize` 余量。

**一个不是本功能缺陷的现象**：把同一段 54.4 s 录音拼三遍（163 s、27 句、561 字）
拿去生成时，模型在自己的思考里把整段转写重复抄了一遍又一遍，跑到 3.2 万字符仍在
继续（客户端被超时掐断，记成 `cancelled`）。材料本身是"同一段话重复三次"，
模型的重复行为**不是 ASR 的问题**，但这条数据说明：`SHORT_MATERIAL_CHARS = 300`
那道闸把 187 字的转写降级成"主题提示"、转而发起外部检索（实测抓回一条与录音
毫不相干的 openalex 资料）——**短录音做材料时这条路径值得再看一眼**，已记在
`docs/PLAN.md` 的待办里，不在本批修。
