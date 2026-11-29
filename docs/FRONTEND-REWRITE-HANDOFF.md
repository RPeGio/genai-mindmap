# 前端全面重写的交接材料（2026-11-29）

> **这份文档是给"从零开始重写前端样式与 UI 布局"的会话用的。**
> 它不提出方案、不给设计——只把"动手前必须知道的事实"摊开：哪些能动、哪些一动就红、
> 现在这套东西是怎么长成这样的、以及上一轮真机核对出来的 25 条界面缺陷。
>
> **文档里的数字都是 2026-11-29 的快照，会漂。** 凡是要当判据用的数，现跑一遍（本仓
> `docs/BACKLOG.md` 第 12 条：会漂的数一律不写进文档当承诺）。每条都附了怎么现跑。

---

## 0 一句话目标

用户原话（2026-11-29）：

> "前端样式 + UI 布局全部大改，**跟现在看起来完全不像同一个应用的那种程度**。"

所以这不是"换个配色"，是重做信息架构与视觉语言。但 `frontend/src` 底下有一层**不可动的
数据契约与选择器契约**（第 3 节），重写要绕开它们，而不是推平它们。

两个已经拍板的方向（2026-11-29，未实施）：

| 项 | 结论 |
|---|---|
| 「保存」放哪 | **顶栏常驻按钮**（现在是埋在 `☰` 抽屉里，见 4.2） |
| 浮层互斥口径 | **分两层**：左/右抽屉可同开；模态类（设置、知识库）独占 |

---

## 1 动手前先确认仓库状态

```bash
cd F:\RPeGio\Python_Project\genai-mindmap
git branch --show-current      # 期望 dev
git status --short             # 期望空
git log --oneline -1
```

本文件写下时的状态：

- 分支 `dev`，HEAD `a86f8c7 merge: 拉上游 41 个提交（多模态图片、账本记人、卫生闸）`
- `origin/main` = `58bce5e`（= 线上 `v0.8.1` 那条线）；`dev` 领先 main 一大截，**尚未发布**
- 工作区干净（0 个未提交文件）

**先跑一遍基线，把"改造前的绿"钉住**，否则后面分不清是重写改坏的还是本来就红：

```bash
# 后端要先起 PG，否则每个用例都报连接错误（"测试红了"里一半是库没起）
wsl -d Ubuntu -e bash -lc "~/pgenv/bin/pg_ctl -D ~/pgdata -l ~/pg.log -o '-p 55433 -k /tmp' start"

cd backend  && ./.venv/Scripts/python.exe -m pytest -o addopts="" -q     # 约 5 分钟
cd frontend && npm run type-check && npm test                            # 约 15 秒
```

本文件写下时的基线（**会漂，现跑**）：

| 项 | 数 | 现跑 |
|---|---|---|
| 后端用例 | 3775 passed / 43 skipped / 31 subtests（326.77s） | 上面那条 pytest |
| 前端用例 | 1487 passed / 93 文件（13.73s） | `npm test` |
| 前端 spec 文件 | 93 | `(Get-ChildItem frontend/tests -Filter *.spec.ts).Count` |
| 前端 `it()` | 1396 | `Select-String -Path frontend/tests/*.spec.ts -Pattern '^\s*it\('` |

> ⚠️ `npm run build` = `vue-tsc --noEmit && vite build`，**不要用它验证前端改动**
> （AGENTS.md 明写：慢，且 build 期报错会盖掉类型错误）。用 `npm run type-check` + `npm test`。

---

## 2 现在这个界面长什么样

`frontend/src` 一共 **23 个 `.vue` / 11116 行**。前四个文件占了 5800 行，重写的实际工作量
在这四个里：

| 文件 | 行数 | 现在负责什么 |
|---|---:|---|
| `frontend/src/App.vue` | 2336 | 顶栏 + 布局骨架 + **8 个浮层开关** + 选中态 + 引用解析 + 正文编辑草稿 + 键盘快捷键 + 导出提示 |
| `frontend/src/components/ChatDock.vue` | 1559 | 底部对话坞：输入框、材料、生成进度、诊断、消息记录 |
| `frontend/src/canvas/MindMapCanvas.vue` | 1239 | Vue Flow 画布、视口、折叠、工具条挂载 |
| `frontend/src/components/SettingsPanel.vue` | 699 | 模型设置（模态） |
| `frontend/src/canvas/MindNode.vue` | 683 | 单个节点的六种形状、悬停卡、就地编辑 |
| `frontend/src/components/AgentPanel.vue` | 666 | 模型协作 / 本次生成明细（右抽屉内容） |
| `frontend/src/components/StructureCheck.vue` | 514 | 检查与建议（底部面板） |
| 其余 16 个 | 约 3400 | 抽屉、面板、按钮、上传、语音… |

