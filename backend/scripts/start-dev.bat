@echo off
chcp 65001 >nul
setlocal

REM ================================================================
REM  genai-mindmap · 一条命令把本地开发环境拉起来
REM
REM  用法：
REM    双击，或在任意目录执行   backend\scripts\start-dev.bat
REM    只起后端（无界面 / 跑证明 / 服务器上）：
REM                             backend\scripts\start-dev.bat /backend-only
REM
REM  它做的事，按顺序：
REM    1. 找 Python（backend\.venv 优先，退回到 PATH 上的 python）
REM    2. 找 PostgreSQL 客户端（PATH 优先，退回到标准安装目录）
REM    3. 确定连接串：环境变量 MINDMAP_PG_DSN > backend\.env > 内置本地约定
REM    4. 库里没有 mindmaps 就建一个（幂等）
REM    5. 跑 init_schema（幂等，20 张表 + 索引建到终态）
REM    6. 没有 backend\.env 就从 .env.example 拷一份
REM    7. 起后端，等 /api/health 真的返回 200
REM    8. 起前端（/backend-only 时跳过）
REM
REM  ★ 判据：**一个密钥都不设也能起。** 生成会走 demo 模式（占位图），
REM    要真出图才需要 MINDMAP_LLM_API_KEY。这条判据是用例之外的人在验的：
REM    "双击能不能起"曾经是唯一一条没进仓库的路——旧的那份 run-backend.bat
REM    带着真实 key，被 .gitignore 挡在仓库外面。
REM
REM  为什么 4 和 5 要写进脚本，而不是留在文档里：
REM    迁到 PostgreSQL 之后，"起服务"这件事从"双击"变成了"装 PG、建库、
REM    跑 init_schema、再起"。这四步里前三步全是幂等的，幂等的活就该由脚本
REM    做——人做幂等的事，迟早会做成非幂等（改错库、跑两遍、忘了跑）。
REM
REM  为什么两个服务各占一个窗口：
REM    放同一个窗口后台跑的话，Ctrl+C 只停得了一个；另一个（uvicorn --reload
REM    的 worker、vite 的 esbuild）会留下孤儿进程继续占端口，下次启动就是
REM    "端口被占用"。
REM
REM  停止：关掉那两个窗口。
REM ================================================================

REM ---- 可调参数 --------------------------------------------------
REM 后端端口必须与 frontend/vite.config.ts 里 proxy 的目标一致。
REM MINDMAP_DEV_PORT 只换后端：前端 proxy 固定指着 8000，所以换端口只对
REM /backend-only 有意义（8000 被别的实例占着时，用它跑第二个后端）。
set "BACKEND_PORT=8000"
if defined MINDMAP_DEV_PORT set "BACKEND_PORT=%MINDMAP_DEV_PORT%"
REM 前端端口只是 vite 的默认值。被占用时 vite 会自己换一个，末尾会提示看窗口。
set "FRONTEND_PORT=5173"
REM 等后端就绪的秒数。首次启动要 import 全部模块并建表，冷启动约 5-20 秒。
set "HEALTH_WAIT_SECONDS=90"

REM ---- 本地开发约定（唯一一处把口令写进仓库的地方）----------------
REM 口令 postgres/postgres 是 PostgreSQL 官方安装包与官方镜像的默认口令，
REM 也是本仓 run-backend.bat 与 ci.yml 测试库用的那一组。它不是密钥：它只在
REM 127.0.0.1 上有效，而且是"没改过默认值"的另一种写法。
REM 它出现在这里是被**显式登记**过的——backend/scripts/no_secrets_baseline.json
REM 里那条 dsn_password 条目就是它。这道闸不禁止默认口令，它禁止的是**没人
REM 说明过**的默认口令。
set "DB_NAME=mindmaps"
REM 想同时跑两个检出（或者只是不想动 mindmaps 那个库）时，用 MINDMAP_DEV_DB
REM 换个库名 —— 内置那条路会自动建它，也不会碰 mindmaps。
if defined MINDMAP_DEV_DB set "DB_NAME=%MINDMAP_DEV_DB%"
set "PG_HOST=127.0.0.1"
set "PG_PORT=5432"
set "PG_USER=postgres"
set "PG_PASSWORD=postgres"
set "DEV_DSN=postgresql://%PG_USER%:%PG_PASSWORD%@%PG_HOST%:%PG_PORT%/%DB_NAME%"
set "ADMIN_DSN=postgresql://%PG_USER%:%PG_PASSWORD%@%PG_HOST%:%PG_PORT%/postgres"
set "DSN_SHOW=postgresql://%PG_USER%:***@%PG_HOST%:%PG_PORT%/%DB_NAME%"

