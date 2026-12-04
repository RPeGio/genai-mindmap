#!/usr/bin/env bash
# 在干净的 Alibaba Cloud Linux 3（2C2G）上把 genai-mindmap 跑起来。
#
#   sudo bash deploy/install.sh --domain mindmap.example.com
#   sudo bash deploy/install.sh --domain mindmap.example.com --with-office
#   sudo bash deploy/install.sh --domain mindmap.example.com --with-certbot
#   sudo bash deploy/install.sh --domain mindmap.example.com --with-local-asr
#
# 做四件事：系统依赖 → 服务账号与目录 → Python 3.12（uv 装的独立解释器）与依赖
# → systemd + nginx 配置。前端 dist 不在这里构建（2C2G 上装 node 再打包太慢），
# 由本机 `npm run build` 后 scp 上来，脚本最后会打印目标路径。
#
# 脚本可重复执行：目录存在就跳过、配置覆盖。覆盖配置之前会把当前
# 代码快照到 /var/lib/genai-mindmap/releases/，回滚时直接从那里解包（见 DEPLOY 第 10 节）。
set -euo pipefail

DOMAIN=""
WITH_OFFICE=0
WITH_CERTBOT=0
# 本地语音转写：装 sherpa-onnx + 下模型 + 往 env 里补 MINDMAP_ASR_LOCAL=0
# （**装好但默认不开**——开关留给运维择时，而不是"装完就生效"）。
WITH_LOCAL_ASR=0
# 部署的版本号。用 `git archive` 打的包没有 .git，`git describe` 拿不到 tag，
# 这时必须显式给：--version v0.4.7。它会写进环境变量，/api/health 原样带出，
# 页面标题旁显示同一个值——"域名上跑的是不是刚部署的那份"一眼可辨。
VERSION=""
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --version) VERSION="${2:-}"; shift 2 ;;
    --with-office) WITH_OFFICE=1; shift ;;
    --with-certbot) WITH_CERTBOT=1; shift ;;
    --with-local-asr) WITH_LOCAL_ASR=1; shift ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

if [[ -z "$DOMAIN" ]]; then
  echo "必须给 --domain，例如：--domain mindmap.example.com" >&2
  exit 2
fi
if [[ $EUID -ne 0 ]]; then
  echo "请用 sudo 运行" >&2
  exit 2
fi

APP_USER=genai
OPT_DIR=/opt/genai-mindmap
DATA_DIR=/var/lib/genai-mindmap
ENV_DIR=/etc/genai-mindmap
BACKUP_DIR=/var/backups/genai-mindmap
RELEASE_DIR="$DATA_DIR/releases"
LOG_DIR=/var/log/genai-mindmap
WEB_ROOT="$OPT_DIR/frontend/dist"
CERT_DIR="/etc/letsencrypt/live/$DOMAIN"

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

say "1/6 系统依赖"
# nginx：静态文件 + 反代；git/tar 用于拉代码；policycoreutils-python-utils 提供
# semanage（SELinux 上下文）。
dnf install -y nginx git tar policycoreutils-python-utils \
  gcc gcc-c++ make openssl-devel libffi-devel

# PostgreSQL **客户端**（psql / pg_dump / pg_isready），备份脚本靠它。
# 只装客户端：服务端是这台机器上另一个独立进程，由你另行安装（`dnf install
# postgresql16-server` 或指向外部实例），本脚本不碰它的数据目录与配置——
# 库从此不在 /var/lib/genai-mindmap 里，别按"单文件库"的旧直觉去那儿找。
# 版本必须 **>= 服务端的 16**：pg_dump 不允许客户端比服务端旧，会直接
# "server version: 16.x; pg_dump version: 13.x" 退出 1，而 cron 里这表现为
# 每天静默零备份。AL3 默认源里的 `postgresql` 是 13，所以优先装 16。
if ! dnf install -y postgresql16; then
  echo "⚠️ 装 postgresql16 失败，回落到默认的 postgresql（AL3 是 13）。" >&2
  echo "   服务端若是 16，pg_dump 会因版本过旧而拒绝工作——请装 PGDG 的 postgresql16 客户端。" >&2
  dnf install -y postgresql
