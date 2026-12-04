"""思考强度跨 provider 兜底（交接单 ③）与 DeepSeek 档位翻译。

背景：面板里的档位字面量是"人话"（`off` / `minimal` / `low` / `medium` /
`high` / `max` / `xhigh`），不是每个 OpenAI 兼容端点都认。DeepSeek 只认
`none` / `low` / `high` / `max`，而且"用默认档"时更希望干脆别发这个键。
2026-12-04 交接单拍板：**不删 `off`**（它在别的 provider 上语义明确），改做
运行期自适应兜底：

1. 请求边界先翻译（DeepSeek 方言）；
2. 万一还是撞上 400、且正文点名了 `reasoning_effort`，就删掉这个键重试**一次**；
3. done 帧上说明"已按其默认档"——不然用户只会看到"这次没按我选的档想"。

两个发请求的出口（`generation.service.chat_async` 与 `agent.provider`）必须
共用同一份判据，否则会出现"工具内部降级成功、工具选择轮整轮失败"。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.agent import provider as provider_module
from app.agent.contracts import RunBudget
from app.generation import service as generation_service
from app.generation.service import GenerationError, chat_async

DEEPSEEK_BASE = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"


# --------------------------------------------------------------------------- #
# 测试替身：只实现 `_chat_once` / `_read_whole` 用到的那些方法。
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def aread(self) -> None:
        return None

    def raise_for_status(self) -> None:
        if self.status_code < 400:
            return None
        request = httpx.Request("POST", "https://api.example/chat/completions")
        # 400 的正文就是判据本体（`drop_unsupported_effort` 读 response.text）。
        response = httpx.Response(
            self.status_code, request=request,
            text=self._body.decode("utf-8", "replace"))
        raise httpx.HTTPStatusError("upstream rejected", request=request, response=response)

    async def aiter_bytes(self):
        yield self._body

    async def aiter_lines(self):
        for line in self._body.decode("utf-8").splitlines():
            yield line


class _FakeClient:
    """按顺序回放的假 httpx 客户端，同时记下每个请求体。"""

    def __init__(self, responses: list[_FakeResponse]):
        self.responses = list(responses)
        self.requests: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, method: str, url: str, **kwargs):
        raw = kwargs.get("content")
        body = json.loads(raw.decode("utf-8")) if isinstance(raw, (bytes, bytearray)) else {}
        self.requests.append(body)
        return self.responses.pop(0)


def _content_body(text: str = "ok") -> bytes:
    return json.dumps({
        "model": DEEPSEEK_MODEL,
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
    }).encode("utf-8")


def _diagram_body() -> bytes:
    payload = {"title": "t", "root": {"id": "r", "label": "t", "children": []}}
    return json.dumps({
        "model": DEEPSEEK_MODEL,
        "choices": [{
            "message": {"content": json.dumps(payload, ensure_ascii=False)},
            "finish_reason": "stop",
        }],
    }).encode("utf-8")


def _effort_rejected_body() -> bytes:
    return json.dumps({
        "error": {
            "message": "Unknown parameter: reasoning_effort",
            "type": "invalid_request_error",
        }
    }).encode("utf-8")


async def _run_and_read_notice(call):
    """在**同一个 task**里取降级说明。

    `asyncio.run()` 会新建 task，ContextVar 在协程内 set 的值不会外传；
    而生产路径里 `_frames` 与模型调用共享一个 task，所以测试也必须这样读。
    """
    result = await call()
    return result, generation_service.effort_fallback_notice()


@pytest.fixture
def deepseek_env(monkeypatch):
    monkeypatch.setenv("MINDMAP_LLM_BASE_URL", DEEPSEEK_BASE)
    monkeypatch.setenv("MINDMAP_LLM_API_KEY", "deploy-key-0000")
    monkeypatch.setenv("MINDMAP_LLM_MODEL", DEEPSEEK_MODEL)
    yield


# --------------------------------------------------------------------------- #
# 1. 方言翻译：只对 DeepSeek 生效，别的 provider 一个字节都不改。
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("word, expected", [
    ("off", "none"),
    ("minimal", "low"),
    ("low", "low"),
    ("medium", "high"),
    ("high", "high"),
    ("xhigh", "high"),
    ("max", "max"),
    ("", None),
    (None, None),
])
def test_deepseek_effort_words_are_translated(word, expected):
    from app.settings import store

    assert store.effort_for_provider(DEEPSEEK_BASE, DEEPSEEK_MODEL, word) == expected


def test_other_providers_keep_the_panel_word_verbatim():
    from app.settings import store

    assert store.effort_for_provider("https://example.test/v1", "vendor/model", "off") == "off"
    assert store.effort_for_provider("https://api.deepseek.com", "deepseek-flash", "max") == "max"


# --------------------------------------------------------------------------- #
# 2. `generation.service.chat_async`：400 点名 reasoning_effort -> 删键重试一次。
# --------------------------------------------------------------------------- #


def test_chat_async_drops_rejected_effort_and_retries_once(monkeypatch, deepseek_env):
    from app.settings import store

    # 付费用户（这里是 env 那一档）存的是面板字面值 `off`；翻译发生在请求边界，
    # 所以 `resolve()` 原样给出 `off`，而发出去的请求体里应该是 `none`。
    store.save(reasoning_effort="off")
    assert store.resolve().reasoning_effort == "off"

    client = _FakeClient([_FakeResponse(400, _effort_rejected_body()),
                          _FakeResponse(200, _diagram_body())])
    monkeypatch.setattr(generation_service.httpx, "AsyncClient",
                        lambda **kwargs: client)
    generation_service.reset_effort_fallback()

    result = asyncio.run(_run_and_read_notice(
        lambda: chat_async("系统", "写一棵树")))
    diagram, notice = result

    assert diagram["root"]["id"] == "r"
    assert len(client.requests) == 2
    # 第一次发的是翻译后的 `none`，不是面板字面值 `off`
    assert client.requests[0]["reasoning_effort"] == "none"
    # 重试时这个键整个消失（让服务商走它自己的默认档，而不是我们猜一个）
    assert "reasoning_effort" not in client.requests[1]
    assert notice != ""


def test_chat_async_does_not_retry_a_400_that_is_not_about_effort(monkeypatch, deepseek_env):
    client = _FakeClient([_FakeResponse(400, b'{"error":{"message":"model not found"}}')])
    monkeypatch.setattr(generation_service.httpx, "AsyncClient",
                        lambda **kwargs: client)
    generation_service.reset_effort_fallback()

    with pytest.raises(GenerationError):
        asyncio.run(chat_async("系统", "写一棵树"))

    assert len(client.requests) == 1
    assert generation_service.effort_fallback_notice() == ""


def test_chat_async_sends_nothing_when_no_effort_was_chosen(monkeypatch, deepseek_env):
    client = _FakeClient([_FakeResponse(200, _diagram_body())])
    monkeypatch.setattr(generation_service.httpx, "AsyncClient",
                        lambda **kwargs: client)
    generation_service.reset_effort_fallback()

    asyncio.run(chat_async("系统", "写一棵树"))

    assert "reasoning_effort" not in client.requests[0]


# --------------------------------------------------------------------------- #
# 3. `agent.provider`：同一判据、同一个"只重试一次"。
# --------------------------------------------------------------------------- #


def _ready(*, base: str = DEEPSEEK_BASE, model: str = DEEPSEEK_MODEL,
           effort: str | None = "off") -> SimpleNamespace:
    return SimpleNamespace(
        base_url=base,
        api_key="deploy-key-0000",
        model=model,
        deep_model="",
        reasoning_effort=effort,
        api_key_source="saved",
    )


def _run_provider(monkeypatch, client: _FakeClient,
                  ready: SimpleNamespace) -> tuple[RunBudget, str]:
    monkeypatch.setattr(provider_module, "_config_full", lambda: ready)
    monkeypatch.setattr(provider_module.httpx, "AsyncClient",
                        lambda **kwargs: client)
    provider = provider_module.OpenAICompatibleProvider()
    budget = RunBudget(max_model_calls=5, max_tool_calls=5)

    async def _call():
        completion = await provider.complete_tools(
            [{"role": "user", "content": "hi"}], [], budget=budget)
        return completion, generation_service.effort_fallback_notice()

    completion, notice = asyncio.run(_call())
    assert completion.message["content"] == "ok"
    return budget, notice


def test_provider_drops_rejected_effort_and_retries_once(monkeypatch):
    generation_service.reset_effort_fallback()
    client = _FakeClient([_FakeResponse(400, _effort_rejected_body()),
                          _FakeResponse(200, _content_body())])

    _, notice = _run_provider(monkeypatch, client, _ready())

    assert len(client.requests) == 2
    assert client.requests[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in client.requests[1]
    assert notice != ""


def test_provider_keeps_the_effort_when_it_is_accepted(monkeypatch):
    generation_service.reset_effort_fallback()
    client = _FakeClient([_FakeResponse(200, _content_body())])

    _, notice = _run_provider(monkeypatch, client, _ready())

    assert len(client.requests) == 1
    assert client.requests[0]["reasoning_effort"] == "none"
    assert notice == ""


def test_provider_does_not_retry_twice(monkeypatch):
    """删键之后还撞 400，说明问题不在档位上：不许无限重试。"""
    generation_service.reset_effort_fallback()
    client = _FakeClient([_FakeResponse(400, _effort_rejected_body()),
                          _FakeResponse(400, _effort_rejected_body())])

    with pytest.raises(GenerationError):
        _run_provider(monkeypatch, client, _ready())

    assert len(client.requests) == 2
