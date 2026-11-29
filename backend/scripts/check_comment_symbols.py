"""注释里反引号写到的符号，必须存在。

## 一句话问法

**一句注释指向的那个名字，今天还在不在？**

## 为什么需要这道闸

这个仓库对 **`import` 目标**已经有闸（`check_script_hygiene.py` 的 `imports` 档：
`from app.x import y` 里的 `y` 必须还在）。对**注释里提到的符号**没有。

于是有了这一种腐烂：`app/db/schema.py` 的注释写着"对照旧的那个补列函数"，而那个
函数今天叫 `ensure_columns`——旧名带着前导下划线，本闸第一次跑就把它指出来了；
`app/optimization/source_refs.py` 里一个私有的证据判据改了名之后，四处注释仍然
指着旧名。**这些注释仍然读得通**——"与旧名同源"是中文，语法没坏、逻辑没坏，只是
那个名字不在了。读者按它去找：找不到，或者更糟，找到了同名但语义不同的东西。

它不会让任何东西红。它是这个仓库里最便宜的一种假绿：**修改者以为自己在跟着一句
准确的路标走，而路标指向上一版的地图**。这正是上一轮 `docs/SCRIPT-HYGIENE.md`
"能不能一次扫出分叉"那一节的答案——分叉扫不出来，**声明**扫得出来。

## 判据：四步

**① 取片段**：`.py` 的注释（`#`）与 docstring 里所有反引号片段。三棵树
（`app/`、`scripts/`、`tests/`）都扫——`scripts/` 的注释比产品代码更密，只扫
`app/` 会漏掉最密的那一半。注释与 docstring 的切法**不在这里重写**：直接用
`scan_sync_comments._comments()` 与 `_BACKTICK`（上一轮为同一件事写的那一份）。

**② 分形状**（`classify`）：反引号里的东西大部分不是符号。

    符号   `ensure_columns` / `MindMapContent` / `MINDMAP_PG_DSN` / `library.list_sources()`
    开关   `--gate`（去 `add_argument` 的定义里查）
    路径   `docs/SCRIPT-HYGIENE.md` / `schema.d.ts`（这一类归 `check_doc_*` 的地盘，不判）
    散文   `config` / `True` / `SELECT` / `anchor`（强调、语言关键字、SQL 关键字）
    提交号 `dceae7e`（判它要读 git 历史，是另一类判据，不判）

分形状的规则见 `_is_symbol` / `KEYWORDS` / `NOT_SYMBOL_KINDS`：**判据只有一个方向**
——宁可漏（归"未判"），不可乱红。含空格、含中文、含 markdown 强调符、纯小写短词、
语言关键字、SQL 关键字、文件名、提交号，一律不进符号档。

**③ 解析**（`resolve`）：问"它在本仓的**载体**里存在吗"。载体是一张现算的名表，
不是"全仓文本搜索"——后者会把"注释里自己写了一遍"也算成存在（循环），这个仓库的
注释密度足以让一张 grep 表全绿。载体分五类，全部只读代码、**不含注释**：

| 载体 | 从哪取 | 解决哪个形状 |
|---|---|---|
| 定义名 | AST：`def` / `class` / 模块级赋值 / 类体成员 | 裸名 `ensure_columns` |
| 模块表 | 文件路径 → 点分名与短名（`app.db.schema` / `schema`） | `module.symbol`、裸的 `test_edges` |
| 代码词汇 | AST：`Name` / `Attribute.attr` / `import` 别名 / 形参 / 非 docstring 字符串里的 token | 表名、诊断码、环境变量名、工具名、`.method()` |
| 外部名 | `builtins` + `typing` + `sys.stdlib_module_names`（运行期取） | `GeneratorExit` / `TypedDict` / `str` |
| 邻树词汇 | `frontend/src/**`、`deploy/**` 的文本 token | 后端注释里写的前端符号（`postSse`）、部署项（`EnvironmentFile`） |
| 外部登记 | `EXTERNAL_NAMES`（一张挂账表，每条写清它是什么系统的名字） | `lc_messages`（PG 的 locale 设置名） |

第四、五、六类是**认不出的那一半的出路**，不是"再猜一种写法"：后端的注释会指向
前端符号与部署配置，那两类名字在本仓的代码里确实存在，只是不在 `backend/**.py` 的
AST 里。第五类只取 token、不解析，所以它是宽的方向（安全）；第六类是挂账——
每加一条都要写清它属于哪个外部系统，不许当"免死金牌"用。

**④ 归档**（`RED_RINGS` / `unjudged`）：`missing` 不是一个筐。**"符号不存在"与"我这个扫描器认不出"
必须分开**——这是 `check_diagnostic_sides.py` 那轮学到的（12 个码不在名单里，
而名单外的打印与"判过了"一模一样）。三档进闸，两档不进：

| 档 | 判据 | 进闸吗 |
|---|---|---|
| `cross` | 含点且首段**解析到了**本仓某个模块 / 类，而 symbol 不在里头 | 进：这里有唯一的正确答案 |
| `case` | `test_*` 形状，而本仓没有任何 `def test_*` 叫这个名字 | 进：用例名是本仓最常被改的东西，"这条用例钉着"是最常见的指向方式 |
| `renamed` | 名字不存在，但本仓**定义名**里有一个近似名（只差前导下划线、单复数、或一处替换） | 进：这是改名残留，失败信息里直接给候选 |
| `declared` | 名字不存在，且它出现在"必须同时 / 同源 / 保持一致"那句话附近（句式取自 `scan_sync_comments.PATTERNS`） | 进：那些句子的全部价值就是指向另一处 |
| `unjudged` | 其余（散文里的强调、外部库参数名、JSON 字段名、"我们故意不给这个名字"的叙述） | **不进**：判不了就说判不了 |
| （未达符号档） | 散文 / 路径 / 提交号 / 编号 / 语言关键字 | 不进：它们本来就不是符号 |

`unjudged` 是这道闸诚实的边界，也是它不变成噪声的原因：全仓反引号片段两万多，
形如符号的一万五，其中 `missing` 两百多——全判就是两百多条基线，没人会读。收窄到
上面四档之后，第一天进闸的是**几十条**（现值跑 `--report`）。为什么不是"只判
`declared`"（上一轮的建议）：因为那个带前导下划线的历史补列名不在任何声明句旁边，
而它正是这一轮要抓的样本——`renamed` 这一档就是为它加的。

**为什么不判"全大写常量名"**（这一条是实测否掉的）：`MINDMAP_SECRET` /
`MINDMAP_ADMIN` / `GRAPH_STALE_EVIDENCE` / `_FALSY` 这些在注释里的出现**全部是
"我们故意不给这个名字"的叙述**（"为什么不给一个 `MINDMAP_SECRET`：多一个环境变量
就多一种忘了设"）。把它们判红，闸第一天就会对着正确的段落红十次——那不是一个判据
该有的样子。这一类的缺失是**语义**（这个名字是"被否掉的方案"还是"被改了名的旧
符号"），不是形状。

## 棘轮（与 `acc3/find_unwired.py --gate` 同一套）

- 三档里的每一条进 `scripts/comment_symbols_baseline.json`，**每条一个 reason**
  （`散文词` / `历史遗留（注释错，未修——本轮边界是不改注释）` / `别处定义但扫描器认不出`）；
- 基线之外的**新增**一条 → 红；
- 基线条目**已经不再是问题** → 打印提示（不红，该删了）；
- 条目缺 `reason` → 红；`evidence` 里的路径不存在 → 红。

## 边界（诚实写清）

- **`unjudged` 那两百多条没有判。** 它们多半是散文强调与外部名字，但里面必然还埋着
  真问题。这一版的选择是"把判得了的判死、判不了的明确列出来"，不是"全都判了"。
- **继承来的成员认不出**：`MindMapContent.model_validate` 是 pydantic 基类给的，
  类体里没有它。`resolve` 对它做的是一次 `words` 回退（全仓有 `model_validate`
  这个属性访问就算存在）——那是"宽"，不是"准"。
- **对象成员一律不判**：`store.add(...)` 里的 `store` 是调用处的形参，`function.name`
  是上游 JSON 的字段。这类归"认不出"（`absent:对象成员`），不进闸——静态取不到
  "这个对象有什么成员"，猜一个比不判更糟。
- **跨语言只做了 `backend → frontend/deploy` 一个方向**，且只取 token，不做类型。
  前端注释里的后端符号没有载体，不在本闸范围。
- **它判"存在"，不判"那句话说的对不对"**。`ensure_columns` 存在，而"必须同时写"
  那件事仍然可能没人检查——那是 `check_schema_columns.py` 那一族的事，两道闸叠起来
  才覆盖"名字还在 + 语义一致"。
- **行号不是键**：基线用 `文件 + 符号`（行号会漂），所以同一文件里同一个符号写错
  三次只算一条。

## 跑法

    cd backend
    python scripts/check_comment_symbols.py             # 读数 + 四档清单
    python scripts/check_comment_symbols.py --report    # 连 unjudged 一起列（每轮读一遍）
    python scripts/check_comment_symbols.py --gate      # CI 用：新增 / 缺 reason 就非零
"""
from __future__ import annotations

