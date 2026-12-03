# QUICKSTART：从 `git clone` 到浏览器里有一张图

这份文档只有一个目标：**让下一个人的第一步尽可能短**。它不解释架构（那是
[ARCHITECTURE.md](ARCHITECTURE.md)），不解释为什么这么设计（那是 [FLOW.md](FLOW.md)），
只给一条**每一步都能立刻验证**的路。

判据是"能跑"，所以每一步后面都跟着一句 **怎么知道这步过了**——复制粘贴就能执行。
序号即顺序，跳步会坏在下一步。

> 这份文档的形态抄的是 `docs/acceptance-scripts/journey.spec.mjs`：那道闸只回答
> "一个新用户照着手册走，能不能拿到一张能用的图"。区别是它用真浏览器跑，
> 这里用你。
>
> 而**这份文档本身现在也有一道闸**：`docs/acceptance-scripts/cold-start.spec.mjs`
> 从一个空目录照这五步做一遍（连 `git clone` 一起），最后在浏览器里拿到一张图。
> 它不许知道你我知道的事——`git clone`、`pip install -r requirements.txt`、
> `backend\scripts\start-dev.bat` 这些命令都是**逐字**从本文里取的，开跑前先核一遍；
> 改了这里的写法而没改它，它会红。所以改这份文档时顺手跑一次它，理由与判据见
> [COLD-START.md](COLD-START.md)。

---

## 前置：你要装三个东西（一次性）

| 要什么 | 版本 | 为什么必须有 |
|---|---|---|
| Python | 3.12（3.13 实测也能跑） | 后端 |
| Node.js | 24 或更新的 LTS | 前端构建 |
| PostgreSQL | 16 | **主存储**。没有它连不起来——建表在进程启动时做 |

PostgreSQL 是三个里最容易被跳过的一个：它以前是 SQLite（一个文件句柄，不用装），
迁到 PG 之后"起服务"多了一个前置。`start-dev.bat` 会替你把库和表都建好，
但**装 PG 这一步替不了**。

装完 PG 之后，如果你的实例不是"官方安装包默认口令 + 5432"，第 4 步要传
`MINDMAP_PG_DSN`（见那一步的说明）。脚本会自己探测本机在跑的 PG，撞不上才要你指定。

**不想装 PG** 也可以：`docker compose up` 那条路见第 6 节（**未在本机验证**，
理由写在那一节）。

---

## 第 1 步：拿到代码

```
git clone <仓库地址> genai-mindmap
cd genai-mindmap
```

**怎么知道这步过了**：`git log -1 --oneline` 有一行输出。

---

## 第 2 步：装后端依赖

```
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt      # Windows
# .venv/bin/pip install -r requirements.txt        # macOS / Linux
```

**怎么知道这步过了**：

```
.venv\Scripts\python -c "import fastapi, uvicorn, psycopg, psycopg_pool; print('ok')"
```

打印 `ok` 就对了。这一步要几分钟——`docling` 会拖进来 torch，几个百 MB。
第一次装慢是正常的，不是卡死。

> 不建虚拟环境也行：`start-dev.bat` 找不到 `.venv` 会退回到 PATH 上的 `python`，
> 前提是那个 python 也装过 `requirements.txt`。虚拟环境更干净，但不是硬要求。

---

## 第 3 步：装前端依赖

```
cd ..\frontend
npm ci
```

**怎么知道这步过了**：`Test-Path node_modules`（PowerShell）或 `ls node_modules`
有输出，并且 `cd ..\..` 之后 `frontend\node_modules\.bin\vite.cmd` 存在。

`npm ci` 而不是 `npm install`：前者严格照 `package-lock.json` 装，装出来的树与
CI 一致。用 `npm install` 会在本地悄悄升几个小版本，然后你看到的行为 CI 复现不了。

---

## 第 4 步：一条命令起服务

回仓库根目录：

```
backend\scripts\start-dev.bat
```

它依次做五件事，**每一件都幂等**（跑第二遍不会坏）：

1. 找 Python（`backend\.venv` 优先，退回到 PATH）
2. 定连接串：环境变量 `MINDMAP_PG_DSN` > `backend\.env` > **自动探测**
   （挨个试连本机正在跑的 PG）> 内置本地约定
3. **库里没有 `mindmaps` 就建一个**。**表不在这建**——见下一小节
4. 没有 `backend\.env` 就从 `backend\.env.example` 拷一份
5. **起后端，等 `/api/health` 真的返回 200，然后起前端**

第 2、3 步**不需要 `psql`**：探测与建库都走 `psycopg`（Python 驱动），所以
"装了 PG 但 bin 没进 PATH"不再是一个会让启动失败的前提——Windows 安装包默认就是
那样。口令也不是写死的：脚本只试几组公开约定（官方安装包的默认口令、本机惯用端口
的 trust），撞不上会**逐个打印每个候选的失败原因**并请你用 `MINDMAP_PG_DSN` 指定，
而不是把所有情况都说成"服务没起"。