fi

if [[ $WITH_OFFICE -eq 1 ]]; then
  # .doc / .ppt 需要 LibreOffice，约 1.5GB；不带这个参数时不装，
  # 这两个格式上传会返回 422 并提示安装命令。
  dnf install -y libreoffice-writer libreoffice-impress
fi

say "2/6 交换分区（2G 内存上装依赖与解析 PDF 都需要余量）"
if ! swapon --show | grep -q .; then
  fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "已创建 2G 交换分区"
else
  echo "已有交换分区，跳过"
fi

say "3/6 服务账号与目录"
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --create-home --shell /sbin/nologin "$APP_USER"
# 日志目录：systemd 单元的 LogsDirectory 也会建它，但 cron 的备份日志直接写这里，
# 而且首次启动前目录不存在会让单元以 226/NAMESPACE 失败，所以先建。
mkdir -p "$OPT_DIR" "$DATA_DIR" "$ENV_DIR" "$BACKUP_DIR" "$RELEASE_DIR" "$LOG_DIR" "$WEB_ROOT"
chown -R "$APP_USER:$APP_USER" "$DATA_DIR" "$BACKUP_DIR" "$WEB_ROOT"
chown "$APP_USER:$APP_USER" "$LOG_DIR"
chmod 750 "$DATA_DIR" "$BACKUP_DIR" "$LOG_DIR"

# 代码：脚本从仓库根运行，直接把工作目录内容同步过去（排除本地数据与前端依赖）
if [[ "$REPO_DIR" != "$OPT_DIR" ]]; then
  # 覆盖之前留一份当前部署的快照，回滚就靠它（代码只有几 MB，不含 .venv 与 dist）
  if [[ -f "$OPT_DIR/backend/app/main.py" ]]; then
    SNAP="$RELEASE_DIR/$(date +%Y%m%d-%H%M%S).tar.gz"
    tar -C "$OPT_DIR" \
      --exclude='.venv' --exclude='./.venv' \
      --exclude='node_modules' --exclude='*/node_modules' \
      --exclude='./frontend/dist' --exclude='*/dist' \
      --exclude='./backend/data' --exclude='*/backend/data' \
      --exclude='__pycache__' --exclude='*/__pycache__' \
      -czf "$SNAP" .
    # 本脚本由 cd-apply.sh 以 root 调起，tar 出来的快照属主因此是 root:root。
    # 上面那条 chown -R 在任何快照创建**之前**跑，所以它管不到这一份——那要等到
    # **下一次**部署才被顺手改成 $APP_USER。于是最新一份快照总有一段时间是 root
    # 拥有（2026-11-30 实测：5 份里 4 份 genai:genai、最新那份 root:root，
    # ctime 全等于上一轮部署的 chown 时刻）。功能上无害（genai 仍然读得到），
    # 但"最新那份属主不一样"会让回滚的人以为快照出了问题，所以当场就对齐。
    chown "$APP_USER:$APP_USER" "$SNAP"
    ls -1t "$RELEASE_DIR"/*.tar.gz 2>/dev/null | tail -n +6 | xargs -r rm -f
    echo "已备份当前部署：$SNAP（保留最近 5 份）"
  fi

  tar -C "$REPO_DIR" \
    --exclude='./.git' --exclude='*/.git' \
    --exclude='./frontend/node_modules' --exclude='*/node_modules' \
    --exclude='./frontend/dist' --exclude='*/dist' \
    --exclude='./backend/.venv' --exclude='*/.venv' \
    --exclude='./backend/data' --exclude='*/backend/data' \
    --exclude='./backend/__pycache__' --exclude='*/__pycache__' \
    -cf - . | tar -C "$OPT_DIR" -xf -
  chown -R "$APP_USER:$APP_USER" "$OPT_DIR"
fi

# 清掉早期遗留的版本标记文件。它当年由这里 `git describe` 写出来，但 CD 用的是
# `git archive` 打的包（包里没有 .git），于是 git describe 必然失败、这文件从
# CD 上线那天起就再没被刷新过——线上那份一直停在 v0.4.8-deploy-3，与 /api/health
# 报的真实版本互相矛盾，谁先看到谁的答案。版本唯一来源是 env 里的 MINDMAP_VERSION。
# 留这一行是因为删掉文件的动作得能落到机器上：SSH 已按设计关闭，下次部署顺手清掉。
rm -f "$OPT_DIR/DEPLOYED_VERSION"

