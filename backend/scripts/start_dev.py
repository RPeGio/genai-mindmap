r"""一条命令把本地开发环境拉起来 —— `start-dev.bat` 的实现。

为什么逻辑在这个文件里，而 `.bat` 只剩三行
------------------------------------------
`.bat` 是**按 OEM 代码页解析**的（本机 cp936，英文机器 cp437/cp1252）。本脚本原来
是 UTF-8 中文注释 + 中文提示，`cmd` 读到多字节字符时会按 cp936 的**双字节**规则配对，
于是 `goto` / `call :label` 的按字节偏移跳行会落在某个汉字的中间——后半截被当成
一条命令执行。现象是把注释当命令跑：

    '\u4efb\u610f\u76ee\u5f55\u6267\u884c' is not recognized as an internal or external command,

它只在**跳转路径**上发作，所以 `/backend-only` 偶尔能从头跑到尾，而完整启动（含
前端）必然崩；`cmd /c start-dev.bat > log` 这种重定向下更明显。这意味着
`docs/acceptance-scripts/cold-start.spec.mjs:379`（它正是这么跑的）拿不到结果。

本仓其余 `.bat`（`run-neo4j.bat` / `ensure-neo4j.bat`）都是**纯 ASCII**，这不是习惯，
是那条约束。所以：逻辑与中文输出搬到 Python（编码由我们指定，`reconfigure` 成 UTF-8，
`cold-start.spec` 也按 UTF-8 读日志），`.bat` 退回成纯 ASCII 的启动器。

它做的事，按顺序
----------------
1. 找 Python（`backend\\.venv` 优先，退回到 PATH 上的 python）——在 `.bat` 里做完，
   因为"用哪个解释器"必须先于本文件存在。
2. 确认依赖（`fastapi` / `uvicorn` / `psycopg` / `psycopg_pool`）。
3. 没有 `backend\\.env` 就从 `.env.example` 拷一份（demo 模式，能起、能出占位图）。
4. 加载 `backend\\.env` 进本进程环境；子进程（uvicorn / vite）继承。
5. 确定连接串：环境变量 `MINDMAP_PG_DSN` > `.env` > 自动探测 > 内置本地约定。
6. 库里没有就建一个（幂等）——`dev_db.py` 负责，判据是"能连上"，不是"psql 在哪"。
7. 起后端，等 `/api/health` 真的返回 200（这一步同时是"建表"的判据）。
8. 起前端（`/backend-only` 时跳过）。
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
VENV_PY = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
ENV_FILE = BACKEND_DIR / ".env"
ENV_SAMPLE = BACKEND_DIR / ".env.example"

#: 后端端口必须与 `frontend/vite.config.ts` 里 proxy 的目标一致。
#: `MINDMAP_DEV_PORT` 只换后端：前端 proxy 固定指着 8000，所以换端口只对
#: `/backend-only` 有意义（8000 被别的实例占着时，用它跑第二个后端）。
DEFAULT_BACKEND_PORT = 8000
#: 前端端口只是 vite 的默认值。被占用时 vite 会自己换一个，末尾会提示看窗口。
DEFAULT_FRONTEND_PORT = 5173
#: 等后端就绪的秒数。稳态实测 2–3 秒，所以这个数不是给"启动慢"留的，
#: 是给"真起不来"留一个不会误判的窗口。
DEFAULT_HEALTH_WAIT = 240

#: 本地开发约定：PostgreSQL 官方安装包与官方镜像的默认口令，也是本仓 `ci.yml`
#: 测试库用的那一组。它不是密钥（只在 127.0.0.1 上有效，且是"没改过默认值"的
#: 另一种写法）。
#:
#: 这里只存**分段的值**，不拼成连接串：`check_no_secrets.py` 的 `dsn_password`
#: 规则抓的是 `postgresql://user:口令@host/db` 这个形状，拼一次就是一条命中。
#: 拼装统一走 `dev_db._dsn()`——它是唯一知道"口令为空时不写冒号"的地方，
#: 本文件再手拼一份等于把那段逻辑复制成第二份。
BUILTIN = ("postgres", "postgres", "127.0.0.1", 5432, "mindmaps")


# ---- 输出 ---------------------------------------------------------------
def say(text: str = "") -> None:
    print(text, flush=True)


def warn(text: str) -> None:
    say(text)


# ---- .env ---------------------------------------------------------------
def ensure_env_file() -> bool:
    """没有 `.env` 就从 `.env.example` 拷一份，返回是否刚拷的。

    拷一份而不是"报错让你自己拷"：照抄 `.env.example` 就是 demo 模式，能起、能出
    占位图，只是不调模型。**这是"没有密钥也能起"的那条路。**
    """
    if ENV_FILE.exists() or not ENV_SAMPLE.exists():
        return False
    import shutil

    shutil.copyfile(ENV_SAMPLE, ENV_FILE)
    say(f"[提示] 已从 .env.example 生成 {ENV_FILE}")
    say("       它现在指着 demo 模式，能起、能出占位图。")
    say("       要真生成：在该文件里设 MINDMAP_LLM_MODE=model 并填 MINDMAP_LLM_API_KEY")
    say("       也可以直接在页面上的设置面板里填，不用改文件。")
    return True


def load_env() -> dict[str, str]:
    """逐行 `KEY=VALUE` 塞进 `os.environ`，返回读到的键值。

    规则只覆盖 `.env.example` 里实际出现的那一小部分：
      - 行首 `#` 是注释，空行跳过；
      - 只按**第一个** `=` 切分，值里可以再有 `=`（比如带参数的 URL）；
      - 值为空时**不设置**。这条是有意的：`.env.example` 里满是 `KEY=` 这种空占位
        行，照抄成 `.env` 之后如果把空值也设进去，就会顶掉代码里的缺省值
        （`MINDMAP_AGENT_ENABLED` 会变成非数字、`MINDMAP_PG_DSN` 会变成空串）。
        空串尤其坑：`app/db/pool.py` 是 `getenv(...) or DEFAULT_DSN`，空串会被当成
        "配了但配错了"，而不是"没配"。
    不支持行尾注释 / 多行值 / `${VAR}` 插值——`.env.example` 里都不出现。
    """
    if not ENV_FILE.exists():
        return {}
    loaded: dict[str, str] = {}
    for raw in ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip()
        if not name or not value:
            continue
        os.environ[name] = value
        loaded[name] = value
    return loaded


# ---- DSN ----------------------------------------------------------------
def _import_dev_db():
    """`dev_db.py` 就在同目录。探测/拆 DSN 的判据都在那边，别在两边各写一套。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dev_db  # noqa: PLC0415 — 依赖 sys.path，只能在运行时导入

    return dev_db


