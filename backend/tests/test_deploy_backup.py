"""`deploy/backup.sh` 的两条硬约束——2026-11-30 那次"连续三天零备份"的根因。

事故经过（ECS 实测，`/var/log/genai-mindmap/backup.log` 全文只有两行）：

    /usr/local/bin/genai-mindmap-backup: line 40: pg_isready: command not found
    2026-11-30 03:20:01 连不上 MINDMAP_PG_DSN 指向的 PostgreSQL，备份未执行

PG 迁移（v0.8.0, 11-28）之后这个脚本每天 03:20 跑、每天失败、每天留一行——
而它失败的样子与"这台机器还没起库"一模一样，于是三天没人看。两个独立原因：

1. **PATH**。PGDG 把客户端装在 `/usr/pgsql-16/bin`，cron 的 PATH 只有
   `/sbin:/bin:/usr/sbin:/usr/bin`。`pg_dump` 恰好在 `/usr/bin` 留了 alternatives
   链接、`pg_isready` 没有——所以"手敲 `pg_dump` 能跑"一直掩盖着它。
2. **身份**。cron 以 root 跑；DSN 不写 user 时 peer 认证拿运行者的系统用户名映射
   角色，而 PG 里没有 `root`。实测 `FATAL: role "root" does not exist`。

第三个问题让前两个不可见：`pg_isready` 被当成"能不能导"的判据，但它不认证、也不看
库存不存在（实测 root 身份 exit 0、不存在的库也 exit 0），唯一能回答的是"端口有人听"。

这个文件不执行脚本（CI 没有 pg 客户端，跑了也只是在测环境），只钉住脚本文本里
那几条形状。它们静态可判，改回去就红。
"""
from __future__ import annotations

import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent.parent / "deploy" / "backup.sh"


def _text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _lines() -> list[str]:
    return _text().splitlines()


def _code_lines() -> list[tuple[int, str]]:
    """只留"可能是命令"的行：去掉注释与打日志的 echo/printf。

    日志文案里写 `pg_dump` 是在解释失败，不是调用它——判据一旦把文案算进来，
    以后每改一句提示都得改测试。
    """
    out: list[tuple[int, str]] = []
    for number, line in enumerate(_lines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.split(None, 1)[0] in ("echo", "printf", "case", "local", "readonly"):
            continue
        out.append((number, line.split(" #", 1)[0]))
    return out


def test_pg_commands_never_start_a_statement():
    """`pg_*` 命令不能裸着出现在命令位置——cron 的 PATH 里没有 `/usr/pgsql-16/bin`。

    裸调用在交互式 shell 里能跑（因为 `/usr/bin/pg_dump` 有 alternatives 链接），
    在 cron 里就是 `command not found`；而那种红长得像"环境没配好"，实际是脚本错了。

    命令位置不只是行首：事故那行原文就是 `if ! pg_isready -q --dbname="$DSN"; then`
    ——`if !` 后面一样是裸调用。所以判据看"斜杠或 `$` 之前紧挨着的那个词"。
    """
    offenders: list[str] = []
    for number, line in _code_lines():
        for match in re.finditer(r"(?<![\w/$.])(pg_dump|pg_restore|pg_isready|psql)\b", line):
            tail = line[match.end():]
            # `pg_dump --dbname=...` 是真调用；`pg_dump（` 或 `pg_dump 是` 是文案
            if not re.match(r"\s+(--|-)", tail):
                continue
            offenders.append(f"  deploy/backup.sh:{number}: {line.strip()[:90]}")
            break
    assert not offenders, (
        "这些 pg 命令裸着出现在命令位置，在 cron 的 PATH 下会 `command not found`：\n"
        + "\n".join(offenders)
        + "\n应经 $PG_DUMP / $PG_RESTORE 这类变量调用（解析逻辑见脚本第 1 节）。"
    )


def test_client_binaries_are_resolved_to_absolute_paths():
    """两个可执行文件都得先解析成绝对路径，再由变量调用。"""
    text = _text()
    assert "PG_BIN" in text, "少了 PG_BIN 解析（不写死版本目录，服务端升级后仍能跑）"
    assert 'PG_DUMP="${PG_BIN:+$PG_BIN/}pg_dump"' in text, "PG_DUMP 没有按 PG_BIN 拼绝对路径"
    assert 'PG_RESTORE="${PG_BIN:+$PG_BIN/}pg_restore"' in text, "PG_RESTORE 同上"
    assert '"$PG_DUMP" --dbname=' in text, "调用处应经 \"$PG_DUMP\"，不是裸命令"
    # 找不到时要退出并说清装法，不能"降级成别的版本继续导"
    assert "MINDMAP_PG_BIN" in text, "应允许用 MINDMAP_PG_BIN 覆盖探测结果"
    assert re.search(r'if \[\[ ! -x "\$PG_DUMP" \]\]; then', text), "找不到 pg_dump 的分支不见了"


def test_privileges_are_dropped_when_the_dsn_has_no_user():
    """以 root 且 DSN 不带 `@`（没写 user）时，必须降权到服务的系统用户。

    peer 认证下 root 没有对应 role，`pg_dump` 直接 `FATAL: role "root" does not exist`。
    这不是"可能失败"，是**一定**失败——所以要换身份，而不是重试。
    """
    text = _text()
    assert re.search(r'\$EUID"?\s*-eq\s*0', text), "少了 `EUID -eq 0` 这个判据"
    assert re.search(r'\$DSN"?\s*!=\s*\*"@"\*', text), "少了「DSN 里没写 user」这个判据"
    assert "runuser" in text, "降权路径里少了 runuser（cron/dash 环境里 sudo 可能不可用）"
    assert "sudo -n -u" in text, "降权路径里少了 `sudo -n -u` 兜底"
    assert "MINDMAP_APP_USER" in text, "服务用户名应可覆盖，别写死 genai"


def test_pg_isready_is_not_a_gate():
    """`pg_isready` 不能当"能不能导"的判据。

    实测：它不认证（root 身份 exit 0），也不看库存不存在（`no_such_db` 也 exit 0）。
    拿它当 gate，等于用一个只回答"端口有人听"的探测去代替真正的判断——而真正的
    失败（认证、库不存在、客户端版本过旧）全被挡在身后。事故日志就是这么来的。
    """
    offenders = [
        f"  deploy/backup.sh:{number}: {line.strip()[:90]}"
        for number, line in _code_lines()
        # `-x "$candidate/pg_isready"` 是探测可执行文件在不在，不是拿它当判据
        if "pg_isready" in line and "-x " not in line
    ]
    assert not offenders, (
        "pg_isready 又被当成判据了（它只回答「端口有人听」，不看认证与库是否存在）：\n"
        + "\n".join(offenders)
    )


def test_failures_name_the_cause_and_leave_no_half_file():
    """失败必须分因说话，且删掉半截 dump。

    截断的 dump 比没有更糟：保留策略会把它当成一份"正常备份"留十四天，等真要恢复
    时才发现它是废的。
    """
    text = _text()
    assert 'rm -f "$OUT"' in text, "失败分支必须删掉半截文件"
    for hint in ("does not exist", "database", "server version", "Connection refused"):
        assert hint in text, f"失败分类里漏了 `{hint}` 这一类"


def test_legacy_sqlite_backups_are_called_out():
    """SQLite 时代的 `.db.gz` 不会被 pg 的保留策略碰到，也不该冒充 PG 备份。"""
    assert "db.gz" in _text(), "日志里应说明目录下还躺着 SQLite 时代的 .db.gz"
