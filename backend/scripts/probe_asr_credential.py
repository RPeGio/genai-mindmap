"""凭证可用性的行为核查：不问"环境里有没有 key"，问"这条请求过了没有"。

## 为什么需要它

2026-11-30 连着撞了两次同一形状的错：

  ① `MINDMAP_LLM_API_KEY` 躺在 `run-backend.bat` 里，而文档写"本机没有可用 LLM key"
     → "等有 key 再测"从来没有技术阻塞，那句话是错的。
  ② `DASHSCOPE_API_KEY` 同样在环境里（`run-backend.bat` 与 `env-dump.txt` 都有），
     而文档写"后端进程环境里没有这个变量，补它要 10 分钟"。

两次错的读法一样：**把"我没有配置"当成前提，而没有让系统自己回答**。这个脚本把第二次
的答案变成一条可复跑的命令，输出三种互不混淆的读数：

    200 + 非空 text      凭证可用，链路通（那就没有理由写"未测"）
    422 "未配置…"         进程里**确实**没有这个变量（配置问题）
    422 "…请求失败：XxxError"  变量在、请求发出了、失败在传输层（凭证/出口问题）

第二与第三种的产品含义完全不同，而它们的 HTTP 状态码都是 422——只看"上传失败"这一个
事实，永远分不出来。这就是为什么它要打到 `/api/ingestion/files` 而不是读 env。

## 用法

    cd backend
    python scripts/probe_asr_credential.py                       # 缺省样本 a3_tts_16k_mono.wav
    python scripts/probe_asr_credential.py scripts/acc_media/audio/a1_real_line00.wav

退出码：`0` 转写成功（拿到非空正文）；`1` 请求失败（带后端原话）；`2` 成功但正文为空。

## 边界

它打的是**跑着的那条后端**（`MINDMAP_ACC_BASE`，缺省 `http://127.0.0.1:8000`），不是本
进程的环境。两者可以不同——这正是它存在的理由：`run-backend.bat` 里 `set` 的东西，
只有那个后端进程知道它有没有生效。
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = os.getenv("MINDMAP_ACC_BASE", "http://127.0.0.1:8000").rstrip("/")
ME = f"{BASE}/api/auth/me"
FILES = f"{BASE}/api/ingestion/files"
DEFAULT_WAV = Path(__file__).resolve().parent / "acc_media" / "audio" / "a3_tts_16k_mono.wav"


def session() -> urllib.request.OpenerDirector:
    """带 cookie 的 opener：门禁认 `mm_guest`，它只在 `/api/auth/me` 发一次。"""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    with opener.open(ME, timeout=15) as response:
        response.read()
    return opener


def upload(opener: urllib.request.OpenerDirector, path: Path) -> tuple[int, str]:
    """一次 multipart 上传 → `(状态码, 响应正文)`。HTTPError 也要把正文拿出来：
    分布式系统里，**失败的原因只在那段正文里**。"""
    boundary = "----probe" + uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        FILES, data=head + path.read_bytes() + tail, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with opener.open(request, timeout=300) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def main(argv: list[str]) -> int:
    path = Path(argv[0]) if argv else DEFAULT_WAV
    if not path.exists():
        print(f"样本不存在：{path}", file=sys.stderr)
        return 1
    opener = session()
    status, body = upload(opener, path)
    try:
        payload = json.loads(body)
    except ValueError:
        payload = {"message": body[:400]}
    message = str(payload.get("message") or payload.get("detail") or "")
    print(json.dumps({"sample": path.name, "status": status,
                      "request_id": payload.get("request_id"),
                      "message": message[:200]}, ensure_ascii=False, indent=2))
    if status >= 400:
        # 这里的分支就是那三种读数的分界：文案里有"未配置"= 变量不在进程里；
        # 否则 = 变量在、请求发出了、失败在下一层。
        if "未配置" in message or "缺少环境变量" in message:
            print("→ 进程里没有这个变量（配置问题）", file=sys.stderr)
        else:
            print("→ 变量在，请求发出了，失败在传输层（凭证有效性 / 出口）", file=sys.stderr)
        return 1
    source = payload.get("source") or {}
    text = (source.get("text") or "").strip()
    if not text:
        print("→ 200 但正文为空：链路通、识别没产出", file=sys.stderr)
        return 2
    print(f"→ 可用：{len(text)} 字，前 60 字「{text[:60]}」")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
