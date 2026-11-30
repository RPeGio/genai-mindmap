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
| `logo-check.html` | 品牌资源对照（四份 SVG × 三档位图 × 白底/深底），不是组件样张 |
| `shot.mjs` | 取景器：起只读静态服务 + 无头 Chrome 截图 |
| `trace_logo.py` | 把 `logo-source.png` 矢量化成 `logo.svg` / `logo-mark.svg`（重画 logo 只跑它） |
| `make-brand.mjs` | 把两份小尺寸 SVG 在各档目标尺寸下栅格化成 PNG |
| `pack_ico.py` | 把 16/32/48 三张 PNG 打包成 `favicon.ico` |
| `shots/` | 截图产物，按 `<组件>-<宽度>.png` 命名 |
| `assets/` | 下载好的 lucide 图标（当前样张是内联 SVG，这些留作后续组件用） |

`frontend/public/fonts/inter-var-latin.woff2` 是唯一被预览站引用的实现侧资源：
取景器把 `/fonts/` 挂到 `frontend/public/fonts/`，**预览与实现不可能各拿一份分叉的
字体文件**——而这一轮的判据就是字宽。`/brand/` 同理挂到 `frontend/public/brand/`。

## 品牌资源

`frontend/public/brand/` 下的文件不是手工摆的，三个脚本是唯一的产生路径：

```bash
# 1. 源图 → 矢量（改 logo 只改这一步的输入）
python docs/previews/trace_logo.py     # → logo.svg / logo-mark.svg

# 2. 三档 PNG（各自按目标尺寸栅格化，不是缩出来的）
node docs/previews/make-brand.mjs      # 需先 npm i -D playwright-core 并装好 Chrome

# 3. 三档 PNG → 多尺寸 ICO
python docs/previews/pack_ico.py       # → favicon.ico（16/32/48 三档 DIB）
```

`logo-small.svg`（32 网格）与 `logo-tiny.svg`（16 网格）是**手写的**，不经过
`trace_logo.py`——把 1024 画布缩到 16 格时，纸、字、链条加起来只占 6×5 像素，
无论怎么描都糊；这两个尺寸必须重画。选型过程见 `logo-check.html` 的说明。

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
