"""诊断码的**两个出口**普查：哪些码只在 `check()` 之外产生。

一句话问法：**这个仓库里还有多少"只在生成侧产生、事后看不见"的诊断码？**

它回答的方式是两条互相独立的证据，而不是"我 grep 过了"：

  1. **静态**：`app/**/*.py` 里所有 `Diagnostic(...)` 构造中 `code` 那个位置上的
     字面量，按文件分区——`app/optimization/` 是 `check()` 这一侧（`service.py` 直接
     产出，`cross_branch.py` / `source_refs.py` 是它调用的判据），其余是别的路径
     （生成收尾、导入、编辑…）。**关键字与位置参数都认**（见下面那节）。
  2. **运行期**：把 `backend/data/acc_trees*` 下所有真树跑一遍 `check()`，收实际
     产出的码。静态说"谁写的"，运行期说"真跑得出来吗"。

**运行期那一半是"有数据才算"**：`backend/data/` 不进 git（`.gitignore` 里
`data/`），所以 CI 的干净 checkout 上 `data/acc_trees*` 一个都没有。那种情况下本
脚本**不 import `app`**，直接声明"运行期未测量"——而不是打印"真树上产出 0 个码"，
后者是把"没测"说成"测了、是零"。这条区分很重要：`--require-documented` 的判据
只落在静态那一半（`other_only` 完全由静态得出），所以在没有数据的机器上与有数据的
机器上**结论相同**、读数相同（这两个读数不要写死在这里：`other_only` 的大小由
`app/**/*.py` 现算，抄一次就多一处会过期的手写数）。

两者一对照，某个码落进哪个格子就一目了然：

    两侧都有       已在（不需要动）
    只在 optimization/   事后独有（生成侧看不见，那是另一件事，通常是对的）
    只在别处        **候选：生成侧能发现、事后看不见** ← 本脚本存在的原因
    optimization/ 里写了、运行期一次没产出   可能已有用例覆盖但真树上不出现（正常，
                                            边界小），也可能压根是死码

跑法（在 `backend/` 下）：

    python scripts/check_diagnostic_sides.py
    python scripts/check_diagnostic_sides.py --require-documented   # 有码没判定就非零退出

`--require-documented` 是给 CI 用的：一个码只在 `check()` 之外产生，就说明它**没有**
事后出口，那么"该不该搬"必须有人判过、且判定写在 `docs/DIAGNOSTIC-TWO-SIDES.md` 里。

## 静默漏掉的那 12 个码：用"写法"代理"存在"（第三轮修掉）

第一版的静态那一半是这一行：

    _CODE = re.compile(r'code\\s*=\\s*"([A-Z][A-Z0-9_]*)"')

它认的是**关键字写法**。而 `app/optimization/source_refs.py` 里那个引用判定的构造器
`_Verdict` 有 10 处是用**位置参数**写的第一个参：

    return _Verdict("SOURCE_QUOTE_MISMATCH", "在指定来源原文中找不到该引文", drop=True)
    return _Verdict("SOURCE_QUOTE_AMBIGUOUS", "…", check_evidence=False)
    return _Verdict("SOURCE_QUOTE_OFFSET_FIXED", "…", level=…, fix=…)
    return _Verdict("UNVERIFIED_SOURCE_REF", "…", drop=True)

同一形态在 `app/mindmaps/edges.py` 还有三处（`Diagnostic(level, "EDGE_LIMIT", …)` 那种
第 2 个位置参数），在 `app/agent/tools.py` 还有一处三元（`Diagnostic('A' if … else 'B')`）。
合起来 **12 个码**在普查里**一次都没出现过**——不是"判了它们没问题"，是"它们不在名单里"。
读数之所以看起来稳定，正是因为漏掉的那部分从不参与任何判断。

根子的错不在正则写漏了一个 `=`，在于**拿"怎么写"代理"存在"**：同一个语义（"这条判定
产生这个码"）在源码里有多种写法（关键字、位置、常量引用、三元、局部变量），判据只认其中
一种，另外几种就静默消失。这一条与 `docs/SCRIPT-HYGIENE.md` 里那张"用写法代理存在"
的清单是同一族。

现在的静态判据换成 **AST + 从类定义读签名**，五件事一起解决：

  1. **关键字与位置参数都认**。`code` 是第几个位置参数**不硬编码**，而是从类的字段
     声明顺序读（`Diagnostic` 是第 2 个——`level` 在前；`_Verdict` 是第 1 个）。硬编码
     "第 0 参是码"会漏掉 `Diagnostic` 的位置写法，正是同一个病换个地方犯。
  2. **常量引用、三元、函数内局部变量都展开**（`Diagnostic('A' if cond else 'B')` 出两个
     码；同文件的 `X = "CODE"` 与同函数里的 `code = "CODE"` 按值认）。
  3. **认不出来的（属性访问、`**kwargs`、跨函数的变量）不再静默跳过**：要么在
     `DYNAMIC_SITES` 里登记一条（文件 + 函数 + 值域从哪来），要么被打印出来并让闸红。
     "我不知道"必须是可见的一行，不能是"名单里没有"。
  4. **哪些类算码载体是登记过的**（`CODE_CARRIERS` / `NOT_CODE_CARRIERS`）。新出现一个
     含 `code` 字段的类、而两张表都没有它 → `--require-documented` 红。这是把"载体
     身份"从写法里挪进一张可审的表，而不是靠类名出现在某个正则里。
  5. 这一轮的口径修正让 `other_only` **多了四条**（`CROSS_REFERENCE_DROPPED` /
     `EDGE_LIMIT` / `EDGE_DANGLING` / `EDGE_CYCLE_TOO_LONG`，都是"本来就在、普查没看见"
     的码），并把 `DUPLICATE_LABEL` 从"两侧都产生"移到"只在 check 侧"（`repair.py` 里
     `RepairSkip(code="DUPLICATE_LABEL")` 是**搬运**那个码名，不是它的产地）。**这些读数
     不要抄进任何文档**：现值只有跑本脚本才知道，抄一次就多一处会过期的手写数。


## 判定的三条位置判据（补上来的那一次）

第一版只查一件事：**码名在文档里出现过**。两次实证说明那就等于没判：

    ① 把两条判定行插进了 §4.2 那张"数 / 值 / 管什么"常量表 —— 闸照样绿
       （码名确实"出现过"，只是出现在一张与判定无关的表里）
    ② 两个并行会话各写了一份 —— §二 表里出现两对重复行 —— 闸照样绿
       （"出现过"对出现几次没有意见）

所以 `--require-documented` 现在查四件事，**三条是关于位置的**：

    1. 码名在文档里出现过（原判据，不变；防"压根没写"）
    2. **哪个表格**：文档里所有 markdown 表格都解析出来，按**表头**认判定表
       （四列，第 1 列「判据」、第 4 列「判定」）。一个诊断码不许出现在**别的**
       表格的第一列——那里是常量名或类别名，不是判定。
    3. **唯一一份**：在判定表的第一列里，一个码命中**恰好一次**。通配行
       （`SOURCE_QUOTE_*`）算覆盖一层，与具体行叠加会变成两份 → 红。
       "命中"只数**第一列**：§二 表里 `IMAGE_DROPPED` 那行正文提到
       `UNKNOWN_SOURCE_REF` 是叙述，不是第二份判定。
    4. **判定列写着判定**：那行第 4 列必须以一个判定词起头
       （已搬 / 已在 / 搬不动 / 不该搬 / 不搬 / 可搬但不值 / 搬得动 / 可判但无对应）。
       `| CODE | 有（…） | … |` 那种四列行因此过不了关——它的第 4 列不是判定。

**判据的边界**（诚实地小一点）：它按"第一列是不是码名"认位置。把判定塞进非判定表的
**第二/三列**它看不出来——而实际插入的形态是整行，第一列就是码名。另外它不管
"判定写得对不对"（那是人的事），只管"有没有一份、在不在对的地方"。

CI（`.github/workflows/ci.yml` 的 backend job）跑的就是 `--require-documented`，
在没有 `data/` 的干净 checkout 上它退化成**纯静态 + 纯标准库**：不 import `app`、
不读数据库、不发请求，判据是 `app/**/*.py` 的字面量与 `docs/` 的文本，因此与本地
读数逐行一致。要跑运行期那一半，就在本机（有 `data/acc_trees*` 时）不带 CI 跑。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

APP = BACKEND / "app"
DATA = BACKEND / "data"
DOC = BACKEND.parent / "docs" / "DIAGNOSTIC-TWO-SIDES.md"
#: `check()` 这一侧：`service.check()` 自己产出的码，加上它直接调用的两个判据模块。
CHECK_SIDE = ("app/optimization/service.py", "app/optimization/cross_branch.py",
              "app/optimization/source_refs.py")

#: 码载体类 → 为什么它的构造算"一个诊断码被写出来"。登记制而不是"含 code 字段就算"：
#: 后者会把 `ImportWarning`（导入告警，走 `ImportResponse.warnings`，不进
#: `Diagnostic`）与 `RepairSkip`（code 是从 `Diagnostic.code` **搬过来**的，不是产地）
#: 一起圈进来，`other_only` 读数会凭空变——那等于用一个更宽的判据换掉一个更窄的，
#: 两者都是"按写法猜语义"。两张表之外出现新的含 `code` 字段的类时闸会红，见 `_carriers`。
CODE_CARRIERS = {
    "Diagnostic": "app/contracts/diagnostic.py：诊断契约本身就是码的产地",
    "_Verdict": "app/optimization/source_refs.py：`code` 原样传给 "
                "`Diagnostic(code=verdict.code)`，是产地",
}
#: 也有 `code` 字段、但不是诊断码产地。每条一个理由；这几个类都是**另一种码**或**搬运**。
NOT_CODE_CARRIERS = {
    "ErrorEvent": "app/agent/contracts.py：SSE 错误事件的码（`agent_failed` 一族，小写），"
                  "前端按 `type` 分派，不进 `Diagnostic`",
    "ImportWarning": "app/importing/model.py：导入告警的码（`SOURCE_REFS_CLEARED` 一族），"
                     "走 `ImportResponse.warnings`，不进 `Diagnostic`",
    "ImportWarningPayload": "app/importing/router.py：上一条的线上形状，同一个码",
    "RepairItem": "app/optimization/repair.py：`code` 是从 `Diagnostic.code` 抄过来的，"
                  "不是新码的产地（算进来 `DUPLICATE_LABEL` 会多一个假的产地）",
    "RepairSkip": "app/optimization/repair.py：同上，`code=diagnostic.code` 或复述码名",
}
#: 静态判不出值的**码位置**登记表：`(相对 backend 的文件, 所在函数名)` → 值域从哪来。
#:
#: 这一张表本身就是"用写法代理存在"的解药的一半：这条漏的形态是"某个码位置静态认不出
#: → 静默跳过"。现在认不出的一律进这里登记并写清值域，新增一处就红一次（`--require-documented`）。
DYNAMIC_SITES = {
    ("app/optimization/source_refs.py", "verify_source_refs"):
        "`Diagnostic(code=verdict.code)`：值来自 `_Verdict` 的判定结果，"
        "而 `_Verdict(...)` 的每个码在本脚本里都已被静态扫到（同一文件、同一个载体类），"
        "所以这一处值域 ⊆ 那批码，没有新码",
}
#: 引用类码要 `sources` 才判（`check(content, sources)`），所以无 sources 跑真树时
#: 它们必然一个都不出现。这不是"没检出"，是**输入没给**。
_REFERENCE_PREFIXES = ("SOURCE_", "UNSOURCED_", "UNVERIFIED_", "INVALID_",
                       "EMPTY_", "EVIDENCE_")

#: 判定表的表头（去空白后的四列）。**按表头认表，不按"第几张表"或行号**：文档里
#: 有四张表，只有这一张的第 1 列叫「判据」、第 4 列叫「判定」。今天两次插错都落在
#: 别的表上（一次进了"数/值/管什么"常量表、一次是同一张表里的重复行）。
_JUDGEMENT_HEADER = ("判据", "生成时能发现", "事后能发现", "判定")
#: 第 3 列在文档里带括注（`事后（/check、/suggest）能发现`），所以按前缀认。
_JUDGEMENT_HEADER_PREFIXES = ("判据", "生成时能发现", "事后", "判定")
#: 判定列合法开头。新增一个判定形态要同时加进这里——这正是"判定"与"随口一句"
#: 的分界：一条判定必须能归到这几档之一。
VERDICT_WORDS = ("已搬", "已在", "搬不动", "不该搬", "不搬", "可搬但不值",
                 "搬得动", "可判但无对应")
#: 表格第一列里的码名 token。`SOURCE_QUOTE_*` 这种通配也算一个 token（尾随 `*`）。
_CODE_TOKEN = re.compile(r"[A-Z][A-Z0-9_]{2,}\*?")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_separator(row: list[str]) -> bool:
    return bool(row) and all(set(cell) <= set("-: ") for cell in row)


def _tables(text: str) -> list[tuple[list[str], list[tuple[int, list[str]]]]]:
    """切出 `(表头, [(行号, 各列)])`。一张表从 ``|`` 开头的行起，到第一个非表格行为止。"""
    tables: list[tuple[list[str], list[tuple[int, list[str]]]]] = []
    header: list[str] | None = None
    rows: list[tuple[int, list[str]]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        is_row = stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 1
        if not is_row:
            if header is not None:
                tables.append((header, rows))
            header, rows = None, []
            continue
        row = _cells(line)
        if header is None:
            header = row
        elif _is_separator(row):
            continue
        else:
            rows.append((lineno, row))
    if header is not None:
        tables.append((header, rows))
    return tables


def _is_judgement_table(header: list[str]) -> bool:
    if len(header) < len(_JUDGEMENT_HEADER_PREFIXES):
        return False
    return all(cell.startswith(prefix) for cell, prefix in
               zip(header, _JUDGEMENT_HEADER_PREFIXES))


def _verdict(cell: str) -> str:
    """判定列的正文（去掉 markdown 强调与空白）。"""
    return cell.lstrip("*_ \t")


def _tokens(cell: str) -> list[str]:
    """第一列里的码名 token。`\\`CODE\\``、`**\\`CODE\\`**`、`CODE`、`PREFIX_*` 都认。"""
    return _CODE_TOKEN.findall(cell)


def position_problems(text: str, codes: set[str]) -> list[str]:
    """`--require-documented` 的位置与唯一性判据（理由见模块 docstring）。

    `codes` 是 `app/**/*.py` 里出现过的全部诊断码。两个地方要用它：

    - 判"这一列里那个 token 到底是个诊断码，还是常量名"（`MAX_NODE_LABEL_CHARS`）。
      少了这一步，"数/值/管什么"那张表的常量名会被当成码名，闸会对着正确的文档红。
    - 判"哪些码被通配行覆盖"（`SOURCE_QUOTE_*` 要展开成具体的码才知道有没有第二份）。
    """
    problems: list[str] = []
    #: 码 → 判定它的行号集合。用 set 去重：同一行里同时写了具体码与通配前缀
    #: （`SOURCE_QUOTE_*` / `SOURCE_QUOTE_AMBIGUOUS`）不算两份判定。
    judged: dict[str, set[int]] = defaultdict(set)
    wildcard: dict[str, set[int]] = defaultdict(set)

    for header, rows in _tables(text):
        if _is_judgement_table(header):
            for lineno, row in rows:
                if len(row) < len(_JUDGEMENT_HEADER):
                    problems.append(f"第 {lineno} 行：判定表的一行只有 {len(row)} 列"
                                    f"（要 {len(_JUDGEMENT_HEADER)} 列）")
                    continue
                tokens = _tokens(row[0])
                if not tokens:
                    problems.append(f"第 {lineno} 行：判定表第一列里没有解码名："
                                    f"{row[0]!r}")
                for token in tokens:
                    if token.endswith("*"):
                        wildcard[token[:-1]].add(lineno)
                    else:
                        judged[token].add(lineno)
                verdict = _verdict(row[3])
                if not verdict.startswith(VERDICT_WORDS):
                    problems.append(
                        f"第 {lineno} 行：判定列不以判定词起头（要 "
                        f"{' / '.join(VERDICT_WORDS)}，现在是 {row[3][:30]!r}）")
            continue
        # 非判定表：第一列不许有诊断码——"出现过"曾经就是这样被钻过去的。
        for lineno, row in rows:
            if not row:
                continue
            for token in _tokens(row[0]):
                name = token.rstrip("*")
                if name in codes:
                    problems.append(
                        f"第 {lineno} 行：码 {name} 落在**非判定表**的第一列"
                        f"（表头：{' | '.join(header[:2])}…）。判定只能写进"
                        f" §二 那张「判据 / 生成时能发现 / 事后能发现 / 判定」表。")

    #: 唯一性对**判定表里出现的每个码**判，不只对 `other_only`：已搬的码
    #: （`CROSS_BRANCH_DUPLICATE` 那一类，两侧都有、不在 `other_only` 里）同样只有
    #: 一份判定，而并行会话最容易各写一份的正是它们。
    candidates = set(judged)
    for prefix in wildcard:
        candidates |= {code for code in codes if code.startswith(prefix)}
    for code in sorted(candidates):
        hits = set(judged.get(code, ()))
        for prefix, lines in wildcard.items():
            if code.startswith(prefix):
                hits |= lines
        if len(hits) > 1:
            problems.append(
                f"码 {code} 有 {len(hits)} 份判定（第 "
                f"{'、'.join(str(n) for n in sorted(hits))} 行）。"
                "并行会话各写一份就会这样——留一份，删掉其余。")
    return problems


def _code_fields(tree: ast.Module) -> dict[str, int]:
    """类名 → `code` 是第几个位置参数（按类体内的字段声明顺序，只数带注解的）。"""
    found: dict[str, int] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        fields = [stmt.target.id for stmt in node.body
                  if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)]
        if "code" in fields:
            found[node.name] = fields.index("code")
    return found


def _callee(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _module_constants(tree: ast.Module) -> dict[str, str]:
    """模块级 `NAME = "…"` 的字面量。`ImportWarning(SOURCE_REFS_CLEARED, …)` 靠它认值。"""
    consts: dict[str, str] = {}
    for stmt in tree.body:
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)):
            consts[stmt.targets[0].id] = stmt.value.value
    return consts


def _literals(node: ast.expr, consts: dict[str, str]) -> list[str] | None:
    """`code` 位置上这一个表达式能写出哪些码。`None` = 静态判不出来。"""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        return [consts[node.id]] if node.id in consts else None
    if isinstance(node, ast.IfExp):
        left = _literals(node.body, consts)
        right = _literals(node.orelse, consts)
        if left is None or right is None:
            return None
        return left + right
    return None


def _enclosing(tree: ast.Module, lineno: int) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    found = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.lineno <= lineno <= (node.end_lineno or node.lineno):
            if found is None or node.lineno > found.lineno:
                found = node
    return found


def _site_key(tree: ast.Module, lineno: int) -> str:
    """"码位置"的稳定键：所在函数名（行号会漂，函数名不会）。"""
    func = _enclosing(tree, lineno)
    return func.name if func is not None else "<module>"


def _local_values(
    func: ast.FunctionDef | ast.AsyncFunctionDef, name: str,
) -> tuple[list[str], bool]:
    """函数体内 `name = "…"` 的字面量取值。第二个返回值 = "是不是全都有字面量"。

    `app/agent/tools.py::_graph_ingest_skip_diagnostic` 那种写法靠这一条收：

        level, code = DiagnosticLevel.info, "GRAPH_INGEST_SKIPPED"     # 元组解包
        ...
        return Diagnostic(level=level, code=code, message=message)

    **发现一次非字面量赋值就把 `complete` 置假**——那一路可能带着没被看见的码，
    宁可报出来也别默认它没事。
    """
    values: list[str] = []
    complete = True
    for node in ast.walk(func):
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                if target.id != name:
                    continue
                value = node.value
            elif isinstance(target, (ast.Tuple, ast.List)):
                if not any(isinstance(e, ast.Name) and e.id == name for e in target.elts):
                    continue
                index = next(i for i, e in enumerate(target.elts)
                             if isinstance(e, ast.Name) and e.id == name)
                if (isinstance(node.value, (ast.Tuple, ast.List))
                        and len(node.value.elts) == len(target.elts)):
                    value = node.value.elts[index]
            else:
                continue
        elif isinstance(node, ast.AnnAssign):
            if not (isinstance(node.target, ast.Name) and node.target.id == name):
                continue
            value = node.value
        else:
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            values.append(value.value)
        else:
            complete = False
    return values, complete


def _static() -> tuple[dict[str, set[str]], list[str], dict[str, int]]:
    """扫 `app/**/*.py` 的码载体构造。

    返回 `(码 → 文件, 判不出来的构造, 含 code 字段的类 → 位置)`。第三项给
    `_carrier_problems` 做登记校验用；第二项给 `main()` 打印用——**判不出来必须可见**，
    静默跳过正是这次要修的漏。
    """
    found: dict[str, set[str]] = defaultdict(set)
    dynamic: list[str] = []
    parsed: list[tuple[str, ast.Module]] = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:  # 语法就不对，普查不该替它扛——但别静默
            dynamic.append(f"{rel}: 解析失败（{exc.msg}，第 {exc.lineno} 行）")
            continue
        parsed.append((rel, tree))

    fields: dict[str, int] = {}
    for _, tree in parsed:
        fields.update(_code_fields(tree))

    for rel, tree in parsed:
        consts = _module_constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _callee(node.func)
            if name not in CODE_CARRIERS:
                continue
            index = fields.get(name)
            if index is None:
                continue
            value: ast.expr | None = None
            spread = False
            for keyword in node.keywords:
                if keyword.arg is None:
                    spread = True
                elif keyword.arg == "code":
                    value = keyword.value
            if value is None and not spread and len(node.args) > index:
                value = node.args[index]
            if value is None:
                if spread:  # `**kwargs` 里可能带着码——静态判不出来，报出来
                    dynamic.append(f"{rel}:{node.lineno}: {name}(**…) 的码在展开里")
                continue
            codes = _literals(value, consts)
            if codes is None and isinstance(value, ast.Name):
                # 函数内 `code = "…"` 那种：按值认，但**非字面量赋值也要报**。
                func = _enclosing(tree, node.lineno)
                if func is not None:
                    local, complete = _local_values(func, value.id)
                    if local:
                        codes = local
                    if not complete:
                        dynamic.append(
                            f"{rel}:{node.lineno}: {name} 的码取局部变量 `{value.id}`，"
                            f"而 {func.name} 里它还有非字面量的赋值")
            if codes is None:
                site = (rel, _site_key(tree, node.lineno))
                if site in DYNAMIC_SITES:
                    continue  # 登记过、值域说得清
                dynamic.append(f"{rel}:{node.lineno} {site[1]}(): {name} 的码是"
                               f" `{ast.unparse(value)}`（静态判不出值，也没登记）")
                continue
            for code in codes:
                found[code].add(rel)
    return found, dynamic, fields


def _carrier_problems(fields: dict[str, int]) -> list[str]:
    """含 `code` 字段的类必须被登记一次（任一张表）。新出现一个就红一次，逼一次判定。"""
    known = set(CODE_CARRIERS) | set(NOT_CODE_CARRIERS)
    problems = []
    for name in sorted(set(fields) - known):
        problems.append(f"类 {name} 有 `code` 字段，两张载体表都没有它——"
                        "先判定：它的构造算不算'一个诊断码被写出来'？"
                        "算就登记进 CODE_CARRIERS，不算就登记进 NOT_CODE_CARRIERS 并写理由。")
    for name in sorted(known - set(fields)):
        problems.append(f"类 {name} 登记在载体表里，`app/` 下已经找不到它的 `code` 字段了——"
                        "删掉这行登记，或者说出它搬去了哪。")
    return problems


def _trees() -> list[Path]:
    """`data/acc_trees*` 下的真树文件。`data/` 不进 git，所以在干净 checkout 上这是空表。"""
    if not DATA.is_dir():
        return []
    return sorted(path for folder in DATA.glob("acc_trees*") if folder.is_dir()
                  for path in folder.glob("*.json"))


def _runtime(trees: list[Path]) -> dict[str, int]:
    from app.contracts.mindmap import MindMapContent
    from app.optimization.service import check

    counts: dict[str, int] = defaultdict(int)
    for path in trees:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            content = payload.get("content") or payload.get("map") or payload
            tree = MindMapContent.model_validate(content)
        except Exception:
            continue
        for diagnostic in check(tree):
            counts[diagnostic.code] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-documented", action="store_true",
                        help="有码只在 check() 之外产生、却没写进 "
                             "docs/DIAGNOSTIC-TWO-SIDES.md 时非零退出（CI 用）")
    args = parser.parse_args(argv)

    static, dynamic, fields = _static()
    trees = _trees()
    #: `None` = 运行期没测（没有真树）。与"测了、产出 0 个"是两件事，不能混。
    runtime = _runtime(trees) if trees else None

    def sides(code: str) -> tuple[str, ...]:
        where = static[code]
        return tuple("check" if w in CHECK_SIDE else "other" for w in where)

    other_only = sorted(c for c in static if "check" not in sides(c))

    print(f"静态扫到 {len(static)} 个码（{APP.relative_to(BACKEND).as_posix()}/**/*.py，"
          f"{len(CODE_CARRIERS)} 个载体类的构造）")
    if dynamic:
        print(f"静态判不出来的码位置（{len(dynamic)}）——**这些不在上面的总数里，要人看一眼**：")
        for item in dynamic:
            print(f"  {item}")
        print()
    if runtime is None:
        print(f"运行期：**未测量** —— 没有 {DATA.relative_to(BACKEND).as_posix()}/acc_trees*"
              "（干净 checkout 就是这样，data/ 不进 git）。")
        print("        这一半只在本机有真树时才跑；下面的结论全部只依赖静态那一半。\n")
    else:
        print(f"运行期跑真树（{DATA.name}/acc_trees*，{len(trees)} 棵）"
              f"实际产出 {len(runtime)} 个码\n")
        both = sorted(c for c in static if "check" in sides(c) and "other" in sides(c))
        check_only = sorted(c for c in static if sides(c) == ("check",))
        print(f"两侧都产生（{len(both)}）：")
        for code in both:
            print(f"  {code:38s} 运行期 {runtime.get(code, 0):4d} 次")
        print(f"\n只在 check() 这一侧（{len(check_only)}）：")
        for code in check_only:
            print(f"  {code:38s} 运行期 {runtime.get(code, 0):4d} 次")

    print(f"\n只在 check() 之外产生（{len(other_only)}）——**候选：生成侧能发现、事后看不见**：")
    for code in other_only:
        where = ", ".join(sorted(static[code]))
        print(f"  {code:38s} {where}")

    if runtime is not None:
        silent = sorted(c for c in static if not runtime.get(c))
        print(f"\n优化侧写了但真树上一次没出现（{len(silent)}，边界窄或需要 sources）：")
        for code in silent:
            tag = "（引用类，要 sources）" if code.startswith(_REFERENCE_PREFIXES) else ""
            print(f"  {code:38s} {', '.join(sorted(static[code]))}{tag}")

    if args.require_documented:
        #: 载体登记与"判不出来"都先查：这两样不过，下面关于"全量"的结论就是假的。
        unjudged = _carrier_problems(fields)
        if unjudged:
            print("\n[fail] 码载体登记表与 `app/` 里的实际情况对不上：")
            for problem in unjudged:
                print(f"  {problem}")
            return 1
        if dynamic:
            print("\n[fail] 有码位置的写法静态判不出来（变量 / 属性 / `**kwargs`）："
                  "普查自称全量，判不出来就不能算全量。把这些构造改成字面量，"
                  "或者把该文件登记进判定文档并说清码从哪来：")
            for item in dynamic:
                print(f"  {item}")
            return 1
        if not DOC.exists():
            print(f"\n[fail] 找不到判定文档：{DOC}")
            return 1
        text = DOC.read_text(encoding="utf-8")
        undocumented = [c for c in other_only if c not in text]
        if undocumented:
            print("\n[fail] 这些码只在 check() 之外产生、且没写进 "
                  f"{DOC.name}（谁来判它该不该有事后出口？）：")
            for code in undocumented:
                print(f"  {code:38s} {', '.join(sorted(static[code]))}")
            return 1
        misplaced = position_problems(text, set(static))
        if misplaced:
            print(f"\n[fail] 判定写在错的地方、或者不止一份（{DOC.name}）：")
            for problem in misplaced:
                print(f"  {problem}")
            return 1
        print(f"\n[ok] {len(other_only)} 个「只在 check() 之外」的码都有一份判定"
              f"（{DOC.name}：码名在场、落在 §二 判定表、且只有一份）；"
              f"{len(CODE_CARRIERS)} 个载体类都登记过，没有判不出来的码位置")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
