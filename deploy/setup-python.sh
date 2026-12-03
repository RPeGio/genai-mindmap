#!/usr/bin/env bash
# 准备 Python 运行时与后端依赖。
#
# 为什么不是"一条 uv 命令搞定"：国内 ECS 上 astral.sh 与 GitHub 经常连不上
# （实测 curl: (35) OpenSSL SSL_connect），而系统自带的 python3 又太旧（3.6/3.8）。
# 所以按四级退路依次尝试，谁先成谁算：
#   1. 系统里已有 python3.12 / 3.11 / 3.10
#   2. dnf 装 python3.12 或 python3.11（Alinux 3 的 appstream 里有）
#   3. uv（只在能连上 astral.sh 时用得上）
#   4. 清华镜像的 Miniconda（兜底，最慢但基本一定成）
set -euo pipefail

OPT_DIR="${OPT_DIR:-/opt/genai-mindmap}"
APP_USER="${APP_USER:-genai}"
VENV="$OPT_DIR/.venv"
CONDA_MIRROR="${CONDA_MIRROR:-https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda}"

# 本地语音转写的额外依赖。**单独装、不进 requirements.txt**：这两个包只服务
# 一个默认关闭的开关，而 2C2G 机器上多装 40 MB 的 onnxruntime 不该是所有人的
# 默认账单。没装时 `local_enabled()` 仍是真、只是 `/api/health` 会报
# `missing_dependency`——那正是这个字段存在的理由。
WITH_LOCAL_ASR="${WITH_LOCAL_ASR:-0}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-local-asr) WITH_LOCAL_ASR=1; shift ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

log() { printf '\n==> %s\n' "$*"; }
die() { printf '\n[失败] %s\n' "$*" >&2; exit 1; }

# docling 2.x 要求 >= 3.9，这里卡 3.10 更稳（类型语法、asyncio 行为都对齐 CI 的 3.12）
version_ok() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 10) else 1)' 2>/dev/null
}

find_python() {
  local cand
  for cand in python3.12 python3.11 python3.10; do
    if command -v "$cand" >/dev/null 2>&1 && version_ok "$cand"; then
      echo "$cand"
      return 0
    fi
  done
  return 1
}

PYTHON="$(find_python || true)"

if [[ -z "$PYTHON" ]]; then
  log "系统里没有 3.10+，尝试用 dnf 装 python3.12 / python3.11"
  dnf install -y python3.12 python3.12-pip python3.12-devel >/dev/null 2>&1 || true
  PYTHON="$(find_python || true)"
fi

if [[ -z "$PYTHON" ]]; then
  dnf install -y python3.11 python3.11-pip python3.11-devel >/dev/null 2>&1 || true
  PYTHON="$(find_python || true)"
fi

if [[ -z "$PYTHON" ]]; then
  log "dnf 没有可用的新版 Python，改试 uv"
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf --max-time 60 https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh || true
  fi
  if command -v uv >/dev/null 2>&1 || [[ -x /usr/local/bin/uv ]]; then
    UV_BIN="$(command -v uv || echo /usr/local/bin/uv)"
    # python-build-standalone 走 GitHub，直连不通时用镜像前缀
    sudo -u "$APP_USER" env HOME="$OPT_DIR" \
      UV_PYTHON_INSTALL_MIRROR="${UV_PYTHON_INSTALL_MIRROR:-https://ghfast.top/https://github.com/astral-sh/python-build-standalone/releases/download}" \
      "$UV_BIN" python install 3.12 || true
    if sudo -u "$APP_USER" env HOME="$OPT_DIR" "$UV_BIN" venv --python 3.12 "$VENV" 2>/dev/null; then
      log "uv 装好了 Python 与虚拟环境"
    fi
  fi
fi

if [[ ! -x "$VENV/bin/python" && -z "$PYTHON" ]]; then
  log "改用清华镜像的 Miniconda（最后一条退路，下载约 100MB）"
  curl -fL --max-time 600 -o /tmp/miniconda.sh "$CONDA_MIRROR/Miniconda3-latest-Linux-x86_64.sh" \
    || die "Miniconda 下载失败，请检查网络或手动准备 Python 3.10+"
  bash /tmp/miniconda.sh -b -p /opt/miniconda3 >/dev/null
  /opt/miniconda3/bin/conda create -y -p "$VENV" python=3.12 pip >/dev/null
  rm -f /tmp/miniconda.sh
  log "Miniconda 已建好 $VENV"
fi

