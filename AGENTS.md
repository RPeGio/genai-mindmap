# AGENTS.md

## 项目与部署

上传材料 → 检索 → 生成/生长导图 → 画布编辑与保存。部署目标是 **2C2G 单机 + 本机 PostgreSQL 16**（连接串 `MINDMAP_PG_DSN`，测试用 `MINDMAP_TEST_DSN`；`MINDMAP_DB_PATH` 已废除）。任何改动先问"这台机器扛得住吗"：不要引入常驻内存索引、多进程内存假设、重依赖或启动期大计算。**"单文件库"那套旧直觉要换掉**：库现在是独立进程（空闲 45 MB / 池预热 67 MB / 8 线程写压测 168 MB），多 worker 不再是写者冲突问题、而是多一份池与多一份 Python 运行时；备份恢复是 `pg_dump -Fc` / `pg_restore`，不是拷文件。方案与实测见 `docs/PG-MIGRATION-PLAN.md`。

## 技术栈

- 后端：FastAPI + Pydantic v2（`extra="forbid"` 是默认风格；CI 用 Python 3.12）
- 存储：PostgreSQL 16 + psycopg 3 连接池，经 `backend/app/db/` 兼容层访问（`?` 占位符与每语句 SAVEPOINT 在那里转；写 SQL 时仍按原有写法）
- 检索：BM25/向量混合、RRF 融合，可选 rerank 与 Neo4j 图（向量存 `bytea`，没有 pgvector 索引）
- 前端：Vue 3 + Pinia + @vue-flow/core + Tailwind，Vite + vitest
- 契约：`backend/openapi.json` 是前后端唯一形状来源，`schema.d.ts` 由它生成

## Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/agent/` | tool-calling 循环：工具定义、op 执行器、provider、SSE |
| `backend/app/knowledge/` | 切块、检索、rerank、库、图 |
| `backend/app/generation/` | 提示词与模型出口、预算 |
| `backend/app/ingestion/` | 多格式解析（PDF / DOCX / PPTX / 图片 / 音频） |
| `backend/app/optimization/` | 诊断、建议、引用校验 |
| `backend/app/contracts/` | Pydantic 契约 |
| `frontend/src/` | 画布、Pinia store、API 客户端 |
| `docs/` | 决策与实测记录（`RAG-DECISIONS.md`、`RETRIEVAL-EVAL.md`） |

逐文件的改动步骤看 `.agents/skills/`，本文件不展开。

## Commands

```bash
# 后端（在 backend/ 下）
python -m pytest -o addopts="" -q       # -o addopts="" 必须带：pytest.ini 的 -q 会把统计数字吞掉
python -m ruff check app tests          # 仓库无 ruff 配置，走默认规则，只当冒烟
python scripts/export_openapi.py        # 改契约后重导 openapi.json 快照

# 前端（在 frontend/ 下）
npm test                                # vitest run
npm run type-check                      # vue-tsc --noEmit
npm run gen:api                         # 由 backend/openapi.json 重生成 schema.d.ts

# 启动
cd backend && python -m uvicorn app.main:app --reload --port 8000
cd frontend && npm run dev
```

**跑后端测试前先起一个 PG**。测试不再落临时文件，而是连一个真实库并每用例清表（`conftest.py` 的 `fresh_db`）：没设 `MINDMAP_TEST_DSN` 时会回落到 `postgresql://postgres@127.0.0.1:55433/mindmap_test`——那个端口是开发机上惯用的，CI 里由 `postgres:16` service 顶上。库连不上时不是 skip、是每个用例报连接错误：**"测试红了"里有一半是"库没起"**，先 `pg_isready` 再怀疑代码。表由 `init_schema()` 建，`repository.connect()` 已经不再建表。

## 约定（每条都对应一次真实 bug，别删"为什么"）