import argparse
import ast
import builtins
import json
import re
import sys
import typing
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
SCRIPTS = Path(__file__).resolve().parent
BASELINE = SCRIPTS / "comment_symbols_baseline.json"

if str(SCRIPTS) not in sys.path:  # pragma: no cover - 用例里 scripts 已在 path 上
    sys.path.insert(0, str(SCRIPTS))

#: 注释与 docstring 的切法、反引号的正则、以及"两处必须一起做"的句式表，全部复用
#: 上一轮那个扫描器的定义。复制一份正则就会有两份定义——那正是这一轮要抓的病。
from scan_sync_comments import PATTERNS, _BACKTICK, _comments  # noqa: E402

#: 扫哪些树（相对被扫的根）。`scripts/` 必须进来：它的注释比 `app/` 更密，
#: 而且上一轮那 178 处声明句里有一半在 `scripts/` 与 `tests/`。
TREES = ("app", "scripts", "tests")
#: 邻树词汇的来源（只读，不改）：后端注释会写前端符号、部署项与环境变量名。
NEIGHBOUR_TREES = (("frontend/src", (".ts", ".vue")), ("deploy", None))
NEIGHBOUR_FILES = ("backend/.env.example",)

#: **外部登记表**：存在、但存在于本仓之外的系统的名字。
#: 每加一条都要写清它属于哪个外部系统、为什么不可能被一张代码名表取到——
#: 这张表是挂账，不是免死金牌：一条什么都说不清的登记比一条红更糟。
EXTERNAL_NAMES = {
    "lc_messages": "PostgreSQL 的 locale 设置名（`SET` / `SHOW lc_messages`）：名字确实"
                   "存在，但存在于服务端配置里，本仓代码不会 import 它、也不会定义它。",
}

