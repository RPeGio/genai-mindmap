"""正文指纹有两份实现，它们必须逐字相等。

## 那句话

`app/ingestion/service.py` 的 `write_content_hash` 与 `app/knowledge/library.py` 的
`content_hash` 各自写着 `sha256(text.encode("utf-8")).hexdigest()`。前者的 docstring
写着它为什么复制而不是复用：「`ingestion` 是解析层，不该反向依赖检索层」。所以
"同口径"这件事靠的是**两段独立代码**——这是它需要闸的唯一理由。

`app/knowledge/library.py` 里那句"`text` 与 `content_hash` 必须同步"说的**不是**
这里的两处：入库只有一条写路径 `_ingest_one`，指纹与正文是同一次 `INSERT` 写进去的，
不存在"两处都要改"的窗口（现库 213 份、迁移前 SQLite 204 份，实录
`content_hash <> sha256(text)` 的行数为 0）。这一条判的是**入库之前**那一次预计算。

## 为什么分叉是静默的

- 入库不会错。`_ingest_one` 对收到的正文**重算**一次，只有两者不一致时记一条
  warning，落库的永远是与正文一致的那个。于是"每份材料都 warning"与"真的有一份
  对不上"在日志里是同一个形状，真信号被噪音埋掉——这是它唯一的表现形式。
- `Source.content_hash` 是契约字段（`app/contracts/source.py`），读它的人（探针、
  脚本、上传后的响应）默认它与库里的唯一键同值。
- 漂移方向是现成的：`app/knowledge/vector_cache.py` 的 `text_hash` 就是同一个
  sha256 **取前 32 位**（缓存键，碰撞只影响命中率）。"顺手统一成 32 位"是一次
  看起来无害、改完所有用例仍绿的改动——现有用例断言的是 `== hashlib.sha256(...)`，
  两个实现**同时**漂时它照样绿。

## 判据三条

① **动态对拍**：一批正文同时喂两条实现，指纹逐字相等；空白正文那批还要对上
   "指纹是 `None`"这个约定（`sha256("")` 会让所有空材料在库里挤成一条）。
   手写一行 `== sha256(字面量)` 的用例判不到这件事：它钉的是"公式没改"，
   不是"两份实现还同源"。
② **判空口径同源**（静态）：`write_content_hash` 与 `_ingest_one` 的判空都必须
   走 `strip()`。一处用 `if text`、另一处用 `not text.strip()` 时，纯空白正文会
   带着指纹进库、然后被库拒收（解析层说"有内容"、库说"没有"）。
③ **写 `content_hash` 的位置只有一个**（静态）：`app/**` 里给
   `Source.content_hash` / `source.content_hash` 赋值的位置只允许一处，即
   `write_content_hash`。再加一处就是"两条路径各算一份写同一字段"——那正是①要防
   的东西的静态形态。

## 边界（诚实地小一点）

① 判到"这两份实现此刻同源"，判不到"以后又被抄了第三份"。③ 只判**赋值**，
判不到"算了值但没赋给 `content_hash`"的死代码——那种死代码不影响数据，而①
会在它被接上的那一刻红。③ 连"新增写点的公式恰好一样"也判红：同源不能靠巧合
维持，多一处写点就是多一处将来要记得改的地方。

两条都不 import 库、不连数据库、不读 `data/`：`write_content_hash` 与
`content_hash` 都是纯函数，代价是一次 import。

## 它是怎么被验的

变异（真改代码 → 跑 → 看红 → 改回）三次：把 `library.content_hash` 改成取前 32 位、
把 `write_content_hash` 的判空改成 `if text`、给 `library.py` 加一处
`source.content_hash = ...`——各让闸红一次（各报 8 / 5 / 1 条）。另有五条用例
（`tests/test_rejects_source_hash_sync.py`）把这几形态变成常驻的反例。

## 跑法

    cd backend && python scripts/check_source_hash_sync.py          # 只看读数
    cd backend && python scripts/check_source_hash_sync.py --gate   # CI 用，不一致就非零
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:      # `python scripts/x.py` 时 sys.path[0] 是 scripts/
    sys.path.insert(0, str(BACKEND))

APP = BACKEND / "app"
#: 解析层那份实现（相对 `app/`）。
INGESTION_REL = "ingestion/service.py"
#: 检索层那份实现（相对 `app/`）。
LIBRARY_REL = "knowledge/library.py"
#: 两处的函数名。①通过**模块属性**调它们，所以 rejects 用例能 monkeypatch 出一份
#: 分叉的实现（复刻"有人改了一处"这个事故）。
WRITE_FUNC = "write_content_hash"
READ_FUNC = "content_hash"
#: 判空必须走 strip 的两个地方：解析层写指纹时、入库前拒收空正文时。
BLANK_CHECK_SITES = ((INGESTION_REL, WRITE_FUNC), (LIBRARY_REL, "_ingest_one"))
#: 给 `Source.content_hash` 赋值的唯一允许位置。
WRITER_SITE = (INGESTION_REL, WRITE_FUNC)

#: 喂进两条实现的正文。空白那批是①的第二个支：约定是 `None`，不是 `sha256("")`。
CORPUS: tuple[str, ...] = (
    "正文",
    "ASCII text with spaces",
    "带 emoji 😀 与全角空格\u3000的正文",
    "含 NUL \x00 的正文",
    "末尾有两个空行\n\n",
    "\ufeffBOM 开头的正文",
    "同一句两遍。同一句两遍。",
    "x" * 20000,
    "",             # 空串
    " ",            # 单空格
    "\n",           # 换行
    "\u3000\t \n",   # 全角空格 + 制表 + 换行
)


def _callee(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _brief(value: object) -> str:
    """指纹的短写：前 8 位 + 后 4 位 + 长度。

    长度必须打出来：`[:32]` 那种漂移下两个值的前 8 位是一样的，只印前 8 位会让
    "不相等"这句话看起来像胡说。
    """
    text = str(value)
    if len(text) <= 12:
        return f"{text!r}（{len(text)} 位）"
    return f"{text[:8]}…{text[-4:]}（{len(text)} 位）"


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError):
        return None


def _func(tree: ast.Module, name: str) -> ast.FunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


# ---------------------------------------------------------------- ① 动态对拍

def implementations():
    """两条实现，按**模块属性**取。

    包一层 lambda 是为了让 rejects 用例 monkeypatch `service.write_content_hash`
    或 `library.content_hash` 之后本脚本真的看到那份分叉——写成
    `from app.x import y` 就把它固化在 import 那一刻了。
    """
    from app.ingestion import service as ingestion
    from app.knowledge import library

    return (
        lambda source: ingestion.write_content_hash(source),
        lambda text: library.content_hash(text),
    )


def compare(implementations_pair=None) -> list[str]:
    """① 同一批正文喂两条实现，指纹必须逐字相等；空白正文必须是 `None`。"""
    from app.contracts.source import Source, SourceKind

    if implementations_pair is None:
        implementations_pair = implementations()
    write_fn, read_fn = implementations_pair

    problems: list[str] = []
    for text in CORPUS:
        source = write_fn(Source(kind=SourceKind.text, filename="材料.md", text=text))
        declared = source.content_hash
        if not text.strip():
            if declared is not None:
                problems.append(
                    f"① 空白正文（{text!r}）的指纹该是 None，解析层给了 "
                    f"{_brief(declared)}：`sha256(\"\")` 会让所有空材料在库里挤成一条")
            continue
        canonical = read_fn(text)
        if declared != canonical:
            problems.append(
                f"① 正文 {text[:12]!r}（{len(text)} 字）两条实现的指纹不等："
                f"解析层 {_brief(declared)} / 检索层 {_brief(canonical)}"
                f"（一条被改过，或者被'顺手统一'成了前 32 位）")

    # 未解析成功的 `Source`：正文 None，指纹不能是 `sha256("")`。
    if write_fn(Source(kind=SourceKind.text, text=None)).content_hash is not None:
        problems.append("① 正文为 None 时解析层仍盖了指纹：空材料会在库里挤成一条")
    return problems


# ---------------------------------------------------------------- ② 判空口径

def blank_scope_problems(app_root: Path = APP) -> list[str]:
    """② 两处判空都得走 `strip()`，不许写 `if text`。"""
    problems: list[str] = []
    for rel, func_name in BLANK_CHECK_SITES:
        tree = _parse(app_root / rel)
        if tree is None:
            problems.append(f"② 读不到或解析不了 `app/{rel}`（判不了，算红）")
            continue
        func = _func(tree, func_name)
        if func is None:
            problems.append(f"② `app/{rel}` 里找不到 `{func_name}`（判不了，算红）")
            continue
        stripped = any(
            isinstance(node, ast.Call) and _callee(node.func) == "strip"
            for node in ast.walk(func))
        if not stripped:
            problems.append(
                f"② `app/{rel}` 的 `{func_name}` 判空没走 `strip()`：纯空白正文会带着"
                f"指纹进库，然后被库拒收（解析层说'有内容'、库说'没有'）")

    # 有 strip 还不够：它必须坐在"有正文才盖指纹"那个三元判断上。
    tree = _parse(app_root / INGESTION_REL)
    func = None if tree is None else _func(tree, WRITE_FUNC)
    if func is not None:
        guards_none = any(
            isinstance(node, ast.IfExp)
            and any(isinstance(sub, ast.Call) and _callee(sub.func) == "strip"
                    for sub in ast.walk(node.test))
            for node in ast.walk(func))
        if not guards_none:
            problems.append(
                f"② `app/{INGESTION_REL}` 的 `{WRITE_FUNC}` 没把 `strip()` 用在"
                f"'有正文才盖指纹'那个三元判断上（空白口径判不了，算红）")
    return problems


# ---------------------------------------------------------------- ③ 唯一写点

def content_hash_writers(app_root: Path = APP) -> list[str]:
    """③ `app/**` 里给 `*.content_hash` 赋值的位置（`相对 app/ 的路径::函数`）。"""
    sites: list[str] = []
    for path in sorted(app_root.rglob("*.py")):
        tree = _parse(path)
        if tree is None:
            continue
        rel = path.relative_to(app_root).as_posix()
        owners: dict[int, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for sub in ast.walk(node):
                    owners.setdefault(id(sub), node.name)
        for node in ast.walk(tree):
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                targets = [node.target]
            for target in targets:
                if isinstance(target, ast.Attribute) and target.attr == "content_hash":
                    sites.append(f"{rel}::{owners.get(id(node), '<模块级>')}")
    return sites


def writer_problems(app_root: Path = APP) -> list[str]:
    """③ 写点必须只有 `write_content_hash` 一处。"""
    wanted = WRITER_SITE[0] + "::" + WRITER_SITE[1]
    problems: list[str] = []
    sites = content_hash_writers(app_root)
    if wanted not in sites:
        problems.append(f"③ `{wanted}` 不再给 `content_hash` 赋值"
                        f"（唯一写点消失，解析侧不再盖指纹）")
    for site in sites:
        if site != wanted:
            problems.append(
                f"③ `{site}` 也在给 `content_hash` 赋值：两条路径各算一份写同一字段，"
                f"而两份实现的分叉是静默的")
    return problems


# ---------------------------------------------------------------- 入口

def report(app_root: Path = APP,
           implementations_pair=None) -> tuple[list[str], dict[str, object]]:
    problems = [*compare(implementations_pair),
                *blank_scope_problems(app_root),
                *writer_problems(app_root)]
    stats = {
        "corpus": len(CORPUS),
        "writers": content_hash_writers(app_root),
    }
    return problems, stats


def main(argv: list[str] | None = None, app_root: Path = APP,
         implementations_pair=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate", action="store_true",
                        help="不一致时非零退出（CI 用）")
    args = parser.parse_args(argv)

    problems, stats = report(app_root, implementations_pair)
    print(f"① 对拍：{stats['corpus']} 份正文喂解析层 `{WRITE_FUNC}` 与检索层 "
          f"`{READ_FUNC}`，指纹必须逐字相等")
    print(f"② 判空口径：`strip()` 两处（app/{INGESTION_REL} / app/{LIBRARY_REL}）")
    print(f"③ 写 `content_hash` 的位置（{len(stats['writers'])}）："
          f"{'、'.join(stats['writers']) or '—— 一处都没有'}")

    if problems:
        print(f"\n问题（{len(problems)}）：")
        for item in problems:
            print(f"  {item}")
        if args.gate:
            print("\n[fail] 正文指纹有两份独立实现，必须逐字相等："
                  "解析层盖的那一份与检索层算的那一份是同一个值。")
            return 1
        return 0
    print("\n[ok] 两份正文指纹实现逐字相等；判空口径同源；写点只有一个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