配套 TS：`api/` 7694 行、`stores/` 7847 行、`mindmap/` 4644 行、`canvas/` 3046 行。
**`stores/mindmap.ts` 单文件 5000+ 行**，是生成落地、画布状态、撤销栈的汇合点。

### 2.1 布局骨架（`App.vue` 的 template 从 `:1272` 开始）

```
<div>                                    ← :1274 根容器
  <header class="flex h-12 ...">          ← :1282  只有三件东西：☰ / 图名 input / ⚙ + 一个「+」
  <main class="relative flex ...">        ← :1342  唯一的 flex 横向容器
    <section class="relative min-w-0 flex-1">   ← :1344  画布区
      <div class="absolute left-4 top-4 z-10">  ← :1345  左上工具条（撤销/重做/视图档）
      <MindMapCanvas />
      <NodeToolbar /> / <NodeIntentBox />
    </section>
    <ChatDock />                          ← :1388  底部对话坞（absolute，盖在画布上）
    <HistoryDrawer />                     ← :1399  左抽屉（absolute inset-y-0 left-0, z-40）
    <aside data-test="side-panel">        ← :1438  右抽屉（absolute, w-[360px], z-30）
    <StructureCheck /> <EditLedger />     ← :1491 / :1508
  </main>
  <SettingsPanel v-if="settingsOpen" />   ← :1929  fixed inset-0, z-50（盖住顶栏）
  <aside 知识库>                          ← :1969  fixed, w-[480px], z-40（也盖住顶栏）
  <保存冲突模态 v-if="store.conflict">    ← :2298  fixed inset-0, z-50
</div>
```

### 2.2 改造前的截图（可直接对照）

`docs/acceptance-shots/` 里有 35 张 1440×900 真机截图，**可作为"改之前"的对照基准**：

| 文件 | 拍的是什么 |
|---|---|
| `C0-01-home.png` | 空状态首页（顶栏 + 空画布 + 底部输入框） |
| `C0-02-menu.png` | `☰` 抽屉展开（26 条历史 +「操作」区） |
| `70-01-landed.png` | 生成落地后的完整画布 |
| `70-02-fit-all.png` | 全图视图档 |
| `70-03-drawer.png` / `70-04-drawer-scrolled.png` | 右抽屉（节点详情） |
| `70-05-quote.png` / `70-06-context.png` | 引用高亮与上下文 |
| `90-05-1280.png` / `90-06-1024.png` | 1280×720 与 1024 下的样子（响应式现状） |
| `90-08-check-result.png` / `90-09-ledger.png` | 检查建议、改动账本 |

---

## 3 不可动的东西（动了就红，或动了就坏数据）

### 3.1 数据契约：三种图型，一个 `DiagramContent`

后端 `backend/app/contracts/mindmap.py` 的 `DiagramContent` 是 union：`MindMapContent`（树）/
`FishboneContent`（鱼骨）/ `FlowContent`（流程）。**判别靠形状，不靠 `diagram_type` 字段**
（库里有"自述鱼骨、形状是树"的历史记录）。

前端对应物 `frontend/src/mindmap/shape.ts`：

```ts
export type ShapeKind = 'tree' | 'fishbone' | 'flowchart';
export type NodeShape = 'rect' | 'diamond' | 'pill' | 'parallelogram' | 'cylinder';
export const CANVAS_ROOT_ID = '__canvas_root__';
// nodeShapeOf(role) / isTree / isFishbone / isFlow / rootsOf(content)
```

几何常量（**改这些等于改所有图的判定结果**）：

- `frontend/src/canvas/layout/tidy.ts:51` `export const NODE_SIZE = { width: 180, height: 48 }`，默认 `depthGap: 56`、`siblingGap: 20`
- `frontend/src/canvas/layout/flow.ts` 流程图节点 **220×110**（dagre 分层）
- `frontend/src/canvas/layout/fishbone.ts` 手写 60° 斜插
- `frontend/src/canvas/viewport.ts:43` `ViewMode = 'fit-width' | 'fit-all'`；`:152 planView()`
- `frontend/src/canvas/clarity.ts:333 chooseViewMode()`
- `frontend/src/canvas/view-collapse.ts:212 viewTree()`