#: 语言关键字 / 内建名 / SQL 关键字：反引号里写它们是**陈述**，不是引用。
#: 这张表与 `_is_symbol` 一起构成"散文 vs 符号"的分界，宁可漏不可乱红。
KEYWORDS = frozenset("""
none true false null import from as with except finally try return await async def class
lambda yield raise assert del global nonlocal pass break continue elif else if for while in is
not and or dict list str int float bool set tuple bytes object super self cls type
select insert update delete merge match unwind rel where set values into create table index
primary key text integer boolean jsonb timestamp cascade returning conflict do nothing exists
alter add column drop default constraint foreign references check unique group having order by
asc desc limit offset join on union all distinct case when then end coalesce cast interval ilike
like similar to truncate stable volatile immutable temp temporary view function procedure trigger
begin commit rollback savepoint explain analyze vacuum truncate grant revoke
get post put patch head options trace connect
""".split())

#: 明显不是符号的片段（`classify` 会先把它们挑出去，剩下的才可能是符号）。
NOT_SYMBOL_KINDS = ("prose", "path", "hash", "flag")

_FILE_SUFFIX = re.compile(
    r"(?:\.py|\.md|\.json|\.jsonl|\.ts|\.vue|\.txt|\.yml|\.yaml|\.toml|\.bat|\.ps1|"
    r"\.sh|\.conf|\.log|\.sql|\.png|\.csv|\.ini|\.env|\.d\.ts|\.gitignore|\.exe|\.out)$")
_HASH = re.compile(r"^[0-9a-f]{7,40}$")
#: `ieee.org` / `example.com`：主机名，不是符号。
_HOST = re.compile(r"^[a-z0-9][a-z0-9-]*\.(?:org|com|net|io|dev|ai|cn|local)$")
_SYMBOL_BODY = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_CALL_HEAD = re.compile(r"^(.*?)\s*\(")
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: 定义了名字的 AST 形态（`renamed` 档的候选从这里出，不从"任意出现过"里出）。
_DEF_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _criteria_literals(tree: ast.Module, aggressive: bool = False) -> set[int]:
    """判据里"关于名字的话" → **不算载体**。

    这一条是被变异验逼出来的：把 `ensure_columns` 全仓改名之后这道闸还是绿的，
    因为 `check_schema_columns.py` 里写着 `_callee(node.func) == "ensure_columns"`，
    另一处写着 `re.compile(r"ensure_columns\\(")`——**判据自己的源码替被检查的名字
    发了免死牌**。同一个病在 `find_unwired` 那里也有（"注释里提到函数名算不算引用"），
    只是形态不同：那边是注释，这边是判据源码。

    排除三样，都属于"关于名字的话"而不是"名字本身"：

    - `re.compile(...)` / `re.search(...)` 一族的字符串参数（`app/` 与 `tests/` 也排）；
    - `scripts/` 里**用在比较式里的**字符串（`== "x"`、`in ("a", "b")`）与
      `startswith` / `endswith` 的参数。只对 `scripts/` 开这一档：`app/` 里
      `if kind == "SPARSE_BRANCH"` 那种比较是**数据分支**，不是判据写法。
    """
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else \
                (node.func.id if isinstance(node.func, ast.Name) else "")
            takes_pattern = name in ("compile", "match", "search", "fullmatch",
                                     "findall", "finditer", "sub", "split")
            takes_affix = aggressive and name in ("startswith", "endswith")
            if takes_pattern or takes_affix:
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        ids.add(id(arg))
        elif aggressive and isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            for side in sides:
                values = side.elts if isinstance(side, (ast.Tuple, ast.List, ast.Set)) \
                    else [side]
                for value in values:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        ids.add(id(value))
    return ids


