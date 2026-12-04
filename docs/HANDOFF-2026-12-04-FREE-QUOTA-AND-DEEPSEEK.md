# 交接文档：免费额度开关（②）+ DeepSeek 免费档切换（④）+ 思考强度兜底（③）

> 写给从 0 开始的新会话。所有决策已由部署方拍板（2026-12-04），本文只描述"做什么、
> 为什么、改哪里"，**本轮未动任何代码**。做完一条勾一条。
>
> 项目纪律的权威来源是仓库根的 `AGENTS.md`——先读它，本文只补它没写的现状。

---

## 〇、当前状态快照（2026-12-04 凌晨）

- **线上**：tag `v1.0.1` 已部署并自检通过（`/api/health` 报 `v1.0.1`）。
  main HEAD = `11474ef`（`fix: fastapi 上界封到 <0.165.1…`），CI 绿。
  本地 worktree 现在停在已合并的 `fix/ci-fastapi-bound` 分支上，**先切回 main 并
  `git fetch`**，新分支从 main 拉（建议命名：② `feat/free-quota-switch`，
  ③④ `feat/deepseek-free-provider`）。
- **昨天的修复**（已上线，别回退）：免费模型发现/替换已整体删除
  （`free_models.py` 已删、`SOURCE_FREE`/`free_tier` 已删）。现在的口径：
  **借公共配置（`api_key_source == 'public'`）的人 → 部署方 key + 部署方模型 +
  部署方档位，全部钉死在 `resolve()`（`settings/store.py`）**；免费额度 =
  `MINDMAP_FREE_TIER_API_KEY` 公共密钥 + 每 IP 每天 3 次（`generation/quota.py`，
  计费点在 `agent/router.py` 开跑前 `quota.consume(ip)`，失败路径有 refund）。
  付费路径（自己存 key，`api_key_source == 'saved'`）行为保持逐字节不变。
- **账号**：库里只剩 `admin`（密码 `admin123`）。它是**部署方**（第一个注册的
  账号，能改"本站共享配置"），面板里存了部署方 env 那把 key 作为 BYOK——
  做②的测试时可以注册一个临时账号（没存 key = 天然免费模式），测完删。
  今天免费额度桶已用 1/3（IP `27.39.221.106`，`free_quota` 表可见）。
- **两个并行会话正在同一台 ECS / 同一个 worktree 上干活**，纪律：
  - 提交必须 `git commit -F 消息文件 -- 点名文件`，绝不 `git add -A`；
  - **不要动检索/外部搜索相关文件与 `/etc/genai-mindmap/env` 里的检索部分**
    （那是另一个会话的 N2 任务）；
  - 不要随手 `systemctl restart genai-mindmap`（会打断别人的验证）。
- **已知无害残留**：`/opt/genai-mindmap/backend/app/generation/free_models.py`
  是 tar 覆盖式安装（`genai-cd-apply` 不删除已移除文件）留下的死文件，
  运行代码已无任何 import；新代码不读 `MINDMAP_FREE_TIER`（该行已从 env 移除）。
  空闲时可在 ECS 上 `rm` 掉它。

### 新会话 0→1 导航

