"""翻译的 HTTP 面：五条路径、两档权限、以及"读共享 / 写要 `write`"这条判据。

为什么这一层要单独测：`translate` 的权限不经过 `repository.update_map`，它走的是
`repository.may_write`——**同一份判据的另一个薄封装**。而"第二份判据"的典型失效
形态是两处慢慢分叉（能改译文但改不了标题，或者反过来），那种错在函数级用例里看不
出来，只有走一遍 HTTP 才看得见 200 与 403 的差别。

另一件必须在这里钉的事：**`GET` 不判归属**。与 `GET /api/mindmaps/{id}` 同口径
（`mindmaps/router.py` 那段"列表是陈列、寻址是"我知道这个 id""）——译文是这张图的
另一种读法，比单图读更严会造出"我能读整张图，却读不了它的英文"这第二种语义。
"""
from __future__ import annotations

import asyncio
import json

from app.main import app
from app.translate import service
from conftest import guest_client, user_client


def _tree(*labels: str) -> dict:
    return {"title": "图",
            "root": {"id": "r", "label": "服务器扩容",
                     "children": [{"id": f"n{index}", "label": label, "children": []}
                                  for index, label in enumerate(labels)]}}


def _create(client, *labels: str) -> str:
    response = client.post("/api/mindmaps", json={"content": _tree(*labels)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


class _FakeChat:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, system: str, user: str, **_kwargs) -> dict:
        self.calls += 1
        payload = json.loads(user.split("\n\n")[-1])
        return {"items": [{"id": item["id"], "label": "EN::" + item["label"],
                           "detail": None} for item in payload["items"]]}


def _fake_chat(monkeypatch) -> _FakeChat:
    fake = _FakeChat()
    monkeypatch.setattr(service, "chat_async", fake)
    return fake


def test_languages_endpoint_lists_every_node():
    """检测是**看得见**的：翻译之前先看一眼"这条被当成了什么语言"。"""
    with user_client() as client:
        map_id = _create(client, "服务器扩容", "Node.js")
        response = client.get(f"/api/mindmaps/{map_id}/languages")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["node_id"] for item in body] == ["r", "n0", "n1"]
    assert body[1]["lang"] == "zh"
    assert body[1]["alternatives"] == ["ja"], "纯汉字那一档必须承认日语这个可能"
    assert body[2]["confidence"] < 0.55, "`Node.js` 不许被判成可信的英语"


def test_unknown_map_is_404_on_every_path():
    with user_client() as client:
        assert client.get("/api/mindmaps/nope/languages").status_code == 404
        assert client.get("/api/mindmaps/nope/translations?lang=en").status_code == 404
        assert client.post("/api/mindmaps/nope/translations",
                           json={"lang": "en"}).status_code == 404
        assert client.get("/api/mindmaps/nope/glossary?lang=en").status_code == 404
        assert client.put("/api/mindmaps/nope/glossary",
                          json={"lang": "en", "terms": []}).status_code == 404


def test_reading_shared_write_needs_write(monkeypatch):
    """别人的图：能读（与单图读同口径），改不动（403 而不是 404）。"""
    _fake_chat(monkeypatch)
    with user_client() as owner:
        map_id = _create(owner, "甲")
    with guest_client() as stranger:
        assert stranger.get(f"/api/mindmaps/{map_id}/languages").status_code == 200
        assert stranger.get(f"/api/mindmaps/{map_id}/translations?lang=en").status_code == 200
        write = stranger.post(f"/api/mindmaps/{map_id}/translations", json={"lang": "en"})
        glossary = stranger.put(f"/api/mindmaps/{map_id}/glossary",
                                json={"lang": "en", "terms": []})
    assert write.status_code == 403, write.text
    assert write.json()["code"] == "map_forbidden"
    assert glossary.status_code == 403
    assert glossary.json()["code"] == "map_forbidden"


def test_translate_then_read(monkeypatch):
    _fake_chat(monkeypatch)
    with user_client() as client:
        map_id = _create(client, "缓存命中率")
        report = client.post(f"/api/mindmaps/{map_id}/translations", json={"lang": "en"})
        assert report.status_code == 200, report.text
        assert report.json()["translated"] == 2
        assert report.json()["lang_label"] == "英语"
        view = client.get(f"/api/mindmaps/{map_id}/translations?lang=en")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["map_version"] == 1
    assert (body["total"], body["translated"], body["stale"], body["missing"]) == (2, 2, 0, 0)
    labels = {item["node_id"]: item["label"] for item in body["nodes"]}
    assert labels["n0"] == "EN::缓存命中率"
    assert labels["r"] == "EN::服务器扩容"


def test_translate_rejects_unknown_language():
    """目标语言是白名单。自由字符串会让 `zh-CN` / `zh_CN` / `zh` 在库里分裂成三行
    互不相认的译文，而术语表按语言建键——语言键一散，术语表跟着散。"""
    with user_client() as client:
        map_id = _create(client, "甲")
        response = client.post(f"/api/mindmaps/{map_id}/translations",
                               json={"lang": "zh-CN"})
    assert response.status_code == 422


def test_glossary_round_trip():
    with user_client() as client:
        map_id = _create(client, "甲")
        put = client.put(f"/api/mindmaps/{map_id}/glossary", json={
            "lang": "en",
            "terms": [{"source_term": "思维导图", "target_term": "mind map"},
                      {"source_term": "节点", "target_term": "node",
                       "note": "不要译成 point"}]})
        assert put.status_code == 200, put.text
        assert len(put.json()["terms"]) == 2
        got = client.get(f"/api/mindmaps/{map_id}/glossary?lang=en")
        assert got.status_code == 200
        assert {term["source_term"] for term in got.json()["terms"]} == {"思维导图", "节点"}
        cleared = client.put(f"/api/mindmaps/{map_id}/glossary",
                             json={"lang": "en", "terms": []})
    assert cleared.json()["terms"] == [], "空列表是合法请求：等于清空"


def test_glossary_dedupes_by_source_term():
    """同一个源词两个译法：保留第一条。硬拒会让"手滑加了一行"整份请求 422，
    而那时用户刚整理好的整张术语表会一起丢掉。"""
    with user_client() as client:
        map_id = _create(client, "甲")
        response = client.put(f"/api/mindmaps/{map_id}/glossary", json={
            "lang": "en",
            "terms": [{"source_term": "节点", "target_term": "node"},
                      {"source_term": "节点", "target_term": "point"}]})
    assert response.status_code == 200
    assert response.json()["terms"] == [
        {"source_term": "节点", "target_term": "node", "note": None}]


def test_paths_are_in_the_openapi_snapshot():
    """新增路径必须进快照：`frontend/src/api/schema.d.ts` 由它生成，而 CI 用
    `git diff --exit-code` 钉着那份生成结果。"""
    paths = app.openapi()["paths"]
    for path in ("/api/mindmaps/{map_id}/languages",
                 "/api/mindmaps/{map_id}/translations",
                 "/api/mindmaps/{map_id}/translations/stream",
                 "/api/mindmaps/{map_id}/glossary"):
        assert path in paths, f"{path} 不在 openapi 里"


def test_service_call_is_awaited_not_blocking():
    """`service.translate_map` 必须是协程：一次翻译几十秒，跑在同步函数里会占住线程池，
    而线程池与生成本身共享——"有人翻译"不该让"别人生成不动"。"""
    assert asyncio.iscoroutinefunction(service.translate_map)