- **改一个能力的入口，要检查所有会走到它的路径。** 生成侧现在有**两条**实现、一条注册：`mindmap_generate`（`create` 唯一注册的生成路：骨架一次 → 每支检索一次 → 内容一次写完）与 `mindmap_generate_deep`（分片，代码与规格都在，但**不注册到 `create`**，服务的是"一次响应写不下 200+ 节点"的大图，见 `_generate_deep_spec`）。两条共用材料准备（`_intake`：短材料退化 + 外部检索）、骨架（`_skeleton_outline` / `_plan_ask`）与按支检索（`_retrieve_branches`）——**改这几处等于同时改两条路**，只改一条会得到一个"看起来都能跑、实际行为分叉"的入口。上任那个横切开关（`MINDMAP_SOURCE_MODE`）已删除（`docs/ONE-PATH.md`），别再按"两种形态"的旧心智改提示词——历史上四次"只改了两三条路径"，单点测试全绿而链路是断的。这次回到一次生成的理由与实测（含 detail 变短这个已知代价）见 `docs/ONE-CALL.md`。
- **父块坐标只认区间全等去重。** `_near_duplicate` / `_pick_ordered` 是为"同一份证据被切成两块"设计的，只能用于**块坐标**；父块之间的重叠来自切块器的句首吸附，套重叠率判据会把两个不同父块判成重复、静默吞掉一条（父块坐标用 `_dedupe_exact`）。
- **保底席位的口径必须跨过 rerank。** `_reserve_seats` 按交付口径（`top_k`）算，不是候选池口径（`depth`）。`_rerank_top(reserve=...)` 就是这件事的兑现点，漏了它扩池等于把交付口径偷换成池口径。
- **改一个开关后，关掉时必须与上一个提交逐字节一致。** 用旧模块对比（`git show <commit>:path` 载入旧模块跑同一批输入），不是"测试还绿"——测试可能只覆盖一半：`test_short_parents_are_not_deduped` 早年只测 `library=False`，库分支的 bug 因此活了很久。
- **用 `git show` 读历史的测试，CI 必须配 `fetch-depth`，且不能拿 `pytest.skip` 兜"读不到"。** `test_edges` / `test_agent_diagram_type` / `test_external_directions` 都靠 `git show <commit>:path` 载旧模块做逐字节比对，最远的基线距 HEAD 一百多个提交；`actions/checkout` 默认只拉 1 个提交，那些测试在 CI 上从被引入那天起一直红（或被 `skip` 静默跳过），而本地是完整克隆、永远绿。`fetch-depth: 0` 之后才转绿。`skip` 把"环境配错了"伪装成"这条测试不适用"，比红更糟——红会有人去查，跳过不会。
- **判据要取在 CI 会看到的那棵树上。** 本地有 `backend/data/`、`backend/.env`、`node_modules`、运行中的服务；干净 checkout 上这些都不存在。凡是"跑一遍看红不红"的判断，先问一句：它读的东西在 `git ls-files` 里吗——不在，本地绿不是结论。这条已经咬过人两次，形态不同、成因一样：`git show` 读历史却缺 `fetch-depth`（`test_edges` 从被引入那天起在 CI 上红，本地完整克隆永远绿），以及 `_two_arch_*.py` 六个脚本在模块顶层读 `backend/data/`（`check_script_hygiene.py --gate` **连红五次**，`7ac8400 / f8bbc0a / b540fd8 / 00a623b / 157f0b5`）。闸门侧的对策是**闸门自己物化干净树**（那道闸的 `load` 档：`git ls-files` 复制到临时目录再加载），不是写一条"记得先建干净 worktree"——"记得"在这个仓库已经证明不管用，`--gate` 取不到干净树时宁可红。
- **"干净 checkout"是二维的：树对齐了还要机器对齐。** 上一条修完之后 CI 又红了一次，那四类与 `git` 无关：硬编码 `D:\genai-mindmap\...` 绝对路径、本机 `pip install` 过但 `requirements.txt` 没声明的包（`playwright` / `soundfile` / `sherpa_onnx`）、Windows 专属模块（`winreg`）、以及模块加载时就写仓库文件的脚本。所以写探针脚本的四条硬规矩：**读文件放 `main()` 里不放顶层**；**路径以 `__file__` 为锚，不写本机绝对路径**；**可选依赖 / 平台专属模块包 `try: ... except ImportError:`**，缺的时候由 `main()` 说清缺什么、装什么、`raise SystemExit(2)`，不要打印"跳过"然后 exit 0（那与"算过了、没有异常"在终端上没有区别）；**顶层不放副作用**（`--gate` 会把 `_*.py` 加载一遍）。可选依赖还要在脚本头部写 `# requires-optional: X`，并登记进 `docs/OPTIONAL-DEPS.md`——`try` 只让加载不崩，它不回答"这个脚本缺什么才能跑"。这些都是机器判据：`check_script_hygiene.py --gate` 的 `load` / `deps` 两档。
- **判据不许依赖本机 locale。** 上一条讲"树"（`git ls-files` 物化），这条讲机器上的**语言环境**，而它的失效方向更阴：数据库错误的消息文本由 PG 按 `lc_messages` 渲染——本机是 `Chinese (Simplified)_China.936`（「重复键值违反唯一约束」），CI 的 `postgres:16` 是英文（`duplicate key value violates unique constraint`）。于是 `"unique" in str(exc).lower()` 判"唯一键撞了"会得出**本机红、CI 绿**：方向与"本地绿 CI 红"相反，那个红在报表上长得像环境问题，于是被忽略——而它是真缺陷（`app/auth/store.py::create_user`，`ff334d8e` 报的）。判据取**协议层常量**：`exc.sqlstate == "23505"`（`app/db/errors.py::is_unique_violation`）。同族的三处一起记住：排序与大小写（`COLLATE` 取决于 `initdb` 的 locale，唯一与 locale 无关的是 `lower()` 上的唯一索引）、时间格式（服务器时区与 `DateStyle`）、文本与数字的比较口径。守卫是 `tests/test_db_error_judgement.py`：造一条中文消息 + `sqlstate=23505` 的异常，于是英文 CI 上也能跑出本机那个红；同一个文件里还有一条静态闸，`app/` 里再出现"用消息文本判数据库错误"就红。
- **只有改到 case 标注过的章节，才要同步 `backend/scripts/eval_cases_manual.py` 的 `MANUAL_SOURCE_HASHES`。** `docs/AGENT_PLAN.md`、`docs/RAG-DECISIONS.md`、`docs/PLAN.md`、`docs/ARCHITECTURE.md` 四份是评估语料，但指纹只覆盖 `sections` / `targets` 标注到的那几章（`evaluate_retrieval.annotated_hashes`）：改到标注章节 → 28 条手工标注失效，装载当场报错不静默跳过；改别的小节、往末尾追加变更记录 → 指纹不变，不该报错，也不该顺手把指纹改成新的。
- **引用校验只保证"逐字出自那个来源"，不保证"那个来源支持这个论断"。** 写提示词或诊断文案时不要暗示它有语义校验。
- **降级要留下"降过级"的痕迹。** 无 key 退纯 BM25、检索空就留空、向量批失败——每一项单看都对，合起来就是"坏了和本来就没有长得一样"。
- **"确认前提"这一步要算进任务，不能当成一句"等条件"的旁注。** 2026-11-30 同一形状撞了两次：多模态那一项**功能全做完了**，而"模型会不会真配图"零观测，文档写的原因"本机没有可用 LLM key"——而 `MINDMAP_LLM_API_KEY` 就躺在 `run-backend.bat` 里，端点实测真能看图；同一周 `DASHSCOPE_API_KEY` 被写成"后端进程环境里没有这个变量"，而它自己引用的 `env-dump.txt` 里就写着它。两次都不是"缺条件"，是"**没人去让系统回答有没有这个条件**"。所以：写"未测 / 等 X 再测"之前，先做一次确认前提（`grep API_KEY run-backend.bat`、`scripts/probe_asr_credential.py` 这种"问请求、不问环境"的核查），并把这一步算进任务的工时。
- **"未测"与"缺失"是两件事，报告只能写后者。** "未测"把后果交给读者（你自己判断能不能接受）；"缺失"把后果写在报告本身（这份报告不完整，不能用）。所以"配图 0 条"这种格子必须能与"没跑过"分开——分开不了的 0 一律报缺失。两道机器判据钉着这两条：`check_doc_claims.py --gate` 的 E 族（文档说缺某个变量而它在 env 来源里有值 → 红）、`measure_acceptance.py multimodal`（没有真跑台账时"配图 0 条"报 MISSING 并以 2 退出，跑了但一次没配才是 0 并以 1 退出）。设计见 `docs/DOC-CLAIMS.md` §十二 与 `docs/MULTIMODAL-MIX.md` §八。

