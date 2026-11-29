# ASR 本地推理在 2C2G 上到底行不行（2026-11-29 复测）

`docs/RESEARCH-ASR-LOCAL.md` §8.1 里有两条一直挂着"未验证"：

| 项 | 当时状态 | 需要什么条件 |
|---|---|---|
| Linux / Alibaba Cloud Linux 上跑 | ❌ 全部实测在 Windows | 2C2G ECS 上一台 |
| 2C2G 真实内存压力 | ❌ 433 MB 是在 31.7 GB 机器上量的 | `systemd-run -p MemoryMax=2G` 压测 |

这份文档把这两条补掉，并顺带回答了当时没测的三项（8k 采样率、CPU 争抢、整段 vs 流式的内存差）。

**先说清楚替代品的边界**：手头没有 ECS，所以用 **WSL2 + cgroup 硬限**造了一台"2 vCPU / 2 GiB / 无 swap"的机器（`systemd-run --scope -p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=200%`，`/proc/self/cgroup` 里核对过 `memory.max 2147483648`、`memory.swap.max 0`）。CPU 是 i7-14650HX（P 核约 5.2 GHz 睿频），**比 ECS 上的 vCPU 快**，所以延迟数字是乐观侧；内存是 cgroup 真限，OOM 是真 kill，**这半边结论可用**。§8 会再强调一次哪些不能外推。

---

## 1. 项目现在的 ASR 方案

**一句话**：云端单次调用，一条同步接口同时拿到文本、句级时间戳和词级时间戳，没有本地模型。

`backend/app/ingestion/asr.py`：

| 常量 / 函数 | 值 | 位置 |
|---|---|---|
| `MODEL` | `qwen-audio-3.1-asr-flash`（阿里云百炼） | asr.py:55 |
| `ENDPOINT` | `dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation` | asr.py:53 |
| `MAX_SLICE_SECONDS` | 300（超了切片） | asr.py:50 |
| `SUPPORTED_RATES` | `(8000, 16000)` | asr.py:51 |
| `MAX_WORKERS` | 2（双声道两路并发，见 `_split_stereo` / `_merge_lanes`） | asr.py:61 |
| `REQUEST_TIMEOUT` | 300.0 s | asr.py:58 |
| 入口 | `transcribe_audio(filename, raw) -> Source`，失败抛 `AsrError` → 路由层 422 | asr.py:293 |

配套事实：

- **调用链只有一处**：`backend/app/ingestion/service.py:516` 的 `if kind is SourceKind.audio:` → `transcribe_audio`。`_parse_lock`（service.py:117）目前只包住 `converter.convert`（service.py:314），**音频分支不拿这把锁**。
- **前端产出就是 16k 单声道 WAV**：`frontend/src/audio/recorder.ts` 用 ScriptProcessorNode，`TARGET_RATE = 16000`，`encodeWav` 写 `audio/wav`。本地模型要的采样率前端已经给了，这条路上不用重采样。
- **成本不是问题**：docstring 记的实测是 60 秒 3.1 s、0.00091 元；按每天 1 小时算约 **1.6 元/月**。
- **`backend/requirements.txt` 里没有 sherpa-onnx / soundfile**，`docs/OPTIONAL-DEPS.md:39-40` 已登记为可选依赖。
- **`backend/tests/test_asr.py` 的 29 个用例全部针对云端路径**（`WavSpecTest` / `SliceTest` / `SentenceParseTest` / `ConfigTest` / `TranscribeTest` / `StereoTest` / `ServiceBranchTest`）：WAV 头校验、切片、时间戳平移、双声道合并、错误转换。本地路径一行测试都没有。
- `backend/scripts/asr_switch_check.py` 现在跑出来是三处落点全 OK、退出码 0 —— 它只证明"下手点还在"，不证明接线能跑。

**为什么当初没上本地模型**：`docs/DEPLOY.md:140` 记的理由是 paraformer-zh-small 吃不下长输入（33.8 s 整段 CER 86.4%，60 s 返回空串并抛 onnxruntime Reshape）。**这条只对 Paraformer 成立**，`RESEARCH-ASR-LOCAL.md` §6 已复现，§4 换成了 SenseVoice + Silero VAD。所以"项目没本地 ASR"不等于"本地 ASR 不行"，是那一代模型不行。

---