### 3.2 `data-test` 选择器：**220 个，这是唯一稳定的 UI 契约**

```
frontend/src 里共 228 处 data-test="..."，去重 220 个
```

分布（重写时按这个顺序迁）：`StructureCheck.vue` 36、`SettingsPanel.vue` 33、
`ChatDock.vue` 29、`EditLedger.vue` 17、`App.vue` 16、`HistoryDrawer.vue` 14、
`PrefsPanel.vue` 13、`MindMapCanvas.vue` 12、`SourceContextDrawer.vue` 11、
`AgentPanel.vue` 9、`MessageFab.vue` 8、`AuthPanel.vue` 8、`NodeToolbar.vue` 6、
`MindNode.vue` 5、`ImportMindmap.vue` 5、`NodeIntentBox.vue` 4、
`VoicePress.vue` 1、`SourceInputs.vue` 1。

**29 处 `mount(App)`** 的 spec 全靠这套选择器活着。重写可以改 DOM 结构、改类名、改布局，
但**必须保住 `data-test`**（或者一次性批量改 spec——那是 93 个文件里的一部分，成本要算）。

现跑：`Select-String -Path frontend/src/**/*.vue -Pattern 'data-test="([^"]+)"'`

### 3.3 后端测试会读前端文件（改这些会红在 **backend** 档）

这是最容易踩的一条：你以为在改前端，红的是后端。

| 后端测试 | 读哪个前端文件 | 钉住什么 |
|---|---|---|
| `backend/tests/test_node_visuals.py:156-173` | `frontend/src/styles.css` | 每个 `NODE_COLORS` 键都要有 `--mind-color-<key>:` 变量与 `[data-node-color="<key>"]` 映射规则；**调色板固定 8 个色** |
| `backend/tests/test_diagram_options.py:40-42` | `frontend/src/api/diagram-labels.json`、`schema.d.ts`、`stores/options.ts` | 图型下拉的标签与选项 |
| `backend/tests/test_thinking_options.py:31-32` | `frontend/src/api/thinking-options.json`、`stores/options.ts` | 思考档位下拉 |
| `backend/tests/test_shared_constants.py:96-97` | `frontend/src/mindmap/edits.ts`、`mindmap/shape.ts` | 前后端共用常量的字面值 |

**含义**：`styles.css` 里那 8 个语义色变量和 `[data-node-color]` 选择器是**跨层契约**，
不能因为"新设计不用这套配色"就删。要换，得前后端一起换（`backend/app/contracts/mindmap.py`
的 `NODE_COLORS` 是数据里存的值，库里几千行都是这 8 个键）。

### 3.4 会红的测试：现在是**类名断言**

重写样式时这 4 个文件必红，要成批改：

| 文件:行 | 断言了什么 |
|---|---|
| `frontend/tests/canvas-preview.spec.ts:435-468` | `border-slate-300` / `text-slate-700` / `border-dashed` / `bg-slate-900` / `border-slate-900` / `shadow-md` / `border-amber-500` / `ring-amber-300` |
| `frontend/tests/chat-dock.spec.ts:819,836` | `text-amber-700` |
| `frontend/tests/node-shape.spec.ts:408-477` | `h-12` / `rounded-md` / `rounded-full` / `bg-slate-900` / `border-2` / `bg-white` / `not.toContain('border')` |
| `frontend/tests/node-visual.spec.ts:97` | `ring-amber-300` |

**建议**：重写时把这四条改成断言 `data-*` 属性或 CSS 变量，而不是工具类名。类名断言在这
个仓库已经证明是"绑死了实现细节的测试"——它连"换个配色"都会红。

### 3.5 布局类测试：19 + 13 + 10 + 14 + 14 条

