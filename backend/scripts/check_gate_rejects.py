"""每条闸都要有一条"喂进反例必须红"的用例。

一句话问法：**这道闸红过一次吗？** 不是"有没有人写过用例"，是"有没有一条用例
把应当相反的输入喂进去、然后断言它以非零退出"。

## 为什么要这条闸

一道闸的判据有两种脆性。**形状型的**（"判定必须写在 §二 那张表里"）可以靠检查形状
挡住。**语义型的**（"这一句文档和这份代码说的是一件事吗""这个 locale 下 `is` 还成不
成立""只查码名算不算查过"）没有形状可查——它唯一能自证的方式是**反例**：把应当相反的
输入喂进去，看它是不是真的红。

这个仓库里已经有过三次"闸是绿的但它没在判"（判定插进常量表、只查码名、locale 相关
断言）。三次都是人肉发现的。这一条闸把"发现方式"从人肉改成机器：**没有反例用例的闸，
不许以"闸"的身份待在 CI 里**。

## 判据（三层，都由 AST 现算，没有一张手写名单）

1. **谁是闸**：两条入口，都不靠"开关叫什么名字"。
   - `scripts/check_*.py` 与 `scripts/acc3/*.py`：**存在非零退出路径**（`return <非零整数>`
     / `raise SystemExit(<非零>)` / `sys.exit(<非零>)`）的，就是闸。`return True` 不算
     （`bool` 是 `int` 的子类，这里显式排除——那是"这个函数认为成立"，不是退出码）。
   - `scripts/measure_*.py`：带 `--gate` / `--require-*` 且 `action="store_true"` 的。
     这一族要单列是因为它们的名字不承诺"我是闸"（`measure_library_relevance.py --gate`
     就是个 float 阈值，不是开关，所以它不在名单里）。
2. **谁算了反例**：`tests/` 下 `def test_*` 里，**名字含 reject / red / 不通过 / refuse**
   的那一条，且函数体内同时有两样东西：
   - 引用那个脚本（模块级 `import check_x as gate` 的别名、或 `"...check_x.py"` 字面量）；
   - **断言非零退出**：`assert … == 1` / `assert … != 0` / `assert proc.returncode` /
     `with pytest.raises(SystemExit)` / `pytest.raises(CalledProcessError)`。
3. **判据的边界（诚实地小一点）**：本闸判的是"有没有一条断言它会红的用例"，判不到
   "那条用例喂的输入是不是真相反"。后者只能靠变异（把源码改坏，看那条用例是否红）——
   那是人做的动作，见 `docs/SCRIPT-HYGIENE.md` 的 C 档。**不接受**的形态只有一种：
   断言内部函数返回了一个问题列表（`assert check_x(...) == ["problem"]`）——那钉住的是
   "判据看得到问题"，不是"脚本会红"，中间那一步（问题 → 非零退出）没人验过。第一版
   `check_diagnostic_sides.py` 的 4 条用例就是这个形态，所以它红了 12 个码却从没红过。

## 跑法

    cd backend && python scripts/check_gate_rejects.py          # 只看读数
    cd backend && python scripts/check_gate_rejects.py --gate   # CI 用，缺一条就非零
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
SCRIPTS = BACKEND / "scripts"
TESTS = BACKEND / "tests"

#: 闸的两种入口（见 docstring）。
CHECK_PREFIX = "check_"
MEASURE_PREFIX = "measure_"
ACC_DIR = "acc3"
#: 用例名里必须出现的词。这是判据里唯一的"写法"成分——名字是人给的契约，
#: 而它只是**入场条件**：真正的判据是函数体内那句"断言非零退出"。
REJECT_WORDS = ("reject", "red", "不通过", "refuse")
#: 这一族要显式给开关名（它们的文件名不承诺"我是闸"）。
GATE_FLAGS = ("--gate", "--require-")


def _callee(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _nonzero_int(node: ast.expr | None) -> bool:
    """`1` / `2` / `-1` 算；`True` / `False` 不算（`bool` 是 `int` 的子类）。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) \
            and not isinstance(node.value, bool):
        return node.value != 0
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) \
            and isinstance(node.operand, ast.Constant) \
            and isinstance(node.operand.value, int) \
            and not isinstance(node.operand.value, bool):
        return node.operand.value != 0
    return False