## 2. 测了什么模型、怎么跑的

- **模型**：`sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17`（int8，量化后约 231 MB）+ `silero_vad.onnx`。
- **安装**：`pip install sherpa-onnx soundfile` 在 Linux x86_64 / cp312 上有现成轮子（`sherpa_onnx` 4.4 MB + `sherpa_onnx_core` 10.4 MB + `.so` 6.43 MB），**不需要编译**。`sherpa-onnx-core` 是 2.0.3 起的独立包，只装主包会缺 `.so`。
- **模型文件放 ext4**（`~/asr_models`），不走 `/mnt/f` 的 9p，避免把文件系统开销算进推理。
- **进程模型**：一次性 Python 子进程，加载 → VAD 切段 → 逐段解码 → 退出，和 `RESEARCH-ASR-LOCAL.md` §7.2 的方案 C 一致（每次重新加载）。
- **峰值口径**：读 cgroup 自己的 `memory.peak`，不是进程 `VmHWM`。两者都记，差得不多（见 §3 分阶段表）。

**测试音频**：仓库里的 `backend/scripts/asr_poc_sample/long_8lines.wav`（54.4 s / 8 句，TTS 合成）及其参考文本，按 ×6、×12 拼接成 324 s、648 s，再用同一份参考文本重复拼出 1800 s、3600 s 的输入。**拼接音频只能测资源，不能测分布式精度**——§5 会讲清楚。

---

## 3. 内存：分阶段的账

### 3.1 一次 54 秒转写的分阶段占用

同一个进程里逐步推进，每步同时记 RSS 与 cgroup peak：

| 阶段 | RSS | cgroup peak |
|---|---|---|
| 空 Python | 24 MB | 27 MB |
| `import sherpa_onnx` | 35 MB | 34 MB |
| 加载 SenseVoice 识别器 | 330 MB | 331 MB |
| 建 Silero VAD | 332 MB | 331 MB |
| 解完 54 s（8 句） | **363 MB** | **350 MB** |

**约 330 MB 是模型权重的固定成本，剩下的推理增量约 20–35 MB。** 这个数和 31.7 GB 主机上量的 333.6–361.3 MB 基本一致 —— 说明当年"大内存机器上量的小模型，换到小内存机上会不一样"的担心，对这张 int8 模型**不成立**。

`memory.peak` 里混了模型文件与 WAV 的 page cache（可回收），所以它比 RSS 略低或接近；**真正跑不动的是 RSS**，这也是后面配余量时用的口径。

### 3.2 时长：整段缓存 vs 流式

PoC 现在是"把整个音频读进内存 + 所有 VAD 段攒完再逐段解码"，这是**缓存式**。改成"分块喂 VAD、解完一段丢一段"是**流式**，两者精度完全一样（结果逐字相同），只是内存曲线不同：

| 音频时长 | 缓存式峰值 | 流式峰值 |
|---|---|---|
| 54 s | 421 MB | 348 MB |
| 648 s | 508 MB | 355 MB |
| 1800 s | 634 MB | 389 MB |
| 3600 s | **834 MB** | **442 MB** |

- 缓存式**时长线性涨**：1 小时音频光音频+分片缓冲就吃掉 ~480 MB。
- 流式**基本平坦**：1 小时只比 1 分钟多 ~94 MB。

**所以要落本地，`long_8lines.wav` 那种"整段读进来"的写法不能进生产**，必须分块。这一条是本次新增的硬约束，旧文档 §7.2 没有。

### 3.3 和别的进程一起活着

2C2G 上后端不是只有 ASR。空闲常驻（`DEPLOY.md:450`）：后端 150–250 MB、PostgreSQL 45–67 MB。用 ballast 分配模拟这些常驻，再起 ASR 子进程（1 小时音频、流式）：

| 场景 | cgroup peak | 结果 |
|---|---|---|
| 800 MB ballast + ASR（3600 s，流式） | **1137 MB** | 成功 |
| 800 MB ballast + ASR（3600 s，缓存式） | **1578 MB** | 成功，但见 §3.2 |
| 1600 MB ballast + ASR | **1995 MB** | 成功（已贴边） |
| 1900 MB ballast + ASR | — | **被 OOM kill** |

