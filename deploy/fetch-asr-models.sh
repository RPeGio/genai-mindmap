#!/usr/bin/env bash
# 把本地语音转写要的两个模型下到 /var/lib/genai-mindmap/asr-models/。
#
#   sudo bash deploy/fetch-asr-models.sh
#   sudo ASR_MODEL_MIRROR=https://example.com/asr/ bash deploy/fetch-asr-models.sh
#
# 需要什么：SenseVoice 的 int8 权重（228 MB，Apache-2.0）与 Silero VAD（0.6 MB）。
# 两个都由 sherpa-onnx 的 release 发布，不用另找来源。
#
# 为什么单独成脚本、不写进 setup-python.sh：模型是**数据不是依赖**，228 MB 也不该
# 跟着每次 pip 安装重新下一遍。装依赖和拉数据失败的修法完全不同（换 PyPI 源 vs 换
# 下载源），混在一个脚本里，报错时人得先猜是哪一层。
#
# 校验：**两个层次都校验，顺序是先 tar 后权重**。
#   tar.bz2    df20c6ab6ecfc6bb51b7cdb97a80a3f2   （155.5 MB，压缩后）
#   model.int8 0e8e550411d3589be9f0af06f1c8fec3   （228.2 MB，解包后）
# 先比 tar 是为了在解包前就拒掉"镜像给的是别的内容"——省一次 228 MB 的落盘，
# 也避免 tar 解到一半才炸；再比权重是因为**真正被加载的是后者**，tar 换个压缩参数
# 重打包就会变，权重不会。报告里出现过的一直是后者（`docs/ASR-2C2G-FEASIBILITY.md`
# §2）。写错过一次：拿 0e8e5 去核对 tar，永远对不上。
#
# md5 在这里够用：它挡的是"下坏了 / 镜像给错文件"，不是防篡改（传输走 HTTPS，
# 真要对供应链下手应该拿上游的 sha256，那是另一件事）。
set -euo pipefail

DATA_DIR="${ASR_DATA_DIR:-/var/lib/genai-mindmap}"
MODEL_DIR="${ASR_MODEL_DIR:-$DATA_DIR/asr-models}"
# 直连 GitHub 在国内经常被 reset（本轮实测断过一次，就是下一半停住的）。
# 换镜像时只换前缀，文件名与 release 路径保持不变：
#   ASR_MODEL_MIRROR=https://hf-mirror.com/k2-fsa/sherpa-onnx/releases/download/asr-models \
#   sudo bash deploy/fetch-asr-models.sh
MIRROR="${ASR_MODEL_MIRROR:-https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models}"

BUNDLE="sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
#: 解包后把权重**搬进固定名字的目录**，而不是留在 `$MODEL_DIR/$BUNDLE/`。
#:
#: 这一条是被踩出来的：Python 侧的默认目录是 `<root>/sense-voice`，脚本却原样解到
#: `<root>/sherpa-onnx-sense-voice-…-2024-07-17/`，于是"按文档装完"的机器上
#: `_missing_reason()` 恒报缺文件、`/api/health` 恒为 `missing_dependency`——文档、
#: env 模板、代码三处一致地错，只有这个脚本是对的。固定名字还顺带解决了升级：
#: 换模型只换目录里的文件，路径与 env 都不用动。老布局仍然能跑（`asr_local.model_dir`
#: 会回落到 `$BUNDLE` 那个版本化目录），所以已经装好的机器不必重下 228 MB。
DEST="$MODEL_DIR/sense-voice"
BUNDLE_MD5="df20c6ab6ecfc6bb51b7cdb97a80a3f2"
MODEL_MD5="0e8e550411d3589be9f0af06f1c8fec3"
VAD_MD5="d486e9c504c9034316d53a9f4e0eee2e"

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die() { printf '\n\033[1m✗ %s\033[0m\n' "$*" >&2; exit 1; }

md5_of() { md5sum "$1" | cut -d' ' -f1; }

if [[ $EUID -ne 0 ]]; then
  echo "请用 sudo 运行（要写到 $MODEL_DIR 并改属主）" >&2
  exit 2
fi

say "1/3 目录"
mkdir -p "$MODEL_DIR/tmp"
TMP="$MODEL_DIR/tmp"
# 半截文件留着比没有更糟：下次会被当成"已经下过"从而跳过校验。
trap 'rm -f "$TMP"/*.part 2>/dev/null || true' EXIT

say "2/3 SenseVoice 权重（228 MB）"
# 两个位置都认：新布局 `$DEST`，以及早期脚本解出来的 `$MODEL_DIR/$BUNDLE`。
# 已经装好的机器命中后者就直接搬过去，不重下。
if [[ -f "$DEST/model.int8.onnx" ]] \
   && [[ "$(md5_of "$DEST/model.int8.onnx")" == "$MODEL_MD5" ]]; then
  echo "已存在且校验通过，跳过下载"
elif [[ -f "$MODEL_DIR/$BUNDLE/model.int8.onnx" ]] \
   && [[ "$(md5_of "$MODEL_DIR/$BUNDLE/model.int8.onnx")" == "$MODEL_MD5" ]]; then
  echo "发现旧布局 $MODEL_DIR/$BUNDLE，搬到 $DEST（不重下）"
  rm -rf "$DEST"
  mv "$MODEL_DIR/$BUNDLE" "$DEST"
