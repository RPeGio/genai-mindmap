"""`deploy/install.sh` 的版本标记：只许有一个来源。

事故经过（2026-12-05 清理时确认）：`/opt/genai-mindmap/DEPLOYED_VERSION` 由
`install.sh` 从源码目录 `git describe --tags` 自动写，不给 `--version` 时回退读它。
这套设计**只在 git clone 部署里成立**：

- 首个 self-hosted runner CD 上线后，源码包是 `git archive` 打的（`.github/workflows/deploy.yml`），
  包里没有 `.git` → `git describe` 必然失败 → 文件从那天起再没被刷新过；
- 线上那份因此一直停在 `v0.4.8-deploy-3-g40e7e02`，而 `/api/health` 报的是真实版本
  （当时 v1.0.3）。两个数都"看起来具体"，谁先看到谁得答案。

删掉它的理由不是"文件过期了"，而是**回退链本身会把猜错包装成具体值**：`unknown`
至少是诚实的，一个停在半年前的 tag 不是。所以三条一起钉住——不写、不读、并且
顺手删掉老机器上的残留。

这个文件不执行脚本（CI 没有部署环境，跑了也只是在测环境），只钉住脚本文本里
那几条形状。它们静态可判，改回去就红。
"""
from __future__ import annotations

import re
from pathlib import Path

DEPLOY = Path(__file__).resolve().parent.parent.parent / "deploy"
INSTALL = DEPLOY / "install.sh"
CD_APPLY = DEPLOY / "cd-apply.sh"


def _code_lines(path: Path) -> list[tuple[int, str]]:
    """只留"可能是命令"的行：去掉空行与纯注释行。"""
    out: list[tuple[int, str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        out.append((number, stripped))
    return out


def test_install_script_never_writes_the_version_marker():
    """不许再写 `DEPLOYED_VERSION`：CD 的 `git archive` 包里没有 .git，写了也写不对。

    判据看"重定向到那个路径"，而不是"文本里出现过这个名字"——注释与 `rm -f`
    都会正常提到它。
    """
    offenders = [
        f"  deploy/install.sh:{number}: {line[:90]}"
        for number, line in _code_lines(INSTALL)
        if "DEPLOYED_VERSION" in line and re.search(r">\s*\"?\$OPT_DIR/DEPLOYED_VERSION", line)
    ]
    assert not offenders, (
        "install.sh 又开始写 DEPLOYED_VERSION 了。版本唯一来源是 --version 写进 env 的 "
        "MINDMAP_VERSION；CD 的包里没有 .git，这个文件只会写进一个错的短哈希：\n"
        + "\n".join(offenders)
    )
    # 连 git describe 都不该出现在版本标记附近——它一旦回来，上面那条重定向就会跟着回来
    assert "describe --tags" not in INSTALL.read_text(encoding="utf-8"), (
        "install.sh 里又出现了 `git describe --tags`：它只对 git clone 部署有效，"
        "对 CD 的 git archive 包永远失败"
    )


def test_install_script_never_reads_the_version_marker():
    """不许再回退去读那个文件：读到的只会是过期值，比 `unknown` 更误导。"""
    text = INSTALL.read_text(encoding="utf-8")
    readers = [
        f"  deploy/install.sh:{number}: {line[:90]}"
        for number, line in _code_lines(INSTALL)
        if "DEPLOYED_VERSION" in line and "rm -f" not in line
    ]
    assert not readers, (
        "install.sh 里 DEPLOYED_VERSION 只允许出现在 `rm -f` 那一行（清残留）。"
        "其余任何读/写都会让徽章显示一个看起来具体、实际过期的版本号：\n"
        + "\n".join(readers)
    )
    # 不给 --version 时直接 unknown，不许被任何文件内容顶替
    assert re.search(r'VERSION="\$\{VERSION:-unknown\}"', text), (
        '缺 --version 时应落到 VERSION="${VERSION:-unknown}"，不要中间再插一层文件回退'
    )


def test_install_script_removes_the_legacy_marker():
    """删文件的动作要能落到机器上。

    SSH 已按设计关闭（安全组只留 80/443，CD 零入方向端口），本机也拿不到 ECS，
    所以"手工去删"这条路不存在——只能让下次部署顺手挪走。
    """
    assert 'rm -f "$OPT_DIR/DEPLOYED_VERSION"' in INSTALL.read_text(encoding="utf-8"), (
        "install.sh 少了 `rm -f \"$OPT_DIR/DEPLOYED_VERSION\"`：老机器上的残留文件"
        "没有别的通道能删掉"
    )


def test_cd_apply_still_passes_the_version():
    """既然没有文件回退，`--version` 就是唯一的版本来源，别在 CD 里漏传。

    漏传不会报错——只会让徽章静默变成 `unknown`，而 `unknown` 与"部署失败"在
    页面上长得一样。
    """
    text = CD_APPLY.read_text(encoding="utf-8")
    assert re.search(r'install\.sh"\s+--domain\s+"\$DOMAIN"\s+--version\s+"\$VERSION"', text), (
        "cd-apply.sh 调用 install.sh 时没把 --version 传下去；没有文件回退之后，"
        "漏传的后果是徽章变成 unknown"
    )
