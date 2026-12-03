"""流式翻译（`POST …/translations/stream`）：帧序列、累计数、以及权限在开流之前判。

## 这一层为什么必须单独测

流式那条路的失效形态全都**不在 HTTP 状态码上**：权限判晚了，用户看到的是"正在翻译"
而不是 403；`done` 帧里的 `stale` / `missing` 忘了回，前端就只能拿"我收到了几条"去
减，而那正好是"读时算"这条性质被前端重新实现一遍；`seq` 不递增，重连与去重就都没了
判据。这些在函数级用例里一条都看不出来——只有按帧读一遍整条流才看得见。

`total` 与 `considered` 分开报也钉在这里：一张已经译完的图再点一次翻译，
`considered` 是 0 而 `total` 是 121。进度条的分母必须是前者，否则它永远到不了 100%。
"""
from __future__ import annotations

import json

from app.translate import service
from conftest import guest_client, user_client


def _tree(*labels: str, detail: str | None = None) -> dict:
    return {"title": "图",
            "root": {"id": "r", "label": "服务器扩容",
                     "children": [{"id": f"n{index}", "label": label, "detail": detail,
                                   "children": []}
                                  for index, label in enumerate(labels)]}}


def _create(client, *labels: str, detail: str | None = None) -> str:
    response = client.post("/api/mindmaps", json={"content": _tree(*labels, detail=detail)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


class _FakeChat:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, system: str, user: str, **_kwargs) -> dict:
        self.calls += 1
        payload = json.loads(user.split("\n\n")[-1])
        return {"items": [{"id": item["id"], "label": "EN::" + item["label"],
                           "detail": None if item["detail"] is None else "EN::" + item["detail"]}
                          for item in payload["items"]]}


def _fake_chat(monkeypatch) -> _FakeChat:
    fake = _FakeChat()
    monkeypatch.setattr(service, "chat_async", fake)
    return fake


def _frames(text: str) -> list[dict]:
    """按 `\\n\\n` 切帧，取 `data: ` 那行的 JSON。**与前端 `readSse` 同一套判据。**"""
    out: list[dict] = []
    for chunk in text.split("\n\n"):
        line = next((part for part in chunk.split("\n") if part.startswith("data: ")), None)
        if line is None:
            continue
        out.append(json.loads(line[6:]))
    return out


def _stream(client, map_id: str, **body) -> list[dict]:
    response = client.post(f"/api/mindmaps/{map_id}/translations/stream",
                           json={"lang": "en", **body})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return _frames(response.text)


def test_frames_are_start_then_batches_then_done(monkeypatch):
    _fake_chat(monkeypatch)
    with user_client() as client:
        map_id = _create(client, "缓存命中率")
        frames = _stream(client, map_id)
    assert [frame["type"] for frame in frames] == ["start", "batch", "done"]
    assert [frame["seq"] for frame in frames] == [1, 2, 3], "seq 严格递增（重连与去重的判据）"
    start, batch, done = frames
    assert (start["total"], start["considered"], start["skipped"]) == (2, 2, 0)
    assert [item["node_id"] for item in batch["items"]] == ["r", "n0"]
    assert batch["items"][0]["label"] == "EN::服务器扩容"
    assert (batch["done"], batch["considered"]) == (2, 2)
    assert done["report"]["translated"] == 2
    assert (done["stale"], done["missing"], done["done"]) == (0, 0, 2)


def test_a_long_map_streams_one_frame_per_batch(monkeypatch):
    """按字数切出来的每一批各推一帧：12 条 × 400 字正文切出 3 批（见 `split_batches`）。"""
    _fake_chat(monkeypatch)
    with user_client() as client:
        map_id = _create(client, *[f"标题{index}" for index in range(11)], detail="字" * 400)
        frames = _stream(client, map_id)
    batches = [frame for frame in frames if frame["type"] == "batch"]
    assert len(batches) > 1, "长正文不许挤成一批（那正是撞上限被硬切的那一堵墙）"
    running = 0
    for frame in batches:
        running += len(frame["items"])
        assert frame["done"] == running, "done 是累计数，逐帧单调涨"
    assert running == 12, "条条不重不漏"
    assert frames[-1]["type"] == "done" and frames[-1]["done"] == 12


def test_second_run_has_nothing_to_do_but_still_streams(monkeypatch):
    """幂等：第二次点翻译 `considered` 是 0（分母不是 `total`），流仍然要正常收尾。"""
    _fake_chat(monkeypatch)
    with user_client() as client:
        map_id = _create(client, "缓存命中率")
        _stream(client, map_id)
        again = _stream(client, map_id)
    assert [frame["type"] for frame in again] == ["start", "done"]
    assert (again[0]["total"], again[0]["considered"], again[0]["skipped"]) == (2, 2, 2)
    assert again[-1]["done"] == 0


def test_done_frame_carries_the_read_time_numbers(monkeypatch):
    """`stale` 是读时算的，只有后端答得出来——所以 `done` 帧必须带它。

    构造：一条译文的源文案后来被改了，而这一轮只重译另一条。于是流结束时那条仍然是
    stale，而前端手里没有任何办法自己算出这个 1。
    """
    _fake_chat(monkeypatch)
    with user_client() as client:
        map_id = _create(client, "旧标题", "不动的那条")
        _stream(client, map_id)
        record = client.get(f"/api/mindmaps/{map_id}").json()
        changed = _tree("新标题", "不动的那条")
        assert client.put(f"/api/mindmaps/{map_id}",
                          json={"content": changed,
                                "version": record["version"]}).status_code == 200
        frames = _stream(client, map_id, node_ids=["r"])
    done = frames[-1]
    assert done["type"] == "done"
    assert done["stale"] == 1, "n0 的源文案改了、而这一轮没译它"
    assert done["missing"] == 0


def test_a_failed_batch_still_ends_the_stream_with_a_done_frame(monkeypatch):
    """一批失败不等于整条流失败：`done` 照推，`report.failures` 说得清是哪几条。

    界面上这表现为"进度停在 1/3 并给出原因"，而不是"转圈到超时"。
    """
    calls: list[int] = []

    async def flaky(system: str, user: str, **_kwargs) -> dict:
        calls.append(1)
        payload = json.loads(user.split("\n\n")[-1])
        if any(item["id"] == "n0" for item in payload["items"]):
            raise service.GenerationError("上游 503")
        return {"items": [{"id": item["id"], "label": "EN::" + item["label"], "detail": None}
                          for item in payload["items"]]}

    monkeypatch.setattr(service, "chat_async", flaky)
    monkeypatch.setattr(service, "BATCH_MAX_ITEMS", 1)
    with user_client() as client:
        map_id = _create(client, "甲")
        frames = _stream(client, map_id)
    done = frames[-1]
    assert done["type"] == "done"
    assert done["done"] == 1, "r 译成了，n0 折半到一条仍失败"
    assert done["report"]["failures"][0]["node_ids"] == ["n0"]
    assert done["missing"] == 1


def test_permission_is_judged_before_the_stream_starts(monkeypatch):
    """403 必须在开流之前抛：SSE 一旦开始，状态码就固定是 200 了。"""
    _fake_chat(monkeypatch)
    with user_client() as owner:
        map_id = _create(owner, "甲")
    with guest_client() as stranger:
        response = stranger.post(f"/api/mindmaps/{map_id}/translations/stream",
                                 json={"lang": "en"})
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "map_forbidden"


def test_unknown_map_is_404_before_the_stream(monkeypatch):
    _fake_chat(monkeypatch)
    with user_client() as client:
        response = client.post("/api/mindmaps/nope/translations/stream", json={"lang": "en"})
    assert response.status_code == 404


def test_frames_match_the_contract(monkeypatch):
    """契约是这一条流唯一能被前端读懂的原因，把它的形状钉在这里。"""
    from app.contracts.translate import TranslateFrame

    _fake_chat(monkeypatch)
    with user_client() as client:
        map_id = _create(client, "甲")
        frames = _stream(client, map_id)
    for payload in frames:
        model = TranslateFrame.model_validate(payload)
        assert model.type in ("start", "batch", "done", "error")
