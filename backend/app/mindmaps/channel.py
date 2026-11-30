"""协作五环第 ⑤ 环：常驻通道的**搬运层**——一张图一个房间，保存成功后广播一个版本号。

## 判据（一个字没改，仍是 `docs/SCOPE.md` §3.1.2 那一条的产品侧）

    我改了，他不用刷新就能看到。

数据判据（两人同时改、合并后两处都在）在第 ③ 环已经成立且可重复测（`tests/
test_concurrent_edits.py` 的 20 组）。这一环解决的**不是合并**，是"第二个人的画布
不会自己变"：没有常驻通道时，他能看到合并结果的唯一入口是他自己下一次保存
（`stores/mindmap.ts::applyMerged`）或者刷新页面。

## 为什么是 SSE 而不是 WebSocket

判据要的是**服务端主动说一句"变了"**，不是双向数据面。而客户端 → 服务端那一向
在这个需求里**没有用途**：保存必须走 `PUT /mindmaps/{id}`——合并、权限、改动账本
三件事都长在那条路上（第 ③ 环的判据就挂在它上面）。真开一条 WS 只会多出一个
"内容从哪条通道进来"的岔口，而岔口的代价是两条通道的等值性无人保证。

SSE 在这个仓里还有一条现成的形状：`app/agent/stream.py` 已经在用 `data: {JSON}\\n\\n`
帧与 `X-Accel-Buffering: no`，前端也已经有帧解析器（`client.ts` 的 `readSse`）。
WS 要的东西（Upgrade 头、房间协议、心跳、重连退避）一条都不会因为选了 WS 而变少，
反而要多写一套帧编码与一套解析。

**"实时"与"WebSocket"不是同义词**：这一环交付的是"实时"（服务端有事立刻说），
交付物不是"WebSocket"这个字母。反过来，如果哪天需要**客户端 → 服务端**的实时
（协同光标、正在输入），那时该开 WS —— 而那时它要承载的是在场状态（presence），
不是内容（§3.1.6 前置条件第 3 条：同一条通道、另一类消息，不并进 `content`）。

## 广播的是版本号，不是内容

见 `contracts/live.py` 的模块 docstring：帧里只有 `{map_id, version, kind}`，客户端
收到就 `GET` 一次。**这不是"省事"，是不制造第二个内容真相。**

## 房间是进程内的，所以有一句必须写在最前面

`deploy/genai-mindmap.service` 固定 `--workers 1`，`docker/nginx.conf` 后面也是同一个
进程。**广播只在一个进程内可见**：多 worker 时，A 的保存落在 worker 1，B 的订阅挂在
worker 2，那一帧就送不到——而"送不到"的表现与"没人改"完全一样，是最难查的一类。

真要横向扩，正确的位置是 **PostgreSQL 的 `LISTEN` / `NOTIFY`**（库已经在，且是本仓
唯一一处跨进程共享状态），而不是在应用层加一个 Redis。这一条写在这里，因为它是
这一环唯一的部署前提。

## 慢客户端不会拖住保存

每个订阅者一个容量 1 的队列：满了就**丢最旧的那一帧**。语义上无损——帧里是绝对
版本号（"现在是第 7 版"），丢掉"第 3 版变了"不会让客户端错过第 7 版；它读一次
`GET` 拿到的永远是最新那棵树。这让一次保存的广播成本与"订阅者有多慢"解耦：
`publish` 只做 `put_nowait` 与 `call_soon_threadsafe`，从不等待任何 IO。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.contracts.live import DELETED_VERSION, MapChange, MapChangeKind

logger = logging.getLogger(__name__)

#: 心跳间隔。`proxy_read_timeout` 计的是**两次读之间**的间隔，所以空转的通道必须
#: 定期发一帧，否则 nginx 会以 504 结束一条其实健康的连接。
#:
#: 取 10 秒与 `agent/service.HEARTBEAT_INTERVAL_SECONDS` **同值**，不是因为它们必须
#: 相等，而是因为 nginx 那条不变式（`proxy_read_timeout > 6 × 心跳`，`docker/
#: verify-static.py`）要同时罩住两条链路——两条心跳取最大值当判据，同值最省心。
#: 心跳帧是 SSE 注释（`: ping\\n\\n`），不占 `data:` 那一行，任何只认 `data:` 的
#: 解析器都会忽略它。
HEARTBEAT_SECONDS = 10.0

#: 一张图最多同时挂多少条订阅。**超限拒绝新订阅（429），不顶掉老连接**：
#: 顶掉会让一个本来正常的客户端莫名断线，而"莫名断线"比"打不开实时"更难解释。
#:
#: 64 的依据是浏览器侧的上限而不是服务端：同一个域名的 SSE 连接数在 HTTP/1.1 下
#: 每浏览器约 6 条，一个人开满十几个标签页也到不了 64。
MAX_SUBSCRIBERS_PER_MAP = 64


@dataclass(eq=False)
class Slot:
    """一个订阅者：它自己的 loop + 一个容量 1 的队列。

    `eq=False` 让身份是对象本身（`list.remove` 按 `is` 比对）：两个 slot 的 loop 可能
    是同一个、队列内容也一样，按值比较会把别人的订阅删掉。
    """

    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[str]

    def offer(self, frame: str) -> None:
        """把一帧放进队列，满了就丢最旧的。**必须在自己的 loop 里跑**。

        容量 1 不是"抠内存"，是这一层唯一需要的去抖：客户端只需要知道"最新版本是
        几"，中间那几帧没有信息量。
        """
        while True:
            try:
                self.queue.put_nowait(frame)
                return
            except asyncio.QueueFull:
                try:
                    self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    # 另一条路径已经把它取走了（生成器正在消费），下一轮 put 即可。
                    continue


#: `map_id → 订阅者`。房间空了一条就删掉：这张表按图的**打开数**增长，不是按图的
#: 总数增长，留着空列表会让进程活多久就攒多久。
_rooms: dict[str, list[Slot]] = {}

#: 保护 `_rooms` 的锁。`publish` 从**写入路径的线程**（保存路由跑在线程池里）调用，
#: `attach` / `detach` 从事件循环里调用——两者真的会同时发生，所以必须有一把锁。
_lock = threading.Lock()


def subscriber_count(map_id: str) -> int:
    """这张图上当前有几条订阅。给日志与用例读的（`publish` 的返回值只数本次送达）。"""
    with _lock:
        return len(_rooms.get(map_id, ()))


def attach(map_id: str) -> Slot | None:
    """给一条新连接开一个 slot；超限返回 `None`。

    **在事件循环里调用**（它记下当前 loop，`publish` 之后要跨线程唤醒它）。
    """
    slot = Slot(loop=asyncio.get_running_loop(), queue=asyncio.Queue(maxsize=1))
    with _lock:
        slots = _rooms.setdefault(map_id, [])
        if len(slots) >= MAX_SUBSCRIBERS_PER_MAP:
            if not slots:  # pragma: no cover - 上面那条已经保证非空
                _rooms.pop(map_id, None)
            logger.warning("通道订阅超限，拒绝新连接：map_id=%s 上限=%s",
                           map_id, MAX_SUBSCRIBERS_PER_MAP)
            return None
        slots.append(slot)
        size = len(slots)
    logger.debug("通道订阅：map_id=%s 现有 %s 条", map_id, size)
    return slot


def detach(map_id: str, slot: Slot) -> None:
    """断开一条订阅。重复调用是安全的（幂等）：连接的收尾路径不止一条。"""
    with _lock:
        slots = _rooms.get(map_id)
        if not slots:
            return
        try:
            slots.remove(slot)
        except ValueError:
            return
        if not slots:
            _rooms.pop(map_id, None)


def publish(map_id: str, version: int, kind: MapChangeKind = "saved") -> int:
    """广播"这张图变了"。返回**送达了几条订阅**（没有订阅者就是 0）。

    从任何线程调用都是安全的：真正的投递被 `call_soon_threadsafe` 排到订阅者自己的
    loop 上，这一层不阻塞、不等待、不做 IO——所以一次保存的耗时不会被任何一个慢
    客户端拖长（这条是设计的判据，不是巧合）。

    loop 已关闭的订阅（客户端断开、或测试里那个用例的 loop 已经结束）会被就地摘掉：
    那条订阅本来就不该再收到任何东西，而"往一个关闭的 loop 上投递"抛的是
    `RuntimeError`，不捕获就会让一次成功的保存变成 500。
    """
    frame = MapChange(map_id=map_id, version=version, kind=kind).frame()
    with _lock:
        slots = list(_rooms.get(map_id, ()))
    if not slots:
        return 0
    delivered = 0
    for slot in slots:
        try:
            slot.loop.call_soon_threadsafe(slot.offer, frame)
        except RuntimeError:
            logger.debug("订阅者的 loop 已关闭，摘掉：map_id=%s", map_id)
            detach(map_id, slot)
            continue
        delivered += 1
    return delivered


def announce_deleted(map_id: str) -> int:
    """有人删掉了这张图。**版本填 0**（见 `contracts/live.py`）。"""
    return publish(map_id, DELETED_VERSION, "deleted")


async def changes(map_id: str, *, version: int, slot: Slot) -> AsyncIterator[str]:
    """一条订阅的帧流：先 `hello`，再若干 `saved` / `deleted`，中间夹心跳。

    `slot` 由调用方先 `attach()` 建好：**超限必须在路由层翻成 429**，而生成器里抛出
    来的是"响应已经开始了"的一种 500，那对客户端没有任何信息量。

    `version` 是**订阅这一刻库里的版本**，由路由读好传进来（这一层不碰库：碰库要么
    阻塞事件循环，要么把这层变成一个异步仓储，两种都比传一个整数贵）。

    ## `hello` 帧就是断线恢复

    重连之后客户端拿到 `hello.version`，与自己手上那份比：落后就 `GET` 一次，不落后
    就什么都不做。所以这条通道**不需要** `since` 参数，也不需要 SSE 的
    `Last-Event-ID`——版本号本身就是对齐的凭据（§3.1.6 前置条件第 5 条）。

    收尾在 `finally`：客户端断开、服务端取消、异常，三条路都要摘掉 slot，否则房间会
    永远留着一条没人消费的队列，而"房间满了"最后会表现成"新来的人打不开实时"。
    """
    try:
        yield MapChange(map_id=map_id, version=version, kind="hello").frame()
        while True:
            try:
                frame = await asyncio.wait_for(slot.queue.get(), timeout=HEARTBEAT_SECONDS)
            except (TimeoutError, asyncio.TimeoutError):
                yield ": ping\n\n"
                continue
            yield frame
            # `deleted` 是终点：图不存在了，这条流上没有下一件事可说。
            if _is_deleted(frame):
                return
    finally:
        detach(map_id, slot)
        logger.debug("通道断开：map_id=%s 剩余 %s 条", map_id, subscriber_count(map_id))


def _is_deleted(frame: str) -> bool:
    """这一帧是不是 `deleted`。

    不解析 JSON：帧是这一层自己编码的，只要认那个字符串就够（`kind` 是 `Literal`，
    值域只有三档，`deleted` 这个字面量不会出现在别处）。用 `json.loads` 在这里会让
    "每条帧都反序列化一次"成为每条推送的固定成本，而收益只是省掉一次子串查找。
    """
    return '"kind": "deleted"' in frame or '"kind":"deleted"' in frame


__all__ = [
    "HEARTBEAT_SECONDS",
    "MAX_SUBSCRIBERS_PER_MAP",
    "Slot",
    "announce_deleted",
    "attach",
    "changes",
    "detach",
    "publish",
    "subscriber_count",
]