**怎么知道这步过了**：脚本自己会等 `/api/health` 真的返回 200，并打印
`后端已就绪（等了 N 秒）`，最后打一张表：

```
================================================================
  前端      http://127.0.0.1:5173
  后端      http://127.0.0.1:8000
  接口文档  http://127.0.0.1:8000/docs
================================================================
  生成走 demo 模式——要真出图，填 MINDMAP_LLM_API_KEY。
```

脚本退出码 0 = 过了。**不设任何密钥也能走到这里**——这就是这一步的设计判据。

### 常见误解：表不用你建

**不要手工跑 `init_schema`，也不要照任何旧笔记里的 `python -c "from app.db.schema
import init_schema; init_schema()"` 做一次。** 不需要，而且更慢。

事实只有一条，位置是 `backend/app/main.py:42`：**后端的 lifespan 每次启动都跑
`init_schema()`**，把 20 张表与索引建到终态。它自身幂等（`CREATE TABLE IF NOT
EXISTS` + `ADD COLUMN IF NOT EXISTS`，都是服务端原子判据），多 worker 同时启动也
安全。所以：

> `/api/health` 回 200 ⟹ 表已经建好了。

这个蕴含不是巧合：uvicorn 在 lifespan 的 startup 返回之前**不接受请求**，而
`init_schema()` 就在 startup 里、且是同步调用——它没跑完，`/api/health` 就不会有
响应。第 4 步等的那 200，本来就是建表的判据。

三种你可能会想"那我手工建一次"的场合，逐个说清为什么都不该：

| 你想的理由 | 实际 |
|---|---|
| "后端起来之前，总得有人先把表建好" | 起后端之前脚本只做两件事：探库、建库。**两者都不读表**。没有"表还没建"的时间窗 |
| "手工跑一次更快" | 更慢。那条命令是另起一个 python 进程，实测 **20.4 秒**，其中约 20 秒在等它自己打开的连接池关不掉（`couldn't stop thread 'mindmap-worker-N' within 5.0 seconds` ×4）。真正的 DDL 是零点几秒 |
| "我想把表更新到新版本" | 重启后端就是。加列写在 `app/db/schema.py` 的终态清单里，每次启动补齐 |

**为什么这一小节必须存在**：删掉一个步骤而不解释，下一个人会从别处把它学回来
（旧笔记、旧群聊、某个脚本的注释）。所以它写在这里，而不是只写进那次提交说明。

配套的行为变化：如果表真建不出来（库连不上、角色没有 `CREATE` 权限），现象是
后端窗口里一条报错 + `/api/health` 90 秒不响应 → **脚本中止并返回 1**，不再是
"打个警告继续起前端"。判据从"单独跑一次建表"搬到了"健康检查"，没有丢。

口令不是默认值、或者库在别的机器上时：

```
set MINDMAP_PG_DSN=postgresql://<用户>:<口令>@<主机>:5432/<库名>
backend\scripts\start-dev.bat
```

想同时跑两个检出（8000 被占），换库换端口：

```
set MINDMAP_DEV_DB=mindmaps_second
set MINDMAP_DEV_PORT=8001
backend\scripts\start-dev.bat /backend-only
```

只起后端、不要那两个窗口：加 `/backend-only`。

---

## 第 5 步：在浏览器里拿到一张图

打开 **http://127.0.0.1:5173**，然后两条路任选一条：

- **贴材料**：点「添加材料」→ 面板里出现「粘贴材料正文」→ 把一段文字贴进去 →
  点「添加文本到来源」。**然后还要写一句主题**：纯粘贴的文字没有标题，不写主题时
  生成按钮是灰的（界面会直说"粘贴的材料没有标题——写一个主题"）。
  也可以上传 `.txt` / `.md` / `.docx` / `.pdf` 代替粘贴：带文件名的材料**不用**写主题。
- **只给一个主题**：输入一句话，点生成——它会先去外部检索（中文维基 / arXiv /
  快懂百科等）再生成。

然后点「生成导图」。

**怎么知道这步过了**（三条，缺一条都不算）：

1. 画布上出现了**至少一个根节点与它的分支**；
2. ☰（左上「历史导图与更多操作」）打开后，那句「N 个节点」与画布上的数目一致，
   并且列表里能点到它们；
3. **点一次 ☰ →「保存」**，刷新页面，再从 ☰ 的历史列表里**打开**它——图还在。

第 3 条里的两个动作都不能省，它们都是产品的真实行为、不是故障：**生成之后不会自动
保存**（状态行会写"还没保存"），**刷新之后也不会自动回到上一张图**（要从历史里打开）。
这一条判的是"保存真的落库了"，所以它必须包含"保存"这个动作本身。

