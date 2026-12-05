"""DeepSeek 免费档的**行为核查**：问端点，不问文档。

## 为什么需要它

2026-12-04 交接单 ④ 要把公共免费档从 Command Code 换到 DeepSeek 官方
（`deepseek-flash` 免费档）。换之前有四个问题只能问端点，文档答不了：

  ① 面板里存的 `base_url` 应该写 `https://api.deepseek.com` 还是带 `/v1`？
     （客户端统一拼 `/chat/completions`，写错就是 404，而 404 在界面上
     只能读成"模型名不对"）
  ② `reasoning_effort` 的档位域到底是哪几个？`none` / `low` / `high` / `max`
     还是只认一部分？
  ③ `stream: true` 的思考增量字段叫什么？`delta.reasoning_content` 还是
     `delta.reasoning`？（解析器两个都认，但"哪个会出现"决定界面能不能显示）
  ④ 未知模型名的错误形状——是 400 还是 404、正文里有没有 `reasoning_effort`
     这个键（③ 的兜底判据是"正文里出现这个键名"，不是猜文案）。

## 用法（脚本本身不读凭证文件，key 只从环境变量来）

    cd backend
    DEEPSEEK_API_KEY=... python scripts/probe_deepseek_free.py

退出码：`0` 主端点（`https://api.deepseek.com`）上的 `deepseek-flash` 通了；
`1` 没通（每条读数都打出来了，按那一行查）；`2` 缺 `DEEPSEEK_API_KEY`。

## 边界

只发 `max_tokens=4` 的小请求；不写库、不改配置、不碰仓库文件。凭证只在这个
进程的内存里，输出只打状态码与正文前若干字符（**不回显 key**）。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

# 面板拼端点的规则是 "base + /chat/completions"，所以 base 不该带 /v1。这里两个
# 都探一次，把"写不写 /v1 都行/不行"变成读数，而不是让下一个人在面板里试。
MAIN_BASE = "https://api.deepseek.com"
V1_BASE = "https://api.deepseek.com/v1"
FREE_MODEL = "deepseek-flash"
PRO_MODEL = "deepseek-v4-pro"
TIMEOUT = 60

# 本次要打码的凭证。`main()` 取到 key 后填进来，`_short()` 打印前逐个替换。
_SECRETS: list[str] = []


def _post(base: str, key: str, body: dict[str, Any]) -> tuple[int, str]:
    """一次非流式 POST → `(状态码, 正文)`。失败也要正文：原因只在那里。"""
    request = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        # 网络层失败与"服务端拒绝"是两种读数，别混成同一个失败。
        return 0, f"{type(exc).__name__}: {exc}"


def _short(text: str, limit: int = 400) -> str:
    """截一段正文给终端看。

    上游有时把整条请求（含 `Authorization`）回显在错误正文里，所以打印前先
    把这次用的 key 换掉——docstring 里"不回显 key"必须是**代码保证**，
    不能只是"通常不会"。`_SECRETS` 在 `main()` 里按本次取到的凭证填。
    """
    text = (text or "").strip().replace("\n", " ")
    for secret in _SECRETS:
        if secret:
            text = text.replace(secret, "sk-***")
    return text[:limit]


def _chat(model: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 4,
    }
    body.update(extra)
    return body


def _stream_first_frames(base: str, key: str, model: str) -> dict[str, Any]:
    """一次 `stream: true`：只看到前两帧就断开，回答"思考增量叫什么字段"。"""
    body = _chat(model, stream=True)
    body["max_tokens"] = 16
    body["messages"] = [{"role": "user", "content": "1+1=2，用一个短句说明。"}]
    request = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
    )
    frames: list[dict[str, Any]] = []
    raw_lines: list[str] = []
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            status = response.status
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                raw_lines.append(line)
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    payload = json.loads(data)
                except ValueError:
                    continue
                delta = ((payload.get("choices") or [{}])[0] or {}).get("delta") or {}
                frames.append({
                    "keys": sorted(delta.keys()),
                    "reasoning": _short(str(delta.get("reasoning") or ""), 80),
                    "reasoning_content": _short(str(delta.get("reasoning_content") or ""), 80),
                    "content": _short(str(delta.get("content") or ""), 80),
                })
                if len(frames) >= 3:
                    break
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "error": _short(exc.read().decode("utf-8", "replace"))}
    except (urllib.error.URLError, OSError) as exc:
        return {"status": 0, "error": f"{type(exc).__name__}: {exc}"}
    return {"status": status, "frames": frames,
            "raw_head": [_short(item, 160) for item in raw_lines[:4]]}


def _models(base: str, key: str) -> dict[str, Any]:
    request = urllib.request.Request(
        base.rstrip("/") + "/models",
        headers={"Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "error": _short(exc.read().decode("utf-8", "replace"))}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"status": 0, "error": f"{type(exc).__name__}: {exc}"}
    ids = [item.get("id") for item in payload.get("data") or [] if isinstance(item, dict)]
    return {"status": 200, "model_ids": ids}


def _judge(status: int, body: str) -> str:
    """把一次聊天请求压成一句读数：`ok` / `http_<code>` / `network`。"""
    if status == 200:
        return "ok"
    if status == 0:
        return "network"
    return f"http_{status}"


def main(argv: list[str]) -> int:
    del argv  # 不读位置参数：凭证只从环境变量来，避免它出现在 shell 历史里
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        print("缺 DEEPSEEK_API_KEY：这个脚本只从环境变量取凭证，"
              "不接受默认值也不读凭证文件。", file=sys.stderr)
        return 2

    report: dict[str, Any] = {"bases": {}, "models": {}, "chat": {}, "stream": {}}
    # 从这里往后，任何正文在打印前都会把这个 key 打码。
    _SECRETS.append(key)

    for name, base in (("main", MAIN_BASE), ("v1", V1_BASE)):
        status, body = _post(base, key, _chat(FREE_MODEL))
        report["bases"][name] = {
            "url": base + "/chat/completions",
            "status": status,
            "verdict": _judge(status, body),
            "body": _short(body),
        }

    for name, base in (("main", MAIN_BASE), ("v1", V1_BASE)):
        report["models"][name] = _models(base, key)

    for effort in ("none", "low", "high", "max"):
        status, body = _post(MAIN_BASE, key, _chat(FREE_MODEL, reasoning_effort=effort))
        report["chat"][f"reasoning_effort={effort}"] = {
            "status": status,
            "verdict": _judge(status, body),
            "body": _short(body),
        }

    status, body = _post(MAIN_BASE, key, _chat(PRO_MODEL))
    report["chat"]["pro_model"] = {"status": status, "verdict": _judge(status, body),
                                   "body": _short(body)}
    status, body = _post(MAIN_BASE, key, _chat("deepseek-does-not-exist"))
    report["chat"]["unknown_model"] = {"status": status, "verdict": _judge(status, body),
                                       "body": _short(body)}

    report["stream"] = _stream_first_frames(MAIN_BASE, key, FREE_MODEL)

    print(json.dumps(report, ensure_ascii=False, indent=2))

    main_free = report["bases"]["main"]["verdict"]
    if main_free == "ok":
        print("\n→ 主端点可用：面板 base_url 填 https://api.deepseek.com（不带 /v1）")
        return 0
    print("\n→ 主端点不可用，按上面 bases.main 的读数查（网络层失败 vs HTTP 拒绝）",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
