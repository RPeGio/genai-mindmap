# 前端重写方案（2026-11-29）

> 状态：**待施工**。本文件是施工图，不是说明文。需求侧的口径见
> [USER-GUIDE-DELTA-2026-11-28.md](USER-GUIDE-DELTA-2026-11-28.md)（A1–A15 / B1–B10），
> 现状盘点见 [FRONTEND-REWRITE-HANDOFF.md](FRONTEND-REWRITE-HANDOFF.md)。
> 后端要配合的四件事另见 [BACKEND-HANDOFF-2026-11-29.md](BACKEND-HANDOFF-2026-11-29.md)。

---

## 0 一句话

把现在这个「一个两千多行的 `App.vue` 扛着全部浮层、色类字面量散落、只有一个断点」的单页，
拆成**四个真路由**（欢迎页 / 工作页 / 登录页 / 兜底）、**一层设计令牌**、**一个可复用的组合器**，
并让"游客"成为一个有明确边界的状态：**能生成，图存本机，要用自己的密钥就登录**。

### 0.1 三条硬约束（施工中不许违反）

1. **`data-test` 是唯一稳定的 UI 契约。** 可以改 DOM 结构、类名、布局、文案，
   但选择器名字要保住，或者按第 7 节的迁移表一次性改 spec。**不许删断言**。
2. **界面不解释系统怎么运作，只回答"现在是什么状态、下一步点哪"。**
   这一条来自真实观察：现在这个前端满屏是"不登录也能生成，但导图只存在这台浏览器上"
   这类句子，画面脏乱且让理解成本变高。**新写的字一律按这条判**：能删的删，
   删了会让人不知道点哪的才留。
3. **后端契约不动。** `DiagramContent` 三形状、几何常量、`NODE_COLORS` 的八个语义色键、
   `frontend/src/mindmap/*` 与 `canvas/layout/*` 一行不改。重写只发生在表现层。

---

## 1 决策台账

每一行都是拍过板的，附理由。**理由比结论重要**——半年后有人想推翻结论时，
得先知道当初为什么这么定。

| # | 决策 | 理由 |
|---|---|---|
| D1 | 装 `vue-router@4`，真路由 | 欢迎页与工作页要共享浏览器历史、刷新要落在原地、登录页要有独立 URL。用 `v-if` 切视图的话，这三件都做不到，而且"下沉"动画会退化成整页重排 |
| D2 | 浅色中性 + 单一强调色，**不用紫色** | 企业级产品的默认面貌；紫色在这个仓库已经被"AI 感"消耗掉了，且 `--mind-color-purple` 是数据里的语义色，撞脸 |
| D3 | 强调色 `#7dcf19`，深色变体 `#356100` | 见 2.2 的对比度实测：亮色只能做**填充块**，文字/链接/图标/焦点环一律走深色变体 |
| D4 | 主按钮用近黑 `#0f172a`，不用强调色 | 强调色对白底只有 1.94:1，做主按钮的底再压白字是 4.6:1（勉强），但它会让**满屏绿按钮**；近黑按钮 + 绿色只做"进行中/选中"信号，视觉层级更稳 |
| D5 | 字体：Inter Variable 管拉丁与数字，中文回落系统栈 | 中文 web 字体没有可用的子集。实测 `@fontsource/noto-sans-sc` 解包 74.6MB，为一个中文子集引入这个量级不成立。Inter 只覆盖拉丁/数字/标点，中文由 `PingFang SC` / `Microsoft YaHei` 接住 |
| D6 | 图标库 `lucide-vue-next` | 现在有内联 `<svg>` 和大量用 `→` `↑` `☰` 当图标的地方。这些字符的基线与字重跟着字体走，换字号就歪。lucide 是 tree-shaking 的，实际进包的只有用到的那几个 |
| D7 | 断点 640 / 900 / 1280，**本轮只实现 ≥900** | 现在整个前端只有一个断点（900）。工作页的平板/手机构造是另一件事（涉及画布手势与折叠策略），塞进这一轮会把节奏拖死。但**欢迎页与登录页一次做全响应**——它们简单，且是游客的第一屏 |
| D8 | 本轮不做 i18n，不做暗色 | i18n 现在一处都不存在，加一半比不加更糟；暗色只在 CSS 变量层做了节点颜色，组件层零适配，硬上会得到一个"白界面 + 彩色节点"的四不像。两者都在令牌层留好位置（语义变量名而不是色值名），下一轮再开 |
| D9 | 游客的图存 `localStorage`，不进 IndexedDB | 游客每天总共 3 次免费生成（`backend/app/generation/quota.py` 的 `DEFAULT_LIMIT`，按 IP 计），配额上根本到不了 IndexedDB 的门槛；而 jsdom 没有 IndexedDB，选它要在测试侧新增依赖 + `setupFiles`。localStorage 的 5M code unit 上限够放数十张 200 节点图（见 6.2） |
| D10 | 游客的图**不认领**：登录账号后不搬运 | 用户拍板。理由是把"服务端归属"与"本机草稿"彻底解耦：认领就要处理"这张已经存在账号里了""这张的 owner 是另一个 guest"这类分支，而收益只是省一次手动另存 |
| D11 | 偏好**例外**：游客**注册新账号**时自动搬；**登录已有账号**时不搬 | 用户拍板。注册是"这台机器上的人变成了这个账号"，他此前的偏好理应延续；登录是"这个账号在另一台机器上已经有偏好"，沿用账号自己的。见后端交接文档第 4 条 |
| D12 | 游客**不能**填密钥、不能选模型 | 用户拍板。既有实现已经是只读（`frontend/src/components/SettingsPanel.vue:90` 的 `guestOnly`），本轮把它从"只读灰"改成"一句话 + 一个去登录的按钮" |
| D13 | 顶栏四颗：保存 / 新对话 / 设置 / 身份 | 保存埋在「☰」抽屉里的历史列表之后，1440×900 首屏看不到（A10）。提到顶栏常驻是这份重写最便宜的一次 IA 修复 |
| D14 | 历史抽屉分「本机」「账号」两段 | 游客只有本机；登录后两段都在。这是 D10 在界面上的兑现——**没有这个分段，"本地保存"就成了一句无法验证的话** |
| D15 | 下沉动画 600ms | 用户选"慢一点"。比常见的 300ms 长，但这段动画承担的是"同一件东西移动了位置"的叙事，太短会被看成闪烁 |

### 1.1 与既有决定的偏差（需要时改回来只影响一处）

