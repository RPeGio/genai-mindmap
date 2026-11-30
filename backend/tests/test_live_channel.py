"""协作五环第 ⑤ 环：**常驻通道**（`GET /api/mindmaps/{id}/events`）。

## 判据（`docs/SCOPE.md` §3.1.2 那一条的产品侧）

    我改了，他不用刷新就能看到。

## 为什么这里的"基线"与第 ③ 环的形状不同

第 ③ 环的基线是一次**数值**读数（能合 0/20）。这一环的基线是一条**语义**事实：
B 手上那份不会自己变。所以第一个用例 `test_without_the_channel_the_copy_never_moves`
不测通道，它测"读一次就固定"——`GET` 返回的是那一刻的快照，服务端随后再变也不会
回头改它。把它留下来，是因为它是这一环**唯一**能证明"通道解决了什么"的对照：
同一个动作（A 保存），有通道时 B 的画布变了，没有通道时它一直是旧的。

## 为什么不用真长连接

`starlette` 的 `TestClient` 会把 ASGI 响应体**收集完**才返回——一条永不结束的 SSE
在它那里会一直等下去（本机实测：`iter_lines()` 一帧都读不到，线程不退出）。CI 上
真开 WebSocket / 长连接的另一条风险是端口与超时，这次不赌。

所以这里**直接驱动 ASGI 栈**（`_SseStream`）：自己造 scope、自己收 `http.response.body`
的每一块。它走的仍然是完整的那条链（中间件 → 门禁 → 路由 → `StreamingResponse`），
只是没有 socket；副作用是我们能精确断言帧，也能在一条流活着的时候从另一个线程发保存。

## 读数（本机，`pytest tests/test_live_channel.py -q -s`）

    A 保存 → B 的流里出现该帧：见 `test_a_save_reaches_the_other_client` 打印的
    `推送到达耗时`。它不是网络延迟（这条链上没有 socket），而是**广播路径**的耗时：
    `publish` → `call_soon_threadsafe` → 订阅者的 loop → 生成器 yield → ASGI send。
"""
from __future__ import annotations

import asyncio
import json
import queue
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.mindmaps import channel
from app.mindmaps import repository
# `conftest.py` 与本文件同目录，pytest 的 `rootdir` 把它放进 `sys.path` 首位，所以
# 这里按裸模块名导入（与 `tests/test_alias_preview.py` 同一种写法）。写成
# `tests.conftest` 会撞到 site-packages 里一个同名的 `tests` 包。
from conftest import guest_client, user_client


def _content(title: str = "共享的图") -> dict:
    return {
        "title": title,
        "root": {
            "id": "r",
            "label": title,
            "children": [
                {"id": "b1", "label": "分支一", "children": []},
                {"id": "b2", "label": "分支二", "children": []},
            ],
        },
    }


def _tree_with(label: str) -> dict:
    """一棵只改过根标题的树：保存它只需要一个合法的 `MindMapContent`。"""
    content = _content()
    content["root"]["label"] = label
    content["title"] = label
    return content