def _is_zero(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == 0 \
        and not isinstance(node.value, bool)


def _nonzero_path(node: ast.expr | None) -> bool:
    """这个表达式里有没有一条取值非零的路。`return 1 if args.gate else 0` 算。

    这一条不能省：`check_script_hygiene.main` 的最后一行就是那个形状
    （`return 1 if args.gate else 0`），只认裸 `return 1` 的话它会被判成"不是闸"。
    """
    if _nonzero_int(node):
        return True
    if isinstance(node, ast.IfExp):
        return _nonzero_path(node.body) or _nonzero_path(node.orelse)
    return False


def exits_nonzero(tree: ast.Module) -> bool:
    """这份 AST 里有没有一条"非零退出"的路。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and _nonzero_path(node.value):
            return True
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) \
                and _callee(node.exc.func) == "SystemExit" \
                and node.exc.args and _nonzero_path(node.exc.args[0]):
            return True
        if isinstance(node, ast.Call) and _callee(node.func) == "exit" \
                and node.args and _nonzero_path(node.args[0]):
            return True
    return False


def store_true_flags(tree: ast.Module) -> tuple[str, ...]:
    """脚本里的 `--gate` / `--require-*` 开关（只认 `action="store_true"`）。"""
    flags: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _callee(node.func) != "add_argument":
            continue
        names = [arg.value for arg in node.args
                 if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
        action = None
        for keyword in node.keywords:
            if keyword.arg == "action" and isinstance(keyword.value, ast.Constant):
                action = keyword.value.value
        if action != "store_true":
            continue
        for name in names:
            if name.startswith(GATE_FLAGS):
                flags.append(name)
    return tuple(flags)


def _parse(path: Path) -> ast.Module | None:
    """`utf-8-sig`：这个仓库里有带 BOM 的脚本（`scripts/check_script_hygiene.py`
    专门不让人写 BOM，但历史文件里还有），普通 `utf-8` 解析会直接抛 SyntaxError。"""
    try:
        return ast.parse(path.read_text(encoding="utf-8-sig"))
    except SyntaxError:
        return None


def gates(root: Path = BACKEND) -> dict[str, tuple[str, ...]]:
    """闸脚本（相对 root 的 posix 路径）→ 它的闸式开关。"""
    scripts = root / SCRIPTS.name
    found: dict[str, tuple[str, ...]] = {}
    for path in sorted(scripts.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        tree = _parse(path)
        if tree is None:
            continue
        name = path.name
        in_acc = path.parent.name == ACC_DIR
        if name.startswith(CHECK_PREFIX) or in_acc:
            if exits_nonzero(tree):
                found[rel] = store_true_flags(tree)
        elif name.startswith(MEASURE_PREFIX):
            flags = store_true_flags(tree)
            if flags:
                found[rel] = flags
    return found


def _module_refs(tree: ast.Module) -> dict[str, set[str]]:
    """测试模块里的变量名 → 它指向的脚本文件名。

    两种写法都要认，因为现有用例两种都有：

        import check_no_secrets as gate                 # 别名
        _SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_doc_claims.py"
    """
    refs: dict[str, set[str]] = {}

    def remember(name: str, value: str) -> None:
        if value.endswith(".py"):
            refs.setdefault(name, set()).add(value)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                remember(alias.asname or alias.name, alias.name.replace(".", "/") + ".py")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                for sub in ast.walk(node.value):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        remember(target.id, Path(sub.value).name)
    return refs


def _referenced(func: ast.AST, refs: dict[str, set[str]]) -> set[str]:
    """函数体里引用了哪些脚本（别名、`alias.attr`、或者直接写文件名）。"""
    names: set[str] = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Name) and node.id in refs:
            names |= refs[node.id]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and node.value.endswith(".py"):
            names.add(Path(node.value).name)
    return names


#: 允许被断言"非零退出"的入口名。**这是判据里第二处"写法"成分**，收得比"任意函数"紧：
#: 断言 `assert check_x.check_deps(report) == 1` 钉的是"某个判据函数返回了问题"，
#: 不是"脚本会红"——中间那一步没人验过。所以只认入口（`main` / `run`）与子进程退出码。
ENTRY_NAMES = ("main", "run")


def _asserts_nonzero(func: ast.AST) -> bool:
    """函数体里有没有一句「它以非零退出」的断言。"""
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            test = node.test
            if isinstance(test, ast.Compare) and len(test.ops) == 1:
                right = test.comparators[0]
                left = test.left
                nonzero = (isinstance(test.ops[0], ast.Eq) and _nonzero_int(right)) \
                    or (isinstance(test.ops[0], ast.NotEq) and _is_zero(right))
                if nonzero and _is_exit_expression(left):
                    return True
            if isinstance(test, ast.Attribute) and test.attr == "returncode":
                return True
        #: `with pytest.raises(SystemExit)` / `pytest.raises(CalledProcessError)`：
        #: 那条用例判的是"它会抛非零退出"，与 assert returncode 等价。
        if isinstance(node, ast.Call) and _callee(node.func) == "raises":
            for arg in node.args:
                if isinstance(arg, ast.Name) and arg.id in ("SystemExit",
                                                            "CalledProcessError"):
                    return True
                if isinstance(arg, ast.Attribute) and arg.attr in ("SystemExit",
                                                                   "CalledProcessError"):
                    return True
    return False


def _is_exit_expression(node: ast.expr) -> bool:
    """这个表达式是不是"一次脚本入口调用 / 一次子进程的退出码"。"""
    if isinstance(node, ast.Call):
        return _callee(node.func) in ENTRY_NAMES
    if isinstance(node, ast.Attribute):
        return node.attr == "returncode"
    return False


def rejects(root: Path = BACKEND) -> dict[str, list[str]]:
    """脚本文件名 → 断言它会红的那几条用例（`文件::函数`）。"""
    found: dict[str, list[str]] = {}
    for path in sorted((root / TESTS.name).rglob("*.py")):
        tree = _parse(path)
        if tree is None:
            continue
        refs = _module_refs(tree)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            if not any(word in node.name for word in REJECT_WORDS):
                continue
            scripts = _referenced(node, refs)
            if not scripts or not _asserts_nonzero(node):
                continue
            where = f"{path.relative_to(root).as_posix()}::{node.name}"
            for script in scripts:
                found.setdefault(script, []).append(where)
    return found


def problems(root: Path = BACKEND) -> tuple[list[str], dict[str, list[str]]]:
    declared = gates(root)
    covered = rejects(root)
    missing = []
    for rel in sorted(declared):
        name = Path(rel).name
        if name not in covered:
            flags = " ".join(declared[rel]) or "（无闸式开关：它的非零退出走默认路径）"
            missing.append(f"{rel}  {flags}  —— tests/ 里没有一条名字含 "
                           f"{' / '.join(REJECT_WORDS)} 且断言它以非零退出的用例")
    return missing, covered


def main(argv: list[str] | None = None, root: Path = BACKEND) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate", action="store_true",
                        help="有闸缺 rejects 用例时非零退出（CI 用）")
    args = parser.parse_args(argv)

    declared = gates(root)
    missing, covered = problems(root)
    print(f"闸（{len(declared)}）：每条都要有一条「喂进反例必须红」的用例")
    for rel in sorted(declared):
        name = Path(rel).name
        flags = " ".join(declared[rel]) or "（默认路径）"
        cases = covered.get(name, [])
        mark = "有" if cases else "缺"
        print(f"  [{mark}] {rel:44s} {flags:24s} "
              f"{cases[0] if cases else '—— 没有断言它会红的用例'}")
        for extra in cases[1:]:
            print(f"        {'':44s} {'':24s} {extra}")

    if missing:
        print(f"\n缺 rejects 用例的闸（{len(missing)}）：")
        for item in missing:
            print(f"  {item}")
        if args.gate:
            print("\n[fail] 上面每一道闸都要有一条用例：喂进应当相反的输入、断言它以非零退出。")
            print("       断言内部函数返回了问题列表不算——它钉不住「问题 → 非零退出」那一环。")
            return 1
        return 0
    print(f"\n[ok] {len(declared)} 道闸都有 rejects 用例")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