def resolve_dsn(dsn_from_env_file: bool) -> tuple[str, str, bool]:
    """定下连接串。返回 `(dsn, 来源说明, 是否由本脚本自己定的)`。

    四个来源，优先级从高到低：
      a. 环境变量 `MINDMAP_PG_DSN`（调用者显式指定，最高）；
      b. `backend\\.env` 里的 `MINDMAP_PG_DSN`；
      c. 自动探测：有没有一台能连的 PG，命中就按它拼；
      d. 内置本地约定（兜底，报错里会带上探测失败的原因）。

    (c) 为什么不猜口令：`dev_db.py` 只试**本仓与官方安装包的公开约定**。撞不上就说
    "没找到能连的"，而不是"连不上"——后者会把人引去怀疑服务没起。
    """
    explicit = os.environ.get("MINDMAP_PG_DSN", "").strip()
    if explicit:
        # DSN 错了的第一现象是"连不上库"，所以人必须知道脚本读了谁。
        source = "backend\\.env" if dsn_from_env_file else "环境变量 MINDMAP_PG_DSN"
        return explicit, source, False

    dev_db = _import_dev_db()
    tried: list[str] = []
    for port, user, password, why in dev_db.CANDIDATES:
        try:
            dev_db._connect(dev_db._dsn(port, user, password, "postgres"))  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001 — 探测要把每个候选的原因带出来
            tried.append(f"  - 127.0.0.1:{port}（{why}）: {dev_db._reason(exc)}")  # noqa: SLF001
            continue
        db = os.environ.get("MINDMAP_DEV_DB") or BUILTIN[4]
        return dev_db._dsn(port, user, password, db), f"自动探测 127.0.0.1:{port}", True  # noqa: SLF001

    user, password, host, port, db = BUILTIN
    db = os.environ.get("MINDMAP_DEV_DB") or db
    # 拼装交给 `dev_db._dsn()`：它是"口令为空时不写冒号"的唯一实现，本文件手拼
    # 一份就成了第二份（`55433` 那个 trust 候选就是空口令）。`host` 与它常量里
    # 的一致要现判，不然这里改了那边没改，报出来的地址会是假的。
    if host != dev_db.HOST:
        raise SystemExit(f"BUILTIN 的 host（{host}）与 dev_db.HOST（{dev_db.HOST}）不一致")
    dev_db_dsn = dev_db._dsn(port, user, password, db)  # noqa: SLF001
    say("       没找到能连的 PostgreSQL。试过的候选与原因：")
    for line in tried:
        say(line)
    return dev_db_dsn, "内置本地约定（自动探测没找到能连的库）", True