| spec | `it()` 数 | 钉住什么 |
|---|---:|---|
| `frontend/tests/shell-layout.spec.ts` | 19 | 右栏是覆盖式抽屉（主区只有一个 flex 兄弟拿全宽）/ 抽屉默认关了且是绝对定位 / 顶栏开关 / Esc / 选中节点不自动弹抽屉 / 节点详情·附加关系·本图来源都在抽屉里 |
| `frontend/tests/shell-actions.spec.ts` | 13 | **「只有三件东西：☰、标题、+」**——`:88-96` 按 `data-test` 数顶栏动作，且 `header.findAll('button')).toHaveLength(3)` 硬断言 |
| `frontend/tests/overlay-layout.spec.ts` | 10 | 节点详情卡 / 工具条 / 就地输入框三者**零重叠**的几何 |
| `frontend/tests/layout-dispatch.spec.ts` | 14 | 三图型分派与几何契约 |
| `frontend/tests/layout-clarity.spec.ts` | 14 | 重叠 / 越界 / 层距 / 层宽 / 分支宽度判据；fit-all vs fit-width |

`shell-actions.spec.ts:92` 那条 `toHaveLength(3)` 是**和 4.2 的「保存进顶栏」直接冲突**的：
把保存放进顶栏，这条断言就要从 3 变 4（或改成按名字断言）。

### 3.6 五道前端闸门（CI 里跑，本地也要跑）

```bash
cd frontend
npm run type-check                      # vue-tsc --noEmit
npm test                                # vitest run
npm run test:cost:gate                  # 单条用例成本：cap < 1.5×基线 红，< 2.0× 黄
node scripts/find_unwired.mjs --gate    # 零引用
node scripts/check_route_coverage.mjs --gate   # 路由↔client 断链
node scripts/check_reachability.mjs --gate     # 从 src/main.ts 做 import BFS，五档
npm run build                           # CI 里跑，本地不必
```

**重写最容易撞的两道**：

- `check_reachability --gate`：从 `main.ts` 出发走 import 图，**删掉组件或换入口会让某个
  文件掉出可达集**。基线 `frontend/scripts/reachability_baseline.json` 现有 3 条豁免
  （`api/types.ts`、`api/schema.d.ts`、`api/contract-check.ts`，都是纯类型文件）。
- `test:cost:gate`：基线 `frontend/scripts/test-cost-baseline.json`（1603 行）。新增或改写
  贵用例后要 `npm run test:cost` 重记，否则 1.5× 就红。规矩见 `frontend/tests/README.md`：
  单跑 ≥500ms 必须写显式 `timeout`，且注释里记三项读数（单跑 / 全量空闲 / 全量+后端）。

### 3.7 后端闸门里的文档类（加新文档会碰）

`docs/INDEX.md` 第三小节是**生成物**，`git ls-files '*.md'` 里每一份都要登记：

```bash
cd backend
python scripts/check_doc_map.py --write   # 重生成第三节（保留人填的「档」列）
python scripts/check_doc_map.py --gate    # CI 用
python scripts/check_doc_claims.py --gate # 扫「已删除/仍是桩/默认关」三类禁句 + 会漂的数
python scripts/check_script_hygiene.py --gate
python scripts/check_no_secrets.py --gate
```

**所以重写方案写成 md 放 `docs/` 时，要跑一次 `--write`**，否则 `--gate` 红。

> 本地 ruff 之前一直没装（`AGENTS.md` 写着 `python -m ruff check app tests`，但 venv 里
> 没有 → 这道门禁在本地一直是空的，红只在 CI 出现）。2026-11-29 已
> `pip install "ruff==0.9.10"`，别再让它是空的。

---

## 4 现状的问题清单（这是重写的需求）

### 4.1 布局与信息架构（6 条，来自真机逐条核对）

完整清单在 `docs/USER-GUIDE-DELTA-2026-11-28.md`（198 行，A1–A15 + B1–B10 + C + D），
**这是重写最该先读的一份**。这里抽出跟布局/IA 有关的 6 条：

| # | 问题 | 具体表现 |
|---|---|---|
| A1 | 主题必填但没解释 | 材料就绪、主题为空时「生成导图」是 `disabled`，界面上**没有一句解释为什么** |
| A5 | 生成进度文案与手册完全不同 | 实际是「正在生成 · 正在定框架 · 13 秒」→「正在给 63 个节点写说明…」，没有手册说的"已写完 7/7 章的子树" |
| A7 | 落地那一刻视图是偏的 | 40 个已渲染节点里只有 14 个在视口内，多个节点 `y` 为负；手册说"默认适应宽度"与实测不符。**另有一条常驻横条**「只显示了一部分 · 拖动可平移（还有 31 个节点在视野外）」手册没写 |
| A10 | 保存埋得太深 | `☰` 抽屉里，**前面铺 26 条历史导图**，1440×900 首屏看不到（元素 `y > 852`），必须滚。`Ctrl+S` 两次实测一次成功、一次完全没反应 |
| A11 | 「另存为」界面不存在 | 403 时文案写「可以用「另存为」新建一份」，但**这个按钮全仓只有一个调用点**：保存冲突模态里（`App.vue:2321`）。非冲突场景走不到 |
| A13 | 拖"一级分支"到空白处无反应 | 拖叶子节点会有完整提示，拖一级分支**不写状态行、不给提示** |