| 路径 | 职责 |
| --- | --- |
| `backend/app/settings/store.py` | 模型配置的落库与 **`resolve()`——全仓唯一"库 > 环境变量"优先级与免费钉死的实现**，②的主战场 |
| `backend/app/settings/router.py` | `/api/settings/model` 的 GET/PUT/POST test，②要在这里加响应字段 |
| `backend/app/settings/probe.py` | "测试连接"的单步探测（保存时验证可复用它） |
| `backend/app/generation/service.py` | `chat_async`（工具内部生成出口）、`UNAVAILABLE_STATUSES`、`_model_for`、`deep_override` 语义 |
| `backend/app/agent/provider.py` | 外层工具循环的模型出口（与上者共享 `_model_for`/`UNAVAILABLE_STATUSES`） |
| `backend/app/agent/router.py` | 生成入口：额度计费（`quota.consume`/`refund`）、`free_quota_exhausted` 429 |
| `backend/app/generation/quota.py` | 公共密钥 + 每 IP 每天次数（`remaining(ip)` / `consume` / `refund` / `seconds_until_tomorrow`） |
| `backend/app/db/schema.py` | `init_schema()` 建表与迁移机制（②加列走这里，`schema_migrations` 表） |
| `frontend/src/components/SettingsPanel.vue` | 模型设置面板（免费模式判据 = `api_key_source === 'public'`） |
| `frontend/src/components/ChatDock.vue` | 深度思考按钮（`toggleDeepThinking`，免费模式 toast 在 `data-test="deep-thinking"`） |
| `frontend/src/stores/settings.ts` | `SETTING_SOURCE_*` 常量族与 save 流 |
| `docs/DEPLOY.md` / `.github/workflows/deploy.yml` | 部署：**打 `v*` tag 即发布**；deploy job 在 ECS self-hosted runner 上跑 `genai-cd-apply` + 健康自检 |

**常用命令**（详见 AGENTS.md）：

```bash
# 后端（backend/ 下）——跑测试前先 pg_isready，库连不上不是 skip 是全红
pg_isready -p 55433            # 缺省测试库 postgresql://postgres@127.0.0.1:55433/mindmap_test
python -m pytest -o addopts="" -q
python -m ruff check app tests
python scripts/export_openapi.py   # 改契约后必须重导（CI 有快照逐字节比对闸）

# 前端（frontend/ 下）
npm test && npm run type-check
npm run gen:api                    # 由 backend/openapi.json 重生成 schema.d.ts
```

**ECS**：`ssh -i C:/Users/11211/.ssh/deploy_key -o IdentitiesOnly=yes -o BatchMode=yes root@47.119.154.142`
服务布局：`/opt/genai-mindmap` + uvicorn(127.0.0.1:8000, systemd `genai-mindmap`)
+ nginx + PostgreSQL 16（`sudo -u postgres psql -d mindmaps`）。
env：`/etc/genai-mindmap/env`（改完要 restart，见上面"不要随手 restart"）。

**提交**：Conventional Commits，标题英文前缀+中文描述，正文末尾两行
`AI 工具：` / `AI 模型：`（如实写）。

---

## ② 登录用户可切回免费额度（优先级最高，先做）

### 已拍板的决策

1. 额度口径**维持按 IP**，界面文案写"**每天 3 次**"（不要出现"每 IP/设备"字样，避免暴露机制）。
2. 免费模式下密钥栏**保留"清除已保存的密钥"入口**（禁用态 + hover 说明"当前在用免费额度，密钥已保存但未启用"）。
3. 保存 key 的动作 = 自动把开关置为"用自己模型"（保留现有逻辑），但**密钥不清除**——暗存，切回免费时还在。

### 行为核心：`resolve()` 决策矩阵（`settings/store.py`）

前两个分支与现状逐字节一致，只有第三分支是新的：

| 身份行状态 | 行为 |
| --- | --- |
| 没存 key | 借用共享配置（钉死模型/档位，`api_key_source='public'`）——**现状不变** |
| 存了 key，`prefer_free=false`（缺省；保存 key 时自动置 false） | 用自己 key——**现状不变** |
| 存了 key，`prefer_free=true` | **无视已存 key**，走免费档：base/model/deep_model/effort 取部署方那份，`api_key_source='public'`；**当天余量为 0 时静默回落到自己 key**（`api_key_source='saved'`），并让响应能说明"免费次数用完，本次用了你的模型" |

两个关键联动（改完要验证）：

- **`agent/router.py` 的计费闸不用改**：它判 `resolve().api_key_source == SOURCE_PUBLIC`，
  `prefer_free=true` 时 resolve 返回 public → 自动计费；回落时返回 saved → 不计费。
  这是把开关做进 `resolve()` 而不是散在各调用点的理由。
