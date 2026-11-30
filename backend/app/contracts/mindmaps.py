"""成员表契约（协作五环的第 ② 环）：**一张图上谁被授权读 / 写 / 管**。

## 为什么单独一个文件，不并进 `contracts/mindmap.py`

`mindmap.py` 是**内容契约**（`Node` / `Edge` / `DiagramContent` 那一套，1400 行）。成员是
**权限契约**，读者完全不同：内容契约的读者是画布、导出、生成链路；成员契约的读者是仓储层
的判据与"图设置"那一块。混在一个文件里的直接后果是同时在改这两件事的人（本仓真的同时在
改 `Node.pos`）在同一份文件上撞车，而冲突区隔着一千行也要人肉挑。

## 三档角色，以及**哪一档在哪条路径上产生行为差异**

- `read`：能看。**它在 `GET /mindmaps` 上有行为差异**——那张列表只列你**能读**的图
  （创建者 / 任意档被授权者 / 无主行上的部署方），见 `repository.list_visible_maps`。
  在此之前这一档不改变任何可达性，因为列表是"列全部"的；2026-11 的隔离把那一句翻掉了。
  而**单图读仍然共享**（`GET /mindmaps/{id}` 不判归属）：列表是陈列，寻址是"我知道这个
  id"，疏开陈列不等于断开寻址（unlisted 而不是 private）。
- `write`：能改内容（`PUT /mindmaps/{id}`）。第 ② 环的全部产品变化是这一档。
- `manage`：能删整张图、能改成员名单。创建者**隐式**持有它，不入表。

三档里唯一**没有**行为差异的是"被授权 `read` 与完全没被授权"在**单图读**上的区别——
两者都读得到。这一档的价值是名单上的意图登记，以及列表里的"它出现了"。写清这一条，
是因为不写它就等于宣称"三档在任何路径上都生效"，而其中一处是空的。

## 创建者的隐式 `manage` 为什么不落成表里一行

`mindmaps.owner` 已经是"这张图是谁建的"那唯一一处真相（`auth/owner.py` 开头那条"一张表
一个 owner 列"）。再往成员表写一条 `(map_id, owner, 'manage')`，等于同一件事两个来源：
删掉那一行、或者哪天 owner 串变了，判据就会给出"创建者不是 manage"这种自相矛盾的答案，
而**两处不一致时没有第三方能裁决**。所以判据里特判，成员表只装"显式授权"。

代价是响应里那一项是**推导出来的**（`is_owner=true`、`created_at=null`），所以
`MapMember.is_owner` 让那一项自证身份——界面据此把"收回"之类的按钮判掉，而不是靠
"`owner_id` 等于列表第一条"这种位置约定。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: 三档角色，**顺序即档位高低**（`read` < `write` < `manage`）。仓储层的 `ROLE_RANK`
#: 就按这个顺序生成，DDL 里的 `CHECK` 也是这三个值——三处同一份值域，靠
#: `tests/test_map_members.py::test_the_three_role_sources_agree` 对账。
#:
#: 为什么不加第四档（比如 `own`）：创建者不是"更高的成员"，他是**另一个概念**（图的主
#: 人）。把它塞进角色阶梯，等于让"转让一张图"变成"给人发 own"——那时 `mindmaps.owner`
#: 与成员表就有两个写入口，"我的图"这个语义立刻分裂。
MEMBER_ROLES: tuple[str, ...] = ("read", "write", "manage")

MemberRole = Literal["read", "write", "manage"]


class MapMember(BaseModel):
    """这张图上的一个授权项。`is_owner=true` 的那一项是创建者（隐式 `manage`）。"""

    model_config = ConfigDict(extra="forbid")
    #: **owner 串**（`user:<uuid>`），不是 `users.id`。与 `mindmaps.owner` /
    #: `edit_events.owner` 同一口径，于是判据是一次等值比较，而不是"拆串、取 uuid、
    #: 再拼一次"——后者要在两处维持同一种拼法，而拼错的表现是"成员加了却永远匹配不上"。
    #:
    #: **只会有 `user:` 前缀**：写入口按 username 解析（见 `MemberGrant`），而游客没有
    #: 用户名。授权给游客会留下一条永远匹配不上任何人的行——它看起来是条正常授权，
    #: 实际上是一行垃圾。
    owner_id: str = Field(min_length=1, max_length=200)
    role: MemberRole
    #: 显示名（`users.username`）。取不到时是 `null`（用户被删掉了）——与
    #: `EditEventRow.actor_name` 同一口径：读不出来就说不知道。
    name: str | None = None
    #: 这一项是不是当前读者自己。**服务端算**（`EditEventRow.actor_is_me` 同一条理由：
    #: 游客身份在 HttpOnly cookie 里，前端拿不到也没法可靠比对）。
    is_me: bool = False
    #: 这一项是创建者，不是成员表里的一行。见模块 docstring 最后一节。
    is_owner: bool = False
    #: 这一行被授权/改角色的时刻。创建者那一项是 `null`——他没有"被授权"这个时刻。
    created_at: str | None = None


class MapMembers(BaseModel):
    """`GET /mindmaps/{id}/members` 的响应：创建者 + 显式授权，一次给全。

    两样东西放一个列表（而不是两个字段），因为界面要回答的只有一句"**谁能读 / 写 / 管
    这张图**"。拆开之后界面要自己合并，而"创建者也是 manage"这件事会在两处各写一遍。
    """

    model_config = ConfigDict(extra="forbid")
    map_id: str
    #: 创建者的 owner 串；无主历史行是空串（那时 `members` 里没有 `is_owner` 项）。
    owner: str
    owner_name: str | None = None
    members: list[MapMember] = Field(default_factory=list)


class MemberGrant(BaseModel):
    """`POST /mindmaps/{id}/members` 的请求体：加一个人，或改他的角色（upsert）。

    一个端点兼两件事，因为它们是同一个动作的两半：界面上点的是"把 B 设成可写"，而
    "B 之前有没有被授权过"是实现细节。拆成 POST / PATCH，只会让调用方多一次"先查再决定
    发哪个"的往返，而那个往返本身能与别人的改动交错。

    **按 `username` 而不是 `owner_id` 授权**：`users.id` 不对外暴露（`/auth/me` 只回自己
    那一个），所以按 owner 串授权等于"只有能连库的人才能用这个端点"——那就是"做了但用户
    看不到"。用户名是用户互相知道的那个字符串，输入框里打得出来。
    """

    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    role: MemberRole

    @field_validator("username")
    @classmethod
    def strip_username(cls, value: str) -> str:
        """首尾空白折掉；折完全是空串就拒。

        不 import `auth.store._check_username`：那是认证层的私有函数，管的是"注册时这个
        名字合不合法"；这里只是把输入理平，两件事的判据不同（比如长度上限就不一样）。
        """
        text = (value or "").strip()
        if not text:
            raise ValueError("要授权的账号名不能为空白")
        return text


__all__ = ["MEMBER_ROLES", "MapMember", "MapMembers", "MemberGrant", "MemberRole"]
