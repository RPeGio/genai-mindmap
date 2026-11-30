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
 * # 只起服务、不拍照（人自己开浏览器点着看，hover 要人手才真）
 * node docs/previews/shot.mjs --serve
 * ```
 */
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { EnvError, REPO, findChrome, loadPlaywright } from '../acceptance-scripts/journey-lib.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));

/**
 * 预览站点根 = 本目录。**但 `/fonts/` 指向实现里那份**（`frontend/public/fonts/`）。
 *
 * 为什么不让预览自己再放一份 woff2：两份字体文件会静默分叉，而这一轮的判据**就是字宽**——
 * 预览量出来 14px 的"保存"比实现宽 1px，整轮对齐工作就白做了。让预览直接读实现那一份，
 * 分叉在结构上不可能发生。同时 `tokens.css` 里的 `url("/fonts/…")` 与
 * `styles.css` 里的写法**逐字相同**，拷过去不用改。
 */
const MOUNTS = {
  '/fonts/': path.join(REPO, 'frontend', 'public', 'fonts'),
  /**
   * 品牌资源同样指向实现那一份。favicon 与顶栏字标必须与 `index.html` 引用的是
   * **同一个文件**，否则"预览里好看、装到应用里变糊"这类问题要等到验收才发现。
   */
  '/brand/': path.join(REPO, 'frontend', 'public', 'brand'),
};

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
  const inRoot = (base, target) => target === base || target.startsWith(base + path.sep);
  const server = http.createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const rel = decodeURIComponent(url.pathname).replace(/^\/+/, '') || 'index.html';
    const mounts = Object.entries(MOUNTS).find(([prefix]) => rel.startsWith(prefix.replace(/^\//, '')));
    const file = mounts
      ? path.resolve(mounts[1], rel.slice(mounts[0].replace(/^\//, '').length))
      : path.resolve(root, rel);
    // 目录穿越：请求必须落在挂载点之内。预览服只跑在本机回环上，但
    // "只跑在本机"从来不是一条安全边界，判据要写在代码里。
    const base = mounts ? mounts[1] : root;
    if (!inRoot(base, file)) {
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
  const out = { file: null, widths: [], height: 900, full: false, outDir: null, serve: false };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--serve') out.serve = true;
    else if (a === '--full') out.full = true;
    else if (a === '--w') out.widths.push(Number(argv[(i += 1)]));
    else if (a === '--h') out.height = Number(argv[(i += 1)]);
    else if (a === '--out') out.outDir = argv[(i += 1)];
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
  const server = await serve(HERE);
  process.stdout.write(`服务：${server.url}\n`);

  if (args.serve) {
    process.stdout.write('按 Ctrl+C 结束。\n');
    return;
  }

  const { chromium } = loadPlaywright();
  const executablePath = findChrome();
  const browser = await chromium.launch({ executablePath });
  const outDir = path.resolve(HERE, args.outDir ?? 'shots');
  fs.mkdirSync(outDir, { recursive: true });
  const base = path.basename(args.file, path.extname(args.file));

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

      await page.goto(`${server.url}${args.file}`, { waitUntil: 'load' });
      // 字体没加载完就截，量出来的是回落字体，字宽全错 —— 而这一轮的判据就是字宽。
      await page.evaluate(() => document.fonts.ready);

      const file = path.join(outDir, `${base}-${width}.png`);
      await page.screenshot({ path: file, fullPage: args.full });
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