### 4.2 浮层与 IA 的具体病灶

**8 个各自独立的开关，全在 `App.vue`**：

```
:524  demoOpen          演示示例
:558  libraryOpen       知识库
:747  aliasesOpen       别名
:1032 sideOpen          右抽屉（节点详情/附加关系/本图来源/明细）
:1040 agentDetailOpen   本次生成明细
:1043 historyOpen       左抽屉（历史 + 操作）
:1052 prefsOpen         偏好
:1064 settingsOpen      模型设置
```

**没有任何互斥逻辑**。Esc 处理分散在 `App.vue:909`（知识库）/ `:918`（设置）/
`:930`（历史）/ `:936`（右抽屉）四处。

**两种定位口径混用**：

| 浮层 | 定位 | z | 会不会盖顶栏 |
|---|---|---:|---|
| 左抽屉 `HistoryDrawer.vue:122` | `absolute inset-y-0 left-0` | 40 | 不会（挂 `<main>` 里） |
| 右抽屉 `App.vue:1438` | `absolute`、`w-[360px]` | 30 | 不会 |
| 底坞 `ChatDock.vue:1090` | `absolute inset-x-0 bottom-0` | 30 | 不会 |
| 设置 `SettingsPanel.vue:330` | `fixed inset-0` | 50 | **会** |
| 知识库 `App.vue:1969` | `fixed`、`w-[480px]` | 40 | **会** |
| 就地输入 `NodeIntentBox.vue:215` | `fixed`、`w-60` | 40 | — |
| 保存冲突 `App.vue:2298` | `fixed inset-0` | 50 | **会** |

**硬编码的耦合**：`ChatDock.vue:1091`
`:class="chat.open ? 'pr-4 min-[900px]:pr-[404px]' : 'pr-4'"`
——底部对话坞为了给右抽屉让位，把 `404px` 写死在模板里。这是"布局没有统一层"的直接证据。

**保存入口**：`HistoryDrawer.vue:207-209`（`title="保存（Ctrl+S）"`、`@click="emit('save')"`），
即 `☰` →「操作」→「保存」。`Ctrl+S` 在 `App.vue:941` → `saveNow()`（`:501`）。

---

## 5 样式系统的现状（重写的起点）

### 5.1 Tailwind v4，没有配置文件

- 唯一入口 `frontend/src/styles.css`（**451 行**），首行 `@import "tailwindcss";`
- **无 `tailwind.config.js`、无 `postcss.config.js`**（v4 走 CSS-first）
- `frontend/vite.config.ts` 全文 13 行，只有 `plugins: [vue(), tailwindcss()]`、
  `server.proxy['/api'] = 'http://127.0.0.1:8000'`、`test.environment='jsdom'`
- **没有用 `@theme` / `@layer` / `@utility`** —— 设计令牌层是空的，全靠字面类名堆
- `styles.css:69` 的注释解释了一个刻意的选择：节点形状那些规则**不放进 `@layer`**
  （Tailwind 的工具类在 `utilities` 层里，层外规则才能压过它们）
- 单页面应用，**无 vue-router**，所以没有"路由级布局"这一层

### 5.2 设计令牌：只有 8 个颜色变量，其余没有

```css
/* frontend/src/styles.css:31 */
:root {
  --mind-color-blue:  #2563eb;   --mind-color-green: #16a34a;
  --mind-color-amber: #d97706;   --mind-color-red:   #dc2626;
  --mind-color-purple:#7c3aed;   --mind-color-teal:  #0d9488;
  --mind-color-pink:  #db2777;   --mind-color-gray:  #475569;
  --mind-color-tint: 10%;        /* 节点底色 = 语义色与画布底色的混合比例 */
  --mind-color-surface: #ffffff;
}
@media (prefers-color-scheme: dark) { :root { /* 同 8 个键换深色版，tint: 22% */ } }
```

