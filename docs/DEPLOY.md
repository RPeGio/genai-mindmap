# 部署与依赖

> **这份文档是给"要部署到服务器的人"写的**，它按依赖清单组织，不按步骤组织。
> 如果你只是**想在本地把它跑起来看一眼**，别读这一份——读
> [QUICKSTART.md](QUICKSTART.md)：五步、每步都有一句可执行的判据，其中第 4 步是
> 一条命令（`backend\scripts\start-dev.bat`）就把"找 Python、探库建库、拷
> `.env`、起后端与前端"全做完（**表由后端启动时自己建**，见 QUICKSTART §常见误解：
> 表不用你建）。**不设任何密钥也能走到"浏览器里有一张图"**（demo 模式）。
>
> 两条路的差别不是详略，是**约束不同**：本地开发要快、要能随便改；
> 部署要稳、要能被 systemd 拉起、要能被 nginx 反代。这份文档管的全是后者。
> 想一条命令起三件（PG + 后端 + 前端）另有 `docker compose up` 那条，
> 见 [DOCKER.md](DOCKER.md)——**那一套没有在真机上验证过**，理由与逐条清单在它的
> 第 7 行与第 9 节。

## 1. Python 依赖

```bash
cd backend
pip install -r requirements.txt
```

八项全部是请求路径上的硬依赖，缺任何一项都会让对应功能不可用（`tests/test_dependencies.py` 会守住这一点）。语音转写复用 `httpx`，不需要额外 SDK，也不依赖 websockets 客户端。

## 2. 系统依赖：LibreOffice

**只有 `.doc` 和 `.ppt` 需要它**，其余格式没有它也能正常工作。

```bash
# Debian / Ubuntu
sudo apt install -y libreoffice-writer libreoffice-impress
# Windows
winget install TheDocumentFoundation.LibreOffice
```

占用约 **1.5 GB 磁盘**。装好后 `soffice` 通常在 PATH 里；不在的话用环境变量指定：

```bash
MINDMAP_SOFFICE_CMD=/usr/bin/libreoffice
MINDMAP_SOFFICE_CMD="C:\Program Files\LibreOffice\program\soffice.exe"   # Windows
```

没装时的行为：上传 `.doc` / `.ppt` 返回 422，错误文案里带上面那两条安装命令，**不会静默降级成空内容**。

## 3. 环境变量

全部经 `os.getenv` 读取，`.env` 文件**不会**自动加载，必须在启动前设入进程环境。样例见 `backend/.env.example`。

| 变量 | 默认 | 说明 |
|---|---|---|
| `MINDMAP_LLM_MODE` | `demo`（仅 PDF 视觉这条） | `demo` 不联网走本地占位；`model` 才调模型。**PDF 视觉提取只在 `model` 下工作**。agent 生成只认显式的 `demo`：不设这个变量不会自动降级成占位图，缺模型配置会直接报错 |
| `MINDMAP_LLM_BASE_URL` | — | 模型服务地址，须以 `http://` 或 `https://` 开头。**可被页面内的设置面板覆盖**（见下） |
| `MINDMAP_LLM_API_KEY` | — | 密钥。**可被页面内的设置面板覆盖**（落库为明文，与 `EnvironmentFile` 同一信任边界） |
| `MINDMAP_LLM_MODEL` | — | 模型名，由服务商决定。当前线上用 `z-ai/glm-5.3-flash`（经 `https://api.commandcode.ai/provider/v1`），先前用 `deepseek-flash`。**可被设置面板覆盖** |
| `MINDMAP_PG_DSN` | 一条完整连接串，缺省 `postgresql:///mindmaps?host=/var/run/postgresql`（走本机 Unix socket） | PostgreSQL 连接串，**原 `MINDMAP_DB_PATH`（SQLite 文件路径）已废除**。不拆成 `MINDMAP_PG_HOST/PORT/DB/USER/PASSWORD` 五个变量：拆开就要处理"配了三个漏了两个"的半配置，而 psycopg 的 DSN 本来就能表达全部组合。改名不只是换个地址：cookie 签名密钥从这条串派生，所以升级后所有既有会话失效一次——这是预期行为，不是 bug，写进发布说明 |
| `MINDMAP_SOFFICE_CMD` | 自动探测 | 可选，LibreOffice 可执行文件路径 |
| `DASHSCOPE_API_KEY` | — | 云端语音转写用。阿里云百炼控制台创建，`sk-` 开头。**本地模式不需要它** |
| `MINDMAP_ASR_LOCAL` | `0`（关，走云端） | 改成本机转写（SenseVoice + Silero VAD）。见第 6 节 |
| `MINDMAP_ASR_MODEL_DIR` | `/var/lib/genai-mindmap/asr-models/sense-voice` | 识别器目录，需含 `model.int8.onnx` + `tokens.txt`。`fetch-asr-models.sh` 装到这个名字**固定**的子目录里（换模型只换目录里的文件，路径不变） |
| `MINDMAP_ASR_VAD_MODEL` | `/var/lib/genai-mindmap/asr-models/silero_vad.onnx`（**模型根目录**下，不在 `sense-voice/` 里） | 切句用的 VAD 模型 |
| `MINDMAP_ASR_LANGUAGE` | `auto` | 识别语言。模型是 zh/en/ja/ko/yue 五语种，`auto` 自动判；只收中文时钉 `zh` 略快，钉死会让英文/日文段落按中文解码 |
| `MINDMAP_ASR_IDLE_SECONDS` | `120` | 子进程空闲多久后退出、把 390 MB 还回去。`0` = 永不退出 |
| `MINDMAP_ASR_MIN_FREE_MB` | `512` | 可用内存低于此值就拒绝转写（子进程里另有一道看门狗） |
| `MINDMAP_NLI_ENABLED` | 空（关） | 引用核验的第三层（语义蕴含打分）。需同时配 `MINDMAP_NLI_MODEL_DIR` |
| `MINDMAP_NLI_MODEL_DIR` | — | 含 `model.onnx` / `tokenizer.json` / `config.json` 的目录 |
| `MINDMAP_NLI_MIN_FREE_MB` | `300` | 可用内存低于此值就不加载模型（仅 Linux 可检测） |
| `MINDMAP_LIBRARY_SEARCH` | `1` | 生成时要不要从本地知识库捞材料。**线上按演示口径置 `0`**（纯展示，等记忆模块落地再开）；它不影响 `GET /api/knowledge/library` 只读入口 |
| `MINDMAP_LIBRARY_REMEMBER` | `1` | 生成时把用到的材料收进知识库（只认 `"0"` 为关）。与上面那个开关独立 |
| `MINDMAP_NEO4J_URI` / `_USER` / `_PASSWORD` / `_DATABASE` | `bolt://127.0.0.1:7687` / `neo4j` / 空 / `neo4j` | **Neo4j 图存储的连接**，四个里只看密码判"用不用图"（`graph_store.configured()`）：不填密码就整条图路不走，本机零新增常驻。托管实例（AuraDB）用 `neo4j+s://<实例id>.databases.neo4j.io`——`neo4j+s` 是带 TLS 的路由方案，驱动按 scheme 自己选，代码不用改；**AuraDB 的库名不是默认的 `neo4j`**：Free 档库名就是实例 id（与 URI 里那段相同），`_DATABASE` 必须显式设成它。开关组合见第 13 节 |
| `MINDMAP_GRAPH_OUTLINE` | `1`（开） | 材料抽不出章节目录时，用图谱里的概念清单定骨架。**唯一默认开的图开关**，唯一有实测收益的出口（骨架忠实度 0% → 27.5%，`docs/GRAPH-OUTLINE.md`）；没配 Neo4j 时静默不生效，只留一条 `GRAPH_SKIP_*` 诊断 |
| `MINDMAP_GRAPH_INGEST` | 空（关） | 生成时把检索回来的材料抽进图谱——图的数据来源。要连接那一行 + `MINDMAP_GRAPH_EXTRACTION=1` 才真的抽；用户可以在「我的偏好」里单独关掉 |
| `MINDMAP_GRAPH_EXTRACTION` | 空（关） | 实体关系抽取的总开关：每份材料约 20 次 LLM 调用。不开它，入图只会切块不写实体（日志如实记账）；不开入图它就没有消费者，两个一起开才有意义 |
| `MINDMAP_GRAPH_SEARCH` | 空（关） | 图谱接进检索融合。**实测零收益（主指标逐位相同），保持关**，判词见 `docs/DELIVERY-STATUS.md` §2.4 |
| `MINDMAP_GRAPH_SKELETON` | 空（关） | 图谱两段式骨架（骨架那次调用整个换成图谱，不调模型）。A/B 没转正（覆盖率没上去、detail 掉一半，`docs/GRAPH-TWO-PASS.md`），保持关 |
| `MINDMAP_EXTERNAL_PROXY` | `http://127.0.0.1:7897`（代码兜底值；`deploy/install.sh` 的首装模板写 `none`） | **只给外部检索用**的代理（维基、arXiv、OpenAlex、Crossref、百科）。不设时会兜底猜本机 Clash 端口，在服务器上那是错的——表现是五个源全部连不上、上层只看到"没搜到外部资料"，所以走兜底时日志会告警一次。**首装模板默认写 `none`（直连）而不是留空**：直连只丢维基一条，其余四个源照常可用；留空则是把"丢一条"换成"全挂"。设 `none` / `off` / `direct` 表示显式直连。**不要用 `HTTP_PROXY`/`HTTPS_PROXY` 代替它**：那两只会被其余 9 处 httpx 客户端读走，把模型调用、ASR、视觉提取、embedding、rerank 一起塞进代理。见第 11.5 节 |
| `MINDMAP_DEEPSEEK_TOOLS_PROXY` | `none` | DeepSeek 那两个外部检索接口的代理，**与上面那条反向**：默认直连。实测它们要直连才通，塞进代理等于让它永远失败 |
| `MINDMAP_SETTINGS_ALLOW_PRIVATE` | 空（关） | 允不允许把模型地址指向本机 / 内网。关着时"测试连接"与生成都会拒（`probe._refuse()`），因为**这个面能用已存密钥当内网探针**。要连 Ollama / LM Studio / 同机自建端点就设 `1`；它同时放开本机与内网，没有更细的粒度。**云元数据地址（`169.254.169.254`、`metadata.google.internal`、`100.100.100.200` 等）这个开关也打不开**——那里没有模型，只有临时凭证 |
| `MINDMAP_FREE_TIER` | ——（**2026-12-03 起废弃**） | 曾经的"免费模型发现/替换"开关（借用部署方配置的人被换成 `:free` 模型），整条路已删除：目录与端点会脱节（实测目录里的模型在端点 404，而 404 不在候选回退集合里，整单失败），详见 `docs/FREE-MODELS.md` 顶部的废弃说明。环境变量留着不报错、也不再有作用 |
| `MINDMAP_FREE_TIER_API_KEY` | 空（关） | **公共免费密钥**：配了它就有"每 IP 每天 N 次免费生成"，没配就完全没有额度这回事。它本身就是开关（不再有单独的 `MINDMAP_FREE_QUOTA`——那只会多出"配了钥匙忘开开关"的状态）。用的是**部署方那把钥匙**，所以只有"没有自己密钥"的人会走到；且地址也必须是部署方选的（`base_url_source` 是 `instance`/`env`），**调用方自己写的地址永远领不到这把钥匙**。2026-12-03 起，借它的人**地址与模型跟部署方配置走**（`store.resolve()` 只认部署方那两件），**思考档位例外：跟随用户自己的「深度思考」开关**（关掉就发 `off`，没选过用 `low`）——2026-12-05 之前档位也是钉死的，于是免费档里那颗按钮是死的（点了不生效，也关不掉）。详见 `docs/FREE-MODELS.md` |
| `MINDMAP_FREE_QUOTA_LIMIT` | `3` | 每个 IP 每天的免费次数上限（1–100）。写错或越界退回 3 并留一条 warning |
| `TZ` | （系统默认） | **部署这台机器时建议显式设成 `Asia/Shanghai`**：免费额度按**本地日期**跨天重置，容器/systemd 默认是 UTC 的话"明天"会从北京时间早八点开始 |

