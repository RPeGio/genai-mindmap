"""材料图片的字节仓（`app/ingestion/media.py`）。

四件事：

  1. **内容寻址 = 幂等**。同一张图传两次只有一个文件、一个 digest。
  2. **digest 是唯一防线**。`GET /api/ingestion/media/{digest}` 把它直接拼进文件
     路径，所以形状校验必须在这里——这条用例逐条验 `../` 与绝对路径。
  3. **Content-Type 从扩展名来**，`.jpeg` 与 `.jpg` 归一：同一份 JPEG 两个后缀会
     存成两个 digest，而"同一张图在两个节点上显示成两个 digest"会让对齐评估的
     分母不可解释。
  4. **写不下来不抛**。磁盘满 / 只读卷只记 warning 并返回 `None`——语义是"这张图
     没有可引用的副本"，它不该让 OCR 成功的那次上传变成 422。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.ingestion import media

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture(autouse=True)
def _isolated_dir(tmp_path, monkeypatch):
    """每个用例一个空媒体仓。不隔离的话会写进开发机的 `backend/data/media`。"""
    monkeypatch.setenv(media.MEDIA_DIR_ENV, str(tmp_path / "media"))
    yield


def test_save_is_content_addressed_and_idempotent():
    first = media.save_image(PNG, ".png")
    second = media.save_image(PNG, ".png")
    assert first == second
    assert first == f"{hashlib.sha256(PNG).hexdigest()}.png"
    assert len(list(media.media_dir().iterdir())) == 1


def test_same_bytes_different_suffix_are_normalised_to_one_file():
    """`.jpeg` 与 `.jpg` 是同一份格式：两个后缀不许产生两个 digest。"""
    assert media.save_image(PNG, ".jpeg") == media.save_image(PNG, ".jpg")


def test_unknown_suffix_is_refused_rather_than_guessed():
    assert media.save_image(PNG, ".svg") is None
    assert media.save_image(PNG, "") is None


def test_round_trip_returns_bytes_and_media_type():
    digest = media.save_image(PNG, ".png")
    found = media.read_image(digest)
    assert found is not None
    payload, media_type = found
    assert payload == PNG
    assert media_type == "image/png"


def test_missing_file_reads_as_none():
    assert media.read_image(f"{'a' * 64}.png") is None


@pytest.mark.parametrize("bad", [
    "../../etc/passwd",
    "..\\..\\windows\\win.ini",
    "C:/windows/win.ini",
    "/etc/passwd",
    f"{'a' * 64}",                 # 没有扩展名
    f"{'A' * 64}.png",             # 大写十六进制不是我们的 digest
    f"{'a' * 63}.png",             # 长度不对
    f"{'a' * 64}.png/../../x",
    "",
    None,
])
def test_path_of_refuses_anything_that_is_not_a_digest(bad):
    """**这是目录穿越的唯一防线**：路由把用户给的字符串拼进文件路径。"""
    assert media.path_of(bad) is None
    assert media.read_image(bad) is None
    assert media.media_url(bad) is None


def test_media_url_is_a_relative_path():
    digest = media.save_image(PNG, ".png")
    assert media.media_url(digest) == f"{media.URL_PREFIX}{digest}"
    assert media.media_url(digest).startswith("/api/ingestion/media/")


def test_write_failure_is_reported_as_none_not_an_exception(monkeypatch):
    """落盘失败只让这张图没有副本，不打断上传（理由见模块 docstring 末段）。"""
    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(media.tempfile, "mkstemp", boom)
    assert media.save_image(PNG, ".png") is None


def test_a_read_only_media_dir_does_not_break_the_upload(monkeypatch, tmp_path):
    """目录**建不起来**时也一样：`mkdir` 本身抛 EROFS，不能让它冒到调用方。

    线上服务是 `ProtectSystem=strict` + `ReadWritePaths=/var/lib/genai-mindmap`，
    rootfs 其余部分只读；`MINDMAP_MEDIA_DIR` 一旦留在代码缺省值
    （`backend/data/media`）就会走到这里。这条用例用的是**上层目录不存在**的路径
    ——`media_dir()` 的 `mkdir(parents=True)` 在只读卷上抛的正是这个 `OSError`。
    """
    dead = tmp_path / "nope" / "media"
    monkeypatch.setenv(media.MEDIA_DIR_ENV, str(dead))
    monkeypatch.setattr(Path, "mkdir", _refuse_mkdir)

    assert media.save_image(PNG, ".png") is None
    # 读侧同一件事：路由按 `None` 给 404，不该变成 500。
    assert media.read_image(f"{hashlib.sha256(PNG).hexdigest()}.png") is None


def _refuse_mkdir(self, *_args, **_kwargs):
    raise OSError(30, "Read-only file system", str(self))


def test_every_supported_suffix_has_a_media_type():
    """漏一个的表现是那张图能存进去、取回来没有 Content-Type。"""
    assert set(media.MEDIA_TYPES) == set(media.MEDIA_SUFFIXES)