@dataclass
class Fragment:
    """一处反引号片段。"""
    path: str
    line: int
    raw: str
    body: str
    kind: str
    state: str
    where: str
    ring: str = ""
    near_decl: bool = False
    near_name: str = ""

    @property
    def key(self) -> str:
        """基线的键：文件 + 符号。**不含行号**——行号会漂，漂一次就变得像"新增"。"""
        return f"{self.path}  {self.body or self.raw}"


class Index:
    """本仓代码（**不含注释**）的名称表。"""

    def __init__(self, root: Path = BACKEND) -> None:
        self.root = root
        self.defs_by_file: dict[str, dict[str, int]] = {}
        self.class_members: dict[str, dict[str, int]] = {}
        self.module_files: dict[str, list[str]] = defaultdict(list)
        #: 名字 → 它作为载体第一次出现的位置（打印用）
        self.words: dict[str, str] = {}
        self.kinds: dict[str, set[str]] = defaultdict(set)
        self.defined: dict[str, str] = {}     # 定义名 → 位置（`renamed` 的候选来自这里）
        self.test_cases: set[str] = set()     # `def test_*` 的名字（`case` 档）
        self.flags: dict[str, str] = {}
        self.lib_names: set[str] = set()

    # -- 采集 ---------------------------------------------------------------
    def _remember(self, word: str, where: str, kind: str) -> None:
        """词汇表**不收** `KEYWORDS` 的过滤：那张表只用于"这段反引号是不是散文"，
        用于词汇表就会把 `connect` / `get` / `check` 这些真正的代码名挡在外面——
        第一版就是这么错的（`sqlite3.connect`、`os.environ.get`、`optimization.check()`
        全被判成"缺失"）。两个判据的方向相反：分类要窄，词汇表要宽。"""
        if len(word) < 2:
            return
        self.words.setdefault(word, where)
        self.kinds[word].add(kind)

    def _remember_def(self, word: str, where: str) -> None:
        self._remember(word, where, "def")
        self.defined.setdefault(word, where)

    def scan(self) -> None:
        for tree_name in TREES:
            root = self.root / tree_name
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*.py")):
                self._scan_file(path)
        self.lib_names = _library_names()
        for base, suffixes in NEIGHBOUR_TREES:
            self._scan_text_tree(self.root.parent / base, suffixes)
        for name in NEIGHBOUR_FILES:
            self._scan_text_file(self.root.parent / name)

    def _scan_file(self, path: Path) -> None:
        rel = path.relative_to(self.root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (OSError, SyntaxError):
            return
        docstrings = {
            id(body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, *_DEF_NODES))
            for body in [getattr(node, "body", None)]
            if body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        }
        #: 与 docstring 同属"关于名字的话"：判据里的比较式与正则（见 `_criteria_literals`）。
        excluded = docstrings | _criteria_literals(tree, aggressive=rel.startswith("scripts/"))
        #: `scripts/` 的字符串**整体不算载体**：那里的字符串是判据的输入/输出文本
        #: （提示语、正则、表头、比较式）。这一条是被变异验逼出来的——全仓把
        #: `ensure_columns` 改名之后闸还是绿的，因为 `check_schema_columns.py` 的
        #: 失败提示里写着"④ `ensure_columns` 表名解析不出"（一个 f-string）。
        #: 判据给自己发免死牌，比注释腐烂更隐蔽：它让闸永远看不到自己检查的那个名字。
        #: 结构名（`def` / 赋值 / 类成员 / import 别名 / 属性）仍然算——探针的常量
        #: 也是这个名字宇宙的一部分。
        allow_literals = not rel.startswith("scripts/")
        names: dict[str, int] = {}
        for node in ast.walk(tree):
            if isinstance(node, _DEF_NODES):
                names.setdefault(node.name, node.lineno)
                self._remember_def(node.name, f"{rel}:{node.lineno}")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and node.name.startswith("test_"):
                    self.test_cases.add(node.name)
                if isinstance(node, ast.ClassDef):
                    members: dict[str, int] = {}
                    for stmt in node.body:
                        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            members.setdefault(stmt.name, stmt.lineno)
                        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                            members.setdefault(stmt.target.id, stmt.lineno)
                        elif isinstance(stmt, ast.Assign):
                            for target in stmt.targets:
                                if isinstance(target, ast.Name):
                                    members.setdefault(target.id, stmt.lineno)
                    self.class_members.setdefault(node.name, {}).update(members)
                    for member in members:
                        self._remember_def(member, f"class {node.name}.{member}")
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        names.setdefault(target.id, node.lineno)
                        self._remember_def(target.id, f"{rel}:{node.lineno}")
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.setdefault(node.target.id, node.lineno)
                self._remember_def(node.target.id, f"{rel}:{node.lineno}")
            elif isinstance(node, ast.Name):
                self._remember(node.id, f"{rel} 引用", "name")
            elif isinstance(node, ast.Attribute):
                self._remember(node.attr, f"{rel} 属性", "attr")
            elif isinstance(node, ast.alias):
                self._remember(node.asname or node.name.split(".")[0],
                               f"{rel} import", "import")
            elif isinstance(node, ast.arg):
                self._remember(node.arg, f"{rel} 形参", "arg")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in excluded and allow_literals:
                # 非 docstring 的字符串：SQL 里的表名/列名、诊断码、环境变量名、工具名、
                # 命令行开关都住在这里。**docstring 不算**——那是注释的载体，算进来就
                # 成了"注释里自己写了一遍"的循环。
                for token in _TOKEN.findall(node.value[:4000]):
                    self._remember(token, f"{rel} 字面量", "literal")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "add_argument":
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                            and arg.value.startswith("-"):
                        self.flags.setdefault(arg.value, f"{rel}:{node.lineno}")
        self.defs_by_file[rel] = names
        stem = path.stem
        self.module_files[path.parent.name if stem == "__init__" else stem].append(rel)
        dotted = rel[:-3].replace("/", ".")
        self.module_files[dotted].append(rel)
        if dotted.startswith("app."):
            self.module_files[dotted[4:]].append(rel)

    def _scan_text_tree(self, root: Path, suffixes: tuple[str, ...] | None) -> None:
        if not root.is_dir():
            return
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if suffixes is not None and path.suffix not in suffixes:
                continue
            if suffixes is None and path.suffix not in ("", ".conf", ".yml", ".yaml",
                                                        ".env", ".service", ".toml"):
                continue
            self._scan_text_file(path)

    def _scan_text_file(self, path: Path) -> None:
        if not path.is_file():
            return
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        rel = path.relative_to(self.root.parent).as_posix()
        for token in _TOKEN.findall(text):
            self._remember(token, f"{rel} 邻树", "neighbour")

    # -- 查询 ---------------------------------------------------------------
    def module_of(self, dotted: str) -> str | None:
        """点分路径 / 短名 → **唯一的**那个 `.py`。多个同名文件时返回 `None`
        （多义不判，归"认不出"——猜一个比不判更糟）。"""
        files = [item for item in self.module_files.get(dotted, [])
                 if item.endswith(".py")]
        return files[0] if len(set(files)) == 1 else None

    def defines(self, rel: str, symbol: str) -> bool:
        return symbol in self.defs_by_file.get(rel, {})

    def knows(self, word: str) -> bool:
        return word in self.words or word in self.lib_names


