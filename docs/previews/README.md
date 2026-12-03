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
| `composer.css` | 02 组合器的组件样式 |
| `02-composer.html` | 02 组合器样张 |
| `welcome.css` | 03 欢迎页的组件样式 |
| `03-welcome.html` | 03 欢迎页样张（游客首屏 + 下沉到工作页的三帧） |
| `auth.css` | 04 登录 / 注册页的组件样式（宽屏 1:1 分栏，左半屏整片导图图案） |
| `04-auth.html` | 04 登录 / 注册样张（两态 + 六个状态陈列；左半屏内联 SVG，900 以下不渲染） |
| `app.css` | 05 工作页外壳的组件样式（画布网格、坞让位、假连线） |
| `05-app.html` | 05 工作页外壳样张（顶栏 + 画布 + 工具条 + 坞；空态与"右抽屉开"两格） |
| `drawer.css` | 06 / 07 两条抽屉共用的壳（头 / 体 / 脚）+ 两边的内容块 |
| `06-drawer-left.html` | 06 左抽屉样张（历史两段：本机 / 账号；游客态、空态、删除确认） |
| `07-drawer-right.html` | 07 右抽屉样张（节点详情：路径 / 标题 / 正文 / 来源 + 三块折叠） |
| `toolbar.css` | 08 画布控件的组件样式（工具条 / 视野说明行 / 右下缩放；`--composer-shift` 让位） |
| `08-canvas-tools.html` | 08 画布控件样张（工具条三组 + 说明行四种说法 + 缩放三态与让位 + 非树型整组不出） |
| `brand-icons.css` | **生成文件**：品牌图标展开成 data URI 的遮罩层，由 `make-icons.mjs` 生成 |
| `make-icons.mjs` | 由 `frontend/public/brand/*.svg` 生成 `brand-icons.css`；`--check` 校验是否过期 |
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

### 例外：CSS `mask-image` 不能用相对路径

`mask-image: url("../../frontend/public/brand/x.svg")` 在 http 下正常，但 `file://`
下 Chrome 把外部 SVG 当**跨源资源**拦掉，遮罩取不到图——图标不是"没颜色"，
是整块消失（语音按钮成了看不见的可点区域）。上一轮"预览里图片加载不出来"
是同一个机制，只是那次出在 `<img>` 的绝对路径上。

所以 ICON 一律走 `brand-icons.css`：`make-icons.mjs` 把 svg 内容展开成 data URI，
内置文本没有跨源问题。改了 `frontend/public/brand/` 里的 svg 要重新生成：

```bash
node docs/previews/make-icons.mjs          # 重新生成
node docs/previews/make-icons.mjs --check  # 只校验，过期退出 1
```

## 品牌资源

`frontend/public/brand/` 下面参与运行时的东西：

| 文件 | 用途 |
| --- | --- |
| `logo-512.png` | 顶栏标记（CSS 缩到 22px）、PWA 高分辨率图标 |
| `logo-180.png` | apple-touch-icon（iOS 只认 PNG、会自己加圆角） |
| `favicon.ico` | 标签页图标，16/32/48 三档 |
| `submit.svg` | 提交按钮的箭头（遮罩，见上） |
| `image.svg` / `mic.svg` | 图片类材料徽标 / 语音与录音（遮罩） |
| `reasoning.svg` | 深度思考（Lottie 导出，颜色写死，只能当遮罩用） |
| `import.svg` / `export.svg` | 左抽屉脚上「导入… / 导出…」（遮罩，12px） |
| `knowledge-base.svg` / `preference.svg` | 左抽屉脚上「知识库 / 偏好」（遮罩，12px） |
| `chevrons-right.svg` / `chevrons-left.svg` | 画布工具条的「向右 / 向左展开」（遮罩，16px） |
| `chevrons-down.svg` / `chevrons-up.svg` | 同上，「向下展开 / 双向展开」（遮罩，16px） |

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

**细节取景用 `--clip`**：整页图里一张 20px 的圆角按钮只有十几个像素，边缘和行高
根本看不清。`--clip '<css 选择器>'` 只拍那个元素，配合 `--name` 固定输出名：

```bash
node docs/previews/shot.mjs 02-composer.html --w 1140 \
  --clip '[data-drawer-demo="above"]' --name 02-drawer-above
```

`deviceScaleFactor` 是 2，所以裁出来的图是元素 CSS 尺寸的两倍像素。命中不到元素时
以 2 退出、不拍空图——空图和"这个元素本来就这么大"分不开。

**拍某个状态用 URL 片段**：`'02-composer.html#open'` 会把页面切到"抽屉已展开"。
片段留在 URL 里但不进输出文件名。

**不要用 `file://` 打开**：`tokens.css` 和 `topbar.css` 里仍然有直接 `url()` 引用的
位图与字体；`file://` 下字体能读（同目录下游的 PNG 也行），但**外部 SVG 做遮罩会被
拦**——那是 `brand-icons.css` 专门解决的那一类。用 `shot.mjs --serve` 最稳。

## 加一个组件

1. 写 `<组件>.css`（只写这个组件，不含画框）
2. 写 `<编号>-<组件>.html`，`<head>` 里按 `tokens.css → frame.css → brand-icons.css →
   <组件>.css` 顺序引（没用到图标就不引 `brand-icons.css`）
3. 页面结构固定三段：`.frame-head`（版号 + 这一版待定项）、`.stage`（原尺寸主形态）、
   `.rack`（状态陈列：hover / focus / disabled / 三档宽度 / 数据边界）、`.note`（要用户
   拍板的事，以及"看不到但在 CSS 里的"）
4. `node docs/previews/shot.mjs <文件> --w 1440 --w 390`，**自己先看截图**再给人看

## 已知的取景坑

**`--name` 会取代宽度后缀。** 不给 `--name` 时输出 `<文件名>-<宽度>.png`；
给了 `--name foo` 就输出 `foo.png`，**宽度不再进文件名**。所以
`--w 390 --name 03-welcome-390` 得到的是 `03-welcome-390-390.png`——名字里那个
390 是我自己手写的，再加上后缀就重了。要么 `--w 390 --w 1440` 一次拍完不写
`--name`，要么 `--name` 只用在 `--clip` 的单张细节图上。

## 这一轮的硬约束

- 组件拆分是目的之一：每个 `.css` 只对应一个将来会变成 `.vue` 的文件。样张里出现
  超过一个组件的样式，就是拆错了。
- 样式里每条非显然的规则都跟一句"为什么"。半年后改这行的人要的是理由，不是规则。
