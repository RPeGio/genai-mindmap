/**
 * 组件预览的取景器：起一个静态服务，用真 Chrome 把某一版预览拍成图。
 *
 * ## 为什么需要它
 *
 * 这一轮要"先看样式、再动手"，而**样式只有在真浏览器里才算数**：jsdom 没有布局、
 * 没有字体度量、没有 `:hover`。所以每一版预览都要能在真机宽度下拍出来，人和我才能
 * 对同一张图说话。
 *
 * ## 三条硬规矩（与 `journey-lib.mjs` 同一套，别在这里重新发明）
 *
 * 1. **路径以 `import.meta.url` 为锚**，不写本机任何绝对路径。
 * 2. **`playwright-core` 从 `frontend/package.json` 解析**，不在本文件里写
 *    `node_modules` 在哪。
 * 3. **浏览器单独探测**：`playwright-core` 不带浏览器，可执行文件从 `JOURNEY_CHROME`
 *    或本机安装里找，找不到就说清缺什么、装哪一条命令，退出码 2——与"拍出来的图不对"
 *    分开。
 *
 * 上一代验收脚本（`docs/acceptance-scripts/lib.mjs`）把
 * `C:\Users\tao\...\chrome.exe` 与 `D:\genai-mindmap\...` 写死在顶层，换台机器连启动
 * 都做不到。这个文件就是那件事的对策，别再退回去。
 *
 * ## 用法
 *
 * ```powershell
 * # 拍一张：`docs/previews/` 为站点根，文件用相对路径
 * node docs/previews/shot.mjs 01-topbar.html
 *
 * # 指定宽度与输出（可重复 --w，一次拍多张）
 * node docs/previews/shot.mjs 01-topbar.html --w 1440 --w 390 --out shots
 *
 * # 整页（滚动到底）而不是首屏
 * node docs/previews/shot.mjs 01-topbar.html --full
 *
 * # 只拍一个元素（细节取景：把某张卡片单独裁出来看边缘、圆角、行高）
 * node docs/previews/shot.mjs 02-composer.html --w 1140 --clip '[data-test=chat-dock]' --name 02-composer-dock
 *
 * # 只起服务、不拍照（人自己开浏览器点着看，hover 要人手才真）
 * node docs/previews/shot.mjs --serve
 * ```
 *
 * `--clip` 的三个细节：`deviceScaleFactor: 2` 所以像素是 CSS 尺寸的两倍；
 * 元素若在滚动区域之外会先 `scrollIntoView`；找不到元素直接报错退出（2），
 * 不拍一张空图——空图与"这个元素本来就这么大"分不开。
 */
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { EnvError, findChrome, loadPlaywright } from '../acceptance-scripts/journey-lib.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));

/**
 * 预览站点根 = **仓库根**，不是 `docs/previews/`。
 *
 * 早期版本把站点根设成这个目录、再靠 `MOUNTS` 把 `/fonts/` 与 `/brand/` 挂到
 * `frontend/public/` 下，页面里写绝对路径。那套设计只在"由这个脚本起服务"时成立：
 * 用 `file://` 打开、或者用任何别的静态服务打开，绝对路径都会落到站点根之外 404——
 * 图片是一张破图，字体则**静默**回落到系统字体（用户看到的就是"preview 页内图片
 * 加载不出来"）。
 *
 * 现在页面一律用相对路径 `../../frontend/public/…`。要让这种写法同时满足
 * "`file://` 打开"与"静态服务打开"，站点根只能是仓库根：从 `docs/previews/` 往上
 * 两级正好是仓库根，两种打开方式解析出的绝对路径因此完全相同。
 *
 * 代价是 URL 里多一层 `/docs/previews/`。这比"只能在某个脚本起的服务里看"划算。
 */
const REPO_ROOT = path.resolve(HERE, '..', '..');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.woff2': 'font/woff2',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.webp': 'image/webp',
  '.json': 'application/json; charset=utf-8',
};

/** 起一个只读的静态服务。返回 `{ url, close }`。 */
function serve(root) {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const rel = decodeURIComponent(url.pathname).replace(/^\/+/, '') || 'index.html';
    const file = path.resolve(root, rel);
    // 边界：请求必须落在**仓库**内。页面用 `../../frontend/public/…` 读字体与品牌图，
    // 所以判据不能是"站点根内"；但也不能漫出仓库——预览服只监听回环，可"只在本机"
    // 不是安全边界，判据要写在代码里。
    if (file !== REPO_ROOT && !file.startsWith(REPO_ROOT + path.sep)) {
      res.writeHead(403).end('forbidden');
      return;
    }
    fs.readFile(file, (err, buf) => {
      if (err) {
        res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' }).end('not found');
        return;
      }
      res.writeHead(200, { 'content-type': MIME[path.extname(file)] ?? 'application/octet-stream' });
      res.end(buf);
    });
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({
        url: `http://127.0.0.1:${port}/`,
        close: () => new Promise(done => server.close(done)),
      });
    });
  });
}