**四个 `MINDMAP_LLM_*` 的优先级：当前身份自己的页面设置 > 本站共享设置 > 环境变量 > 未配置。** 回落是**逐字段**的——只改了模型名、地址与密钥仍从环境变量来。面板保存后立即生效（1 秒 TTL 的进程内缓存，按 owner 分键，单 worker 下等于即时；多 worker 时另一个进程最多滞后 1 秒）。`MINDMAP_LLM_MODE` **不进库**：它是部署方定的"这台机器要不要联网"，面板只显示、不能改。面板只接受 OpenAI 兼容接口（实际请求的是"地址 + `/chat/completions`"）。密钥只回打码值（`…abcd`），要清空必须显式声明。**打码值不是密钥**：把它原样 `PUT` 回去会被拒（400 `settings_api_key_masked`）而不是当成新密钥存下来——否则库里那把真密钥会被字面量顶掉，而接口照旧说"已配置"、之后每次调用都 401。这条对直接调接口的人尤其重要：界面上那个值只出现在 placeholder 里，正常点击不会提交它。

**模型配置按人分开存（BYOK）。** `model_settings` 的主键是 `owner`：`''` 是**本站共享配置**（游客免费额度用的就是它），`user:<id>` 是某个账号，`guest:<id>` 是某台浏览器的游客。**游客也能存自己的密钥**——他不想填而已，不是不许。回落链见上一条，中间那一档（共享配置）必须存在，否则刚注册、还没填密钥的人一条路都走不了；它只在你自己缺那个字段时生效，不然 BYOK 会被公共配置永久盖住。`api_key_source` 因此多一档 `instance`（借来的），与 `saved`（自己的）分开报——合并会让"清除自己那行、回到公共配置"变成不敢点的按钮。

**部署方 = 这台机器上第一个注册的账号**，没有 `MINDMAP_ADMIN` 环境变量。只有他能改共享那一行（`PUT` 带 `scope: "instance"`，别人 403 `settings_forbidden`），也只有他能看见它（`GET` 的 `instance` 字段，别人是 `null`）。判定按 `created_at`、`id` 兜底，登出不影响；他删号之前别把这件事忘了——台上只有一个账号时，那个账号就是部署方。老库（单行 `CHECK (id = 1)`）启动时自动迁移成 `owner = ''` 那一行，两段式可续、幂等，搬迁过程中进程被杀下次会补完。

**改地址之后保存会带一句 `notice`**："上次「测试连接」的结论对新地址不成立，建议现在点一次"。只提醒不阻拦——"先把地址填好、等供应商开白名单"是正常操作，强制先测通会把这条路堵死。同值重复保存、以及从"什么都没配"到"填了个地址"的首次配置都不提醒（没有旧结论可作废）。

**地址不许指向本机 / 内网 / 云元数据地址。** 这个面最贵的失误不是"填错"，是"被改写"：无鉴权时 `PUT` 换掉 `base_url`、再 `POST /model/test`（空 body 走回落生效值这条免费路径），已存密钥就随 `Authorization` 头送到了那个地址——攻击者既不需要知道密钥，也不需要读得到响应。所以现在有三道：门禁要求这一面**必须有身份**（`backend/app/auth/gate.py`，nginx 那层 Basic Auth 已弃用）；`backend/app/settings/probe.py::_refuse()` 在发请求**之前**拒掉本机、内网、链路本地、保留地址（`MINDMAP_SETTINGS_ALLOW_PRIVATE=1` 可放开，见上表）与云元数据地址（开关也打不开）；公网地址必须 `https://`（`http://` 会让密钥明文过中间每一跳；私网不查这一条，本机 Ollama 常开在 http）。它仍不是"防住内网"的完整方案（DNS rebinding、302 跳内网、公网域名解析到私网都挡不住），挡的是成本最低的那一步。

**密钥与地址绑定（`api_key_host`）——第二层，挡"已经改好地址"之后的安静形状。** 上面那些挡的是"填个地址就把密钥送出去"，发生在测试连接那一刻。但还有一个形状不经过测试连接：改完地址（这一步本来没有密钥出门），下一次**正常生成**就会带着库里那把密钥去访问新地址。所以 `model_settings` 多一列 `api_key_host`，记"这把密钥被哪台主机保存过"，`store.resolve()` 只在当前生效地址的主机名与锚点一致时才交出明文；不一致时 `api_key_source` 变成 `unbound`、`api_key` 为空、`configured` 变 `false`，界面上那一栏提示"重新粘贴一次"。

三个边界：① **只比主机名**，不比端口与路径——`/v1` 换 `/v2`、Ollama 11434 挪到 11435 都不该逼人重填，为这些变动弹提示只会训练出"看到提示就再粘一次"的习惯；换主机才意味着"换了一个会收到这把密钥的对方"。② 锚点**落库**而不是每次读时算，算的话它会跟着新地址一起漂，绑定等于不存在。③ 老库升级时该列补成空串，此时按那一行自己的 `base_url` 兜底——否则升级当天所有人的已存配置会一起被判成"未配置"。重新粘贴一次密钥就是唯一的恢复动作，`POST /model/test` 在这个状态下回 400 `settings_key_unbound` 并且**一个字节都不发**。

**免费档（`MINDMAP_FREE_TIER`）已于 2026-12-03 废弃**：不再有任何"免费模型发现/替换"——借公共免费密钥的人生成用的就是部署方配的**地址与模型**（`store.resolve()` 只认部署方那两件），**思考档位跟用户自己的开关走**（2026-12-05 改；此前钉死，导致免费档里那颗「深度思考」按钮点不出效果）。为什么废与替代口径见 `docs/FREE-MODELS.md`。`RunBudget.max_seconds` 默认 **1800 秒**（上限 3600，见 `backend/app/agent/contracts.py`）是当年照免费档的实测耗时放宽的，现在保持不变：**前端根本不发 `budget`，所以这个默认值就是实际生效值**，慢速付费模型同样需要这个余量。

**公共免费额度（`MINDMAP_FREE_TIER_API_KEY`）：每 IP 每天 N 次（`MINDMAP_FREE_QUOTA_LIMIT`，默认 3）。** 配了这把钥匙，没有自己密钥的人就能借它生成，`api_key_source` 报 `public`。五件要知道的事：

1. **按 IP 认人**（`X-Real-IP` 优先，其次 `X-Forwarded-For` 的最后一跳，最后 socket 对端）。按 cookie 的话清一下就重置，按账号的话注册一个就重置——两种都让"限 3 次"变成空话。代价是同一 NAT 后面的人共享一个池，**校园网就是这个情况**。

   **这一条成立的前提是"后端不能被直连"**：`X-Real-IP` 是请求方自己写的头，两份 nginx 配置都写 `X-Real-IP $remote_addr` 覆盖它——默认部署下客户端改不了。但 `deploy/genai-mindmap.service` 把 uvicorn 绑在 `127.0.0.1`、compose 只 `expose` 不发布端口，这两件事**不是安全余量，是这个机制的组成部分**。如果有人把 8000 端口直接放出去（或者外层反代忘了覆盖这个头），每次换一个 `X-Real-IP` 就能把"每天 3 次"变成无限（审查实测：同 IP 第 3 次 429，换头之后全部 200）。登录限速不受影响——它按 IP 与账号两个桶取严，伪造这个头只能刷新 IP 桶，动不了账号桶。
2. **扣在开流之前**（`runs.begin` 之前），所以并发请求不会都看到"还剩 1 次"；代价是失败那次可能白扣一格，所以收尾时"最后没有候选"会 `refund()` 回去——**半棵树交付算有产出、照扣**（那一次真的调过模型）。
3. **用完了先看能不能回落，回落不了才是 429 `free_quota_exhausted` + `Retry-After`（到明天零点的秒数）**。判据是 `store.can_fall_back_to_own_key()`：用户关掉免费档之后**确实能配起来**（有密钥、有地址、有模型名、地址是 http(s)），就改用他自己那份配置把这轮跑完，`api_key_source` 报 `saved`，**done 帧带一句「免费额度用完，改用你自己的密钥」**——回落不能静默，否则用户以为还在用免费额度。接不上（没存密钥 / 密钥和当前地址对不上）就一个字都不调：429、不开流、不建 `runs` 行；文案按这两种情况分开写（没密钥 → 去面板填；存了但接不上 → 去面板确认地址与密钥）。界面上的失败卡片把重试按死。
4. **降级方向是放开**：额度表读写失败当作还有额度。反过来会把所有人关在门外，而攻击者没法让表坏掉（他得先拿写锁）。
5. **换免费档服务商时，密钥 / 地址 / 模型名三件必须一起换**。公共档的 base 与 model 取的是 `instance`/`env`（`store._free_tier_base()` 只接受这两档），所以只把 `MINDMAP_FREE_TIER_API_KEY` 换成新服务商的 key、而 `MINDMAP_LLM_BASE_URL` / `MINDMAP_LLM_MODEL` 还是旧服务商的，等于把新 key 发给旧服务商——**免费档全体 401**，而且账单还落在旧账号上。换成 DeepSeek 免费档的完整口径见 `docs/FREE-MODELS.md`。

