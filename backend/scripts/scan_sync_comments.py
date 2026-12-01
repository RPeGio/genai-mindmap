"""扫全仓「注释里写着两处必须一起改」的地方，并判它附近有没有判据。

## 这条扫描问什么

一句话问法：**仓库里有多少句"这里改了那里也要改"，而它周围没有任何东西会红？**

这类句子的共同形态是：**它把一条判据写成了一句提醒。** 提醒只在人读到的时刻生效，
而读的人恰好是"正在改另一处的人"时才生效——改完一处就走的人读不到它。所以它的失效
是静默的：两处分叉，代码照跑，只有症状（少一列、少一条事件、统计一直是 0）。

`schema.py` 里那句"DDL 管新库、这张表管老库，两处必须同时写"就是这一类的样板；
它守了好几天，直到 PG 合并那天没人读到它（`edit_events.parent_id` 静默丢事件）。

## 判据

**① 命中**：注释 / docstring 里出现下面 `PATTERNS` 里的任一句（中文八条 + 英文四条）。

**② 附近有没有判据**：按三档距离问，取最近的一档：

| 距离 | 判据形态 | 强度 |
|---|---|---|
| `同函数` | 命中所在函数体里有判据，**且那条判据的代码里出现了这句提醒点名的某一样东西** | 强 |
| `同文件` | 同一文件里有判据，且点名了某一样东西 | 中 |
| `同仓` | 某个 `scripts/check_*.py` / `scripts/acc3/*.py` / `tests/test_*.py` 的文本里
 提到了这个文件的相对路径 | 间接（那份判据也许判的就是这两处） |
| `无` | 以上都没有 | —— 这一组是产出 |

**"点名"是关键，也是这一版唯一一处"判据是不是在判这两处"的近似**：一句提醒说
`label_length` 与 `label_length.py` 必须同源，而函数里有一句 `assert a is b`——
那句断言里必须出现 `label_length` 这个名字，否则它判的是别的事。光看"附近有
assert"会把一个 3000 行模块里的所有提醒都算成"有判据"（`tools.py` 一个文件就有
42 处命中）：那不是"有判据"，那是"这附近有代码"。

## 边界（诚实写清）

- **只扫 `.py`**。判据在这个仓库的形态就是 Python 的（`assert` / `is` / `raise` /
  基线 JSON / `check_*.py`）。前端那侧的同源判据是 vitest 的 `expect(...)`，形状不同，
  这一版不扫——前端注释里那些"两处都"多半在说"两处渲染逻辑一致"，不是 schema 那种。
- **它不判"那句提醒对不对"**。一句"必须保持一致"可能本来就不需要一致（比如描述的是
  两个确实该独立的模块）。所以它输出的是**清单**，不是判决。
- **它不是一道闸**（没有 `--gate`）。理由：命中率靠正则，而正则判"这句话是不是在
  要求两处同步"必然有假阳（"保持一致"在中文里也用于"行为前后一致"）。把它做成闸
  的结果是一份没人敢改的豁免名单——`docs/SCRIPT-HYGIENE.md` 里那条约定的反面。
  它该做的是**每轮跑一次、把 `无` 那一组读一遍、挑机器可判的做成真闸**。

## 跑法

    cd backend && python scripts/scan_sync_comments.py            # 全清单
    cd backend && python scripts/scan_sync_comments.py --missing  # 只列「没有判据」那组
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent

#: 扫哪些树。判据的形态决定范围（见文件头"边界"）。
TREES = ("app", "scripts", "tests")

#: 命中词 → 它要求的是什么。正则写成一组是因为这些句子在中文里几乎不可枚举，
#: 列出来的这些是**看得到"两处"**的那几种（"注意"、"小心"那种不算）。
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("必须同时", re.compile(r"必须同时")),
    ("两处都", re.compile(r"两处都")),
    ("两处必须", re.compile(r"两处必须")),
    ("不要分叉", re.compile(r"不要分叉")),
    ("必须同步", re.compile(r"必须同步")),
    ("改了这里", re.compile(r"改了这里")),
    ("同时改", re.compile(r"同时改")),
    ("同源", re.compile(r"同源")),
    ("保持一致", re.compile(r"保持一致")),
    ("与…一致", re.compile(r"与\s*`[^`]+`\s*(?:逐字)?一致")),
    ("must also", re.compile(r"must also", re.I)),
    ("keep in sync", re.compile(r"keep in sync", re.I)),
    ("both must", re.compile(r"both must", re.I)),
    ("same as", re.compile(r"same as", re.I)),
)

_CHECK_REF = re.compile(r"check_[a-z0-9_]+\.py|check_[a-z0-9_]+|_baseline\.json")
_BACKTICK = re.compile(r"`([^`]{1,80})`")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{2,}")


@dataclass
class Hit:
    path: str
    line: int
    phrase: str
    text: str
    scope: str = ""
    distance: str = "无"
    where: str = "-"
    sides: list[str] = field(default_factory=list)


def _comments(path: Path) -> list[tuple[int, str]]:
    """文件里的注释（`#`）与 docstring 的每一行：[(行号, 文本)]。"""
    source = path.read_text(encoding="utf-8-sig")
    found: list[tuple[int, str]] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                found.append((token.start[0], token.string))
    except (tokenize.TokenError, IndentationError):  # pragma: no cover - 仓库自身
        pass
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if not (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            continue
        start = first.value.lineno
        for offset, text in enumerate(first.value.value.splitlines()):
            found.append((start + offset, text))
    return sorted(set(found))


def _criteria_in(node: ast.AST) -> list[tuple[str, str]]:
    """这个语法树片段里的判据：[(形态, 那条判据的源码文本)]。"""
    found: list[tuple[str, str]] = []
    for sub in ast.walk(node):
        kind = None
        if isinstance(sub, ast.Assert):
            kind = "assert"
        elif isinstance(sub, (ast.Raise, ast.Compare)) and (
                isinstance(sub, ast.Raise)
                or any(isinstance(op, ast.Is) for op in sub.ops)):
            kind = "raise" if isinstance(sub, ast.Raise) else "`is` 断言"
        elif isinstance(sub, ast.Constant) and isinstance(sub.value, str) \
                and _CHECK_REF.search(sub.value):
            kind = "引用 check_*"
        if kind is None:
            continue
        try:
            text = ast.unparse(sub)
        except Exception:  # pragma: no cover - ast.unparse 在个别节点上会抛
            text = ""
        found.append((kind, text))
    return found


def _named(kinds: list[tuple[str, str]], tokens: set[str]) -> tuple[str, str] | None:
    """这批判据里，有哪一条**点名**了提醒里提到的东西。"""
    for kind, text in kinds:
        if any(token and token in text for token in tokens):
            return kind, text
    return None


def _repo_criteria(needle: str) -> list[str]:
    """全仓的闸 / 用例里，有没有谁提到这个文件的相对路径。"""
    found: list[str] = []
    for base in ("scripts", "tests"):
        for path in sorted((BACKEND / base).rglob("*.py")):
            if base == "scripts" and not (path.name.startswith("check_")
                                          or path.parent.name == "acc3"):
                continue
            if base == "tests" and not path.name.startswith("test_"):
                continue
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            if needle in text:
                rel = path.relative_to(BACKEND).as_posix()
                found.append(f"`{rel}` 提到本文件")
                break
        if found:
            break
    return found


def _scope_of(tree: ast.AST, line: int) -> tuple[str, ast.AST | None]:
    """命中行所在的**最内层**函数（没有就是模块）。"""
    best: ast.AST | None = None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        start = node.lineno
        end = getattr(node, "end_lineno", start)
        if start <= line <= end and (best is None or node.lineno >= best.lineno):
            best = node
    if best is None:
        return "", None
    return getattr(best, "name", ""), best


def _side_tokens(sides: list[str]) -> set[str]:
    """把"两处"各自削成能在判据源码里找的那个词（`shapes._split_edges` → `_split_edges`）。"""
    tokens: set[str] = set()
    for side in sides:
        parts = [part for part in re.split(r"[^A-Za-z0-9_]", side) if part]
        if parts:
            tokens.add(parts[-1])
    return tokens


def _sides(text: str) -> list[str]:
    """这句提醒提到的"两处"：反引号里的东西优先，其次英文标识符。"""
    quoted = [item.strip() for item in _BACKTICK.findall(text) if item.strip()]
    if len(quoted) >= 2:
        return quoted[:4]
    idents = [item for item in _IDENT.findall(text)]
    return (quoted + idents)[:4]


def scan() -> list[Hit]:
    hits: list[Hit] = []
    for name in TREES:
        root = BACKEND / name
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(BACKEND).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            file_kinds = _criteria_in(tree)
            for line, text in _comments(path):
                phrase = next((label for label, pattern in PATTERNS
                               if pattern.search(text)), None)
                if phrase is None:
                    continue
                scope, node = _scope_of(tree, line)
                sides = _sides(text)
                hit = Hit(path=rel, line=line, phrase=phrase, text=text.strip(),
                          scope=scope, sides=sides)
                tokens = _side_tokens(sides)
                if not tokens:
                    #: 一句"必须保持一致"没说清是哪两处，机器与人**都无法**判它。
                    #: 单独一档：这不是"没有判据的那两处"，而是"连那两处是谁都没写"。
                    hit.distance = "未点名"
                    hits.append(hit)
                    continue
                if node is not None:
                    named = _named(_criteria_in(node), tokens)
                    if named is not None:
                        hit.distance, hit.where = "同函数", named[0]
                if hit.distance == "无":
                    named = _named(file_kinds, tokens)
                    if named is not None:
                        hit.distance, hit.where = "同文件", named[0]
                if hit.distance == "无":
                    repo = _repo_criteria(rel)
                    if repo:
                        hit.distance, hit.where = "同仓", repo[0]
                hits.append(hit)
    return hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--missing", action="store_true",
                        help="只列「附近没有判据」的那一组")
    args = parser.parse_args(argv)

    hits = scan()
    missing = [hit for hit in hits if hit.distance == "无"]
    for distance in ("同函数", "同文件", "同仓", "无", "未点名"):
        count = sum(1 for hit in hits if hit.distance == distance)
        print(f"  {distance:8s} {count:3d}")
    print(f"共 {len(hits)} 处「两处必须一起做」式注释；其中点了名又没有判据的 "
          f"{len(missing)} 处（{len({hit.path for hit in missing})} 个文件）\n")

    shown = missing if args.missing else hits
    for hit in shown:
        if not args.missing:
            print(f"{hit.path}:{hit.line}  [{hit.phrase}]  {hit.distance}"
                  f"{'' if hit.where == '-' else ' — ' + hit.where}")
        else:
            print(f"{hit.path}:{hit.line}  [{hit.phrase}]")
        label = f"（在 {hit.scope}() 里）" if hit.scope else ""
        print(f"    「{hit.text[:160]}」{label}")
        if hit.sides:
            print(f"    两处：{' | '.join(hit.sides)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
