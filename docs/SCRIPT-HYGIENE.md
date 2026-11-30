# 探针脚本与它周围那圈"该查没人查"的规矩

这个文件管一件事：`backend/scripts/` 下那批探针 / 临时脚本，以及它们的产物、
`docs/` 里指向它们的引用、`.env.example` 里那些开关——**怎么从"记得就跑"变成
"不跑就红"**。

## 起因：同一类 lint 漏了三次

| 次 | 位置 | 规则 | 当时的状态 |
|---|---|---|---|
| 1 | `tests/test_few_branches.py` | F401 未使用的导入 | 红过一段时间 |
| 2 | `scripts/_blind_pack.py:83` | F541 无占位符 f-string | 红过一段时间 |
| 3 | `scripts/_probe_join_rule.py:24` | F401 `READABLE_LABEL_CHARS` | 红过一段时间 |

三条都是一行就能改完的东西。共同点不是难，是**没人跑**：`ruff` 不在 CI 里，本地也
只在想起来的时候跑。所以治的不是那三行，是"没人跑"。

第 3 条已经在改动里删掉：`_probe_join_rule.py` 的判据只用到 `LABEL_JOINER`，
`READABLE_LABEL_CHARS` 在那个脚本里从写下来就没被用过（同目录的
`_probe_slash_labels.py` 与 `_structure_audit.py` 是真的在用它的，所以那是**一处**
没用，不是这个常量没人用——这两件事在 lint 报错里长得一模一样，得看代码才知道）。

## 规矩：探针文件分两类，按"是否被引用"判

| 对象 | 归属 | 保护 |
|---|---|---|
| 脚本 `scripts/**/*.py` | **留在 repo** | 必须能加载 + import 目标必须还在 |
| 产物 `scripts/**/_*.json` | **默认不进 repo** | 已跟踪者必须被 `docs/` 引用 |

两条没采用的做法，以及为什么不：

- **用完就删**：`docs/` 里有二十多处把这些脚本当"复算入口"引用
  （`LABEL-JOIN-ADMISSION.md` 引用 `_probe_join_rule.py` / `_probe_replay_collapse.py`，
  `ACCEPTANCE-METRICS.md` 引用 `_structure_audit.py` / `_score_cards.py`，
  `LATENCY-BREAKDOWN.md` 引用 `_probe_latency.py`）。删掉脚本，那些数字就变成
  不可复算的断言。
- **给它们配一套宽松的 ruff 规则**：宽松规则意味着它们**不再被 lint 保护**。探针
  脚本的腐化速度不比产品代码慢——它们跟着 `app/**` 的重构漂，而且没有用例钉住。
  这等于"为了不红而把检查关掉"，是这类问题的常见死法。

## 自动生效的四个入口

不是"以后注意"，是四处都会红：

1. **`.github/workflows/ci.yml`**：`Lint（ruff）`（版本钉 `0.9.10`）+ `探针脚本卫生`
   两步。ruff 版本必须钉：浮动版本会让一次无关升级把历史代码判红，然后人们学会
   无视这条检查——那比没有检查更糟。
2. **`backend/tests/test_script_hygiene.py`**：一条用例跑真仓库全部六档，本地
   `pytest` 就红，不必记得跑脚本。另外 18 条是"造一个违规样本，证明这档真的会红"
   ——一个从不失败的检查等于没有检查。
3. **`backend/scripts/check_script_hygiene.py --gate`**：六档，见下。
4. **`.gitignore`**：`backend/scripts/_*.json` + `.ruff_cache/`。七个原本挂在
   `git status` 里的游离产物（`_gen_repair.json`、`_layout_clarity_sample.json`、
   `_branch_digest_wide.json` 等，全是 `measure_*.py` 的 `DEFAULT_OUT`）现在被覆盖；
   `_selfcheck_once.json` 与 `_selfcheck_sliced.json` 留作例外，因为
   `docs/SUBAGENT-VS-SELFCHECK.md` 把它们当留档证据引用。

## 六档检查

| 档 | 判据 | 实测基线 |
|---|---|---|
| `load` | 探针脚本（`_*.py` / `probe_*.py`）逐个在**独立子进程**里 `runpy` 加载，`run_name` 不是 `__main__`；**跑在从 `git ls-files` 物化出来的干净树里** | 46 个全过 |
| `imports` | 全部脚本的 `import` 目标：模块 `find_spec` 存在，`from app.x import y` 的 `y` 存在 | 129 个全过 |
| `deps` | `scripts/` 的 import 在 **CI 上装得出来**吗：平台专属模块（`winreg` 等）不在 `try` 里就红；第三方模块不在 `requirements.txt` 直接声明里、也不在白名单里、且不在 `try` 里就红 | 1553 处全过 |
| `docs` | `docs/**/*.md` 里指向 `scripts/` 下 `.py` 的引用必须落得到文件 | 101 处全过 |
| `artifacts` | `scripts/**/_*.json`：已跟踪者必须被 docs 引用；未跟踪者必须被 `.gitignore` 覆盖 | 9 个全过 |
| `env` | `.env.example` 的变量在 `app/` 与 `scripts/` 里还找得到 | 23 个全过 |

## `load` 跑在哪棵树上：这条闸连红五次的教训

2026-11 的战绩：`7ac8400` / `f8bbc0a` / `b540fd8` / `00a623b` / `157f0b5` **五次全红**，
而本地每次都是绿的。成因一句话：`backend/scripts/_two_arch_*.py` 六个脚本在**模块顶层**
读 `backend/data/two_arch.json` 与 `backend/data/two-arch-blind/_key.json`，而
`.gitignore` 的 `data/` 让干净 checkout 上根本没有这个目录。

    $ cd backend && python scripts/check_script_hygiene.py --gate     # 本地：全部通过
    $ git worktree add ../gm-cd HEAD --detach && cd ../gm-cd/backend
    $ python scripts/check_script_hygiene.py --gate
    ✗ load      6 条
        scripts/_two_arch_check.py     ← FileNotFoundError: .../backend/data/two_arch.json
        scripts/_two_arch_coverage.py  ← FileNotFoundError: .../backend/data/two_arch.json
        scripts/_two_arch_key.py       ← FileNotFoundError: .../data/two-arch-blind/_key.json
        scripts/_two_arch_numbers.py   ← FileNotFoundError: .../backend/data/two_arch.json
        scripts/_two_arch_peek.py      ← FileNotFoundError: .../backend/data/two_arch.json
        scripts/_two_arch_rows.py      ← FileNotFoundError: .../data/two-arch-blind/_key.json

五次都不是代码难改，是**判据取错了树**：闸门在"有 `data/` 的开发树"上取结论，而它
要回答的问题是"CI 上能不能加载"。

所以修的是闸门，不只是那六个脚本：

- `load` 档**先物化一棵干净树**（`git ls-files` 的全部文件复制到临时目录），在那棵树里
  逐个 `runpy`。于是"本地绿"与"CI 绿"不再是两个需要对齐的判断，而是同一件事。
- 取不到 git 索引（tarball 副本、单元测试里的 `tmp_path` 假仓库）时：`--gate` **报红**，
  不退回工作树判绿。退回就是又一个"本地绿"。
- 物化树只放 git 里的文件会漏掉"刚写完、还没 `git add`"的探针，所以检查对象取工作树的
  全集、运行环境取干净树——新脚本照样在没有 `data/` 的树上被加载一次。
- 报错里的临时路径换成 `<干净 checkout>/backend`：同一条红不该每次长得不一样。

**没采用的三条，以及为什么不：**

| 候选 | 为什么不 |
|---|---|
| 让人记得"先建干净 worktree 再跑闸门" | 已经证明"记得"在这个仓库不管用——五连红就是"记得"的产物 |
| 在 CI 之前再加一步自查 | 那是拿 CI 验 CI；本地仍然什么都发现不了 |
| 让每个脚本"声明依赖了哪个被忽略目录" | **声明会漏**，而漏掉的那一条正是下一次的红。物化不需要任何人声明 |

六个脚本本身的处置见下一节：**顶层不读文件，读取进 `main()`，缺数据 exit 2**。

## 修完那六条之后：干净树 ≠ 干净机器

第一次修（`523dde6`）把 `load` 档搬进物化出来的干净树，本地与干净 worktree 两侧
都绿，于是推上去 —— **CI 还是红的**，但红的是另外四类：

    scripts/_fix_ps1_bom.py                  ← FileNotFoundError: 'D:\\genai-mindmap\\check-neo4j.ps1'
    scripts/acc2/probe_ui_colors.py          ← ModuleNotFoundError: No module named 'playwright'
    scripts/acc2/probe_ui_layout.py          ← 同上
    scripts/acc2/probe_ui_shapes.py          ← 同上
    scripts/asr_local_poc.py:231 / :329      ← 模块不存在：sherpa_onnx / soundfile
    scripts/measure_fishbone_categories.py:57 ← 模块不存在：winreg（共 13 处，去重后显示一条）

四类的成因完全不同，但都属于同一句话：**干净树只对齐了"git 里有什么"，对不齐
"这台机器上装了什么、是什么操作系统"**。

| 类别 | 为什么本地绿 | CI 上为什么红 |
|---|---|---|
| 硬编码绝对路径 | 那台机器的仓库路径恰好是 `D:\genai-mindmap` | 路径不存在 |
| 本机装过的包（`playwright` / `soundfile` / `sherpa_onnx`） | `pip install` 过，site-packages 里有 | 不在 `requirements.txt`，装不到 |
| 平台专属模块（`winreg`） | 开发机是 Windows | runner 是 Ubuntu |
| 模块加载时写仓库文件（`_two_arch_judge_write.py`） | 写到本机的 `backend/data/`，看不出问题 | 每跑一次闸门就改一次数据 |