## Commit Message

Conventional Commits。标题保留英文类型前缀，冒号后的描述用中文，例如 `fix: 修正父块去重的坐标系`。正文注明实际使用的 AI 工具与模型；多个就分别列，不确定版本如实写"未确认版本"，不要猜。

**为什么这一条留着**（2026-11-29 判过一次，结论是保留，不改措辞）：它与"正文有完整推理"不重复。推理段说**为什么这么改**，这一段说**谁产出的**——而 `docs/DIAGNOSTIC-TWO-SIDES.md` §七 C 档那些"只能人"的判定，可靠性正取决于"是谁在什么模型上读的"。删掉这一维，那些行就只剩"某个人说过"。

**它的真实档位是"靠人"，不是"靠闸"**：`scripts/` 里没有读 `git log` 的检查。2026-11-29 实测，最近 8 笔里有 3 笔漏写（`4cfcf85`、`1935fd5`、`1ba35a1`），漏写不报错、也没人发现，是事后人读出来的。按本仓库自己的规矩（没有机器判据的要求最后都会腐烂），review 的人读提交消息时看这两行——那就是它现在唯一的闭环。要给它一条闸，判据得是"某个范围之后的每笔提交都含这两行"且范围写死（历史遗留不能连坐），那是另一件事。

```text
fix: 修正父块去重的坐标系

父块重叠来自句首吸附，不能套重叠率判据。

AI 工具：Claude Code
AI 模型：claude-sonnet-4-5
```

