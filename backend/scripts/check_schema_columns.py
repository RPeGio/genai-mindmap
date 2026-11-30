"""DDL 与补列列表的列集合一致性 —— 把一句注释变成一道闸。

## 这道闸补的那个洞

2026-11-28 合并 PG 那一版时，对方那份 `app/db/schema.py` 是从四天前的 base 抄的，
没有本仓新增的 `edit_events.parent_id`。而 `edits.record()` 的 INSERT 带着这一列，
于是每条 INSERT 都抛 `no such column`，被 `record()` 自己的 `except Exception` 吞成
一条 warning：**编辑事件静默丢失**，现象只是"改动统计一直是 0"。当时只有"读代码 +
对照旧 `_ensure_columns`"才找得到——那就是没有闸。

`INCREMENTAL_COLUMNS` 正是为这件事写的（老库补列）：`CREATE TABLE IF NOT EXISTS`
对已存在的表什么都不做，所以老库永远长不出新列。**DDL 管新库、补列表管老库，
两处必须同时写**——这句要求在 `schema.py` 里以注释形式存在了很久，见下面判据。

## 判据（四条，纯静态，不连库）

1. `INCREMENTAL_COLUMNS` 的每个表名 ∈ `DDL` 里 `CREATE TABLE IF NOT EXISTS` 的表名集合
2. `INCREMENTAL_COLUMNS[表]` 的每个列名 ∈ 该表 `CREATE TABLE` 的列集合
3. 方向单向：`INCREMENTAL ⊆ DDL`。反方向（DDL 有、补列表没有）是**正常的**，
   不报——补列表只管"老库缺的那几列"，不是"完整镜像"。
4. **同一件事的第三个副本**：`ensure_columns(conn, 表, {"列": 声明})` 的每一处
   **字面量调用点**，它的列也必须在 DDL 里（`edits.py` 的 `parent_id`、
   `memory/store.py` 的 `owner` 就是这种调用）。判据与 ①–③ 同一条：
   补的列不在 DDL 里 = 新库缺这一列，只有老库被补到。传变量的调用（`init_schema()`
   里那个 `ensure_columns(conn, table, columns)` 是对 `INCREMENTAL_COLUMNS` 的遍历）
   不参与——那不是一份新的清单，它的内容已经由 ①–③ 判过。

## 第二道判据（同一件事的另一半）：同名表多处建表，列集合必须一致

`app/**` 里有 16 张表**各被建两遍**：`app/db/schema.py` 一份（真正在跑的那份），
以及 `auth/store.py`、`memory/store.py`、`settings/store.py`、`prefs/*`、
`knowledge/*` 各自 `ensure_schema` 里一份（生产路径上没人调，但它们是**完整的建表
DDL**，`schema.py` 的模块 docstring 自己写着"改列时两处一起改"）。

判据：**同一个表名出现在 ≥2 处 `CREATE TABLE` 时，列集合必须相同。**

这两处为什么会分叉、分叉了为什么没人发现：生产与全部用例都走 `init_schema()`，
**另一份从来不被执行**。改它不会让任何用例变红，而它看起来就是"那张表的建表语句"。
这正是 `parent_id` 那次事故的形态（那一列当时只在一处被补，另一处的 DDL 里没有）。
红了的两种处置：两处一起改，或者**删掉不跑的那份**（后者更好，`schema.py` 的
docstring 里就写着"新代码不要照着抄"）。

## 解析可靠性：解析不出来就红

DDL 是 SQL 字符串，不是结构化数据，所以这套判据的立足点是"把 SQL 文本解析成表名 +
列名"。解析器只认一种形状：`CREATE TABLE [IF NOT EXISTS] 名字 ( … )`，列 = **顶层
逗号**切分后第一 token，跳过 `UNIQUE` / `PRIMARY KEY` / `FOREIGN KEY` / `CHECK` /
`CONSTRAINT` / `EXCLUDE` 这些表级约束；列名两边的 `"` 剥掉（`library_chunks."end"`
是保留字，见 `schema.py` 模块 docstring 最后一节）。

**认"以 `CREATE TABLE` 开头"的字符串**，不认"句中出现这个词"：`app/main.py` 的
docstring 与 `mindmaps/repository.py` 的注释里都出现过这个词，按"出现即算"会把它们
判成解析失败（假红），而那不是这条判据要抓的形状。

**解析不出来一律红，不跳过。** 跳过等于"这一条判不了，而判不了在终端上看不出来"
——那与"判过了、没问题"打印出来一模一样，正是这个仓库反复吃过的那种假绿。三种情形：
`DDL` / `INCREMENTAL_COLUMNS` 不是"字符串元组 / 字面量字典"；某条 `CREATE TABLE`
括号不配平或切出来一列都没有；表名里还留着 `{占位符}`（f-string 引用了别的模块的
常量，本脚本解析不到）。三种都会打印**具体哪一条、在哪一行**。

**两个已经踩过的坑**（都在真仓库上暴露过，各留一条约束）：

- f-string 的每一段在语法树上也是**独立节点**。不排除它们，`"CREATE TABLE IF NOT
  EXISTS "` 这一段会被当成一条"有开头没形状"的语句报红。
- 表级约束里**可以有空格**（`UNIQUE(map_id, parent_id)`）。按 `split()[0]` 取词会切出
  一个叫 `UNIQUE(map_id,` 的假列，而列集合里一旦混进假列，两边写法不同（`UNIQUE(a,b)`
  vs `UNIQUE(a, b)`）就假红。约束判定取的是**首个标识符**，不是首个空白段。

## 跑法

    cd backend && python scripts/check_schema_columns.py          # 只看读数
    cd backend && python scripts/check_schema_columns.py --gate   # CI 用，有问题就非零
"""
from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
SCHEMA = APP / "db" / "schema.py"