def _library_names() -> set[str]:
    """标准库 / 内建 / `typing` 的公开名。

    这三张表回答的是"这个名字是不是语言的"（`GeneratorExit` / `TypedDict` / `str`）。
    运行期取而不是手抄：手抄一张标准库清单，第一天就会缺一个，而缺的那一个会红。
    代价是名表随 Python 版本变——方向是**变宽**（升级只会多名字），所以不会造出
    新的红，只会让一小撮"未判"变成"存在"。这一条写在模块 docstring 的边界里。
    """
    names = set(dir(builtins)) | set(sys.stdlib_module_names)
    names |= {name for name in dir(typing) if not name.startswith("_")}
    return names


# -- ①② 取片段与分形状 -----------------------------------------------------

def _is_symbol(text: str) -> tuple[str, str]:
    """反引号里这一串是 (kind, body)。`kind` 见模块 docstring 那张表。"""
    body = text.strip()
    if not body:
        return "prose", ""
    if re.search(r"[\u4e00-\u9fff]", body) or " " in body:
        return "prose", ""
    if any(ch in body for ch in "*%<>{}|\"'=,`\\") or "..." in body:
        return "prose", ""
    if body.startswith("--"):
        return "flag", body
    if body.startswith(("/", "./", "#", "@")) or _FILE_SUFFIX.search(body) \
            or _HOST.fullmatch(body):
        return "path", body
    if _HASH.fullmatch(body) and any(ch.isdigit() for ch in body):
        return "hash", body
    if body.endswith("()"):
        body = body[:-2]
    elif body.endswith(")"):
        head = _CALL_HEAD.match(body)
        if head:
            body = head.group(1).strip()
    if body and "/" in body and not _FILE_SUFFIX.search(body):
        # `db/schema.ensure_columns`：本仓用斜杠写模块路径（`app/mindmaps/edits.py`
        # 的 docstring 就是这么写的）。带文件名后缀的先被上面那条拦掉，所以到这里
        # 的斜杠串是"模块路径 + 符号"，按点分处理。
        body = body.replace("/", ".")
    if not body or not _SYMBOL_BODY.fullmatch(body) or body.endswith(".") \
            or body.endswith("_"):
        # 以 `_` 结尾的不是符号，是**前缀/后缀说明**（"文件名以 `_` 或 `probe_` 开头"）。
        return "prose", ""
    if len(body) < 2:
        # `_` / `.` 这种"强调某个字符"的写法（`_`/`.`/`#`/`-` 的区别…）。
        return "prose", ""
    if not body.replace("_", "").replace("x", ""):
        # `_xxx` / `n_xxx`：占位符，"某个私有名"的意思，没有具体所指。
        return "prose", ""
    if any(part.isdigit() for part in body.split(".")):
        # `ops.3` / `note.1`：编号，不是符号（PSQL 的 `ops.0` 是"第 0 个操作"）。
        return "prose", ""
    if re.fullmatch(r"[a-z][a-z0-9]*\d", body):
        # `step1` / `json1`：编号，或者 SQLite 扩展名（`json1`）——都不是本仓符号。
        return "prose", ""
    if body.lower() in KEYWORDS or body in KEYWORDS:
        return "prose", ""
    if "." not in body and len(body) < 4 and body.islower():
        return "prose", ""
    return "symbol", body