- **View Transitions API 不在主路径上。** 原定方案是给组合器挂 `view-transition-name: composer`、
  用 `document.startViewTransition` 做跨路由 morph。施工图改成了**测量式位移**：提交时量出
  组合器到落点的 `deltaY`，`transform: translateY(deltaY)` 走 600ms，动画结束后才切路由，
  目标页挂载时组合器**已经在位**（不等动画）。
  三条理由：① `startViewTransition` 在 jsdom 里不存在，验收只能靠真机截图，而位移是可以用
  单测断言 class 与 `transform` 的；② 路由切换的目标页如果异步加载，新快照的时机不确定，
  morph 会闪；③ 位移方案的**落点对齐**（5.2）本身就让 morph 无事可做。
  `view-transition-name: composer` 仍会挂在组合器上作为钩子——将来若要全程 morph，只改
  `sinkToDock()` 一个函数。

---

## 2 设计令牌

### 2.1 落地方式

Tailwind v4 是 CSS-first，**没有配置文件**。令牌写进 `frontend/src/styles.css` 的 `@theme` 块，
已有的节点语义色 `:root` 块**原地不动**（那是跨层契约，见硬约束 3 与
`backend/tests/test_node_visuals.py`）。

```css
/* frontend/src/styles.css —— 新增，紧跟在 @import "tailwindcss"; 之后 */
@theme {
  /* 强调色：只做填充，不做文字 */
  --color-accent:        #7dcf19;
  --color-accent-deep:   #356100;   /* 文字 / 链接 / 图标 / 焦点环 */
  --color-accent-wash:   #f2fbdf;   /* 极浅底，用于选中行、提示条 */
  --color-accent-edge:   #a8dd6b;   /* 1px 描边，只在已压近黑字时用 */

  /* 中性：沿用 slate 的档位，但只暴露这五个名字 */
  --color-ink:           #0f172a;   /* 主文字、主按钮底 */
  --color-ink-soft:      #334155;   /* 次文字 */
  --color-ink-mute:      #64748b;   /* 三级文字、占位符 */
  --color-line:          #e2e8f0;   /* 1px 分隔线 */
  --color-canvas:        #f8fafc;   /* 画布底 / 页底 */

  /* 中性补充（2026-11-30 预览第一版时发现缺的，见下） */
  --color-line-strong:   #cbd5e1;   /* 可交互控件的描边 */
  --color-hover:         #f1f5f9;   /* hover 底 */
  --color-press:         #e2e8f0;   /* 按下底 */
  --color-white:         #ffffff;   /* 面板底、按钮底 */

  /* 状态（与节点语义色无关，别混用） */
  --color-danger:        #b91c1c;
  --color-warn:          #b45309;
  --color-ok:            #15803d;

  /* 字号：舒适档，六档 + 一处 display */
  --text-2xs:  12px;
  --text-xs:   13px;
  --text-sm:   14px;
  --text-base: 16px;
  --text-lg:   20px;
  --text-xl:   28px;
  --text-display: 40px;             /* 只给欢迎页大标题，见 4.2 */

  /* 圆角 */
  --radius-control: 6px;
  --radius-card:    10px;
  --radius-panel:   14px;

  /* 阴影：两档，够用 */
  --shadow-card:  0 1px 2px rgb(15 23 42 / .06), 0 1px 3px rgb(15 23 42 / .04);
  --shadow-panel: 0 10px 30px -12px rgb(15 23 42 / .18);

  /* 控件高度 */
  --control-h: 32px;
}
```

正文字号用 `--text-sm`（14），行高统一 `1.5`，控件高 `32px`，区块留白 `24px`、
页面级留白 `32px`。**这些数不写进组件**，组件只写 `h-[var(--control-h)]` / `p-6` / `gap-2`。

> 为什么令牌不一次性替换掉现有的色类：`App.vue` 一处就有两百多处 `slate-*` 字面量，
> 全仓更多。一次性替换的 diff 没人能 review，而**review 不了的重写等于没写**。
> 令牌是新增的一层，迁移按文件推进（见第 8 节的阶段表），进度用
> `Select-String -Path frontend/src/**/*.vue -Pattern '(?:slate|rose|amber|emerald)-\d+'` 现取。