# 环境变量文件：密钥运行时注入，仓库里不存
if [[ ! -f "$ENV_DIR/env" ]]; then
  cat > "$ENV_DIR/env" <<'ENVFILE'
# 运行时配置，改完 systemctl restart genai-mindmap 生效。权限 0640 root:genai。
# 这个文件是必需的：systemd 单元里没写 `-`，文件不在时服务会直接启动失败，
# 而不是带着空配置跑起来。
MINDMAP_LLM_MODE=model
MINDMAP_LLM_BASE_URL=
MINDMAP_LLM_API_KEY=
MINDMAP_LLM_MODEL=
# PostgreSQL 连接串。库不再是 /var/lib/genai-mindmap 下的一个文件，而是独立进程
# 里的一个库；这一行就是"服务去哪里找它"的唯一开关，备份脚本也读同一行。
# 留成下面这个值 = 本机 unix socket 上的 mindmaps 库（与 app/db/pool.py 的
# DEFAULT_DSN 一致）。要连远端或换库就写完整 URL，例如
#   postgresql://mindmap:<口令>@127.0.0.1:5432/mindmaps
# 注意：换成 TCP + 口令时，这个文件的权限是 0640 root:genai，口令随文件保护。
MINDMAP_PG_DSN=postgresql:///mindmaps?host=/var/run/postgresql
DASHSCOPE_API_KEY=
MINDMAP_AGENT_ENABLED=1
MINDMAP_NLI_ENABLED=0
# 外部检索（维基 / arXiv / OpenAlex / Crossref / 百科）专用的代理。
# 默认 none = 直连：境内机器通常只有 zh.wikipedia.org 直连不通，直连只丢维基这
# 一条，arXiv / OpenAlex / Crossref / 百科 都还能用。写成 127.0.0.1:7897 之类
# 的前提是那台机器上真有人监听——服务器上通常没有，那时五个源会全部失败，而上层
# 只看到"没搜到外部资料"（坏了和本来就没有长得一样）。要连维基就按
# docs/DEPLOY.md 11.5 给它单独起一个 mihomo，再把地址填在这里。
# 注意：**不要**在这里写 HTTP_PROXY / HTTPS_PROXY —— 那两只会被其余九处 httpx
# 客户端读走，把模型调用、ASR、PDF 视觉、embedding、rerank 一起塞进代理。
MINDMAP_EXTERNAL_PROXY=none
# 材料图片的字节仓（节点配图引用的是这里的文件）。**不要留在代码缺省值**：
# 缺省是 `$OPT_DIR/backend/data/media`，而单元里有 ProtectSystem=strict +
# ReadWritePaths=/var/lib/genai-mindmap，rootfs 其余部分只读——图片上传落盘会
# 抛 EROFS（v0.9.0 上线前实测过）。写在 $DATA_DIR 下面才可写，备份脚本也覆盖它。
MINDMAP_MEDIA_DIR=/var/lib/genai-mindmap/media
# docling 首次解析会去 HuggingFace 取版面模型；国内直连常超时，用镜像更快。
# 不需要就删掉这行。
HF_ENDPOINT=https://hf-mirror.com
# 本地语音转写。0 = 走云端（DASHSCOPE_API_KEY 那条路，与以前逐字节一致）；
# 1 = 在本机跑 SenseVoice + Silero VAD，不再调阿里云。
# 默认 0 的理由不是保守：2C2G 上它要占 390 MB 峰值并和 Docling 抢同一把解析锁，
# 开不开取决于这台机器到底跑不跑得动——那是运维看着 /api/health 决定的事。
# `--with-local-asr` 只把依赖和模型装好，**不会**顺手把它打开。
MINDMAP_ASR_LOCAL=0
# 模型根目录（fetch-asr-models.sh 下到这里）。识别器在 sense-voice/ 子目录，
# VAD 在根目录——两者不在同一层，别把它们写成同一个值。
# 留空时用下面这两行的值。
# MINDMAP_ASR_MODEL_DIR=/var/lib/genai-mindmap/asr-models/sense-voice
# MINDMAP_ASR_VAD_MODEL=/var/lib/genai-mindmap/asr-models/silero_vad.onnx
# 子进程空闲多少秒后退出、把 390 MB 还给 Docling。0 = 永不退出（不推荐）。
# MINDMAP_ASR_IDLE_SECONDS=120
# 低于这个可用内存就拒绝转写（子进程里还有一道看门狗兜底）。
# MINDMAP_ASR_MIN_FREE_MB=512
ENVFILE
  echo "已生成 $ENV_DIR/env —— 记得填 MINDMAP_LLM_* 四项"
