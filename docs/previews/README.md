# 前端重写 · 样式预览站

这是**逐组件定样式**用的预览站，不是产品代码。里面每个 `.html` 是一个组件的
静态样张：纯 HTML + CSS、零 JS、零构建，用来在写 Vue 之前把视觉细节敲定。

## 为什么要有这一层

方案文档（`docs/FRONTEND-REWRITE-PLAN.md`）只写到"48px 顶栏、32px 控件"这个粒度。
再往下——图名中段是输入框还是可点文字、禁用态该多淡、窄屏丢掉哪个字——写在文档里
没法判断，写进代码里改一次要重新构建、装依赖、点开页面。这一层把"看"和"实现"
之间的往返成本压到一次刷新。

**约定：每轮只出一个组件。** 用户看完、把要改的点说清楚，改完这一版再进下一个。
不批量出品，因为批量出品等于让用户替我猜"哪几处是他真正在意的"。

## 目录

| 文件 | 作用 |
| --- | --- |
| `tokens.css` | 令牌层，与 `frontend/src/styles.css` 的 `@theme` 一一对应 |
| `frame.css` | 预览画框：页头、状态陈列、标注。**只服务本目录** |
| `topbar.css` | 01 顶栏的组件样式（每个组件一个 css） |
| `01-topbar.html` | 01 顶栏样张 |
| `logo-check.html` | 品牌资源对照（两张位图 + 手转 ico × 白底/深底），不是组件样张 |
| `shot.mjs` | 取景器：起只读静态服务 + 无头 Chrome 截图 |
| `make-favicon.py` | 备用 ico 生成器。**默认拒绝覆盖**已有的 `favicon.ico`（那份是手转的，更准） |
| `shots/` | 截图产物，按 `<组件>-<宽度>.png` 命名 |
| `assets/` | 下载好的 lucide 图标（当前样张是内联 SVG，这些留作后续组件用） |

## 资源引用：只用相对路径

页面里引用实现侧资源，一律写相对路径 `../../frontend/public/…`：

```html
<img src="../../frontend/public/brand/logo-512.png">
```

**不要写 `/brand/…` 这样的绝对路径。** 绝对路径只有 `shot.mjs` 起的服务能解析
（它把 `/brand/`、`/fonts/` 挂到 `frontend/public/` 下）；用 `file://` 打开、或用
VS Code Live Server / `python -m http.server` 打开时，绝对路径会落到站点根之外 404——
图片是一张破图，`@font-face` 则**静默**回落到系统字体，量出来的字宽全是错的，而且
没有任何报错提示你。

`shot.mjs` 的站点根因此是**仓库根**而非本目录：从 `docs/previews/` 往上两级正好是
仓库根，于是 "`file://` 打开" 与 "静态服务打开" 解析出的绝对路径相同。

## 品牌资源

`frontend/public/brand/` 下面只有三样东西参与运行时：

| 文件 | 用途 |
| --- | --- |
| `logo-512.png` | 顶栏标记（CSS 缩到 22px）、PWA 高分辨率图标 |
| `logo-180.png` | apple-touch-icon（iOS 只认 PNG、会自己加圆角） |
| `favicon.ico` | 标签页图标，**手转的，64×64 单档** |

另有 `logo-source.png`（源图存档，应用不引用）。

**不要再生成 SVG logo。** 曾经写过 `trace_logo.py` 把源图矢量化，产出在圆角半径、
胶囊松弛度、纸上文字位置上都与源图有肉眼可见的差距，已删除。logo 是给定资产，
职责是放对位置、按目标尺寸栅格化对，不是重新画一遍。

`make-favicon.py` 只在"还没有 ico"或"明确要重生"时用；它默认不覆盖已有文件。

## 怎么看

```bash
# 截图（默认 1440，可多档）
node docs/previews/shot.mjs 01-topbar.html --w 1440 --w 390

# 交互式看：起一个只读服务并保持运行（Ctrl+C 退出）
node docs/previews/shot.mjs 01-topbar.html --serve
```

`--serve` 会打印 `http://127.0.0.1:<port>/`，在浏览器里打开对应 html 即可。
`--full` 截整页（默认只截视口高度）。

**不要用 `file://` 打开**：`tokens.css` 里的字体是绝对路径 `/fonts/…`，走
`file://` 会 404 并静默回落到系统字体，量出来的字宽全是错的。

## 加一个组件

1. 写 `<组件>.css`（只写这个组件，不含画框）
2. 写 `<编号>-<组件>.html`，`<head>` 里按 `tokens.css → frame.css → <组件>.css` 顺序引
3. 页面结构固定三段：`.frame-head`（版号 + 这一版待定项）、`.stage`（原尺寸主形态）、
   `.rack`（状态陈列：hover / focus / disabled / 三档宽度 / 数据边界）、`.note`（要用户
   拍板的事，以及"看不到但在 CSS 里的"）
4. `node docs/previews/shot.mjs <文件> --w 1440 --w 390`，**自己先看截图**再给人看

## 这一轮的硬约束

- 组件拆分是目的之一：每个 `.css` 只对应一个将来会变成 `.vue` 的文件。样张里出现
  超过一个组件的样式，就是拆错了。
- 样式里每条非显然的规则都跟一句"为什么"。半年后改这行的人要的是理由，不是规则。