- **前端免费模式判据不用改**：`SettingsPanel` 的 `isFreeTier` 判 `api_key_source === 'public'`，
  prefer_free 打开后 resolve 返回 public，免费样式自动生效。

### 改动面

**后端**

- `backend/app/db/schema.py` + `settings/store.py`：`model_settings` 加列
  `prefer_free`（TEXT，`'1'`/空，沿用该表其它布尔的老写法先看一眼；用
  `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` 迁移，登记 `schema_migrations`）。
  参考 `change-map-schema` skill。
- `settings/store.py::resolve()`：上面矩阵；余量判断用 `quota.remaining(ip)`
  （注意：resolve 拿得到 client ip 吗？拿不到就从**请求作用域**传入——看
  `settings_store.resolve()` 现在无参，需要加一个可选参数或把余量判断放在
  `agent/router.py` 计费闸那一层。**建议后者**：resolve 只认 `prefer_free`，
  "余量 0 → 回落自己 key"的判定放计费闸/生成入口，那里本来就有 ip 和
  `quota.consume`。这样 resolve 保持纯函数。落点写清楚再动手。）
- `settings/router.py`：
  - GET 响应加 `prefer_free: bool` 与 `free_quota_remaining: int | null`
    （仅当当前生效是 public/免费模式时给数字，否则 null）。
  - PUT 请求体加 `prefer_free`；**保存 key 的同一请求强制 `prefer_free=false`**（后端做，不信任前端）。
- 契约变更 → **同一提交**里重导 `backend/openapi.json`（CI 快照闸），前端 `npm run gen:api`。
  参考 `add-api-endpoint` skill。
- 测试：`tests/test_borrowed_config.py` 扩三条（prefer_free=true 无视 saved key；
  保存 key 强制置 false；GET 字段形状）；`tests/test_quota.py` 若计费闸动了就补。

**前端**

- `SettingsPanel.vue`（登录态分支）：
  - 顶部加"使用免费额度"开关（bound 到 `prefer_free`，切换即 PUT 保存，改完即生效）；
  - 开关开 → 面板切免费样式（现有 `isFreeTier` 分支自动接管），显示"剩余免费次数：N/每天 3 次"；
  - 余量 0 → 开关禁用（文案"今天次数已用完，明天恢复"）；
  - 密钥栏在免费模式下：输入框禁用、"清除已保存的密钥"按钮禁用态 + hover 说明（已拍板）；
  - 保存 key 成功后开关自动变关（后端已强制，前端跟随响应渲染即可）。
- `stores/settings.ts`：save body 带上 `prefer_free`（dirty 判定加这个键）。
- `schema.d.ts` 由 `gen:api` 重生成。

**验收清单（真机，admin 之外注册个临时号测，测完删）**

1. 没存 key → 免费样式，生成一次，`free_quota` 对应 IP `used+1`；
2. 存 key → 自动切"自己模型"，样式变编辑态，生成不受额度限制；
3. 存 key 后把开关打开 → 免费样式恢复、显示剩余次数、生成计公共桶（DB 验证）；
4. 把免费额度耗到 0（或直接把 `MINDMAP_FREE_QUOTA_LIMIT` 调 1 试）→ 开关禁用；
   prefer_free=true 且余 0 时生成 → 回落自己 key，响应/明细有"免费用完"说明；
5. 清除密钥按钮在免费模式下的禁用态与 hover 文案。

**工作量**：后端 0.5–1 天，前端 0.5–1 天，联调半天。

---

## ④ 免费档 provider 换 DeepSeek 官方

### 部署方已给的官方文档事实（2026-12 版）

- 端点：`POST https://api.deepseek.com/chat/completions`——**注意没有 `/v1`**。
  面板的请求格式是 `<服务地址> + /chat/completions`，所以共享配置的 base_url 应填
  `https://api.deepseek.com`。探针时把 `https://api.deepseek.com/v1`（历史兼容路径）
  也测一下，以官方文档那条为准。