# ---------------------------------------------------------------- ASGI 直驱
class _SseStream:
    """在独立线程里跑 `app(scope, send, receive)`，把 body 的每一块收集进队列。

    `close()` 之后的最坏等待是一个 `HEARTBEAT_SECONDS`（生成器只在 yield 之间才看
    得到断开），所以 `_drive` 里那个 `watch` 小任务专门用来把 stop 变成
    `http.disconnect`——没有它，一次 `close()` 会白等十秒。
    """

    def __init__(self, path: str, cookies: dict[str, str] | None = None) -> None:
        self.path = path
        self.cookies = cookies or {}
        self.chunks: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._drive, daemon=True)
        self._buffer = ""
        self._error: str | None = None

    # -- 生命周期 --------------------------------------------------------
    def __enter__(self) -> "_SseStream":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        assert not self._thread.is_alive(), "SSE 流没有在 5 秒内结束（生成器没看到断开？）"

    @property
    def error(self) -> str | None:
        return self._error

    def _drive(self) -> None:
        async def run() -> None:
            disconnected = asyncio.Event()

            async def watch() -> None:
                while not self._stop.is_set():
                    await asyncio.sleep(0.01)
                disconnected.set()

            async def receive() -> dict:
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message: dict) -> None:
                if message["type"] == "http.response.body":
                    body = message.get("body") or b""
                    if body:
                        self.chunks.put(body.decode("utf-8", "replace"))

            watcher = asyncio.create_task(watch())
            headers = [(b"host", b"testserver")]
            if self.cookies:
                joined = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
                headers.append((b"cookie", joined.encode()))
            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": self.path,
                "raw_path": self.path.encode(),
                "query_string": b"",
                "root_path": "",
                "headers": headers,
                "client": ("127.0.0.1", 43210),
                "server": ("testserver", 80),
            }
            try:
                await app(scope, receive, send)
            finally:
                watcher.cancel()

        try:
            asyncio.run(run())
        except BaseException as exc:  # noqa: BLE001 - 线程里的异常要靠读侧断言暴露
            self._error = repr(exc)
            raise

    # -- 读 --------------------------------------------------------------
    def read_until(self, predicate: Callable[[str], bool], timeout: float = 5.0) -> str:
        """读到 `predicate(buffer)` 为真为止，返回累积的 body 文本。"""
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if predicate(self._buffer):
                return self._buffer
            try:
                self._buffer += self.chunks.get(timeout=0.02)
            except queue.Empty:
                if self._error:
                    pytest.fail(f"SSE 流在线程里炸了：{self._error}")
        return self._buffer

    def frames(self) -> list[dict]:
        """已经收到的 `data:` 帧（解析成对象）。心跳是 SSE 注释，不会出现在这里。"""
        found = []
        for line in self._buffer.splitlines():
            if not line.startswith("data: "):
                continue
            found.append(json.loads(line[6:]))
        return found


def _has_version(version: int) -> Callable[[str], bool]:
    return lambda buffer: f'"version": {version}' in buffer or f'"version":{version}' in buffer


def _cookies(client: TestClient) -> dict[str, str]:
    return {name: value for name, value in client.cookies.items()}


# ---------------------------------------------------------------- 造数据
def _make_map(client: TestClient, title: str = "共享的图") -> dict:
    response = client.post("/api/mindmaps", json={"content": _content(title)})
    assert response.status_code == 201, response.text
    return response.json()


def _save(client: TestClient, map_id: str, version: int, label: str) -> dict:
    response = client.put(f"/api/mindmaps/{map_id}",
                          json={"version": version, "content": _tree_with(label)})
    assert response.status_code == 200, response.text
    return response.json()


def _wait_subscribers(map_id: str, count: int = 1, timeout: float = 5.0) -> None:
    """等订阅真的挂上，再发保存。

    不等的话用例会偶发失败在"帧还没来的及订阅"上，而那种红看起来像广播坏了——它是
    测试自己抢跑。判据是 `channel.subscriber_count`（生产代码里 `attach` / `changes`
    都在用它记日志）。
    """
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if channel.subscriber_count(map_id) >= count:
            return
        time.sleep(0.01)
    pytest.fail(f"订阅没有挂上：map_id={map_id} 期望 {count} 条，实际 "
                f"{channel.subscriber_count(map_id)}")


# ---------------------------------------------------------------- 基线
def test_without_the_channel_the_copy_never_moves():
    """**基线**：没有任何通道时，B 手上那份是死的一张照片。

    这不是在测"通道没做"，是在钉"通道解决的是什么"：`GET` 返回的是那一刻的快照，
    A 之后再怎么保存，B 已经拿到的那份 JSON 不会变。
    """
    a = user_client()
    b = guest_client()
    created = _make_map(a)
    map_id, base = created["id"], created["version"]

    seen_by_b = b.get(f"/api/mindmaps/{map_id}").json()
    assert seen_by_b["version"] == base

    _save(a, map_id, base, "A 改的")

    # B 手上那份还是 base：这就是"要刷新"的定义（用户按住 F5 之前什么都没变）。
    assert seen_by_b["version"] == base
    assert seen_by_b["content"]["root"]["label"] == "共享的图"
    # 而服务端已经变了——差的那一版就是通道要送的那一条消息。
    assert b.get(f"/api/mindmaps/{map_id}").json()["version"] == base + 1


