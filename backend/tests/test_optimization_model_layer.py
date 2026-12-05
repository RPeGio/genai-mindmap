"""体检的模型层（`_model_near_pairs`）：失败必须收敛成"没有结论"，不能 500。

2026-12-05 线上连续红的那条：DeepSeek 默认开思考时，512 的预算全花在
reasoning 上、正文一个字没有；`parse_model_json("")` 抛的是 **ValueError**，
而这里只捕了 GenerationError → 空响应穿透成 `/suggest` 的 500，前端只看到
"检查与建议：服务器内部错误"。

这一组用例钉三件事：

1. 空内容 → 返回空列表 + warning，不抛。
2. 首发带 `reasoning_effort: none`（短判定不该把预算留给思考）。
3. 服务商不认这个键（4xx + 正文点名键名）→ 去掉它重试一次（与
   `generation.service.EffortAttempts` 同一判据，不猜服务商名字）；仍失败也
   收敛成空列表。
"""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.optimization import service as opt_service

PAIR_GROUP = [["标签A", "标签B"]]


class _Resp:
    """假响应：`read()` 必须先于 `.text`（流式响应没读之前取正文会抛）。"""

    def __init__(self, status: int, body: bytes) -> None:
        self.status_code = status
        self._body = body
        self._read = False

    def read(self) -> None:
        self._read = True

    def raise_for_status(self) -> None:
        if self.status_code < 400:
            return
        request = httpx.Request("POST", "https://fake.example/chat/completions")
        raise httpx.HTTPStatusError("boom", request=request, response=self)

    @property
    def text(self) -> str:
        assert self._read, "读 4xx 正文之前必须先 read()，否则真实响应会抛 ResponseNotRead"
        return self._body.decode("utf-8")

    def iter_bytes(self):
        yield self._body


class _Stream:
    def __init__(self, resp: _Resp) -> None:
        self._resp = resp

    def __enter__(self) -> _Resp:
        return self._resp

    def __exit__(self, *exc: Any) -> bool:
        return False


class _Client:
    def __init__(self, queue: list[_Resp], requests: list[dict]) -> None:
        self._queue = queue
        self._requests = requests

    def __enter__(self) -> "_Client":
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False

    def stream(self, method: str, url: str, content: bytes, headers: dict) -> _Stream:
        self._requests.append(json.loads(content.decode("utf-8")))
        return _Stream(self._queue.pop(0))


def _install(monkeypatch: pytest.MonkeyPatch, responses: list[_Resp]) -> list[dict]:
    requests: list[dict] = []
    monkeypatch.setattr(opt_service.httpx, "Client",
                        lambda **kwargs: _Client(responses, requests))
    monkeypatch.setenv("MINDMAP_LLM_BASE_URL", "https://fake.example/v1")
    monkeypatch.setenv("MINDMAP_LLM_API_KEY", "sk-fake-0000")
    monkeypatch.setenv("MINDMAP_LLM_MODEL", "fake-model")
    return requests


def _empty_content_body() -> bytes:
    return json.dumps({"choices": [{"message": {"content": ""}}]}).encode("utf-8")


def _effort_rejected_body() -> bytes:
    return json.dumps({"error": {
        "message": "unknown variant `none` for reasoning_effort",
        "type": "invalid_request_error",
    }}).encode("utf-8")


def _pairs_body() -> bytes:
    return json.dumps({"choices": [{"message": {"content": json.dumps(
        {"pairs": [{"line": 1, "a": "标签A", "b": "标签B", "why": "同一件事"}]}
    )}}]}).encode("utf-8")


def test_empty_content_is_a_conclusion_not_a_500(monkeypatch: pytest.MonkeyPatch, caplog):
    """模型返回空正文（DeepSeek 开思考烧完预算的形状）→ 空结论 + warning。"""
    requests = _install(monkeypatch, [_Resp(200, _empty_content_body())])
    with caplog.at_level("WARNING"):
        findings = opt_service._model_near_pairs(PAIR_GROUP)
    assert findings == []
    # 首发带"关思考"，不是把预算留给 reasoning。
    assert requests and requests[0].get("reasoning_effort") == "none"
    assert any("空内容" in record.getMessage() for record in caplog.records)


def test_a_rejected_effort_word_is_retried_without_it(monkeypatch: pytest.MonkeyPatch):
    """4xx + 正文点名键名 → 去掉该键重试一次（不猜服务商名字）。"""
    requests = _install(monkeypatch, [
        _Resp(422, _effort_rejected_body()),
        _Resp(200, _pairs_body()),
    ])
    findings = opt_service._model_near_pairs(PAIR_GROUP)
    assert findings == [(0, "标签A", "标签B", "同一件事")]
    assert len(requests) == 2
    assert requests[0].get("reasoning_effort") == "none"
    assert "reasoning_effort" not in requests[1]


def test_nothing_works_still_returns_empty(monkeypatch: pytest.MonkeyPatch):
    """与档位无关的 4xx → 空结论，不抛。"""
    requests = _install(monkeypatch, [_Resp(500, b"upstream down")])
    findings = opt_service._model_near_pairs(PAIR_GROUP)
    assert findings == []
    assert len(requests) == 1
