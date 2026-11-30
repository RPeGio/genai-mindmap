"""材料图片的字节仓：内容寻址、只加不改、不进数据库。

**为什么需要它。** 契约里 `Node.image` 只放**引用**（`NodeImage.ref`），位图本身得
有个地方待着——否则导出的 `![alt](url)` 就是一个打不开的地址，而"节点配了图"这句
话在数据层是成立的、在画布上什么都不是。

**为什么挂在"材料上传"这条链上，而不是另造一个图床。** 图片作为材料上传
（`POST /api/ingestion/files`，`kind=image`）时，这份字节本来就要被读一遍、被视觉
模型换成文本（`parse_unstamped` 的 image 分支）。那是它**唯一一次**进入我们视野的
时刻。在那一刻落盘，等于"图上只有一份副本"：节点引用的图与材料里的图天生是同一份，
不需要同步、不需要对账、也不会出现"导出去的图和材料里的不是一张"。

**为什么不进数据库。** 2C2G 的部署里把 10MB 级的 blob 塞进 PostgreSQL，会让
`pg_dump`、备份、以及每一次 `SELECT *` 一起变重；而媒体是**只增不改、丢了能重建**
（重新上传那张图）的东西。文件系统 + 内容寻址（`sha256 + 扩展名`）天然幂等：同一张
图传两次只有一个文件，节点引用它只记一个 digest。

**为什么 digest 里带扩展名。** 只留 sha256 的话，取回时必须知道 Content-Type，
而那件事只能靠再存一张映射表（表又是一个新的不一致来源）。扩展名把这件事放进
文件名：`read_image` 从 digest 就能给出 `image/png`，一条信息一处存放。

**落盘失败不阻断上传。** 磁盘满、目录只读、容器里挂了只读卷——这三种情况都真实
存在，而它们的正确处理不是让"OCR 成功的那张图"变成一次 422：用户要的是导图，
图能不能被节点引用是**第二件事**。失败时记一条 warning 并把 `media_ref` 留空，
语义是"这张图没有可引用的副本"——`Node.image` 的校验会因此不接受指向它的引用，
所以不会产生一个指向空气的地址。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

#: 媒体仓的位置。部署时由 systemd 的 `EnvironmentFile` 覆盖（与 `MINDMAP_DSN` 同一
#: 条约定：本机默认值只为"克隆下来就能跑"，线上位置由部署决定）。
MEDIA_DIR_ENV = "MINDMAP_MEDIA_DIR"

#: 本机默认：`backend/data/media`。`backend/data/` 本来就在 `.gitignore` 里（与
#: `_dbg.py` 写出的临时件同一个位置），所以媒体不会误入版本库。
DEFAULT_MEDIA_DIR = Path(__file__).resolve().parents[2] / "data" / "media"

#: 取回一个媒体的 HTTP 路径前缀。挂在 `ingestion` 路由下而不是新开一个顶层路由：
#: 媒体是**材料的字节**，`/api/ingestion/media/...` 这句话本身就说清了它属于谁，
#: 而新开一个 router 还要在 `main.py` 里多注册一行（那一行是并发改动的冲突点）。
URL_PREFIX = "/api/ingestion/media/"

#: 同一个格式的两种扩展名归一成一个。`.jpeg` 与 `.jpg` 是同一份 JPEG，不归一的话
#: 同一张图会按两个文件名存两份，而节点引用的 digest 取决于上传时用的是哪个后缀
#: ——"同一张图在两个节点上显示成两个 digest"会让对齐评估的分母变得不可解释。
_SUFFIX_ALIASES = {".jpeg": ".jpg"}

#: 收哪些扩展名。与 `ingestion.service.IMAGE_SUFFIXES` 同一份值域的**归一化形态**
#: （那边是上传入口的判据，这里是落盘的判据；两边都必须覆盖同样的格式）。
MEDIA_SUFFIXES = (".png", ".jpg", ".gif", ".webp", ".bmp")

#: digest → Content-Type。键与 `MEDIA_SUFFIXES` 一一对应，`tests/test_media_store.py`
#: 钉着这件事：漏一个的表现是那张图能存进去、取回来是 415/octet-stream。
MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

#: digest 的**唯一合法形状**：64 位小写十六进制 + `.` + 2–5 位小写扩展名。
#:
#: 这条正则不只是格式检查，它是**路径穿越的唯一防线**：`GET /ingestion/media/{digest}`
#: 的 digest 直接来自 URL，而 `path_of()` 会把它拼进文件路径。没有这条正则，
#: `../../etc/passwd` 是一次成功的目录穿越；有了它，`path_of` 只可能返回
#: `MEDIA_DIR` 下面的一个文件。
_DIGEST = re.compile(r"^[0-9a-f]{64}\.[a-z0-9]{2,5}$")


def media_dir() -> Path:
    """媒体仓的根目录。每次读环境变量（与 `settings.store` 同一条约定：改配置不需要
    重启进程，而这里有测试需要临时目录）。目录不存在就建。"""
    raw = (os.getenv(MEDIA_DIR_ENV, "") or "").strip()
    root = Path(raw) if raw else DEFAULT_MEDIA_DIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def normalize_suffix(suffix: str) -> str | None:
    """`.JPEG` → `.jpg`；不在 `MEDIA_SUFFIXES` 里的返回 `None`。

    大小写一律折平：Windows 上传的文件名常是 `.PNG`，而 digest 是**文件名**的一部分，
    `.PNG` 与 `.png` 会是两个不同的 digest——同一张图因此被存两份。
    """
    if not isinstance(suffix, str):
        return None
    lowered = suffix.strip().lower()
    lowered = _SUFFIX_ALIASES.get(lowered, lowered)
    return lowered if lowered in MEDIA_SUFFIXES else None


def digest_of(raw: bytes, suffix: str) -> str | None:
    """`(字节, 后缀)` → digest。后缀不认识时返回 `None`（不猜格式）。"""
    normalized = normalize_suffix(suffix)
    if normalized is None or not raw:
        return None
    return f"{hashlib.sha256(raw).hexdigest()}{normalized}"


def save_image(raw: bytes, suffix: str) -> str | None:
    """把一份图片字节写进媒体仓，返回 digest；写不下来返回 `None`。

    幂等：同一个 digest 已经存在就直接返回，不重写。这条不只是优化——同一张图被
    两个用户先后来传时，重写会让另一个请求正在读的文件短暂不存在（Windows 上
    `os.replace` 落在一个被打开的文件上直接失败）。

    写入走"临时文件 + `os.replace`"：直接 `write_bytes` 到一个正在被下载的路径上，
    读的一侧会看到半张图，而那种损坏在画布上表现为"图裂了"——用户无从判断是上传
    坏了还是渲染坏了。
    """
    digest = digest_of(raw, suffix)
    if digest is None:
        return None
    try:
        # `path_of` 必须在 `try` 里：它要 `media_dir()`，而那里会 `mkdir`。
        # 线上服务是 `ProtectSystem=strict` + `ReadWritePaths=/var/lib/genai-mindmap`，
        # rootfs 其余部分只读——缺省目录（`backend/data/media`）的 `mkdir` 抛 EROFS。
        # 那一步抛在 `try` 外面时，图片上传整条请求 500，而本模块 docstring 承诺的
        # 是"落盘失败不阻断上传"（v0.9.0 上线前在 ECS 上用同样的沙箱实测过）。
        target = path_of(digest)
        if target is None:
            return None
        if target.exists():
            return digest
        handle, temp_path = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
        os.replace(temp_path, target)
    except OSError as exc:
        # 只记 warning，不抛：理由见模块 docstring 最后一段。
        logger.warning("图片落盘失败（%s）：%s", digest, exc)
        try:
            os.unlink(temp_path)  # type: ignore[possibly-undefined]
        except (OSError, UnboundLocalError):
            pass
        return None
    return digest


def path_of(digest: str | None) -> Path | None:
    """digest → 文件路径。形状不合法返回 `None`（**这是唯一一道穿越防线**）。"""
    if not isinstance(digest, str) or not _DIGEST.match(digest):
        return None
    return media_dir() / digest


def read_image(digest: str | None) -> tuple[bytes, str] | None:
    """digest → `(字节, Content-Type)`；文件不在或形状不合法返回 `None`。

    返回 `None` 与"文件不见了"是同一件事：媒体仓没有回收策略，文件消失只可能是
    部署换了机器、或者 `MINDMAP_MEDIA_DIR` 指到了别处。两种情况都该让调用方自己
    决定怎么办（路由给 404，导出给一个不带图的地址），而不是在这里编一个空字节。
    """
    try:
        # 同 `save_image`：`path_of` 会 `mkdir`，只读卷上抛 EROFS。读侧抛出去
        # 的表现是 `GET /api/ingestion/media/<digest>` 500，而语义上"没有这份字节"
        # 就是 404（路由已按 `None` 处理）。
        target = path_of(digest)
        if target is None or not target.is_file():
            return None
        return target.read_bytes(), MEDIA_TYPES[target.suffix]
    except OSError as exc:
        logger.warning("图片读取失败（%s）：%s", digest, exc)
        return None


def media_url(digest: str | None) -> str | None:
    """digest → 可取的 URL（相对路径，`/api/ingestion/media/<digest>`）。

    相对而不是绝对：导出的 markdown 可能被贴进任何站点，绝对地址（`http://localhost:8000/…`）
    在别人的机器上一定打不开，相对地址至少在后端同源的场景下是对的。这条取舍与
    `export.service` 里"PUML 只用注释行、不给真图"是同一个方向的保守。
    """
    if not isinstance(digest, str) or not _DIGEST.match(digest):
        return None
    return f"{URL_PREFIX}{digest}"