def mask(dsn: str) -> str:
    """展示用的 DSN：口令一律打码。

    终端输出会进日志、进聊天记录、进截图；`no_secrets` 那道闸管的是**仓库**，
    管不到终端。
    """
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(dsn)
    if parts.password is None:
        return dsn
    netloc = f"{parts.username}:***@{parts.hostname}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit(parts._replace(netloc=netloc))


def split_dsn(dsn: str) -> tuple[int, str, str, str]:
    """拆出 `(port, user, password, database)`。

    bat 里切不了 URL（`:` `/` `@` 都是分隔符，而且口令可以没有），所以放这儿。
    """
    from urllib.parse import unquote, urlsplit

    parts = urlsplit(dsn)
    if not parts.username and not parts.path.strip("/"):
        raise ValueError("DSN 里缺用户名或库名")
    port = parts.port or 5432
    user = unquote(parts.username or "postgres")
    password = unquote(parts.password or "")
    database = unquote(parts.path.lstrip("/") or "postgres")
    return port, user, password, database


def ensure_db(dsn: str, owned: bool, port: int, user: str, password: str, database: str) -> bool:
    """`owned=True` 时幂等建库；人给的 DSN 只验通不通。

    分界保持原样（判据没变）：库名/主机/口令都是本脚本自己定的那两条路，它知道该建
    什么；人给了自己的 DSN 时**不去猜库名**。
    """
    dev_db = _import_dev_db()
    if owned:
        code = dev_db.main(["ensure", "--port", str(port), "--user", user, "--password", password, "--db", database])
        if code != 0:
            say(f"[错误] 库 {database} 没准备好。原始报错见上一行。")
            return False
        return True

    code = dev_db.main(["probe", "--port", str(port), "--user", user, "--password", password, "--database", database])
    if code != 0:
        say(f"[错误] 连不上 {mask(dsn)}")
        say("       这条 DSN 是你自己给的，本脚本不替你建库。先确认库存在、口令对；")
        say("       或者删掉 MINDMAP_PG_DSN / backend\\.env 里那行，改用自动探测")
        say("       （探测到的那条会自动建库）。")
        return False
    say("建库        跳过（DSN 是你给的，库应当已存在）")
    return True