## Agent constraints

- **不要 `grep` / `cat` 整个大文件找东西。** `backend/app/agent/tools.py`（6700+ 行）、`backend/app/knowledge/service.py`（2762 行）、`frontend/src/stores/mindmap.ts`（3000+ 行）。先按符号定位（`grep -n` 找 `def` / `export` 行），再按行号精读。
- **不要用 `python -c` / 内联脚本批量改文件。** 要改就逐处编辑，一次一处。
- **不要跑 `npm run build` 验证前端改动**（它 = `vue-tsc --noEmit && vite build`，慢，且 build 期报错会盖掉类型错误）。用 `npm run type-check` + `npm test`；build 交给 CI。

---

## 并行会话：提交要在**一次 git 调用**里完成

多个 agent 共用同一个 worktree 时，**暂存区是共享的**。`git add` 之后、`git commit`
之前，别的会话一次**无路径**的 `git commit` 会把你的暂存区一起提交 —— 于是你的产物
被记到了别人的提交上。2026-11-29 发生过三次（`d58fad9` / `3a1ce66` 等）。

**正解不是 `add && commit`（PowerShell 5.1 还不认 `&&`），而是让 git 自己原子完成：**

```
git commit -F 消息文件 -- 具体文件1 具体文件2
```

`git commit` 带 `-- <paths>` 时只提交这些路径的改动，**不碰暂存区里别人的东西**。
一次调用、原子、且不依赖 shell 的运算符。

而 `git add -A` / `git add .` 本来就不能用（会吞掉所有人未提交的工作）：
提交必须**点名文件**。

### ★ 但"点名文件"还不够：它带走那个文件里**所有**工作区改动

`-- <paths>` 限定的是**文件**，不是**hunk**。如果两个人各改了同一个文件的不同处，
你 `git commit -- that_file` 会把**他还没提交的那几处**一起提交。

2026-11-30 撞过一次：`506d21b` 提交 `backend/tests/conftest.py` 时，
把另一个会话在该文件里未提交的 `session_cookie_header` 一并带走了
（内容没错，但归属错了，而它自己那条提交因此少了一个文件）。