#: 打开就红的四档（`RED_RINGS`）。写在这里而不是散在 `if` 里：新增一档要能一眼看见。
RED_RINGS = ("cross", "case", "renamed", "declared")


def _near_defined(index: Index, word: str) -> str:
    """`renamed` 档：本仓**定义名**里有没有一个"只差一点"的名字。

    三条规则，都想得很窄——它只用来判"这是不是一次改名留下的残骸"：

        1. 只差前导下划线：`ensure_columns` 与它带前导下划线的旧名（本闸第一天抓到
           的就是这一族，见基线里那几条）
        2. 单复数：旧名单数、今天的定义名复数
        3. 等长且只差一处替换、**大小写轮廓相同**：`batchid` ↔ `batch_id`；
           `TRUNCATE` ↔ `truncate` **不算**（大小写轮廓不同——它们是两个名字）

    近似名只用于**归档与给提示**：判红的原因始终是"这个名字不存在"，不是"我猜你想
    写另一个"。所以命中近似名不会让一条本该 found 的片段变成红。
    """
    if not word:
        return ""
    base = word.lstrip("_")
    for candidate in (base, "_" + base, word + "s",
                      word[:-1] if word.endswith("s") else ""):
        if candidate and candidate != word and candidate in index.defined:
            return candidate
    for candidate in index.defined:
        if candidate == word or len(candidate) != len(word):
            continue
        if _one_edit(word, candidate):
            return candidate
    #: 规则 4：改名成"旧名 + 后缀"（`_stamp_origin` → `_stamp_origin_x`、
    #: `ensure_columns` → `ensure_columns_v2`）。这一条是被变异验补上的：前三条规则
    #: 对"加一个后缀"的改名全都看不见，而那恰恰是常见的改法。
    #:
    #: 收得很紧（第一版没收紧，一天就造出 60 条假阳）：**单向**（候选比原名长）、
    #: 原名至少 6 个字符、且原名不是全大写。后两条挡掉 `INNER`（SQL 的 `INNER JOIN`
    #: ↔ 常量 `INNER_LAYER`）与 `_ENTRY`（轮次代号 ↔ `_ENTRY_HEAD`）这类"短词 + 后缀
    #: 恰好撞上"的形状；全大写常量名的后缀扩展多半是两个不同的东西。
    if len(word) >= 6 and not word.lstrip("_").isupper():
        stem = word.rstrip("_") + "_"
        for candidate in index.defined:
            if candidate != word and candidate.startswith(stem):
                return candidate
    return ""


def _one_edit(left: str, right: str) -> bool:
    """两个等长串是否只差一处**替换**，且大小写轮廓相同。"""
    if len(left) != len(right):
        return False
    if [ch.isupper() for ch in left] != [ch.isupper() for ch in right]:
        return False
    diff = sum(1 for a, b in zip(left, right) if a != b)
    return diff == 1