REM ---- 定位目录（%~dp0 结尾带反斜杠，用 for 规范化成绝对路径）-----
for %%I in ("%~dp0..") do set "BACKEND_DIR=%%~fI"
for %%I in ("%BACKEND_DIR%\..") do set "ROOT_DIR=%%~fI"
set "FRONTEND_DIR=%ROOT_DIR%\frontend"
set "VENV_PY=%BACKEND_DIR%\.venv\Scripts\python.exe"
set "ENV_FILE=%BACKEND_DIR%\.env"
set "ENV_SAMPLE=%BACKEND_DIR%\.env.example"

REM ---- 参数 ------------------------------------------------------
set "BACKEND_ONLY=0"
if /I "%~1"=="/backend-only" set "BACKEND_ONLY=1"

REM ---- 1. 找 Python ----------------------------------------------
set "PY="
if exist "%VENV_PY%" set "PY=%VENV_PY%"
if not defined PY (
    for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
)
if not defined PY (
    echo [错误] 找不到 Python。装一个 3.12，或在 backend 下建虚拟环境：
    echo        cd backend ^&^& python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    goto :fail
)
"%PY%" -c "import fastapi, uvicorn, psycopg, psycopg_pool" >nul 2>&1
if errorlevel 1 (
    echo [错误] %PY% 里缺依赖。装一下：
    echo        "%PY%" -m pip install -r "%BACKEND_DIR%\requirements.txt"
    goto :fail
)
echo Python      %PY%

REM ---- 2. 找 psql ------------------------------------------------
REM 不用 where 一个就够：Windows 安装包默认不把 bin 加进 PATH，而这台机器
REM 就是这种情况——PG 服务在跑，psql 却不在 PATH 上。
set "PSQL="
for /f "delims=" %%P in ('where psql.exe 2^>nul') do if not defined PSQL set "PSQL=%%P"
if not defined PSQL (
    for /d %%D in ("%ProgramFiles%\PostgreSQL\*") do (
        if exist "%%~D\bin\psql.exe" set "PSQL=%%~D\bin\psql.exe"
    )
)
if not defined PSQL (
    echo [错误] 找不到 PostgreSQL 客户端 psql.exe。
    echo        装法（任选一种，任一种都会带上 psql）：
    echo          Windows  https://www.postgresql.org/download/windows/  装完记住口令
    echo          Docker   docker run -d --name mindmap-pg -p 5432:5432 ^
        -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=mindmaps postgres:16
    echo        装完重跑本脚本即可；DSN 口令不是 postgres 的话，先设 MINDMAP_PG_DSN。
    goto :fail
)
echo PostgreSQL  %PSQL%

REM ---- 6（先做）. 没有 .env 就从 .env.example 拷一份 ----------------
REM 放在确定 DSN 之前：DSN 的三个来源里，.env 排在环境变量之后。
REM 拷一份而不是"报错让你自己拷"：照抄 .env.example 就是 demo 模式，能起、能出图
REM （占位图），只是不调模型。**这是"没有密钥也能起"的那条路**。
set "ENV_FRESH=0"
if not exist "%ENV_FILE%" (
    if exist "%ENV_SAMPLE%" (
        copy /y "%ENV_SAMPLE%" "%ENV_FILE%" >nul
        set "ENV_FRESH=1"
        echo [提示] 已从 .env.example 生成 %ENV_FILE%
        echo        它现在指着 demo 模式，能起、能出占位图。
        echo        要真生成：在该文件里设 MINDMAP_LLM_MODE=model 并填 MINDMAP_LLM_API_KEY
        echo        也可以直接在页面上的设置面板里填，不用改文件。
    ) else (
        echo [提示] 既没有 .env 也没有 .env.example——将只用系统环境变量与代码缺省值。
    )
)

REM ---- 加载 backend\.env -----------------------------------------
REM 逐行 KEY=VALUE。规则只覆盖 .env.example 里实际出现的那一小部分：
REM   - 行首 # 是注释，空行跳过
REM   - 只按**第一个** = 切分，值里可以再有 =（比如带参数的 URL）
REM   - 值为空时**不设置**。这一条是有意的：.env.example 里满是 KEY= 这种空
REM     占位行，照抄成 .env 之后如果把空值也 set 进去，就会顶掉代码里的缺省
REM     值（MINDMAP_AGENT_ENABLED 会变成非数字、MINDMAP_PG_DSN 会变成空串）
REM     ——空串尤其坑：app/db/pool.py 是 getenv(...) or DEFAULT_DSN，空串会被
REM     当成"配了但配错了"，而不是"没配"。
REM 不支持：行尾注释、多行值、${VAR} 插值。.env.example 里都不出现。
REM
REM 加载前先记住"环境里本来有没有 DSN"：加载之后就分不清它来自哪儿了，
REM 而人需要知道脚本读了谁——DSN 错了的第一现象是"连不上库"。
set "DSN_PRESET="
if defined MINDMAP_PG_DSN set "DSN_PRESET=1"
if exist "%ENV_FILE%" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%ENV_FILE%") do (
        if not "%%~A"=="" if not "%%~B"=="" set "%%~A=%%~B"
    )
)