**边界很清楚：在 2 GB 里先占 1.6 GB 再起 ASR 还能活，占到 1.9 GB 必死。** 而文档里 Docling 解析 DOCX/PPTX 的峰值是 600 MB–1 GB（`DEPLOY.md:450`），PDF 版面模型更是 1.6–2.8 GB（`service.py` 开头，这也是 PDF 不走 Docling 的原因）。

**结论 1：音频转写必须和文档解析互斥。** 这不是"最好这样"，是算出来的：600 MB（后台）+ 1 GB（Docling 峰值）+ 400 MB（ASR）已经越线。旧文档 §7.2 的第 3 条约束在 cgroup 实测下**依然成立**，而且更硬。

### 3.4 并发

- 2 路 54 s 同时跑（各 360 MB）：都成功，wall 没变慢。
- 7 路 54 s 同时跑：也没被 OOM kill。

但**这两条要打折**：cgroup 的 MemoryMax 只管总量，7 路 × 360 MB ≈ 2.5 GB 本该超限，实际却过了——因为 int8 模型加载后大量页是**跨进程共享的 file-backed page cache**，7 个进程并不等于 7 份 360 MB。换句话说，"并发不会按倍数吃内存"这条成立，但**它的成立依赖于共享页**，一旦把模型按进程私有 mmap 或换成 fp32，账就不一样了。**不要拿这个结果去开 2 路以上的并发**，理由在 §4：CPU 会先不够。

- 12 次连续请求 soak：RSS 稳定在 **414.8–487.9 MB**，无单调上涨；单次 asr 耗时 1.74 → 1.96 s 缓慢上升（长尾可接受）。

---

## 4. CPU 与延迟

### 4.1 线程数：2 核上 2 线程最优

| 音频 | threads | 纯推理耗时 | RTF |
|---|---|---|---|
| 54.4 s | 1 | 2.97 s | 0.0593 |
| 54.4 s | 2 | 1.72 s | 0.0361 |
| 324.4 s | 2 | 10.47 s | 0.0361 |
| 324.4 s | **4** | 14.24 s | **0.0478** |
| 648 s | 2 | 17.5 s | 0.0307 |
| 1800 s | 2 | 52.3 s | 0.0322 |
| 3600 s | 2 | 96.2 s | 0.0298 |

- **RTF ≈ 0.035 且不随时长恶化** —— 长音频没有退化，VAD 分片把问题切开了。
- **threads=4 在 2 vCPU 上更慢**（0.0478 vs 0.0361，慢 32%）。这条和第三方实测（8 线程反而比 4 线程慢）方向一致。**线程数必须跟核数走，不能照抄 PoC 的 `num_threads=4`。**

### 4.2 加载成本与冷缓存

- 加载识别器：**0.94–1.38 s**（含 `drop_caches` 后的冷读）。231 MB 模型读一次盘不是瓶颈，**方案 C 的"每请求重新加载"在当前硬件上依然成立**。
- 但也别把它当成永远免费：ECS 的盘 IOPS 比本机 NVMe 低一个量级，冷启动 1–2 s 是可预期的乐观值。

### 4.3 另一个 vCPU 被占满时

这是 2C2G 上真正会发生的场景（后端在处理别的请求、PG 在写盘）。在 cgroup 里另开 2 个忙循环占满 2 个 vCPU，再跑 648 s 转写：

| 条件 | 耗时 | RTF |
|---|---|---|
| 独占 2 vCPU | 21.6 s | 0.0307 |
| 另 2 个 vCPU 忙循环 | **46.7 s** | **0.0721** |

**争抢下慢 2.16 倍，退化到 RTF ≈ 0.072。** 60 秒录音 ≈ 4.3 s，1 小时录音 ≈ 4.3 分钟。功能上仍然可用，但**这是"最多一个"，不是"两个也行"** —— 两路 ASR 同时跑，RTF 会接近 0.14，60 秒录音要 8 秒以上。

---

## 5. 精度：能说什么，不能说什么

用仓库自带 TTS 合成音频：

| 音频 | CER | 字数 |
|---|---|---|
| 54.4 s / 8 句 | **0.0058** | 9 个预测句 vs 8 个真值句 |
| 324.4 s / 48 句 | **0.0029** | ref 1032 / hyp 1032，54 句 |