# ---------------------------------------------------------------- 通道
def test_the_first_frame_is_hello_with_the_current_version():
    """第一帧是 `hello`，带订阅那一刻的版本。

    它是断线恢复的全部机制（前置条件第 5 条）：客户端拿它与自己那份比，落后就拉一次。
    没有这一帧，重连之后客户端只能靠"等下一次保存"，而那可能是几小时之后。
    """
    a = user_client()
    created = _make_map(a)
    map_id = created["id"]
    _save(a, map_id, created["version"], "存过一次")

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(a)) as stream:
        buffer = stream.read_until(_has_version(2))
        assert stream.error is None, stream.error
        frames = stream.frames()

    assert frames, buffer
    assert frames[0] == {"map_id": map_id, "version": 2, "kind": "hello"}


def test_a_save_reaches_the_other_client():
    """**这一环的判据**：A 保存，B 的流里立刻出现那一帧，B 不用刷新就看到了变化。

    打印的"推送到达耗时"是本机的广播路径耗时（`publish` → 订阅者的 loop → ASGI
    send），不含网络——这条链上根本没有 socket。
    """
    a = user_client()
    b = guest_client()
    created = _make_map(a)
    map_id, base = created["id"], created["version"]

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(b)) as stream:
        stream.read_until(_has_version(base))  # hello
        _wait_subscribers(map_id)

        started = time.perf_counter()
        saved = _save(a, map_id, base, "A 改的")
        expected = saved["version"]
        saved_at = time.perf_counter()
        buffer = stream.read_until(_has_version(expected))
        arrived_at = time.perf_counter()

        assert stream.error is None, stream.error
        frames = stream.frames()

    kinds = [(frame["kind"], frame["version"]) for frame in frames]
    assert ("saved", expected) in kinds, buffer
    assert expected == base + 1

    # 用户感知的那一整段：收到帧之后客户端还要再拉一次内容（前端 `syncFromChannel`）。
    refetch_started = time.perf_counter()
    fresh = b.get(f"/api/mindmaps/{map_id}").json()
    refetch_ms = (time.perf_counter() - refetch_started) * 1000
    assert fresh["version"] == expected
    end_to_end = (arrived_at - started) * 1000 + refetch_ms
    # 三段分开报：保存本身、广播、以及"画布真的变成新的"那一段（含一次 GET）。
    print(f"PUT 往返 {(saved_at - started) * 1000:.1f} ms；"
          f"保存落库 → B 收到推送 {(arrived_at - saved_at) * 1_000_000:.0f} µs；"
          f"保存 → B 拉到新内容 {end_to_end:.1f} ms（其中 refetch {refetch_ms:.1f} ms）")


def test_the_frame_only_carries_a_version_not_the_content():
    """帧里没有 `content`：**广播一句话，客户端自己拉**。

    这不是省带宽，是不制造第二个内容真相（`contracts/live.py` 的理由）。钉住它可以
    防止某天有人"顺手"把树塞进帧里——那会让两条通道各有一份内容，而它们迟早不等值。
    """
    a = user_client()
    created = _make_map(a)
    map_id, base = created["id"], created["version"]

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(a)) as stream:
        stream.read_until(_has_version(base))
        _wait_subscribers(map_id)
        _save(a, map_id, base, "改过")
        stream.read_until(_has_version(base + 1))
        frames = stream.frames()

    for frame in frames:
        assert set(frame) == {"map_id", "version", "kind"}, frame