- 模型：`deepseek-flash`、`deepseek-v4-pro`（免费档用 **`deepseek-flash`**）。
- 思考控制：`thinking` 对象（type: enabled/disabled）**不要发**——后端目前也不支持；
  只发 `reasoning_effort`，合法值 **`none` / `low` / `high` / `max`**
  （兼容映射：minimal→low，medium/xhigh→high）。省略 = 默认思考强度 high。
- **免费 key**：在 `F:\Desktop\Token.txt` 里取**含 `ds：` 的那一行**（冒号是全角）。
  key 属于敏感信息：**只进 ECS env / 面板，不写进任何文档、提交、日志**。

### 第一步：探针（先跑，别直接切生产）

写一个一次性探针脚本（照 `scripts/probe_asr_credential.py` 的形状，读文件拿 key、
顶层无副作用、结果打 stdout），回答四个问题并记录到本文档末尾的"探针结论"节：

```bash
# 1) 端点连通（两种 base 都试）
curl -s -o /dev/null -w "%{http_code}\n" https://api.deepseek.com/chat/completions -X POST \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"deepseek-flash","messages":[{"role":"user","content":"hi"}],"max_tokens":4}'
# 2) reasoning_effort 的两个映射端都发一次：none / low，看 200 与正文
# 3) 流式：stream:true，确认思考增量字段名（预期 delta.reasoning_content，
#    chat_async 已同时认 reasoning/reasoning_content，理论不用改）
# 4) 错误形状：发一个不认识的模型名，看 4xx 形状（供错误文案与
#    UNAVAILABLE_STATUSES 判定参考）
```

（deepseek 是付费按 token，探针用 max_tokens=4，成本可忽略。）

### 第二步：切换与代码侧改动

- **配置切换**：探针通过后，用 admin 在面板里把共享配置改成
  `base_url=https://api.deepseek.com`、`model=deepseek-flash`、"存为共享配置"。
  **别直接改 env**——并行会话在动 env，面板这条路不冲突（instance 行在库里）。
- **代码侧两小块**（这是④真正的代码改动）：
  1. `settings/store.py::resolve()` 免费分支：档位从"钉死部署方那份"改为
     **跟随本人深度思考开关**——取 `stored.reasoning_effort`，`'off'` 映射为
     `'none'`，其余原样发（面板值域 low/medium/high/max 落到 deepseek 的合法值
     由 deepseek 的兼容映射兜：medium→high）。没存档位的新用户默认 on（low）。
     模型名仍钉死。同时 `deep_override()` 免费档的语义跟着对齐（免费档深度
     思考不换模型，就是档位 none/low 的差别）。
  2. 前端：`ChatDock.vue` **移除**"免费模式下无法关闭深度思考"的 toast（它存在的
     理由是 glm 不可关思考，换 deepseek 后限制消失，按钮在免费模式恢复双向可用）；
     `SettingsPanel.vue` 免费档位只读文案改为"跟随「深度思考」开关：off=none，on=low"。
     相关测试同步改（`chat-dock.spec.ts` 里那条 toast 用例删除/改写）。
- **额度机制不动**：仍 3 次/天按 IP；deepseek 按 token 计费，3 次/天的成本可控。
- **验收**：免费模式生成一次（on）+ 关深度思考再生成一次（off），DB runs 里看
  `served_model=deepseek-flash`；`free_quota` 计费正常；画布上思考过程可见性符合档位。

**工作量**：探针 0.5 小时，代码两小块 0.5 天（含测试），验证 0.5 小时。

---

## ③ 思考强度跨 provider 兜底（N1，用户已拍板：**不删 `off`，直接做运行期自适应兜底**）

### 决策

`off` 保留在档位值域里——它是"深度思考"按钮双向绑定的关键（按钮关=写 `off`）。
处理上游不认 `off`/某档位的问题，用**运行期自适应**而不是值域收窄：