if [[ ! -x "$VENV/bin/python" ]]; then
  [[ -n "$PYTHON" ]] || die "没找到可用的 Python 3.10+"
  log "用 $PYTHON 建虚拟环境：$VENV"
  rm -rf "$VENV"
  sudo -u "$APP_USER" "$PYTHON" -m venv "$VENV" \
    || die "$PYTHON 缺少 venv 模块，先 dnf install -y $PYTHON-devel python3-pip"
fi

# 依次尝试的 PyPI 源：公网阿里云镜像 → ECS 内网镜像 → 官方源。
# 内网那个（mirrors.cloud.aliyuncs.com）只在 ECS 里解析得到，走内网、不占公网带宽，
# 公网出不去但 dnf 能装包时，就是它在起作用。
PIP_INDEXES="${PIP_INDEXES:-https://mirrors.aliyun.com/pypi/simple http://mirrors.cloud.aliyuncs.com/pypi/simple https://pypi.org/simple}"

pip_install() { # $@ = pip install 的其余参数
  local idx host
  for idx in $PIP_INDEXES; do
    host="$(printf '%s' "$idx" | awk -F/ '{print $3}')"
    log "尝试 PyPI 源：$idx"
    if [[ "$idx" == http://* ]]; then
      sudo -u "$APP_USER" "$VENV/bin/python" -m pip install \
        --timeout 20 --retries 1 --trusted-host "$host" -i "$idx" "$@" && return 0
    else
      sudo -u "$APP_USER" "$VENV/bin/python" -m pip install \
        --timeout 20 --retries 1 -i "$idx" "$@" && return 0
    fi
    log "这个源不通，换下一个"
  done
  return 1
}

log "安装后端依赖"
pip_install --upgrade pip >/dev/null 2>&1 || log "pip 自升级失败，继续用自带版本"
pip_install -r "$OPT_DIR/backend/requirements.txt" || die "所有 PyPI 源都连不上，见 docs/DEPLOY.md 第 11 节"

# 本地语音转写（可选）。`soundfile` 只有 PoC/探针脚本要，服务侧只收 WAV、自己解头，
# 所以线上只要 `sherpa-onnx`（它带 onnxruntime）；`soundfile` 留着是因为部署后可能
# 要用 `scripts/asr_local_poc.py --check` 排障，而那个脚本 import 它。
if [[ "$WITH_LOCAL_ASR" == "1" ]]; then
  log "安装本地语音转写依赖（sherpa-onnx）"
  pip_install sherpa-onnx || die "sherpa-onnx 装不上（见 docs/DEPLOY.md 第 11 节换源）"
  # 装完必须验一次并让它响亮：装是装上了、但 wheel 与这台机器的 glibc/架构不匹配
  # 时，`import sherpa_onnx` 才会炸，而那一刻是用户第一次上传语音的时候。
  # GPU 版的 onnxruntime 也会在这里暴露成别的错误。
  #
  # **`die` 与模型的 warn 口径 deliberately 不同**：sherpa-onnx 装坏了，这个 venv 里
  # 别的东西（psycopg、fastapi）也可能已经跟着坏了，继续装下去只是把问题推到运行时；
  # 而模型是**数据**，可以稍后单独补，不该让一台机器因为 228 MB 下不下来而装不上。
  if "$VENV/bin/python" -c 'import sherpa_onnx' 2>/dev/null; then
    log "sherpa-onnx 可导入"
  else
    die "sherpa-onnx 装了但 import 失败——多半是这台机器的 glibc 太旧或架构不匹配。
     直接跑一次看完整报错：$VENV/bin/python -c 'import sherpa_onnx'"
  fi
  # 模型是数据，放在 deploy/fetch-asr-models.sh 里单独下（228 MB，带 md5 校验）。
  # 检查的是**识别器**那一侧（`sense-voice/model.int8.onnx`）：只验 VAD 会漏掉大头，
  # 而 missing_dependency 正是这两件任一缺失时才会报。
  #
  # `ASR_DATA_DIR` 与 fetch 脚本共用同一个变量：写死 `/var/lib/genai-mindmap` 的话，
  # 换过数据目录的机器会在这里报"还没有模型"，而模型其实在——诊断信息把人带偏一
  # 个目录，比不给信息更贵。
  ASR_ROOT="${ASR_DATA_DIR:-/var/lib/genai-mindmap}/asr-models"
  if [[ -f "$ASR_ROOT/sense-voice/model.int8.onnx" ]]; then
    log "模型已存在"
  else
    log "⚠️ 还没有模型：sudo bash deploy/fetch-asr-models.sh"
    log "   没有模型时 /api/health 会报 asr_local=missing_dependency"
  fi
fi

"$VENV/bin/python" -V
echo "Python 依赖就绪：$VENV"
