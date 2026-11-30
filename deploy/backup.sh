#!/usr/bin/env bash
# 在线备份 PostgreSQL 数据库。由 /etc/cron.d/genai-mindmap-backup 每天调用，
# 也可以手动跑：sudo /usr/local/bin/genai-mindmap-backup
#
# 用 pg_dump 而不是直接复制数据目录：服务在跑的时候 cp PG 的 data 目录，拿到的
# 是一份**撕裂的集群**（各后台进程分别写了一部分页、WAL 与数据文件对不上），
# 要恢复时才发现起不来。pg_dump 在服务端开一个一致性快照，导出的是一份"某一时刻"
# 的库。`-Fc`（custom 格式）自带压缩，并且能用 `pg_restore -t 表名` 只捞一张表出来
# ——所以既不要再 gzip，也别换成纯 SQL 文本（体积大、且不能挑表恢复）。
#
# 恢复：pg_restore -d <空库> mindmaps-<时间戳>.dump（步骤见 docs/DEPLOY.md）
#
# ---------------------------------------------------------------------------
# 2026-11-30：PG 迁移之后这个脚本**连续三天一次都没备份成功**，日志只有一行
# "连不上 MINDMAP_PG_DSN 指向的 PostgreSQL，备份未执行"。两个独立原因叠在一起，
# 任何一个单独存在都足以让它零备份：
#
#   1. `pg_isready: command not found`。PGDG 的客户端装在 /usr/pgsql-16/bin，而
#      cron 的 PATH 只有 /sbin:/bin:/usr/sbin:/usr/bin。`pg_dump` 恰好还在
#      /usr/bin 下留了一个 alternatives 链接，`pg_isready` 没有——所以"手敲
#      pg_dump 能跑"这件事一直掩盖着它。→ 现在按绝对路径解析两个可执行文件。
#
#   2. 身份不对。cron 以 root 跑，而 DSN 里没写 user 时 peer 认证拿**运行者的
#      系统用户名**映射角色；PG 里没有 `root` 这个 role，pg_dump 直接
#      `FATAL: role "root" does not exist`。→ 现在会降权到服务自己的用户再导。
#
# 顺带修掉的第三个问题：`pg_isready` 不是"能不能导"的判据。它不认证、也不看库
# 存不存在——实测 root 身份下它照样 exit 0，不存在的库也 exit 0。于是它唯一能
# 回答的是"端口有人听"，却被当成"备份前置条件"，真正的失败（认证、库不存在、
# 客户端版本过旧）都被它挡在身后。→ 现在不做预检，直接导；失败时按 pg_dump 的
# stderr 分成几类说清，并把半截文件删掉。
# ---------------------------------------------------------------------------
set -euo pipefail

# 从哪个目录跑都会写 "$DEST"，但 find 相对路径的 cwd 不该依赖调用者。
# 降权时要 re-exec 自己，所以先把绝对路径存下来，再 cd。
SELF="$(readlink -f "$0" 2>/dev/null || printf '%s' "$0")"
cd /

# cron 不继承 systemd 的 EnvironmentFile。不自己读一遍的话，运维把 MINDMAP_PG_DSN
# 改到别处（比如另起一台 PG）之后，这里仍然用下面的默认值——而下面"连不上"的分支
# 在没配过路径时只留一行提示就退出，结果是每天"成功"地零备份，直到要恢复才发现。
# `set -a` 让 source 进来的变量能传给 pg_dump 子进程。
if [[ -r /etc/genai-mindmap/env ]]; then
  set -a
  # shellcheck disable=SC1091
  . /etc/genai-mindmap/env
  set +a
fi

DSN="${MINDMAP_PG_DSN:-postgresql:///mindmaps?host=/var/run/postgresql}"
DEST="${MINDMAP_BACKUP_DIR:-/var/backups/genai-mindmap}"
KEEP_DAYS="${MINDMAP_BACKUP_KEEP_DAYS:-14}"
APP_USER="${MINDMAP_APP_USER:-genai}"

# --- 1. 按绝对路径找客户端 ---------------------------------------------------
# 不写死 /usr/pgsql-16/bin：服务端版本会变，而"找不到就静默用 PATH 里的 13"
# 正是上面第 2 条注释说的那种隐藏失败（pg_dump 13 连 16 会被拒绝）。
PG_BIN="${MINDMAP_PG_BIN:-}"
if [[ -z "$PG_BIN" ]]; then
  for candidate in /usr/pgsql-16/bin /usr/pgsql-17/bin /usr/pgsql-15/bin /usr/bin; do
    if [[ -x "$candidate/pg_dump" && -x "$candidate/pg_isready" ]]; then
      PG_BIN="$candidate"
      break
    fi
  done