- **判据**：上游返回 **400 且响应体里出现 `reasoning_effort` 字样**（OpenAI 风格
  是 `{"error":{"param":"reasoning_effort","code":"unsupported_value"}}`，各家
  文案不同，所以**匹配键名不匹配文案**）。命中 → **去掉该键重发一次**，
  并在 done 帧上如实标注"该模型不支持所选思考强度，已按其默认档"。
- **落点**：两个发请求出口——`agent/provider.py` 与 `generation/service.py::chat_async`。
  判据写成**一份实现**（仿 `UNAVAILABLE_STATUSES` 的共享模式：helper 放
  `generation/service.py`，provider import 它），不然两处漂移。
  注意 400 不在 `UNAVAILABLE_STATUSES` 里、不能因此进"换模型"循环——这是一次
  请求内的"去参数重试"，不是换候选。
- **可选增强（建议做）**：base/model 含 `deepseek` 时，`'off'` 在**发请求前**直接
  映射为 `'none'`（deepseek 合法值里有 none，映射后连 400 都不会发生）。这是
  `_model_for()` 里 deepseek 特判的同一模式，有先例。映射放在请求边界（`_attempt`
  / `attempt_body` 组装处），不改库里的存值。
- **测试**：伪造一个"400 且 body 含 reasoning_effort"的假上游（照 test 里
  替换 `_client()` 的手法），断言：重发一次成功、done 帧有标注；deepseek 命名
  时 off→none 的映射断言。

**工作量**：0.5 天内（含测试）。②做完再做这条，别穿插。

---

## ① provider 预设（答辩后再说，这里只留形态）

前端静态 preset 注册表：`provider → { base_url 模板, 常用模型列表, 兼容标记 }`，
下拉选择自动填 base_url。可参考 GitHub 上 cherry-studio / lobe-chat / one-api 的
provider 清单抄结构。**硬约束**：本后端只讲 OpenAI 兼容 `/chat/completions`，
anthropic / bedrock / google-vertex 等原生协议标"不兼容"不做/置灰。
内置 5–8 个兼容 preset（deepseek、moonshot、dashscope-qwen、openai、openrouter、
siliconflow、groq、mistral）约 0.5 天。

---

## 推荐执行顺序与分支

1. `feat/free-quota-switch`（②）：后端 → 契约重导+gen:api → 前端 → 真机验收 → 合 main。
2. `feat/deepseek-free-provider`（④+③的 deepseek 映射）：探针 → 切配置 → 代码两小块+③兜底 → 真机验收。
3. ③的通用兜底如果时间不够，deepseek 映射已解决本站主要场景，兜底可答辩后。

每条做完跑全量 `pytest -o addopts="" -q` + `npm test` + `npm run type-check`，
打 tag 发布前确认 main CI 绿（tag 触发 deploy，deploy 失败看是不是
artifact 下载 digest-mismatch——重跑 `gh run rerun <id> --failed` 即可，上次就是这样）。

---

## 探针结论（2026-12-05 实测，`scripts/probe_deepseek_free.py`）

复跑：`cd backend && DEEPSEEK_API_KEY=... python scripts/probe_deepseek_free.py`
（脚本只从环境变量取凭证，不读文件、不回显 key；`max_tokens=4` 的小请求）。

| 问题 | 读数 |
| --- | --- |
| `base_url` 写不写 `/v1` | **两个都通**：`https://api.deepseek.com/chat/completions` 与 `https://api.deepseek.com/v1/chat/completions` 都 200。面板 base 仍填 `https://api.deepseek.com`（不带 `/v1`），与"base + /chat/completions"的拼法一致 |
| 模型 id | `GET /models` 返回 `deepseek-flash`、`deepseek-v4-pro` 两个；两者 `max_tokens=4` 都 200 |
| `reasoning_effort` 档位域 | `none` / `low` / `high` / `max` **四档都 200**；不带这个键时默认会思考（返回 `reasoning_content`） |
| 思考增量字段 | `stream:true` 的 delta 键是 `content` + `reasoning_content`（没有 `reasoning`）；思考增量在 `reasoning_content`。`reasoning_effort=none` 时没有思考内容、直接出正文 |
| 未知模型错误形状 | `400` + `{"error":{"message":"The supported API model names are deepseek-flash, deepseek-v4-pro, but you passed ...","type":"invalid_request_error"}}`；**正文里没有 `reasoning_effort` 这个词**（③ 的兜底判据不会被它误触发） |
| 判据注意 | `max_tokens` 很小时思考会把预算吃光（正文为空、`finish_reason=length`），探针与测试别把"空正文"读成"端点坏了" |

