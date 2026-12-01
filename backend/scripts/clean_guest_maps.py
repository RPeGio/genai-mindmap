"""一次性清理：删掉 `mindmaps` 表里属于游客的图（`owner LIKE 'guest:%'`）。

**默认只报告，不删。** `--apply` 才真删——一次性破坏性脚本的价值全在"跑之前能看清
要删什么"，所以清单永远先打一遍，`--apply` 只是把同一份清单执行掉。

## 为什么这批行必须清

2026-12 之前游客能往服务端写图。那些行**没有任何读者**：列表按成员过滤，游客的列
表是空的（他的 owner 是 `guest:<自己那个 uuid>`，cookie 换一次就换一个 uuid）；账号
用户看不到别人的图；游客本人换台浏览器也再看不见它。写入口关掉之后，它们变成"永远
没人能读、也永远没人能写"的行——不是休眠的数据，是**永久孤儿**。

所以这不是"卫生工作"，是关掉写入口的**必然后果**：只做停机不做清理，等于把一批
已经没人能读的行钉在库里。

## 三条约束（都写在这里，因为脚本本身读不出发动机）

1. **不级联删 `edit_events`。** 用户删图时会连账本一起删（`repository.delete_map`），
   那一次是**用户知道自己删了什么**；这一次是我们替他删一批他早已看不见的行。账本
   记录的是"谁在什么时候改了什么"，删了没有任何地方能还原，所以先保住证据，孤儿
   行怎么处理交给后面的决定（见下面「删完之后会发生什么」）。要连账本一起删的话，
   那不该由这个脚本顺手做——`DELETE FROM edit_events WHERE map_id IN (...)` 写一次
   就够，但它会不可逆地丢掉那批历史。
2. **`owner = ''` 的无主行不动。** 那是"加账号之前"的数据，归属规则是部署方继承
   （`repository._access_verdict` 的 `allow_unowned and holder == ""`），与游客行是
   两回事：一个是没人认领但有归属规则，一个是写进去的人自己都认不回来。
3. **`map_members` / `mindmap_versions` 跟着删。** 它们是这张图的属主数据（"谁能动
   它"与"它上一版长什么样"），不是历史证据。留下的 `mindmap_versions` 更糟：那是
   游客内容的完整副本，等于"删了但内容还在"。

## 删完之后会发生什么（实测，见 `tests/test_clean_guest_maps.py`）

- `GET /api/mindmaps/{id}/edits` 与 `.../edits/summary` → **404，不是 500**：两条
  路由都先 `repository.get_map(map_id)`，图没了就是 404。
- 库层的 `edits.summary(map_id)` / `edits.recent(map_id)` 直接调 → 空结果，不抛。
- `GET /api/mindmaps/edits/health` → 200，但它的 `edited_maps` 是
  `COUNT(DISTINCT map_id) ON edit_events`，**孤儿行会被算进去**。这条读数从此偏大：
  那个数回答的是"这张表还在工作吗"，而在孤儿行存在期间，它会把已经删掉的图算成
  "昨天有人改过"。这是保留账本的代价，也是"这批孤儿该单独处理"这件事的具体形态。

## 跑法

    cd backend
    python scripts/clean_guest_maps.py            # 只报告
    python scripts/clean_guest_maps.py --apply    # 真删

库地址走 `MINDMAP_PG_DSN`（与全站同一个入口，`app/db/pool.py`）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

#: 以 `__file__` 为锚。脚本可能从任何 cwd 被调起（CI、部署机的
#: `python backend/scripts/...`），而 `import app.*` 需要 `backend/` 在 sys.path 上。
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

#: 游客 owner 的前缀（`auth/owner.py` 的 `current_owner()` 写出来的形状）。
GUEST_PREFIX = "guest:"


def _count_nodes(content: str) -> int:
    """这棵树有几个节点。

    解析不出来按 0 计、**不抛**：`content` 是历史数据，可能是一版今天解不动的旧串。
    清理脚本不该因为一张图的正文读不动就整批停下——那张图仍然该被删，只是它的节点数
    报成 0（清单里看得见，人工核对时能对上号）。
    """
    try:
        tree = json.loads(content)
    except (TypeError, ValueError):
        return 0
    if not isinstance(tree, dict):
        return 0
    stack = [tree.get("root") or {}]
    nodes = 0
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        nodes += 1
        children = node.get("children")
        if isinstance(children, list):
            stack.extend(children)
    return nodes


def _plan(conn) -> list[dict]:
    """要删哪些行。顺序按 `updated_at`：最老的在前，人工核对时它是"最早那批试用的"。"""
    rows = conn.execute(
        "SELECT id, owner, content, updated_at FROM mindmaps"
        " WHERE owner LIKE ? ORDER BY updated_at, id",
        (f"{GUEST_PREFIX}%",)).fetchall()
    return [{"id": row["id"], "owner": row["owner"],
             "nodes": _count_nodes(row["content"]),
             "updated_at": row["updated_at"]} for row in rows]


def _count_unowned(conn) -> int:
    return conn.execute("SELECT count(*) AS n FROM mindmaps WHERE owner = ''").fetchone()["n"]


def _count_events(conn, map_ids: list[str]) -> int:
    """这批图名下的改动人事件条数（**不会删**，只报数）。"""
    if not map_ids:
        return 0
    placeholders = ", ".join("?" for _ in map_ids)
    row = conn.execute(
        f"SELECT count(*) AS n FROM edit_events WHERE map_id IN ({placeholders})",
        tuple(map_ids)).fetchone()
    return row["n"]


def main(argv: list[str] | None = None) -> int:
    # 输出一律 UTF-8。Windows 控制台默认按 ANSI 代码页（本机是 GBK / cp936）编码，
    # 而本轮文里全是中文标点与「」——按 GBK 写出去，任何按 UTF-8 读它的调用方都会
    # 在第一个生僻标点处 `UnicodeDecodeError`。真实的调用方就有一个：测试
    # `tests/test_clean_guest_maps.py::_run()` 用 `encoding="utf-8"` 收 stdout，
    # 于是 5 条用例在本机红、在 Linux CI 绿（那边 locale 就是 UTF-8）——又一次
    # "判据依赖本机 locale"。改在这一侧，因为它是唯一知道自己在往管道里写字的人。
    # `reconfigure` 在不是 TextIOWrapper 的 stdout 上不存在（被捕获/替换时），
    # 所以取不到就跳过：那时编码也不归这个进程管。
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="删掉 mindmaps 表里属于游客的图（默认只报告，--apply 才真删）。")
    parser.add_argument("--apply", action="store_true",
                        help="真删。缺省只打印清单，一个字节都不写。")
    args = parser.parse_args(argv)

    # 这里才 import `app.*`：模块顶层 import 会让本文件在没有依赖的环境里连 `--help`
    # 都打不开，而"看一眼参数"不该需要装整套。
    from app.db.conn import Conn
    from app.db.pool import get_pool

    pool = get_pool()
    conn = Conn(pool.getconn(), pool)
    try:
        plan = _plan(conn)
        nodes = sum(item["nodes"] for item in plan)
        unowned = _count_unowned(conn)
        events = _count_events(conn, [item["id"] for item in plan])

        for item in plan:
            print(f"  {item['id']}  {item['owner']}  {item['nodes']} 节点  {item['updated_at']}")
        print(f"guest 行：{len(plan)} 张（共 {nodes} 个节点，"
              f"名下有 {events} 条改动人事件，**不删**）")
        print(f"无主行（owner = ''）：{unowned} 张 —— 不动。"
              "那是加账号之前的数据，归属规则是部署方继承，与游客行是两回事。")

        if not args.apply:
            print(f"\n将删除 {len(plan)} 张属于游客的图（共 {nodes} 个节点）。"
                  "这是 dry-run：一个字节都没写。加 --apply 才真删。")
            return 0

        if not plan:
            print("\n没有要删的行。")
            return 0

        with conn:  # Conn 的 with 是 SQLite 语义：成功 commit、异常 rollback，不关连接
            for item in plan:
                # 每一条都带 `owner LIKE` 的二次判据：清单是几秒前读的，这几秒里
                # 万一有人把某一行改归了账号（不可能，但判据不该依赖"不可能"），
                # 那一条会**留在库里**而不是被误删。
                conn.execute("DELETE FROM mindmap_versions WHERE map_id = ?", (item["id"],))
                conn.execute("DELETE FROM map_members WHERE map_id = ?", (item["id"],))
                conn.execute("DELETE FROM mindmaps WHERE id = ? AND owner LIKE ?",
                             (item["id"], f"{GUEST_PREFIX}%"))
        print(f"\n已删除 {len(plan)} 张图（共 {nodes} 个节点）；"
              "`map_members` / `mindmap_versions` 一并删。")
        print(f"保留 {events} 条改动人事件（不级联删：那批记录的是「谁在什么时候改了"
              "什么」，删了没有任何地方能还原）。它们现在是孤儿行——"
              "`GET /mindmaps/{id}/edits` 与 `edits/summary` 对它们都是 404（两条路由"
              "先查图），不会 500。")
        return 0
    finally:
        conn.close()
        # 池要显式关：脚本是个短命进程，不关的话它在解释器退出时等 worker 自己收工
        # （实测每条命令多 5 秒，而这条脚本的调用方式就是"跑一次就走"）。
        pool.close()


if __name__ == "__main__":
    raise SystemExit(main())