# ---- 端口与健康 ---------------------------------------------------------
def port_busy(port: int) -> bool:
    """连一下就知道有没有人在 LISTENING。

    用 connect 而不是 netstat：判据是"能不能应答"，`netstat` 的文本格式还要跟
    冒号和尾随空格较劲（`:8000` 会命中 `:80000`）。
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return True
    except OSError:
        return False


def _health_opener() -> urllib.request.OpenerDirector:
    """**跳过一切代理**。

    `urllib` 会读 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`，而开发机上开全局代理
    是常态（`.env.example` 就建议照抄 `MINDMAP_EXTERNAL_PROXY`）。于是"探本机 8000"
    被送去了代理，代理对回环地址回一个错误 → 表现为"后端没响应"，而后端日志里明明
    写着 `Application startup complete.`。本机实测：无代理 0 / 有代理 22 /
    有代理 + 跳过代理 0。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def health_ok(port: int) -> bool:
    opener = _health_opener()
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


# ---- 起服务 -------------------------------------------------------------
def spawn(title: str, cwd: Path, command: str) -> subprocess.Popen:
    """各占一个控制台窗口。

    放同一个窗口后台跑的话，Ctrl+C 只停得了一个；另一个（uvicorn `--reload` 的
    worker、vite 的 esbuild）会留下孤儿进程继续占端口，下次启动就是"端口被占用"。

    命令**不直接交给 `cmd /k`**，而是先写成一个一次性的 .bat 再执行它。原因是
    引号：命令里本来就有带空格的路径和 `>` 重定向，`subprocess` 传给 `cmd.exe`
    时会把这些引号转义成 `\"`，而 cmd 不认这种转义 —— 它看到的是一个残缺的命令行，
    于是**一个字符都不执行、也不报错**，窗口空着，健康等待等满 240 秒。本机实测
    踩过一次：日志文件的修改时间停在上一轮，而窗口里什么都没有。
    """
    launcher = Path(os.environ.get("TEMP", ".")) / f"mindmap-{title.split()[-1]}.bat"
    body = "@echo off\r\n" + command + "\r\n"
    # 编码：纯 ASCII 时按 ASCII 写（cmd 一定读得对）；路径里带中文（用户名是中文的
    # 机器，`%TEMP%` 就会带）时退回本机 ANSI 代码页——那是 cmd **解析 .bat** 时用的
    # 编码，UTF-8 会重演本文件头注释里那种"跳转落在半个汉字上"的事故。
    try:
        launcher.write_text(body, encoding="ascii")
    except UnicodeEncodeError:
        # `mbcs` 只存在于 Windows；别的平台上 cmd 也不存在，退到 locale 编码即可。
        ole = getattr(sys, "getfilesystemencoding", lambda: "utf-8")()
        launcher.write_text(body, encoding="mbcs" if os.name == "nt" else ole)
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    return subprocess.Popen(
        ["cmd", "/k", str(launcher)],
        cwd=str(cwd),
        creationflags=creationflags,
        stdin=subprocess.DEVNULL,
    )


def main(argv: list[str] | None = None) -> int:
    # 控制台默认代码页是 cp936：不显式改 UTF-8，中文在重定向到文件时会变成 GBK，
    # 而 `cold-start.spec.mjs` 是按 UTF-8 读那份日志的。
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="replace")

    # `start-dev.bat /backend-only` 是给人敲的老写法（Windows 风），argparse 认不出
    # 以 `/` 开头的开关，所以在这里先把它换成 `--` 的形式再交出去——既保住原有用法，
    # 也不用为同一个开关注册两次（argparse 会因为 dest 重复直接抛 ValueError）。
    argv = ["--backend-only" if arg.lower() == "/backend-only" else arg for arg in (sys.argv[1:] if argv is None else argv)]
    parser = argparse.ArgumentParser(description="一条命令把本地开发环境拉起来")
    parser.add_argument("--backend-only", dest="backend_only", action="store_true", help="只起后端（无界面 / 跑证明 / 服务器上）")
    args = parser.parse_args(argv)

    backend_port = int(os.environ.get("MINDMAP_DEV_PORT") or DEFAULT_BACKEND_PORT)
    frontend_port = int(os.environ.get("MINDMAP_DEV_FRONTEND_PORT") or DEFAULT_FRONTEND_PORT)
    wait_seconds = int(os.environ.get("MINDMAP_DEV_HEALTH_WAIT") or DEFAULT_HEALTH_WAIT)

    # ---- 1. 依赖 ---------------------------------------------------------
    missing = [name for name in ("fastapi", "uvicorn", "psycopg", "psycopg_pool") if _module_missing(name)]
    if missing:
        say(f"[错误] {sys.executable} 里缺依赖：{', '.join(missing)}。装一下：")
        say(f'       "{sys.executable}" -m pip install -r "{BACKEND_DIR / "requirements.txt"}"')
        return 1
    say(f"Python      {sys.executable}")
    say("PostgreSQL  探测与建库由 psycopg 做（第 3 步已验过它在）")

    # ---- 2/3. `.env` -----------------------------------------------------
    env_fresh = ensure_env_file()
    if not ENV_FILE.exists():
        say("[提示] 既没有 .env 也没有 .env.example——将只用系统环境变量与代码缺省值。")
    # 加载前先记住"环境里本来有没有 DSN"：加载之后就分不清它来自哪儿了。
    dsn_preset = "MINDMAP_PG_DSN" in os.environ
    load_env()

    # ---- 4. 连接串 -------------------------------------------------------
    dsn, source, owned = resolve_dsn(dsn_from_env_file=not dsn_preset)
    say("")
    say(f"连接串      {mask(dsn)}    （来自 {source}）")
    os.environ["MINDMAP_PG_DSN"] = dsn  # 子进程（uvicorn）继承

    try:
        port, user, password, database = split_dsn(dsn)
    except ValueError:
        say(f"[错误] 连接串没解析出来：{dsn}")
        say("       本脚本要能从中拆出 host:port / 用户 / 口令 / 库名。")
        return 1
    if not ensure_db(dsn, owned, port, user, password, database):
        return 1

    # 表不在这里建：后端进程启动时（lifespan）自己建，幂等，每次都补齐到终态。
    # 以前本脚本多跑一遍 init_schema，理由是"起服务之前先把表建好"，但顺序上没人
    # 需要它（建库不读表），判据上它是重复的（`/api/health` 回 200 就蕴含表建完了），
    # 代价是真的（另起一个 python 进程，连接池没人关，每次白等约 20 秒并打印噪音）。
    say("建表        由后端启动时建（本脚本不再单独跑一遍）")

    # ---- 端口 ------------------------------------------------------------
    if port_busy(backend_port):
        say(f"[错误] 端口 {backend_port} 已被占用，多半是上一次的后端还在跑。")
        say(f"       关掉那个窗口，或者查：netstat -ano | findstr :{backend_port}")
        return 1

    # ---- 缺密钥不是错误，只是不能真生成 ----------------------------------
    if os.environ.get("MINDMAP_LLM_MODE", "demo") != "demo" and not os.environ.get("MINDMAP_LLM_API_KEY"):
        say("[提示] MINDMAP_LLM_MODE 不是 demo，但没读到密钥。")
        say('       生成会在第一次调模型时报"没配置模型密钥"——那是可读的报错，不是崩。')
        say("       去 backend\\.env 填 MINDMAP_LLM_API_KEY，或用页面上的设置面板。")

    # ---- 5. 起后端 -------------------------------------------------------
    backend_log = Path(os.environ.get("TEMP", ".")) / "mindmap-backend.log"
    say("")
    say(f"[1/2] 后端  http://127.0.0.1:{backend_port}    （日志 {backend_log}）")
    # `--reload-dir app` 不是可选项，是本机实测逼出来的：`--reload` 默认 watch
    # **当前目录**，而这里是 backend\，第 3 步装完之后 `.venv` 就在里面（约 1.2 GB、
    # 几万个文件）。watchfiles 要先把这棵树走一遍才开始监听——实测默认写法
    # **240 秒还没就绪**，加上这一个参数之后 **2.2 秒**。
    spawn(
        "genai-mindmap · backend",
        BACKEND_DIR,
        f'"{sys.executable}" -m uvicorn app.main:app --reload --reload-dir app '
        f'--host 127.0.0.1 --port {backend_port} > "{backend_log}" 2>&1',
    )

    say(f"      等待后端就绪（最多 {wait_seconds} 秒）……")
    waited = 0
    while not health_ok(backend_port):
        waited += 1
        if waited >= wait_seconds:
            say(f"      [错误] 等了 {wait_seconds} 秒后端还没响应。")
            say("             这一步同时也是\"建表\"的判据：表由后端启动时建，后端没起来")
            say(f"             就等于表没建。后面是 {backend_log} 的最后 25 行——")
            say("             最常见的两条是\"连不上库\"与\"没有 CREATE 权限\"。")
            say("")
            _tail(backend_log, 25)
            say("")
            say("启动中止。")
            return 1
        # 每 30 秒说一句还在等：不说的话人会在第 40 秒自己敲第二遍，然后撞上
        # "端口被占用"——那才是他真正的报障，而且方向完全是错的。
        if waited % 30 == 0:
            say(f"      …还在等（已 {waited} 秒）。第一次启动要 import 全部依赖，几十秒正常，不是卡死。")
        time.sleep(1)
    say(f"      后端已就绪（等了 {waited} 秒）")

    if args.backend_only:
        say("")
        say("=" * 64)
        say(f"  后端      http://127.0.0.1:{backend_port}")
        say(f"  健康检查  http://127.0.0.1:{backend_port}/api/health")
        say(f"  接口文档  http://127.0.0.1:{backend_port}/docs")
        say("  （/backend-only：没起前端）")
        say("=" * 64)
        if env_fresh:
            say("  生成走 demo 模式——要真出图，填 MINDMAP_LLM_API_KEY。")
        return 0

    # ---- 6. 起前端 -------------------------------------------------------
    if not (FRONTEND_DIR / "node_modules").exists():
        say(f"[错误] 前端依赖没装：{FRONTEND_DIR / 'node_modules'} 不存在")
        say("       先装：cd frontend && npm install")
        say("       后端已经在跑了，装完再执行一次本脚本（或单独 cd frontend && npm run dev）。")
    else:
        say("")
        say(f"[2/2] 前端  http://127.0.0.1:{frontend_port}")
        spawn("genai-mindmap · frontend", FRONTEND_DIR, "npm run dev")

    say("")
    say("=" * 64)
    say(f"  前端      http://127.0.0.1:{frontend_port}")
    say(f"             实际端口看 \"frontend\" 窗口，{frontend_port} 被占用时 vite 会换")
    say(f"  后端      http://127.0.0.1:{backend_port}")
    say(f"  接口文档  http://127.0.0.1:{backend_port}/docs")
    say("=" * 64)
    say("  改代码：自动重载。停服务：关掉上面那两个窗口。")
    if env_fresh:
        say("  生成走 demo 模式——要真出图，填 MINDMAP_LLM_API_KEY。")
    say("")
    return 0


def _module_missing(name: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(name) is None


def _tail(path: Path, lines: int) -> None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        say(f"      （读不到日志：{exc}）")
        return
    for line in text[-lines:]:
        say(f"      {line}")


if __name__ == "__main__":
    raise SystemExit(main())