def test_two_maps_do_not_leak_into_each_other():
    """房间按图分：改另一张图不会在这个图上冒出帧。

    没有这条，唯一能发现的时机是"用户看到一张跟自己无关的图被判定为过期"，而那时
    前端会去拉一次**当前这张**（它没变），于是表现为"什么都没发生"——静默的错。
    """
    a = user_client()
    created = _make_map(a, "图一")
    other = _make_map(a, "图二")
    map_id, base = created["id"], created["version"]

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(a)) as stream:
        stream.read_until(_has_version(base))
        _wait_subscribers(map_id)
        _save(a, other["id"], other["version"], "改的是图二")

        # 给足时间让"错误的广播"有机会出现，再确认它没出现。
        time.sleep(0.2)
        assert stream.frames() == [{"map_id": map_id, "version": base, "kind": "hello"}]


def test_reconnect_catches_up_through_hello():
    """断线重连：**关掉再打开，能补上它错过的**。

    B 断开期间 A 存了两次（版本 1 → 3）。B 重连拿到的 `hello.version` 是 3，与自己
    手上那份（1）一比就知道落后了，于是拉一次——这就是前置条件第 5 条的全部机制，
    不需要 `since` 参数，也不需要状态向量。
    """
    a = user_client()
    b = guest_client()
    created = _make_map(a)
    map_id, base = created["id"], created["version"]

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(b)) as first:
        first.read_until(_has_version(base))
        local_version = first.frames()[0]["version"]
    assert local_version == base

    # 断开期间对方存了两次。
    _save(a, map_id, base, "断线期间第一次")
    latest = _save(a, map_id, base + 1, "断线期间第二次")["version"]
    assert latest == base + 2

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(b)) as second:
        second.read_until(_has_version(latest))
        hello = second.frames()[0]

    assert hello["kind"] == "hello"
    assert hello["version"] == latest > local_version
    # 落后的那两版由这一次 `GET` 补齐（客户端拿到 hello 之后做的事）。
    assert b.get(f"/api/mindmaps/{map_id}").json()["version"] == latest


def test_delete_closes_the_stream():
    """删掉这张图 → 一条 `deleted` 帧，然后服务端自己结束这条流。

    不结束的话，那条连接会一直挂着一张**已经不存在的图**，而客户端下一次保存拿到
    404，看起来像"保存坏了"。
    """
    a = user_client()
    created = _make_map(a)
    map_id, base = created["id"], created["version"]

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(a)) as stream:
        stream.read_until(_has_version(base))
        _wait_subscribers(map_id)
        assert a.delete(f"/api/mindmaps/{map_id}").status_code == 204
        stream.read_until(lambda buffer: '"kind": "deleted"' in buffer)

    frames = stream.frames()
    assert frames[-1] == {"map_id": map_id, "version": 0, "kind": "deleted"}
    # 生成器收尾时把 slot 摘掉（否则房间会一直占着一个位置，最后表现为"新连接打不开"）。
    assert channel.subscriber_count(map_id) == 0


def test_heartbeat_keeps_the_connection_alive(monkeypatch):
    """空转时定期发心跳。`proxy_read_timeout` 计的是**两次读之间**的间隔，所以一条
    什么都不说的连接会被 nginx 以 504 掐掉，而它其实是健康的。
    """
    monkeypatch.setattr(channel, "HEARTBEAT_SECONDS", 0.05)
    a = user_client()
    created = _make_map(a)
    map_id = created["id"]

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(a)) as stream:
        buffer = stream.read_until(lambda text: text.count(": ping") >= 2, timeout=5)

    assert buffer.count(": ping") >= 2, buffer
    # 心跳是 SSE 注释，不进 `data:` 帧：任何只认 `data:` 的解析器都会忽略它。
    assert [frame["kind"] for frame in stream.frames()] == ["hello"]


