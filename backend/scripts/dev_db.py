r"""本地开发库的探测与建库 —— `start-dev.bat` 的第 2–4 步。

为什么有这个文件，而不是让 bat 直接调 `psql`
------------------------------------------------
脚本原来靠 `where psql.exe` 与 `%ProgramFiles%\PostgreSQL\*` 找客户端，两条都不命中就
中止。本机实测的两个反例都不是"没装 PG"：

  · 装在 `D:\\Postgre19`（安装包让选目录，很多人不选 Program Files）；
  · 免安装 zip 解压在 `F:\\RPeGio\\pg16\\dist\\pgsql\\bin`，`bin` 从没进过 PATH。

判据应该是"能不能连上库"，而不是"客户端在不在固定位置"——后端本来就依赖 `psycopg`，
第 1 步已经验过它在。于是把"探测/建库"收进一个 Python 文件：换机器、换安装方式、
换端口都不用再改 bat 里的字符串。

它不知道的事
------------
不猜口令。自动探测只试**本仓与官方安装包的公开约定**（见 `CANDIDATES`），试不通时
由调用方报"请设 MINDMAP_PG_DSN"，而不是去撞一串常见口令——那是爆破，且会写进日志。
"""

from __future__ import annotations

import argparse
import sys

#: 自动探测的候选。顺序即优先级，先命中先用。
#:
#: (端口, 用户, 口令, 理由)
#:   - 5432 + 口令 postgres：PostgreSQL 官方安装包 / 官方 docker 镜像的默认值，
#:     也是 `AGENTS.md` 与 `ci.yml` 用的那一组；它们是"没改过默认值"的另一种写法，
#:     不是密钥（`backend/scripts/no_secrets_baseline.json` 登记过）。
#:   - 55433 + 无口令：本机惯用端口（`AGENTS.md` 的 `MINDMAP_TEST_DSN` 缺省值、
#:     `backend/tests/conftest.py:190` 都指着它），`initdb -A trust` 起的免安装集群。
#:     它排在后面：能被信任认证接管，说明机器上有人显式起过这个集群。
#:   - 5432 + 无口令：部分发行版（含本机 PG 19）对 127.0.0.1 也开了 trust。
CANDIDATES: tuple[tuple[int, str, str, str], ...] = (
    (5432, "postgres", "postgres", "官方默认口令"),
    (55433, "postgres", "", "本机惯用端口（trust）"),
    (5432, "postgres", "", "本机 5432 的 trust 认证"),
)

HOST = "127.0.0.1"


def _dsn(port: int, user: str, password: str, database: str) -> str:
    auth = f"{user}:{password}" if password else user
    return f"postgresql://{auth}@{HOST}:{port}/{database}"


def _connect(dsn: str, timeout: float = 3.0):
    """连一次就关。异常原样上抛，由调用方决定要不要继续试下一个候选。"""
    import psycopg

    conn = psycopg.connect(dsn, connect_timeout=timeout)
    conn.close()


def _reason(exc: BaseException) -> str:
    """把 psycopg 的异常压成一行。口令错与"服务没起"要能区分开，否则人照着改会改错方向。"""
    text = str(exc).strip().splitlines()
    first = text[0] if text else type(exc).__name__
    return first[:160]


def cmd_probe(args: argparse.Namespace) -> int:
    dsn = _dsn(args.port, args.user, args.password, args.database)
    try:
        _connect(dsn)
    except Exception as exc:  # noqa: BLE001 — 探测路径要把失败原因交回去
        print(f"unreachable: {_reason(exc)}", flush=True)
        return 1
    print(f"ok: {args.port}", flush=True)
    return 0


def cmd_autodetect(args: argparse.Namespace) -> int:
    """逐个候选试连 `postgres` 库，第一个通的把 `port user password` 打到 stdout。"""
    tried: list[str] = []
    for port, user, password, why in CANDIDATES:
        dsn = _dsn(port, user, password, "postgres")
        try:
            _connect(dsn)
        except Exception as exc:  # noqa: BLE001
            tried.append(f"  - 127.0.0.1:{port}（{why}）: {_reason(exc)}")
            continue
        # 口令里有空格会让 bat 的 for /f 切不开，直接拒绝（本仓所有候选都没有）
        if " " in password or " " in user:
            tried.append(f"  - 127.0.0.1:{port}: 口令含空格，无法回报给 bat")
            continue
        # 空口令用 `-` 占位：`for /f` 遇到连续空白会把后面的字段整体前移，
        # 于是 token 2 拿到的是空、token 3 拿到的是端口号。bat 侧还原 `-` 为空串。
        print(f"{port} {user} {password or '-'}", flush=True)
        return 0

    print("no candidate answered:", flush=True)
    for line in tried:
        print(line, flush=True)
    return 1