**这两个数字只能支撑一个结论：长音频不会系统性丢字**（对照 Paraformer 的 86.4% CER 和空串）。**不能外推到任何真实场景**——TTS 音频是单人、无噪、标准普通话、语速均匀、无专业术语。真实会议录音（远场、多人、口音、术语）的 CER 这次没测，`RESEARCH-ASR-LOCAL.md` §8.1 那一条依然挂着"未验证"。

另外两个已知精度事实（来自 PoC 报告，本次未变）：

- `end_ms` 是**推导值**（取下一句首 token 的起点），中位误差 ±0.2 s、p90 1.41 s、最坏 1.43 s。云端那条路 `end_ms` 是模型直接给的。
- 云端给**词级**时间戳，本地只给 token 级 + 推导句级。

---

## 6. 8k 采样率：能，且不用重采样

`asr.py:51` 声明支持 8000 与 16000。PoC 早年的限制是"非 16k 直接 400"，这次补测：

| 输入 | 结果 |
|---|---|
| 16k 音频，声明 16000 | 正确 |
| 同上，抽点降到 8k，声明 8000 | **完全相同的文本** |
| 8k 样本，错声明成 16000 | 也能出字 |

**SenseVoice 对输入采样率不敏感**，所以本地路径**不需要写重采样**就能接住现有的 8k / 16k 两种入口。这条推翻了 `RESEARCH-ASR-LOCAL.md` §8.1 里"8k 未测、要重采样逻辑"的假设——**省掉一个模块**。

（仍要保留 WAV 头解析，因为要拿到真实采样率与时长；只是不再需要 `scipy.signal.resample` 之类。）

---

## 7. 可行性判定

**2C2G 上本地 ASR 可行，但可行的是"一个进程、一次一个、与文档解析互斥、流式分块"的形态。**

| 判据 | 结果 |
|---|---|
| 内存够不够 | ✅ 360 MB 峰值，与 800 MB 常驻共存实测 1.14 GB，2 GB 有余量 |
| CPU 够不够 | ✅ RTF 0.035 独享 / 0.072 争抢；60 s 音频 2–4 s，与云端 3.1 s 持平或更好 |
| 长音频 | ✅ 1 小时流式 442 MB、96 s（RTF 0.030），无退化 |
| 时间戳 | ⚠️ 只有 token 级 + 推导句级，`end_ms` ±0.2 s 中位 / ±1.4 s 最坏；**没有词级** |
| 精度 | ⚠️ TTS 上 CER 0.3–0.6%，真实录音未知 |
| 采样率 | ✅ 8k / 16k 都能直接吃 |
| 依赖 | ✅ Linux 有轮子，不用编译；模型 231 MB 一次性下载 |

**落地必须带这四条（比旧文档 §7.2 多一条、改一条）：**

1. **一次只允许一个 ASR 子进程**（信号量或文件锁）。并发不爆内存（共享页），但会把 RTF 推到 0.14，体验先崩。
2. **ASR 与 `_parse_lock` 互斥**：拿**同一把** `service.py:117` 的锁，不要新加一把。600 MB 后台 + 1 GB Docling 峰值 + 400 MB ASR 已经越过 2 GB。
3. **必须流式分块**，不能沿用 PoC 的"整段读入 + 全部分片攒完"：1 小时音频两种写法差 392 MB（442 vs 834）。
4. **`num_threads` 跟核数走，2C 上取 2**；写死 4 会慢 32%。

**时长上限可以放宽到 1 小时**（旧文档建议沿用 300 s）：RTF 平坦、流式内存平坦，300 s 这个限制是云端时代的切片约束，本地没有等价理由。放宽的前提是第 3 条做到了。

**开关默认必须关**（`asr.py` 里新增 `_local_enabled()`）：线上 venv 没装 sherpa-onnx，导入即炸。

**顺带一处旧账**：`docs/DEPLOY.md:213` 写的是"语音转写峰值 250 MB"。那是云端路径（只持有音频与 JSON）的数；真上本地模型要改成 **360 MB**，并且要补一句"与 Docling 解析互斥"。不改的话，内存预算表会少算 110 MB —— 恰好是 OOM 边界上的那 110 MB。

---

## 8. 明确没验证的