# ---------------------------------------------------------------- 拒绝的三种
def test_anonymous_cannot_subscribe():
    """通道也要身份：门禁在中间件那一层就挡住了（与其它 `/api/` 路径同一条规矩）。

    这条钉的是"新加的端点没有绕开门禁"——绕过它的形态是"匿名可以挂一条常驻连接",
    而那种连接不消耗请求配额，只会消耗内存。
    """
    owner = user_client()
    created = _make_map(owner)
    anonymous = TestClient(app)
    response = anonymous.get(f"/api/mindmaps/{created['id']}/events")
    assert response.status_code == 401, response.text
    assert response.json()["code"] == "auth_required"


def test_a_guest_can_subscribe_to_someone_elses_map():
    """**游客订得到别人的图**：读得到的人必须订得到。

    2026-12 关掉的是游客的**写**（403 `guest_cannot_save`，见
    `app/mindmaps/router.py::_refuse_guest`），读没动。通道这一侧如果跟着收口，
    表现就是"我能 `GET` 这张图，却看不到它变了"——那是第二种语义，而它没有对应的
    产品含义（通道推出去的只有一个版本号，严格少于一次 `GET`）。
    """
    owner = user_client()
    created = _make_map(owner)
    map_id = created["id"]
    viewer = guest_client()

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(viewer)) as stream:
        stream.read_until(_has_version(created["version"]))
        assert [frame["kind"] for frame in stream.frames()] == ["hello"]


def test_subscribing_to_a_missing_map_is_404():
    a = user_client()
    response = a.get("/api/mindmaps/does-not-exist/events")
    assert response.status_code == 404


def test_subscriber_limit_refuses_with_429(monkeypatch):
    """超限**拒绝新订阅**（429），不顶掉老连接。

    顶掉会让一个本来正常的客户端莫名断线，而"莫名断线"比"打不开实时"更难解释。
    429 是可重试的（对方关掉一个标签页就腾出位置），所以它不能与 404 混成一档。
    """
    monkeypatch.setattr(channel, "MAX_SUBSCRIBERS_PER_MAP", 1)
    a = user_client()
    created = _make_map(a)
    map_id = created["id"]

    with _SseStream(f"/api/mindmaps/{map_id}/events", _cookies(a)) as stream:
        stream.read_until(_has_version(created["version"]))
        _wait_subscribers(map_id)
        response = a.get(f"/api/mindmaps/{map_id}/events")
        assert response.status_code == 429, response.text
        assert response.json()["code"] == "live_too_many"


# ---------------------------------------------------------------- 广播路径本身
def test_publish_never_waits_for_a_slow_client():
    """一个读得慢的订阅者不会让保存变慢：容量 1 的队列，满了丢最旧的。

    语义上无损（帧里是绝对版本号），工程上是"保存的耗时与订阅者快慢解耦"。
    这条用例直接对着 `channel` 测：连发 50 帧而不消费，`publish` 必须都是毫秒级返回。
    """
    map_id = "slow-client-map"

    async def scenario() -> float:
        slot = channel.attach(map_id)
        assert slot is not None
        started = time.perf_counter()
        for version in range(1, 51):
            channel.publish(map_id, version)
        elapsed = time.perf_counter() - started
        # 让它有机会把那一帧投递进来（publish 只是排队），然后确认只留了最新一帧。
        await asyncio.sleep(0.05)
        assert slot.queue.qsize() == 1
        latest = json.loads((await slot.queue.get()).split("data: ", 1)[1])
        assert latest["version"] == 50
        channel.detach(map_id, slot)
        return elapsed

    elapsed = asyncio.run(scenario())
    print(f"50 次广播耗时 {elapsed * 1000:.2f} ms")
    assert elapsed < 0.5


def test_frame_shape_matches_the_generation_stream():
    """帧形状与生成那条 SSE **逐字同形**（`data: {JSON}\\n\\n`，中文不转义）。

    同形不是美学：前端只有一份帧解析器（`client.ts`），多一种形状就会有两处解析
    逻辑各自漂移，而漂移的表现是"只有一条流偶发丢帧"。
    """
    from app.contracts.live import MapChange

    frame = MapChange(map_id="m1", version=3, kind="saved").frame()
    assert frame.startswith("data: ")
    assert frame.endswith("\n\n")
    assert "\\u" not in frame  # ensure_ascii=False
    assert json.loads(frame[len("data: "):]) == {"map_id": "m1", "version": 3, "kind": "saved"}


