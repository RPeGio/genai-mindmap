"""数据库错误的**判据**：认 SQLSTATE，不认消息文本。

这一份存在的理由是一次方向相反的假象：

    本机 PG 的 `lc_messages = Chinese (Simplified)_China.936`
    → 唯一键冲突的消息是「重复键值违反唯一约束」→ 不含 `unique`
    → `"unique" in str(exc).lower()` 不成立 → 裸抛 `UniqueViolation`
    → 本机 `test_usernames_are_unique_ignoring_case` 红

    而 CI 的 `postgres:16` 是英文消息 → 判据成立 → 绿

"本地绿、CI 红"会有人去查；**"本机红、CI 绿"只会被读成环境问题**，于是那条真的
缺陷就一直在。所以这份用例的判据必须是"在任何 locale 下都成立"，而 CI 上没有中文
PG —— 于是**造**一条中文消息的异常。判据与真跑一遍中文 PG 完全一样：`sqlstate`
是协议层常量，`str(exc)` 是服务器按 `lc_messages` 渲染的文本，两者在真机上同源、
在假对象上可以分开摆。

第二条闸是静下来扫全仓的：`str(exc)` 这类判据**不许再出现**。它不是"这次改对了"，
是"下次写回去会红"。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.auth import store
from app.db import errors
from app.db.errors import UniqueViolation, is_unique_violation

PASSWORD = "password123"

APP = Path(__file__).resolve().parent.parent / "app"

#: PG 里"一条诊断字符串属于数据库语义"的词。判据只在这类词上做，不去猜业务异常
#: 的消息（`app/` 里那些 `assert "不在导图中" in str(exc)` 是业务断言，不在射程内）。
_DB_WORDS = ("unique", "duplicate", "constraint", "violat", "deadlock",
             "serializ", "already exists", "does not exist", "no such",
             "aborted", "is locked", "sqlstate")


# ---------------------------------------------------------------- 判据本身


def test_the_judgement_does_not_read_the_message():
    """中文消息 + `sqlstate=23505` → 仍然判定"唯一约束撞了"。

    ★ 这条用例钉住的是**判据不许依赖 locale**。旧判据（`"unique" in str(exc).lower()`）
    在这条上必然漏：中文消息里没有 `unique`。所以它能在**英文 CI 上**复现出
    本机那个红——比在 CI 里装一个中文 locale 的 PG 便宜，而钉住的判据一样。
    """
    exc = UniqueViolation("重复键值违反唯一约束「idx_users_username_lower」")
    assert "unique" not in str(exc).lower(), "前提：这条消息里没有 old judgement 认的词"
    assert is_unique_violation(exc) is True


def test_the_sqlstate_judgement_agrees_with_the_exception_class():
    """两种成立问法必须同结论：`sqlstate == "23505"` 与 `isinstance(..., UniqueViolation)`。

    psycopg 的 `UniqueViolation` 就是按 23505 注册的类，所以这条等价性在库的实现里
    是恒真的；写成用例是为了钉住"别把 `UniqueViolation` 换成更宽的基类"——换成
    `IntegrityError` 会把外键冲突也算成重名（下一条用例就是它）。
    """
    for text in ("重复键值违反唯一约束", "duplicate key value violates unique constraint"):
        exc = UniqueViolation(text)
        assert is_unique_violation(exc) is isinstance(exc, UniqueViolation) is True
        assert exc.sqlstate == errors.UNIQUE_VIOLATION


def test_another_integrity_error_is_not_a_taken_username():
    """外键冲突（23503）不是重名。把它说成"账号名被占用"，真缺陷就被一句话吞了。"""
    from psycopg import errors as pg_errors

    exc = pg_errors.ForeignKeyViolation(
        "插入或更新表「sessions」违反外键约束「sessions_user_id_fkey」")
    assert is_unique_violation(exc) is False


# ---------------------------------------------------------------- 调用点


class _ViolatingConn:
    """一条 `execute` 就一定抛的假连接。

    `create_user` 用的是 `with closing(_connect()) as conn, conn:`，所以这个假对象
    要有 `__enter__` / `__exit__` / `close` / `execute` 四样。异常在那里抛、由
    `create_user` 自己的 `except IntegrityError` 接住——所以测到的是**真的那段
    转换代码**，不是重新实现一遍判据。
    """

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def __enter__(self) -> "_ViolatingConn":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False

    def execute(self, *args, **kwargs):
        raise self._exc

    def close(self) -> None:
        pass


def test_create_user_converts_a_chinese_unique_violation(monkeypatch):
    """中文 locale 下注册重名 → 仍然是 409 `auth_username_taken`（不是裸的 23505）。"""
    exc = UniqueViolation("重复键值违反唯一约束「idx_users_username_lower」")
    monkeypatch.setattr(store, "_connect", lambda: _ViolatingConn(exc))
    with pytest.raises(store.AuthError) as caught:
        store.create_user("ivan", PASSWORD)
    assert caught.value.code == "auth_username_taken"
    assert caught.value.status == 409


def test_create_user_does_not_relabel_other_integrity_errors(monkeypatch):
    """别的完整性冲突必须原样抛出去——它会被 `main.py` 的兜底变成 500，那是真缺陷。"""
    from psycopg import errors as pg_errors

    exc = pg_errors.ForeignKeyViolation("违反外键约束")
    monkeypatch.setattr(store, "_connect", lambda: _ViolatingConn(exc))
    with pytest.raises(pg_errors.ForeignKeyViolation):
        store.create_user("judy", PASSWORD)


# ---------------------------------------------------------------- 全仓静态闸


def _is_stringified(node: ast.AST) -> bool:
    """`str(x)` 或 `str(x).lower()` / `.upper()` / `.strip()` / `.casefold()`。"""
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "str":
            return True
        if isinstance(node.func, ast.Attribute) and node.func.attr in {
                "lower", "upper", "strip", "casefold"}:
            return _is_stringified(node.func.value)
    return False


def _message_judgements(tree: ast.AST) -> list[tuple[int, str]]:
    """`"unique" in str(exc).lower()` 这一种形状：`in` 两侧 = 文本 + 常量词。"""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        if not any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            continue
        sides = [node.left, *node.comparators]
        if not any(_is_stringified(side) for side in sides):
            continue
        words = [side.value for side in sides
                 if isinstance(side, ast.Constant) and isinstance(side.value, str)]
        if any(word.lower().find(db_word) >= 0 for word in words for db_word in _DB_WORDS):
            hits.append((node.lineno, ast.unparse(node)))
    return hits


def test_no_code_judges_a_database_error_by_its_message():
    """`app/**/*.py` 里不许用消息文本判数据库错误。

    射程与边界写在 `_message_judgements` 上：它抓的是 `in` 比较里一侧是 `str(...)`、
    另一侧是含数据库语义词的字符串常量。**它抓不到** `str(exc).find("unique")`、
    `re.search("unique", str(exc))`、以及"先把消息存进变量再判"的绕道——那些形状
    今天一处都没有，为它们编判据只会长出假阳性。判据小一点、但每次 `in` 都看，
    比一条"大概能抓到"的宽判据有用。
    """
    offenders: list[str] = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, text in _message_judgements(tree):
            offenders.append(f"{path.relative_to(APP.parent).as_posix()}:{lineno}: {text}")
    assert not offenders, (
        "这些地方在用消息文本判数据库错误（换成 `exc.sqlstate`，"
        "判据见 app/db/errors.py 的 UNIQUE_VIOLATION）：\n  " + "\n  ".join(offenders))


def test_the_static_gate_would_catch_the_shape_it_replaced():
    """闸自己的反向验：把今天那行写回去，`_message_judgements` 必须报出来。

    没有这一条，上面那个 `assert not offenders` 在函数改名、AST 形状变化之后会
    变成一条永远为真的空断言——而"永远为真的闸"和没有闸在 CI 上没有区别。
    """
    sample = 'if "unique" not in str(exc).lower():\n    raise\n'
    hits = _message_judgements(ast.parse(sample))
    assert hits and hits[0][0] == 1
    # 而业务异常的消息断言不在射程内（`app/` 里没有，但形状必须能区分）。
    assert _message_judgements(ast.parse('assert "不在导图中" in str(exc)\n')) == []