def cmd_ensure(args: argparse.Namespace) -> int:
    """幂等建库。连的是同机的 `postgres` 库——目标库不存在时只能从那里建。"""
    import psycopg

    admin = _dsn(args.port, args.user, args.password, "postgres")
    target = _dsn(args.port, args.user, args.password, args.db)
    try:
        conn = psycopg.connect(admin, connect_timeout=5.0, autocommit=True)
    except Exception as exc:  # noqa: BLE001
        print(f"admin-unreachable: {_reason(exc)}", flush=True)
        return 1

    try:
        with conn.cursor() as cur:
            cur.execute("select 1 from pg_database where datname = %s", (args.db,))
            exists = cur.fetchone() is not None
            if not exists:
                # 库名来自 .env / 环境变量 / 参数，不能直接拼进 SQL 语句串。
                # `create database` 不接受参数化标识符，所以走 `psycopg.sql.Identifier`。
                from psycopg import sql

                cur.execute(sql.SQL("create database {}").format(sql.Identifier(args.db)))
                print(f"created: {args.db}", flush=True)
            else:
                print(f"exists: {args.db}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"create-failed: {_reason(exc)}", flush=True)
        conn.close()
        return 1
    finally:
        if not conn.closed:
            conn.close()

    # 建完再连一次目标库：`create database` 成功但连不上是"权限/协议"级别的另一类问题，
    # 只报 created 会让人以为下一步必然成功。
    try:
        _connect(target, timeout=5.0)
    except Exception as exc:  # noqa: BLE001
        print(f"target-unreachable: {_reason(exc)}", flush=True)
        return 1
    print(f"ready: {args.port}", flush=True)
    return 0


def cmd_split(args: argparse.Namespace) -> int:
    """把 DSN 拆成 bat 能 `for /f` 切的五个字段：port user password db ok。

    bat 里切不了 URL（`:` `/` `@` 都是分隔符，而且口令可以没有），所以先在
    Python 侧拆。`ok` 放在最后是为了让人一眼看出前四个是不是可信。
    """
    from urllib.parse import parse_qs, unquote, urlsplit

    try:
        parts = urlsplit(args.dsn)
        port = parts.port or 5432
        user = unquote(parts.username or "postgres")
        password = unquote(parts.password or "")
        database = unquote(parts.path.lstrip("/") or "postgres")
        # `postgresql:///mindmaps?host=/var/run/postgresql` 这种 unix socket 写法
        # 在 Windows 上没有意义，但不必在这里拒绝——探不通时 probe 会给出原因。
        if parts.query:
            query = parse_qs(parts.query)
            if "host" in query and not parts.hostname:
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"split-failed: {exc}", flush=True)
        return 1

    if not user or not database:
        print("split-failed: DSN 里缺用户名或库名", flush=True)
        return 1

    # 空格会让 bat 的 for /f 默认分隔切错，直接判不可用而不是静默截断。
    if any(" " in field for field in (user, password, database)):
        print("split-failed: 用户名/口令/库名里含空格，bat 无法解析", flush=True)
        return 1

    # bat 的 `for /f` 按空白切分，**空字段会把后面的 token 整体前移**：
    # `55433 postgres  mindmaps 1` 里 token 3 拿到的是 mindmaps 而不是口令。
    # 所以空口令写成 `-`（口令里不可能只有这一个字符还能撞上，且本仓候选都没有口令），
    # 由 bat 侧还原成空串。
    print(f"{port} {user} {password or '-'} {database} 1", flush=True)
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    """把 DSN 里口令打码后打出来。

    为什么要这个子命令：脚本在"人给了 MINDMAP_PG_DSN"那条路上直接把 DSN 打到终端，
    而终端输出会进日志、进聊天记录、进截图。`no_secrets` 那道闸管的是**仓库**，
    管不到终端。打码在 Python 侧做是因为 bat 里改不了 URL 中间那一段。
    """
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(args.dsn)
    if parts.password is None:
        print(args.dsn, flush=True)
        return 0
    netloc = f"{parts.username}:***@{parts.hostname}"
    if parts.port:
        netloc += f":{parts.port}"
    print(urlunsplit(parts._replace(netloc=netloc)), flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="本地开发库的探测与建库")
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser("probe", help="只测连接，不改任何东西")
    probe.add_argument("--port", type=int, required=True)
    probe.add_argument("--user", default="postgres")
    probe.add_argument("--password", default="")
    probe.add_argument("--database", default="postgres")
    probe.set_defaults(func=cmd_probe)

    auto = sub.add_parser("autodetect", help="按 CANDIDATES 顺序找一台能连的")
    auto.set_defaults(func=cmd_autodetect)

    ensure = sub.add_parser("ensure", help="幂等建目标库并验证能连")
    ensure.add_argument("--port", type=int, required=True)
    ensure.add_argument("--user", default="postgres")
    ensure.add_argument("--password", default="")
    ensure.add_argument("--db", required=True)
    ensure.set_defaults(func=cmd_ensure)

    split = sub.add_parser("split", help="把 DSN 拆成 port user password db ok")
    split.add_argument("--dsn", required=True)
    split.set_defaults(func=cmd_split)

    show = sub.add_parser("show", help="打印口令打码后的 DSN")
    show.add_argument("--dsn", required=True)
    show.set_defaults(func=cmd_show)

    return parser


def main(argv: list[str] | None = None) -> int:
    # bat 侧用 `for /f` 读 stdout，而 Windows 控制台默认代码页是 GBK/cp936：
    # 不显式改 UTF-8，中文报错会在被读回时变成乱码（`clean_guest_maps.py` 踩过同一个坑）。
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="replace")

    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
