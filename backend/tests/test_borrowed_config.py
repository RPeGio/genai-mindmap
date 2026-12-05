"""借用公共配置的人：模型钉死到部署方，档位跟用户自己走；付费路径逐字节不变。

2026-12-03 起"免费模型发现/替换"整条路废除（`docs/FREE-MODELS.md` 顶部的废弃
说明）。废除之后只留两个口径，各钉一批用例：

1. **借用者的模型钉死**：`api_key_source == "public"` 的人，model / deep_model
   取部署方那份（实例行 → 环境变量），自己那行存的一律忽略——公共 key 只认识
   部署方配的模型名，照用户自己填的模型名发出去就是一次 404 `Model not found`，
   而 404 不在候选回退集合里，整单失败（线上实测过）。

   **档位是例外**：它是"这次想不想让它多想"的用户偏好，与谁付钱无关，所以跟
   用户自己存的值走。早先把它也钉死，后果是「深度思考」按钮在免费档下恒亮。
2. **付费路径逐字节不变**：自己有 key 的人（`api_key_source == "saved"`）
   的请求体与废除免费档之前完全一致——没挑档位就不发 `reasoning_effort` 键、
   `max_tokens` 原样发出（免费档那道 4000–16000 的夹取随免费档一起删了），
   撞上"模型此刻不可用"时错误文案也逐字一致。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.agent import provider as provider_module
from app.auth import identity as identity_module
from app.auth import store as auth_store
from app.generation import service as generation_service
from app.generation.service import (
    FreeQuotaExhausted,
    _ModelUnavailable,
    _quota_exhausted_error,
    chat_async,
)
from app.settings import store

BASE = "https://api.commandcode.ai/provider/v1"
KEY = "env-key-0000"
MODEL = "vendor/paid-model"


@pytest.fixture
def llm_env(monkeypatch):
    """部署方只配了环境变量（最简的公共配置形态）。"""
    monkeypatch.setenv("MINDMAP_LLM_BASE_URL", BASE)
    monkeypatch.setenv("MINDMAP_LLM_API_KEY", KEY)
    monkeypatch.setenv("MINDMAP_LLM_MODEL", MODEL)
    yield


@pytest.fixture
def public_key(monkeypatch):
    """公共免费密钥开着：没有自己 key 的人都会被标成 `public`。"""
    from app.generation import quota

    monkeypatch.setenv(quota.PUBLIC_KEY_ENV, "public-key-0000")
    yield


@pytest.fixture
def guest(monkeypatch):
    """把"当前身份"设成一个游客，退出时复位。

    `store.resolve()` / `save()` 读的是 `current_identity()`（ContextVar），
    测试里没有请求，直接设值就是最短的路。
    """
    token = identity_module._current.set(
        auth_store.Identity(guest_id="guest-borrow"))
    yield
    identity_module._current.reset(token)


def _capture_chat(monkeypatch) -> list[dict]:
    sent: list[dict] = []

    async def fake_once(base: str, request_body: dict, headers: dict,
                        attempts: Any) -> dict:
        sent.append(request_body)
        return {"title": "t", "root": {"id": "r", "label": "t", "children": []}}

    monkeypatch.setattr(generation_service, "_chat_once", fake_once)
    return sent


# ---------------------------------------------------------------- 1. 借用者钉死


def test_a_borrower_gets_the_deployers_model_and_effort(llm_env, public_key, guest):
    """模型跟公共配置走；**档位跟用户自己走**。

    这个人填了模型名、深度模型名与档位，但没填密钥——他借的是公共 key，
    而 key 只认识部署方配的模型名，所以模型与深度模型按部署方那行/env 来。

    档位不同：它是"这次想不想让它多想"的用户偏好，与谁付钱无关。早先这里把它
    也钉给部署方，后果是面板/对话框那颗「深度思考」在免费档下变成死开关。
    """
    store.save(model="my-own-model", deep_model="my-own-deep",
               reasoning_effort="high")

    resolved = store.resolve()
    assert resolved.api_key_source == store.SOURCE_PUBLIC
    assert resolved.model == MODEL
    assert resolved.model_source == store.SOURCE_ENV
    assert resolved.deep_model == ""
    assert resolved.deep_model_source == store.SOURCE_UNSET
    # 档位是用户自己的表态，原样带出去（方言翻译在请求边界做，不在这里）。
    assert resolved.reasoning_effort == "high"


def test_a_borrower_gets_the_instance_row_values_when_it_has_one(
        llm_env, public_key, guest):
    """部署方在共享那行配过值时，借用者拿到的是那一行的值，来源报 `instance`。"""
    store.save(scope="instance", model="shared-model",
               reasoning_effort="low")

    resolved = store.resolve()
    assert resolved.model == "shared-model"
    assert resolved.model_source == store.SOURCE_INSTANCE
    # 档位跟着部署方那行走：他给这份共享配置挑的档位，借用者原样发。
    assert resolved.reasoning_effort == "low"


def test_the_borrowers_deep_model_also_follows_the_public_config(
        monkeypatch, llm_env, public_key, guest):
    """深度模型同钉：`deep_override()` 转发 `resolve()`，不再自己回落一遍。

    单独再写一遍回落就会漏掉公共这一档——勾上「深度思考」时，
    借用者自己存的深度模型名会顶掉部署方的。
    """
    monkeypatch.setenv("MINDMAP_LLM_MODEL_DEEP", "deployed-reasoner")
    store.save(deep_model="my-own-deep")

    assert store.deep_override() == ("deployed-reasoner", store.SOURCE_ENV)
    assert generation_service._model_for(
        BASE, store.resolve().model, True) == "deployed-reasoner"


def test_a_user_with_his_own_key_is_never_pinned(llm_env, public_key, guest):
    """判据是 `api_key_source == "public"`：自己有 key 的人按他自己的意思走。"""
    store.save(base_url="https://mine.example/v1", api_key="sk-mine-0000",
               model="my-model", reasoning_effort="high")

    resolved = store.resolve()
    assert resolved.api_key_source == store.SOURCE_SAVED
    assert resolved.model == "my-model"
    assert resolved.model_source == store.SOURCE_SAVED
    assert resolved.reasoning_effort == "high"


# ---------------------------------------------------------------- 2. 付费路径逐字节不变


def test_chat_async_keeps_the_paid_body_byte_identical(monkeypatch, llm_env, guest):
    """没挑档位就不发 `reasoning_effort` 键，`max_tokens` 两个方向都不夹。

    免费档的 4000–16000 夹取随免费档一起删了；这条钉的是删完之后付费请求体
    与"从来只有付费档"的部署逐字节一致。
    """
    store.save(base_url=BASE, api_key=KEY, model=MODEL)
    sent = _capture_chat(monkeypatch)

    asyncio.run(chat_async("sys", "user", max_tokens=1400))
    asyncio.run(chat_async("sys", "user", max_tokens=65536))

    assert "reasoning_effort" not in sent[0]
    assert sent[0]["max_tokens"] == 1400
    assert sent[0]["model"] == MODEL
    assert sent[1]["max_tokens"] == 65536


def test_chat_async_sends_the_saved_effort_on_a_paid_plan(monkeypatch, llm_env, guest):
    """面板里挑过的档位照发：这个旋钮对所有配置形态都生效。"""
    store.save(base_url=BASE, api_key=KEY, model=MODEL, reasoning_effort="high")
    sent = _capture_chat(monkeypatch)

    asyncio.run(chat_async("sys", "user"))

    assert sent[0]["model"] == MODEL
    assert sent[0]["reasoning_effort"] == "high"


def test_the_provider_sends_the_saved_effort_on_a_paid_plan(monkeypatch, llm_env, guest):
    """同上，provider 那条出口（agent 的工具循环走这里）。"""
    store.save(base_url=BASE, api_key=KEY, model=MODEL, reasoning_effort="medium")
    client = _FakeClient([200], [_completion_body(MODEL)])
    monkeypatch.setattr(
        provider_module.httpx, "AsyncClient", lambda **kwargs: client)

    provider = provider_module.OpenAICompatibleProvider()
    from app.agent.contracts import RunBudget

    asyncio.run(provider.complete_tools(
        [{"role": "user", "content": "hi"}], [], budget=RunBudget()))

    assert client.bodies_sent[0]["model"] == MODEL
    assert client.bodies_sent[0]["reasoning_effort"] == "medium"


def test_an_unavailable_model_on_a_paid_plan_reports_the_upstream_reason(monkeypatch, llm_env, guest):
    """只有一个模型名、没有第二个候选：直接报上游原因，不追加配置提示。"""
    store.save(base_url=BASE, api_key=KEY, model=MODEL)

    async def always_429(base: str, request_body: dict, headers: dict,
                         attempts: Any) -> dict:
        raise _ModelUnavailable("模型服务返回 HTTP 429")

    monkeypatch.setattr(generation_service, "_chat_once", always_429)
    with pytest.raises(generation_service.GenerationError) as caught:
        asyncio.run(chat_async("sys", "user"))
    assert str(caught.value) == "模型服务返回 HTTP 429"
    # 上下文超限、内容被拦这类失败与配置无关，不能再用一句话全指成"配错了"。
    assert "请检查服务配置" not in str(caught.value)


def test_the_provider_reports_the_upstream_reason_without_the_config_hint(
        monkeypatch, llm_env, guest):
    """provider 那条出口没有候选可换，报上游真实原因，不加"请检查服务配置"。"""
    store.save(base_url=BASE, api_key=KEY, model=MODEL)
    client = _FakeClient([503], [b""])
    monkeypatch.setattr(
        provider_module.httpx, "AsyncClient", lambda **kwargs: client)

    provider = provider_module.OpenAICompatibleProvider()
    from app.agent.contracts import RunBudget

    with pytest.raises(generation_service.GenerationError) as caught:
        asyncio.run(provider.complete_tools(
            [{"role": "user", "content": "hi"}], [], budget=RunBudget()))
    assert str(caught.value) == "模型服务返回 HTTP 503"


# ---------------------------------------------------------------- 3. 额度判定挂 public


def test_the_quota_watch_is_set_from_the_resolved_source(llm_env, public_key, guest):
    """判据读 `resolved.api_key_source`，不重新发明：public 开、saved 关。"""
    resolved = store.resolve()
    assert resolved.api_key_source == store.SOURCE_PUBLIC
    generation_service.mark_quota_watch(resolved)
    assert generation_service.quota_watch_enabled() is True

    store.save(base_url=BASE, api_key=KEY, model=MODEL)
    resolved = store.resolve()
    assert resolved.api_key_source == store.SOURCE_SAVED
    generation_service.mark_quota_watch(resolved)
    assert generation_service.quota_watch_enabled() is False


OPENCODE_429_BODY = (
    '{"type":"error","error":{"type":"FreeUsageLimitError",'
    '"message":"Free usage limit reached."}}')


def test_the_daily_bucket_is_recognised_by_the_body_not_the_status():
    error = _quota_exhausted_error(SimpleNamespace(
        text=OPENCODE_429_BODY, headers={"retry-after": "68612"}))
    assert isinstance(error, FreeQuotaExhausted)
    assert error.retry_after == 68612
    assert "今日免费体验额度已用完" in str(error)


def test_a_plain_429_is_not_the_daily_bucket():
    assert _quota_exhausted_error(SimpleNamespace(
        text='{"error":{"message":"Upstream model provider is temporarily '
             'unavailable"}}', headers={})) is None


# ---------------------------------------------------------------- 4. 上限反推容量


def test_max_tokens_is_the_budget_clamped_by_the_cap(monkeypatch, llm_env, guest):
    """`_max_tokens()` = 预算与 cap 取小：规划的与实际发的必须同值。

    免费档的 16000 那道夹子删掉之后，这里就只剩 `MINDMAP_LLM_MAX_TOKENS`
    与服务端学习值这一层。
    """
    from app.agent.contracts import AgentRunRequest, RunBudget, RunContext
    from app.agent.tools import _max_tokens, _nodes_per_call

    def context() -> RunContext:
        return RunContext(request=AgentRunRequest(
            goal="做一张导图", intent="create",
            budget=RunBudget(max_model_calls=10, max_output_tokens=65536),
        ))

    assert _max_tokens(context()) == generation_service.max_tokens_cap()
    assert _nodes_per_call(context()) > 0

    monkeypatch.setenv(generation_service.MAX_TOKENS_ENV, "2000")
    generation_service.reset_learned_max_tokens()
    assert _max_tokens(context()) == 2000


# ---------------------------------------------------------------- 5. 先用免费额度

OWN_BASE = "https://mine.example/v1"
OWN_KEY = "sk-mine-0000"
OWN_MODEL = "my-own-model"


def test_the_preference_ignores_the_users_own_saved_config(llm_env, public_key, guest):
    """存着自己的密钥，但勾了"先用免费额度"：走公共配置，自己的四个值全不算。

    与"没密钥的人"走同一个 public 块，所以模型、深度模型、档位都是部署方那份——
    这不是"把来源改个名，值还用用户的"：公共密钥只认识部署方那台端点。
    """
    store.save(base_url="https://mine.example/v1", api_key="sk-mine-0000",
               model="my-own-model", deep_model="my-own-deep",
               reasoning_effort="high")
    store.save(prefer_free=True)

    resolved = store.resolve()
    assert resolved.api_key_source == store.SOURCE_PUBLIC
    assert resolved.api_key == "public-key-0000"
    assert resolved.base_url == BASE
    assert resolved.model == MODEL
    assert resolved.model_source == store.SOURCE_ENV
    # 档位跟用户自己走（与"没密钥的人"同一条规则）：它是用户的偏好，不是
    # 部署方的配置。这里钉住这一点，免得有人"顺手"把它也钉回去。
    assert resolved.reasoning_effort == "high"


def test_own_key_only_restores_the_users_config_for_this_request(
        llm_env, public_key, guest):
    """额度用完时的回落到不了库里：`own_key_only()` 只影响这一次请求。"""
    store.save(base_url="https://mine.example/v1", api_key="sk-mine-0000",
               model="my-own-model")
    store.save(prefer_free=True)
    assert store.resolve().api_key_source == store.SOURCE_PUBLIC

    with store.own_key_only():
        inside = store.resolve()
    assert inside.api_key_source == store.SOURCE_SAVED
    assert inside.api_key == "sk-mine-0000"
    assert inside.base_url == "https://mine.example/v1"
    assert inside.model == "my-own-model"
    # 退出上下文之后偏好照旧生效：回落是"这一次"的事。
    assert store.resolve().api_key_source == store.SOURCE_PUBLIC


def test_saving_a_key_turns_the_preference_off(guest, llm_env, public_key):
    """保存新密钥 = 一次明确的"我要用自己的配置"。

    后端强制，不靠前端：面板在免费档里禁用了密钥输入框，但接口是公开的，
    只靠界面保证等于没有保证。
    """
    store.save(base_url="https://mine.example/v1", api_key="sk-mine-0000",
               model="my-own-model")
    store.save(prefer_free=True)
    assert store.saved().prefer_free is True

    store.save(api_key="sk-mine-1111")
    assert store.saved().prefer_free is False
    assert store.resolve().api_key_source == store.SOURCE_SAVED


def test_the_preference_needs_an_available_free_tier(llm_env, guest):
    """没有公共密钥时偏好不生效：否则关掉开关也回不到一份能用的配置。"""
    store.save(base_url="https://mine.example/v1", api_key="sk-mine-0000",
               model="my-own-model")
    store.save(prefer_free=True)

    assert store.free_tier_available() is False
    resolved = store.resolve()
    assert resolved.api_key_source == store.SOURCE_SAVED
    assert resolved.api_key == "sk-mine-0000"


# ---------------------------------------------------------------- 6. 免费档换 DeepSeek

DEEPSEEK_BASE = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"


@pytest.fixture
def deepseek_env(monkeypatch):
    """公共免费档换成 DeepSeek 官方之后的部署方那份（地址 + 模型 + 部署方 key）。"""
    monkeypatch.setenv("MINDMAP_LLM_BASE_URL", DEEPSEEK_BASE)
    monkeypatch.setenv("MINDMAP_LLM_API_KEY", "deploy-key-0000")
    monkeypatch.setenv("MINDMAP_LLM_MODEL", DEEPSEEK_MODEL)
    yield


def test_the_free_tier_follows_the_users_thinking_switch(deepseek_env, public_key, guest):
    """公共档是 DeepSeek 时，思考强度**跟随用户自己那个开关**，不再钉死。

    这是交接单 ④ 的产品口径：面板存什么就原样带出去，**不在 `resolve()` 里
    翻译**。`off` 落到 DeepSeek 上会先被 400 拒一次、再由请求边界换成 `none`
    （见 `test_effort_fallback.py`）；把翻译放回这里，面板就会回读到用户没
    选过的词，而「深度思考」按钮只认 `off` —— 那是本次修的 P0。
    """
    store.save(reasoning_effort="off")
    assert store.resolve().api_key_source == store.SOURCE_PUBLIC
    assert store.resolve().reasoning_effort == "off"

    store.save(reasoning_effort="low")
    assert store.resolve().reasoning_effort == "low"


def test_the_free_tier_defaults_to_low_when_the_user_never_chose(deepseek_env, public_key, guest):
    """没挑过档位 = 默认开（`low`），与 ChatDock「未设置也算开」同一句话。"""
    resolved = store.resolve()
    assert resolved.reasoning_effort == "low"


@pytest.mark.parametrize("stored", ["off", "minimal", "medium", "xhigh", "max", "none"])
def test_the_free_tier_returns_the_panel_word_verbatim(
        deepseek_env, public_key, guest, stored):
    """面板存什么就回什么——方言映射是请求边界的事，不是这里的事。

    早先这里有一张 `_DEEPSEEK_EFFORT_ALIASES`，把 `off` 翻成 `none`。它的代价
    是面板回读 `none`、前端只认 `off`，于是免费档下那颗按钮恒亮（P0）。
    """
    store.save(reasoning_effort=stored,
               effort_options=["off", "minimal", "low", "medium", "high", "xhigh", "max", "none"])
    assert store.resolve().reasoning_effort == stored


def test_the_free_tiers_deep_thinking_never_changes_the_model(
        monkeypatch, deepseek_env, public_key, guest):
    """免费档的「深度思考」**不改模型**：只有 `deepseek-flash` 在免费额度里。

    不改的话 `_model_for` 的方言兜底会切到 `deepseek-reasoner`——一个不在免费
    档里的模型名，等于偷偷换口径发请求。
    """
    store.save(reasoning_effort="low")
    resolved = store.resolve()
    assert resolved.deep_model == DEEPSEEK_MODEL
    assert resolved.deep_model_source == resolved.model_source
    assert store.deep_override() == (DEEPSEEK_MODEL, resolved.model_source)
    assert generation_service._model_for(
        DEEPSEEK_BASE, resolved.model, True) == DEEPSEEK_MODEL


def test_a_paid_user_keeps_his_own_effort_even_on_the_deepseek_endpoint(
        deepseek_env, guest):
    """付费路径一个字都不动：档位原样存、原样发（③ 在请求边界才做方言映射）。"""
    store.save(base_url=DEEPSEEK_BASE, api_key="sk-mine-0000",
               model=DEEPSEEK_MODEL, reasoning_effort="off")
    resolved = store.resolve()
    assert resolved.api_key_source == store.SOURCE_SAVED
    assert resolved.reasoning_effort == "off"


# ---------------------------------------------------------------- 替身


class _FakeStream:
    def __init__(self, status_code: int, body: bytes = b"",
                 headers: dict | None = None) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        # 与真 httpx 的差别：真流式响应在读之前 `.text` 会抛 ResponseNotRead，
        # 这里直接给个值——`_read_whole`/`_read_stream` 都会在判额度前 `aread()`，
        # 而那条路径在本类上没有副作用。
        self.text = body.decode("utf-8", "replace") if body else ""

    async def aread(self) -> bytes:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.com")
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=request,
                response=httpx.Response(self.status_code, request=request),
            )

    async def aiter_bytes(self):
        yield self._body


class _FakeClient:
    def __init__(self, statuses: list[int], bodies: list[bytes],
                 headers: list[dict] | None = None) -> None:
        self.statuses = statuses
        self.bodies = bodies
        self.headers = headers or [{}] * len(statuses)
        self.bodies_sent: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, method, url, *, content, headers):
        import json

        self.bodies_sent.append(json.loads(content))
        index = min(len(self.bodies_sent) - 1, len(self.statuses) - 1)
        stream = _FakeStream(self.statuses[index], self.bodies[index],
                             self.headers[index])

        class _Ctx:
            async def __aenter__(self_inner):
                return stream

            async def __aexit__(self_inner, *exc):
                return False

        return _Ctx()


def _completion_body(model: str) -> bytes:
    import json

    return json.dumps({
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": "{}"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }).encode()