**2026-12-01 又撞一次，而这次贵在"按提交找不到"**：`c294a48`（一个图谱线的提交）把另一个
会话在 `docs/SCOPE.md` 里还没提交的 §3.1.9「判红 → 补法 → 收口」一并带走了，而那是
`4719f64`（冲突记录按受众投递）的配套章节。内容没错、已在该提交与远端，所以没有重写历史；
`4719f64` 的提交消息里单列了一段"归属说明"——**而那只在 `git log` 里**。于是按 `4719f64`
的 `--stat` 去 review 这一节的人什么也找不到。`506d21b` 带走的是**一行代码**（内容对、
归属错）；这次带走的是**一整节论证**（内容对、而它的入口是个假的门）。修法不是再写一句
"请注意"，而是把归属做成可复算：见 `docs/SCOPE.md` §3.1.9 开头那个块里的三条 `git log -S`。

（行数口径先说清，免得下一个人对不上账：`4719f64` 的消息里记作 **89 行**；
`git diff --numstat c294a48^ c294a48 -- docs/SCOPE.md` 是 **+79 −10**；其中属于 §3.1.9 的
约 70 行，另外约 10 行是同一提交里图谱那节的改写。三个数都对，分母不同——报数时要连分母说。）

**三个可选做法**（按场景选）：

1. **文件不重叠**时，`git commit -F 消息 -- 文件…` 就够（最常见）。
2. **同一个文件被两人改**时，判据不是"看一眼 diff 确认只有我的"——`git diff` **不告诉你是谁
   改的**（它只有 base 与工作区两个状态，没有"谁在何时写了这一行"）。把它拆成两段：
   **一段机器判，一段写成可对账的声明。**
   ```
   git diff --stat -- <文件>                        # 改动面：几增几删
   git diff -U0 -- <文件> | Select-String '^@@'      # 一共几个 hunk
   git diff --exit-code -- <文件>                    # 0 = 工作区与 index 一致
   ```
   前两个数**不靠你把关，靠下一次 review 对账**：把 hunk 数写进提交消息（"本次改
   `<文件>` 2 个 hunk：新增归属注"），于是 `git show --stat` 与它一比，对不上就是混了别人的。
   **归属这一半判不了**，不要为它造一条永远绿的闸——那正是本仓库最贵的教训之一
   （`docs/SCRIPT-HYGIENE.md` 与 `check_gate_rejects.py` 全部围绕这一点）。
3. **必须只交自己的 hunk** 时，用 `git hash-object -w` + `git update-index` 构造
   "HEAD + 我的改动"的 blob 再提交（`7a3c4ab` 就是这么做的）—— 重但精确。
   **这一条是"不让它发生"，比第 2 条的事后对账硬**：第 2 条只能发现，这一条当场只交自己的。

---

## 写文件：绝不用 shell 重定向

PowerShell 5.1 的 `>` 与 `>>` 写文件是 **UTF-16 LE 带 BOM**（`ff fe`），
git 因此判为二进制：`git diff` 显示 `Bin`，人读不出内容，**而 commit 看起来完全正常**。
2026-11-29 就是这样把一份文档"写没了"，双方都以为对方覆盖了它。

`Out-File -Encoding utf8` 好一点，但它带 **UTF-8 BOM**（`ef bb bf`），
会在 `git log` / `git diff` 里显示成文件开头一个不可见字符。

**只用这三种**：

```
· 编辑工具（edit / write）
· [System.IO.File]::WriteAllText(path, text, (New-Object System.Text.UTF8Encoding($false)))
· python -c "open(p,'w',encoding='utf-8').write(t)"
```

---

## 测试库名不以 `_test` 结尾会清数据

`tests/conftest.py::fresh_db` 每个用例都 `DELETE FROM` 全部表。
"库名必须以 `_test` 结尾"这条保护**此前只是一句注释**，
于是 2026-11-30 真发生过一次：`MINDMAP_TEST_DSN` 指到 `mindmaps`，
**574 条 `edit_events` 与 29 张图被清空**（`pg_stat_user_tables` 里
`n_tup_ins == n_tup_del`、`n_live_tup = 0`）。数据从 `backend/data/mindmaps.db`
恢复了 27 张，2 张永久丢失。

现在是 `conftest._refuse_non_test_database()`：不以 `_test` 结尾就
`pytest.exit(returncode=2)`，消息里写明"已经发生过一次"。

