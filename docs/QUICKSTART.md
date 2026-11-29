# QUICKSTART：从 `git clone` 到浏览器里有一张图

这份文档只有一个目标：**让下一个人的第一步尽可能短**。它不解释架构（那是
[ARCHITECTURE.md](ARCHITECTURE.md)），不解释为什么这么设计（那是 [FLOW.md](FLOW.md)），
只给一条**每一步都能立刻验证**的路。

判据是"能跑"，所以每一步后面都跟着一句 **怎么知道这步过了**——复制粘贴就能执行。
序号即顺序，跳步会坏在下一步。

> 这份文档的形态抄的是 `docs/acceptance-scripts/journey.spec.mjs`：那道闸只回答
> "一个新用户照着手册走，能不能拿到一张能用的图"。区别是它用真浏览器跑，
> 这里用你。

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

装完 PG 之后，口令如果不是默认的 `postgres`，第 4 步要传 `MINDMAP_PG_DSN`
（见那一步的说明）。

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
2. 找 `psql`（PATH 优先，退回到 `C:\Program Files\PostgreSQL\*\bin`——Windows
   安装包默认不把 bin 加进 PATH，这是最常见的"装了我以为有"）
3. 定连接串：环境变量 `MINDMAP_PG_DSN` > `backend\.env` > 内置本地约定
4. **库里没有 `mindmaps` 就建一个**，然后跑 `init_schema`（20 张表建到终态）
5. 没有 `backend\.env` 就从 `backend\.env.example` 拷一份，**然后起后端和前端**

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

- **贴材料**：把一段文字（或 .txt / .md / .docx / .pdf）贴进输入框，点生成。
- **只给一个主题**：输入一句话，点生成——它会先去外部检索（中文维基 / arXiv /
  快懂百科等）再生成。

**怎么知道这步过了**：画布上出现了**至少一个根节点与它的分支**，且左侧节点树里
能点到它们。关掉页面重开，图还在（这是"保存"真的落库了，不是只在前端内存里）。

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
| `找不到 PostgreSQL 客户端 psql.exe` | PG 没装，或装在非标准目录。装完重跑第 4 步 |
| `连不上 PostgreSQL 127.0.0.1:5432` | 服务没起（Windows 服务里找 `postgresql-x64-16`），或口令不是默认值 |
| `建库失败` | 当前角色没有 CREATEDB 权限。用超级用户 `createdb -U postgres mindmaps` 手工建一次，然后重跑 |
| 后端窗口报 `ModuleNotFoundError` | 装依赖时用的 python 与运行时不是同一个（`.venv` 与 PATH 上的 python 混了） |
| 前端打得开，每个接口 502 | 后端没起来。看 `backend` 那个窗口的第一条报错 |
| 生成报"没配置模型密钥" | 这是**可读的报错**不是故障：`MINDMAP_LLM_MODE` 不是 demo 而密钥是空的 |
| 端口 8000 被占用 | 上一次的后端还在跑。关掉那个窗口，或 `netstat -ano \| findstr :8000` |

---

## 五步之后，真正的验收在哪里

这份 QUICKSTART 保证的是"能跑起来、能出一张图"。它**不**保证这张图好用，
也不保证改了代码没有回归——那是另外两类问题，各有各的闸：

- **"这版能不能发布"**：`node docs/acceptance-scripts/journey.spec.mjs --repeat=1`，
  真浏览器、真后端、真模型。判据与它答不了什么，见 [JOURNEY-SPEC.md](JOURNEY-SPEC.md)。
- **"改的这个函数有没有回归"**：`cd backend && pytest`，以及 CI 里那十七道静态闸
  （清单与它们各自判什么，见 [SCRIPT-HYGIENE.md](SCRIPT-HYGIENE.md) 与
  [DOC-CLAIMS.md](DOC-CLAIMS.md)）。
- **"我有没有不小心把密钥提交上去"**：`cd backend && python scripts/check_no_secrets.py
  --history --gate`。当前文件与**历史**都扫，命中一律打码显示。