REM ---- 3. 确定连接串 ---------------------------------------------
REM 三个来源，优先级从高到低。
set "DSN="
set "DSN_SOURCE="
if defined MINDMAP_PG_DSN (
    set "DSN=%MINDMAP_PG_DSN%"
    if defined DSN_PRESET (
        set "DSN_SOURCE=环境变量 MINDMAP_PG_DSN"
    ) else (
        set "DSN_SOURCE=backend\.env"
    )
) else (
    set "DSN=%DEV_DSN%"
    set "DSN_SOURCE=内置本地约定"
)

REM ---- 4/5. 建库 + init_schema（都幂等）---------------------------
REM 只有"内置本地约定"这一条路会自动建库：那条路里 db 名、host、口令都是本脚本
REM 自己定的，它知道该建什么。人给了自己的 DSN 时不去猜库名，只验它通不通。
echo.
echo 连接串      %DSN_SHOW%    （来自 %DSN_SOURCE%）
set "MINDMAP_PG_DSN=%DSN%"

if "%DSN_SOURCE%"=="内置本地约定" (
    "%PSQL%" -tAc "select 'exists' from pg_database where datname='%DB_NAME%'" "%ADMIN_DSN%" <nul >"%TEMP%\mm_dbprobe.txt" 2>&1
    if errorlevel 1 (
        echo [错误] 连不上 PostgreSQL %PG_HOST%:%PG_PORT%。
        echo        三种常见原因，按顺序查：
        echo          1. 服务没起  Windows 服务里启动 postgresql-x64-16；
        echo                     或 docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres postgres:16
        echo          2. 口令不是 postgres  先设 MINDMAP_PG_DSN 再跑本脚本。
        echo          3. 端口不是 5432     同上。
        echo        psql 的原始报错留在 %TEMP%\mm_dbprobe.txt
        goto :fail
    )
    findstr /C:"exists" "%TEMP%\mm_dbprobe.txt" >nul 2>&1
    if errorlevel 1 (
        echo 建库        %DB_NAME%（不存在，正在创建）
        "%PSQL%" -q -c "create database \"%DB_NAME%\"" "%ADMIN_DSN%" <nul
        if errorlevel 1 (
            echo [错误] 建库失败——通常是当前角色没有 CREATEDB 权限。
            echo        用超级用户手工建一次：createdb -U postgres %DB_NAME%
            goto :fail
        )
    ) else (
        echo 建库        %DB_NAME%（已存在，跳过）
    )
) else (
    "%PSQL%" -tAc "select 1" "%DSN%" <nul >"%TEMP%\mm_dbprobe.txt" 2>&1
    if errorlevel 1 (
        echo [错误] 连不上 %DSN_SHOW%
        echo        这条 DSN 是你自己给的，本脚本不替你建库。先确认库存在、口令对；
        echo        或者删掉 MINDMAP_PG_DSN / backend\.env 里那行，改用内置本地约定
        echo        （那一条会自动建库）。
        echo        psql 的原始报错留在 %TEMP%\mm_dbprobe.txt
        goto :fail
    )
    echo 建库        跳过（DSN 是你给的，库应当已存在）
)

echo 建表        init_schema（幂等）
pushd "%BACKEND_DIR%"
"%PY%" -c "from app.db.schema import init_schema; init_schema()"
set "SCHEMA_RC=%errorlevel%"
popd
if not "%SCHEMA_RC%"=="0" (
    echo [错误] init_schema 失败，退出码 %SCHEMA_RC%。库连得上但建表不行，
    echo        通常是权限问题：这个角色没有 CREATE 权限。
    goto :fail
)

REM ---- 端口检查：已经在跑了就别再开一份 ----------------------------
call :port_busy %BACKEND_PORT%
if not errorlevel 1 (
    echo [错误] 端口 %BACKEND_PORT% 已被占用，多半是上一次的后端还在跑。
    echo        关掉那个窗口，或者查：netstat -ano ^| findstr :%BACKEND_PORT%
    goto :fail
)