fi
PG_DUMP="${PG_BIN:+$PG_BIN/}pg_dump"
PG_RESTORE="${PG_BIN:+$PG_BIN/}pg_restore"

if [[ ! -x "$PG_DUMP" ]]; then
  echo "$(date '+%F %T') 找不到 pg_dump（试过 ${PG_BIN:-PATH}），备份未执行。" >&2
  echo "  装法：dnf install postgresql16；或设 MINDMAP_PG_BIN 指向客户端目录。" >&2
  exit 2
fi

# --- 2. 降权到服务用户 ------------------------------------------------------
# peer / scram 认证下 root 通常没有对应 role（本机实测 `role "root" does not exist`）。
# DSN 里显式写了 user（含口令）时说明走的是独立凭据，不需要降权；否则以 root 跑
# 一定失败，这里直接换成服务的系统用户——**不是**"重试一次"，是唯一能成的那条路。
if [[ "$EUID" -eq 0 && "$DSN" != *"@"* ]]; then
  if ! id "$APP_USER" >/dev/null 2>&1; then
    echo "$(date '+%F %T') DSN 里没有 user，而系统用户 $APP_USER 不存在——无法以 peer 身份连库。" >&2
    echo "  要么把连接串写成 postgresql://<user>:<口令>@host/db，要么设 MINDMAP_APP_USER。" >&2
    exit 2
  fi
  if command -v runuser >/dev/null 2>&1; then
    exec runuser -u "$APP_USER" -- "$SELF" "$@"
  elif command -v sudo >/dev/null 2>&1; then
    exec sudo -n -u "$APP_USER" -- "$SELF" "$@"
  fi
  echo "$(date '+%F %T') 既没有 runuser 也没有 sudo，无法降权到 $APP_USER。" >&2
  exit 2
fi

mkdir -p "$DEST"
STAMP="$(date '+%Y%m%d-%H%M%S')"
OUT="$DEST/mindmaps-$STAMP.dump"

# --- 3. 直接导，按 stderr 分类 ----------------------------------------------
# 失败时把半截文件删掉：`-f` 留下的截断 dump 比没有更糟——被保留策略当成一份
# "正常备份"留十几天，等真要恢复时才发现它是废的。
if ! err="$("$PG_DUMP" --dbname="$DSN" -Fc -f "$OUT" 2>&1)"; then
  rm -f "$OUT"
  echo "$(date '+%F %T') pg_dump 失败，未留下备份文件。原始报错：$err" >&2
  case "$err" in
    *"need to be owner"*|*"permission denied"*)
      echo "  → 这个 role 对库没有读权限。检查 MINDMAP_PG_DSN 里的 user 与库的属主。" >&2 ;;
    *"role"*"does not exist"*|*"authentication failed"*|*"no password supplied"*)
      echo "  → 认证失败。DSN 里没写 user 时，身份就是运行脚本的系统用户（现在应是 $APP_USER）。" >&2 ;;
    *"database"*"does not exist"*)
      echo "  → 库不存在。先 createdb，或修正 MINDMAP_PG_DSN 里的库名。" >&2 ;;
    *"server version"*|*"aborting because of server version mismatch"*)
      echo "  → 客户端比服务端旧。装与 PG 服务端同版本的客户端（本机 16）。" >&2 ;;
    *"Connection refused"*|*"No such file or directory"*|*"could not connect"*)
      echo "  → 连不上服务端。systemctl status postgresql-16；确认 host= 指向的 socket 目录。" >&2 ;;
  esac
  exit 1
fi

# 保留最近 N 天；按修改时间删，避免依赖文件名里的时间戳格式
find "$DEST" -name 'mindmaps-*.dump' -type f -mtime "+$KEEP_DAYS" -delete

# 不打印 DSN：它可能带口令，而这里的输出归 cron 写进 /var/log/genai-mindmap/backup.log。
echo "$(date '+%F %T') 已备份 PostgreSQL -> ${OUT}（$(du -h "$OUT" | cut -f1)，保留 ${KEEP_DAYS} 天）"

# SQLite 时代的 .db.gz 不会被上面的保留策略碰到，也不会被 pg_restore 读出来。
# 不主动删（那是旧库的唯一副本），但让日志说出来——否则它们会一直躺在那儿冒充备份。
if legacy="$(find "$DEST" -maxdepth 1 -name 'mindmaps-*.db.gz' -type f 2>/dev/null | head -1)" && [[ -n "$legacy" ]]; then
  echo "  注意：$DEST 下还有 $(find "$DEST" -maxdepth 1 -name 'mindmaps-*.db.gz' -type f | wc -l) 份 SQLite 时代的 .db.gz，它们不是 PostgreSQL 备份。"
fi