function parseArgs(argv) {
  const out = { file: null, widths: [], height: 900, full: false, outDir: null, serve: false, clip: null, name: null };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--serve') out.serve = true;
    else if (a === '--full') out.full = true;
    else if (a === '--w') out.widths.push(Number(argv[(i += 1)]));
    else if (a === '--h') out.height = Number(argv[(i += 1)]);
    else if (a === '--out') out.outDir = argv[(i += 1)];
    else if (a === '--clip') out.clip = argv[(i += 1)];
    else if (a === '--name') out.name = argv[(i += 1)];
    else if (a.startsWith('--')) throw new EnvError(`不认识的参数：${a}`);
    else out.file = a;
  }
  if (!out.serve && !out.file) throw new EnvError('缺文件名。用法见文件头注释。');
  if (out.widths.length === 0) out.widths.push(1440);
  if (out.widths.some(w => !Number.isFinite(w) || w < 200)) throw new EnvError('--w 要给一个 ≥200 的数字');
  return out;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const server = await serve(REPO_ROOT);
  process.stdout.write(`服务：${server.url}docs/previews/\n`);

  if (args.serve) {
    process.stdout.write('按 Ctrl+C 结束。\n');
    return;
  }

  const { chromium } = loadPlaywright();
  const executablePath = findChrome();
  const browser = await chromium.launch({ executablePath });
  const outDir = path.resolve(HERE, args.outDir ?? 'shots');
  fs.mkdirSync(outDir, { recursive: true });
  // 文件名里可能带 `#open` 之类的片段（页面用它切到某个状态）。片段要留在 URL 里，
  // 但不能进输出文件名，否则 Windows 上会写不出这张图。
  const fileBase = args.file.split('#')[0];
  const base = args.name ?? path.basename(fileBase, path.extname(fileBase));

  try {
    for (const width of args.widths) {
      const ctx = await browser.newContext({
        viewport: { width, height: args.height },
        deviceScaleFactor: 2,
        reducedMotion: 'no-preference',
      });
      const page = await ctx.newPage();
      const problems = [];
      page.on('pageerror', e => problems.push(`pageerror: ${e}`));
      page.on('console', m => {
        if (m.type() === 'error') problems.push(`console: ${m.text().slice(0, 300)}`);
      });
      page.on('requestfailed', r => problems.push(`failed: ${r.url().slice(0, 200)}`));

      await page.goto(`${server.url}docs/previews/${args.file}`, { waitUntil: 'load' });
      // 字体没加载完就截，量出来的是回落字体，字宽全错 —— 而这一轮的判据就是字宽。
      await page.evaluate(() => document.fonts.ready);

      let file;
      let shot = { fullPage: args.full };
      if (args.clip) {
        const el = page.locator(args.clip).first();
        if ((await el.count()) === 0) {
          // 找不到就报错，不拍一张空图：空图与"这个元素本来就这么大"分不开。
          throw new EnvError(`--clip 找不到元素：${args.clip}`);
        }
        await el.scrollIntoViewIfNeeded();
        // 等一帧，让滚动与 hover 之类的合成结束，否则裁出来是滚动前的坐标。
        await page.waitForTimeout(120);
        shot = { clip: await el.boundingBox() };
        const box = shot.clip;
        if (!box || box.width < 8 || box.height < 8) {
          throw new EnvError(`--clip 命中了一个近乎零尺寸的盒子：${JSON.stringify(box)}`);
        }
        file = path.join(outDir, args.name ? `${base}.png` : `${base}-${width}.png`);
      } else {
        file = path.join(outDir, `${base}-${width}.png`);
      }

      await page.screenshot({ path: file, ...shot });
      const kb = (fs.statSync(file).size / 1024).toFixed(0);
      process.stdout.write(`  ${width}px → ${path.relative(HERE, file)}（${kb} KB）\n`);
      if (problems.length) {
        process.stdout.write(`  页面报错 ${problems.length} 条：\n`);
        for (const p of problems) process.stdout.write(`    - ${p}\n`);
      }
      await ctx.close();
    }
  } finally {
    await browser.close();
    await server.close();
  }
}

main().catch(err => {
  if (err instanceof EnvError) {
    process.stderr.write(`\n环境不满足：${err.message}\n`);
    process.exit(2);
  }
  process.stderr.write(`\n${err?.stack ?? err}\n`);
  process.exit(1);
});