else
  echo "$ENV_DIR/env 已存在，保留不动"
  # 从 SQLite 版本升级上来的机器：env 里那张旧模板只有 MINDMAP_DB_PATH。
  # 保留不动是对的（里面有人手填的密钥），但**必须把库地址补上**——只删不补的话
  # MINDMAP_PG_DSN 缺省，服务会静默回落到 app/db/pool.py 的 DEFAULT_DSN，
  # "升级后数据不见了"就是这么来的。所以这里就地改：注释掉旧键、补新的。
  if grep -q '^MINDMAP_DB_PATH=' "$ENV_DIR/env"; then
    echo "⚠️ 发现已废除的 MINDMAP_DB_PATH（SQLite 时代的键），改为注释并补 MINDMAP_PG_DSN"
    sed -i 's|^MINDMAP_DB_PATH=.*|# 已废除（SQLite 时代的库文件路径）：库现在是 PostgreSQL，见下面的 MINDMAP_PG_DSN|' "$ENV_DIR/env"
  fi
  if ! grep -q '^MINDMAP_PG_DSN=' "$ENV_DIR/env"; then
    printf '%s\n' \
      '# 由 install.sh 在升级时补上：原有 env 里没有这一行。本机 unix socket 上的 mindmaps 库。' \
      'MINDMAP_PG_DSN=postgresql:///mindmaps?host=/var/run/postgresql' >> "$ENV_DIR/env"
  fi
  # 同上：多模态那一批新增的键，老机器的 env 里没有。缺省值指向 $OPT_DIR 下，
  # 在 ProtectSystem=strict 的单元里只读——不补这一行，图片上传会落盘失败。
  if ! grep -q '^MINDMAP_MEDIA_DIR=' "$ENV_DIR/env"; then
    printf '%s\n' \
      '# 由 install.sh 在升级时补上：材料图片的字节仓，必须在可写目录下（见 docs/DEPLOY.md）。' \
      'MINDMAP_MEDIA_DIR=/var/lib/genai-mindmap/media' >> "$ENV_DIR/env"
  fi
  # 本地转写的开关同理：老机器的 env 里没有这一行，补上并**保持关**。
  # 不补的话代码默认值也是关，行为一样——但那样"这台机器开了没有"就得去翻代码，
  # 而 env 是运维唯一会看的地方。
  if [[ "$WITH_LOCAL_ASR" == "1" ]] && ! grep -q '^MINDMAP_ASR_LOCAL=' "$ENV_DIR/env"; then
    printf '%s\n' \
      '# 由 install.sh 在 --with-local-asr 时补上：本地语音转写，默认关。' \
      'MINDMAP_ASR_LOCAL=0' >> "$ENV_DIR/env"
  fi
fi
chown root:"$APP_USER" "$ENV_DIR/env"
chmod 640 "$ENV_DIR/env"

# 版本号也要落进环境变量：/api/health 原样带出，页面上显示的就是这一次部署的
# 版本。每次都覆盖——只在首次写的话，重新部署后页面还挂着旧版本号，比没有更误导。
# 不给 --version 就是 unknown，**不再去猜**：旧的回退是读早期那个 DEPLOYED_VERSION
# 标记文件，而它在 CD 上线后从未被刷新过，读到的永远是上一个世纪的值——猜错比不猜
# 更糟，因为徽章上会显示一个看起来具体的版本号。
VERSION="${VERSION:-unknown}"
if grep -q '^MINDMAP_VERSION=' "$ENV_DIR/env"; then
  sed -i "s|^MINDMAP_VERSION=.*|MINDMAP_VERSION=$VERSION|" "$ENV_DIR/env"