所以第 6 档 `deps` 的判据**不是"我这台机器上有没有"**——那个永远为真，永远查不出
东西。判据是**声明**：平台专属模块必须在 `try` 里；第三方模块必须在
`requirements.txt` 的直接声明里（或有理由的白名单里），否则必须在 `try` 里。

四条处置一起看，就是个统一的形态：**可选依赖包 `try`，缺的时候由 `main()` 说清
缺什么、装什么、退出码 2**；路径一律以 `__file__` 为锚；顶层不放副作用。

这一轮的教训比"改哪几个文件"重要：**"干净 checkout"是个二维概念，树对齐了还差
机器对齐**。下次说"本地全绿"之前要先问：这个绿是在哪棵树、哪台机器、哪个 Python 上
取的？

## `try` 不是终点：可选依赖要登记

把 import 包进 `try: ... except ImportError:` 之后，`deps` 档就绿了。但那是**半个**
答案：它只让加载不崩，不回答"这个脚本缺什么才能跑"。而这些脚本被 `docs/` 当复算
入口引用，引用者最需要的恰恰是"我该先装什么"。绿得越干净，缺的东西越看不见。

所以 `deps` 档另有三条判据，把"可选依赖"从隐含变成可查：

| 判据 | 反面长什么样 |
|---|---|
| `try:` 里的外部模块必须在本文件写 `# requires-optional: X` | `try` 成了藏依赖的口袋 |
| 那个名字必须在 `docs/OPTIONAL-DEPS.md` 里出现过 | 只有这一个文件知道的依赖不算登记 |
| `# requires-optional:` 里的名字必须真的在 `try` 里 import 过 | 过期声明——比没有更糟，它会让人以为那个依赖还在用 |

登记形态（docstring 之后、第一个语句之前）：

```python
# requires-optional: sherpa_onnx, soundfile
from __future__ import annotations
```

人读的那一半在 `docs/OPTIONAL-DEPS.md`：模块 / 哪些脚本要它 / 装法 / **装不上时
什么样** / 它解锁什么。最后一列是给下一个人判断"我能不能跳过它"用的，别写成
"需要安装"。

## 探针脚本的"没数据"必须能红

`_two_arch_*.py` 这六个的修法不是"没数据就跳过"，而是"**没数据就明确报错、退出码 2**"：

```python
def _read(name: str):
    path = DATA / name
    if not path.is_file():
        print("错误：" + _MISSING.format(name=name), file=sys.stderr)
        raise SystemExit(2)
    return json.loads(path.read_text(encoding="utf-8"))
```

两条判据：

1. **"能不能加载"与"能不能跑"是两件事。** 这道闸问的是前者，所以读取只能发生在
   `main()` 里——`runpy` 用 `run_name="__probe__"` 加载，`if __name__ == "__main__"`
   那个块不执行，顶层就只剩 import 与常量。
2. **"跳过"与"算过了"必须能分开。** 这六个都是 `docs/TWO-ARCH-COMPARISON.md` 第 5 节
   点名的复算入口，跳过之后脚本会打印空表并 exit 0——读的人分不清"没有重复"与"没跑"。
   形态上就是"把没测说成测了"。一次性探针（没人当复算入口引用的）才可以跳过，而这六个
   里没有一个属于这一类。

顺带修掉一处同族问题：`_two_arch_peek.py` 无参数时以前"什么都不打印、exit 0"，
在终端上与"看过了、没有异常"长得一模一样，现在打印用法并 exit 2。

三条判据上的取舍值得单独写下来，因为它们都属于"写错了就会变成噪声、然后就没人看"：

**`load` 必须开子进程。** 实测：同一进程里顺序 `runpy.run_path` 这 121 个脚本会
**挂死**（有脚本顶层就要连网络），而且一个 `os._exit` 会把整轮检查带走。子进程 +
20 秒超时是唯一能收敛的形态。`run_name` 故意不是 `__main__`：探针脚本的 `main()`
会真的花模型额度。

**`imports` 补的是 ruff 的结构性盲区。** pyflakes 只做**文件名内**的检查：
`from app.optimization.repair import WHATEVER` 里 `WHATEVER` 不存在，它不报（它只在
你**没用**这个导入时报 F401）。探针脚本腐化的主要形态恰好是"`app/**` 改了名，脚本
还指着旧名字"，也就是 ruff 永远抓不到的那一类。符号存在性只对 `app.*` 做：第三方库
大量用模块级 `__getattr__` 做惰性导出，静态 `getattr` 会误报。

**`env` 是单向的。** 只查"文档写了、代码里没有"。反方向实测 59 条
（`MINDMAP_SECTION_SLICE`、`MINDMAP_NODE_POOL`、`MINDMAP_KEEP_BY_SCORE` 这类行为与
实验开关，大多不该交给部署的人去设），要查就得维护一份 59 条豁免名单——那正是
`find_unwired` 基线那套成本，而它拦的东西不会让任何东西坏。单向这一侧零噪声。

## 一类已经修掉的误报（写下来免得下次重犯）

- **BOM**：`scripts/audit_self_check.py` 与 `scripts/measure_external_rank.py` 带
  UTF-8 BOM。Python 执行它们没问题（PEP 263 跳过），但按 `utf-8` 解成 `str` 之后
  BOM 是一个 U+FEFF 字符，`ast.parse` 会当它非法。读源码要用 `utf-8-sig`。
- **`try: import 可选依赖`**：`measure_cross_map.py` 这样 import `pymilvus`（19 个
  传递依赖、75 MB，故意不进 requirements）。要求"模块必须存在"等于要求可选依赖变硬
  依赖，所以 `try` 块内的 import 一概跳过。
- **`docs/research/`**：存的是**别人仓库**的 README 快照，里面那些 `scripts/` 开头的
  路径指的是那个项目的文件，不是本仓库的。
- **`.json` 不查**：文档里的 `scripts/_xxx.json` 绝大多数是
  `--save scripts/_xxx.json` 这种**生成路径**，是"跑完之后会有"，不是"现在就该在"。
  只查 `.py`。

## 还有多少同类：一份带判据的清单

这件事不是"ruff 该进 CI"这一条。下面按**判据是否确定**分档——这一列比"重要不重要"
更能决定该不该进 CI，因为判据不确定的检查加进去只会变成豁免名单。

**A. 已经闭环（本次）**

| 事 | 判据 | 在哪 |
|---|---|---|
| ruff | 确定性 | CI |
| 临时产物落库 | `git check-ignore` + docs 引用，确定性 | `artifacts` 档 |
| docs 引用的脚本存在 | 路径存在，确定性 | `docs` 档 |
| 脚本能不能加载 / import 目标还在 | 子进程加载 + AST，确定性（有超时） | `load` / `imports` 档 |
| `.env.example` 的开关有没有人读 | 字符串字面量集合，确定性（单向） | `env` 档 |

**B. 判据确定、值得进 CI，但这次没做**

1. **`requirements.txt` 与实际 import 的第三方包对不上**。判据：`ast` 取
   `app/**` 的顶层第三方 import，包名归一化（`python-multipart` → `multipart`、
   `Pillow` → `PIL`）后与 requirements 求差集。它抓的是"部署时装不到"——一类
   只在别人的机器上发生、本地永远复现不了的失败。成本：一份别名映射表（十几行），
   噪声可控。
2. **前端「导出的 API 函数有没有 UI 调用」**。后端有 `find_unwired --gate`，前端没有。
   实测：`client.ts` 导出 `deleteLibrarySource`，调用点只有 `App.vue` 一处——这一次
   是接上的，但没有任何东西阻止下一个人加一个没人调的封装。成本中等（要做
   `ts` 侧的 `ast` 或正则 + 基线），收益与后端那份一样。
3. **`data/` 与库文件的增长**。`library.prune` 写好了但不自动调用（`WIRING-GAPS`
   §13.3 记为"不算缺口"，理由是最坏情况可控）。判据可以确定（条数 > 阈值），
   但正确处置是运维决策，不是 CI 该拦的。**降级为"值得有一条健康检查，不值得进
   CI"**。

**C. 不值得进 CI**

4. **`docs/` 里的数字能不能复算**。`PLAN-VS-IMPLEMENTATION.md` 自己定的规矩是
   "凡是引用文档数字，必须指到复现脚本"——但"数字对不对"要真跑模型、真花额度，
   不是确定性判据。能查的只有"那个脚本还在不在"，那已经是 `docs` 档。
5. **`.env.example` 反方向（代码里有、文档没写）**。59 条，见上。
6. **commit message 前缀**（`fix:` / `feat:`）。判据确定，收益低，且容易变成形式
   主义检查——那种检查被绕过的方式是写一个符合格式的空提交。
7. **单独的前端 `type-check` 步骤**。看起来像漏了，其实 `npm run build` 就是
   `vue-tsc --noEmit && vite build`，CI 的 `Build` 步骤已经覆盖。**这条写在这里是
   为了下次不要再判它一次**。

判据那一列的含义：A 里五条都是"跑一遍就知道对错"；B 里第 1、2 条同样确定，只是
成本还没付；C 里每一条都需要人读一遍才知道对不对——那种检查加进 CI 的结果，是
半年后有一份没人敢改的豁免名单。

## 一类贯穿全仓的判据脆性：用"写法"代理"存在"

这一节是新的一类，与"判据确定/不确定"正交。它问的不是"判得准不准"，而是：

> **这个判据是在看"东西存在"，还是在看"东西被写成了某种样子"？**

第三轮修掉的那条是样板：`check_diagnostic_sides.py` 的静态那一半原来是
`re.compile(r'code\s*=\s*"([A-Z][A-Z0-9_]*)"')`——它认的是**关键字写法**。而同一个
语义在源码里有五种写法（关键字、位置参数、常量引用、三元、局部变量），另外四种
**静默消失**，12 个诊断码从来没有进过普查名单，而闸一直是绿的。

