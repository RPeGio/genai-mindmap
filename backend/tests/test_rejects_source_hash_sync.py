"""`scripts/check_source_hash_sync.py --gate` 的 rejects 用例。

这道闸要能在**四种**输入上红，少一种它就会在某一天静默放过：

1. 检索层那份指纹漂了（取前 32 位——`vector_cache.text_hash` 就是那个口径，
   "顺手统一"是最可能的漂移方向）；
2. 解析层那份的判空口径漂了（`if text` 而不是 `if text.strip()`：纯空白正文带着
   指纹进库、然后被库拒收）；
3. 第二处给 `content_hash` 赋值（两条路径各算一份写同一字段）；
4. 判空处**找不到**那个函数（"判不了也算红"——否则删掉最难的那条样本就能让闸变绿）。

前两条用 monkeypatch 复刻事故（不改源文件），后两条在临时树里造（判据是静态的）。
最后四条正例：造出来的树全绿 + 真仓库全绿，否则上面四条可以靠"永远红"过。
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_source_hash_sync as gate  # noqa: E402

#: 最小的一份"解析层"：`strip()` 坐在"有正文才盖指纹"那个三元判断上。
_INGESTION_OK = '''\
"""测试用：解析层最小实现。"""


def write_content_hash(source):
    text = source.text or ""
    source.content_hash = _digest(text) if text.strip() else None
    return source
'''

#: 判空漂了：`if text` 放行纯空白。
_INGESTION_NO_STRIP = '''\
"""测试用：判空没走 `strip()` 的解析层。"""


def write_content_hash(source):
    text = source.text or ""
    source.content_hash = _digest(text) if text else None
    return source
'''

#: 最小的一份"检索层"：入库前拒收空正文，同一口径。
_LIBRARY_OK = '''\
"""测试用：检索层最小实现。"""


def content_hash(text):
    return _digest(text)


def _ingest_one(conn, source):
    text = source.text or ""
    if not text.strip():
        raise ValueError("正文为空：空材料不该进知识库")
    return "id"
'''

#: 扮演"又一个模块回填指纹"——两条路径各算一份写同一字段。
_SECOND_WRITER = '''\
"""测试用：另一个模块自己回填指纹。"""


def backfill(source):
    source.content_hash = _digest(source.text or "")
    return source
'''


def _app(tmp_path: Path, *, ingestion: str = _INGESTION_OK,
         library: str = _LIBRARY_OK, extra: str | None = None) -> Path:
    """造一棵 `app/` 树：两份实现 + 可选的第三方写点。"""
    root = tmp_path / "app"
    (root / "ingestion").mkdir(parents=True, exist_ok=True)
    (root / "knowledge").mkdir(parents=True, exist_ok=True)
    (root / "ingestion" / "service.py").write_text(ingestion, encoding="utf-8")
    (root / "knowledge" / "library.py").write_text(library, encoding="utf-8")
    if extra is not None:
        (root / "knowledge" / "backfill.py").write_text(extra, encoding="utf-8")
    return root


# ---------------------------------------------------------------- 反例

def test_rejects_a_truncated_library_fingerprint(monkeypatch) -> None:
    """① 检索层取前 32 位 —— 与 `vector_cache.text_hash` 撞口径那次。"""
    from app.knowledge import library

    monkeypatch.setattr(
        library, "content_hash",
        lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()[:32])
    assert gate.main(["--gate"]) == 1


def test_rejects_a_blank_scope_drift(monkeypatch) -> None:
    """① 空白支：解析层给纯空白正文也盖了指纹。"""
    from app.ingestion import service as ingestion

    def blank_unaware(source):
        source.content_hash = hashlib.sha256(
            (source.text or "").encode("utf-8")).hexdigest()
        return source

    monkeypatch.setattr(ingestion, "write_content_hash", blank_unaware)
    assert gate.main(["--gate"]) == 1


def test_rejects_an_unstripped_blank_check(tmp_path: Path) -> None:
    """② 判空写成 `if text`：纯空白正文带着指纹进库、然后被库拒收。"""
    app = _app(tmp_path, ingestion=_INGESTION_NO_STRIP)
    assert gate.main(["--gate"], app_root=app) == 1


def test_rejects_a_second_content_hash_writer(tmp_path: Path) -> None:
    """③ 第二处 `content_hash` 赋值：两条路径各算一份写同一字段。"""
    app = _app(tmp_path, extra=_SECOND_WRITER)
    assert gate.main(["--gate"], app_root=app) == 1


def test_rejects_a_missing_blank_check(tmp_path: Path) -> None:
    """④ 找不到该判空的函数 = 判不了，也算红。"""
    app = _app(tmp_path, library='"""测试用：没有 `_ingest_one`。"""\n')
    assert gate.main(["--gate"], app_root=app) == 1


# ---------------------------------------------------------------- 正例

def test_passes_on_a_synthetic_tree(tmp_path: Path) -> None:
    """正例（造出来的）：两份实现同口径、写点只有一个 → 绿。

    少了这条，上面五条可以靠"永远红"过。
    """
    app = _app(tmp_path)
    assert gate.main(["--gate"], app_root=app) == 0


def test_passes_on_a_synthetic_tree_with_a_sliced_cache_key(tmp_path: Path) -> None:
    """正例：同一个 sha256 取前 32 位当**缓存键**是合法的，不该被③误判。

    `vector_cache.text_hash` 就长这样；闸判的是"给 `content_hash` 赋值"，
    不是"出现过 sha256"。
    """
    app = _app(tmp_path)
    (app / "knowledge" / "cache.py").write_text(
        '"""测试用：缓存键（前 32 位），不是正文指纹。"""\n\n\n'
        'def text_hash(text):\n'
        '    return _digest(text)[:32]\n', encoding="utf-8")
    assert gate.main(["--gate"], app_root=app) == 0


def test_the_gate_passes_on_the_real_checkout() -> None:
    """真仓库同样要绿：12 份正文对拍通过、写点只有 `write_content_hash` 一处。"""
    assert gate.main(["--gate"]) == 0
