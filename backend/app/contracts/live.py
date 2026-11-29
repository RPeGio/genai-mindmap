"""常驻通道的帧契约（协作五环的第 ⑤ 环）：**"这张图变了"这句话长什么样**。

## 为什么帧里只有一个版本号，没有内容

判据只有一条：**我改了，他不用刷新就能看到**。要做到这一点，客户端需要知道的
只有"你手上那一版过期了"，然后自己拉一次最新内容（`GET /mindmaps/{id}`）。把
`content` 塞进帧里是第二个内容通道，而它与 HTTP 那条的等值性没有任何机制保证
——两条通道迟早给出不同的树，而"哪一条是对的"没有第三方能裁决。

`docs/SCOPE.md` §3.1.6 的前置条件第 2 条把这件事判在"先量再改"：一张百节点图的
`content` 只有几 KB，而增量协议会引入第二套形状。这一环的实测（见 §3.1.7）是
一次推送 + 一次 refetch 的端到端延迟，不是"看起来更实时"。

## 三档 `kind`，以及为什么删除帧没有版本可报

- `hello`：**通道刚建立**时服务端发的第一帧，带**当前的**版本号。它有两个用处：
  ① 界面能显示"实时已连上"而不是靠猜；② **它承担断线恢复**——重连之后客户端拿
  这一帧的版本与自己手上那份比，落后就拉一次。所以不需要 `since` 参数，也不需要
  SSE 的 `Last-Event-ID`：版本号本身就是对齐的凭据（`docs/SCOPE.md` §3.1.6 前置
  条件第 5 条的原文是"`version` + 一次全量拉取就够"）。
- `saved`：有人保存成功了（普通覆盖或自动合并都算），`version` 是落库之后的新版本。
- `deleted`：这张图被删了。**`version` 填 0**，因为"图不存在"没有版本——版本号从 1
  起（`repository.create_map` 建行时写的就是 1），所以 0 是一个不可能出现的版本，
  读帧的人不会把它误当成"第 0 版又变了一次"。

## 不带身份、不带动作

帧里没有"谁改的"：那是 `edit_events` 与合并回执的活（第 ① / ③ 环），而且一条
常驻通道广播"谁在这个图里"会把在场状态（presence）偷偷带进来——那是另一类消息
（§3.1.6 前置条件第 3 条），本轮不做，见 §3.1.7 的判决。
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict

#: 帧的种类。三档的顺序就是一条连接上可能出现的顺序：`hello` 一次，之后
#: `saved` 若干次，`deleted` 是终点（服务端随后结束这条流）。
MapChangeKind = Literal["hello", "saved", "deleted"]

#: `deleted` 帧的版本占位。见模块 docstring：0 是不可能出现的版本号。
DELETED_VERSION = 0


class MapChange(BaseModel):
    """一条推送。**它是"有事发生"，不是"发生了什么"**。"""

    model_config = ConfigDict(extra="forbid")

    map_id: str
    version: int
    kind: MapChangeKind

    def frame(self) -> str:
        """编码成一帧 SSE（`data: {JSON}\\n\\n`）。

        与 `app/agent/stream.py::encode_event` 逐字同一种形状：`data: ` 前缀 + 空行
        结尾，`ensure_ascii=False`（中文原样传输）。前端只有一份帧解析器，多一种
        形状就会有两处解析逻辑各自漂移。

        编码与传输分开的理由也一样：帧格式能单独测，不必起一个服务。
        """
        payload = json.dumps(self.model_dump(mode="json"), ensure_ascii=False)
        return f"data: {payload}\n\n"


__all__ = ["DELETED_VERSION", "MapChange", "MapChangeKind"]