**demo 模式**下这张图是**占位图**：结构与交互全真，正文是占位文字，不调模型。
要真正文，两件事之一：

- 在页面的**设置面板**里填 `MINDMAP_LLM_API_KEY`（不用改文件，重启也不用）；
- 或者改 `backend\.env`：`MINDMAP_LLM_MODE=model`、`MINDMAP_LLM_API_KEY=…`、
  `MINDMAP_LLM_MODEL=…`，然后重跑第 4 步。

没配密钥时点生成，得到的是一句**可读的报错**（"没配置模型密钥"），不是崩溃，
也不是静默的假图。

---

## 第 6 步（可选）：想要"一条命令、不用装 Python/Node/PG"

```
copy backend\.env.example .env         # compose 读根目录的 .env，缺了会直接报错
docker compose up -d --build
```

三件一起起：PostgreSQL 16 + 后端 + 前端（nginx 发静态 + 反代 `/api`）。
起来后打开 `http://localhost/`。

**这一节没有在本机验证过**，而且不是因为偷懒：**开发机上没有装 docker**
（`Get-Command docker` 返回空）。所以上面三条命令是从 `docker-compose.yml` 与
`docs/DOCKER.md` 的静态核验推出来的，不是跑出来的。

静态核验过的是这些：compose 解析出三个 service（`backend` / `postgres` /
`frontend`）；两个 Dockerfile 与 `docker/nginx.conf` 都存在；`${MINDMAP_PG_PASSWORD:?…}`
这种写法在变量缺失时会**报错退出**而不是带空口令起库；`env_file: .env` 指的那份
文件被 `.gitignore` 覆盖（不进仓库）。

逐条未验证清单与"可能怎么坏"在 [DOCKER.md](DOCKER.md) 第 9 节——那一节比这一节
重要，装 docker 之前先读它。

**它与第 4 步互斥**，别同时跑：两边都要 8000（后端）与 5432（PG），而且会连同一个库。

---

## 卡住了先看这里

| 现象 | 十有八九是 |
|---|---|
| `没找到能连的 PostgreSQL` | 本机没有 PG 在跑，或者它在非默认端口/口令上。装一个，或按上一行末尾列出过的候选失败原因设 `MINDMAP_PG_DSN` |
| `连不上 PostgreSQL 127.0.0.1:5432`／`:55433` | 服务没起（Windows 服务里找 `postgresql-x64-*`），或口令不是它试的那几个约定值 |
| `建库失败` | 当前角色没有 CREATEDB 权限。用超级用户手工建一次（`psql -U postgres -c "CREATE DATABASE mindmaps"`），然后重跑 |
| 后端窗口报 `ModuleNotFoundError` | 装依赖时用的 python 与运行时不是同一个（`.venv` 与 PATH 上的 python 混了） |
| 前端打得开，每个接口 502 | 后端没起来。看 `backend` 那个窗口的第一条报错 |
| 生成报"没配置模型密钥" | 这是**可读的报错**不是故障：`MINDMAP_LLM_MODE` 不是 demo 而密钥是空的 |
| 端口 8000 被占用 | 上一次的后端还在跑。关掉那个窗口，或 `netstat -ano \| findstr :8000` |

---

## 五步之后，真正的验收在哪里

这份 QUICKSTART 保证的是"能跑起来、能出一张图"。它**不**保证这张图好用，
也不保证改了代码没有回归——那是另外两类问题，各有各的闸：

- **"明天交给他能不能用"**：`node docs/acceptance-scripts/cold-start.spec.mjs`。
  它从一个空目录照**这份手册**走一遍——clone、装依赖、起服务、出第一张图——并把每一步
  的耗时记下来。它答不了"图好不好用"（那是下一条），但它答得了"这五步有没有漏"。
  红了先判是"文档漏了"还是"产品坏了"，见 [COLD-START.md](COLD-START.md)。
- **"这版能不能发布"**：`node docs/acceptance-scripts/journey.spec.mjs --repeat=1`，
  真浏览器、真后端、真模型。判据与它答不了什么，见 [JOURNEY-SPEC.md](JOURNEY-SPEC.md)。
- **"改的这个函数有没有回归"**：`cd backend && pytest`，以及 CI 里那十九道静态闸
  （清单与它们各自判什么，见 [SCRIPT-HYGIENE.md](SCRIPT-HYGIENE.md) 与
  [DOC-CLAIMS.md](DOC-CLAIMS.md)）。
- **"我有没有不小心把密钥提交上去"**：`cd backend && python scripts/check_no_secrets.py
  --history --gate`。当前文件与**历史**都扫，命中一律打码显示。