def resolve(index: Index, body: str, kind: str) -> tuple[str, str, str]:
    """(state, where, basis)。`basis == "cross"` 表示"首段解析到了本仓的模块或类"——
    只有这种情形才存在唯一正确答案，才在**不看近似名**的情况下直接判红。"""
    if kind == "flag":
        if body in index.flags:
            return "found", index.flags[body], ""
        return "absent:不是本仓定义的命令行开关", "", ""
    if kind != "symbol":
        return "absent:非符号", "", ""

    parts = body.split(".")
    if body in EXTERNAL_NAMES or parts[0] in EXTERNAL_NAMES:
        return "found", "外部登记表（见 EXTERNAL_NAMES）", ""
    if len(parts) >= 2:
        whole = index.module_of(body)
        if whole is not None:
            # 整串就是一个模块名（`generation.stream_partial`）：那它自己存在。
            return "found", whole, ""
        symbol = parts[-1]
        # ① 全限定模块：`app.db.schema.ensure_columns` / 去掉 `app.` 的同一串
        for candidate in (".".join(parts[:-1]), "app." + ".".join(parts[:-1])):
            rel = index.module_of(candidate)
            if rel is None:
                continue
            if index.defines(rel, symbol):
                return "found", f"{rel}:{index.defs_by_file[rel][symbol]}", ""
            if index.knows(symbol):
                return "found", f"{rel} 的词汇里（{index.words.get(symbol, '标准库')}）", ""
            return "missing", f"{rel} 里没有 `{symbol}`", "cross"
        head = parts[0]
        # ② 类成员：`Source.metadata` / `_Verdict.code`
        if head in index.class_members:
            if symbol in index.class_members[head]:
                return "found", f"class {head}.{symbol}", ""
            if index.knows(symbol):
                # 继承来的成员（`MindMapContent.model_validate`）——类体里没有，
                # 全仓有这个名字。宽，但不红。
                return "found", f"class {head} 的继承/外部成员 `{symbol}`", ""
            return "missing", f"class {head} 没有成员 `{symbol}`", "cross"
        # ③ 模块短名：`shapes._split_edges` / 裸模块名 + 用例名
        rel = index.module_of(head)
        if rel is not None:
            if index.defines(rel, symbol):
                return "found", f"{rel}:{index.defs_by_file[rel][symbol]}", ""
            if index.knows(symbol):
                return "found", f"{rel} 的词汇里（{index.words.get(symbol, '标准库')}）", ""
            return "missing", f"{rel} 里没有 `{symbol}`", "cross"
        # ④ 首段是代码里的名字、或一个现成对象（形参 / 局部 / 第三方模块）：这一类
        #    **判不了**。`store.add(...)` 里的 `store` 是调用处的形参，`function.name`
        #    是上游 JSON 的字段——静态都取不到它们"有什么成员"。归"认不出"。
        return "absent:对象成员（形参/局部/外部）", "", ""

    # 裸名
    if index.knows(body) or body in index.class_members:
        return "found", index.words.get(body, "标准库/内建"), ""
    if body.startswith("_") and body[1:].isupper() and index.knows(body[1:]):
        # `MINDMAP_LLM_BASE_URL` / `_API_KEY` / `_MODEL` 这种"三个环境变量并列、只写
        # 后面两段"的写法：`_MODEL` 是前面那个名字的**尾巴**，不是独立符号。
        # 判据要求"去掉前导下划线后是一个全大写且本仓确实有的名字"，所以它不是
        # 一条通用免死规则。
        return "found", f"`{body[1:]}` 的后缀写法（省略了公共前缀）", ""
    rel = index.module_of(body)
    if rel is not None:  # 裸的模块名：`test_edges` / `schema`
        # 先查模块表再判用例：`test_*` 这个形状有两种载体（文件名与函数名），
        # 反过来的顺序会把 `tests/test_edges.py` 判成"没有这条用例"。
        return "found", rel, ""
    if body.startswith("test_") and body not in index.test_cases:
        # 用例名是本仓最常被改的东西之一（`test_*` 前缀是本仓约定，外部世界不会
        # 有这个名字），而"这条用例钉着"是注释里最常见的指向方式之一。
        return "missing", "本仓没有任何 `def test_*` 叫这个名字（用例改名或删了？）", "case"
    return "missing", "本仓代码、模块表、标准库与邻树词汇里都没有", ""


def scan(root: Path = BACKEND) -> list[Fragment]:
    """扫一遍，返回所有反引号片段（符号档带归档，其余只留状态）。"""
    index = Index(root)
    index.scan()
    found: list[Fragment] = []
    for tree_name in TREES:
        base = root / tree_name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            try:
                lines = _comments(path)
            except (OSError, SyntaxError):
                continue
            declarations = {
                line for line, text in lines
                if any(pattern.search(text) for _, pattern in PATTERNS)
            }
            for line, text in lines:
                near_decl = any(line + offset in declarations for offset in range(-3, 4))
                for raw in _BACKTICK.findall(text):
                    kind, body = _is_symbol(raw)
                    state, where, basis = resolve(index, body, kind)
                    fragment = Fragment(path=rel, line=line, raw=raw.strip(), body=body,
                                        kind=kind, state=state, where=where,
                                        near_decl=near_decl)
                    if state == "missing" and kind == "symbol":
                        if basis in ("cross", "case"):
                            fragment.ring = basis
                        else:
                            # 裸名与"首段认不出"的含点名走同一条路：先问是不是改名
                            # 残留（旧名单数、今天复数的那种）就是这么抓到的），
                            # 再问是不是在声明句旁边。
                            near = (_near_defined(index, body)
                                    or _near_defined(index, body.split(".")[0]))
                            if near:
                                fragment.ring = "renamed"
                                fragment.near_name = near
                            elif near_decl:
                                fragment.ring = "declared"
                            else:
                                fragment.ring = "unjudged"
                    found.append(fragment)
    return found