这类漏的共同形态是：**判据不红，名字不在名单里**。"不在名单里"与"判过了没问题"
打印出来一模一样，所以它比"红"危险得多——红会有人去看，漏不会。

下面是把 `scripts/check_*.py` 与 `scripts/acc3/*.py` 全扫一遍之后的清单。每条写
三样：**代理了什么**、**哪种写法会漏**、**漏了会假绿还是假红**（假绿更要命）。

| # | 判据在哪 | 用"写法"代理"存在" | 哪种写法会漏 | 漏了会 | 换得动吗 |
|---|---|---|---|---|---|
| 1 | ~~`check_diagnostic_sides.py` 的 `code="X"`~~ | 关键字参数 | 位置参数 / 三元 / 局部变量 / 常量引用 | 假绿（12 个码不在名单里） | **已换**：AST + 从类定义读 `code` 是第几参（§见 `DIAGNOSTIC-TWO-SIDES.md` §5.1） |
| 2 | ~~`acc3/find_unwired.py::_public_defs` 的 `("router.", "app.")` 装饰器前缀~~ | 装饰器写法 | `app.add_api_route(...)`、`r = APIRouter(); @r.get`、`@api_router.get` | 假红（真路由被算成零引用公开函数） | **已换**：全树扫 `X = APIRouter(...)` / `X = FastAPI(...)` 得到"哪个名字是路由容器"（纯语法，不做类型推断），再认 `add_api_route` / `add_route` 的 endpoint 参数。旧前缀**留作兜底**——跨模块导入的别名（`from app.x import router as r`）在本文件里没有那句赋值，认不出，兜底就是为它留的 |
| 3 | `acc3/find_unwired.py` 的顶层 `def name(` | `def` 这一种定义形式 | `NAME = lambda …`、`__getattr__` 动态导出、模块级 `functools.partial` | 假绿（棘轮看不见它） | 换不动（"公开函数"的定义本身是约定，不是语法）—— C 档 |
| 4 | `acc3/find_unwired.py` 的引用计数（AST `Name` 节点） | 名字出现在语法树里 | `getattr(mod, "name")`、字符串反射、`__all__` 之外的再导出 | 假红（真被用到的被算成 0 引用） | 半换得动：`getattr(常量)` 也认，动态拼名字仍认不出 |
| 5 | ~~`check_doc_claims.py` 的 `^\s*(?:async )?def (test_[A-Za-z0-9_]+)\s*\(`~~ | `def test_*(` 这一种写法 | 动态注册的用例（`globals()["test_x"] = …`、`setattr(…, "test_x", …)`、`module.test_x = …`），以及反方向：类内缩进的 `def test_*`（不被收集却算成"存在"） | 假红（"这条事实有运行时用例背书"被判缺失）+ 假绿（一个不会被收集的用例被当成背书） | **已换**：AST 取**模块顶层** `def test_*` + 三种动态注册写法（`test_names_in`）。**没**换成 `pytest --collect-only`：那要 import 整个 app（连库 + 网络闸），成本几十秒 × 每条背书，而且它把"收集器失败"与"用例不存在"挤进同一个格子——一个新的假红来源。两套实现互相对表（D 档）的正确形状是**断言两者一致**，不是拿贵的那套替换便宜的那套 |
| 6 | `check_doc_claims.py` 的 `export type Direction\s*=\s*([^;\n]+)` | 一行 TS 源码 | 多行联合、`type Direction =`（不带 `export`）、从别处 re-export | 假绿（"Direction 还是枚举"这个事实判不出来时会被当成成立/不成立各一半） | 半换得动：正则放到 DOTALL + 认 `type`；彻底要 TS 语法树 |
| 7 | ~~`check_doc_map.py` 的 `^\|\s*([a-z-]+)\s*\|\s*`([^`]+)`\s*\|`~~ | 行的字面格式（档名全小写、路径带反引号） | 档名写成 `Reference`、路径不加反引号、单元格里多一个空格 | **假红**（"有一行解析不了" + "那份文档没登记"——两条红，真因只是一次大小写笔误） | **已换**：`[A-Za-z][A-Za-z-]*` + 路径的反引号变可选。判据不会因此变松：档名写错**仍然红**，但红在 `check()` 的第 ③ 条 `[档位]`，那是它该报的那一条 |
| 8 | `check_doc_map.py` 的 `\[[^\]]*\]\(([^)\s]+)\)` | markdown 内联链接语法 | 引用式链接 `[x][ref]`、`[x](url "title")`（会带出 title） | 假绿（死链查不出） | 半换得动：加一条引用式定义的正则；判据会变成"两种链接语法"的并集 |
| 9 | ~~`check_script_hygiene.py` 的 `^\s*([A-Z][A-Z0-9_]+)\s*=`~~ | `.env.example` 里的一行声明 | `export NAME=1` | 假绿（声明的变量没被认出 → "代码里没人读它"那一档漏判） | **已换**：`^\s*(?:export\s+)?([A-Z][A-Z0-9_]+)\s*=`。**同时纠正这一格原来的描述**：它曾写成"模块级大写赋值 / `X: Final = …` 会漏 / 性格检查那一档看不见它"——三处都不成立。这条正则的匹配对象是 `backend/.env.example`，`Final` 在那里不存在；本仓库也**没有**"模块级常量"这个判据（全 `scripts/` 只有这一处 `[A-Z][A-Z0-9_]+` 正则） |
| 10 | `check_script_hygiene.py` 的 `(?:backend/)?scripts/[...]+\.py` | 字面路径 | `python -m scripts.x`、只写 `x.py`、写在代码块的 `$` 提示符后面 | 假绿（"docs 引用了已删脚本"查不出） | 半换得动：补 `-m scripts.x` 一种；`x.py` 太宽，会误认 |
| 11 | `check_no_secrets.py` 的 `environ\.get\(\s*["']NAME["']\s*,\s*["']默认值["']` | 这一种间接读写法 | `os.environ["K"] = v`、`environ.setdefault`、`getattr(os.environ, …)` | 假绿（一个硬编码的默认密钥不被当成命中） | 半换得动：三种写法各加一条正则；**这一条是 B 档**——只有反例输入能说清还漏什么 |
| 12 | `check_script_hygiene.py` 的 `^#\s*requires-optional:\s*(.+)$` | 注释格式 | 写在 docstring 里、写成 `# requires_optional:` | 假绿（可选依赖没登记 → 那一档不查它） | 换不动（格式就是约定，登记表只能有一种写法）—— C 档，但**它自己有 rejects 用例**（塞一个坏脚本） |
| 13 | `check_diagnostic_sides.py` 的 `[A-Z][A-Z0-9_]{2,}\*?`（判"这一列里哪个 token 是码"） | 全大写 ≥3 字符 | 码名带小写或数字前缀以外的字符（目前的设计里不存在） | 假红（把常量名当成码名——这正是它要防的） | 换不动：它已经在用"码全集"做交叉（`position_problems(text, codes)`），这就够了 |

**排序结论**：第 1、2、5、7、9 条**已换**（第 1 条是上一轮那次——它换的是
`check_diagnostic_sides` 的关键字判据，**不是** `find_unwired` 的装饰器前缀；后者这一轮才换）。
第 4、6、8、10、11 条换得动一半，剩下那一半是"语义"——归到 B 档（靠反例输入）。
第 3、12、13 条换不动，归 C 档（人的动作，见 `DIAGNOSTIC-TWO-SIDES.md` §七的分数）。

**每条换法都带一条"换之前错、换之后对"的用例**，否则换法本身就是新的脆性。四处都在
`backend/tests/` 里，且每一处都**把旧判据留在用例里当对照实现**（不是写在注释里说
"以前会漏"，而是断言同一个输入喂给两套实现给出不同结论）：

| 判据 | 用例 | 旧实现的读数 |
|---|---|---|
| 路由存在（第 2 条） | `test_rejects_find_unwired.py::test_a_router_bound_to_another_name_is_still_a_route`、`::test_a_function_registered_by_add_api_route_is_a_route` | 三个真路由只认得出 `router.` 那一个；`add_api_route` 完全看不见 |
| 用例存在（第 5 条） | `test_rejects_doc_claims.py::test_a_dynamically_registered_case_counts_as_evidence`、`::test_evidence_pointing_at_a_nested_def_is_a_problem` | 三种动态注册全漏、类内那个反而算存在 |
| 表格行（第 7 条） | `test_rejects_doc_map.py::test_a_row_that_only_differs_in_layout_still_parses`、`::test_a_tier_written_in_the_wrong_case_is_still_reported` | `_OLD_ROW` 在"档名大写"与"无反引号"两份输入上都是 `None` |
| `.env` 声明（第 9 条） | `test_script_hygiene.py::test_env_check_reads_an_export_line_too` | `_OLD_ENV_DECL` 在 `export NAME=1` 上一无所获 |

第三问也跟着这四条一起判了：**判据换不换得动，取决于"存在"能不能从语法上取到**。
四条里有三条能（AST 里有路由器赋值、有模块顶层 def、有 `.env` 的行），一条只能靠
反引号归属（第 9 条那种"注释里也长这样的行"）。取不到的那部分不是"换法不彻底"，
是"这个仓库里这件事没有语法立足点"，所以写着边界、不装作解决了。

★ 这份清单本身也有同一种脆性：它是**人在某一轮读出来的**，不是脚本枚举的。所以它
只能保证"今天读过"，不能保证"明天还在"。下一步该有的机器判据是：把"每个
`re.compile` 的匹配对象是什么"写成注释约定 + 一条扫 `scripts/` 的名单核对——那件事
现在**没做**，记在这里免得被当成已经做了。

## CI 的每一道闸 × 它依赖什么 × 干净 checkout 里有吗

上面那六档是**一道**闸。整个 CI 的两个 job 并行，判定步骤见下表（现数：后端 job 13 步
判定 + `Install`，前端 job 6 步判定 + `Install` / 缓存 / `Build`）。五连红期间后端 job
红在第 3 步「探针脚本卫生」，它**后面的六步一次
都没执行过**——所以那六步的 CI 结论当时根本不存在，"本地绿"被当成了它们的证明，
而那不是证明（前端 job 不受影响，一直在跑）。下面是逐道闸问同一个问题：

> **它读的东西在 `git ls-files` 里吗？** 不在，本地绿就不是结论。

判定用一棵干净 worktree（`git worktree add ../gm-cd HEAD --detach`）与主工作树对跑。
"两侧"指这两棵树。

| CI 步 | 判据读什么 | 干净 checkout 里有吗 | 两侧实测 | 修法 |
|---|---|---|---|---|
| `ruff check .` | `backend/` 全部 `.py` | 有 | 都 passed | 无。反方向：本地多扫未跟踪文件，只会更严 |
| 探针脚本卫生 | `scripts/`、`docs/`、`.env.example`、git 索引 | 有 | 修前 0 条 vs **6 条**；修后都 0 条（六档） | **已修**：`load` 档物化干净树；新增 `deps` 档查"本机有、CI 没有" |
| 文档断言与代码一致 | `app/**`、`conftest.py`、`openapi.json`、`deploy/`、`tidy.ts`、`git ls-files '*.md'` | 有 | 都 64 条判定，通过 | 无（它只读 git 里的文本） |
| 文档分级 | `docs/`、`README.md`、`INDEX.md`、`git ls-files '*.md'`；`git log` 只打印归档日期 | 有（**需 `fetch-depth: 0`**） | 份数按 `git ls-files '*.md'` 现数，两侧同数、通过 | 已配 `fetch-depth: 0`。日期不参与判据，否则每次重跑都要改文档 |
| 诊断码两侧覆盖 | `app/**/*.py` 的 `Diagnostic(...)` / `_Verdict(...)` 构造（AST，关键字与位置参数都认）+ `DIAGNOSTIC-TWO-SIDES.md`；可选跑 `data/acc_trees*` 真树 | 静态有；**真树没有** | 都通过，但**输出不同**：本地跑运行期那半，CI 打印"运行期未测量" | 已诚实降级，但 **CI 少测一半**。要补就把运行期那半固化成 golden JSON 入库，CI 比对 |
| 每条闸都有 rejects 用例 | `scripts/check_*.py` / `acc3/*.py` 的非零退出路径 + `tests/` 里"断言它会红"的用例 | 有 | 本机与干净 checkout 同结论（它只读文本与 AST） | 新增（第三轮）。它自己也有 rejects 用例，否则它在违自己的规矩 |
| DDL 与补列表一致 | `app/**/*.py` 的语法树 + SQL 字符串文本（f-string 的表名由模块级常量解析） | 有 | 本机与干净 checkout 同结论（不 import `app`、不连库） | 新增（本轮）。21 张表 / 161 列 / 补列 3 个 / 16 张表被建两遍；4 条 rejects + 2 条正例 |
| 注释里的符号 | `app/**` `scripts/**` `tests/**` 的注释、docstring 与语法树；`frontend/src`、`deploy`、`.env.example` 的 token；运行期取的标准库名表 | 有（前端与 deploy 都在 git 里；标准库名来自解释器，CI 是 3.12） | 本机与干净 checkout 同结论（只读文本与 AST） | 新增（本轮）。四档进闸 48 处 / 基线 44 条，每条带 reason；4 条 rejects + 2 条正例 |
| Test（pytest 全量） | 见下三行 | 大部分有 | **3470 passed / 37 skipped / 29 subtests，两侧逐条相同** | 无。`conftest.py` 清 23 个环境变量、库落 `tmp_path`、网络闸拦真请求 |
| 零引用函数棘轮 | `app/`、`tests/`、`scripts/` 文本 + 基线 JSON | 有 | 都 10 条在基线内（`scripts/acc3/unwired_baseline.json` 现数；这格原写 8，是那之后的两次提交各加了一条） | 无 |
| OpenAPI 快照 | `app/**`、`openapi.json` | 有 | 两侧 `export_openapi.py` 后 `git diff` 都是空 | 无（生成的 schema 不随 `.env` 的取值变） |
| `npm ci` | `package-lock.json` + 网络 | lock 有 | — | 依赖 PyPI/npm 的安装步骤本身就可能红，与本项目改了什么无关 |
| 契约类型（`gen:api` + diff） | **`npx --yes openapi-typescript@7.13.0`：每次联网拉包 + 本机 npx 缓存** | **没有** | **本机曾经两侧都跑不起来**（npx 缓存里缺这个包）；CI 上是绿的 | 加 `--prefer-offline` + CI 缓存 `~/.npm/_npx`。**没**提进 `devDependencies`：7.13.0 的 peer 是 `typescript: ^5.x`，本仓库钉 `^6.0.3`，实测 `npm install -D` 直接 ERESOLVE |
| `npm test`（vitest） | `src/`、`tests/`、`node_modules` | 源码有；`node_modules` 由 `npm ci` 建 | 干净树 93 文件 / 1461 通过 / 2 skipped | 无 |
| 用例成本闸门 | `tests/**/*.spec.ts` 文本 + `test-cost-baseline.json` | 有 | 都 199/199 | 无 |
| 零引用棘轮（前端） | `src/**`、`tests/**` + 基线 | 有 | 都 1 条 | 无 |
| 断链棘轮 | `openapi.json`、`client.ts` + 基线 | 有 | 都 9 断 / 1 死 | 无 |
| 可达性棘轮 | `src/**`、`tests/**` + 基线 | 有 | 都 3 条不可达 | 无 |
| `npm run build` | `node_modules` | 由 `npm ci` 建 | 未在本地验（`AGENTS.md` 要求交给 CI） | 无 |

四类"不在 git 里"的东西，以及各自的方向：

- **`backend/data/`、`backend/uploads/`**（`.gitignore` 的 `data/`、`uploads/`）：只有
  `load` 档与 `diagnostic_sides` 的运行期半段读它们。前者已修成物化干净树；后者已
  诚实降级成"未测量"，代价是 CI 少测一半。
- **`frontend/node_modules`**（`node_modules/`）：所有前端闸门都靠它，但 `npm ci` 会建，
  且 `package-lock.json` 在 git 里。变异来源是**联网**，不是"文件缺失"。
- **本机环境变量与 `backend/.env`**：`conftest.py` 清了 23 个变量；`app/` 里没有任何
  `env_file` / `dotenv` 加载（`backend/.env` 只给 `run-backend.bat` 那种启动脚本看），
  所以 `.env` 的存在不改变任何用例。这一条**当初就不是**靠"记得清"成立的，是靠用例。
- **本机的包与操作系统**（这一条是修完树之后才暴露的，见上一节）：本机装过但
  `requirements.txt` 没声明的包、只在某个平台存在的标准库模块、以及硬编码的绝对
  路径。三条都由 `deps` 档 + 「路径以 `__file__` 为锚」这条规矩接管。

还有两处与"干净 checkout"不同源、但同样会造出"本地 ≠ CI"的东西，写下来免得下次
重新判：

- **换行符**：`core.autocrlf=true`，工作树的 `.py` 有 CRLF，git 里的 blob 是 LF。
  `Path.read_text()` 走 universal newlines，`ts.createSourceFile` 与 ACL 也无关于换行，
  所以现有十六道闸两侧一致（前端四道已在 CRLF 的干净 worktree 上对过读数）。
  **判：CI 里不需要显式设 `autocrlf=false`**——runner 是 Linux、默认就是 false，而
  `.gitattributes` 的 `* text=auto eol=lf` 已经让 blob 权威为 LF；在 CI 里再设一遍
  只是把同一件事说两次。**要守的是写法**：新写的闸门读文本一律 `read_text()` /
  `splitlines()`，不要 `split("\n")` 或按字节算偏移——那种写法在 Windows 上写出来
  只会在这台机器上对。
- **Python 版本**：本地 3.13、CI 钉 3.12。`scripts/_two_arch_check.py` 里有 PEP 701
  的嵌套引号 f-string（3.12+ 才合法）。**判：不改本地版本，改判据**——
  `imports` 档现在用 `ast.parse(source, feature_version=(3, 12))` 再解析一遍，
  所以"用了比 CI 新的语法"在本地就红，不必等 CI。运行期行为差异（stdlib 某函数
  签名变了之类）没有机器判据，只能靠 CI；这一半记在这里，别假装它已经被覆盖。

按风险排的下一次红：**`gen:api`（唯一要联网的闸）> 诊断码运行期那一半（CI 永远
不测）> 新写的、直接读 `backend/data/` 或本机环境的脚本（`deps` 档接了后一半）>
`npm run build`（未本地验）**。

## 跑法

    cd backend
    python scripts/check_script_hygiene.py              # 全跑，打印
    python scripts/check_script_hygiene.py --gate       # 闩门：有违规退出码 1
    python scripts/check_script_hygiene.py --only env   # 只跑一档

    python scripts/check_gate_rejects.py                # 每条闸有没有"喂反例必须红"的用例
    python scripts/check_gate_rejects.py --gate         # CI 用：缺一条非零退出

    python -m ruff check .                             # lint（CI 里钉 0.9.10）

    python scripts/check_schema_columns.py              # DDL 与补列表的列集合一致性
    python scripts/check_schema_columns.py --gate       # CI 用：不一致就非零
    python scripts/scan_sync_comments.py --missing      # "注释说两处必须一起做"里没有判据的那组
## 「改了这里那里也要改」：一句注释与它背后缺的那个判据

### 起因：那句话守了好几天，然后在合并那天没被读到

2026-11-28 合并 PG 那一版：对方那份 `app/db/schema.py` 是从四天前的 base 抄的，没有
本仓新增的 `edit_events.parent_id`。而 `edits.record()` 的 INSERT 带着这一列，于是每条
INSERT 抛 `no such column`，被 `record()` 自己的 `except Exception` 吞成一条 warning：
**编辑事件静默丢失**，现象只是"改动统计一直是 0"。当时只有"读代码 + 对照旧
`_ensure_columns`"才找得到。

而 `schema.py` 里早就写着一句："DDL 管新库、这张表管老库，**两处必须同时写**"。
它不是没人写，是**它只在人读到的那一刻生效**——而合并那天，读到它的那个人是抄 base
的人，不是写它的人。

这一类句子（"两处必须一致 / 必须同时改 / 与 X 同源 / 不要分叉"）在本仓有多少？本节
回答这个数，并给出"哪些能变成闸"的判据。

### 扫法：`scripts/scan_sync_comments.py`（它是清单，**不是闸**）

判据两步：

1. **命中**：注释 / docstring 里出现 14 种句式之一（中文 10 种：必须同时 / 两处都 /
   两处必须 / 不要分叉 / 必须同步 / 改了这里 / 同时改 / 同源 / 保持一致 / `与 `X` 一致`；
   英文 4 种：must also / keep in sync / both must / same as）。
2. **附近有没有判据**：按三档距离取最近的一档，**每一档都要求"点名"**——判据的代码里
   必须出现这句提醒提到的那个名字：

   | 档 | 判据 | 强度 |
   |---|---|---|
   | 同函数 | 同一个函数体里有 `assert` / `raise` / `is` 断言 / 引用 `check_*`，且点名 | 强 |
   | 同文件 | 同一文件里有，且点名 | 中 |
   | 同仓 | 某道闸 / 某条用例的文本提到这个文件的路径 | 间接（几乎不构成证据） |
   | 无 | 都没有 | **这一组是产出** |
   | 未点名 | 句子没说清是哪两处 | 人与机器都判不了 |

**为什么必须"点名"**：不点名时"附近有 assert"会把 `tools.py` 一个文件里的 42 处命中
全部算成"有判据"——那不是"有判据"，那是"这附近有代码"。

**它为什么不是闸**：命中靠正则，而"保持一致"在中文里也用于"行为前后一致""两处渲染
一致"，假阳率必然不为 0。把它做成 `--gate` 的结果是一份没人敢改的白名单，正是本文档
第一节反对的那个死法。它该做的是**每轮跑一次、把"无"那一组读一遍、把机器可判的挑出来
做成真闸**——下面就是这一轮读出来并做掉的两条。

**边界**：只扫 `.py`。前端那侧的同源判据是 vitest 的 `expect(...)`，形状不同；前端注释
里的"两处都"多半在说"两处渲染逻辑一致"，不是 schema 那种两处定义同一件事。

### 读数（`python scripts/scan_sync_comments.py` 现算）

| 档 | 处数 |
|---|---|
| 同函数（判据在同一函数里，且点名） | 10 |
| 同文件（判据同文件，且点名） | 26 |
| 同仓（某道闸/某条用例提到这个文件） | 45 |
| **无（这一组是产出）** | **44** |
| 未点名（句子没说是哪两处） | 53 |
| 合计 | 178 |

"有判据"的那三档合计 81 处，**其中只有 10 处是同函数**——也就是说，**绝大多数这类
提醒，即使有判据，也不是它周围那句断言在守它**，而是"这个文件里恰好有别的断言"。

### 那 44 处：逐条判成 a（能做成 D 档闸）还是 b（不能）

判 a 的标准三条（这一节的全部判据）：**两处都机器可读**、**错了是静默失效而不是显式
报错**、**成本可控**。

| 文件:行 | 那句（缩） | 两处是什么 | 判 |
|---|---|---|---|
| `app/agent/ops.py:462` | 判据与 `shapes._split_edges` 必须同源 | 迁移分流 ↔ 边分层（两个纯函数） | **a**：同一批边喂两条判据对拍 |
| `app/agent/provider.py:41` | 异常类型同源 | 异常类 ↔ `_UNAVAILABLE_STATUSES` | b：一个是类型、一个是状态码集合，没有可比的一对值 |
| `app/generation/budget.py:362` | 算术与 `scaled_initial_nodes` 同源、方向相反 | 正推 ↔ 反推的同一个公式 | **a**：正推的输出喂回反推必须回到原值 |
| `app/generation/service.py:1282` | 截断判定与一次性路径同源（`_parse_choice` 是唯一实现） | 两条路径共用一个函数 | b：**已经是单一实现**，`import` 就是判据 |
| `app/importing/json_import.py:188` | 判据与契约 `DiagramContent` 的判别同源 | 顶层键判形状 ↔ 契约判别 | **a**：同一批 JSON 喂两条判据，结论必须一致 |
| `app/importing/markdown.py:126` | 阶段标题分隔符与 `_flow_stage_heading` 同源 | 导入侧常量 ↔ 导出侧**字面量** | **a → 本轮已做成闸**（见下） |
| `app/importing/normalize.py:148` | 角色必须与 `Node.role` 同源 | 归一化层 ↔ 契约字段 | **a**：枚举角色值喂归一化层，断言一个不丢 |
| `app/knowledge/graph_extract.py:6` | 机会与 `entities` 逐字一致 | 提示词里的两处措辞 | b：文档语义 |
| `app/knowledge/graph_ingest.py:41` | 失败粒度与 `failed` 的语义保持一致 | 语义 | b |
| `app/knowledge/library.py:34` | `text` 与 `content_hash` 必须同步 | 填的是**同一行的两列**（这张表里唯一不是"两个实体"的一行；它真正指向的两处见下） | **a → 本轮判"不做闸"**：入库只有一条写路径，指纹与正文同一次 `INSERT`。详见「`text` 与 `content_hash`：那句'值最高'其实是距离最短的一条」 |
| `app/knowledge/library.py:220` | 落库的永远是与 `text` 一致的那个 | 同上一行 | b → **本轮已归 `check_source_hash_sync.py` 管**（① 对拍 + ③ 唯一写点） |
| `app/knowledge/library.py:468` | `chunk_vectors` 不删，与 `prune` 一致 | 两条淘汰策略 | b：策略对齐是语义 |
| `app/knowledge/shelf.py:201` | 字段名与 `library.list_sources` 保持一致 | 两个 dict 的键 | **a**：键集合对拍 |
| `app/mindmaps/router.py:79` | `/edits/health` 与 `/{map_id}/edits` 同源 | 两条路由的路径段 | **a**：路由表静态可查 |
| `app/optimization/label_length.py:42` | `_structure_audit.py` 从这里 import 同一个数 | 探针 ↔ 产品常量 | b：已经 `import`，同源成立 |
| `app/optimization/label_length.py:79` | 口径（`limit`）与渲染层同源 | 后端截断 ↔ 前端渲染 | b：跨语言；前端有自己的用例 |
| `app/optimization/link.py:26`、`:40` | 它与哪条论证线同源 | 提示词文案 / JSON 示例里的说明 | b：**误命中**（说的是"指向哪条线"，不是要求同步） |
| `app/settings/router.py:176` | 判据与 `_config()` 一致 | 两处判"配置齐了没有" | **a**：同一批设置喂两条判据 |
| `scripts/faithfulness_of_sse.py:3` | 口径与 `measure_graph_outline::faithfulness` 同源 | 两个探针 | b：测量口径 |
| `scripts/measure_branch_expansion.py:136` | 与 `_branches_message` 同源 | 探针复刻生产消息解析 | b：测量口径 |
| `scripts/measure_detail_sentences.py:358` | 口径与 `measure_scale._text_budget` 一致 | 两个探针的同一个公式 | b：测量口径 |
| `scripts/measure_external_rank_policy.py:259` | 与生产同源的分数地板 `external.SCORE_FLOOR` | 探针常量 ↔ 生产常量 | **a**：一行 `==` 断言，最便宜的一条 |
| `scripts/measure_flow_data_roles.py:106` | system 与 `_generate` 逐字同源 | 探针复刻提示词 | b |
| `scripts/measure_generation_strategy.py:277` | 与 `_count_refs` 同口径 | 探针 ↔ 生产判据 | b |
| `scripts/measure_link_placement.py:37` | 环境变量必须与 `run-backend.bat` 一致 | 文档 ↔ **本机** `.bat` | b：那个文件在 `.gitignore` 里，CI 上根本没有 |
| `scripts/measure_multimodal_mix.py:8` | 与这个节点自己的 `source_refs` 同源 | 语义 | b：误命中 |
| `scripts/measure_title_length.py:13` | 两者词面同源 | 两句话的措辞 | b：误命中 |
| `scripts/measure_two_arch.py:268` | 口径与 `measure_generation_strategy` 同源 | 两个探针 | b |
| `scripts/probe_history_health.py:6` | 口径与运行时完全同源 | 探针 ↔ 生产判据 | b：要对拍得先造树，成本高于本轮 |
| `scripts/scan_sync_comments.py:11`、`:37`、`:38` | —— | 这个脚本在描述那句话与它的边界 | b：误命中（自指） |
| `tests/test_agent_loop.py:1052` | 文档与校验同源 | 同一个 Pydantic 模型生成 | b：这句本身就在用例里，已被它保证 |
| `tests/test_agent_tools.py:590`、`:616` | 与 `GENERATED_LABEL_MAX_CHARS` 同源 | 用例 ↔ 常量 | b：已 `import` 常量 |
| `tests/test_deep_slicing.py:120` | 与 `_generate_deep` 的消息格式同源 | 用例辅助函数 ↔ 生产格式 | b：改格式时用例会先红 |
| `tests/test_external_selection.py:13` | 数字口径与 `docs/EXTERNAL-SELECTION.md` 一致 | 用例断言 ↔ 文档数字 | **a**：`check_doc_claims` 那套"事实 + 探针"能接 |
| `tests/test_flow_edge_layers.py:11` | 判据与 `shapes._split_edges` 必须同源 | 与第 1 行**同一件事** | **a**：与第 1 行合并成一条闸 |
| `tests/test_library_wiring.py:4` | 这条链有三处必须同时 | 三处接线 | b：哪三处要靠读上下文 |
| `tests/test_settings_panel.py:551` | 与其余三个字段同源 | 面板字段 ↔ store 字段 | b：面板用例已覆盖该行为 |
| `tests/test_shared_constants.py:334` | 两套键同源（`DiagramKind`） | 前端键 ↔ 后端 `Literal` | b：跨语言；已有 `test_shared_constants.py` |
| `tests/test_skeleton_groups.py:265` | 判据与 `_cross_branch_duplicates` 同源 | 两个纯判据 | **a**：对拍 |
| `tests/test_verify_states.py:75` | 造带引用的树时必须同时给 `source_usage` | 用例造数据 | b：这句就在用例里 |

数的读法（44 处按"同一件事"合并成行，行数少于处数）：**13 条 a，其中 2 条已做成
（分隔符那条；本轮那条 `library.py:34` 是按 c 档形态做的，见后两节），剩 11 条待做；
31 条 b**。a 里成本最低的三条是
`measure_external_rank_policy.py:259`（一行 `==`）、`app/mindmaps/router.py:79`
（路由表）、`app/knowledge/shelf.py:201`（键集合）。

**上一轮写的"值最高的是 `app/knowledge/library.py:34`（`text` 与 `content_hash`
不同步 = 去重静默失效）"这一条，本轮判为不成立**，理由三条（下一节逐条给证据）：

1. "去重静默失效"这六个字**不在注释原文里**——原文说的是"表内自相矛盾""改它等于换
   一条记录"。它是本次扫描写进这张表时的批注，而排序是照批注的严重性做的。
2. 这个风险在两条真实库里**一次都没发生过**：现库与迁移前那份 SQLite 实录，
   `content_hash <> sha256(text)` 的行数 **0**、同 `text` 的两行 **0** 组。
3. 它的"两处是什么"填的是**同一行的两列**——本表里唯一不是"两个可机读实体"的一行。
   按本节的 a 档标准（两处都机器可读、错了静默、成本可控），第 1 条就不成立：
   没有"两处"，只有一处写点。

真正可机读的两处是它的**邻居**：`app/ingestion/service.py` 的 `write_content_hash` 与
本模块的 `content_hash` 各写一遍 `sha256`（这是 c 档形态，不是 a 档）。那一处本轮做成了
闸，见「正文指纹有两份实现」一节。

b 里 **9 条是误命中或自指**（`link.py` 两处、`measure_multimodal_mix`、
`measure_title_length`、本扫描器三处、`test_verify_states`、`graph_extract`），
**9 条是"测量口径"**（探针复刻生产公式，只影响文档里的数，不影响产品）。

### 本轮真做成闸的两条

**第一条：`check_schema_columns.py`（新闸，进 CI）**

把"DDL 管新库、补列表管老库，两处必须同时写"那句注释变成四条判据，纯静态、不连库：

1. 补列表的表名 ∈ DDL 的 `CREATE TABLE` 表名集合
2. 补列表的列名 ∈ 该表的列集合
3. 方向单向：`INCREMENTAL ⊆ DDL`（反方向正常，不报）
4. `ensure_columns(conn, 表, {"列": 声明})` 的**每处字面量调用点**，列也必须在 DDL 里

第 4 条是这一轮新增的，理由是**那句话有三个副本而不是两个**：`INCREMENTAL_COLUMNS`
一份、`edits.py` 自己调 `ensure_columns` 补 `parent_id` 一份、`memory/store.py` 补
`owner` 一份。只按 1–3 判，`edits.py` 那份仍然是"没有任何东西提醒"的状态。

**变异验证**：把 `edit_events.parent_id` 从 DDL 列集合里拿掉 → 立刻报 **3 条**
（②列不在表里、③方向不成立、④`edits.py:82` 补的列不在 DDL 里）。三条一起报是设计：
它们是同一件事的三个说法，读的人一眼能看出"新库缺这一列"。

**解析可靠性（这一节最该被质疑的地方）**：判据的立足点是"把 SQL 字符串解析成表名 +
列名"，解析器只认 `CREATE TABLE [IF NOT EXISTS] 名字 ( … )`，列 = **顶层逗号**切分后
首个词，跳过 `UNIQUE` / `PRIMARY KEY` / `FOREIGN KEY` / `CHECK` / `CONSTRAINT` /
`EXCLUDE`；列名两边的 `"` 剥掉（`library_chunks."end"`）。两处坑都踩过：

- f-string 的每一段在语法树上也是独立节点，不排除它们会把 `"CREATE TABLE IF NOT EXISTS "`
  这一段报成"有开头没形状"；
- 表级约束里**有空格**（`UNIQUE(a, b)`），按 `split()[0]` 取词会得到一个叫
  `UNIQUE(a,` 的假列——两边写法一旦不同（`UNIQUE(a,b)` vs `UNIQUE(a, b)`）就假红。
  改成取**首个标识符**。

**解析不出来一律红，不跳过**：跳过等于"这一条判不了，而判不了在终端上与'判过了'打印
出来一模一样"。三种情形都报，并指出**具体哪一条、哪一行**：`DDL` 不是字符串元组 /
某条建表括号不配平或切不出列 / 表名里留着 `{占位符}`。

**读数**：21 张表 / 161 列；补列 2 张表 / 3 个；`ensure_columns` 字面量补列 8 列（核对
过的）；全 `app/**` 37 处建表语句、**16 张表各被建两遍**。

**第二条：同一个表名多处建表，列集合必须一致（并入同一道闸）**

这是扫描结果里**唯一成体系的形态**：16 张表各被建两遍——`app/db/schema.py` 一份
（真正在跑的那份，`init_schema()` 只读它），加上 `auth/store.py`、`memory/store.py`、
`settings/store.py`、`prefs/style.py`、`prefs/profile.py`、`knowledge/library.py`、
`knowledge/vector_cache.py`、`knowledge/external_cache.py`、`generation/quota.py`、
`auth/throttle.py` 各自 `ensure_schema` 里一份（生产路径上没人调，但它们是**完整的
建表 DDL**）。

两处分叉时的症状：**因为另一份从来不执行，改它不会让任何用例变红**，而它看起来就是
"那张表的建表语句"。这正是 `parent_id` 那次事故的形态。今日实测 16 对列集合全部相同
（所以这道闸第一天是绿的），而它守的东西此前只由 `schema.py` 的一句注释守着。

红了的两种处置：**两处一起改**，或者**删掉不跑的那份**（后者更好，`schema.py` 的
docstring 里就写着"新代码不要照着抄"）。

**第三条（顺带）：阶段标题分隔符的往返用例**

`app/importing/markdown.py:126` 写着"阶段标题里'名字 ｜ 正文'的分隔符，与
`export.service._flow_stage_heading` 同源"。实际形态是：导入侧按常量
`_STAGE_BODY_SEP` 拆，导出侧在 f-string 里写**字面量** `｜`——两处唯一的联系就是那个
字符。判据做成**往返**而不是"两个常量相等"（`tests/test_export.py::StageHeadingSeparatorTest`）：

    导出 → 导入 → 再导出：阶段根的正文回到 `note`，两次导出逐字相同

**变异验证**：把导出侧的 `｜` 改成半角 `|`，两条用例都红，而失败信息正是那种静默失效
的样子——`label` 变成 `'提交|把单据拍照上传'`，产品侧不会抛任何异常。

### 为什么这种句子会长期只以注释形式存在

三种成因，逐个判（判清了才知道下一个该找哪种句子）：

1. **写的时候两处确实一致，注释只是提醒。** 这是最常见的：`schema.py` 那句话写下的
   那一刻，16 张表的列集合确实相同（本轮实测仍是）。这类句子的危险在于**它是对的**，
   所以没有任何人因为"这句话错了"而去动它。
2. **想加闸但当时判断"太麻烦"。** 判：**少**。分隔符那条的成本是"一条往返用例"
   （本轮 30 行），`measure_external_rank_policy` 那条是一行 `==`。真正拦住它们的不是
   成本，而是**"同源"这件事看起来像一句话，不像一个可测的性质**——没人想到它是可以
   断言的。
3. **加闸的人不在写那句话的上下文里。** 判：**这是主导成因，而且它的形态比"人不在场"
   更具体**——`edits.py` 的注释自己写着："仓储层一个字节没动——它正在被别人改。"
   两个副本的维护者在**不同的时间、不同的分支**上。`parent_id` 那次事故就是这一条的
   直接产物：补列的人知道两处，抄 DDL 的人不在那个位置。

所以闸的价值不在"提醒人"（提醒已经写在那里了，而且写得很清楚），而在**让不同时间、
不同分支上的两处在一个判据上对齐**。

### 更硬的一问：有没有一个统一形态，能不能一次扫出来

**有统一形态，一句话是**：*同一份"口径"被写了两遍，靠一句"同源"记着。* 它有三种子形态：

1. **同一张表 / 同一个常量被两处定义**（`schema.py` DDL ↔ 各模块 `ensure_schema`；
   `INCREMENTAL_COLUMNS` ↔ `edits.ensure_schema`）→ **本轮已由这道闸覆盖**。这一形态
   的判据是"取两次定义、比集合"，不需要懂语义。
2. **同一份判据 / 口径被两处实现**（`shapes._split_edges` ↔ `ops` 的迁移分流；
   `measure_*` 复刻生产公式；阶段标题分隔符）→ **机器可判，但判据必须是"对拍"而不是
   "形状"**：同一批输入喂两条路径，断言输出一致。本仓现在**只有 1 道**这样的闸
   （本轮那条往返），而 a 档里还有 11 条同类。
3. **代码 ↔ 文档 / 提示词的语义承诺**（`Node.role` 与提示词措辞、文档里的数）→ 不可
   静态判，只能走 `check_doc_claims.py` 那套"事实 + 探针"。

**能不能一次扫出来？** 能扫出**句子**（`scan_sync_comments.py` 就是），**不能扫出
分叉**——因为句子是人的自我声明，它与代码是否真的一致是另一件事。所以真正能"一次扫
出来、不必每次靠人读"的那道闸不是"扫分叉"，而是**扫声明**：

> **注释里反引号写到的符号，必须存在。**

本仓对 `import` 目标已经有这道闸（`check_script_hygiene.py` 的 `imports` 档：`from
app.x import y` 里的 `y` 必须还在）。对**注释里提到的符号**没有。两者抓的是同一类腐烂：
改名 / 删除之后，那句"必须与 `X` 同源"里的 `X` 已经不在了，而**句子仍然读得通**——
它是这个仓库里最便宜的一种假绿。

**给判断：那道闸该是下一轮的第一条。** 判据形状：把 `app/**`、`scripts/**`、
`tests/**` 的注释与 docstring 里所有反引号片段取出来，去掉明显不是符号的（含空格、
中文、`*` 通配、以 `.md` 结尾的文档名），对每个形如 `模块.符号` / `函数名` / `常量名`
的片段问"它在不在"（AST 名表 + 模块路径表 + 文档路径表三份现算）；不在就红。成本预计
一份名表 + 一次全仓扫（本脚本已经在做前半段），代价是假阳——所以第一版只能当
`--report`（只打印），读数稳定后再决定要不要 `--gate`，这与 `check_no_secrets.py` 的
棘轮路子一致：**先量，再判**。

## 「注释里反引号写到的符号必须存在」：上一轮那句建议，这一轮做成了闸

上一节最后留了一句：**扫分叉扫不出来，扫声明扫得出来**，而最便宜的那道声明闸是
"注释里反引号写到的符号必须存在"。这一轮把它做成了 `scripts/check_comment_symbols.py`
（`--gate` 进 CI），并把当时"先量再判"的那半段也补上了。

### 先说量（`python scripts/check_comment_symbols.py` 现算，别抄这里的数）

| 量 | 现值 |
|---|---|
| 注释 / docstring 里的反引号片段 | 25423 |
| 其中形状是符号（含开关 182） | 15682 |
| 在载体里找到 | 14822 |
| 缺失 | 273 |
| 认不出（**不判**） | 10328：非符号 9559 / 对象成员 764 / 未知开关 5 |
| 四档进闸 | 48（`cross` 11 / `case` 11 / `renamed` 25 / `declared` 1） |
| 基线 | 44 条（去重后），每条一个 reason |

"形如符号的有一万五千处、缺失两百七十三处"这个比例是本轮最重要的一条读数：它说明
**这道闸不能全判**。全判就是两百七十多条基线，没人会读；而一份没人读的基线，与没有
闸的区别只是多了一个文件。

### 判据四步

1. **取片段**：`.py` 的注释与 docstring 里的反引号。切法不重写——直接用
   `scan_sync_comments._comments()` / `_BACKTICK` / `PATTERNS`（上一轮为同一件事写的
   那一份）。**复制一份正则就会有两份定义**，那正是本节通篇在说的事。
2. **分形状**：符号 / 开关 / 路径 / 提交号 / 散文。规则只在 `_is_symbol` 一处：
   含空格或中文、含 markdown 强调符、纯小写短词、语言与 SQL 关键字、文件名、主机名、
   提交号、编号（`ops.3`）、占位符（`_xxx`）、以 `_` 结尾的前缀说明（`probe_`），
   一律进散文档。**判据只有一个方向：宁可漏，不可乱红。**
3. **解析**：问"它在本仓的**载体**里存在吗"。载体是现算的名表，不是全仓 grep
   （后者会把"注释里自己写了一遍"也算成存在——这个仓库的注释密度足以让一张 grep 表
   全绿）。五类载体：AST 定义名（`def`/`class`/模块级赋值/类体成员）、模块表（点分名
   与短名 → 唯一那个 `.py`）、代码词汇（`Name`/`Attribute.attr`/`import` 别名/形参/
   非 docstring 字符串里的 token）、标准库与内建名（运行期取 `builtins` + `typing` +
   `sys.stdlib_module_names`）、邻树词汇（`frontend/src`、`deploy`、`.env.example`
   的 token——后端注释确实会指向前端符号与部署项）。
4. **归档**：`missing` 不是一个筐。四档进闸、两档不进：

   | 档 | 判据 | 为什么进/不进 |
   |---|---|---|
   | `cross` | 含点且首段**解析到了**本仓某模块/类，而 symbol 不在里头 | 进：这里有唯一正确答案 |
   | `case` | `test_*` 形状，而全仓没有同名 `def test_*` | 进：用例名是最常被改的东西，"这条用例钉着"是最常见的指向方式 |
   | `renamed` | 名字不存在，而定义名里有一个近似名（只差前导下划线 / 单复数 / 一处替换 / **旧名+后缀**） | 进：改名残留，失败信息直接给候选 |
   | `declared` | 不存在，且出现在"必须同时 / 同源 / 保持一致"那句附近（句式取自 `PATTERNS`） | 进：那些句子的全部价值就是指向另一处 |
   | `unjudged` | 其余 | **不进**：判不了就说判不了 |
   | 未达符号档 | 散文 / 路径 / 提交号 / 编号 / 关键字 | 不进：本来就不是符号 |

### 收窄：上一轮建议的"只判声明句附近"，被数据否掉了

上一轮的建议是"只管『同源/必须同时』那句话附近的反引号符号"。实测：**那 178 处声明句
附近进闸的只有 1 条**（还是散文词），而 44 条真问题里 43 条的注释**不在任何声明句旁边**。
`app/db/errors.py:10` 那句"旧代码里 `_ensure_columns` 靠……"不在任何"必须同时"句附近，
而它恰恰是这一轮要抓的样本。

所以收窄的判据不是"句子在哪"，而是"**这个引用的形状判不判得了**"：`cross` / `case` /
`renamed` 三档都给出了唯一答案，`declared` 只是顺带接住"句子旁边那种"。**上一轮那条
建议的收窄方式与它的目的（抓住腐烂）不同向**——这一条要记下来，别再提第二次。

### 两处判据脆性（都是这一轮撞出来的，都写成了代码里的注释）

**① 判据自己的源码替被检查的名字发免死牌。** 第一次变异验：把 `ensure_columns` 全仓
改名成 `ensure_columns_v2`（只改 `NAME` token，注释不动），闸**还是绿的**。原因：
`check_schema_columns.py` 里写着 `_callee(node.func) == "ensure_columns"`，另一处失败
提示写着"④ `ensure_columns` 表名解析不出"——这些字符串进了载体词汇表，于是那个名字
永远"存在"。修法三条：docstring 不算载体（它是注释的载体，算进来就是循环）、
`re.compile(...)` 一族与比较式里的字符串不算、**`scripts/` 的字符串整体不算**（那里的
字符串是判据的输入/输出文本，不是名字的定义）。结构名（`def`/赋值/类成员/属性）仍算。

**② "加后缀"的改名第一版看不见。** `_near_defined` 原来只有三条规则（前导下划线 /
单复数 / 等长一处替换），对 `_stamp_origin` → `_stamp_origin_x` 这种**加后缀**的改名
完全无效——而那正是最常见的改法。变异验逼出规则 4（单向、原名 ≥ 6 字符、原名不全大写；
后两条挡掉 `INNER` ↔ `INNER_LAYER`、`_ENTRY` ↔ `_ENTRY_HEAD` 这种"短词 + 后缀恰好撞上"
的假阳——第一版没收紧时一天造出 60 条假阳）。

### 变异验（把真符号改名，看引用它的注释红不红）

样本是**今天真发生过**的那次改名：`_ensure_columns` → `ensure_columns`。做法是把
`ensure_columns` 全仓改成 `ensure_columns_v2`（`tokenize` 只替换 `NAME` token，注释与
字符串不动，19 处），再跑 `--gate`：

    [fail] 注释指向的符号不存在（8）
      app/mindmaps/edits.py:76      `db/schema.ensure_columns`（cross）
      app/settings/store.py:206     `ensure_columns`（renamed；近似名 `ensure_columns_v2`）
      tests/test_edit_events.py:687 `ensure_columns`（renamed；近似名 …）
      tests/test_edit_parent.py:248 `ensure_columns`（renamed；近似名 …）
      scripts/check_schema_columns.py:388 `ensure_columns`（renamed；近似名 …）
      scripts/check_comment_symbols.py:13 / :455 / :557（这道闸自己的 docstring 在讲这个名字）

八条覆盖 `app/` `scripts/` `tests/` 三棵树，失败信息里直接写着"近似名
`ensure_columns_v2`"——读的人不需要自己去找。`git checkout` 恢复后 `--gate` 回绿，
工作区与变异前逐字节相同（`git status` 只有本轮的三个新文件）。

**历史那次改名本身也已经抓到了**：`_ensure_columns`（9 处）、`_drop_columns`、
`source_ref`（4 处）、`source_refs._evidence_problem`（4 处）、
`test_one_path.test_external_switch_off_says_it_was_switched_off`（4 处）、
`repository.record_edit_event`、`tools._apply_ops_at`、11 条不存在的用例名——这些就是
基线那 44 条的绝大部分。

### 它不判什么（这一节是这道闸的边界，别当天花板读）

- **`unjudged` 225 条没有判。** 里面必然还埋着真问题。这一版的选择是"把判得了的判死、
  判不了的明确列出来"，`--report` 会把它们全列出来供每轮读一遍。
- **不判"全大写常量名"**（实测否掉）。`MINDMAP_SECRET` / `MINDMAP_ADMIN` /
  `GRAPH_STALE_EVIDENCE` / `_FALSY` 在注释里的出现**全部是"我们故意不给这个名字"的
  叙述**（"为什么不给一个 `MINDMAP_SECRET`：多一个环境变量就多一种忘了设"）。判红它们，
  闸第一天就会对着正确的段落红十次。
- **不判对象成员**：`store.add(...)` 里的 `store` 是调用处的形参，`function.name` 是
  上游 JSON 的字段。静态取不到"这个对象有什么成员"，猜一个比不判更糟。
- **不判"那句话说的对不对"**。`ensure_columns` 存在，而"必须同时写"那件事仍然可能没人
  检查——那是 `check_schema_columns.py` 那一族的事。两道闸叠起来才覆盖"名字还在 +
  语义一致"，单独任何一道都不是。
- **跨语言只做了后端 → 前端/部署一个方向**，且只取 token 不做类型。

### 一条规则（本轮真正可复用的东西）

> **判据的可靠度只有两个证据：载体与反例。载体 = 我读的是语法里的事实，还是它被写成的
> 样子；反例 = 有一个我没参与构造的输入能让它红。缺一个，它就是在打印 `[ok]`。**

"载体"这一条是本轮的新说法，对着 `docs/` 那张"用写法代理存在"的 13 行清单：
`code="X"` 只认关键字写法、`def name(` 只认这一种定义形式、`router.` 只认这一种前缀——
它们读的都是"它被写成了什么样子"。换法只有一个方向：**从语法里取事实**（AST 定义名、
类字段顺序、模块表），取不到就诚实写边界。

"反例"这一条是 `check_gate_rejects.py` 那一轮的说法，本轮又加了一半：**反例的输入最好
不是你构造的**。这条闸的反例里有 4 条是造出来的（`_stamp_origin` 那种），但真正让它
可信的是那个真样本（`_ensure_columns` 那次改名）——以及**变异验**：改坏源码，看它红不红。
构造的反例只能证明"闸会红"，真样本与变异才证明"它在那件事上会红"。

## 正文指纹有两份实现：a 档里"值最高"的那条，做出来是 c 档

### 一、先核那句话在说什么

`app/knowledge/library.py` 的模块 docstring（第 34 行附近），原文：

> - `text` 与 `content_hash` 必须同步。只更新其中一个会让表内自相矛盾，而
>   `content_hash` 是唯一键，改它等于换一条记录。

它在「复用已有记录时只更新 `last_used_at`」这一节里，是"为什么不覆盖 `text` /
`filename` / `kind` / `metadata`"的第二个理由。所以它说的"同步"是**两列同时改**，
场景是"复用路径上有人去 UPDATE 其中一列"。

判 **a，且那条路径不存在**：

- 入库只有一条写路径 `_ingest_one`，指纹与正文在同一次 `INSERT` 里写进去；
  `ingest` 与 `ingest_many` 都走它。
- 指纹算法只有一份实现，调用点都在读侧（`graph_search`、`service`、探针），
  都是"现算一个 key 去查"，不是"算完写进库"。
- 实测两条真库（现库 + 迁移前那份 SQLite，读数一律现算，不抄）：`content_hash <>
  sha256(text)` 的行、同 `text` 的两行、同 `(source_id, start, "end", level)` 的重复块、
  孤儿块——**四档全是 0**。

**所以它是预防，不是修复**：那句"必须同步"守的是一个从未发生过的风险，而且守的手段
（不让复用路径写正文）本来就在代码里。它不是错的，只是**没有对应的那个"两处"**。

处置：**不给它做闸**，把注释改准（见下），然后在它的邻居里找真有两个实体的那件事。

### 二、邻居里那件事才是 c 档

`app/ingestion/service.py:433` 的 `write_content_hash` 与
`app/knowledge/library.py:160` 的 `content_hash`，各自写着
`hashlib.sha256(text.encode("utf-8")).hexdigest()`。前者的 docstring 明说这是**复制**：

> 算法与 `knowledge.library.content_hash` 完全同口径（sha256 十六进制全长）。
> 这里独立算一次而不是 import 那一层：`ingestion` 是解析层，不该反向依赖检索层。

两个函数喂同一份输入必须得到同一个值——这是 D 档最硬的形态（两条路径喂同一输入、
断言输出相等），和 `label_length` 那个 `is` 断言同级。而它此前**没有任何判据**：
现有用例断言的是 `== hashlib.sha256(...)` 字面量，两个实现**同时**漂时照样绿。

为什么分叉是静默的：

- **入库不会错**。`_ingest_one` 对收到的正文重算一次，只在不一致时记一条 warning
  （"正文指纹与解析时不一致"）。于是"每份材料都 warning"与"真的有一份对不上"在日志
  里是同一个形状——真信号被噪音埋掉，这是它唯一的表现形式。
- `Source.content_hash` 是契约字段，读它的人默认它与库里的唯一键同值。
- **漂移方向现成**：`app/knowledge/vector_cache.py` 的 `text_hash` 就是同一个 sha256
  **取前 32 位**（缓存键，碰撞只影响命中率）。"顺手统一成 32 位"是一次看起来无害、
  改完所有用例仍绿的改动。

### 三、判据三条（`scripts/check_source_hash_sync.py --gate`）

1. **动态对拍**：一批正文（从空串到两万字，含中文 / ASCII / emoji 与全角空格 / NUL /
   尾部空行 / BOM 开头 / 重复句 / 纯空白）同时喂两条实现，
   指纹逐字相等；空白那批还要对上"指纹是 `None`"（`sha256("")` 会让所有空材料在库里
   挤成一条），`text=None` 的 `Source` 也不许有指纹。
2. **判空口径同源**（静态）：`write_content_hash` 与 `_ingest_one` 的判空都必须走
   `strip()`，且 `strip()` 必须坐在"有正文才盖指纹"那个三元判断上。一处用 `if text`、
   另一处用 `not text.strip()` 时，纯空白正文带着指纹进库、然后被库拒收。
3. **写 `content_hash` 的位置只有一个**（静态）：`app/**` 里给 `*.content_hash`
   赋值的位置只允许 `write_content_hash`。多一处就是"两条路径各算一份写同一字段"。
   即使新写点的公式恰好一样也红——同源不能靠巧合维持。

失败信息里印**长度**：`解析层 d661c3d9…6eeb（64 位） / 检索层 d661c3d9…5df4（32 位）`。
只印前 8 位时 `[:32]` 那种漂移会打印出两个相同的前缀，让"不相等"看起来像胡说。

### 四、变异验（真改代码 → 跑 → 看红 → 改回）

| 变异 | 闸的反应 |
|---|---|
| `library.content_hash` 改成 `[:32]` | **红**，8 条（每份非空白正文一条，长度 64 vs 32） |
| `write_content_hash` 的判空改成 `if text` | **红**，5 条（3 条空白正文各一条 + 判据②两条） |
| 给 `library.py` 加一处 `source.content_hash = …` | **红**，1 条（判据③点名 `library.py::_backfill_hash`） |

三次都 `git checkout` 式改回，`git status` 与变异前一致（只多本轮新文件）。

### 五、rejects 用例（`tests/test_rejects_source_hash_sync.py`，8 条）

5 条反例：检索层取前 32 位（monkeypatch 复刻事故）/ 解析层给纯空白正文也盖指纹
（monkeypatch）/ 判空写成 `if text`（临时树）/ 第二处写点（临时树）/ 判空函数不存在
（临时树，"判不了也算红"）。3 条正例：造出来的树全绿、带一个"sha256 取前 32 位当缓存键"
的模块仍然绿（③ 判的是赋值，不是"出现过 sha256"）、真仓库全绿。

`check_gate_rejects.py --gate` 把这五条全认到，这道闸成为第 10 道。

### 六、它不判什么

- ① 判到"两份实现此刻同源"，判不到"以后又被抄了第三份"——只有③能挡，而③只看赋值。
- 判不到"算了一个值但没赋给 `content_hash`"的死代码；那种死代码不影响数据，
  ①会在它被接上的那一刻红。
- 不检查 `library_chunks` 与 `_chunk_tree` 的一致性（那由 `service` 的现切保证，
  切块表只是台账，见 `library.py` 的模块 docstring）。

### 七、一处自评：那句注释可不可信，"值最高"这个排序可不可信

**那句注释可信，它的"值"不可信。** 注释原文说的是实话（两列分开改确实会让表内
自相矛盾），但它被排序时用的是**批注里那句"去重静默失效"**——那六个字是扫描者写的，
注释原文里没有；而实测两条真库（合计几百份材料）里，这个风险一次都没发生过。

**更硬的一问：那 12 条里有几条的"值"也来自措辞？判：只有这一条。**

理由是那张表自己的"两处是什么"列：其余 12 条 a 填的都是**两个独立实体**（两个纯函数、
两个常量、两条路由、两个 dict 的键集、文档里的数与代码里的常量），它们的"值"来自
**两处之间真实存在的距离**——不同文件、不同函数、不同维护时间。只有 `library.py:34`
填的是"同一行的两列"，距离为 0。

所以：

- "从 13 条 a 里挑值最高的一条"这个**策略不算错**，但排序的**依据**错了：用的是
  批注的严重性（"去重""静默""失效"三个词都够吓人），而不是"两处有多远 × 分叉是否静默"。
- 可用的排序判据应当是**距离 × 静默**：同文件相邻行 < 同文件不同函数 < 跨模块 <
  跨树/跨语言；同距离下，错了静默的排在会报错的之前。
- 按这条判据，本轮真正的落点在最远的那一类：**跨模块**（解析层 ↔ 检索层），而且是
  纯复制、注释里明写"这里独立算一次"。它不是那 12 条里的任何一条——它是顺着第 12 条
  的邻居找到的。**"做值最高的那条"最后做成了"做排序判据指出的那条"**，这个替换本身
  就是本轮最该被记住的一点。