**地址必须是部署方选的，这是这一档的安全前提。** 判据是 `base_url_source ∈ {instance, env}` **且** `api_key_source ∈ {instance, env, unset}`。只看"没有自己的密钥"是不行的：那样任何人 `PUT /api/settings/model {"base_url": "https://attacker.example/v1"}`（**不带密钥**，连 `settings_key_unbound` 都不经过）就能把公共钥匙领走——这正是 P0-1 修过的形状，而且只要一步。用户自己写地址却不填密钥时**不给他公共钥匙**，`configured` 为假、界面说"去填密钥"，这是加公共额度之前的行为。

## 4. 各格式的依赖与耗时

| 格式 | 依赖 | 耗时量级 | 说明 |
|---|---|---|---|
| `.pdf` | `pymupdf` + 模型 | 约 5–10 秒/页 | 逐页渲染后视觉识别；页数由上下文预算算出（`CONTEXT_TOKEN_LIMIT`），另有 300 页护栏 |
| `.docx` `.pptx` `.xlsx` `.html` `.md` | `docling` | 1–2 秒 | 读结构化格式，不加载版面模型 |
| `.doc` `.ppt` | `docling` + LibreOffice + 模型 | 约 10–60 秒 | 先转 PDF 再视觉识别；**耗时按转换后的页数算**，重排版后页数会增加 |
| `.xls` | `xlrd` | 0.1 秒 | 直接读单元格 |
| `.wav` | `httpx` + 阿里云百炼 | 约 0.04 秒/秒音频 | Qwen-Audio-ASR；≤300 秒单次，更长自动切片，带句级时间戳 |
| `.png` `.jpg` `.webp` `.gif` `.bmp` | `MINDMAP_LLM_*` | 约 5–8 秒/张 | 与 PDF 逐页共用多模态调用；`demo` 模式或未配密钥时返回 422 |

`demo` 模式下 PDF 会退回到文本层抽取（约 0.3 秒），扫描件则返回 422——因为视觉提取被模式检查拦下了。

## 5. 资源要求

| 项目 | 用量 |
|---|---|
| Python 依赖磁盘 | 约 700 MB（主要是 `docling` 及其传递依赖） |
| LibreOffice 磁盘 | 约 1.5 GB（仅旧格式需要） |
| 常驻内存 | 约 350 MB（`docling` 在首次解析后常驻）+ PostgreSQL 常驻 45 MB |
| PostgreSQL 峰值内存 | 池预热后 67 MB；8 线程写压测后 168 MB（`shared_buffers=128MB`、`work_mem=4MB`；纸面 180 MB 的估算偏乐观 20–30 MB，它没算连接池与每语句 SAVEPOINT 的叠加，但同量级） |
| 单次 PDF 解析峰值内存 | 约 70 MB（渲染与模型调用都在外部） |

2C2G 的机器上：不装 LibreOffice 可以跑，装了之后要留意 `.doc/.ppt` 转换时 `soffice` 进程会额外占 350–380 MB。

数据库从 SQLite 单文件换成 PostgreSQL 16 之后，内存账要加两笔：**库进程自己常驻 45 MB**（不再是"零成本嵌在 API 进程里"），以及连接池预热后到 67 MB、并发写压到 168 MB。这三档是同一份 `PG-MIGRATION-PLAN.md` 里的实测，选它们是因为"空闲"和"真实干活"差了三倍——只看空闲会低估，只看压测峰值会误判成要升配。生产 RSS 一旦超过 250 MB 就把池的 `max_size` 从 8 降到 4（空闲单连接约 1–2 MB）。

知识库（`library_sources` / `library_chunks` 两张表，在同一个 PostgreSQL 库里，不再是一个独立文件）随使用增长，但入库之后会按 90 天 / 200 份自动淘汰（触发条件与成本见 `docs/LIBRARY-MEASUREMENTS.md`），稳态在 10 MB 以内。仍然建议把数据库所在分区剩余空间纳入监控（例如低于 500 MB 告警）：磁盘写满时 PostgreSQL 报 `could not extend file ... No space left on device`，写失败会连带影响生成。**度量库体积不要再 `stat` 文件**——PG 的库不是单个文件，用 `select pg_total_relation_size('library_chunks')`（含索引与 TOAST），口径见 `LIBRARY-MEASUREMENTS.md`。

## 6. 语音输入（F07）

默认走阿里云百炼的 **Qwen-Audio-ASR**（`qwen-audio-3.1-asr-flash`）；设置
`MINDMAP_ASR_LOCAL=1` 后改在本机跑 **SenseVoice + Silero VAD**，不再出网。

**为什么默认是云端**：本地路径在 2C2G 上峰值 390 MB，还要和 Docling 抢同一把解析锁。
这不是"能不能跑"的问题（实测能，见 `ASR-2C2G-FEASIBILITY.md`），而是"这台机器上
值不值得长期占一份内存"——所以开关默认关，由运维看着 `/api/health` 决定。

**云端的理由**：一次同步调用同时返回文本、句级时间戳和词级时间戳。之前用过 ISI 的「一句话识别」，只有整段文本、没有句子边界，节点无法指回「这句话在录音的第几秒」。同批音频实测：

| | 一句话识别 | Qwen-Audio-ASR |
|---|---|---|
| 60 秒耗时 | 8.65 s | **3.1 s** |
| 60 秒成本 | 0.0035 元 | **0.00091 元** |
| 单次时长上限 | 60 秒 | **300 秒** |
| 句子/词时间戳 | 无 | **有** |

**当年不用本地模型的理由，现在只对 paraformer 成立**：`sherpa-onnx` 的
paraformer-zh-small（78 MB）在 2C2G 上常驻 143 MB、短音频 RTF 0.013，但吃不下长输入
——33.8 秒整段 CER 86.4%，60 秒直接返回空串并抛 onnxruntime Reshape 错误，只能处理
10 秒以内的片段。换成 SenseVoice + Silero VAD 之后这条路是通的：1 小时音频 CER 0、
RTF 0.116（`docs/ASR-2C2G-FEASIBILITY.md`）。**所以"项目没本地 ASR"不等于"本地 ASR
不行"，是那一代模型不行。**

### 开通与凭证