else
  echo "下载 $MIRROR/$BUNDLE.tar.bz2"
  # --fail：GitHub 上的 404 会返回一张 HTML 错误页，不加这个 curl 认为成功，
  # 于是 tar 解包时报"不是 bzip2 文件"——离真正的原因隔了一层。
  curl -fL --retry 3 --retry-delay 2 --connect-timeout 20 \
    -o "$TMP/$BUNDLE.tar.bz2.part" "$MIRROR/$BUNDLE.tar.bz2" \
    || die "下载失败。国内直连 GitHub 常被 reset，换镜像重试：
       sudo ASR_MODEL_MIRROR=https://hf-mirror.com/k2-fsa/sherpa-onnx/releases/download/asr-models bash deploy/fetch-asr-models.sh"

  got="$(md5_of "$TMP/$BUNDLE.tar.bz2.part")"
  if [[ "$got" != "$BUNDLE_MD5" ]]; then
    rm -f "$TMP/$BUNDLE.tar.bz2.part"
    # 镜像站上的同名文件不一定是同一个东西。报出两个 md5，让人一眼看出是
    # "下坏了"还是"下的是别的东西"（后者重试一百次也没用）。
    die "压缩包校验失败
       期望 $BUNDLE_MD5
       实际 $got
     镜像可能给的是别的内容；换回官方源，或确认该镜像的 release 版本。"
  fi

  echo "解包并安装到 $DEST"
  tar -xjf "$TMP/$BUNDLE.tar.bz2.part" -C "$TMP" \
    || die "解包失败（压缩包 md5 对但内容坏？删掉重下）"
  rm -f "$TMP/$BUNDLE.tar.bz2.part"

  if [[ "$(md5_of "$TMP/$BUNDLE/model.int8.onnx")" != "$MODEL_MD5" ]]; then
    rm -rf "$TMP/$BUNDLE"
    die "解包后的 model.int8.onnx 校验失败（期望 $MODEL_MD5）"
  fi

  # 先搬进暂存目录再 mv：中途失败时不会留下一个"看起来装好了"的半套模型。
  rm -rf "$DEST"
  mv "$TMP/$BUNDLE" "$DEST"
  echo "权重就绪：$DEST/model.int8.onnx"
fi

say "3/3 Silero VAD（0.6 MB）"
if [[ -f "$MODEL_DIR/silero_vad.onnx" ]] \
   && [[ "$(md5_of "$MODEL_DIR/silero_vad.onnx")" == "$VAD_MD5" ]]; then
  echo "已存在且校验通过，跳过下载"
else
  curl -fL --retry 3 --retry-delay 2 --connect-timeout 20 \
    -o "$TMP/silero_vad.onnx.part" "$MIRROR/silero_vad.onnx" \
    || die "VAD 下载失败，同上换镜像重试"
  if [[ "$(md5_of "$TMP/silero_vad.onnx.part")" != "$VAD_MD5" ]]; then
    rm -f "$TMP/silero_vad.onnx.part"
    die "VAD 校验失败（期望 $VAD_MD5）"
  fi
  mv "$TMP/silero_vad.onnx.part" "$MODEL_DIR/silero_vad.onnx"
  echo "VAD 就绪：$MODEL_DIR/silero_vad.onnx"
fi

rmdir "$TMP" 2>/dev/null || true

# 属主必须是服务用户：`ProtectSystem=strict` 下 genai 只能写 /var/lib/genai-mindmap，
# 而**读**不设限——但模型文件是 root 下的 0600 时，genai 读不到，表现为子进程
# 报"模型文件不存在"，看着像没下载成功。
if id genai >/dev/null 2>&1; then
  chown -R genai:genai "$MODEL_DIR"
else
  echo "⚠️ 没有 genai 用户（还没跑 install.sh？）——先跑 install.sh，再回来 chown"
fi

cat <<EOF

模型已就绪：
  识别器  $DEST/model.int8.onnx
  VAD     $MODEL_DIR/silero_vad.onnx

启用本地转写：
  1) sudo bash deploy/setup-python.sh --with-local-asr     # 装 sherpa-onnx
  2) sudo sed -i 's|^MINDMAP_ASR_LOCAL=.*|MINDMAP_ASR_LOCAL=1|' /etc/genai-mindmap/env
     （没有这一行就追加：echo 'MINDMAP_ASR_LOCAL=1' >> /etc/genai-mindmap/env）
  3) sudo systemctl restart genai-mindmap
  4) curl -s http://127.0.0.1:8000/api/health   # 期望 "asr_local":"ready"

**模型没装在默认位置时**（比如换过 ASR_DATA_DIR），第 2 步还要加一行指向这里：
  MINDMAP_ASR_MODEL_DIR=$DEST
  MINDMAP_ASR_VAD_MODEL=$MODEL_DIR/silero_vad.onnx
第 4 步显示 missing_dependency 时，缺的是 sherpa-onnx 而不是模型。
EOF