REM ---- 起后端的提示：缺密钥不是错误，只是不能真生成 -----------------
if not "%MINDMAP_LLM_MODE%"=="demo" if "%MINDMAP_LLM_API_KEY%"=="" (
    echo [提示] MINDMAP_LLM_MODE 不是 demo，但没读到密钥。
    echo        生成会在第一次调模型时报"没配置模型密钥"——那是可读的报错，不是崩。
    echo        去 backend\.env 填 MINDMAP_LLM_API_KEY，或用页面上的设置面板。
)

REM ---- 7. 起后端 ------------------------------------------------
echo.
echo [1/2] 后端  http://127.0.0.1:%BACKEND_PORT%
start "genai-mindmap · backend" /D "%BACKEND_DIR%" cmd /k ""%PY%" -m uvicorn app.main:app --reload --host 127.0.0.1 --port %BACKEND_PORT%"

REM ---- 等后端健康 -----------------------------------------------
REM 用 curl 而不是 netstat：端口 LISTENING 只说明进程起来了，不代表能处理请求
REM （建表、加载模型都可能还在第一步）。/api/health 是公开路径，不需要登录态。
where curl.exe >nul 2>&1
if errorlevel 1 (
    echo [提示] 没有 curl.exe，跳过就绪检测，直接起前端。
    goto :backend_done
)
echo       等待后端就绪（最多 %HEALTH_WAIT_SECONDS% 秒）……
set /a WAITED=0
:wait_health
set /a WAITED+=1
curl.exe -s -f --max-time 2 -o nul "http://127.0.0.1:%BACKEND_PORT%/api/health" >nul 2>&1
if not errorlevel 1 goto :backend_ready
if %WAITED% geq %HEALTH_WAIT_SECONDS% goto :backend_timeout
timeout /t 1 /nobreak >nul 2>&1
if errorlevel 1 ping -n 2 127.0.0.1 >nul 2>&1
goto :wait_health

:backend_ready
echo       后端已就绪（等了 %WAITED% 秒）
goto :backend_done

:backend_timeout
echo       [警告] 等了 %HEALTH_WAIT_SECONDS% 秒后端还没响应。
echo              去看 "backend" 那个窗口的报错。

:backend_done

if "%BACKEND_ONLY%"=="1" (
    echo.
    echo ================================================================
    echo   后端      http://127.0.0.1:%BACKEND_PORT%
    echo   健康检查  http://127.0.0.1:%BACKEND_PORT%/api/health
    echo   接口文档  http://127.0.0.1:%BACKEND_PORT%/docs
    echo   （/backend-only：没起前端）
    echo ================================================================
    if "%ENV_FRESH%"=="1" echo   生成走 demo 模式——要真出图，填 MINDMAP_LLM_API_KEY。
    goto :ok
)

REM ---- 8. 起前端 ------------------------------------------------
if not exist "%FRONTEND_DIR%\node_modules" (
    echo [错误] 前端依赖没装：%FRONTEND_DIR%\node_modules 不存在
    echo        先装：cd frontend ^&^& npm install
    echo        后端已经在跑了，装完再执行一次本脚本（或单独 cd frontend ^&^& npm run dev）。
    goto :frontend_skipped
)
echo.
echo [2/2] 前端  http://127.0.0.1:%FRONTEND_PORT%
start "genai-mindmap · frontend" /D "%FRONTEND_DIR%" cmd /k "npm run dev"

:frontend_skipped
echo.
echo ================================================================
echo   前端      http://127.0.0.1:%FRONTEND_PORT%
echo             实际端口看 "frontend" 窗口，%FRONTEND_PORT% 被占用时 vite 会换
echo   后端      http://127.0.0.1:%BACKEND_PORT%
echo   接口文档  http://127.0.0.1:%BACKEND_PORT%/docs
echo ================================================================
echo   改代码：自动重载。停服务：关掉上面那两个窗口。
if "%ENV_FRESH%"=="1" echo   生成走 demo 模式——要真出图，填 MINDMAP_LLM_API_KEY。
echo.
goto :ok

REM ================================================================
REM  子程序
REM ================================================================
:port_busy
REM 返回 errorlevel 0 表示该端口正在 LISTENING。冒号与尾随空格一起匹配，
REM 否则 :8000 会命中 :80000。
netstat -ano -p TCP | findstr /R /C:":%~1 .*LISTENING" >nul 2>&1
exit /b %errorlevel%

:ok
endlocal
exit /b 0

:fail
echo.
echo 启动中止。
endlocal
exit /b 1