**云端**：打开[百炼控制台](https://modelstudio.console.aliyun.com) → 创建 **API Key**（`sk-` 开头），填进环境变量 `DASHSCOPE_API_KEY`。只需要这一个变量，缺了语音上传返回 422 并指明变量名。不需要 AccessKey，也不需要 Appkey——这套接口用 Bearer Token 鉴权。老域名 `dashscope.aliyuncs.com` 可直接用，不必迁到带 Workspace ID 的新域名。

**本地**（三步，模型是数据不是依赖，所以分两处）：

```bash
sudo bash deploy/install.sh --with-local-asr   # 或单独：sudo bash deploy/setup-python.sh --with-local-asr
sudo bash deploy/fetch-asr-models.sh           # 228 MB + 0.6 MB，带 md5 校验
# 然后把 /etc/genai-mindmap/env 里的 MINDMAP_ASR_LOCAL 改成 1，重启，验 /api/health
```

`--with-local-asr` **只装依赖和模型，不会顺手打开开关**。

开没开、开成没有，看 `/api/health` 的 `asr_local`：

| 值 | 含义 |
|---|---|
| `off` | 开关关，走云端 |
| `ready` | 开关开，依赖与模型都在 |
| `missing_dependency` | 开关开着但缺东西。**这一档存在的全部理由**：`setup-python.sh` 在换 Python 版本时会 `rm -rf` 重建 venv 只装 `requirements.txt`，sherpa-onnx 就静默没了；没有这个字段时那件事只能翻日志，而界面上"开了开关还是走云端"和"转写失败"长得一样 |

换 Python 版本后重装一次即可：`sudo bash deploy/setup-python.sh --with-local-asr`。

### 时长边界（实测）

- **≤300 秒**：正常。300 秒音频 12.4 秒返回，文本 1074 字，与期望值差 3 字
- **>300 秒**：返回 400 `AUDIO_DURATION_TOO_LONG`，明确报错不静默截断
- 超过 300 秒的音频按 300 秒切片逐段识别，段间时间戳由服务层按偏移平移

验证边界时**必须用内容多样的音频**。用同一句循环拼出来的长音频会让模型不停复读（实测 180 秒返回 11438 字，是期望值的 17 倍），那是测试素材的问题，不是接口的问题——这一点踩过坑，记在这里免得后来者重复误判。

### 前端录音必须走 HTTPS

浏览器只在**安全上下文**（HTTPS 或 localhost）下暴露 `navigator.mediaDevices`。用 `http://服务器IP:8080` 打开时这个对象是 `undefined`，录音按钮会报「当前页面无法访问麦克风：浏览器要求 HTTPS 或 localhost」。

**文档上传和 WAV 文件上传不受影响**，只有浏览器内直接录音需要 HTTPS。要么配证书，要么让用户改用「上传音频文件」入口。

### 成本

**云端**：按 token 计费，北京地域原价输入 0.113 / 输出 0.382 美元每百万 token。实测 60 秒音频约 0.00091 元，8.5 秒约 0.00014 元。双声道且两路内容不同时会识别两路，成本翻倍；两路完全相同时后端只识别一路，不翻倍。

**本地**：不花钱，换成占用这台机器的 CPU。RTF 0.116 意味着 10 分钟录音要跑约 70 秒的 CPU；
同时说话的双声道会跑两趟。那段时间里 Docling 解析排在同一把锁后面（见第 5 节的内存账）。

### 隐私

**云端**：录音会上传到阿里云做转写。教育场景若涉及学生发言，需要在上传前取得同意，并确认数据留存策略。

**本地**：录音不出机器。这是 `MINDMAP_ASR_LOCAL` 除了省钱之外的第二个理由——涉未成年人的课堂录音在很多学校是"能本地就别上云"的。

## 7. 引用核验（可选，默认关闭）

节点引用做三层校验，前两层是纯代码、零成本：

1. **字段与来源关联**：`source_id` 必须出现在本次 `sources` 里，`page` 不能超出总页数，也不能指向解析失败的页。
2. **引文逐字匹配**：模型必须给出 `quote`（声称的原文片段），程序在来源原文里做子串查找。对不上就把整条引用丢掉。

第三层是**可选的语义蕴含打分**，需要额外部署一个 NLI 模型：

```bash
export MINDMAP_NLI_ENABLED=1
export MINDMAP_NLI_MODEL_DIR=/opt/models/nli   # 含 model.onnx + tokenizer.json + config.json
```

它补的是前两层管不住的一种情况：引文逐字对得上，但节点论断与原文语义相反（原文说「只在小数据集上验证」，节点写成「已在大规模数据上验证」）。

**这一层只产出诊断，绝不改变引用的有无。** 理由是它是概率模型，自己也会错；让概率模型推翻可复核的机械判据，等于把「诚实性来自判据的机械性」这条原则反过来用。判定矛盾时引用保留、同时给一条 warn 诊断，由人判断。

**默认关闭**，因为模型加载需要实打实的内存。实测两组（USS，空白进程基线约 7.5 MB）：

| 模型 | 文件 | 加载后增量 | 峰值 | 加载耗时 | 中文准确率 |
|---|---|---|---|---|---|
| `typeform/mobilebert-uncased-mnli` int8 | 25.7 MB | +83.5 MB | 91 MB | 9.9 s | **0/4** |
| `IDEA-CCNL/Erlangshen-Roberta-110M-NLI` int8 | 98.3 MB | **+140.3 MB** | 148 MB | 1.4 s | **6/6** |

`onnxruntime` 本身占 21 MB，且**卸载不掉**（`reset()` 只能丢掉模型引用，降到 36 MB）。真正的「关闭」只能是进程启动时就不 import。

**必须用中文模型。** 上表第一行是英文 MNLI 模型，对中文完全失效——「完全不能识别图像」对上「本系统可以识别图像」被判成 `entailment 0.52`，「数据库采用主从架构」这种无关内容也被判成 `entailment 0.65`。四条中文用例全错，包括明确的否定句。它只是在对词汇重叠打分，没有理解否定结构。换成 Erlangshen 后六条全对，矛盾判定的置信度在 0.76–0.98。

中文模型的 fp32 权重 390 MB，需要自己导 ONNX 并量化：

```bash
python -c "
from onnxruntime.quantization import quantize_dynamic, QuantType
quantize_dynamic('model.onnx', 'model.int8.onnx', weight_type=QuantType.QInt8)
"
```

导出后 `model.int8.onnx` 98.3 MB，配合 `tokenizer.json` 和 `config.json` 放进 `MINDMAP_NLI_MODEL_DIR`。注意 **`id2label` 顺序各模型不同**（mobilebert 是 `0=ENTAILMENT`，Erlangshen 是 `0=CONTRADICTION`），代码从 `config.json` 读，写死会整体错位。

2C2G 上的账：后端基线约 350 MB + NLI 140 MB ≈ 490 MB，语音转写与之不同时发生，2 GB 内存够用。**语音转写那一笔分两档**：云端路径峰值约 250 MB（WAV 解码 + 切片 + httpx 缓冲），本地路径峰值 **390 MB**（模型 330 MB + 解完的音频，1 小时流式实测 `ru_maxrss` 393.6 MB）——本地那档还与 Docling 共用同一把 `_parse_lock`，所以两者互斥而不是叠加。**这一笔里没有 PostgreSQL**：它迁出进程之后是独立进程，空闲 45 MB、池预热 67 MB、8 线程写压测 168 MB（第 5 节有实测三档），所以要按"490 + 67 ≈ 560 MB"这类常态来留余量，而不是继续按 490 MB 算。

## 8. 启动

```bash
cd backend
export MINDMAP_LLM_MODE=model
export MINDMAP_LLM_BASE_URL=https://api.commandcode.ai/provider/v1
export MINDMAP_LLM_MODEL=z-ai/glm-5.3-flash
export MINDMAP_LLM_API_KEY=<your-key>
# 语音（可选，不配则语音上传返回 422，其余功能正常）
export DASHSCOPE_API_KEY=<your-dashscope-key>
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 换模型服务商

代码里没有写死任何一家服务商：请求只依赖 OpenAI 兼容的
`POST {MINDMAP_LLM_BASE_URL}/chat/completions`，改三个环境变量即可换家。端点必须满足
三条，缺一条会在运行时报错、而报错位置离原因很远，所以先在这里核：

| 能力 | 怎么用 | 缺了会怎样 |
|---|---|---|
| `tools` / `tool_calls` | agent 的每一步都是工具调用，模型必须**真的**调 | 只回一段文字，事件流只有一个 `done`，页面提示"模型这次没有产出导图"，`done.text` 里是它当时的原话 |
| `stream: true` | 生成与展开都走 SSE，边出边画 | 退回一次性请求，首屏要等到全部生成完 |
| 足够大的 `max_tokens` | 默认要 65536 | 服务端 400 会写 `Range of max_tokens should be [1, N]` 或 `supports at most N`，后端**解析出 N 并自动降一次**（只在进程内存里，不落盘）；两条文案都对不上才抛错 |

换家之后先跑一遍 `docs/DEPLOY.md` 第 7.6 节的自检，再在页面上各点一次纯主题生成与带材料生成——
后者要能看到节点上的引用角标，否则多半是材料没被识别成 `parsed`（诊断里会有 `SOURCE_NOT_PARSED`）。

检查：

```bash
curl -s http://127.0.0.1:8000/api/health
curl -s http://127.0.0.1:8000/api/ingestion/formats
```

## 9. ECS 上线（Alibaba Cloud Linux 3，2C2G）

目标形态：**nginx 发前端静态文件、`/api/` 反代到本机 uvicorn**，同源，因此不存在 CORS；后端只听 `127.0.0.1:8000`，公网只开 80/443。整个过程约 20–30 分钟，其中装 Python 依赖占大头。

### 9.0 先做三件外部的事

1. 域名加一条 A 记录指向 ECS 公网 IP（`ping 域名` 要返回该 IP）。
2. 安全组放行 22、80、443；**不要**放行 8000——后端不该暴露。
3. 想好用哪份模型密钥（`MINDMAP_LLM_*`）与语音密钥（`DASHSCOPE_API_KEY`，可不配）。

### 9.1 把代码放上去

**分支约定（2026-11-11 起）：`main` 是生产分支**，ECS 上跑的、对外演示的就是它；`dev` 是集成分支，日常开发合到 `dev`，里程碑时才 `dev` → `main` 并打 tag。所以生产部署直接 clone 默认分支即可：

```bash
sudo dnf install -y git
git clone https://github.com/RPeGio/genai-mindmap.git   # 默认就是 main
cd genai-mindmap
ls deploy/          # 能看到 install.sh / nginx.conf 才算对
git describe --tags # 本方案第一次上线后才会打第一个部署 tag；现在还看不到别当成失败
```

**国内 ECS 上 `git clone` 大概率连不上 GitHub**（`OpenSSL SSL_connect: SSL_ERROR_SYSCALL` 或 `Connection timed out`，22 与 443 都一样），这不是仓库权限问题，是出口被拦。三条出路，按省事程度排：

1. **本机打 tar 包再 scp**（最稳，不依赖服务器出网）：

   ```bash
   # 本机：从要部署的 tag 导出（自动排除 .git / node_modules）
   git archive --format=tar.gz -o genai-mindmap.tar.gz v0.5.0
   scp genai-mindmap.tar.gz root@<ECS_IP>:/root/

   # 服务器
   mkdir -p /root/genai-mindmap && tar -xzf /root/genai-mindmap.tar.gz -C /root/genai-mindmap
   cd /root/genai-mindmap && ls deploy/    # 有 install.sh 就对了
   ```

   注意 `git archive` 只导出被 git 跟踪的文件，`deploy/` 在仓库里，所以肯定在包里；`frontend/dist` 不在仓库里，按 9.4 单独传。

2. **在服务器上挂代理**再 clone：`export https_proxy=http://<你的代理>:<端口>`，前提是这台机器能连到代理。

3. **走镜像前缀**（例如 `https://ghfast.top/https://github.com/RPeGio/genai-mindmap.git`）。镜像可用性随时会变，只当临时手段；`git remote set-url origin` 记得改回官方地址。

想先把还没进 `main` 的改动放上去试用，再显式 `-b dev`（或某个特性分支）；试完记得切回 `main`，别让机器长期停在集成分支上——否则"线上跑的是什么"会说不清。生产机上不建议 `git switch` 来回切：`/opt` 里的代码是 `install.sh` 解包过去的，不是 git 工作区（回滚见第 10 节）。

### 9.2 一条命令装完

```bash
sudo bash deploy/install.sh --domain mindmap.example.com --version v0.4.7
# 需要 .doc/.ppt（LibreOffice，+1.5GB）时加 --with-office
# 想让脚本顺便签证书时加 --with-certbot
```

`--version` 只影响一处：它把 `MINDMAP_VERSION` 写进 `/etc/genai-mindmap/env`，后端
`/api/health` 会原样返回，页面标题旁的小徽章显示的就是这个值。用 `git archive` 打的包里
没有 `.git`，脚本自己 `git describe` 拿不到 tag，所以**打包/部署时要显式传它**；不传则
落到 `unknown`（**不再回退去读任何文件**）。看到徽章写着 `unknown` 就说明这次没传版本号，
而不是部署失败。

脚本做六件事，都可重复执行：

| 步骤 | 内容 |
|---|---|
| 1 | `dnf` 装 nginx / PostgreSQL（服务端 + 客户端，`pg_dump` 也在这里）/ 编译基础件 |
| 2 | 没有 swap 就加 2G（2G 内存解析 PDF、装 torch 都要余量） |
| 3 | 建 `genai` 系统用户；代码到 `/opt/genai-mindmap`；数据到 `/var/lib/genai-mindmap`；`/etc/genai-mindmap/env` 权限 0640；覆盖前把当前代码快照到 `/var/lib/genai-mindmap/releases/`（保留 5 份，回滚用） |
| 4 | 用 `uv` 装独立 CPython 3.12（避开系统 python3.6）并建 venv、装 `backend/requirements.txt`（默认走阿里云 PyPI 镜像） |
| 5 | 装 systemd 单元并启动（只 1 个 worker，理由见 9.9：换库之前是写者冲突，换库之后是内存） |
| 6 | 装 nginx 站点配置（IPv6 关闭时只监听 v4）、删除上一代遗留的 Basic Auth 口令文件（账号体系已接管鉴权）、放行 SELinux 反代与静态目录上下文、装每日备份 cron |

重复执行是安全的。只有一处**故意不覆盖**：`/etc/genai-mindmap/env`（密钥）。

### 9.3 填密钥（运行时注入，不进仓库）

```bash
sudo vi /etc/genai-mindmap/env     # MINDMAP_LLM_BASE_URL / API_KEY / MODEL
sudo systemctl restart genai-mindmap
sudo journalctl -u genai-mindmap -n 30 --no-pager
```

`MINDMAP_LLM_MODE` 默认写的是 `model`；只想给人看界面、不烧额度时可以改 `demo`（PDF 视觉提取会退化成文本层）。

**`MINDMAP_MEDIA_DIR` 别留在代码缺省值。** 它决定"节点配图引用的那份字节存在哪"，代码缺省是
`$OPT_DIR/backend/data/media`，而单元里有 `ProtectSystem=strict` +
`ReadWritePaths=/var/lib/genai-mindmap`——rootfs 其余部分只读，那里 `mkdir` 会抛 EROFS。
`deploy/install.sh` 的首装模板与升级路径都会补上 `MINDMAP_MEDIA_DIR=/var/lib/genai-mindmap/media`，
手工装的老机器自己确认一眼：

```bash
grep '^MINDMAP_MEDIA_DIR=' /etc/genai-mindmap/env   # 没有就补一行，然后 restart
```

不补不会让服务起不来，只会让**图片上传落盘失败**（代码侧会退化成"这张图没有可引用的副本"，
`media_ref` 为空、上传本身仍成功，所以它坏得很安静——先在 env 里补上再排查别的）。

### 9.4 发布前端

2C2G 上装 node 再打包要拉几百 MB 依赖，不如本机构建：

```powershell
cd frontend
npm run build
# 发布前把服务器上现有 dist 留一份，回滚前端时直接换回来
ssh root@<ECS_IP> "cd /opt/genai-mindmap/frontend && rm -rf dist.prev && cp -a dist dist.prev"
scp -r dist/* root@<ECS_IP>:/opt/genai-mindmap/frontend/dist/
```

```bash
ssh root@<ECS_IP> "chmod -R a+rX /opt/genai-mindmap/frontend/dist && restorecon -R /opt/genai-mindmap/frontend/dist && nginx -s reload"
```

`restorecon` 这一步别省：`scp` 上来的文件带着父目录的 SELinux 类型，nginx 读不到时只报 403。

`dist` 里没有 `?sample=` 的示例代码——那是 `import.meta.env.DEV` 分支，构建时已被摇掉。

### 9.5 签 HTTPS

```bash
sudo dnf install -y epel-release
sudo dnf install -y certbot python3-certbot-nginx
# 只用 certonly --webroot：签发与配置分开，重跑 install.sh 不会把 HTTPS 冲掉
sudo certbot certonly --webroot -w /var/www/html -d mindmap.example.com
sudo bash deploy/install.sh --domain mindmap.example.com   # 检测到证书后自动写 443 块并让 80 跳转
```

`certbot renew` 由 `certbot-renew.timer` 负责续期；续期只换证书文件，nginx 配置不需要动。

没有域名时只能 `http://IP`：能用，但浏览器的录音、剪贴板 API 在非安全上下文会被拦，演示语音与"复制全文"会失败。

### 9.6 上线自检

```bash
curl -s http://127.0.0.1:8000/api/health                  # 后端活着
curl -s https://mindmap.example.com/api/health # 反代通（免身份，门禁放行它）
sudo ss -lntup | grep -E ':(80|443|8000)'                 # 8000 只能听 127.0.0.1
```

浏览器里再过一遍：打开页面 → 生成一张导图（要能看到节点**逐步**冒出来，不是转圈转到底）→ 双击改文字 → 保存 → 刷新后能打开 → 上传一份 PDF → 导出 Markdown。

### 9.7 日常运维

```bash
sudo systemctl status genai-mindmap
sudo journalctl -u genai-mindmap -f            # 日志（含 request_id）
sudo systemctl restart genai-mindmap           # 改了 /etc/genai-mindmap/env 之后
sudo tail -n 50 /var/log/nginx/error.log
sudo /usr/local/bin/genai-mindmap-backup       # 手动备份，产物在 /var/backups/genai-mindmap
```

备份与恢复换成了 PostgreSQL 的两条命令（数据库从单文件变成服务端之后，`sqlite3 .backup` / `gunzip > 文件` 这套就不成立了——没有一个文件可以 gzip 回去）：

```bash
# 备份：自定义格式（-Fc），可压缩、可选择性恢复、pg_restore 能用 -l 先看内容
sudo -u postgres pg_dump -Fc mindmaps > /var/backups/genai-mindmap/genai-$(date +%F-%H%M).dump

# 恢复：先停服务（否则连接池里的连接会跟 pg_restore 抢表锁，报 "database is being accessed by other users"）
sudo systemctl stop genai-mindmap
sudo -u postgres pg_restore --clean --if-exists -d mindmaps /var/backups/genai-mindmap/genai-<时间>.dump
sudo systemctl start genai-mindmap
```

三点必须知道：**① 备份用 `-Fc` 不用 `-Fp`（纯 SQL）**，因为恢复时 `pg_restore --clean --if-exists` 能一条命令覆盖现有库；纯 SQL 得自己 `drop database` 再重建，多一步就多一个出错的地方。**② `--clean` 会删表**，所以恢复前先按上面那条 `pg_dump` 现备一份——恢复错了还有回退。**③ 服务必须先停**：不停的话连接池持有连接，`pg_restore` 要么报错、要么恢复出"一半新一半旧"的库。日常备份 cron 由 `install.sh` 安装（`deploy/backup.sh`，产物在 `/var/backups/genai-mindmap`，保留 14 天）。

**上面那条 `sudo -u postgres pg_dump` 是"我在终端里试一下"，cron 走的是另一条路，两者不能互相验证。** 2026-11-30 查出来：PG 迁移之后 cron 那份**连续三天零备份**，而每次手动敲都成功——因为手动时 PATH 是全的、身份是 `postgres`，而 cron 的 PATH 只有 `/sbin:/bin:/usr/sbin:/usr/bin`、身份是 `root`（peer 认证下 root 没有对应 role）。`deploy/backup.sh` 现在按绝对路径解析 `pg_dump`（PGDG 装在 `/usr/pgsql-16/bin`，`/usr/bin` 下只有 `pg_dump` 有 alternatives 链接、`pg_isready` 没有），并且在 DSN 不带 user 时降权到 `genai` 再导。判断"备份到底有没有在跑"的唯一办法是看产物和日志，不是看命令能不能敲通：

```bash
sudo ls -lt /var/backups/genai-mindmap/*.dump | head    # 应该能看到最近几天的
sudo tail -n 5 /var/log/genai-mindmap/backup.log        # 每天 03:20 一行"已备份 PostgreSQL -> ..."
# 真的验一份能不能恢复（不连生产库，只看目录项，安全）：
sudo pg_restore -l /var/backups/genai-mindmap/mindmaps-<时间>.dump | head
```

日志里出现"找不到 pg_dump"或"认证失败"就是这条路断了，别等要恢复时才发现。目录下那些 `mindmaps-*.db.gz` 是 SQLite 时代的旧备份，`pg_restore` 读不了它们，也不会被 14 天保留策略清掉。

**账号在页面里注册，不用命令行。** 打开站点 → 抽屉里的「账号」区 → 注册。**第一个注册的账号就是部署方**（见第 3 节第 5 条），他能改全站共享的模型配置。nginx 那层 Basic Auth 已弃用，`/etc/nginx/.htpasswd-mindmap` 会被重跑的 `install.sh` 删掉——它现在是一份没人消费的口令，留着只会让人以为门外还有一道锁。

**注册是开放的。** 门禁只挡匿名，游客身份谁都能领（每天 3 次免费生成），注册也不需要邀请码。**不想让陌生人进来就在外层限**：安全组只放行自己的 IP、宿主机再架一层 Basic Auth/SSO、或者干脆先不暴露公网。这是"门禁"与"谁能进来"两件事的分工——应用负责前者。

**知识库是共用的**。服务端是单用户单库的设计（见 `docs/PLAN.md` 的 F12）：任何有身份的账号打开「知识库」抽屉，都能列出别人的材料、并读到每份正文的前 4000 字。只想自己用就别开放注册；真要多人共用，先想清楚这些材料能不能互相看见。

**但记忆与偏好是分开的**。上面那条"共用"是**材料库**的口径，别顺手外推：账号体系
落地之后，`memory_items`（从会话里总结出的"关于这个人的推断"）、`user_prefs`（含
`note.*` 这段唯一会进提示词的自由文本）、`style_profile`（从历史图里统计出的作图习惯）
**都按身份隔离**，别人列不到、删不掉，也不会被拼进你的生成提示词。导图是**列表按成员、
单图读共享、写按成员**：任何有身份的账号只要拿到某张图的 id（链接）就能看，但「我的历史」
只列他自己能读的那些（自己建的、被加进成员表的、以及无主历史行上的部署方）。那张的
口径与"哪些列表不该隔离"一张表在 `docs/API.md` 的「数据隔离」一节。

**后端不许被直连暴露**。`X-Real-IP` / `X-Forwarded-For` 是请求方自己写的头，免费额度
按 IP 计数、登录限速按 IP 建桶，两者都只信任"我们自己那一跳写进来的地址"。两份 nginx
配置都覆盖这两个头，所以默认部署是安全的；但**把 8000 端口直接放出去就等于关掉这道
限制**（审查实测：换头即可无限刷额度）。同理，`deploy/genai-mindmap.service` 的
`--host 127.0.0.1` 与 compose 的 `expose`（不 `ports`）不是"顺手写得保守"，是这套
计数的前提。

**重启会等正在跑的生成**：单元的 `TimeoutStopSec` 是 90 秒，**不是**生成预算
（`RunBudget.max_seconds` 默认 1800 秒）。这两者刻意不同：跟着调到 30 分钟意味着
每次发版都要等在跑的生成跑完，而发版需要立刻生效。被打断的那次不会白丢——生成在
结构那一段写完时会落一个检查点，硬断之后那一行留成 `running`，老过
`RUN_ABANDONED_SECONDS`（1800 秒）后在下一次生成开始时被扫成 `failed` /
`run_abandoned`，出现在"上次的结果"里，点「补齐说明」就能接着做完。演示前别在有人
用的时候重启；确实要立刻停，用
`sudo systemctl kill -s SIGKILL genai-mindmap && sudo systemctl start genai-mindmap`（代价是那条请求直接断，前端看到断流）。

### 9.8 故障对照表

| 现象 | 多半是 |
|---|---|
| 502 Bad Gateway | 后端没起来或崩了：`systemctl status genai-mindmap`、`journalctl -u genai-mindmap -n 50` |
| 服务起不来，`status` 里写 `226/NAMESPACE` | 单元里 `ReadWritePaths` 指向了不存在的目录（`/var/log/genai-mindmap`）。现在改成 systemd 的 `LogsDirectory` 自己建，旧单元升级时重跑一次 `install.sh` 即可 |
| 服务起不来，journal 里 `Failed to load environment files` | 这是**故意的**：单元里的 `EnvironmentFile` 没有 `-` 前缀，`/etc/genai-mindmap/env` 不在就拒绝启动。填好该文件（至少 `MINDMAP_PG_DSN` 与 `MINDMAP_LLM_*`）再启动 |
| 403 Forbidden（页面本身） | 两层：文件权限（`chmod -R a+rX .../dist`）与 SELinux 上下文（`/opt` 下默认是 `usr_t`，nginx 读不了；`install.sh` 会 `semanage fcontext -t httpd_sys_content_t` + `restorecon`，手工传 dist 之后要再跑一次） |
| nginx 起不来，error.log 里 `bind() to [::]:80 failed` | 机器把 IPv6 关了，配置里却还有 `listen [::]:80`。`install.sh` 现在按 `/proc/sys/net/ipv6/conf/all/disable_ipv6` 决定写不写这行——注意 `nginx -t` 只查语法，**查不出 bind 失败**，必须是 `systemctl restart nginx` 之后看 `status` 才算数 |
| 重跑过安装脚本后 HTTPS 没了 | 旧版脚本用 `certbot --nginx` 把 443 写进 `conf.d`，又被下一次 `install.sh` 用模板覆盖。现在用 `certbot certonly --webroot` 只签发，443 由 `deploy/nginx-tls.conf` 渲染，重跑不会丢 |
| 413 Request Entity Too Large | 上传超过 nginx 的 `client_max_body_size 24m` |
| 504 但后端日志还在打印 | 900 秒里**一帧都没发出去**（`proxy_read_timeout` 计的是两次读之间的间隔，而正常每 10 秒必有一帧心跳）。已设 900s 仍超时，说明那段时间连心跳线程都被占住了：看是不是 `MINDMAP_LLM_*` 指向的模型卡在一个不返回的请求上（单次请求超时是 `_TIMEOUT_SECONDS = 600`），或机器本身在换页 |
| 点了生成一直转圈、最后一次性出图 | SSE 被缓冲：确认 `location /api/` 里有 `proxy_buffering off` |
| PG 连不上，日志里 `connection refused` / `could not connect to server` | PostgreSQL 服务没起（`systemctl status postgresql`），或 `MINDMAP_PG_DSN` 里的 host/端口写错。旧的 `database is locked` 这条不会再出现——那是 SQLite 单写者的症状，多 worker 在 PG 上只是多个普通客户端，写冲突由服务端行锁处理 |
| 日志里 `InFailedSqlTransaction` / `current transaction is aborted` | 某条语句在事务里出错后没回滚到 SAVEPOINT，后面的语句全部连锁失败。这是兼容层（`app/db/`，每语句一个 SAVEPOINT）该兜住的场景，出现即说明有条 SQL 绕过了 shim——不要靠"整体重连"盖掉它 |
| 上传 PDF 返回 422 说需要密钥 | `MINDMAP_LLM_MODE=demo`，或 `MINDMAP_LLM_*` 没填全 |
| 页面上 Excel/Word 上传 422 | 没装 `--with-office` 时 `.doc/.ppt` 不可用（`.docx/.xlsx` 不需要 LibreOffice） |
| `git clone` 报 `SSL_ERROR_SYSCALL` / 443 超时 | 服务器出口连不上 GitHub，见 9.1 的三条出路（tar + scp 最省事） |
| `uv python install` 或 `uv pip install` 卡住 | 前者从 GitHub 取解释器（用 `UV_PYTHON_INSTALL_MIRROR`），后者默认已走阿里云镜像（`UV_DEFAULT_INDEX` 可改） |

### 9.9 内存与并发（2C2G 的实话）

- 空闲常驻约 150–250MB；`docling` 是懒加载，第一次上传 docx/pptx/xlsx/html/md 时会冲高到 600MB–1GB，之后常驻。**PostgreSQL 单独再占 45 MB（空闲）/ 67 MB（池预热）/ 168 MB（8 线程写压测）**——它现在是独立进程，不再跟 API 挤在同一块内存里，所以这 45–168 MB 要从"后端基线 350 MB"之外另算。
- PDF 逐页视觉识别会并发 8 个请求，但内存主要花在 SSE 连接与图片缓冲上；**同时演示的人数控制在 2–3 人**。
- 想要更多余量：升到 4G，或把 `MINDMAP_LLM_MODE` 保持 `model` 但避开大 PDF。

**换库没有让内存变紧，但它换了一种紧法。** SQLite 是嵌在进程里的，内存涨在 API 进程的 RSS 上（所以"后端 350 MB"里有它一份说不清的部分）；PG 是独立进程，账目清楚、但**空闲时也要 45 MB**。真正的风险在生产 RSS 加起来超过 250 MB 时——那时不要把 worker 改成 2 去"分担"，而是把连接池的 `max_size` 从 8 降到 4（池空闲单连接 1–2 MB），这条在 `PG-MIGRATION-PLAN.md` 的风险表里已经定好。

## 10. 更新已部署的版本

生产机上永远跟 `main`（默认分支），不要跟 `dev`。注意 **`/opt/genai-mindmap` 不是 git 工作区**，它是 `install.sh` 解包过去的一份拷贝——所以在生产机上 `git switch` 只改源码目录，改不到真正在跑的那份代码。正确的做法是"在新源码上跑脚本，脚本负责同步到 `/opt`"：

```bash
cd ~/genai-mindmap
git fetch --tags && git switch main && git pull --ff-only
VERSION=$(git describe --tags)      # 记下这次发的版本号，出问题时好回滚
sudo bash deploy/install.sh --domain mindmap.example.com --version "$VERSION"   # 幂等；覆盖 /opt 之前先把旧代码快照到 releases/
sudo systemctl restart genai-mindmap
sudo systemctl status genai-mindmap --no-pager
```

发完刷新页面，标题旁徽章应变成刚传的 `$VERSION`；没变就是前端没重新发布（9.4）。

`install.sh` 第 5 步会 `systemctl restart` 并轮询 `/api/health`：**旧版只做 `enable --now`，
服务已在跑时它什么都不做**，于是 `/opt` 换成新代码、进程里还是旧代码，健康检查一直报旧版本
（v0.4.7 第一次部署就是这么卡住的）。现在起不来会直接把 journal 最后 20 行打出来。

版本只有一个来源：`--version` 写进 env 的 `MINDMAP_VERSION`。

早期还有第二条路——`/opt/genai-mindmap/DEPLOYED_VERSION`，由 `install.sh` 从源码目录
`git describe --tags` 自动写、不给 `--version` 时回退读它。它已经删掉了，原因是它**从来
只在 git clone 部署里成立**：CD 用 `git archive` 打的包没有 `.git`，`git describe` 必然
失败，于是文件从 CD 上线那天起再没被刷新过，线上那份一直停在 `v0.4.8-deploy-3-g40e7e02`。
一个"看起来具体"的错版本比 `unknown` 更误导，所以不再有回退，也顺手在部署时
`rm -f` 掉老机器上的残留文件。

**所以每次部署都要传 `--version`**（`cd-apply.sh` 已经传了 tag），否则徽章会停在 `unknown`。

前端有改动时再走一遍 9.4。改了契约（`backend/app/contracts/`）的那次更新，记得本机先 `pytest` 与 `npm test`——CI 绿了再发。

某个 tag 要不要发布，也可以在服务器上直接看：`grep '^MINDMAP_VERSION=' /etc/genai-mindmap/env`
（或 `curl -s localhost:8000/api/health`），它才是当前这台的版本。`/opt/genai-mindmap/` 下
**没有** `DEPLOYED_VERSION` 这个文件了——看到它说明那是台没重跑过新版 `install.sh` 的旧机器。

### 回滚

代码回滚走快照（每次 `install.sh` 覆盖前存的那份，保留最近 5 份）：

```bash
ls -1t /var/lib/genai-mindmap/releases/          # 最新一份在最上
sudo tar -xzf /var/lib/genai-mindmap/releases/20261111-101500.tar.gz -C /opt/genai-mindmap
sudo chown -R genai:genai /opt/genai-mindmap
sudo systemctl restart genai-mindmap
sudo systemctl status genai-mindmap --no-pager
```

前端也要跟着回：9.4 发布时如果按建议把旧目录留成 `dist.prev`，`cd /opt/genai-mindmap/frontend && rm -rf dist && mv dist.prev dist`，再 `restorecon -R dist`。

⚠️ 契约回滚有数据风险：库里一旦有 v2 记录（`schema_version: 2`），退回 v1 的读入路径会被 `extra="forbid"` 拒掉。真要回滚，先 `pg_dump -Fc` 备一份，并确认该版本能读现有数据。

⚠️ **库的版本回滚是另一回事。** 代码回滚到旧快照时，如果那份代码还是读 `MINDMAP_DB_PATH`（SQLite）的版本，它会连不上现在的库——SQLite 单文件那个回滚点只有一份，就是迁移时改名保留的 `/var/lib/genai-mindmap/mindmaps.db.pre-pg`（`ARCHITECTURE_ADDENDUM.md` 1.4 第 5 步）。所以"回滚到迁移前"只有两条路：换回旧库文件 + 旧代码，或者用 `pg_restore` 回退数据。**不要只回代码不回数据**：PG 上已写入的记录那份旧代码根本看不见。

## 11. 出网受限的 ECS：PyPI 与模型源

有的实例能 `dnf install`（走的是阿里云内网 repo），却连不上 `mirrors.aliyun.com`、`astral.sh`、GitHub——公网出口被安全组或网络策略收紧了。表现是 pip 一直 `Read timed out`、`uv` 报 `curl: (35)`。

先分三步确认出口到底通不通：

```bash
curl -sI --max-time 8 https://www.baidu.com | head -1                 # 公网一般站点
curl -sI --max-time 8 http://mirrors.cloud.aliyuncs.com/pypi/simple/ | head -1  # ECS 内网镜像
getent hosts mirrors.aliyun.com mirrors.cloud.aliyuncs.com
ip route; cat /etc/resolv.conf
```

- **只有内网镜像通**：把 PyPI 指向 `http://mirrors.cloud.aliyuncs.com/pypi/simple`（内网、不计公网流量）。`deploy/setup-python.sh` 已经按"公网阿里云 → 内网 → 官方"的顺序自动尝试，不用手改。
- **全都不通**：去控制台看安全组**出方向**是否还留着"允许全部"，以及实例是否真的绑了公网 IP（只做端口映射、没有默认路由的实例发不出去包）。
- **DNS 解析不出来**：`/etc/resolv.conf` 改成 `nameserver 100.100.2.136` 与 `100.100.2.138`（阿里云内网 DNS），再试。

公网彻底不通时，两件事要单独安排：

1. **依赖包**：本机 `pip download -r backend/requirements.txt -d wheels/`（Windows 上要加 `--platform manylinux2014_x86_64 --only-binary=:all:`），传上去 `pip install --no-index --find-links wheels/ -r requirements.txt`。
2. **docling 模型**：首次解析 docx/pptx/pdf 会去 HuggingFace 取版面模型。公网不通就用 `HF_ENDPOINT` 指到可达镜像，或在能上网的机器上把 `~/.cache/docling` 打包带过去，解到 `/var/lib/genai-mindmap/.cache/docling`（服务单元的 `HOME` 就指向那里）。⚠️ 这条没做过端到端验证，纯文本生成与思维导图主流程不受影响，受影响的是文档/PDF 上传。

### 11.5 外部检索要走代理时：只给检索走，别给全站走

境内机器上 `zh.wikipedia.org` 通常直连不通（TLS 被掐，`curl: (35) SSL_ERROR_SYSCALL`），而 arXiv / OpenAlex / Crossref / 百科**都是通的**。所以需要的是一个"只给外部检索用"的代理，而不是系统级代理。

**先看这一点，它决定了整节的形状：全仓只有一处客户端显式读代理。** `backend/app/knowledge/external.py::_client()` 传了 `proxy=_proxy()` 且 `trust_env=False`；其余九处 httpx 客户端（模型调用、ASR、PDF 视觉、embedding、rerank、页面上的"测试连接"）默认 `trust_env=True`。于是：

- ✅ 设 `MINDMAP_EXTERNAL_PROXY` → 只有外部检索走代理。
- ❌ 设 `HTTP_PROXY` / `HTTPS_PROXY`（或 `clash-cli on` 帮你设的那七个变量）→ 那九处一起走代理。模型调用绕一圈出国再回来，"测试连接"会把内网探针的话术变成谎言，最坏情况是整站不可用。

**默认值这一栏容易踩**：代码兜底是 `http://127.0.0.1:7897`（作者本机 Clash 的端口），而 `deploy/install.sh` 生成的首装模板写的是 `MINDMAP_EXTERNAL_PROXY=none`。两者故意不一致——模板要管的是"新机器最小的坏结果"。留空会让代码去猜 7897，服务器上没人监听，五个源**全部**连不上；写 `none` 则只丢维基一条，arXiv / OpenAlex / Crossref / 百科照常用。要维基就按下面铺 mihomo，再把地址填进去。

所以下面**不用 `clash-cli on`**（它的 `_set_system_proxy()` 就是导出 `http_proxy`/`https_proxy`/`all_proxy`/`no_proxy`），只让内核在 `127.0.0.1` 上监听，由应用那一个变量点名走它。

**为什么不用 `clash-cli install`。** 它会 `exec bash -i`（`script/common.sh` 的 `_quit()`），在非交互 shell 里 stdin 是管道，直接永久挂住；成功路径末尾也走 `_quit`。手工铺三样东西更省事，而且不会往 `~/.bashrc` 塞 `watch_proxy`（那一行会让每次 root 登录都悄悄设上系统代理变量）。

**铺法（以 `mihomo` v1.19.2 为例，实测于 Alibaba Cloud Linux 3）**

1. 拿到 `mihomo` 与 `yq` 两个二进制。GitHub 不通的机器可以从 PyPI 的 `clash-cli` wheel 里取（`clash_cli/resources/resources/zip/` 下有 `mihomo-linux-amd64-compatible-v*.gz`、`yq_linux_amd64.tar.gz`）：
   ```bash
   gzip -dc mihomo-linux-amd64-compatible-v1.19.2.gz > /opt/clash/bin/mihomo && chmod +x /opt/clash/bin/mihomo
   tar -xzf yq_linux_amd64.tar.gz -C /opt/clash/bin ./yq
   /opt/clash/bin/mihomo -v
   ```
2. 写 `/opt/clash/config.yaml`。关键是**不要**照抄订阅方给的全量配置——那份会开 DNS 劫持、fake-ip、甚至系统代理，把宿主的其他出网也一起改掉。用 `proxy-providers` 直接吃订阅（base64 的 vless / hysteria2 清单也能吃，不需要 subconverter）：
   ```yaml
   mixed-port: 7890
   bind-address: 127.0.0.1
   allow-lan: false
   mode: rule
   ipv6: false
   dns:
     enable: false
   proxy-providers:
     airplane:
       type: http
       url: "https://<你的订阅地址>"
       path: ./providers/airplane.yaml
       interval: 3600
   proxy-groups:
     - name: PROXY
       type: fallback
       use: [airplane]
       url: "https://zh.wikipedia.org/w/api.php?action=query&format=json&meta=siteinfo"
       interval: 300
   rules:
     - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve
     - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve
     - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve
     - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve
     - DOMAIN-SUFFIX,zh.wikipedia.org,PROXY
     - DOMAIN-SUFFIX,wikipedia.org,PROXY
     - DOMAIN-SUFFIX,wikimedia.org,PROXY
     - MATCH,DIRECT
   ```
   三个非显然的选择：
   - **`type: fallback` 而不是 `url-test`**，且 `url` 指向**维基**而不是 `generate_204`。实测很多节点 `gstatic.com/generate_204` 300–2000ms 正常，但维基一上去就 `SSL_ERROR_SYSCALL`——`url-test` 会挑那个"最快"的、恰好是不能用的。fallback 按顺序挑第一个真正取到 200 的。
   - **`dns.enable: false` + 不开 tun + 不开 system-proxy**：这台机器上还跑着模型调用与 pip，劫持 DNS 的收益是零、风险是整站出网。
   - **`MATCH,DIRECT` 兜底**：这就是"收窄"本身。将来有人误把 `HTTPS_PROXY` 写进 env，mihomo 也会把非白名单域名直连放行，不至于把国内端点绕出国。要加新域名就往 `PROXY` 那组上面插一行。
3. `mihomo -t -d /opt/clash -f /opt/clash/config.yaml` 先测配置，再写一个最小 systemd 单元：
   ```ini
   [Unit]
   Description=mihomo (external search proxy)
   After=network-online.target
   [Service]
   Type=simple
   ExecStart=/opt/clash/bin/mihomo -d /opt/clash -f /opt/clash/config.yaml
   Restart=on-failure
   RestartSec=5s
   NoNewPrivileges=true
   PrivateTmp=true
   ProtectSystem=strict
   ProtectHome=true
   ReadWritePaths=/opt/clash
   LimitNOFILE=65535
   [Install]
   WantedBy=multi-user.target
   ```
   `systemctl enable --now mihomo`，然后 `ss -lntp | grep 7890` 确认只在 `127.0.0.1` 上听。
4. `echo 'MINDMAP_EXTERNAL_PROXY=http://127.0.0.1:7890' >> /etc/genai-mindmap/env`，`systemctl restart genai-mindmap`。

**验收（三条，缺一条都别算通过）**

```bash
# ① 只有维基走代理，国内/直连站点仍然是直连
curl -s -o /dev/null -w '%{http_code} %{time_total}\n' -x http://127.0.0.1:7890 \
  'https://zh.wikipedia.org/w/api.php?action=query&format=json&meta=siteinfo'
curl -s -o /dev/null -w '%{http_code} %{time_total}\n' -x http://127.0.0.1:7890 \
  http://export.arxiv.org/api/query?search_query=all:quantum

# ② 进程环境里只有那一个代理变量，没有 HTTP(S)_PROXY
tr '\0' '\n' < /proc/$(systemctl show -p MainPID --value genai-mindmap)/environ | grep -i proxy

# ③ 用应用自己的库与配置真检索一次（比 curl 更能证明接线对了）
cd /opt/genai-mindmap/backend && set -a && . /etc/genai-mindmap/env && set +a && \
  /opt/genai-mindmap/.venv/bin/python -c \
  'from app.knowledge import external; print(external._proxy()); print(len(external.search_external("量子计算", limit=6)))'
```

第 ③ 条在接好之后应当返回 4 条左右的结果；接之前是 0。**注意它可能带缓存**（`external_cache` 表），第一次为空的结果也会被记住一小时，排查时先清那一行或换个 query。

源级失败要分开看：`快懂百科 404`、`arXiv 429` 这类是源站自己的状态（走的是直连），与代理无关；代理坏了的表现是**维基那一条**失败，且日志里会有一次"没有配置 `MINDMAP_EXTERNAL_PROXY`，正在猜本机代理"的告警（这句话每个进程只写一次，所以第一次检索的日志里没看到的话，之后也不会再有——要复现就重启服务）。

## 12. 自动化部署（GitHub Actions + 自托管 runner，零入方向端口）

手动传 tar 的问题不是麻烦，而是**动作没有记录**：谁传的、传的哪个 tag、有没有漏传前端
dist，全靠人记。`.github/workflows/deploy.yml` 把这件事交给 CI：**打 tag 就发布**，发布
完用 `/api/health` 的版本号自检，对不上直接让 job 红。

### 12.1 为什么是自托管 runner，而不是 Actions 直连 SSH

最初的版本是"GitHub 托管机 scp 到 ECS"，代价是**必须把 22 端口对 `0.0.0.0/0` 放开**——
GitHub 托管 runner 的出口 IP 是一组不断变化的大网段（`https://api.github.com/meta` 的
`actions` 字段），阿里云安全组装不下，只能全开。一台挂着 root 部署密钥的公网 SSH，是
这套部署里最大的敞口，而它换来的只是"不用手动传文件"。

现在改成：ECS 上跑一个 **self-hosted runner**，由它主动连 GitHub 取任务（出站 443），
所以 **入方向一个端口都不用开**：

| | 旧方案（Actions → SSH） | 现在（self-hosted runner） |
|---|---|---|
| 入方向端口 | 22 对 `0.0.0.0/0` | 无 |
| 凭据 | 私钥存在 GitHub secret | 注册 token（一次性，装完即弃） |
| 构建在哪 | GitHub 托管机 | GitHub 托管机（runner 只装包，不构建） |
| 谁能触发 | 有仓库写权限的人打 tag | 同左 |
| runner 权限 | — | 普通用户 `ghrunner`，只能 sudo 一个 root 拥有的脚本 |

构建仍然放在 GitHub 托管机上（`ubuntu-latest` 跑 `npm ci && npm run build`），因为 2C2G
的内存跑不起前端构建；runner 只做两件事：下载 artifact、调用安装脚本。少一个 node 环境，
也少一份"服务器上装的 node 版本和本地不一样"的差异。

### 12.2 一次性配置

**第一步：在服务器上装 runner。** 先在本地拿一个注册 token（有效期一小时，装完就没用了）：

```powershell
gh api -X POST repos/RPeGio/genai-mindmap/actions/runners/registration-token --jq .token
```

然后在服务器的 Workbench 里，用**新版本的源码包**跑（`install-runner.sh` 需要
`/usr/local/sbin/genai-cd-apply` 已存在，这个文件由 `install.sh` 安装）：

```bash
mkdir -p /root/genai-mindmap-src
tar -xzf /root/genai-mindmap-vX.Y.Z.tar.gz -C /root/genai-mindmap-src
cd /root/genai-mindmap-src
sudo bash deploy/install.sh --domain genai-mindmap.rpegio.top --version vX.Y.Z
sudo bash deploy/install-runner.sh --token <上一步拿到的 token>
```

`install-runner.sh` 会：建 `ghrunner` 用户 → 从 `api.github.com` 取 runner 最新版本 →
下载解包 → 以标签 `genai-ecs` 注册 → 装成 systemd 服务 → 写
`/etc/sudoers.d/genai-cd`（**只有一行**：`ghrunner` 可免密执行 `/usr/local/sbin/genai-cd-apply`）。

脚本末尾会打印状态。确认 runner 在线：

```bash
cd ~ghrunner/actions-runner && sudo -u ghrunner ./svc.sh status
gh api repos/RPeGio/genai-mindmap/actions/runners --jq '.runners[] | "\(.name) \(.status)"'
```

**第二步：打一个 tag 试跑。** 见 12.3。

**第三步：收紧入口。** job 跑绿之后，这台机器就再也不需要入方向 SSH 了：

1. 安全组删掉 22 的规则（只留 80/443）；Workbench 走的是阿里云自己的通道，不受影响。
2. 删掉 `~/.ssh/authorized_keys` 里的部署公钥（如果按旧方案加过）。
3. 以前写过 `ECS_HOST` / `ECS_USER` / `ECS_SSH_KEY` / `ECS_PORT` 四个 secret 的，一并删掉
   （`gh secret delete ECS_SSH_KEY` 之类）；现在只用一个仓库变量 `ECS_DOMAIN`（可选，
   缺省 `genai-mindmap.rpegio.top`）。

### 12.3 日常发布

**tag 命名：纯版本号，不带后缀。** 早期几个 tag 叫 `v0.4.9-deploy`（那阵子既有前端发布又有部署，
想用后缀区分），后来发现后缀没有区分到任何东西——一个 tag 就是一次发布，两种都发。两种都
能部署（`cd-apply.sh` 只要求 `[A-Za-z0-9._-]`），但**新 tag 一律用纯版本号**，否则
`git tag --sort=v:refname` 排出来的顺序会是错的（`v0.4.9-deploy` 与 `v0.4.10` 谁新要人算）。

本地是 Windows PowerShell，一行一条，别用 `&&`（PowerShell 5.1 不支持）：

```powershell
git switch main
git pull --ff-only
git tag -a v0.5.0 -m "release: v0.5.0（这次改了什么）"
git push origin v0.5.0            # ← 这一步触发部署
gh run watch                      # 看着它跑完（Ctrl+C 只退出观察，不会取消 job）
```

两个 job 依次做：

1. `build`（GitHub 托管机）：`npm ci && npm run build` 出 dist → `git archive` 出源码包 →
   两个包作为 artifact 上传，保留 7 天。
2. `deploy`（ECS 上的 runner）：下载 artifact 到 `/tmp/genai-release` →
   `sudo /usr/local/sbin/genai-cd-apply --domain … --version <tag>`（解包到
   `~/genai-mindmap` → 跑 `install.sh` 同步 `/opt` 并重启 → 换前端 dist，旧的留成
   `dist.prev` → `nginx -t && reload` → 本机 `/api/health` 自检）→ 最后再从
   `https://<域名>/api/health` 比对一次版本号。

跑完刷新页面，标题旁徽章应显示这次的 tag；不显示或显示旧值，就看 job 日志里自检那一步
（版本不一致会让 job 直接失败，不会"绿着但没生效"）。

### 12.4 回滚

用 `workflow_dispatch` 指定一个旧 tag 重跑即可（tag 必须存在）：

```bash
gh workflow run deploy.yml -f version=v0.5.0
```

它走的是同一条路径：解包旧代码 → `install.sh`（快照当前版本）→ 换回旧 dist。前端与后端
会一起退到该 tag，不会出现"后端退了、前端还是新的"。要手工回滚见第 10 节。

### 12.5 排障

| 现象 | 原因与处置 |
|---|---|
| Actions 里 deploy job 一直 `Waiting for a runner` | runner 没在线：`cd ~ghrunner/actions-runner && sudo -u ghrunner ./svc.sh status`，再看 `journalctl -u 'actions.runner.*' -n 50` |
| runner 注册失败 `Invalid registration token` | token 过期（一小时），重新取一次 |
| job 里 `sudo -n` 报 `a password is required` | `/etc/sudoers.d/genai-cd` 没写上或路径不对；`sudo visudo -c` 检查，`sudo -u ghrunner sudo -n /usr/local/sbin/genai-cd-apply --help` 试一下 |
| `genai-cd-apply: command not found` | 没跑过带 `cd-apply.sh` 的新版 `install.sh`，先手工跑一次 |
| 自检报版本不一致 | 服务没重启成功：`systemctl status genai-mindmap`、`journalctl -u genai-mindmap -n 50`，常见原因是 `/etc/genai-mindmap/env` 里 `MINDMAP_VERSION` 没被覆盖（旧 `install.sh` 不认 `--version`） |
| 前端换了但页面还是旧的 | `dist.prev` 说明替换发生了；检查 nginx 的 `root` 是否指向 `/opt/genai-mindmap/frontend/dist`，以及 `restorecon` 是否执行（SELinux 开着时上下文不对会 403） |

## 13. 图谱（可选，默认关）

知识图谱整条链在代码里是完整的：材料 → 切块 → LLM 抽实体与关系（`knowledge/graph_extract`）→
落 Neo4j（`knowledge/graph_store`，2026-11-12 起是 Neo4j/Cypher）→ 生成时两处消费：

- **第三档骨架**（`MINDMAP_GRAPH_OUTLINE`，默认开）：材料抽不出章节目录时，把图里的
  概念清单放进骨架那次调用。这是唯一有实测收益的出口——A/B 里骨架忠实度
  **0%（0/24）→ 27.5%（6/23）**，见 `docs/GRAPH-OUTLINE.md`。
- **入图**（`MINDMAP_GRAPH_INGEST` + `MINDMAP_GRAPH_EXTRACTION`）：生成时把检索回来
  的材料抽进图，让下一次同类主题的第三档有东西可读。这是图的数据来源，默认关。
- **检索融合**（`MINDMAP_GRAPH_SEARCH`）与**图谱两段式**（`MINDMAP_GRAPH_SKELETON`）：
  实测零收益 / A/B 未转正，**保持关**。判词见 `docs/DELIVERY-STATUS.md` §2.4 与
  `docs/GRAPH-TWO-PASS.md`。

### 13.1 开图谱的步骤（AuraDB）

1. 建 AuraDB 实例（Free 档够用：预期图规模是千级实体）。记下 URI（形如
   `neo4j+s://<实例id>.databases.neo4j.io`）与密码；**库名就是实例 id**（Free 档
   固定如此，`_DATABASE` 必须显式设成它，不是 `neo4j`）。用户名也是实例 id。
   `neo4j+s` 自带 TLS 与路由，`graph_store._driver` 直接把 URI 交给官方驱动，代码不用改。
2. `/etc/genai-mindmap/env` 加四个 `MINDMAP_NEO4J_*` 连接项，再加
   `MINDMAP_GRAPH_INGEST=1` 与 `MINDMAP_GRAPH_EXTRACTION=1`，`systemctl restart genai-mindmap`。
3. 灌存量：`python backend/scripts/ingest_graph_corpus.py --report data/graph-ingest-report.json`。
   幂等（实体 `UNIQUE(name,type)`、边 `UNIQUE(src,dst,relation,source_id,chunk_start)`），
   重复跑安全；`--reset` 先清空整张图。库里现存的材料与 docs 语料都会进图。
4. 验证：无材料主题生成一次。Agent 面板的诊断里应出现 `GRAPH_INGEST_*`
   （"这次把 N 份检索材料抽进了图谱…"）；抽不出目录的检索材料，骨架的一级分支应
   是材料原词而不是"背景 / 现状"这类模板词（`GRAPH_OUTLINE_USED` 诊断会说明用了图谱）。
5. 回滚：env 里删掉那六行重启即可。没配密码时读写两条路都静默跳过，行为与没有
   这段功能时逐字节相同（有用例钉着），不需要改代码或清数据。

### 13.2 成本与运行形态

- **延迟**：入图只在"检索回来的材料没有章节目录"时触发（有目录时第三档根本不会被
  问到，入图产物无人消费，五道闸直接拦下）。触发时每份材料约 20 次 LLM 调用、
  最多 6 块/份、3 份并发，实测一次 ≈ **17.5 秒**（界面上按"约 17 秒"写，
  `.env.example` 同一口径）。界面上有 `graph_ingest` 阶段帧（步骤行显示"图谱构建：…"），
  用户可以在「我的偏好」里单独关掉（`graph_ingest.enabled`，默认开；部署方在环境变量里
  关掉时偏好改不动它，界面上那条提示会指向部署方，而不是画成"已开启"）。
- **打开开关后什么都没有变，是正常态**：这道闸前面还有第五道——**材料自带可用章节
  目录时整条入图不做**。实测（`scripts/measure_graph_ingest.py`，2026-12-02，7 份
  检索材料）**7 份全都带目录、覆盖率 0.718**，闸一次都没放行，于是"开了开关"与
  "没开"在那批材料上逐字节相同。要看到它真的工作，得用**抽不出标题的材料**（纯摘要
  型检索结果，如 OpenAlex/Crossref 的 abstract）或无材料主题。
- **内存**：Neo4j 放外部实例（AuraDB）时本机**零新增常驻**，第 5 节的 2C2G 内存账
  不受影响。要装本机 Neo4j 另算：最小配置（heap 256 MB + page cache 128 MB）也要
  450–600 MB 常驻，与本地 ASR（554 MB）在这个 1870 MiB 的机器上只能留一个。
- **AuraDB 免费实例闲置会暂停**：暂停后的第一次连接要几十秒唤醒，期间生成会因
  冷却闸（`graph_store.available()`）跳过图谱并留 `GRAPH_SKIP_COOLING` 诊断，
  唤醒完成后自动恢复，不需要重启后端。
- **网络**：`neo4j+s` 走 443/TLS，出网受限的 ECS 要放行 `*.databases.neo4j.io`。
  Neo4j 驱动**不走** `MINDMAP_EXTERNAL_PROXY`——那一行只管外部检索的 HTTP 客户端；
  驱动的 TLS 连接由 Bolt 协议自己建立。连接/查询超时都是秒级常量
  （`graph_store` 模块 docstring），一次连不上冷却几秒，不会挂住生成。

### 13.3 明确不承诺的

`docs/DELIVERY-STATUS.md` §2.4 的判词继续有效：不能写"图检索提升召回"（主指标
逐位相同）、不能写"图嵌入"（无 TransE / Node2Vec）、不能写"图参与节点层级优化"。
开图谱买到的是"材料没有目录时，骨架像材料"，不是"检索更准"。
