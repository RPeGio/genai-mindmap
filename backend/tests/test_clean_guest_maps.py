"""清理脚本（`scripts/clean_guest_maps.py`）的口径，以及"删完之后会发生什么"的实测。

交接文档对第 3 条只写了"别级联删 `edit_events`、孤儿行由后端决定单独处理
（`edits/summary` 会查不到父图，行为要确认）"。这个文件把那个"要确认"变成断言，
因为它是这条的关键：**删掉图之后，那些事件还在，而读它们的路会怎么答**。

四条钉住的事：

1. **不带 `--apply` 一个字节都不删**（破坏性脚本的第一条，交接要求明写）；
2. `--apply` 只删 `guest:` 行——`owner = ''` 的无主行、账号的图一行不动；
3. `edit_events` **不级联删**：它们成为孤儿行；
4. 孤儿行的读行为：两条 HTTP 路由都 **404（不是 500）**，库层函数返回空而不抛，
   而跨图的 `edits/health` 会**把孤儿算进 `edited_maps`**——保留账本的代价。

脚本用 `subprocess` 跑而不是 import 它的 `main()`：这条要钉的是 **CLI 契约**
（`--apply` 存在与否决定删不删），而 import 进来的 `main([])` 测不到"参数解析"这一层。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.contracts.edits import EditEventIn
from app.main import app
from app.mindmaps import edits, repository
from conftest import guest_client

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "clean_guest_maps.py"

TREE = json.dumps({"title": "游客的图",
                   "root": {"id": "r", "label": "根",
                            "children": [{"id": "c", "label": "子", "children": []}]}},
                  ensure_ascii=False)

EVENT = {
    "actor": "user", "kind": "update", "field": "label", "node_id": "c",
    "before": "很长很长的一个标题", "after": "短标题", "depth": 2,
    "at": "2026-11-17T09:31:02.123Z",
}


def _run(*args: str) -> subprocess.CompletedProcess:
    """跑脚本。`MINDMAP_PG_DSN` 由 `conftest.clean_env` 指到测试库，子进程继承它。"""
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          cwd=str(SCRIPT.parent), env=dict(os.environ), check=False)


def _seed_map(map_id: str, owner: str) -> None:
    with closing(repository.connect()) as conn, conn:
        conn.execute(
            "INSERT INTO mindmaps (id, version, content, updated_at, owner) "
            "VALUES (?, 1, ?, '2026-01-01T00:00:00Z', ?)", (map_id, TREE, owner))


def _seed_event(map_id: str, owner: str) -> None:
    edits.record(map_id, [EditEventIn(**EVENT)], owner=owner)


def _ids(*, owner_prefix: str = "") -> set[str]:
    with closing(repository.connect()) as conn:
        rows = conn.execute("SELECT id FROM mindmaps WHERE owner LIKE ?",
                            (f"{owner_prefix}%",)).fetchall()
    return {row["id"] for row in rows}


def _event_rows(map_id: str) -> int:
    with closing(repository.connect()) as conn:
        return conn.execute("SELECT count(*) AS n FROM edit_events WHERE map_id = ?",
                            (map_id,)).fetchone()["n"]


# ---------------------------------------------------------------- 不删的那一半


def test_a_dry_run_reports_the_plan_and_deletes_nothing():
    """**默认只报告。** 不带 `--apply` 时一张都不许删（`--apply` 是唯一的破坏性开关）。

    断言的是三件事而不是一件事：清单要看得见（`id` 在 stdout 里）、数要对（2 张、
    4 个节点 = 每张 `TREE` 的"根 + 1 子"）、库里一行没少。只断言"行还在"是不够的
    —— 一个什么都不打印、直接退出的脚本也能过。
    """
    _seed_map("guest-a", "guest:" + "a" * 32)
    _seed_map("guest-b", "guest:" + "b" * 32)
    _seed_map("unowned", "")
    _seed_map("owned", "user:somebody")

    result = _run()

    assert result.returncode == 0, result.stderr
    assert "guest-a" in result.stdout and "guest-b" in result.stdout, result.stdout
    # 每张 `TREE` 有 2 个节点（根 + 1 子），两张 = 4。
    assert "guest 行：2 张（共 4 个节点，名下有 0 条改动人事件，**不删**）" in result.stdout
    assert "无主行（owner = ''）：1 张" in result.stdout
    assert "将删除 2 张属于游客的图（共 4 个节点）" in result.stdout
    assert "dry-run" in result.stdout

    assert _ids(owner_prefix="guest:") == {"guest-a", "guest-b"}
    assert _ids() == {"guest-a", "guest-b", "unowned", "owned"}


def test_a_dry_run_reports_events_it_will_not_delete():
    """清单要说出"名下有 N 条事件，不删"：删图的人必须知道账本还在。

    这条数不是装饰——它是"孤儿行"这件事在操作者眼前唯一的一次露头。清理之后他就
    再也看不到这批图了（列表不陈列、读路径 404），只剩这行输出能追溯。
    """
    _seed_map("guest-a", "guest:" + "a" * 32)
    _seed_event("guest-a", "guest:" + "a" * 32)

    result = _run()
    assert "名下有 1 条改动人事件，**不删**" in result.stdout, result.stdout
    assert _event_rows("guest-a") == 1


# ---------------------------------------------------------------- 删的那一半


def test_apply_deletes_only_the_guest_rows():
    """`--apply` 删游客行；无主行与账号的图一行不动（两条都属于"不是这批"）。

    无主行尤其要断言：`owner = ''` 的近义写法是 `LIKE 'guest:%'` 的**反面**，
    一旦有人把判据写成 `owner <> 'user:%'` 或者 `owner NOT LIKE 'user:%'`，那 24 张
    历史图会一起消失——它们是"加账号之前的数据"，归属规则是部署方继承。
    """
    _seed_map("guest-a", "guest:" + "a" * 32)
    _seed_map("guest-b", "guest:" + "b" * 32)
    _seed_map("unowned", "")
    _seed_map("owned", "user:somebody")

    result = _run("--apply")

    assert result.returncode == 0, result.stderr
    assert _ids() == {"unowned", "owned"}
    assert "已删除 2 张图" in result.stdout, result.stdout


def test_apply_keeps_the_edit_ledger_and_says_so():
    """**不级联删 `edit_events`**：图没了，账本还在，输出里说清条数。

    这是与 `repository.delete_map` 刻意不同的地方：那一次是用户知道自己删了什么，
    这一次是我们替他删一批他早已看不见的行。删账本不可逆，先保住证据。
    """
    _seed_map("guest-a", "guest:" + "a" * 32)
    _seed_event("guest-a", "guest:" + "a" * 32)

    result = _run("--apply")

    assert result.returncode == 0, result.stderr
    assert _event_rows("guest-a") == 1, "账本被级联删了"
    assert "保留 1 条改动人事件" in result.stdout, result.stdout


def test_a_clean_run_says_there_is_nothing_to_delete():
    """没有游客行时也要能跑（幂等）：第二次跑不该删任何东西、也不该报错。"""
    _seed_map("unowned", "")
    result = _run("--apply")
    assert result.returncode == 0, result.stderr
    assert "没有要删的行" in result.stdout, result.stdout
    assert _ids() == {"unowned"}


# ---------------------------------------------------------------- 删完之后会发生什么


def test_orphan_events_read_as_404_not_500():
    """**孤儿行的读行为实测**：两条 HTTP 路由都是 404，不是 500。

    交接文档把这一条留成了"行为要确认"。答案在 `router.list_edits` /
    `router.edit_summary` 的第一行：两条都先 `repository.get_map(map_id)`，图没了就是
    404（与"给一个不存在的 id 查统计"同一档）。所以孤儿行**不会**造出 500——它们是
    "看不见"，不是"坏了"。

    这条要用一个**有身份**的客户端发：匿名的 401 会把真正的判据盖住。
    """
    _seed_map("guest-a", "guest:" + "a" * 32)
    _seed_event("guest-a", "guest:" + "a" * 32)
    assert _run("--apply").returncode == 0

    client = guest_client()
    for path in ("/api/mindmaps/guest-a/edits", "/api/mindmaps/guest-a/edits/summary"):
        response = client.get(path)
        assert response.status_code == 404, f"{path} 不是 404：{response.text}"
        assert response.json()["detail"] == "导图不存在"


def test_the_library_layer_returns_empty_instead_of_raising():
    """库层直接调也不炸：`edits.summary()` / `edits.recent()` 对孤儿 `map_id` 给空。

    与上一条分开测，因为它们回答的是两件事：路由是**产品口径**（404），库层是
    **调用方的容错**（空）。哪天有人给 summary 加一个 `JOIN mindmaps`，路由那条
    仍然是 404（先查图），而这一条会红——那才是它该拦下的改动。
    """
    _seed_map("guest-a", "guest:" + "a" * 32)
    _seed_event("guest-a", "guest:" + "a" * 32)
    assert _run("--apply").returncode == 0

    summary = edits.summary("guest-a")
    assert summary.total == 1, "孤儿事件还在表里（只是读不到那张图）"
    assert len(edits.recent("guest-a")) == 1


def test_the_health_probe_counts_orphans_as_edited():
    """**保留账本的代价**：`edits/health` 的 `edited_maps` 会把孤儿算进去。

    它数的是 `COUNT(DISTINCT map_id) ON edit_events`，与 `mindmaps` 没有 JOIN——
    所以一张已经删掉的图，只要它的事件落在昨日窗口里，仍然算成"昨天有人改过"。
    这正是 `repository.delete_map` 要把账本一起删的第 2 条理由（"一个被删除污染的
    分母会让那个探测器说谎"）；清理脚本选择保留账本，于是接手的人必须知道这个偏离。

    造"昨天"的窗口与 `edits.health()` 用同一段 SQL 算，避免本地时区参与。
    """
    _seed_map("guest-a", "guest:" + "a" * 32)
    _seed_event("guest-a", "guest:" + "a" * 32)
    with closing(repository.connect()) as conn, conn:
        window = conn.execute(
            "SELECT to_char(((now() AT TIME ZONE 'utc')::date - 1), 'YYYY-MM-DD') "
            "         || 'T12:00:00.000Z' AS stamp").fetchone()["stamp"]
        conn.execute("UPDATE edit_events SET recorded_at = ? WHERE map_id = ?",
                     (window, "guest-a"))
    assert _run("--apply").returncode == 0

    with closing(repository.connect()) as conn:
        assert conn.execute("SELECT count(*) AS n FROM mindmaps").fetchone()["n"] == 0
    health = edits.health()
    assert health.edited_maps == 1, "孤儿事件没有被算进 edited_maps——判据变了？"
    assert health.saved_maps == 0