else
  printf 'MINDMAP_VERSION=%s\n' "$VERSION" >> "$ENV_DIR/env"
fi
echo "版本号：$VERSION（页面标题旁原样显示这个值；带不带 v 前缀都行）"

say "4/6 Python 与依赖（优先系统 3.12/3.11，uv 与清华 conda 镜像作退路）"
# 单独成脚本，方便装到一半失败时只重跑这一步：sudo bash deploy/setup-python.sh
SETUP_ARGS=()
[[ "$WITH_LOCAL_ASR" == "1" ]] && SETUP_ARGS+=(--with-local-asr)
OPT_DIR="$OPT_DIR" APP_USER="$APP_USER" bash "$REPO_DIR/deploy/setup-python.sh" "${SETUP_ARGS[@]}"

if [[ "$WITH_LOCAL_ASR" == "1" ]]; then
  # 模型是数据不是依赖：228 MB，单独脚本、带 md5 校验、可重复跑。
  # 下不下来不该让整个安装失败（本地转写是默认关的增强项，云端 ASR 仍可用），
  # 但必须留下"没下成"的痕迹——否则开机后 /api/health 报 missing_dependency，
  # 人只会以为是依赖装错了。
  if ASR_DATA_DIR="$DATA_DIR" bash "$REPO_DIR/deploy/fetch-asr-models.sh"; then
    echo "本地转写模型就绪"
  else
    printf '\n⚠️ 模型没下成，本地转写用不了（云端 ASR 不受影响）。\n'
    printf '   稍后单独重试：sudo bash deploy/fetch-asr-models.sh\n'
    # 开关已经写成 0 了（上面那段），这里只是把「装完还是坏的」这句话说在前面：
    # 不写这一行，运维开机后看到 /api/health 报 missing_dependency 只会以为是依赖装错。
    printf '   MINDMAP_ASR_LOCAL 保持 0；模型补齐之前请勿改成 1。\n'
  fi
fi

say "5/6 systemd"
install -m 644 "$REPO_DIR/deploy/genai-mindmap.service" /etc/systemd/system/genai-mindmap.service
systemctl daemon-reload
systemctl enable genai-mindmap
# 必须 restart 而不是 enable --now：服务已在跑时 --now 什么也不做，进程里还是上一版代码，
# 于是 /opt 换了、健康检查却仍报旧版本号（v0.4.7 部署时踩过）。
systemctl restart genai-mindmap

# 等它起来并核对版本号；起不来就把 journal 里的关键行打出来，别让人去猜。
health=""
for _ in $(seq 1 20); do
  health="$(curl -fsS --max-time 2 http://127.0.0.1:8000/api/health 2>/dev/null || true)"
  [[ -n "$health" ]] && break
  sleep 1
done
if [[ -z "$health" ]]; then
  printf '服务没有在 20 秒内响应 /api/health，最近日志：\n'
  journalctl -u genai-mindmap -n 20 --no-pager || true
  # 迁移之后"起不来"最常见的原因换了：不再是文件权限，而是连不上 PG。
  # 单独提示一句，省得对着一条 psycopg 的连接异常去翻代码。
  printf '\n提示：若日志里是 psycopg 的连接错误（Connection refused / 认证失败 / 库不存在），\n'
  printf '      说明库那一侧还没准备好，与本脚本无关。按顺序核对：\n'
  printf '        1) 服务端装了并起起来了      systemctl status postgresql-16\n'
  printf '        2) 从这台机器连得上          psql "$(grep -h "^MINDMAP_PG_DSN=" /etc/genai-mindmap/env 2>/dev/null | cut -d= -f2-)" -c "select 1"\n'
  printf '        3) genai 这个系统用户能登录  库角色/口令配了没有（本机 socket 的 peer 认证看用户名）\n'
  die "后端启动失败，先按上面日志修，再重跑本脚本"