推论：`off`（面板字面值）**不是** DeepSeek 认识的值 → 免费档在 `resolve()` 里翻译
（`off→none`、`minimal→low`、`medium/xhigh→high`，其余原样），付费档在请求边界
翻译（③）；两处都翻译之后，任何路径都不会把 `off` 发给 DeepSeek。

## 2026-12-05 接手的执行记录

- **② `feat/free-quota-switch`：已完成（提交 `a97544a`，随本分支的 dev→main PR 合入）。** 后端（`model_settings.prefer_free`、
  `resolve()` 偏好与 `own_key_only()` 回落、额度闸的"余量 0 回落自己密钥"、
  `DoneEvent.notice`、GET/PUT 契约、`openapi.json` + `schema.d.ts`）、前端（设置面板开关/
  余额文案/免费档禁用清除密钥、`schema.d.ts` 类型镜像、ChatDock 不动）与测试（后端
  `test_borrowed_config.py`/`test_quota.py`、前端 `settings-panel.spec.ts`）都已落盘，
  全量后端 4272 passed、前端 1652 passed、`type-check` 通过。
- **④ DeepSeek 免费档：已完成。** 探针已跑完（见上）；代码侧改 `resolve()` 的免费档
  档位跟随（DeepSeek 方言翻译、空档默认 `low`）与 `deep_model` 钉死（免费档深度思考
  不改模型，只改档位），去掉 ChatDock 的"免费模式下无法关闭深度思考"提示（免费档也
  照常记用户开关），更新面板文案；补了 `test_borrowed_config.py` 第 6 节与前端用例。
- **③ 通用兜底：已完成。** 判据是"400 且正文点名 `reasoning_effort`"→ 删掉这个键
  重试**一次**，两个发请求的出口共用同一份实现（`generation/service.py::drop_unsupported_effort`，
  `agent/provider.py` 复用），400 不进入换模型循环。同时在请求边界做 DeepSeek 方言
  翻译（`off→none`、`minimal→low`、`medium/xhigh→high`），所以付费用户存 `off` 也不会
  把面板字面值发给 DeepSeek。降级不静默：`done` 帧的 `notice` 会追加"该模型不支持所选
  的思考强度，这次已按它的默认档生成"，前端与免费额度回落提示共用同一条告警位。
  测试：`backend/tests/test_effort_fallback.py`（16 条，含"只重试一次""非档位 400 不重试"
  "没选档不发键"）。一处测试陷阱已记在文件里：`asyncio.run()` 会新建 task，ContextVar
  在协程内 set 的值不外传，所以降级说明必须在协程内读取（生产路径 `_frames` 与模型
  调用同一 task，不受影响）。
- **验证读数（2026-12-05）**：② 提交 `a97544a` 后全量后端 4272 passed、前端 1652 passed；
  ④+③ 落盘后相关子集 189 passed（settings/quota/borrowed/effort）、前端 `type-check`
  通过、`tests/agent.spec.ts` + `settings-panel.spec.ts` + `chat-dock.spec.ts` 185 passed；
  最终全量读数随 dev 提交记录。
- 真机（ECS）验收需等部署后执行：`MINDMAP_FREE_TIER_API_KEY` 换 DeepSeek key（或部署方
  在面板里把共享配置存成 `https://api.deepseek.com` + `deepseek-flash`），再按 ②/④
  的验收清单走一遍。本轮交付是开着的 dev→main PR，部署与真机验收在合并后由发布人执行。