# -- 棘轮 -------------------------------------------------------------------

def _load_baseline(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload.get("entries", {})


def gate_problems(fragments: list[Fragment], baseline_path: Path = BASELINE,
                  root: Path = BACKEND) -> list[str]:
    """四档 missing × 基线的差集。返回问题清单（空 = 通过）。"""
    baseline = _load_baseline(baseline_path)
    problems: list[str] = []
    current: dict[str, Fragment] = {}
    for fragment in fragments:
        if fragment.ring in RED_RINGS:
            current.setdefault(fragment.key, fragment)

    for key, fragment in sorted(current.items()):
        entry = baseline.get(key)
        if entry is None:
            problems.append(
                f"新增：{fragment.path}:{fragment.line} `{fragment.raw}`"
                f"（{fragment.ring}）—— {fragment.where}"
                + (f"；近似名 `{fragment.near_name}`" if fragment.near_name else ""))
            continue
        if not entry.get("reason"):
            problems.append(f"基线条目缺 reason：{key}（说不出为什么它可以不存在，就别放它过去）")
        for evidence in entry.get("evidence", []):
            if not (root.parent / evidence).exists() and not (root / evidence).exists():
                problems.append(f"基线条目 {key} 的豁免理由已经不在了：{evidence}")

    for key in sorted(set(baseline) - set(current)):
        print(f"（提示）基线条目已不再是问题，可以删掉它了：{key}")
    return problems


def _print_readings(fragments: list[Fragment], show_unjudged: bool) -> None:
    kinds = Counter(fragment.kind for fragment in fragments)
    states = Counter(fragment.state for fragment in fragments)
    rings = Counter(fragment.ring for fragment in fragments if fragment.ring)
    missing = [fragment for fragment in fragments if fragment.state == "missing"]

    print(f"反引号片段 {len(fragments)} 处"
          f"（符号 {kinds['symbol']} / 开关 {kinds['flag']} / 路径 {kinds['path']}"
          f" / 提交号 {kinds['hash']} / 散文 {kinds['prose']}）")
    absent = {state: count for state, count in states.items() if state.startswith("absent:")}
    print(f"  找到 {states['found']} 处；缺失 {states['missing']} 处；"
          f"认不出 {sum(absent.values())} 处（**这一档没判**）")
    for state, count in sorted(absent.items(), key=lambda item: -item[1]):
        print(f"      {state[7:]:14s} {count:5d}")
    print(f"  缺失按归档：进闸 {sum(rings[ring] for ring in RED_RINGS)}（"
          + " / ".join(f"{ring} {rings[ring]}" for ring in RED_RINGS)
          + f"）；不进闸 unjudged {rings['unjudged']}")
    print()
    for ring in RED_RINGS:
        rows = [fragment for fragment in missing if fragment.ring == ring]
        if not rows:
            continue
        print(f"== {ring}（{len(rows)}）==")
        for fragment in rows:
            hint = f"；近似名 `{fragment.near_name}`" if fragment.near_name else ""
            print(f"  {fragment.path}:{fragment.line}  `{fragment.raw}`  — {fragment.where}{hint}")
        print()
    if show_unjudged:
        rows = [fragment for fragment in missing if fragment.ring == "unjudged"]
        print(f"== unjudged（{len(rows)}，**不进闸**：判不了就说判不了）==")
        for fragment in rows:
            print(f"  {fragment.path}:{fragment.line}  `{fragment.raw}`")
        print()


def main(argv: list[str] | None = None, root: Path = BACKEND,
         baseline_path: Path = BASELINE) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate", action="store_true",
                        help="四档里有基线之外的新增（或基线缺 reason）就非零退出（CI 用）")
    parser.add_argument("--report", action="store_true",
                        help="连 unjudged 那一档一起列出来（每轮手动读一遍用）")
    args = parser.parse_args(argv)

    fragments = scan(root)
    _print_readings(fragments, args.report)
    problems = gate_problems(fragments, baseline_path, root)
    if problems:
        print(f"[fail] 注释指向的符号不存在（{len(problems)}）：")
        for problem in problems:
            print(f"  {problem}")
        print("\n两种处置：改注释（改成今天真在的名字），或者——如果它确实是有意保留的"
              "历史叙述——在 comment_symbols_baseline.json 里登记一条并写清 reason。")
        if args.gate:
            return 1
        return 0
    print(f"[ok] 四档 {sum(1 for fragment in fragments if fragment.ring in RED_RINGS)}"          " 处缺失全部在基线内，每条都有 reason")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