**另一层治不了**：多个会话共用同一个 `mindmap_test` 库并行跑时，彼此的
`DELETE FROM` 会互相清表 —— 症状是"PUT 返回 200 而库里没有那一行"、
"单独跑绿、混着跑红"。共用测试库本身要约定，不是代码能防的。

---

## 转告别人的读数之前，先自己核一遍

**尤其当那个读数听起来"很严重"的时候。**

2026-11-30 两条误报，都是"别人报的、我没核就转出去"：

| 转出去的 | 实际 |
|---|---|
| "`live-typing.spec.ts` 是 GBK 乱码" | 文件是合法 UTF-8；是 **GBK 控制台** `Get-Content` 读 UTF-8 的显示问题（`open(p,'rb')` 解一次就清楚） |
| "图谱嵌入不划算" | 那是 **14 条** crossdoc 问法上的打平，一条问法 = 14.3pp，差半条 —— 只能说"这十几条上没量出差别"，不能说"这条路不划算" |

**核的方式**：找到那个读数的最小可复算证据 —— 一个字节、一条命令、一个数。

**同一个动作也适用于提交号**：写下一个号之前先 `git cat-file -t <号>`，或者
`git rev-list --all | Select-String '^<号>'`。实测本仓库文档里有**两处**指不到东西的号
（本文「判据不许依赖本机 locale」那条里的 `ff334d8e`、`docs/RESEARCH-AGENT-MEMORY.md`
第 3 行的 `09b57f7`）——两条前缀在 1060 个提交里都是空的，成因多半是合并/改写历史时号变了
而引用的人没回头核。代价小、后果不小：按号去找的人会以为那段记录不存在，而"记录对不上"
与"内容错"最难分辨的地方就在这里——**内容全对，只是路标指向空气**。

## 接受一个算式之前，先检查它的假设

2026-11-30 我接受了 `1.96·√(2p(1−p)/n)`，据此说"要判 10pp 需要 162 条评测样本"，
并把它写进文档当成瓶颈。**而那个算式需要三个假设同时成立**：
二值通过率 + 不配对 + p=0.7。放松三个之后（连续指标 + 树级配对 + 实测 sd），
**同一批 20 棵树能判 3.1pp** —— 那个瓶颈是我自己用假设造出来的。

**判据**：一个数字进文档之前，问一句"它依赖哪些前提，那些前提在这里成立吗"。

---

## 密钥不能写成代码里的默认值（**已经发生两次**）

同一个形状，两次：

```python
# 2026-11-28 一次，2026-12-04 一次
os.environ.setdefault("MINDMAP_LLM_API_KEY", "sk-...")   # ← 真钥写在默认值里
```

**两次都是【已经 push 到 public 仓库】之后才被 CI 发现。**

`backend/scripts/no_secrets_baseline.json` 只查**当前文件**，查不到"刚提交进去的历史"；
而 CI 在 push **之后**才跑 —— 发现时密钥已经在 GitHub 上，可能在 fork、缓存与爬虫里。

**所以这道闸必须在提交之前**：

- 新增/修改 `backend/scripts/*.py` 时，**不要**给 `API_KEY` / `PASSWORD` / `TOKEN` 写默认值
- 需要凭证就 `os.environ["X"]`（缺了**直接报错退出**），或从 `.gitignore` 覆盖的文件读
- 提交前对改动文件自查一遍：`git diff --cached | Select-String "sk-|LTAI|PASSWORD="`

**而泄漏之后**：

1. **吊销是唯一止损** —— 改历史改不掉 fork、搜索引擎缓存与已下载的 clone
2. 改历史（`git filter-repo --replace-text`）只在 revoke **之后**才有意义，而它会改所有 commit id、
   让协作者的 fork 分叉 —— 所以"仓库是 public + 已 push"时，先 revoke，再从容决定要不要改
3. `no_secrets_baseline.json` 里那条记 `pending-rotation`，换完钥再改 `revoked`；
   **未处置不能写已处置**

**判据**：写 `os.environ.setdefault("<X>_API_KEY", ...)` 之前，问一句
"这个值如果印在公开网页上，我要不要立刻去吊销它"。答"要"就是不能写。