**这 8 个键是跨层契约**（见 3.3），但这是**唯一**存在的令牌。间距、字号、圆角、阴影、
层级、动效——一概没有令牌，全是字面量。

消费方极少：全仓只有 `frontend/src/canvas/MindNode.vue:231-244,476`（`data-node-color`
属性 + 三种形状的光晕）与 `frontend/src/components/NodeToolbar.vue:226`
（`:style="{ background: \`var(--mind-color-${key}, #cbd5e1)\` }"`）两处。

### 5.3 暗色模式：只在 CSS 变量层做了，组件层零支持

- `.vue` 文件里 `dark:` 前缀：**0 处**
- `prefers-color-scheme` 出现 4 次，**全在 `styles.css`**（`:22` 注释、`:47` 变量重定义、
  `:239` 与 `:442` 菱形/平行四边形描边跟随）
- 结论：现在是"**亮色界面 + 暗色只染节点形状**"。用户系统切暗色，只有画布上的节点变色，
  顶栏、抽屉、面板全是白的

### 5.4 硬编码密度（这些数字就是重写的理由）

| 项 | 数 | 说明 |
|---|---:|---|
| Tailwind 色类（`slate-\d+` 等） | **1031 处** | 分布：`App.vue` 249、`ChatDock.vue` 115、`SettingsPanel.vue` 95、`StructureCheck.vue` 80、`AgentPanel.vue` 72、`HistoryDrawer.vue` 62、`SourceInputs.vue` 50、`PrefsPanel.vue` 45、`MindNode.vue` 37、`SourceContextDrawer.vue` 34、`MessageFab.vue` 33、`MindMapCanvas.vue` 32 |
| 字号档位 | **7 档混用** | `text-xs` 184 / `text-[11px]` 152 / `text-[10px]` 28 / `text-sm` 27 / `text-[13px]` 1 / `text-[9px]` 1 / `text-base` 1 |
| 内联 `<svg>` | **5 处** | 没有图标库（`package.json` 无 lucide / heroicons）；另有 84 行用 `→` `↑` `☰` 这类字符当图标 |
| 响应式断点 | **1 个（900px）** | `max-[899px]` 9 处、`min-[900px]` 1 处。整个前端只有一个断点 |
| z-index 取值 | `z-10`×3、`z-20`×1、`z-30`×6、`z-40`×7、`z-50`×6 | 没有层级表，靠人记 |

### 5.5 节点形状 CSS（`styles.css` 第 69 行之后，约 380 行）

六种形状 `.mind-{rect(隐含),diamond,parallelogram,cylinder,pill}`，每种带
`.diamond-layer` / `.glow` / `.stroke` / `.fill` 子类，以及这些状态规则：

```
[data-diamond-tone="root|preview|preview-leaf|selected|changed"]
[data-node-color="<8 个键之一>"]
```

语义色**染描边、不染填充**（`styles.css:186` 注释：菱形里要写字，淡底已经由渲染层的 tone
决定过）。这套东西是"节点视觉"的全部，且被后端测试钉着（3.3）。

**重写如果换掉节点视觉语言，要同时改**：`styles.css` 这一段 + `MindNode.vue` 的形状渲染 +
`backend/tests/test_node_visuals.py` 的断言口径。这是本批**唯一一处前后端强耦合的视觉**。

---

## 6 本机环境（重写时的坑）

### 6.1 已经能用的

- `frontend/node_modules` 已装齐：`vue` / `pinia` / `@vue-flow/core` / `@vue-flow/background` / `tailwindcss` / `@dagrejs/dagre`
- `backend/.venv/Scripts/python.exe`（Python 3.13.7）+ 已装 `ruff==0.9.10`
- `backend/.env` 已存在（真模型配置：`api.commandcode.ai` + `glm-5.3-flash`）
- 线上 `https://genai-mindmap.rpegio.top` 可达，`/api/health` → `v0.8.1`

### 6.2 缺的

**`playwright-core` 没装，本机跑不了真浏览器截图/验收脚本。**

```powershell
Test-Path frontend\node_modules\playwright-core   # 本文件写下时 = False
Test-Path $env:LOCALAPPDATA\ms-playwright          # 空
```

`docs/acceptance-scripts/lib.mjs:6-7` **硬编码了队友机器的路径**：