def test_the_room_table_does_not_leak():
    """房间空了就删掉：这张表按"打开了几张图"增长，不按"库里有几张图"增长。"""
    map_id = "leaky-room"

    async def scenario() -> None:
        slot = channel.attach(map_id)
        assert slot is not None
        assert channel.subscriber_count(map_id) == 1
        channel.detach(map_id, slot)
        channel.detach(map_id, slot)  # 幂等：收尾路径不止一条

    asyncio.run(scenario())
    assert channel.subscriber_count(map_id) == 0


def test_versions_only_move_forward():
    """版本单调：一次保存只 +1，合并的那一次也一样（第 ③ 环的回执带着同一个数）。

    与第 ③ 环的判据连起来看：通道把**合并结果**的那一版推出去，所以"两处改动都在"
    这件事是在同一版上被看到的——⑤ 不改变合并，只把它的结果送出去。
    """
    a = user_client()
    created = _make_map(a)
    map_id, base = created["id"], created["version"]

    versions = [base]
    for index in range(3):
        versions.append(_save(a, map_id, versions[-1], f"第 {index} 次")["version"])

    assert versions == [base, base + 1, base + 2, base + 3]
    assert repository.get_map(map_id).version == versions[-1]


# ---------------------------------------------------------------- 部署前提
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_deployment_must_run_one_worker_because_broadcast_is_in_process():
    """`--workers 1` 是**这条通道的前提**，所以它得是一条断言，而不是一句注释。

    `channel._rooms` 是**进程内**的注册表。两个 worker 时：A 的保存在 worker 1 上
    `publish`，B 的订阅挂在 worker 2 的 `_rooms` 里 → 那一帧谁都不投递，而**"投递不到"
    与"没人改"在客户端看起来一模一样**（画布不动、没有报错、日志干净）。这是静默失效
    里最难查的一种：一个本该生效的功能，失效之后连"失效"都没有形状。

    所以这里钉的不是"部署文件里有个 1"，而是**「进程内广播」与「单 worker」这一对前提
    同时成立**。要改它的人只有两条路：把 workers 改回去，或者把广播换成跨进程的
    （`PostgreSQL` 的 `LISTEN` / `NOTIFY`——库已经在，是本仓唯一一处跨进程共享状态）。

    ★ 这条用例会在 CI 里红，而 `docker/verify-static.py` 里那条同义 check 只在部署时
    被手动跑。两处都写是因为它们回答的读者不同：这里回答"能不能合并"，那里回答
    "这台机器上的部署文件对不对"。
    """
    unit = (REPO_ROOT / "deploy" / "genai-mindmap.service").read_text(encoding="utf-8")
    dockerfile = (REPO_ROOT / "docker" / "backend.Dockerfile").read_text(encoding="utf-8")

    unit_workers = re.search(r"--workers\s+(\d+)", unit)
    image_workers = re.search(r'"--workers",\s*"(\d+)"', dockerfile)

    assert unit_workers, "deploy/genai-mindmap.service 里读不出 --workers（写法变了？）"
    assert image_workers, "docker/backend.Dockerfile 的 CMD 里读不出 --workers（写法变了？）"
    for where, found in (("deploy/genai-mindmap.service", unit_workers),
                         ("docker/backend.Dockerfile", image_workers)):
        assert int(found.group(1)) == 1, (
            f"{where} 的 workers 不等于 1，而 `app/mindmaps/channel.py` 的广播是"
            "**进程内**的：多 worker 时另一个人的画布不会更新，且没有任何报错。"
            "要么改回 1，要么把广播换成 PG 的 LISTEN/NOTIFY。")