DDL_NAME = "DDL"
INCREMENTAL_NAME = "INCREMENTAL_COLUMNS"

#: 表级约束：切出来的条目以这些词开头就不是列。
CONSTRAINT_WORDS = frozenset({"UNIQUE", "PRIMARY", "FOREIGN", "CHECK",
                              "CONSTRAINT", "EXCLUDE"})

_CREATE_TABLE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.I)
#: **以 `CREATE TABLE` 开头**才算"这是一条建表语句"。写在句中的提及不算——
#: `app/main.py` 的 docstring 与 `mindmaps/repository.py` 的注释里都出现过这个词，
#: 按"出现即算"会把它们判成解析失败（假红），而那不是这条判据要抓的形状。
_CREATE_START = re.compile(r"^\s*CREATE\s+TABLE\b", re.I)
#: 一条建表体里的条目的**首个词**（列名或表级约束的关键字）。
_LEADING_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: 没解析掉的 f-string 占位符。
_UNRESOLVED = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


class ParseError(Exception):
    """一条 SQL 字符串解析不出"表名 + 列名"。**这类失败一律算红**（见文件头）。"""


# ---------------------------------------------------------------- AST 取 SQL

def _string_value(node: ast.AST, consts: dict[str, str]) -> str | None:
    """把 `str` 字面量或 f-string 还原成文本；解析不到就返回 None。

    f-string 里只认两种成分：字符串常量，和指向模块级字符串常量的 `{NAME}`
    （`memory/store.py` 的 `f"CREATE TABLE IF NOT EXISTS {ITEM_TABLE} ("` 就是它）。
    """
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if not isinstance(node, ast.JoinedStr):
        return None
    parts: list[str] = []
    for piece in node.values:
        if isinstance(piece, ast.Constant) and isinstance(piece.value, str):
            parts.append(piece.value)
        elif isinstance(piece, ast.FormattedValue) and isinstance(piece.value, ast.Name):
            name = piece.value.id
            if name not in consts:
                return None
            parts.append(consts[name])
        else:
            return None
    return "".join(parts)