fi
printf '健康检查：%s\n' "$health"
if [[ "$health" != *"$VERSION"* ]]; then
  printf '⚠️ 健康检查里的版本号与 --version %s 不一致（多半是 env 里的 MINDMAP_VERSION 没生效）\n' "$VERSION"
fi

say "6/6 nginx"
mkdir -p /etc/nginx/conf.d /var/www/html

# IPv6 关掉时不能写 `listen [::]:80`：nginx 起不来，而 `nginx -t` 只查语法、查不出来。
LISTEN6=""
if [[ -r /proc/sys/net/ipv6/conf/all/disable_ipv6 ]] && [[ "$(cat /proc/sys/net/ipv6/conf/all/disable_ipv6)" == "0" ]]; then
  LISTEN6="listen [::]:80;"
  echo "IPv6 可用，同时监听 v6"
else
  echo "IPv6 不可用（或已关闭），只监听 IPv4"
fi

# 已有证书就同时生成 443 块，并让 80 只做跳转；没有证书就只发 80。
if [[ -f "$CERT_DIR/fullchain.pem" ]]; then
  REDIRECT='return 301 https://$host$request_uri;'
  echo "检测到 $DOMAIN 的证书，配置 HTTPS"
else
  REDIRECT=""
  echo "还没有证书，只配 HTTP（之后加 --with-certbot 或手工 certbot certonly）"
fi

sed -e "s|__DOMAIN__|$DOMAIN|g" \
    -e "s|__WEB_ROOT__|$WEB_ROOT|g" \
    -e "s|__LISTEN6__|$LISTEN6|g" \
    -e "s|__REDIRECT__|$REDIRECT|g" \
  "$REPO_DIR/deploy/nginx.conf" > /etc/nginx/conf.d/genai-mindmap.conf

if [[ -f "$CERT_DIR/fullchain.pem" ]]; then
  sed -e "s|__DOMAIN__|$DOMAIN|g" \
      -e "s|__WEB_ROOT__|$WEB_ROOT|g" \
      -e "s|__CERT_DIR__|$CERT_DIR|g" \
      -e "s|__LISTEN6__|${LISTEN6/80/443}|g" \
    "$REPO_DIR/deploy/nginx-tls.conf" >> /etc/nginx/conf.d/genai-mindmap.conf
fi

# 这里原本会建一个 nginx 的 Basic Auth 口令文件（`demo` + 随机密码）。
# 账号体系上线后那层已经弃用：nginx 配置里不再有 auth_basic，鉴权由应用自己承担
# （`backend/app/auth/gate.py` 拦匿名、`IdentityMiddleware` 发身份与游客 cookie）。
# 留着旧文件不会报错，但它是一份没人消费的口令，而且会让人以为门外还有一道锁。
# nginx 配置刚刚在上一段被重新生成过（已经没有 auth_basic），所以这里删是安全的。
if [[ -f /etc/nginx/.htpasswd-mindmap ]]; then
  rm -f /etc/nginx/.htpasswd-mindmap
  echo "已删除弃用的 /etc/nginx/.htpasswd-mindmap（Basic Auth 由应用层账号体系取代）"
else
  echo "Basic Auth 已弃用，无需口令文件；账号在页面里注册（第一个注册的账号是部署方）"
fi

# SELinux（AL3 默认 enforcing）要放行两件事，缺一条就有一半功能不可用：
#   1) 反代到 127.0.0.1:8000 —— setsebool，否则接口一律 502
#   2) nginx 读 /opt 下的前端静态文件 —— /opt 默认标签是 usr_t，httpd_t 读不到，
#      表现是首页 403 而 nginx 配置、权限看起来全对。chmod a+rX 只是 DAC，管不了它。
# 这里不用 `|| true` 兜：失败就要看得见，静默放过等于埋伏一个线上 403。
if [[ "$(getenforce 2>/dev/null || echo Disabled)" != "Disabled" ]]; then
  setsebool -P httpd_can_network_connect 1
  semanage fcontext -a -t httpd_sys_content_t "${WEB_ROOT}(/.*)?" 2>/dev/null \
    || semanage fcontext -m -t httpd_sys_content_t "${WEB_ROOT}(/.*)?" 2>/dev/null
  restorecon -Rv "$WEB_ROOT"