| 项 | 状态 | 为什么 |
|---|---|---|
| **真 ECS / Alibaba Cloud Linux 跑过** | ❌ 仍是 WSL2 Ubuntu 内核 6.6 | 无机器。内核、glibc、onnxruntime 的 NUMA/THP 行为可能与云上不同 |
| **`memlock` / 无 swap 的真实云盘行为** | ❌ 只模拟了 `MemorySwapMax=0` | ECS 上 swap 通常是关的，方向一致但没在真机核对 |
| **真实会议录音 CER** | ❌ | 只有 TTS 合成音频 |
| **与 `qwen-audio-3.1-asr-flash` 的 A/B** | ❌ | 需要 `DASHSCOPE_API_KEY`，本机没有 |
| **延迟数字的可移植性** | ⚠️ 偏差在乐观侧 | 本机 P 核睿频约 5.2 GHz，ECS vCPU 普遍 2.5–3.5 GHz。**按 §4.1 的 RTF 乘以 1.5–2 做预算更稳**（60 s 音频 ≈ 3–4 s，1 小时 ≈ 2.5–3.5 分钟） |
| **多实例/多 worker 下的锁行为** | ❌ | 现在部署是单进程；`_parse_lock` 是 `threading.Lock`，跨进程不生效。哪天上 uvicorn 多 worker，这条要重做 |
| **FunASR-Nano / Qwen3-ASR** | ❌ 未实测 | Fun-ASR-Nano 官方明确 `timestamps: none` 且不支持流式，直接淘汰；Qwen3-ASR 导出后无时间戳，同样淘汰 |

**一句必须点明的偏差**：这次没有一台真的 2C2G ECS。内存结论我有把握（cgroup 是同一套内核机制、OOM 的行为也是真的），**CPU 结论要打折**，按 §4.1 的 RTF 乘 1.5–2 用。

---

## 9. 该不该切

技术上可行不等于该切。原来的判断没变，这里只补数字：

| 维度 | 云端 `qwen-audio-3.1-asr-flash` | 本地 SenseVoice + VAD |
|---|---|---|
| 60 s 音频 | 3.1 s | 2.1–3.5 s（实测）→ ECS 上估 3–4 s |
| 1 小时音频 | 未测（超出 `MAX_SLICE_SECONDS=300`，要切片多次调用） | 96 s → ECS 上估 2.5–3.5 min |
| 时间戳 | 句级 + **词级** | token 级 + 推导句级 |
| 内存 | 0 | **360 MB 峰值 × 必须与文档解析互斥** |
| 钱 | 1.6 元/月 | 0（吃 CPU 与内存） |
| 录音内容 | 上传到阿里云 | 不出机器 |

**换的正当理由只有两个：录音不出机器、不受限流/欠费影响。** 省钱不是理由（1.6 元/月）。代价是明确的三样：360 MB 峰值、与文档解析互斥、没有词级时间戳。

**建议仍是"可切换的第二条路，先不换默认值"**：加 `MINDMAP_ASR_LOCAL` 开关（默认关）、接互斥锁、补本地路径的测试（现在 `test_asr.py` 的 29 个用例全是云端）、拿 3–5 段真实会议录音做 A/B，再决定默认值。

---

## 复现

全部实测脚本在 `.agents/worktrees/asr-2c2g-feasibility/.agents/`（**未提交，属临时探针**）：

| 脚本 | 作用 |
|---|---|
| `wsl_setup.sh` / `wsl_local_wheels.sh` | 离线装 sherpa-onnx（Windows 侧下轮子、`uv pip install --offline --find-links`） |
| `wsl_verify_limits.sh` | 核对 cgroup 里 `memory.max` / `swap.max` 真是 2G / 0 |
| `wsl_floor.sh` | 整段缓存 vs 流式，按时长扫内存 |
| `wsl_oom.sh` | ballast 阶梯，找 OOM 边界 |
| `wsl_stage.sh` | 分阶段 RSS / cgroup peak |
| `wsl_cpu.sh` / `wsl_duration.sh` | 线程数与时长扫描 |
| `wsl_gaps.sh` | 冷缓存加载 + CPU 争抢 |
| `wsl_sr.sh` | 8k / 16k 采样率 |
| `cer_probe.py` / `cer320.py` / `soak_probe.py` | CER、320 s 精度、12 次 soak |

WSL 侧探针：`~/probes/stream_probe.py`（流式/缓存两模式 + ballast）、`~/probes/stage_probe.py`、`~/probes/load_probe.py`、`~/probes/sr_probe.py`。模型在 `~/asr_models/`。