def _callee(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _const_str(node: ast.expr | None, consts: dict[str, str]) -> str | None:
    """一个表达式如果是"字符串字面量，或指向模块级字符串常量的名字"，取出它的值。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    return None


def module_strings(tree: ast.AST) -> dict[str, str]:
    """模块级的字符串常量（`NAME = "x"` 与 `NAME: T = "x"` 两种写法都认）。"""
    found: dict[str, str] = {}
    for node in getattr(tree, "body", ()):
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if not isinstance(target, ast.Name) or value is None:
            continue
        text = _string_value(value, {})
        if text is not None:
            found[target.id] = text
    return found


def _assign_node(tree: ast.AST, name: str) -> tuple[ast.expr | None, int]:
    """模块级 `NAME = …` / `NAME: T = …` 的右值与行号。"""
    for node in getattr(tree, "body", ()):
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if isinstance(target, ast.Name) and target.id == name:
            return value, node.lineno
    return None, 0


# ---------------------------------------------------------------- SQL 解析

def _split_top_level(body: str) -> list[str]:
    """按**顶层**逗号切分建表体（括号内、引号内的逗号不切）。"""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in body:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            items.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf)
    if tail.strip():
        items.append(tail)
    return items


def _body_of(sql: str, open_paren: int) -> str:
    """取出 `(` 起、与它配对的那个 `)` 之间的文本。不配平就抛 ParseError。"""
    depth = 0
    quote: str | None = None
    for index in range(open_paren, len(sql)):
        ch = sql[index]
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return sql[open_paren + 1:index]
    raise ParseError("建表语句的括号不配平（找不到与 `(` 配对的 `)`）")


def parse_create_table(sql: str) -> tuple[str, list[str]] | None:
    """SQL 文本 → (表名, 列名列表)。不是建表语句时返回 None。

    解析不出来抛 `ParseError`——**这是本脚本最要紧的一条约定**：判不了必须可见。
    """
    if not _CREATE_START.search(sql):
        return None
    match = _CREATE_TABLE.search(sql)
    if match is None:
        raise ParseError("以 `CREATE TABLE` 开头，但不是 `CREATE TABLE [IF NOT EXISTS] 名字 (`"
                         "这一种形状，解析不出表名")
    table = match.group(1)
    if _UNRESOLVED.search(table):
        raise ParseError(f"表名里留着没解析掉的占位符：{table}")
    body = _body_of(sql, match.end() - 1)
    columns: list[str] = []
    for item in _split_top_level(body):
        item = item.strip()
        if not item:
            raise ParseError("建表体里切出一个空条目（多余的逗号？）")
        #: 表级约束用**首个词**判，不能用 `item.split()[0]`：`UNIQUE(map_id, parent_id)`
        #: 里有空格，切出来的第一段是 `UNIQUE(map_id,`，它不在约束词表里，于是那条
        #: 约束会被当成一个叫 `UNIQUE(map_id,` 的列——两边写法一旦不同（一边写成
        #: `UNIQUE(a,b)`、一边写成 `UNIQUE(a, b)`），同名表的列集合就会假红。
        word = _LEADING_WORD.match(item)
        if word and word.group(0).upper() in CONSTRAINT_WORDS:
            continue
        head = item.split(None, 1)[0]
        name = head.strip('"').strip("`")
        if _UNRESOLVED.search(name):
            raise ParseError(f"列名里留着没解析掉的占位符：{name}")
        columns.append(name)
    if not columns:
        raise ParseError("建表体里切不出一列")
    if len(set(columns)) != len(columns):
        raise ParseError(f"同一列名出现了两次：{columns}")
    return table, columns


# ---------------------------------------------------------------- 三处数据

def ddl_tables(path: Path) -> tuple[dict[str, list[str]], list[str]]:
    """`DDL` 元组 → 表名 → 列名列表。返回 (表, 问题)。"""
    table = ast.parse(path.read_text(encoding="utf-8-sig"))
    value, lineno = _assign_node(table, DDL_NAME)
    if value is None:
        return {}, [f"{path.name}:{lineno or 0} 找不到模块级 `{DDL_NAME}`（判不了，算红）"]
    if not isinstance(value, (ast.Tuple, ast.List)):
        return {}, [f"{path.name}:{lineno} `{DDL_NAME}` 不是元组/列表（解析不出，算红）"]
    consts = module_strings(table)
    found: dict[str, list[str]] = {}
    problems: list[str] = []
    for element in value.elts:
        sql = _string_value(element, consts)
        where = f"{path.name}:{getattr(element, 'lineno', lineno)}"
        if sql is None:
            problems.append(f"{where} `{DDL_NAME}` 里有一条不是字符串字面量（解析不出，算红）")
            continue
        try:
            parsed = parse_create_table(sql)
        except ParseError as exc:
            problems.append(f"{where} 建表语句解析不出：{exc}")
            continue
        if parsed is None:
            continue  # 索引之类的非建表语句，不参与判据
        name, columns = parsed
        if name in found:
            problems.append(f"{where} 表名 `{name}` 在本文件的 DDL 里出现了两次")
        found[name] = columns
    if not found:
        problems.append(f"{path.name} 里一条 `CREATE TABLE` 都没解析出来（判不了，算红）")
    return found, problems


def incremental_columns(path: Path) -> tuple[dict[str, dict[str, str]], list[str]]:
    """`INCREMENTAL_COLUMNS` → 表名 → 列名 → 声明。返回 (字典, 问题)。"""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    value, lineno = _assign_node(tree, INCREMENTAL_NAME)
    if value is None:
        return {}, [f"{path.name}:{lineno or 0} 找不到模块级 `{INCREMENTAL_NAME}`"
                    f"（判不了，算红）"]
    if not isinstance(value, ast.Dict):
        return {}, [f"{path.name}:{lineno} `{INCREMENTAL_NAME}` 不是字面量字典"
                    f"（解析不出，算红）"]
    found: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    for key, item in zip(value.keys, value.values):
        where = f"{path.name}:{getattr(key or item, 'lineno', lineno)}"
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            problems.append(f"{where} `{INCREMENTAL_NAME}` 的表名键不是字符串字面量")
            continue
        if not isinstance(item, ast.Dict):
            problems.append(f"{where} 表 `{key.value}` 的补列不是字面量字典"
                            f"（解析不出，算红）")
            continue
        columns: dict[str, str] = {}
        for col_key, col_value in zip(item.keys, item.values):
            if not (isinstance(col_key, ast.Constant) and isinstance(col_key.value, str)):
                problems.append(f"{where} 表 `{key.value}` 里有一个补列名不是字符串字面量")
                continue
            if _string_value(col_value, {}) is None:
                problems.append(f"{where} 表 `{key.value}` 的列 `{col_key.value}` "
                                f"声明不是字符串字面量")
                continue
            columns[col_key.value] = _string_value(col_value, {}) or ""
        found[key.value] = columns
    return found, problems


def schema_sites(app_root: Path) -> tuple[list[tuple[str, str, list[str]]], list[str]]:
    """`app/**` 里所有建表语句 → [(位置, 表名, 列名)]，以及解析问题。"""
    sites: list[tuple[str, str, list[str]]] = []
    problems: list[str] = []
    for path in sorted(app_root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError) as exc:  # pragma: no cover - 仓库自身
            problems.append(f"{path.relative_to(app_root.parent).as_posix()} 解析不了：{exc}")
            continue
        consts = module_strings(tree)
        rel = path.relative_to(app_root.parent).as_posix()
        #: f-string 的每一段在语法树上也是独立节点。不排除它们的话，一段
        #: `"CREATE TABLE IF NOT EXISTS "` 会被当成一条"有开头没形状"的语句报红。
        pieces = {id(piece) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)
                  for piece in node.values}
        for node in ast.walk(tree):
            if id(node) in pieces:
                continue
            sql = _string_value(node, consts) if isinstance(
                node, (ast.Constant, ast.JoinedStr)) else None
            if sql is None or not _CREATE_START.search(sql):
                continue
            where = f"{rel}:{getattr(node, 'lineno', 0)}"
            try:
                parsed = parse_create_table(sql)
            except ParseError as exc:
                problems.append(f"{where} 建表语句解析不出：{exc}")
                continue
            if parsed is None:
                continue
            name, columns = parsed
            sites.append((where, name, columns))
    return sites, problems


def ensure_column_problems(app_root: Path,
                          ddl: dict[str, list[str]]) -> tuple[list[str], int]:
    """④ `ensure_columns(conn, 表, {"列": 声明})` 的每个字面量调用点 → 列必须在 DDL 里。

    为什么它单列一条：`INCREMENTAL_COLUMNS` 不是"补列"的唯一副本。`edits.py` 给
    `edit_events` 补 `parent_id` 是**自己调** `ensure_columns` 的——那份清单与
    `schema.py` 的 DDL 之间原本没有任何东西互相提醒，而它正是那次事故里"两边不一致"
    的另一侧。返回 (问题, 核对过的列数)。
    """
    problems: list[str] = []
    checked = 0
    for path in sorted(app_root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError):  # pragma: no cover - 仓库自身
            continue
        consts = module_strings(tree)
        rel = path.relative_to(app_root.parent).as_posix()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _callee(node.func) == "ensure_columns"):
                continue
            if len(node.args) < 3 or not isinstance(node.args[2], ast.Dict):
                continue  # `init_schema()` 里那个遍历调用不算一份清单
            where = f"{rel}:{node.lineno}"
            table = _const_str(node.args[1], consts)
            if table is None:
                problems.append(f"④ {where} 的 `ensure_columns` 表名解析不出（判不了，算红）")
                continue
            for key in node.args[2].keys:
                column = _const_str(key, consts)
                if column is None:
                    problems.append(f"④ {where} 的 `ensure_columns` 列名解析不出"
                                    f"（判不了，算红）")
                    continue
                checked += 1
                if table not in ddl:
                    problems.append(f"④ {where} 给表 `{table}` 补列，而 DDL 里没有这张表")
                elif column not in ddl[table]:
                    problems.append(f"④ {where} 给表 `{table}` 补的列 `{column}` 不在该表 "
                                    f"DDL 的列集合里（新库缺这一列，只有老库被补到）")
    return problems, checked


# ---------------------------------------------------------------- 判据

def column_problems(ddl: dict[str, list[str]],
                    incremental: dict[str, dict[str, str]]) -> list[str]:
    """① 表名 ∈ DDL、② 列名 ∈ 该表、③ 单向 INCREMENTAL ⊆ DDL。"""
    problems: list[str] = []
    for table, columns in sorted(incremental.items()):
        if table not in ddl:                                  # ①
            problems.append(f"① 补列表的表 `{table}` 不在 DDL 里"
                            f"（DDL 建不出这张表，补列无处可补）")
            continue
        for column in sorted(columns):                        # ②
            if column not in ddl[table]:
                problems.append(f"② 表 `{table}` 的补列 `{column}` 不在该表 DDL 的列集合里"
                                f"（新库缺这一列，只有老库被补到）")
    pairs_wanted = {(table, column)
                    for table, columns in incremental.items() for column in columns}
    pairs_have = {(table, column) for table, cols in ddl.items() for column in cols}
    missing = sorted(pairs_wanted - pairs_have)               # ③
    for table, column in missing:
        problems.append(f"③ 单向不成立：`({table}, {column})` 在补列表里、不在 DDL 里")
    return problems


def duplicate_table_problems(sites: list[tuple[str, str, list[str]]]) -> list[str]:
    """同一个表名在 ≥2 处建表时，列集合必须相同。"""
    grouped: dict[str, list[tuple[str, list[str]]]] = {}
    for where, table, columns in sites:
        grouped.setdefault(table, []).append((where, columns))
    problems: list[str] = []
    for table, entries in sorted(grouped.items()):
        if len(entries) < 2:
            continue
        base_where, base_columns = entries[0]
        base = set(base_columns)
        for where, columns in entries[1:]:
            current = set(columns)
            if current == base:
                continue
            only_base = sorted(base - current)
            only_here = sorted(current - base)
            problems.append(
                f"同名表 `{table}` 两处建表的列集合不一致：{base_where} 独有 {only_base}；"
                f"{where} 独有 {only_here}")
    return problems


def report(schema_path: Path = SCHEMA,
           app_root: Path = APP) -> tuple[list[str], dict[str, object]]:
    """全部问题 + 供打印的读数。"""
    ddl, ddl_problems = ddl_tables(schema_path)
    incremental, inc_problems = incremental_columns(schema_path)
    sites, site_problems = schema_sites(app_root)
    ensure_problems, ensured = ensure_column_problems(app_root, ddl)
    problems = [*ddl_problems, *inc_problems, *site_problems]
    problems += column_problems(ddl, incremental)
    problems += ensure_problems
    problems += duplicate_table_problems(sites)

    grouped: dict[str, int] = {}
    for _where, table, _columns in sites:
        grouped[table] = grouped.get(table, 0) + 1
    stats = {
        "ddl_tables": len(ddl),
        "ddl_columns": sum(len(columns) for columns in ddl.values()),
        "incremental_tables": len(incremental),
        "incremental_columns": sum(len(columns) for columns in incremental.values()),
        "sites": len(sites),
        "duplicated_tables": sum(1 for count in grouped.values() if count > 1),
        "only_in_app": sorted(set(grouped) - set(ddl)),
        "cross_checked": sum(len(columns) for columns in incremental.values()),
        "ensured_columns": ensured,
    }
    return problems, stats


def main(argv: list[str] | None = None,
         schema_path: Path = SCHEMA,
         app_root: Path = APP) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate", action="store_true",
                        help="有问题时非零退出（CI 用）")
    args = parser.parse_args(argv)

    problems, stats = report(schema_path, app_root)
    print(f"DDL：{stats['ddl_tables']} 张表 / {stats['ddl_columns']} 列"
          f"（{schema_path.name}）；补列：{stats['incremental_tables']} 张表 / "
          f"{stats['incremental_columns']} 个")
    print(f"① 表名 ∈ DDL、② 列名 ∈ 该表、③ 单向 INCREMENTAL ⊆ DDL"
          f"（交叉核对 {stats['cross_checked']} 对）；④ `ensure_columns` 字面量补列 "
          f"{stats['ensured_columns']} 列")
    print(f"同名表多处建表：{stats['sites']} 处建表语句，其中 "
          f"{stats['duplicated_tables']} 张表被建了两遍以上")
    if stats["only_in_app"]:
        print(f"只在模块里建、DDL 里没有的表：{', '.join(stats['only_in_app'])}")

    if problems:
        print(f"\n问题（{len(problems)}）：")
        for item in problems:
            print(f"  {item}")
        if args.gate:
            print("\n[fail] DDL 与补列表必须说同一件事：补列表的表与列都得在 DDL 里，"
                  "同名表的多处建表列集合必须一致。")
            return 1
        return 0
    print("\n[ok] DDL 与补列表一致；同名表的多处建表列集合一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
