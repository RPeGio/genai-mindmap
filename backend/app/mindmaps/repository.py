"""仓储入口：一条连接，以及建表。

**这个模块原来叫"本地 SQLite 仓储"，现在是 PostgreSQL**。改动落在三处，其余对外
签名一个字没变：

1. `connect()` 从"打开一个文件 + 重放十条建表语句"变成"从池里取一条"。
2. `db_path()` 从返回 `Path` 变成返回连接串（保留旧名字，因为它被 11 处引用，
   其中两处是**语义依赖**：游客 cookie 的签名密钥与设置缓存的键，见下）。
3. 建表搬到 `app/db/schema.py`，由 `app/main.py` 的 lifespan 在启动时跑一次。

## 被删掉的东西，以及为什么不要留

`_ensure_columns` / `_drop_columns` / `_columns_of` / `_table_exists` /
`_migrate_legacy_prefs` 全部删掉。它们存在的唯一原因是 SQLite 的两个限制：
`CREATE TABLE IF NOT EXISTS` 不给已存在的表补列、以及改不了主键。PG 有
`ADD COLUMN IF NOT EXISTS`，而"老库缺列"这个前提在新库里根本不存在——建出来的
就是终态表。老数据的形态问题由一次性导入脚本处理（M6），不在运行期处理。

**`db_path()` 这个名字留着但返回值变了**，这是刻意的取舍：它有两个读者不看内容、
只把它当"这个库的身份"，一个是 `auth/store._guest_secret()`（cookie 签名密钥 =
`sha256(前缀 + str(db_path()))`），另一个是 `settings/store` 的读缓存键。**前者换值
等于所有现存会话与游客身份失效一次**——这是换库必然的结果（认不出旧的人了），不是
bug，但必须写进发布说明。后者只是缓存失效，无害。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from typing import Any, NamedTuple
from uuid import uuid4

from pydantic import ValidationError

from app.contracts.merge import (
    MAX_NOTICES_REPORTED,
    MergeConflict,
    MergeConflictNotice,
    MergeReport,
)
from app.contracts.mindmap import DiagramContent, MapRecord, MindMapContent, migrate_content
from app.contracts.mindmaps import MEMBER_ROLES, MapMember, MapMembers
from app.db import pool as pool_module
from app.db.conn import Conn
from app.mindmaps.merge import MergeFailed, merge_tree

logger = logging.getLogger(__name__)

#: 一张图最多留多少份版本快照（第 ③ 环的三方合并要的那个共同祖先）。
#:
#: 20 的判据是"一个人离线多久之后回来还能自动合并"：每次保存 +1 版，两个人在半小时里
#: 各存十次就用到 20。更久之前的基线会被删掉，那时那次保存**退化成 409 人肉三选**
#: ——兜底还在（界面上那三选一个字没改），只是不再自动。这条取舍写在这里，因为它
#: 决定了"自动合并"的适用窗口；不留上限则这张表会随保存次数无界增长，而它存的是
#: 整棵树（一份 content 就是几 KB 到几 MB）。
KEEP_VERSIONS = 20

#: 合并失败（撞上"另一个人刚好也在写"）时最多重试几次。
#:
#: 每一次重试都是一次完整的三方合并，所以不能是个大数。3 次的实测含义：两个客户端的
#: 两次保存**同时**撞上来，第 2 次一定成功（那时对方的版本已经落库，我按它重算一遍）；
#: 只有三个以上的写者咬在同一个版本上时才用得到第 3 次。
MERGE_ATTEMPTS = 3

#: `update_map` 的结论。`verdict` 与权限判据（`_access_verdict`）的字符串是**同一套
#: 拼写**（`"missing"` / `"forbidden"`），路由层的 `_deny` 因此不用为两条路径各写一份
#: 翻译——那正是 `router._deny` 那段注释在防的事。
#:
#: `"merged"` 与 `"updated"` 分开：前者带一份 `MergeReport`（回执上要念给用户看），
#: 后者是普通覆盖，回执上没有 `merge` 字段（与加这一环之前逐字段相同）。
class UpdateOutcome(NamedTuple):
    verdict: str
    report: MergeReport | None = None

#: 连接串的环境变量名。**与 `app/db/pool.DSN_ENV` 同一个**，在这里再导出一次是为了
#: 让"这个模块负责回答'库在哪'"这件事保持不变——历史上 48 个文件在字面上引用
#: `MINDMAP_DB_PATH`，现在那个变量已废除（应用不再读它，老库导入由
#: `scripts/migrate_sqlite_to_pg.py --source` 显式指定）。
DSN_ENV = pool_module.DSN_ENV


def dsn() -> str:
    """这个进程连的是哪个库。

    测试把它指到 `*_test` 库上（见 `tests/conftest.py`）；线上由 systemd 的
    `EnvironmentFile` 给。
    """
    return pool_module.dsn()


def db_path() -> str:
    """**历史名字**，现在返回连接串而不是文件路径。

    见模块 docstring 最后一段：两个不关心内容、只关心"库的身份"的读者还在用它，
    改名要连带改他们的语义，所以先留一个别名。新代码用 `dsn()`。
    """
    return dsn()


def connect(*, timeout: float = 10) -> Conn:
    """从池里取一条连接。用 `closing(connect())` 关，或者 `with conn:` 提交/回滚。

    `timeout` 仍然有意义，但含义变了：原来它是"等 SQLite 写锁的上限"，现在是
    "等池里空出一条连接的上限"。写成形参的理由没变——生成中途落检查点的写库跑在
    线程池里，它等锁的每一秒都是这一轮生成在等，而检查点本身是"存不上就算了"的
    东西，不值得陪一把慢锁耗满默认的十秒（`agent/runs.py` 的
    `CHECKPOINT_LOCK_TIMEOUT = 2.0` 就是那个更短的值）。

    **注意这里不再建表**：建表在 `app/db/schema.init_schema()`，由 lifespan 跑一次。
    这条改动把"每次操作白付十条 DDL"（PG 上实测 2.458ms）从热路径上拿掉了。
    """
    pool = pool_module.get_pool()
    return Conn(pool.getconn(timeout=timeout), pool)


def _record(row: dict[str, Any]) -> MapRecord:
    # 库里可能还躺着没有 schema_version 的 v1 记录；补默认值这一步放在读取处，
    # 而不是写一个一次性迁移脚本——数据量小、只有一个写入方，读时补齐足够，
    # 而且永远不会有"忘了跑脚本"的窗口。
    return MapRecord(id=row["id"], version=row["version"],
                     content=migrate_content(json.loads(row["content"])),
                     updated_at=row["updated_at"])


def _read_rows(conn: Conn) -> list[dict[str, Any]]:
    """全表的行，按更新时间倒序。两个列表入口共用，避免"顺序"在两处各写一遍。"""
    return conn.execute("SELECT * FROM mindmaps ORDER BY updated_at DESC, id").fetchall()


def _records(rows: list[dict[str, Any]], *, tolerant: bool) -> list[MapRecord]:
    records: list[MapRecord] = []
    for row in rows:
        try:
            records.append(_record(row))
        except Exception:  # noqa: BLE001 - tolerant 模式下"任何读不出来的行"都算坏行
            if not tolerant:
                raise
            logger.warning("跳过一张读不出来的导图：id=%s", row["id"], exc_info=True)
    return records


def list_maps(*, tolerant: bool = False) -> list[MapRecord]:
    """按更新时间倒序加载**全部**导图——**这是"给系统的"那一侧**。

    它不过滤 owner，而且这是刻意的：四个调用点算的都是跨图的账（知识库的"这份材料
    被几张导图引用"、跨图优化、链接候选池、离线度量脚本），**隔离会让那些数变小且
    不可解释**。判据是"这个列表是给我的还是给系统的"：给系统的统计不该按租户切。

    **"给我的"那一侧是 `list_visible_maps`**。两个函数分开而不是一个带开关的，是因为
    开关的默认值一定会被写错一次——新加一个列表端点时谁会记得传 `owner`？函数名
    让人看得见自己在选哪一侧。

    `tolerant=True` 只给**旁路统计**用：单行坏数据（坏 JSON、v1 之后又演进的字段）
    跳过并记 warning，不让一行脏数据把整个知识库入口打成 500。列表页/导出必须用
    默认的 `False`——坏数据要暴露给排查的人，而不是被静默跳过。
    """
    with closing(connect()) as conn, conn:
        rows = _read_rows(conn)
    return _records(rows, tolerant=tolerant)


def list_visible_maps(
    *, owner: str | None = None, allow_unowned: bool = False, tolerant: bool = False,
) -> list[MapRecord]:
    """**给人看的**列表：只列 `owner`（缺省按当前身份）**能读**的那些，按更新时间倒序。

    ## 为什么是逐张判，而不是一条带 `OR` 的 SQL

    判据只有一处（`_access_verdict`）。把"创建者 OR 成员 OR 无主且允许"再写进 SQL，
    就是第二份判据，而两份判据迟早分叉——今天分叉的表现是"列表里有它、点开 403"，
    下周是"列表里没有它、直接打 URL 又打得开"。29 张图 × 每张两次单行查询在同一个
    连接上是毫秒级（实测 3.1ms / 29 张），拿它换"判据只有一处"是划算的。真到十万张
    再改成"SQL 粗筛 + 判据兜底"，那时要配一条等价性用例（同一批数据喂两种实现，
    结论必须逐张一致），而不是现在先把风险引进来。

    ## 可见 = 能读（`need="read"`）

    `_access_verdict(need="read")` 的那一档在 2026-11 之前对任何人都返回 `"mine"`
    （读共享），所以列表没过滤；现在它做实了，而这个函数就是它的第一个真实消费者。
    成员表里任意一档（`read` / `write` / `manage`）都够 `read`，所以"B 被加进 A 的
    图之后，B 的「我的历史」里出现 A 那张"是判据的必然结果，不是这里多写的一条。

    `allow_unowned` 只给部署方（`mindmaps/router.py::_deployer`）：`owner = ''` 是
    迁移前的老行，不是"公开数据"——把它当公共内容，那 24 张历史图会出现在每个游客的
    「我的历史」里，而那正是这一环要消灭的现象。
    """
    me = _actor(owner)
    with closing(connect()) as conn, conn:
        rows = _read_rows(conn)
        visible = [
            row for row in rows
            if _access_verdict(conn, row["id"], me, allow_unowned, need="read") == "mine"
        ]
    return _records(visible, tolerant=tolerant)


def maps_fingerprint() -> tuple[str, int, str | None]:
    """导图表当前状态的廉价指纹：库位置 + 条数 + 最后更新时间。

    "被几张导图引用"每次开抽屉都要算，而算它得把每张图的正文全量解析一遍。这个
    查询只走聚合，不读正文——任何新建或保存都会改动指纹（`update_map` 一定刷新
    `updated_at`），所以拿它当缓存键比"纯按时间过期"更准。

    库身份也进指纹：测试与本地调试会把 `MINDMAP_PG_DSN` 指到另一个库，换了库当然
    不能沿用上一个库的计数（否则两个库恰好"条数相同、最后一毫秒相同"时会互相串）。
    """
    with closing(connect()) as conn, conn:
        row = conn.execute(
            "SELECT COUNT(*) AS total, MAX(updated_at) AS latest FROM mindmaps").fetchone()
    return dsn(), int(row["total"]), row["latest"]


def get_map(map_id: str) -> MapRecord | None:
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT * FROM mindmaps WHERE id = ?", (map_id,)).fetchone()
    return _record(row) if row else None


def create_map(content: DiagramContent, *, owner: str | None = None) -> MapRecord:
    """建一张图并记下它归谁。

    `owner=None` 时按当前身份算（`store.owner_of`）：登录用户是 `user:<id>`，游客是
    `guest:<cookie>`。**游客的图跟着那台浏览器的 cookie 走**——清掉 cookie 或换浏览器
    就找不回来了。这是"游客"这个词本身的含义，不是缺陷；登录之后要保住它得重新保存一次。

    直接传 `owner=""` 只在测试与迁移脚本里出现，表示"无主"。
    """
    map_id = str(uuid4())
    if owner is None:
        from app.settings.store import owner_of  # 函数内 import：避开 auth↔settings 的环

        from app.auth.identity import current_identity

        owner = owner_of(current_identity())
    with closing(connect()) as conn, conn:
        conn.execute(
            "INSERT INTO mindmaps (id, version, content, updated_at, owner, last_owner) "
            "VALUES (?, 1, ?, nowstamp(), ?, ?)",
            (map_id, content.model_dump_json(), owner, owner))
    return get_map(map_id)  # type: ignore[return-value]


# ---------------------------------------------------------------- 权限（成员表）
#
# **权限判据只有这一处。** 这一节存在的理由，是第 ② 环之前那句"写限主"：`owner` 不是
# 创建者就 403。现在它变成"查 `map_members` + 特判创建者"，而**改法只有一种能长期成立**
# ——把判据收在一个函数里，让两条写路径（保存 / 删除）与三条管理路径（列 / 加 / 删成员）
# 都调它、只换 `need` 那一档。分散成五份的话，某天给保存加一档（比如"write 也能改标题"）
# 就会漏掉删除，"改不了但删得掉"那个方向的失配比两条都拒掉糟糕得多——这句话原先是
# `_write_verdict` 的注释，现在它管着五条路径，所以是硬要求而不是偏好。

#: 档位高低。**这是唯一的比较表**，它从 `MEMBER_ROLES` 的声明顺序生成，不按字符串排序
#: （`manage` < `read` < `write` 按字典序是错的，而那种错会让 `read` 比 `manage` 大）。
ROLE_RANK: dict[str, int] = {role: rank + 1 for rank, role in enumerate(MEMBER_ROLES)}


def rank_of(role: str | None) -> int:
    """角色 → 档位数字。`None` 与不认识的串都是 0（等于没有任何权限）。

    不认识的串返回 0 而不是抛：判据的答案应该是"没权限"，不是 500。让它在写入端被
    DDL 的 `CHECK` 挡住，比在这里猜一个档位正确。
    """
    return ROLE_RANK.get(role or "", 0)


def _member_role(conn: Conn, map_id: str, owner: str) -> str | None:
    """这张图上 `owner` **被显式授予**的档位；没有那一行就是 `None`。

    只取一行：主键是 `(map_id, owner_id)`，而 `grant_member` 是 upsert——一个人在一张
    图上只能有一个档位。刻意不写 `MAX(role)`：那会把"同一个人两条记录"（只会由手工 SQL
    造成）变成一个看起来正常的答案，而那种状态该被看见，不该被聚合掉。
    """
    if not owner:
        return None
    row = conn.execute(
        "SELECT role FROM map_members WHERE map_id = ? AND owner_id = ?",
        (map_id, owner)).fetchone()
    return row["role"] if row else None


def _holder(conn: Conn, map_id: str) -> str | None:
    """这张图的创建者 owner 串；**图不存在时 `None`**。

    "先看存在"这句话在两个地方被问到：`_access_verdict` 的第一步，与 `list_members`
    的"这张图在不在"（它不判权限，只判存在）。抽出来是为了让"存在"只有一个实现——
    与"权限判据只有一处"同一个理由。
    """
    row = conn.execute("SELECT owner FROM mindmaps WHERE id = ?", (map_id,)).fetchone()
    return None if row is None else (row["owner"] or "")


def _access_verdict(
    conn: Conn, map_id: str, owner: str, allow_unowned: bool, need: str = "write",
) -> str:
    """`owner` 在这张图上够不够 `need` 那一档：`"mine"` / `"missing"` / `"forbidden"`。

    ## 判据的顺序（每一处都不能换）

    1. **先看存在**。反过来会出现"不是你的"与"这张图不存在"混在一起，而前者不该向
       非创建者透露"这个 id 存在"——那本身就是一条信息。
    2. **三档走同一段代码，只换阈值**（`ROLE_RANK`）。`read` 不再是一句"到此为止"：
       创建者、任意档的被授权者、以及无主行上的部署方都够 `read`，其余人是
       `forbidden`。**这一档第一次产生行为差异是在 `list_visible_maps`**（"我的历史"
       只列自己能读的），而不是在单图读上——`GET /mindmaps/{id}` 仍然不判归属，
       见 `router.get_map` 那段：列表是"陈列"，寻址是"我知道这个 id"。疏开陈列不等于
       断开寻址，那是 **unlisted 而不是 private**，拿到链接的人照样看得见。
    3. **创建者隐式 `manage`**，不入表。`holder == owner` 就是那一句，而 `holder` 是
       `mindmaps.owner`——"我的图"这个语义因此只有一个来源。
    4. **无主历史行**（`owner == ''`）：`allow_unowned` 时放行。这一档只给部署方
       （`mindmaps/router.py::_deployer`），把迁移前的老内容交给这台机器上第一个注册
       的人，是唯一能自洽的归属答案。
    5. 其余查成员表，**档位比较**（`rank_of(granted) >= ROLE_RANK[need]`）。`writer`
       的人能写、**不能删也不能管成员**；`manage` 的人三样都能。

    ## `allow_unowned` 为什么不是第五档角色

    它判的是"这张图没有主人"这种**数据形态**，不是"这个人是谁"。混进角色阶梯之后，
    "接管无主图"会变成一种可以授予的权限，而那种权限没有任何界面能合理地表达。
    """
    if need not in ROLE_RANK:
        raise ValueError(f"未知的权限档位：{need}")
    holder = _holder(conn, map_id)
    if holder is None:
        return "missing"
    if holder == owner:
        # 创建者（以及"两边都是空串"那条历史路径——门禁挡掉了匿名写，所以它在生产上
        # 不可达；留着它是因为改判据不该顺手改一条与本次无关的行为）。
        return "mine"
    if allow_unowned and holder == "":
        return "mine"
    if rank_of(_member_role(conn, map_id, owner)) >= ROLE_RANK[need]:
        return "mine"
    return "forbidden"


def _actor(owner: str | None) -> str:
    """`owner` 缺省时按当前身份算。与 `create_map` 里那段同一个口径、同一段 import。"""
    if owner is not None:
        return owner
    from app.auth.identity import current_identity
    from app.settings.store import owner_of

    return owner_of(current_identity())


def may_write(
    map_id: str, *, owner: str | None = None, allow_unowned: bool = False,
) -> bool:
    """这个人在这张图上够不够 `write` 档。**只给"不是保存"的那几条写路径用**。

    为什么需要它：保存（`update_map`）、删除、成员管理三条路径自带判据，而"写译文"
    与"改术语表"也是改这张图的内容——它们不经过 `update_map`，所以要么在这里补一个
    薄封装，要么在 `translate/router.py` 里再写一份判据。后者是不允许的：
    "权限判据只有一处"是这一节开头那条硬要求，而第二份判据的典型失效形态是"能改
    译文但改不了标题"这种谁都说不清的半档。

    返回布尔而不是判据字符串：调用方只有 `True`/`False` 两个分支（403 或继续），
    而三种结论（`missing`/`forbidden`/`mine`）里的前两种在这里**同等对待**——存在
    性由调用方先判（`get_map`），判完之后"不是你的"与"它没了"在保存那条路径上也
    都翻成 403（见 `router._deny` 的注释）。
    """
    me = _actor(owner)
    with closing(connect()) as conn, conn:
        return _access_verdict(conn, map_id, me, allow_unowned, need="write") == "mine"


def list_members(
    map_id: str, *, owner: str | None = None, allow_unowned: bool = False,
) -> tuple[str, MapMembers | None]:
    """这张图的成员视图：`(判据结论, 视图)`。结论不是 `"mine"` 时视图是 `None`。

    **创建者与被授权者在同一个列表里**，创建者那一项 `is_owner=True`、`created_at=None`
    ——它不是表里的一行，是从 `mindmaps.owner` 推出来的。这样界面一次渲染就把"谁能读 /
    写 / 管"说全，而服务端仍然只有一个真相（`contracts/mindmaps.py` 最后一节）。

    排序固定（先创建者，再按 `created_at`、`owner_id`）：同一个库两次调用给出同一份顺序，
    两次截图之间不会抖动。

    ## 可见性：**存在即可**，不跟列表一起收紧

    这里判的是"这张图在不在"，不是"你有没有 `read` 档"——`_holder` 那一步就是它的全部
    判据。理由与 `router.get_map` 同一条：名单与内容同一口径（寻址即可读），否则会出现
    "B 能打开 A 的整张图（200），却看不到谁能改它（403）"这种自相矛盾的答案。名单本身也
    不含秘密——它说的是"这个人被授权了"，不是"这个人的口令"。
    """
    me = _actor(owner)
    with closing(connect()) as conn, conn:
        holder = _holder(conn, map_id)
        if holder is None:
            return "missing", None
        rows = conn.execute(
            """SELECT m.owner_id AS owner_id, m.role AS role, m.created_at AS created_at,
                      u.username AS name
                 FROM map_members AS m
                 LEFT JOIN users AS u ON 'user:' || u.id = m.owner_id
                WHERE m.map_id = ?
                ORDER BY m.created_at, m.owner_id""",
            (map_id,)).fetchall()
        owner_name: str | None = None
        if holder.startswith("user:"):
            found = conn.execute(
                "SELECT username FROM users WHERE id = ?", (holder[5:],)).fetchone()
            owner_name = found["username"] if found else None
    entries: list[MapMember] = []
    if holder:
        entries.append(MapMember(owner_id=holder, role="manage", name=owner_name,
                                 is_me=holder == me, is_owner=True))
    entries.extend(
        MapMember(owner_id=row["owner_id"], role=row["role"], name=row["name"],
                  is_me=row["owner_id"] == me, is_owner=False, created_at=row["created_at"])
        for row in rows)
    return "mine", MapMembers(map_id=map_id, owner=holder, owner_name=owner_name,
                              members=entries)


def grant_member(
    map_id: str,
    member: str,
    role: str,
    *,
    owner: str | None = None,
    allow_unowned: bool = False,
) -> str:
    """给 `member`（owner 串）授 `role`。返回 `"granted"` / `"missing"` / `"forbidden"` /
    `"is_owner"` / `"bad_role"`。

    **upsert**：同一个端点兼"加一个人"与"改他的角色"，因为界面上它们是同一个动作。
    `created_at` 只在第一次插入时写（`ON CONFLICT ... DO UPDATE` 不动它）——那一列回答
    的是"这个人是什么时候被拉进来的"，改一次角色就把它抹成"刚刚"，会让"最近授权了谁"
    这条问法失去意义。

    判据走 `_access_verdict(need="manage")`：能管成员的人只有创建者与 `manage` 成员。
    `write` 的人**不能**给自己开权限——否则 write 就悄悄等于 manage。
    """
    me = _actor(owner)
    if role not in ROLE_RANK:
        return "bad_role"
    with closing(connect()) as conn, conn:
        verdict = _access_verdict(conn, map_id, me, allow_unowned, need="manage")
        if verdict != "mine":
            return verdict
        holder = conn.execute(
            "SELECT owner FROM mindmaps WHERE id = ?", (map_id,)).fetchone()["owner"] or ""
        if holder and holder == member:
            # 创建者已经是 manage（隐式）。落一行进去不会改变任何判据，只会让"谁能管"
            # 多出第二个来源——那正是这一环要避免的东西。
            return "is_owner"
        conn.execute(
            """INSERT INTO map_members (map_id, owner_id, role, created_at)
               VALUES (?, ?, ?, nowstamp())
               ON CONFLICT (map_id, owner_id) DO UPDATE SET role = EXCLUDED.role""",
            (map_id, member, role))
    logger.info("授权导图成员：map_id=%s member=%s role=%s", map_id, member, role)
    return "granted"


def revoke_member(
    map_id: str, member: str, *, owner: str | None = None, allow_unowned: bool = False,
) -> str:
    """收回 `member` 的授权。返回 `"revoked"` / `"missing"` / `"forbidden"` /
    `"is_owner"` / `"absent"`。

    `"absent"` 与 `"revoked"` 分开：重复撤回是调用方弄错了（界面没刷新），把它报成成功
    会让"我撤了他怎么还能改"这种排查变得无从下手。与 `delete_map` 第二次返回 404 同一个
    取向。

    创建者的授权收不掉（`"is_owner"`）：他的 manage 来自 `mindmaps.owner`，不从表里来。
    真要换人，那是"转让一张图"，属于另一件事（要同时改 `mindmaps.owner` 与历史归属）。
    """
    me = _actor(owner)
    with closing(connect()) as conn, conn:
        verdict = _access_verdict(conn, map_id, me, allow_unowned, need="manage")
        if verdict != "mine":
            return verdict
        holder = conn.execute(
            "SELECT owner FROM mindmaps WHERE id = ?", (map_id,)).fetchone()["owner"] or ""
        if holder and holder == member:
            return "is_owner"
        result = conn.execute(
            "DELETE FROM map_members WHERE map_id = ? AND owner_id = ?",
            (map_id, member))
    if not result.rowcount:
        return "absent"
    logger.info("收回导图成员：map_id=%s member=%s", map_id, member)
    return "revoked"


def _load_tree(raw: str) -> MindMapContent | None:
    """库里那一行的 `content` 当**树**来读；读不出来或形状不是树时返回 `None`。

    为什么用 `MindMapContent.model_validate` 而不是先走 `DiagramContent` 的联合再
    `isinstance`：这里只关心一个问题——"它是不是树"。联合会把鱼骨与流程也解析成功，
    然后再判一次类型，多一步且多一处能判错的地方。失败即"不是树"（鱼骨 / 流程 /
    坏数据），与 `merge_tree` 的 `MergeFailed` 是同一个结论。

    `migrate_content` 必须过一遍：库里可能还有 v1 记录（缺 `layout` / `relations`），
    而合并要读这些字段。
    """
    try:
        return MindMapContent.model_validate(migrate_content(json.loads(raw)))
    except (ValueError, TypeError, ValidationError):
        return None


def _snapshot(conn: Conn, map_id: str, version: int, content: str, owner: str) -> None:
    """把**当前这一版**的内容存进版本表，再按 `KEEP_VERSIONS` 删掉过老的。

    存的是"即将被覆盖的那一版"，不是新写的这一版：合并要的 `base` 是**客户端所基于
    的那一版**，而那正是被这次保存覆盖掉的东西。新版本自己会在它下一次被覆盖时存进
    来——所以 `version = 1`（创建）不需要另外写一行：第一次保存时它就成了被覆盖的那
    一版，那一行自然落在表里。

    `ON CONFLICT DO NOTHING`：并发重试时同一个 version 会被要求存两次，而同一 version
    的内容按定义是同一份（版本号只在写成功时才 +1），谁先写都一样。用 DO NOTHING
    而不是 DO UPDATE，是为了让"某一版的快照被改写过"这件事在代码里不可能发生。

    ## 它同时是**保留窗口的推进器**（冲突记录跟着同一个窗口）

    第二条 DELETE 清的是 `merge_conflicts`，用的是同一个 `version - KEEP_VERSIONS`。
    判据只有一句：**一条冲突记录只有在"它提到的那一版还可能被当成 base"时才有用**。

    更细一层：`mindmap_versions` 留的是 `[current-19, current]`，所以任何一次**还能
    成功合并**的提交，其 `base ≥ current-19`；窗口外的冲突记录描述的是一个已经退化成
    409 的版本区间，那时界面上给的是人肉三选，而不是"你上次被覆盖了"。两个窗口用
    同一个数，用户在 `HistoryDrawer` 里能回看到的那一段，与他能被告知的那一段因此
    是同一条。

    为什么删在这里而不是在合并分支里：普通覆盖也在推进窗口，而一张**只做普通覆盖**
    的图会攒着老记录永远不清——那正是"表会一直长"的那条反对意见。
    """
    conn.execute(
        "INSERT INTO mindmap_versions (map_id, version, content, saved_at, owner) "
        "VALUES (?, ?, ?, nowstamp(), ?) ON CONFLICT (map_id, version) DO NOTHING",
        (map_id, version, content, owner))
    conn.execute("DELETE FROM mindmap_versions WHERE map_id = ? AND version <= ?",
                 (map_id, version - KEEP_VERSIONS))
    conn.execute("DELETE FROM merge_conflicts WHERE map_id = ? AND version <= ?",
                 (map_id, version - KEEP_VERSIONS))


def _record_conflicts(conn: Conn, map_id: str, version: int,
                      conflicts: list[MergeConflict], *,
                      kept_by: str, lost_by: str) -> None:
    """把这次合并的**全部**冲突按受众落库（`merge_conflicts`）。

    两个 owner 在同一次合并里是常量：

      - `kept_by` = 触发这次合并的保存者（他的改动活了）；
      - `lost_by` = `server` 那一版的作者（他的改动没了）。

    ## 为什么 `lost_by` 为空时仍然落库

    空串是"不知道 `server` 那一版是谁写的"（加 `mindmaps.last_owner` 之前的老数据）。
    此时**不猜**——不编一个 owner 出来，那会让一个无辜的人收到别人的通知。但也不
    整批丢掉：`kept_by` 那一半是**确定知道的**，而"我覆盖了谁"这件事对触发者有真实
    用途（他得去跟对方说一句）。丢掉它等于用"一个字段不知道"否掉"另一个字段知道"。

    ## 为什么没有条数上限

    回执截到 `MAX_CONFLICTS_REPORTED` 是为了界面，而这里是**投递**：只落前 200 条
    时，第 201 条被覆盖的那个人永远收不到任何东西——那正是这一整套机制要消灭的形状。
    `merge_tree` 的 `sink` 因此交出的是截断前的全量。
    """
    if not conflicts:
        return
    conn.executemany(
        "INSERT INTO merge_conflicts (map_id, version, node_id, field, kind, kept, lost, "
        "detail, kept_by, lost_by, at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, nowstamp())",
        [(map_id, version, item.node_id, item.field, item.kind, item.kept, item.lost,
          item.detail, kept_by, lost_by) for item in conflicts])


def conflicts_for(map_id: str, *, owner: str | None = None, since: int = 0,
                  ) -> tuple[list[MergeConflictNotice], int]:
    """窗口内、**与 `owner` 有关**的冲突记录。返回（记录, 被截掉的条数）。

    ## "跟我有关"是两条不同的查询，措辞也不同

    一条记录记的是"节点 X 的 label，活下来的是 B 的值，没了的是 A 的值"。对 A 与对 B
    它意味着**相反的两件事**，所以 `role` 由**读的人是谁**决定，不是由记录本身决定：

      - `lost_by = 我` → `role = "lost"` → 界面上说"**你的一处改动被覆盖**"
      - `kept_by = 我` → `role = "kept"` → 界面上说"**你的一处改动覆盖了别人**"

    两条都返回。`kept` 那一面在触发者的保存回执里已经出现过一次（`MergeReport.
    conflicts`），这里再给一遍不是为了提醒，而是**让他知道该跟谁说一句**——d 档语义下
    "我赢了"是一个对方会察觉的事实，而"我覆盖了谁"只有服务端知道。

    ## `lost` 优先于 `kept`

    同一个人可以既是 `kept_by` 又是 `lost_by`（他连着保存两次、第二次基于旧版本）。
    这时判 `lost`：**"你的改动被覆盖了"是更要紧的那条信息**，而"你覆盖了你自己"没有
    信息量。SQL 里那个 `CASE WHEN lost_by = ? THEN 'lost' ELSE 'kept' END` 就是这一句。

    ## 为什么 `since` 是版本号而不是时间戳

    版本号是这张图上**单调**的那一个量，而时间戳在同一个 `nowstamp()` 精度内会撞
    （同一秒的两次保存）。客户端拿"我已经知道到哪一版"当游标，语义因此是精确的：
    `version > since`。它不是服务端的已读标记——那需要每人每图一行状态与一套清理
    规则，而它要解决的只是"同一件事说两遍"（见 `MergeConflictFeed` 的 docstring）。
    """
    me = _actor(owner)
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT version, node_id, field, kind, kept, lost, detail, kept_by, lost_by, "
            "at, CASE WHEN lost_by = ? THEN 'lost' ELSE 'kept' END AS role "
            "FROM merge_conflicts "
            "WHERE map_id = ? AND version > ? AND (lost_by = ? OR kept_by = ?) "
            "ORDER BY version, id",
            (me, map_id, since, me, me)).fetchall()
    total = len(rows)
    notices = [MergeConflictNotice(**row) for row in rows[:MAX_NOTICES_REPORTED]]
    return notices, max(0, total - MAX_NOTICES_REPORTED)


def update_map(
    map_id: str,
    version: int,
    content: DiagramContent,
    *,
    owner: str | None = None,
    allow_unowned: bool = False,
) -> UpdateOutcome:
    """保存。`verdict` 可能是 `"forbidden"`：这张图上你没有 `write` 档。

    归属判据在 `_access_verdict(need="write")`（与删除、成员管理共用同一个函数），版本
    比较在它之后：连"这张图现在是什么版本"都不该给一个没有写权限的人。

    `allow_unowned` 只给部署方：`owner = ''` 是迁移前的老行（那时还没有账号这件事），
    把无主的历史内容交给这台机器上第一个注册的人，是唯一能自洽的归属答案。

    ## 三条出口（这是第 ③ 环改的全部）

      - `version` 等于库里当前版本 → **普通覆盖**（`"updated"`）。与加这一环之前逐字节
        相同，只是顺手把被覆盖的那一版存成快照。
      - `version` 更旧、而那一版的快照还在 → **自动合并**（`"merged"` + 回执）。
        第 ② 环让两个人的保存都发得出去，这里让两次保存都不丢。
      - 快照不在了（版本太老，或这张图是加表之前的老数据）、或者合并给不出合法的树
        → **`"conflict"`**，路由层翻成 409，界面上那三选（覆盖 / 放弃 / 另存）原样还在。
        **这条兜底必须留着**：自动合并的前提是"我拿得到你基于的那一版"，而拿不到时
        唯一诚实的选择是不猜。

    ## 为什么循环

    `UPDATE ... WHERE version = ?` 是唯一的仲裁点：两个请求真的同时到，只有一个的
    `rowcount` 是 1。另一个会读到新版本、拿新的 `base`（还是请求里那个旧版本）重算一次
    合并——这就是"两个人同时按下保存"在数据库上的形状，不需要任何锁。
    """
    owner = _actor(owner)
    for _ in range(MERGE_ATTEMPTS):
        with closing(connect()) as conn, conn:
            verdict = _access_verdict(conn, map_id, owner, allow_unowned, need="write")
            if verdict != "mine":
                return UpdateOutcome(verdict)
            row = conn.execute(
                "SELECT version, content, last_owner FROM mindmaps WHERE id = ?",
                (map_id,)).fetchone()
            if row is None:
                return UpdateOutcome("missing")
            current = int(row["version"])
            if current == version:
                _snapshot(conn, map_id, current, row["content"], owner)
                result = conn.execute("""UPDATE mindmaps SET content = ?, version = version + 1,
                    updated_at = nowstamp(), last_owner = ?
                    WHERE id = ? AND version = ?""",
                    (content.model_dump_json(), owner, map_id, version))
                if result.rowcount:
                    return UpdateOutcome("updated")
                continue

            base_row = conn.execute(
                "SELECT content FROM mindmap_versions WHERE map_id = ? AND version = ?",
                (map_id, version)).fetchone()
            if base_row is None:
                return UpdateOutcome("conflict")
            base = _load_tree(base_row["content"])
            server = _load_tree(row["content"])
            if base is None or server is None or not isinstance(content, MindMapContent):
                # 形状不是树（鱼骨 / 流程 / 坏数据）。**不做半套合并**：给出"合并成功"
                # 的假象却丢掉一根骨，比留一条 409 让人肉选糟得多。
                return UpdateOutcome("conflict")
            # **`lost_by` = `server` 那一版是谁写的。** 这是整个投递机制的锚：没有它，
            # 那条"谁的改动没了"只能寄给触发合并的人（也就是 `kept_by` 本人），而被
            # 覆盖的那位永远收不到（`docs/SCOPE.md` §3.1.9 那个缺口）。
            #
            # 空串是**诚实值**：加这一列之前写下的版本没人知道作者是谁。此时
            # `_record_conflicts` 不会投递——与"拿不到 base 快照就回 409"同一条原则，
            # 不知道就不猜。它不影响本次合并的结果，只影响"谁被告知"。
            lost_by = row["last_owner"] or ""
            # 回执里的 `conflicts` 被截到 `MAX_CONFLICTS_REPORTED`，而这个列表拿**全部**：
            # 投递的读者与回执的读者不是同一批人（见 `merge_tree` 的 `sink` 注释）。
            conflicts: list[MergeConflict] = []
            try:
                merged, report = merge_tree(base, content, server,
                                            base_version=version,
                                            server_version=current, sink=conflicts)
            except MergeFailed:
                return UpdateOutcome("conflict")
            _snapshot(conn, map_id, current, row["content"], owner)
            result = conn.execute("""UPDATE mindmaps SET content = ?, version = version + 1,
                updated_at = nowstamp(), last_owner = ?
                WHERE id = ? AND version = ?""",
                (merged.model_dump_json(), owner, map_id, current))
            if result.rowcount:
                # **落库要排在 `rowcount` 之后**：这一下没抢到（另一个人刚落库）时
                # 循环会重算一次合并，那时这批记录属于一次没发生过的合并。
                _record_conflicts(conn, map_id, current + 1, conflicts,
                                  kept_by=owner, lost_by=lost_by)
                logger.info(
                    "自动合并导图：map_id=%s base=%s server=%s → %s（落地 %s 处 / 丢弃 %s 处"
                    " / 冲突 %s 条）", map_id, version, current, current + 1,
                    report.applied, report.dropped, len(report.conflicts))
                return UpdateOutcome("merged", report)
            # 又被人抢了一次：回到循环顶，用对方刚落库的那一版重新算。
            continue
    logger.warning("自动合并重试 %s 次仍未落地，退回 409：map_id=%s", MERGE_ATTEMPTS, map_id)
    return UpdateOutcome("conflict")


def delete_map(
    map_id: str,
    *,
    owner: str | None = None,
    allow_unowned: bool = False,
) -> str:
    """删掉一张图，**连同它那一份编辑账本**。返回 `"deleted"` / `"missing"` / `"forbidden"`。

    ## 账本一起删（`edit_events` 里 `map_id` 的那些行）

    这一条不是"顺手清干净"，是三个判据都指向同一个方向：

    1. **账本里没有一件事能独立成立**。`edit_events` 的每一列都是"那张图上某个位置
       发生了什么"——`node_id` 是那张图里的 id、`depth` 是那张图的层号、`subtree_size`
       量的是那张图的一棵子树。图没了，这些坐标全部指向一棵不存在的树，
       `edits.parent_ids()` 取出来的样本会教 `optimization/link.py` 往一个不存在的
       父节点下面挂东西。
    2. **"昨日编辑过的图数"走的就是这张表**（`edits.health()` 的 `COUNT(DISTINCT
       map_id)`）。留着孤儿行，那个数会把一张已经删掉的图算进去，而它本来是用来回答
       "这张表还在工作吗"的——一个被删除污染的分母会让那个探测器说谎。
    3. **"删了图还想看改了什么"这个场景救不回来**。`before` / `after` 是**摘要**不是
       内容（`"1800字"`，见建表注释），拿它拼不回那棵树；而唯一的读路径
       `GET /mindmaps/{id}/edits` 在 `map_id` 不存在时就是 404（`router.list_edits`
       先查 `get_map`）。保留下来只会是一批永远读不到的行。

    第四条理由是关于**不删什么**的：`memory_observations.map_id` / `profile_vectors`
    的 `map_id` 都不跟着删。前者是已经从事件里提炼出来的"这个人怎么做事"，那个事实
    不因为图被删就变成假的；后者那一列存的是**池键**（`run:<run_id>`），根本不是导图
    主键。两者都不在这张表的意义范围内。

    ## 权限

    `_access_verdict(need="manage")`：创建者、`manage` 成员、以及无主行上的部署方能删。
    **`write` 成员不能删**——写内容与毁掉整张图是两档（`write` 那一档存在的全部意义是
    "两个人能各改一次"，不包括"其中一个人能把图删掉"）。
    **路由层把它翻成 403 而不是 404**——读是共享的，非创建者看得见这张图，假装它
    不存在只会让他以为自己的图丢了。

    删除是不可逆的：没有软删、没有回收站。理由与"不提供回收站"这件事一致——
    需要留住的东西应该先"另存为"或导出（`POST /mindmaps/export`），而不是靠库里
    躺着一份用户以为已经删掉的副本。

    ## 成员行与版本快照一起删

    与账本同一个方向（上一条的三段判据全都适用）：`map_members` 的每一行都是"这张图上
    某个人能做什么"，图没了它就指向一个不存在的 `map_id`。而剩下的成员行更糟——它们
    不是"读不到的数据"，是**看起来仍然有效的授权**：哪天同 id 的图被重新建出来（导入
    一份旧 JSON 就可能），那几个陌生人立刻拿回了写权限，而没有人做过这一次授权。

    `mindmap_versions` 比成员行更危险，所以更要删：它是**合并的基**。哪一天同一个 `map_id`
    被重新建出来（导入一份旧 JSON、或者从备份恢复），留着旧快照会让下一次保存拿一棵
    **不属于这张图**的树当共同祖先去合并——合出来的东西既不是旧图也不是新图，而且它
    通得过契约校验，看起来完全正常。删掉之后那次保存退回 409（找不到基线），人肉三选
    是唯一不会造假的答案。
    """
    owner = _actor(owner)
    with closing(connect()) as conn, conn:
        verdict = _access_verdict(conn, map_id, owner, allow_unowned, need="manage")
        if verdict != "mine":
            return verdict
        conn.execute("DELETE FROM edit_events WHERE map_id = ?", (map_id,))
        conn.execute("DELETE FROM map_members WHERE map_id = ?", (map_id,))
        conn.execute("DELETE FROM mindmap_versions WHERE map_id = ?", (map_id,))
        # 冲突记录跟着版本快照走：它是"某一版的改动被谁覆盖"的记录，那一版没了它
        # 就没有指代对象。留下的形态比成员行更糟——同一个 `map_id` 被重建时，新图上
        # 会冒出一批"你的改动被覆盖了"，而那些事发生在**另一棵树**上。
        conn.execute("DELETE FROM merge_conflicts WHERE map_id = ?", (map_id,))
        # 译文与术语表一起删。**两条 SQL 内联在这里，不 import `translate.store`**：
        # 那个模块在模块级 import 本模块（它要 `connect`），在函数里 import 它会在
        # 本模块初始化到一半时被拉起来——而成环的后果是"删图偶尔 500"，只在某些
        # 导入顺序下出现。表名与列名在这里多写一次，代价远小于那个形状的故障；
        # `tests/test_translate_store.py` 里有一条用例钉着删图之后这两张表为空。
        #
        # 不删的后果与成员行、版本快照同一类：同一个 `map_id` 被重新建出来（导入
        # 一份旧 JSON、从备份恢复）时，这些译文会挂在一张**不属于它们**的图上——
        # 它们通得过所有校验、画得出来、看起来完全正常。
        conn.execute("DELETE FROM node_translations WHERE map_id = ?", (map_id,))
        conn.execute("DELETE FROM translation_glossary WHERE map_id = ?", (map_id,))
        conn.execute("DELETE FROM mindmaps WHERE id = ?", (map_id,))
    # 先删账本、再删图：四条在同一个事务里（`with conn` 提交），顺序本身不影响结果，
    # 但反过来会让"图已删、账本还在"这个中间态在日志/断点里看起来像一次成功的删除。
    logger.info("删除导图：id=%s（连带它的编辑账本、成员表与版本快照）", map_id)
    return "deleted"