> **2026-11-30 补的四个令牌（`line-strong` / `hover` / `press` / `white`）**：
> 出第一版顶栏样张时量出来的。`--color-line`(#e2e8f0) 对白底只有 **1.19:1**，
> 当分隔线够用，但当**可交互控件的描边**就看不见了——鼠标停在按钮上时判断不出
> "这里可以点"。所以描边单独拆一档。另两个是 hover / press 底，缺了就要在组件里
> 写 `#f1f5f9` 字面量，与"组件只引用 `var(--…)`"直接冲突。`--color-white` 同理：
> 面板底与页面底是两个颜色（`#ffffff` vs `#f8fafc`），少了它就是一个字面量。

### 2.2 强调色的对比度实测（这是 D3/D4 的依据）

用 WCAG 相对亮度公式算的三组数：

| 前景 / 背景 | 对比度 | 结论 |
|---|---:|---|
| `#7dcf19` on `#ffffff` | **1.94 : 1** | 远低于文本门槛 4.5，**也不能做 1px 边框**（非文本门槛 3:1） |
| `#0f172a` on `#7dcf19` | **9.20 : 1** | 强调色**做底**、近黑做字，随便用 |
| `#356100` on `#ffffff` | **7.34 : 1** | 文字、链接、图标、`focus-visible` 环，全走它 |

所以强调色只有三种合法用法：

1. **填充块 + 压近黑字**：选中行底色、标签底、进度条、`badge`。
2. **实心小面积 + 白字**：只在"已连接/运行中"这类状态点上，且直径 ≥ 8px。
3. **深色变体当线**：`--color-accent-deep` 做链接、图标、焦点环。

**禁止**：用 `#7dcf19` 做 1px 边框、做白底上的文字、做图标线的颜色。
这三条在浅色主题下全部不达标，而"看起来很清爽但不达标"正是最难被发现的缺陷。

### 2.3 图标与字体

- 图标：`lucide-vue-next`，统一 `:size="16"`（控件内）或 `:size="18"`（顶栏），
  `stroke-width: 1.75`。**不许再出现用字符当图标**（`→` `↑` `☰` `+` 这类）。
  例外：组合器的提交按钮按其既有契约用 `↑` 画（见 5.1），那是形态的一部分，不是图标。
- 字体：`@fontsource-variable/inter` 只有一个拉丁子集，落地方式是**把 woff2 复制进
  `frontend/public/fonts/`，在 CSS 里 `@font-face` 声明**，不走 npm 包在 CSS 里的
  `@import`（`@tailwindcss/vite` 对 node_modules 内 CSS `@import` 的解析路径不稳，
  而 `public/` 是确定会被原样服务的）。

```css
@font-face {
  font-family: "Inter Variable";
  src: url("/fonts/inter-var-latin.woff2") format("woff2-variations");
  font-weight: 100 900;
  font-display: swap;
}
body {
  font-family: "Inter Variable", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
}
```

`frontend/public/` 现在不存在，本阶段要新建（顺带放 favicon 与 og 图）。
`frontend/index.html` 补 `description`、`theme-color`、`<link rel="icon">`——
现在这四样一个都没有，分享出去是一张白卡。

### 2.4 层级表（现在是靠人记的）

| 层 | z | 谁 |
|---|---:|---|
| 画布 | 0 | `MindMapCanvas` |
| 画布内浮标 | 10 | 左上工具条、视图档、折叠提示 |
| 组合器 | 20 | `ChatDock` |
| 右抽屉 | 30 | `side-panel`（覆盖式，不挤压画布） |
| 左抽屉 / 遮罩 | 40 | `HistoryDrawer`、知识库 |
| 模态 | 50 | 设置、保存冲突 |
| 轻提示 | 60 | toast / 状态条 |

现在的取值散在 `z-10/20/30/40/50` 里且没有表，**这张表写进 `styles.css` 注释**，
新代码只许引用 `--z-*`。

---

## 3 布局骨架

### 3.1 `/app`（工作页）

```
┌─────────────────────────────────────────────────────────┐
│ header  h-12  48px   [logo] [图名 input]   [保存][新对话][设置][身份] │
├─────────────────────────────────────────────────────────┤
│ main  flex min-h-0 flex-1                                │
│  ┌──────────────────────────────────┬──────────────┐     │
│  │ section  画布区 (flex-1, min-w-0) │ aside 右抽屉  │     │
│  │  · 左上工具条 (absolute t-3 l-3)  │  absolute     │     │
│  │  · MindMapCanvas                  │  inset-y-0    │     │
│  │  · NodeToolbar / NodeIntentBox    │  right-0      │     │
│  │  · ChatDock (absolute, bottom-0)  │  w-[360px]    │     │
│  └──────────────────────────────────┴──────────────┘     │
└─────────────────────────────────────────────────────────┘
```

三条**不许改**的结构事实（`frontend/tests/shell-layout.spec.ts` 钉着）：

1. `main` 的直接子级里**只有一个 `<section>`**，且它是画布区。
   计数用的是 `querySelectorAll(':scope > section')`——所以新增的容器一律用
   `div` / `aside` / `header`，**绝对不要用 `section` 包工具条**。
2. 右抽屉是**覆盖式**（`absolute`），不是 grid 列。画布不吃它的宽度。
3. 左抽屉挂在 `main` 内、`absolute inset-y-0 left-0`，不盖顶栏。

### 3.2 组合器的落点与"让位"

这是现在唯一的硬编码耦合：`frontend/src/components/ChatDock.vue:1091` 写死了
`chat.open ? 'pr-4 min-[900px]:pr-[404px]' : 'pr-4'`——为了给右抽屉让位，把 `404px`
写进了模板。改成变量：

```css
:root { --side-panel-width: 360px; --side-panel-gap: 16px; }
```

```html
<div class="pointer-events-none absolute inset-x-0 bottom-0 z-20 flex justify-center
            pl-4 pr-[calc(1rem+var(--composer-shift,0px))] pb-4 transition-[padding] duration-200">
```

`--composer-shift` 由 `AppView` 在右抽屉开关时设成 `calc(var(--side-panel-width) + var(--side-panel-gap))`
或 `0px`。**"让位"从模板字面量变成一个数值**，这是这次重写里最便宜也最值钱的一处结构修复：
以后改抽屉宽度只改一个变量。

> 落点定义（下沉动画要对齐的就是它）：**视口底部 16px、水平居中、宽 `min(760px, 视口宽 - 32px)`**。
> 欢迎页的组合器用**同一个容器宽度类**，只是纵向位置不同（4.2）。宽度一致是"无缝"的前提——
> 宽度一变，600ms 里文字就要重排，看起来像在抖。

### 3.3 断点

| 档 | 宽度 | 本轮 |
|---|---|---|
| compact | < 640 | 登录页、欢迎页做；工作页留到下一轮 |
| medium | 640–899 | 同上 |
| regular | 900–1279 | 工作页当前形态（右抽屉 360） |
| wide | ≥ 1280 | 右抽屉 400，画布留白 `p-8` |

写 Tailwind 时统一用 `min-[900px]:` / `min-[1280px]:` 这种字面断点，
**不要**引入 `sm:` `md:`（v4 的默认断点与我们的档不对应，混用会产生"在 768 处突然变样"）。

---

## 4 三页的信息架构

### 4.1 路由表

| 路径 | 组件 | 谁能看 | 说明 |
|---|---|---|---|
| `/` | 无组件，`beforeEnter` 分流 | 所有人 | `kind === 'user'` → `/app`；否则 → `/welcome` |
| `/welcome` | `views/WelcomeView.vue` | 所有人 | 永远可直接访问（用户要把这个 URL 发出去） |
| `/app` | `views/AppView.vue`（今天的 `App.vue` 内容） | 游客 + 账号 | 不设守卫：游客有 3 次免费生成，工作页必须有 |
| `/auth` | `views/AuthView.vue` | 所有人 | 登录 / 注册两态，`?mode=register` 进注册态 |
| `/:path(.*)` | 重定向到 `/` | — | 老书签不要 404 |

**分流必须在 `probe()` 之后。** `frontend/src/main.ts` 已经有一条硬约束：
新游客的 cookie 只有 `GET /api/auth/me` 会发，先 mount 会让偏好/知识库/可恢复运行那批请求
赶在 cookie 之前到达后端、全部 401（现象是"一打开就报错，刷新又好了"）。
装路由后这条依然成立，所以顺序是：`probe()` → `router.isReady()` → `mount('#app')`。

```ts
// frontend/src/main.ts 施工后的形状（不是最终代码，是顺序）
const pinia = createPinia();
const app = createApp(App).use(pinia);
void useAuthStore(pinia).probe().then(async () => {
  const router = createRouter({ history: createWebHistory(), routes });
  app.use(router);
  await router.isReady();
  app.mount('#app');
  void useMindMapStore(pinia).probeResumableRun();
});
```

`probeResumableRun()` 仍然留在入口、不进 `onMounted`——理由写得很清楚：
每个 `mount(App)` 的界面测试都会多发一次请求，把"点了按钮发什么请求"的用例全变成噪声失败。

### 4.2 欢迎页（`/welcome`）

一屏，垂直居中，四件东西：

```
              免费体验 · 登录后可用自己的模型              ← 状态条，一行，可点 → /auth

                     把一个问题，长成一张图                ← 大标题 --text-display 40px
                       副行一句话，14px，--color-ink-mute

        ┌──────────── 组合器 760px ─────────────────┐
        │  把你想弄清楚的事写在这儿…                  │   ← textarea，两行高
        │                              [+]    [↑]   │   ← 只有这两个：上传、提交
        └────────────────────────────────────────────┘
             [胶囊一]   [胶囊二]   [胶囊三]             ← 3 个真主题，点了直接提交
```

- **状态条只有一行**，不解释系统。游客态：`免费体验 · 登录后可用自己的模型`；
  账号态：`已登录 · {username}`。前半是状态、后半是一个动作——这正好是第 0.1 节
  第 2 条允许的形态，不是解释。
- **副行一句话**：`写下你想弄清楚的那件事。`（14px，`--color-ink-mute`）。
  它是"下一步做什么"的指路，不是产品说明。**不要**写成"基于 RAG 的生成式思维导图，
  支持多格式材料上传"——那是介绍系统怎么运作。
- **大标题是唯一一处 `--text-display`**，且是全仓唯一允许用 40px 的地方。
  它在 `.vue` 里也只出现一次——不要让它渗进工作页。
- **三个胶囊是真的会提交的主题**，不是装饰。选它们是因为这三种输入在本产品上
  能稳定出好图（有检索面、有层次、有可拆解的结构）：
  1. `用 20 分钟讲清楚 RAG 是怎么工作的`
  2. `把「如何做一次高质量的产品评审」拆成流程`
  3. `对比 BM25 与向量检索，各自适合什么场景`
- 组合器在这里**只显示三件东西**：输入框、`+` 上传、`↑` 提交。深度思考 / 智能搜索 /
  图型 / 材料面板这些**不在欢迎页出现**——它们是工作页的能力，第一屏出现只会让人犹豫。
  这与截图一致，也是"一次生成"这条产品线的合理入口。

### 4.3 登录 / 注册页（`/auth`）

```
← 返回主页以游客身份使用                                   ← 左上，一行

                 ┌──── 420px ────┐
                 │  [登录][注册]  │                       ← 分段控件，不是 tab 下划线
                 │  账号          │
                 │  密码          │
                 │  （错误行）     │                       ← 只在有错时出现，占位不跳
                 │  [   登录   ]  │                       ← 近黑，满宽，高 40
                 └────────────────┘
```

- 左上角那一行是**唯一允许的解释性文字**，而且它的形态是"一个能点的动作"
  （返回后以游客身份继续），不是"说明"。这是第 0.1 节第 2 条约束的边界案例，
  写在这里以免下一个人拿它当先例去加别的句子。
- **没有**"为什么注册""注册有什么好处""不登录也能用"这类段落。
- 错误行直接放后端 `ApiError.message`（`backend/app/auth/store.py` 与
  `backend/app/auth/router.py` 的中文文案已经是可直出的人话，例如
  「这个账号名已经有人用了，换一个。」），不套"操作失败："前缀。
- 注册态的辅助行只在**用户已经在密码框里输了但不够长**时出现：
  `密码至少 8 位`。不要一进页面就把规则铺开。
- **限速不显示倒计时**：前端读不到 `Retry-After` 响应头（`ApiError` 只带
  `status`/`code`/`message`/`requestId`），后端的 `auth_rate_limited` 文案里
  已经带了"请 N 秒后再试"，直接显示 message 即可。别自己算一个倒计时——
  两边的时间基准会漂。

### 4.4 顶栏（一套组件，按页显隐）

| 位置 | 内容 |
|---|---|
| 左 | 字标（纯文字 wordmark，用 `--color-ink`，不用图片） |
| 中 | 图名 `input`（只 `/app` 渲染） |
| 右 | `保存`（只 `/app`）、`新对话`（只 `/app`）、`设置`、`身份` |

- **`/app` 上四颗，顺序固定**：保存 / 新对话 / 设置 / 身份。身份在最右，
  与"账号相关的东西在最右"这条通用惯例一致。欢迎页与登录页只有 `设置` + `身份`。
- 身份入口三态：
  - 游客：一枚 `登录` 按钮（→ `/auth`）
  - 账号：`{username}` 按钮，点开是 `退出登录`（一项，不做下拉菜单）
  - 未识别（`probe` 失败）：不渲染，不显示"未识别"
- `保存` 的禁用态就是"没有改动"：`disabled` + `title="没有改动"`，不写句子。
- 欢迎页顶栏**不显示图名输入框**——那一屏还没有图，出现一个空输入框是在问一个
  用户还答不上的问题。

---

## 5 组合器（最关键的抽取）

### 5.1 抽取边界

新建 `frontend/src/components/composer/ComposerBox.vue`：**纯表现层，不碰 store**。
它只负责那个白卡片的外壳与行布局，内容全走 slot。

```ts
// ComposerBox.vue 的 props / slots（施工契约）
props: { faded?: boolean; compact?: boolean };
slots: {
  leading:  // 材料缩略图行 / 进度条（可选）
  input:    // <textarea>（必填，欢迎页与工作页各写各的）
  actions:  // 按钮行（必填）
  footer:   // 提示行 / 诊断（可选）
}
emits: { submit: [] }
```

三条**必须原样搬过去**的东西：

1. **`data-test="intent-box"` 留在按钮行容器上**，而且
   **DOM 顺序里第一个 `<button>` 必须是提交按钮**，视觉位置靠 `order-last` 排到最右。
   这是既有契约（`ChatDock.vue:1220-1224` 的注释写死了它），
   一批用例靠 `[data-test="intent-box"] button` 取到提交按钮。抽取后欢迎页也要遵守。
2. 提交按钮的 `↑` 仍然用 CSS 伪元素画，`h-8 w-8 rounded-full bg-[var(--color-ink)]`。
3. 卡片外壳：`rounded-2xl border border-[var(--color-line)] bg-white` +
   `shadow-[var(--shadow-card)]`——**不许再用 `shadow-xl shadow-slate-900/5`**
   （那是"看不清边所以加个大阴影"的补丁）。

### 5.2 下沉时序（600ms）

```
t=0      提交。组合器开始 translateY(deltaY)
         deltaY = (视口高 - 16) - rect.bottom   // 目标 = 底部 16px
         同时：大标题与胶囊 200ms 淡出、状态条淡出
         同时：textarea 失焦、按钮进 busy（转圈）；组合器**只向下移动，不换行不折叠**
t=600ms  位移结束。`router.replace({ name: 'app' })`
         AppView 挂载，组合器的 DOM 一次就落在最终位置（无入场动画、无 transform）
t=600+0  顶栏 180ms 淡入
t=600+40 画布区 180ms 淡入
t=600+80 工具条与坞内其它按钮 180ms 淡入（错开，一次只动一批）
```

**位移的终点与 `t=600` 之后那一下，是两件必须分开的事。** 位移把组合器送到
"视口底部 16px 居中、宽 `min(760px, 视口宽-32px)`"——那正是 `/app` 里 `ChatDock`
外层的落点（3.2）。所以路由切过去之后，`AppView` 的 `ChatDock` **必须一次就渲染在
那个位置**：不许有入场动画、不许有 `transform`、不许先渲染在别处再摆回来。
只要这三条里破一条，"无缝"就没了，而**这件事与位移本身无关**——
位移做对了、落点没对齐，看起来仍然是"跳了一下"。反过来也一样。

五条纪律：

- **位移用 `transform`，不用 `bottom`**。`bottom` 会触发重排，600ms 里每一帧都重排，
  在 2C2G 的部署机上就是掉帧。
- **高度可以变，但只能向上长**。工作页的坞比欢迎页的组合器多两行（材料缩略图行、
  提示行），这些行**必须在按钮行之上**——DOM 顺序本来就是 `材料行 → textarea → 按钮行 →
  提示行`，而容器是 `absolute bottom-0` 底对齐的，所以新增行只会把 textarea 推上去，
  **按钮行与提交按钮钉在原地不动**。提交按钮就是用户眼睛跟着的那个东西，
  它不动，"无缝"就成立了；它一动，整段就是跳的。
- **多出来的两行要淡入**（180ms，`t=600+0`），不要瞬间出现。瞬间出现 = 一次高度突变，
  配着已经静止的画面看就是"抖了一下"。
- **位移期间不许有路由动作**。路由在 600ms 之后，一次。
- `prefers-reduced-motion: reduce` 或无 `transform` 支持时：跳过位移，
  120ms 交叉淡入后切路由。**切换点仍然是同一个函数里的同一行**，不要写两条路径。

```ts
// 施工契约（不是最终代码）
async function sinkToDock() {
  const rect = box.value!.getBoundingClientRect();
  const deltaY = (window.innerHeight - 16) - rect.bottom;
  const ms = prefersReducedMotion() ? 120 : 600;
  if (!prefersReducedMotion()) {
    box.value!.style.setProperty('--sink', `${deltaY}px`);
    box.value!.dataset.sinking = 'true';
  }
  await sleep(ms);
  await router.replace({ name: 'app' });
}
```

CSS 侧：

```css
[data-test="composer"] {
  transform: translateY(var(--sink, 0px));
  transition: transform 600ms cubic-bezier(.16, 1, .3, 1);  /* ease-out 长尾，落点不弹 */
  view-transition-name: composer;                            /* 钩子，不启用 VT */
}
@media (prefers-reduced-motion: reduce) { [data-test="composer"] { transition-duration: 120ms; } }
```

### 5.3 无缝的判据（怎么知道做对了）

**抖动 ≤ 1px。** 量法：真机 1440×900，在提交前记一次组合器 `getBoundingClientRect()`，
在 `/app` 挂载后的 `nextTick` 里再记一次，两者的 `left/top/width/height` 差都在 1px 内。
写进验收单，不写进单测（jsdom 没有布局，量不出来）。

---

## 6 本机存储（游客）

### 6.1 接口

新建 `frontend/src/storage/local-maps.ts`，**这是游客唯一的持久化层**。
它不 import store，store 才 import 它——这样存储层可以单测。

```ts
/** 抽屉列表要的那一半。**不含 content**——列表页不许反序列化任何一张图。 */
export type LocalMapMeta = {
  id: string;          // `local-<时间戳>-<随机>`
  title: string;       // 图名，从 content 的 title 或首个根节点取
  version: number;     // 单调 +1，用于「本地这张图被改过」的判定
  updated_at: string;  // ISO
  units: number;       // 这条记录序列化后的 UTF-16 code unit 数，写入时算好
};

export type LocalMapRecord = LocalMapMeta & { content: DiagramContent };

export const LOCAL_MAP_PREFIX = 'mindmap.local.map.';
export const LOCAL_INDEX_KEY  = 'mindmap.local.index';
/** 预算按 **UTF-16 code unit** 计（与 localStorage 的计量口径一致），不是字节。 */
export const LOCAL_BUDGET_UNITS = 3_500_000;

export function listLocalMaps(): LocalMapMeta[];                 // 读 index，不碰 content
export function getLocalMap(id: string): LocalMapRecord | null;
export function putLocalMap(rec: LocalMapRecord): void;          // 抛 LocalQuotaError
export function deleteLocalMap(id: string): void;
export function localUsage(): { used: number; budget: number };
export class LocalQuotaError extends Error {}
```

> `units` 与 `LOCAL_BUDGET_UNITS` 用同一个口径（code unit），**不要混进"字节"**。
> 中文在 UTF-8 里是 3 字节、在 UTF-16 里是 1 个 code unit，两个数的比例随内容浮动，
> 混用会让"还剩多少空间"在两份代码里算出不同的答案。

### 6.2 配额策略（用户拍板：写前预检，超限拒绝并保住已有数据）

- **一个 key 一张图**（`mindmap.local.map.<id>`）+ **一个索引 key**（`mindmap.local.index`，
  只存 `LocalMapMeta[]`）。不把全部图塞进一个 JSON——那样每次保存都要序列化全部历史，
  200 节点的图攒到十几张就会明显卡。
- 落盘前**先算后写**：

  ```
  1. next = JSON.stringify(record)
  2. if (localUsage().used - oldUnits + next.length > LOCAL_BUDGET_UNITS) → throw LocalQuotaError
  3. localStorage.setItem(mapKey, next)         // 先写正文
  4. try { localStorage.setItem(indexKey, ...) } catch → 回滚 setItem(mapKey) 并抛
  ```

  第 3 步先于第 4 步、失败回滚，是为了**任何时刻索引与正文都自洽**：
  宁可写不进去，也不留一个索引里有、正文里没有的条目（那个条目点开就是 500）。
- 预算取 3.5M code unit 的理由：`jsdom` 的 localStorage 上限是 5,000,000 code unit，
  Chrome 的口径同量级。取 70% 留出索引与其它 key 的空间，同时**测试与真机用同一个数**——
  两边不同的话，"本机空间满了"这条只在真机上出现，就永远测不到。
- 单张 200 节点图序列化后约 50–60 KB（实测：`frontend/tests/fixtures/real-trees.ts`
  里三棵真树 `model_dump_json()` 后 20–40 KB，200 节点按 250–300 B/节点外推）。
  预算内可放**数十张**，而游客每天只有 3 次生成机会——这个不对称正是 D9 的依据。
- 不做跨标签页同步（`storage` 事件）。同一张图在两个标签页里改的冲突，本轮不处理：
  游客数据量小、会话短，加同步要引入版本仲裁，收益不抵成本。**这条写在这里是为了
  让下一个发现它的人知道是"决定不做"，不是"忘了做"。**

### 6.3 store 的分流点

只改一处：`frontend/src/stores/mindmap.ts` 的 `save()`（现在唯一写入函数）。
在 `if (mapId.value)` 之前插一层身份分流：

```ts
async function save(): Promise<SaveResult> {
  if (auth.kind !== 'user') return saveLocal();   // 游客：本机
  ... // 账号：原样走 createMindMap / updateMindMap
}
```

`saveLocal()` / `openLocal()` / `deleteLocal()` 是新增的三个内部函数，**不动既有的
服务端分支**。版本/冲突的三选项 UI（`App.vue:2298` 那一块）只服务端有；本机保存没有
409，所以 `conflict` 那条路径对游客恒为空——这也是一处需要写进注释的差异，
否则下一个读代码的人会以为游客分支漏了冲突处理。

### 6.4 历史抽屉的两段

```
本机  · 共 3 张                 ← 游客与账号都显示；账号态下是本机草稿
  · 标题 · 2 分钟前
账号  · 共 12 张                ← 仅账号显示；游客不渲染这一段（不是渲染成空）
  · 标题 · 昨天
```

- 计数格式 `共 N 张` 放在段标题右侧，`--color-ink-mute`，12px。
- 游客态**不渲染**「账号」段。渲染成空段再写"登录后可见"就是第 0.1 节第 2 条禁止的句子。
- 顶栏的 `保存` 对游客写"本地保存"的状态（`data-test="save-hint"` 已有），
  账号写"已保存 / 有改动"。**都是两三个字，不写句子。**
- 两段的列表项**长得一样**（标题 + 相对时间），只有段标题不同。账号段可以多一个
  "删除"入口；本机段的删除就是真的删掉一条 `localStorage` 记录，**没有回收站**，
  所以确认框要写明"这张图会从这台设备上删除"——这是第 0.1 节第 2 条允许的那类字：
  它在说**后果**，不是解释系统怎么运作。

---

## 7 `data-test` 迁移表

### 7.1 保住的（原地不动）

`intent-box`、`intent-hint`、`attach`、`voice-toggle`、`deep-thinking`、`external-search`、
`structure-check-run`、`thumbs`、`manage-materials`、`run-status`、`run-status-text`、
`history-toggle`、`open-settings`、`new-run`、`history-drawer`、`history-close`、
`side-panel`、`side-close`、`agent-detail`、`settings-*`、`prefs-*`、`ref-*`、
`node-*`、`view-*`、`message-*`、`structure-*`、`repair-*`、`diagnostic-*`、
`edit-ledger-*`、`import-*`、`map-delete*`、`drawer-map-delete*`、`notice*`、
`auth-panel`、`auth-who`、`auth-sign-out`、`auth-username`、`auth-password`、
`auth-submit`、`auth-switch`、`auth-error`、`save-hint`、`prefs-toggle`、`prefs-badge`、
`side-toggle`、`paste-material`、`paste-material-undo`、`material-panel`、
`resumable-notice`、`sticky-thinking`、`sticky-diagram`、`external-search-hint`、
`edit-selection`、`library-source-delete`、`alias-delete`。

### 7.2 新增的

| 选择器 | 在哪 | 钉什么 |
|---|---|---|
| `composer` | `ComposerBox` 根 | 下沉位移的载体；`transform` 与 `data-sinking` 挂它 |
| `welcome-page` | `WelcomeView` 根 | 路由落点 |
| `welcome-title` | 大标题 | 只出现一次（防止 display 字号渗透） |
| `welcome-suggestion` | 三个胶囊 | 数量与可点 |
| `welcome-status` | 状态条 | 游客/账号两态文案 |
| `auth-page` | `AuthView` 根 | 路由落点 |
| `auth-mode` | 分段控件 | `data-mode="login" \| "register"` |
| `auth-back` | 左上返回 | 一句话 + 可点 |
| `auth-guest-cta` | 设置面板里的"去登录" | D12 的兑现点 |
| `topbar-save` | 顶栏保存 | 四颗按钮之一 |
| `topbar-identity` | 顶栏身份 | 三态 |
| `local-usage` | 抽屉里的空间行 | `本机空间满了` 的落点 |
| `local-map-manage` | 抽屉里的管理入口 | 逐张删 |

### 7.3 必须改的既有断言（列出的是"为什么"，改法见右列）

| 断言 | 现在钉的 | 改成 |
|---|---|---|
| `frontend/tests/shell-actions.spec.ts:92` `header.findAll('button')).toHaveLength(3)` | 顶栏恰好三颗按钮 | **按 `data-test` 断言四颗都在**：`topbar-save` / `new-run` / `open-settings` / `topbar-identity`。这符合 Q7「改成按 `data-test` 断言，不删断言、不放宽成"至少一个"」 |
| `frontend/tests/settings-panel.spec.ts:211` 同样的 `toHaveLength(3)` | 同上口径 | 同上 |
| `frontend/tests/shell-layout.spec.ts:113-115` `main > section` 恰好 1 个且是画布 | 布局骨架 | **保持不变**（这是好断言：它逼新容器用 `div`/`aside`） |
| `frontend/tests/shell-actions.spec.ts:242` `auth-panel` 不在 header | `AuthPanel` 收在抽屉里 | 保持不变（`AuthPanel` 继续在抽屉里，只收敛成一行） |

### 7.4 会因文案收敛而红的用例（先跑再改，别猜）

按 Q1 的决定，本轮只重写三页 + 顶栏/抽屉/坞的文案。以下是我实测到的会受影响的断言，
**用命令现取完整清单，不要照抄这里**：

```powershell
cd frontend
Select-String -Path tests/*.spec.ts -Pattern 'toContain\(' | ForEach-Object { "$($_.Filename):$($_.LineNumber): $($_.Line.Trim())" }
```

已知几条形态：`app.spec.ts:126`（`写一个主题，或者点「+」添加材料`）、
`diagram-type.spec.ts:149`（`按这种方式拆解主题`）、
`prefs.spec.ts:133`（`来自偏好：流程图`）、`upload.spec.ts:301`（`正在录音`）。

**处理原则**：文案改到哪条就改哪条，改法是把"整句匹配"换成"匹配动作或状态"，例如
`toContain('按这种方式拆解主题')` → `toContain('拆解方式')`。不许因为"文案要变了"
就把断言删掉——那是把 `data-test` 契约变成"存在即可"的收紧失败。

---

## 8 施工阶段与验收判据

每个阶段结束时都是**绿的**，不是"最后一起绿"。每条判据都是能在终端里跑出来的。

### 阶段 0 基线（不动代码）

```powershell
cd frontend; npm run type-check; npm test; npm run test:cost:gate
node scripts/find_unwired.mjs --gate
node scripts/check_route_coverage.mjs --gate
node scripts/check_reachability.mjs --gate
cd ..\backend; .\.venv\Scripts\python.exe -m pytest -o addopts="" -q
.\.venv\Scripts\python.exe scripts\check_doc_claims.py --gate
```

判据：全绿，`npm test` 的数字记在一个临时文件里（**不写进文档**，会漂）。

**2026-11-30 实测结果**（前端）：`type-check` 绿；`npm test` **93 文件 / 1487 passed
| 2 skipped**；`test:cost:gate` 199 条全在安全带内；`find_unwired` / `check_route_coverage`
/ `check_reachability` 三道闸全绿。**后端未跑**：本机没有 PostgreSQL（`pg_ctl` /
`postgres` / `psql` 都不在 PATH，55433 与 5432 均无监听，无 docker），`psycopg.connect`
报 `ConnectionTimeout`。按 `AGENTS.md` 的口径这是**环境不满足，不是红**——补 PG 之前
后端的判据一律记为"未取"。

截图工具：**不改 `docs/acceptance-scripts/lib.mjs`**（它硬编码了别人的机器路径，修它
是另一件事），改为在预览站里新建 `docs/previews/shot.mjs`，复用
`journey-lib.mjs` 已导出的 `EnvError` / `REPO` / `findChrome()` / `loadPlaywright()`——
那份实现已经做到"路径以 `import.meta.url` 为锚、依赖从 `frontend/package.json` 解析、
浏览器单独探测"。本机有 `C:\Program Files\Google\Chrome\Application\chrome.exe`，
所以只用 `playwright-core` 的 `channel: 'chrome'`，**不需要** `npx playwright install`。
（`playwright-core@1.65.1` 已装；注意 `npm install` 会顺手把 lock 里某些 `resolved`
从镜像地址改写回 registry，装完要 `git diff` 一下 lock。）

### 阶段 0.5 逐组件样式样张（新增，2026-11-30）

**这一阶段是插入的，不是原计划的。** 原因：方案只写到"48px 顶栏 / 32px 控件"这个粒度，
再往下（图名中段是输入框还是可点文字、禁用态该多淡、窄屏丢哪个字）写在文档里没法判断。
所以改为**先出纯 HTML + CSS 样张，一轮一个组件，用户逐轮拍板，之后才动 Vue**。

站点在 `docs/previews/`（见其 `README.md`）：`tokens.css` 与 2.1 的 `@theme` 一一对应，
`frame.css` 只画框，`<组件>.css` 只写组件，`<编号>-<组件>.html` 是对应样张。
`shot.mjs` 出图，命名 `shots/<组件>-<宽度>.png`。

**这一阶段同时是拆分约束的落点**：一个 `<组件>.css` 对应将来一个 `.vue`，样张里出现
超过一个组件的样式就是拆错了。

顺序（每个组件一轮）：
1. 顶栏 `TopBar`（已完成第一版：`01-topbar.html`）
2. 组合器 `ComposerBox` —— 欢迎页与工作页共用，是"下沉"动画的主体
3. 欢迎页 `WelcomeView`
4. 登录 / 注册页 `AuthView`
5. 工作页骨架 `AppView`（画布 + 坞 + 两级抽屉的外壳）
6. 左抽屉（历史两段）/ 右抽屉（来源、诊断）
7. 画布工具条与节点内联编辑


### 阶段 1 令牌层 + 字体 + 图标 + 路由骨架

做：`@theme` 块、`public/fonts/`、`index.html` 补 meta、装 `vue-router@4` 与
`lucide-vue-next`、`router/index.ts` 只挂 `/app`（内容 = 今天的 `App.vue`）与 `/`。

**`package.json` 与 `package-lock.json` 必须同步**：CI 用 `npm ci`
（`.github/workflows/ci.yml`），lock 不同步的话后面几道闸一行都跑不到。
所以一律 `npm install <pkg>`，不许手改 `package.json`。

判据：
- `npm run type-check` 绿；
- `npm test` 绿——**这一步 `App.vue` 还没拆，所以全部 `mount(App)` 的 spec 都绿**
  （现场数：`Select-String -Path tests/*.spec.ts,tests/helpers/*.ts -Pattern 'mount\(App'`）；
- `node scripts/check_reachability.mjs --gate` 绿（`router/index.ts` 与两个 view 都必须
  从 `main.ts` 有 **value 边**可达；`defineAsyncComponent` 是 dynamic 边，五档判定不同，
  所以 `/app` 与 `/welcome` 用静态 import，别偷懒用懒加载）；
- `node scripts/check_route_coverage.mjs --gate` 绿（它只比对 `client.ts` 与 `openapi.json`，
  新增页面不影响，但别在这阶段动 `client.ts`）。

### 阶段 2 抽 `AppView`

做：把今天 `App.vue` 的全部内容原样搬进 `views/AppView.vue`；`App.vue` 变成
`<RouterView />` 的壳；**批量把测试的挂载点从 `App` 改成 `AppView`**。

迁移点用命令现取（不要照抄行号）：

```powershell
cd frontend
Select-String -Path tests/*.spec.ts,tests/helpers/*.ts -Pattern 'from ''''\.\./src/App\.vue''''|from "\.\./src/App\.vue"' |
  ForEach-Object { "$($_.Filename):$($_.LineNumber)" }
```

判据：`npm test` 绿 **且** 用例数与阶段 0 记录的一致（少一个就是漏改或漏跑）。
这一步不改任何一行模板——**纯粹的搬家**，红的只可能是挂载点。

### 阶段 3 抽 `ComposerBox`

做：新建 `ComposerBox.vue`；`ChatDock.vue` 改成用它；**`data-test="intent-box"` 与
"第一个 button 是提交"这条契约原样保留**；`404px` 换成 `--composer-shift`。

判据：
- `npm test` 绿（`intent-box` 那批用例一条都不用改——这正是检验抽取是否忠实的判据）；
- 真机 1440×900 截图：右抽屉开/关两种状态下，组合器左右边距差 = 抽屉宽 + 16px。

### 阶段 4 欢迎页 + 下沉

做：`WelcomeView.vue`、`sinkToDock()`、三个胶囊、状态条。

判据（新增 `tests/welcome.spec.ts`）：
- `/welcome` 渲染 `welcome-page`、`welcome-title` 恰好一个、`welcome-suggestion` 恰好三个；
- 点胶囊 = 填进输入框并提交（断言发出的 `runGeneration` 参数，与现有 `prefs.spec.ts` 的手法一致）；
- 提交后 `data-sinking="true"` 且 `--sink` 被设成非零值（jsdom 无布局，
  `getBoundingClientRect` 返回全 0，所以要 `vi.stubGlobal` 一个假的 `getBoundingClientRect`；
  这类"全局桩只能 per-file `vi.stubGlobal`"的限制现在没有 `setupFiles`，别去改 `vite.config.ts`）；
- `prefers-reduced-motion` 下不设 `data-sinking`，但**仍然**切路由；
- 真机判据：5.3 的抖动 ≤ 1px。

### 阶段 5 登录 / 注册页 + 顶栏身份

做：`AuthView.vue`（两态）、顶栏 `topbar-identity` 三态、`AuthPanel` 收敛成一行、
`SettingsPanel` 的游客态改成"一句话 + 去登录"。

判据（新增 `tests/auth-view.spec.ts`）：
- 两态切换改 `data-mode`；
- 注册成功 → `router` 落到 `/app`（用 `createMemoryHistory` 断言 `currentRoute.name`）；
- 后端错误 `auth_username_taken` 的 message 原样出现在 `auth-error` 里（**不套前缀**）；
- 游客态下 `settings-guest` 只有一行 + 一个 `auth-guest-cta`，**没有** `settings-api-key`；
- 真机：390 宽下不出现横向滚动条。

### 阶段 6 本机存储 + 抽屉两段

做：`storage/local-maps.ts`、`save()` 分流、抽屉两段、`local-usage`、逐张删。

判据（新增 `tests/local-maps.spec.ts`）：
- `putLocalMap` 超预算抛 `LocalQuotaError`，**且已存在的图一条都没少**（这条是核心：
  "拒绝写入并保住已有数据"是用户拍板的口径，必须有用例钉着）；
- 索引与正文自洽：写索引失败时正文被回滚（`vi.spyOn(Storage.prototype, 'setItem')` 第二次抛）；
- 游客 `save()` 不发任何 `fetch`（`stubApi` 记录调用数组为 0）；
- 账号 `save()` 走的还是 `POST /api/mindmaps`（这条防"顺手把账号分支也改了"）。

### 阶段 7 顶栏 / 抽屉 / 坞的文案收敛

做：按第 0.1 节第 2 条，把这三处的解释句删到只剩"状态 + 动作"。
`ChatDock.vue` 的 `intentHint`（那一长串"为什么按钮是灰的"）是重点。

判据：
- 7.4 的断言按"匹配动作或状态"改完；
- 一条自查：**这三处的 `<p>` 里，最长的一句不超过 24 个汉字**（`Select-String` 量不出，
  靠人读一遍，写进 review 清单）。

### 阶段 8 验收

真机 1440 / 1024 / 390 三档，每档四张：欢迎页、下沉中（600ms 内的第 300ms）、
工作页空态、工作页有图态。截图放 `docs/acceptance-shots/rewrite/`。

> 截图脚本要按 `AGENTS.md` 的四条硬规矩写：读文件放 `main()`、路径以 `__file__` 为锚、
> 可选依赖包 `try/except ImportError` 并在头部写 `# requires-optional:`、
> 顶层不放副作用。`docs/acceptance-scripts/lib.mjs` 现在违反第二条，顺手修。

---

## 9 不做什么（明确列出，避免下一轮重复讨论）

| 不做 | 为什么 | 什么时候做 |
|---|---|---|
| 暗色模式 | 组件层零适配，硬上会得到"白界面 + 彩色节点"的四不像 | 令牌层已留位置，下一轮单独开 |
| i18n | 现在一处都没有，加一半比不加更糟 | 有第二个语言的真实需求时 |
| 工作页的平板/手机布局 | 涉及画布手势与折叠策略，是另一件事 | 组件重写那轮 |
| 游客数据认领 | 用户拍板不认领（D10） | 不做 |
| 跨标签页同步 | 游客会话短、数据少，版本仲裁的成本不抵收益（6.2） | 有真实反馈时 |
| 用 View Transitions 做全程 morph | 见 1.1，落点对齐已让 morph 无事可做 | 若 1.1 的判据被推翻 |
| 后端 `list_maps` 按 owner 过滤 | 它不是前端能做的事 | 见 [BACKEND-HANDOFF-2026-11-29.md](BACKEND-HANDOFF-2026-11-29.md) 第 1 条 |

---

## 10 一句话交给下一个人

**这一轮的产出不是"更好看的界面"，是四件可以独立验收的东西**：
一层令牌（改配色只改一处）、一个组合器（欢迎页与工作页共用同一个 DOM）、
一条下沉位移（600ms，落点对齐到 1px）、一个游客边界（图在本机，密钥要登录）。

四个路由、四颗按钮、两段历史、三条对比度判据——都只是这四件事的表现。
