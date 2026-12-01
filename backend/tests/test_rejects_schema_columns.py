"""`scripts/check_schema_columns.py --gate` 的 rejects 用例。

这道闸要能在**四种**输入上红，少一种它就会在某一天静默放过：

1. 补列表里的表名不在 DDL 里；
2. 补列表里的列名不在该表的 DDL 列集合里；
3. 某条 `CREATE TABLE` **解析不出来**（"判不了"也算红——不然删掉最难的那条样本
   就能让闸变绿）；
4. 同一个表名在两处建表、列集合不一致（这一轮从全仓扫描里挑出来真做成闸的那条，
   见 `docs/SCRIPT-HYGIENE.md`）。

最后一条是真仓库的第一形态：16 张表各被建两遍（`app/db/schema.py` 一份、各模块
`ensure_schema` 一份），而生产的表只由前者建——两处分叉时没有任何用例会红。
"""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_schema_columns as gate  # noqa: E402

_DDL_OK = '''\
"""最小 schema（测试用）：一张表 + 一张补列表。"""

DDL: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS mindmaps (
        id      TEXT PRIMARY KEY,
        content TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS edit_events (
        id        bigserial PRIMARY KEY,
        map_id    TEXT NOT NULL,
        parent_id TEXT,
        UNIQUE(map_id, parent_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_edit_events_map ON edit_events(map_id)",
)

INCREMENTAL_COLUMNS: dict[str, dict[str, str]] = {
    "edit_events": {"parent_id": "TEXT"},
}
'''

#: 一条括号不配平的建表语句。`schema.py` 里永远不会长这样，但"解析不出来"这一档
#: 必须有反例——否则把解析器写成"看不懂就跳过"也不会有人发现。
_DDL_UNPARSABLE = '''\
"""最小 schema（测试用）：一张括号不配平的表。"""

DDL: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS mindmaps (
        id      TEXT PRIMARY KEY,
        content TEXT NOT NULL
    """,
)

INCREMENTAL_COLUMNS: dict[str, dict[str, str]] = {}
'''

#: 同一个表名在两处建表、列集合不同（少一列 `parent_id`）。
_SITE_WITHOUT_PARENT = '''\
"""测试用：另一个模块自己建的同一张表，少一列。"""

_CREATE = """CREATE TABLE IF NOT EXISTS edit_events (
    id     bigserial PRIMARY KEY,
    map_id TEXT NOT NULL
)"""
'''


def _schema(app_root: Path, text: str = _DDL_OK) -> Path:
    """把这份 `schema.py` 写进**被扫的那棵树里**（`app/db/schema.py`）。

    为什么必须写进去而不是放到别处：第 ④ 条判据比的是"同名表的多处建表"，两处都
    得在扫描范围里。真仓库里 `schema.py` 自己就是 `app/` 下的一处，测试夹具必须同形，
    否则那一条判据在夹具上永远是"只有一处"、看起来像绿。
    """
    path = app_root / "db" / "schema.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _app(tmp_path: Path, name: str = "app") -> Path:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    return root


def test_rejects_a_table_name_that_is_not_in_the_ddl(tmp_path: Path) -> None:
    """① 表名不在 DDL 里：补列无处可补（`CREATE TABLE IF NOT EXISTS` 不会建它）。"""
    app = _app(tmp_path)
    schema = _schema(app, _DDL_OK.replace('"edit_events": {"parent_id": "TEXT"}',
                                         '"ghost_table": {"parent_id": "TEXT"}'))
    assert gate.main(["--gate"], schema_path=schema, app_root=app) == 1


def test_rejects_a_column_name_that_is_not_in_the_table(tmp_path: Path) -> None:
    """② 列名不在该表里 —— 这就是 `parent_id` 那次事故的形状（新库缺这一列）。"""
    app = _app(tmp_path)
    schema = _schema(app, _DDL_OK.replace('{"parent_id": "TEXT"}',
                                         '{"parent_id": "TEXT", "nope": "TEXT"}'))
    assert gate.main(["--gate"], schema_path=schema, app_root=app) == 1


def test_rejects_a_create_table_statement_it_cannot_parse(tmp_path: Path) -> None:
    """③ 解析不出来也算红：跳过等于"这一条判不了，而判不了看不出来"。"""
    app = _app(tmp_path)
    schema = _schema(app, _DDL_UNPARSABLE)
    assert gate.main(["--gate"], schema_path=schema, app_root=app) == 1


def test_rejects_two_create_table_sites_that_disagree(tmp_path: Path) -> None:
    """④ 同名表两处建表、列集合不一致（本轮新做的那条闸）。"""
    app = _app(tmp_path)
    schema = _schema(app)
    (app / "other_store.py").write_text(_SITE_WITHOUT_PARENT, encoding="utf-8")
    assert gate.main(["--gate"], schema_path=schema, app_root=app) == 1


def test_passes_when_the_two_sites_agree(tmp_path: Path) -> None:
    """正例（造出来的）：同一张表两处建表、列集合相同 → 绿。

    少了这一条，上面四条可以靠"永远红"过。
    """
    app = _app(tmp_path)
    schema = _schema(app)
    (app / "other_store.py").write_text(
        _SITE_WITHOUT_PARENT.replace("    map_id TEXT NOT NULL",
                                     "    map_id    TEXT NOT NULL,\n"
                                     "    parent_id TEXT"), encoding="utf-8")
    assert gate.main(["--gate"], schema_path=schema, app_root=app) == 0


def test_the_gate_passes_on_the_real_checkout() -> None:
    """真仓库同样要绿：21 张表 / 163 列、补列 3 个、16 张表被建两遍。"""
    assert gate.main(["--gate"]) == 0