```js
export const EXE  = 'C:\\Users\\tao\\AppData\\Local\\ms-playwright\\chromium-1248\\chrome-win64\\chrome.exe';
export const SHOTS = 'D:\\genai-mindmap\\docs\\acceptance-shots';
```

这跟 `AGENTS.md` 里那条「干净 checkout 是二维的：树对齐了还要机器对齐——硬编码
`D:\genai-mindmap\...` 绝对路径」是同一类问题。

**要真机看效果（重写强烈建议）**，得先做三件事：

```powershell
cd frontend; npm i -D playwright-core; npx playwright install chromium
# 然后把 lib.mjs:6-7 那两行改成以 __file__ 为锚：
#   EXE   → process.env.CHROME_PATH ?? 自动发现
#   SHOTS → path.resolve(__dirname, '../acceptance-shots')
```

改完 `lib.mjs` 记得同步 `docs/OPTIONAL-DEPS.md` 与脚本头部的 `# requires-optional:` 标记
（`check_script_hygiene.py --gate` 的 `deps` 档会看）。

### 6.3 起本地环境（重写时要一边改一边看）

```powershell
# 1) PG（后端测试与本地后端都要）
wsl -d Ubuntu -e bash -lc "~/pgenv/bin/pg_ctl -D ~/pgdata -l ~/pg.log -o '-p 55433 -k /tmp' start"

# 2) 后端
cd backend; .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000

# 3) 前端（vite 已经把 /api 代理到 8000）
cd frontend; npm run dev        # 默认 5173
```

**想看到"有图"的界面，不必真跑生成**：`frontend/src/demo/presets.ts`（10 KB）里有几张
离线预置导图，界面上的「演示示例」按钮手动加载。它的文件头写着三条约定，第一条是
**不自动回退**（模型失败时如实报错，不偷偷顶预置图）。

---

## 7 建立视觉验收的正确顺序（建议）

1. **先跑基线**（第 1 节），绿了再动
2. **通读两份文档**：`docs/USER-GUIDE-DELTA-2026-11-28.md`（需求清单）与
   `docs/USER-GUIDE.md`（474 行，用户视角的九步上手——重写后的界面要能照着走通）
3. **拍 20 张"改之前"的截图**（第 6.2 节先修好截图工具），对照 `docs/acceptance-shots/`
4. **定设计语言**（配色 / 字号 scale / 间距 / 圆角 / 阴影 / 层级表 / 图标方案），
   落地方式建议走 Tailwind v4 的 `@theme`（现在这一层是空的，是最大的自由度）
5. **先做布局骨架**（`App.vue` 的 header/main/浮层体系），因为 4.2 的所有病灶都在这一层
6. **再做组件样式**，按 4.1 的清单逐条验收
7. 每步都跑 `npm run type-check && npm test`，红了看是"预期的类名断言"还是"真回归"

---

## 8 已知会挡路的三件事

| 事 | 说明 | 建议 |
|---|---|---|
| `v0.8.1` 之后的 41+ 提交**尚未发布** | `dev` 比 `origin/main` 领先很多（含多模态图片、账本记人、卫生闸），下一个 tag 还没规划 | 重写前先跟用户确认：要不要先把这批发出去，再开始动 UI |
| 上游 PR #15 还开着 | https://github.com/c3502419401-chen/genai-mindmap/pull/15 （OPEN，`mergeable=UNKNOWN`） | 与前端重写无关，但别在它合并期间动 `knowledge/shelf.py` |
| 队友仍在推提交 | 上游 2026-11-28 一天 41 个提交；`frontend/` 只碰了类型层（7 个文件全是 `api/` 与 `tests/`），**没碰过任何 `.vue`** | 改造面干净；但拉上游时注意 `api/types.ts` 与 `stores/` 会动 |

---

## 9 一句话总结给下一个人

界面现在是这样：**一个 2336 行的 `App.vue` 扛着 8 个互不排斥的浮层开关、1031 处硬编码色类、
7 档混用字号、1 个响应式断点、0 处暗色适配，而"保存"藏在 26 条历史之后的首屏之外**。

可以推平的：布局、配色、字号、间距、图标、暗色、响应式、浮层体系、信息架构。
必须绕开的：`data-test`（220 个）、`DiagramContent` 三形状、几何常量、`styles.css` 里那
8 个语义色变量、`NODE_COLORS` 的跨层契约、`shell-actions.spec.ts` 里那条 `toHaveLength(3)`。