else
  echo "SELinux 未启用，跳过上下文设置"
fi

nginx -t
systemctl enable --now nginx
# nginx -t 不真实 bind，端口冲突 / IPv6 关闭这类问题只会在启动时暴露
systemctl restart nginx

# 前端 dist 是 scp 上来的，默认权限可能是 600，nginx（用户 nginx）读不到就是 403
chmod -R a+rX "$WEB_ROOT" || true

# 备份：每天 03:20 用 pg_dump -Fc 导一份一致性快照，保留 14 天
# （恢复走 pg_restore，不是"把文件拷回去"——见 deploy/backup.sh 开头的说明）
install -m 755 "$REPO_DIR/deploy/backup.sh" /usr/local/bin/genai-mindmap-backup
echo '20 3 * * * root /usr/local/bin/genai-mindmap-backup >/var/log/genai-mindmap/backup.log 2>&1' \
  > /etc/cron.d/genai-mindmap-backup
chmod 644 /etc/cron.d/genai-mindmap-backup

# CD 的唯一特权入口。runner 用户（ghrunner）只被允许 sudo 这一个文件，
# 而它由 root 拥有、runner 改不了，所以 runner 侧被攻破最多只能"装一个包"。
install -m 755 "$REPO_DIR/deploy/cd-apply.sh" /usr/local/sbin/genai-cd-apply
chown root:root /usr/local/sbin/genai-cd-apply

if [[ $WITH_CERTBOT -eq 1 ]]; then
  say "附带：certbot 签 HTTPS 证书"
  # AL3 的官方源里没有 certbot，走 EPEL。
  # 注意：AL3 自带 epel-aliyuncs-release（已经提供 epel 仓库），再装 epel-release
  # 会报 conflict with epel-release provided by ... 那条长错误——不影响后面装 certbot，
  # 但看起来很吓人，所以两者都没装时才去装。
  if ! rpm -q epel-release >/dev/null 2>&1 && ! rpm -q epel-aliyuncs-release >/dev/null 2>&1; then
    dnf install -y epel-release || true
  fi
  dnf install -y certbot python3-certbot-nginx
  # 用 certonly --webroot：只签发，不动 nginx 配置。
  # 之前用 `certbot --nginx` 会把 443 写进 conf.d 里那个文件，而本脚本每次都按模板
  # 覆盖它，于是"重跑一次安装脚本，HTTPS 就没了"。现在证书与配置分开管理。
  certbot certonly --webroot -w /var/www/html -d "$DOMAIN" \
    --non-interactive --agree-tos --register-unsafely-without-email || {
      echo "证书签发失败。两种原因，按报错内容对号：" >&2
      echo "  · Timeout during connect / Connection refused：80 端口没对公网放行——" >&2
      echo "    Let's Encrypt 的校验节点来自各地，安全组里只放行某个 IP 是不够的，要把 80 放到 0.0.0.0/0（签发完可再收紧）" >&2
      echo "  · NXDOMAIN / DNS problem：域名还没解析到本机" >&2
      echo "修好后重跑：" >&2
      echo "  certbot certonly --webroot -w /var/www/html -d $DOMAIN" >&2
    }
  systemctl enable --now certbot-renew.timer 2>/dev/null || true
  echo "证书就绪后重跑本脚本（不带参数也行），会把 443 块写进 nginx 配置并让 80 跳转"
fi

printf '\n完成。还差三件事：\n'
printf '  1. 填 %s（MINDMAP_LLM_BASE_URL / API_KEY / MODEL），然后 systemctl restart genai-mindmap\n' "$ENV_DIR/env"
printf '  2. 本机 npm run build 后把 frontend/dist 传到 %s，然后 chmod -R a+rX 并 restorecon -R\n' "$WEB_ROOT"
printf '  3. 域名解析到本机后签证书：certbot certonly --webroot -w /var/www/html -d %s，再重跑本脚本\n' "$DOMAIN"
printf '\n自检：curl -s http://127.0.0.1/api/health\n'
printf '日志：journalctl -u genai-mindmap -n 50 --no-pager；systemctl status nginx\n'
